# QA+ 쇼츠 파이프라인 P0~P3 구현 노트

- 작성일: 2026-12-12 (KST)
- 근거 설계: `documents/qaplus-os_유튜브쇼츠_구조분석_개선안_20261212.md`
- 대상: `gohwansok-max/qaplus-os` `scripts/qa_hyperframes_shorts.py`, `scripts/qa_motion_shorts.py`, `.github/workflows/daily_qa_video.yml`

## 1. 무엇이 바뀌었나

| 단계 | 이전 | 지금 | 파일 |
|---|---|---|---|
| **P0 자막** | `captions`를 계산만 하고 렌더 안 함 | 하단 1/3(≈1574~1770px) 키네틱 자막, 어절 단위 현재 어절 강조(#67e8f9), 최대 2줄, 가독성 스크림 | `qa_hyperframes_shorts.py` |
| **P0 BGM/SFX** | props의 `bgm`/`sfx`가 HTML에서 미사용 | `<audio>` 트랙으로 실제 삽입, BGM `data-volume=0.12` + `data-fx-carve`(음성 구간 덕킹), 씬 전환 whoosh·stat/checklist pop | `qa_hyperframes_shorts.py` |
| **P0 오디오** | Edge-TTS 무음 방치(씬 사이 1.3~1.9초), −16.7 LUFS | 문두/문미 무음 제거 + 씬 내 무음 0.25초 상한, 씬 간 0.15초, `loudnorm I=-14 TP=-1` 2-pass, AAC 192k | `qa_shorts_audio.py` |
| **P0 렌더** | `--quality high`(529kbps) | `--crf 16 --max-bitrate 8M` (+ 그라디언트 밴딩 완화용 그레인 오버레이) | `qa_hyperframes_shorts.py` |
| **P0 파일명** | UTC 날짜 | KST 날짜(`Asia/Seoul`) | 두 렌더러 |
| **P1 TTS** | Edge-TTS 단일 | `gemini-3.8-flash-tts` (interactions API, `speech_metadata.style`, `<short pause>`), 실패/키 없음 → edge-tts 자동 폴백 | `qa_tts_gemini.py`, `qa_motion_shorts.py` |
| **P2 대본** | DDGS 스니펫 + 인포그래픽 OCR | 팩트시트(`fact_sheet.json`) → `fact_ids` 인용 강제, 수치 일치·상투어·화면 복사·중복 씬 검증 | `qa_fact_sheet.py`, `qa_motion_shorts.py` |
| **P3 비주얼** | 다크 그라디언트 1종 | `gemini-3.1-flash-image` 9:16 1K 스틸 + 켄번스(1.0→1.06, 4~6초), 실패 시 그라디언트 카드 | `qa_stills.py` |

## 2. 새 파일

- `scripts/qa_shorts_audio.py` — KST 시각, 무음 트리밍, loudnorm 마스터링, BGM/SFX 자산 보장, 그레인 생성
- `scripts/qa_tts_gemini.py` — Gemini 3.8 Flash TTS 클라이언트(+edge-tts 폴백 기준)
- `scripts/qa_fact_sheet.py` — 식약처 I0490·고시·HACCP 공지 수집 → `knowledge/fact_sheets/{날짜}.json`
- `scripts/qa_stills.py` — Nano Banana 2 배경 스틸 생성·1080×1920 정규화
- `tests/test_shorts_p0_p3.py` — 28개 단위 테스트(외부 API 미호출, ffmpeg 로컬 생성)

## 3. 환경변수와 기본값

| 변수 | 기본값 | 의미 |
|---|---|---|
| `QA_TTS` | `gemini` | `gemini` / `edge`. 키가 없거나 호출 실패 시 자동으로 edge-tts |
| `QA_TTS_MODEL` | `gemini-3.8-flash-tts` | TTS 모델 |
| `QA_TTS_GEMINI_VOICE` (`QA_TTS_VOICE_ID`) | `Kore` | 목소리. Voice design으로 만든 `voice_...`도 가능 |
| `QA_TTS_TAGS` | `auto` | `auto`면 3.8 계열에서만 `<short pause>` 사용 |
| `QA_STILLS` / `QA_STILLS_MAX` | `1` / `6` | 배경 스틸 사용 여부·최대 장수 |
| `GEMINI_IMAGE_MODEL` | `gemini-3.1-flash-image` | 배경 스틸 모델 |
| `QA_CAPTION_CHARS` | `18` | 자막 한 줄 묶음 글자 수(15~18 권장) |
| `QA_RENDER_CRF` / `QA_RENDER_MAX_BITRATE` | `16` / `8M` | 렌더 화질 |
| `QA_SCRIPT_V2_STRICT` | `0` | `1`이면 팩트 인용 v2 검증 실패 시 v1로 폴백하지 않고 실패 |
| `FOODSAFETY_API_KEY` (`MFDS_API_KEY`) | 없음 | 식약처 회수·판매중지 OpenAPI(I0490) 키 |
| `GEMINI_API_KEY` | 없음 | TTS·이미지 공용(블로그 워크플로와 동일 시크릿) |

## 4. 필요한 시크릿

| 시크릿 | 상태 | 없을 때 동작 |
|---|---|---|
| `GEMINI_API_KEY` | 블로그 워크플로가 이미 사용 | TTS는 edge-tts, 배경 스틸은 그라디언트 카드로 자동 폴백 |
| `FOODSAFETY_API_KEY` | **신규 등록 권장** | 회수 API 생략 → 식약처 보도자료·공지 웹 수집으로 폴백(키 없이도 팩트 5건 수집 확인). 키가 있으면 회수 사례(회수사유·등급)가 들어와 정보 밀도가 더 올라간다 |

> `gh secret list`는 이 GitHub 연결 권한으로는 403(secrets:read 없음)이라 값을 확인할 수 없다.
> 대신 `daily_blog.yml`이 같은 이름의 시크릿을 쓰고 있고 블로그 자동 발행이 매일 성공하고 있어
> **`GEMINI_API_KEY`는 등록되어 있다고 추정**한다(확정 아님).

## 5. 안전 폴백(워크플로를 깨지 않기 위한 장치)

1. 팩트시트 수집은 **오토파일럿 안에서도 실행**된다(`QA_FACT_SHEET=1` 기본). 수집이 비거나 실패하면 로그만 남기고 대본은 v1 경로.
   (워크플로의 별도 수집 스텝은 `knowledge/fact_sheets/`를 커밋해 추적성을 남기기 위한 것으로, 없어도 P2는 동작한다.)
2. 팩트시트가 없으면 대본은 기존 v1 프롬프트/검증으로 그대로 동작.
3. v2 검증(인용·수치) 미통과 시 v1 대본으로 한 번 더 시도(로그에 남김).
4. Gemini TTS 실패 → 해당 씬(첫 씬이면 실행 전체) edge-tts.
5. 이미지 생성 실패/429 → 그 씬만 그라디언트 카드.
6. 설치된 HyperFrames가 `--crf`/`--max-bitrate`를 모르면 기본 품질로 1회 재시도.
7. `hyperframes check --strict` 린트 실패는 경고만 남기고 렌더를 계속한다.
8. loudnorm 마스터링 실패 시 원본 MP4를 그대로 사용(로그만 남김).

## 6. 검증 결과 (2026-12-12)

- `python -m py_compile scripts/*.py` 통과
- `python -m unittest discover -s tests -p "test_*.py"` → **90개 통과**(기존 62 + 신규 28)
- `ffmpeg` 실측: 3.2초(무음 1.2 + 톤 1.0 + 무음 1.4) → 트리밍 후 0.99초
- `loudnorm` 실측: −33.95 LUFS → **−14.05 LUFS**, TP −13.25 dBTP (목표 −14/−1)
- **HyperFrames CLI 0.9.107로 실제 렌더까지 완료**(Node 22 + Chrome headless 임시 구성):
  - 32초 테스트(6씬·스틸 2장·BGM·SFX) → **1080×1920 / 30fps / H.264 1.6Mbps / 32.0초 / 6.9MB**, 렌더 1분 22초
  - `hyperframes check --strict` → **Lint 0, Runtime 0, Layout 0 errors/0 warnings, Contrast 36/36 WCAG AA**
  - 프레임 직접 확인: 하단 자막이 렌더되고 **현재 어절만 청록색**으로 강조됨. 0.6초↔3.6초 프레임 비교로 **켄번스 줌(1.0→1.06)** 동작 확인
  - 실제 Edge-TTS 음성 6씬(40.5초)으로 전체 파이프라인 재검증:
    무음 구간 **최대 0.28초**(기존 1.28~1.88초) · BGM 공백 구간 −35.9 dB(들리되 음성 −21 dB 아래) ·
    마스터링 −16.85 → **−14.14 LUFS**, TP −1.03 dBTP
  - 렌더된 MP4에 마스터링 적용: −32.85 → **−14.03 LUFS**
  - `--crf 16 --max-bitrate 8M` 인자가 0.9.107에서 정상 수용됨
- 수정 과정에서 실제로 잡은 계약 위반(모두 반영):
  ① 자막 속성 `data-start/data-end`는 HyperFrames 예약어 → `data-cap-start/data-cap-end`
  ② `@font-face` 이름 불일치(Pretendard Variable) + Pretendard CDN 경로 404 → `npm/pretendard@1.3.9` 경로로 수정, Noto Sans KR은 Google Fonts 선언
  ③ BGM 덕킹을 클립 목록 대신 `hf-audio-group id="voiceover"` 그룹 기준 carve로 변경
  ④ 60초 BGM 루프가 영상보다 짧으면 슬롯이 줄어드는 문제 → `prepare_bgm()`으로 영상 길이에 맞춰 연장
  ⑤ 안전영역(YouTube Shorts·Reels 교집합 x 65~888, y 288~1248)에 맞춰 여백 120px·자막 bottom 672px로 조정,
     브랜드·진행바는 `data-layout-allow-safe-zone`으로 의도적 예외 처리
- BGM 음량: 원본 루프가 −33 LUFS 수준이라 `data-volume` 0.12로는 사실상 들리지 않았다 →
  `prepare_bgm()`이 스테이징 때 −30 LUFS로 맞추고 `data-volume` 0.9로 재생(음성 구간은 carve가 덕킹).
- 보도자료 본문은 대부분 hwpx 첨부라 인용문이 제목으로 대체된다(수치·문서번호가 없는 팩트는 stat 씬에 쓰지 못하고 flow/compare/checklist로 구성됨). 회수 API 키를 넣으면 회수사유·등급·수치가 붙는다.
- v2 검증은 실제 수집 팩트(F1~F3)로 316자 대본이 통과하는 것까지 확인(정보 밀도 요건이 실데이터에서 작동).
- 남은 미검증: 실제 Claude 대본·Gemini TTS·Gemini 스틸 생성은 이 환경에서 API를 부를 수 없어 미실행(다음 정기 실행에서 확인).

## 7. 되돌리기

- 코드 되돌리기: `git revert <merge-commit>`
- 기능만 끄기: `QA_TTS=edge`, `QA_STILLS=0`, `QA_RENDER_CRF`/`QA_RENDER_MAX_BITRATE` 삭제,
  `knowledge/fact_sheets/latest.json` 삭제(대본 v1 경로).
- 과거 `outputs/videos/` 파일은 삭제·이동하지 않았다.
