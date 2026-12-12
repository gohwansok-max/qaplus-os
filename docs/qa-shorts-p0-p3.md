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
| `FOODSAFETY_API_KEY` | **신규 등록 권장** | 회수 API 생략 → 공식 웹 파싱 폴백. 팩트 3건 미만이면 대본은 v1 경로 |

> `gh secret list`는 이 GitHub 연결 권한으로는 403(secrets:read 없음)이라 값을 확인할 수 없다.
> 대신 `daily_blog.yml`이 같은 이름의 시크릿을 쓰고 있고 블로그 자동 발행이 매일 성공하고 있어
> **`GEMINI_API_KEY`는 등록되어 있다고 추정**한다(확정 아님).

## 5. 안전 폴백(워크플로를 깨지 않기 위한 장치)

1. `qa_fact_sheet.py`는 수집 실패·팩트 부족 시 exit 1이지만 워크플로 스텝은 `continue-on-error: true`.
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
- **HyperFrames CLI 0.9.107 실측**(Node 22 임시 설치 후 6씬 HTML 생성):
  - `hyperframes check` → **Lint 0 errors / 0 warnings** (수정 전 2 errors → 수정)
  - 발견·수정한 계약: ① 자막 속성 `data-start/data-end`는 HyperFrames 예약어 → `data-cap-start/data-cap-end`로 변경,
    ② `@font-face` 이름과 사용 패밀리명 불일치(Pretendard Variable) 수정 + Noto Sans KR은 Google Fonts로 선언,
    ③ BGM 덕킹은 클립 목록 대신 `hf-audio-group id="voiceover"` 그룹 기준 carve로 변경,
    ④ 스틸 `<img>`에 Stable id 부여
  - 생성 HTML의 GSAP 스크립트는 `node --check` 통과
- 실제 MP4 렌더는 이 작업 환경에 Chrome 시스템 라이브러리(libnss3 등)가 없어 미실행 →
  다음 정기 실행(06:17 KST) 또는 수동 `workflow_dispatch`에서 최종 확인 필요.
  (`check --strict` 실패는 경고만 남기고 렌더를 계속하도록 해, 린트 차이로 자동화가 멈추지 않게 했다.)

## 7. 되돌리기

- 코드 되돌리기: `git revert <merge-commit>`
- 기능만 끄기: `QA_TTS=edge`, `QA_STILLS=0`, `QA_RENDER_CRF`/`QA_RENDER_MAX_BITRATE` 삭제,
  `knowledge/fact_sheets/latest.json` 삭제(대본 v1 경로).
- 과거 `outputs/videos/` 파일은 삭제·이동하지 않았다.
