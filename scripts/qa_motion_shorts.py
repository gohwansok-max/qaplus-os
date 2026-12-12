# -*- coding: utf-8 -*-
"""QA+ 모션그래픽 쇼츠 파이프라인 (Remotion).

주제 1개 → (LLM) 모션 씬 JSON → Edge-TTS 음성·자막 타이밍 → Remotion 렌더 → MP4(40~60초, 1080x1920)

대본 작성 LLM (QA_LLM_PROVIDERS, 기본 "claude_cli" — Claude 구독 모델 전용)
  - claude_cli : Claude 구독(Claude Code CLI). env CLAUDE_CODE_OAUTH_TOKEN  (`claude setup-token`으로 발급)
  - 다른 모델(codex_cli/cheapai)·로컬 대체 대본은 기본 비활성. 대본이 Claude로 생성되지 않으면
    조용히 대체하지 않고 실패(→ 텔레그램 실패 알림)한다. 대체 허용: QA_ALLOW_FALLBACK=1
법령·수치는 공식 출처 문맥에 있는 것만 쓰도록 프롬프트·검증으로 강제한다.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import qa_fact_sheet as fact_sheet  # noqa: E402
import qa_shorts_audio as aud  # noqa: E402
import qa_story_engine as eng  # noqa: E402
import qa_tts_gemini  # noqa: E402

BASE_DIR = Path(__file__).resolve().parents[1]
PROJ = BASE_DIR / "qa-shorts"
RUN_DIR = PROJ / "public" / "run"
VIDEOS_DIR = BASE_DIR / "outputs" / "videos"
AUDIO_DIR = BASE_DIR / "outputs" / "audio"
FPS = 30
VOICE = os.environ.get("QA_TTS_VOICE", "ko-KR-InJoonNeural")
MIN_SEC, MAX_SEC = 40.0, 60.0
SCENE_TYPES = {"hook", "stat", "flow", "compare", "checklist", "outro"}
CTA = "매일 무료 자료 · 큐에이플러스 오픈채팅"
SCENE_GAP = aud.SCENE_GAP_SEC  # 씬 사이 여백 0.15초

SYSTEM_PROMPT = """당신은 식품 품질관리 20년 차 실무자의 목소리로 쓰는 쇼츠 작가입니다. 대상은 식품회사 신입·주니어 QA/QC와 HACCP·FSSC 22000 준비 담당자입니다.
9:16 모션그래픽 쇼츠 1편(낭독 40~55초)의 씬 JSON을 작성합니다.

[내용 규칙]
- 아래 '공식 출처 문맥'에 없는 법령 조항·수치·한계기준·인증 요구사항은 지어내지 마세요. 확실치 않으면 수치를 쓰지 말고 '사업장 유효성 평가', '최신 고시 원문 확인'처럼 조건부로 표현하세요.
- 'stat' 씬은 출처 문맥에 근거한 숫자일 때만 쓰세요. 근거가 없으면 stat을 쓰지 마세요.
- '100%', '무조건 통과', '합격 보장', '지적 0건' 등 보장·과장·공포 마케팅 표현 금지. 특정 회사·개인 식별 정보 금지.
- 인사말·서론 금지. 첫 문장은 3초 안에 시선을 잡는 질문/반전/현장 장면. 모든 문장이 실무 인사이트여야 합니다.
- 전문 용어 뒤에는 '쉽게 말하면'으로 일상어 풀이를 한 번 넣으세요. 말투는 존댓말의 든든한 선배.
- 매번 다른 구성: 아래 '이번 앵글'과 '피해야 할 최근 주제'를 반영하세요.

[인포그래픽 본문 규칙] (아래 '대표 인포그래픽 본문'이 주어진 경우)
- 이 본문은 대표(20년 차 실무자)가 작성·검수한 1차 자료입니다. 공식 출처 문맥과 함께 근거로 사용하고, 본문의 결론과 어긋나는 내용은 쓰지 마세요.
- 인포그래픽을 처음부터 끝까지 읽어 내리지 말고, 신입 QA에게 가장 쓸모 있는 핵심 1가지를 골라 40~55초 쇼츠로 재구성하세요.
- 본문에 있는 수치·조항·기준값은 인용할 수 있지만, 본문에 없는 수치·조항은 추가하지 마세요.
- 본문은 이미지 OCR 결과라 오탈자·줄 끊김·잡음이 있습니다. 의미가 명확한 오탈자만 바로잡고, 의미가 불분명한 구절과 숫자는 쓰지 마세요.

[구조 규칙]
- scenes 6~7개. 첫 씬 type=hook, 마지막 씬 type=outro, 가운데 4~5개는 stat/flow/compare/checklist 중 3종류 이상 사용.
- 씬마다 narration(낭독문) 필수. 1~2문장, 28~85자. 전체 narration 합계 260~340자.
- hook 첫 narration은 30자 이내.
- 화면 텍스트는 짧게: headline 줄당 12자 이내(\\n으로 2줄), 항목 문구 22자 이내.

[씬 스키마]
hook:      {"type":"hook","kicker":"배지 10자 이내","headline":"첫줄\\n둘째줄","sub":"보조 문구 28자 이내","narration":"..."}
stat:      {"type":"stat","label":"무엇의 수치인지 16자 이내","value":"출처 근거 숫자+단위(예: 2.0mm)","caption":"의미 26자 이내","note":"출처명(선택)","narration":"..."}
flow:      {"type":"flow","title":"20자 이내","steps":["단계 3~4개"],"narration":"..."}
compare:   {"type":"compare","title":"20자 이내","bad":{"label":"흔한 실수","items":["2~3개"]},"good":{"label":"이렇게","items":["2~3개"]},"narration":"..."}
checklist: {"type":"checklist","title":"20자 이내","items":["3~4개"],"narration":"..."}
outro:     {"type":"outro","takeaway":"오늘의 한 줄 결론 30자 이내","narration":"마지막에 최신 고시·사업장 기준 확인 권고 포함"}

반드시 JSON 객체 하나만 반환: {"badge":"상단 배지 8자 이내","scenes":[...]}  (마크다운·설명 금지)"""


# ───────────────────────── 대본 프롬프트 v2 (팩트시트 인용 강제) ─────────────────────────
SYSTEM_PROMPT_V2 = """당신은 식품 품질관리 20년 차 실무자입니다. 시청자는 식품회사 신입·주니어 QA/QC와
HACCP·FSSC 22000 담당자입니다. 9:16 쇼츠 1편(낭독 40~55초)의 씬 JSON을 씁니다.

[가장 중요한 원칙]
- 시청자가 "오늘 회사에서 바로 써먹을 수 있는 것" 하나를 남기고 나가야 합니다.
- 모든 씬은 아래 '팩트시트'의 fact_id를 1개 이상 인용해야 합니다. 인용 없는 씬은 무효입니다.
- 낭독문에는 구체 요소가 최소 3개 들어가야 합니다:
  ① 숫자(수치·기한·횟수·시간) ② 문서·조항 이름 ③ 현장에서 실제로 보이는 장면
  (예: "일지에 시각만 적혀 있고 판정 칸이 빈 경우").
- 팩트시트에 없는 법령 조항·수치·기준은 쓰지 마세요. 근거가 없으면 그 주장 자체를 빼세요.
- 팩트시트의 quote·문서번호·수치는 그대로 인용하고, 임의로 바꾸거나 반올림하지 마세요.

[금지 — 아래 표현이 들어가면 검증에서 탈락]
- "중요합니다", "확인하세요", "철저히 관리해야 합니다", "기본을 지켜야", "꼼꼼히" 같은 일반론.
  (마지막 outro 씬의 '최신 고시 확인' 안내 1회만 허용)
- "100%", "무조건", "완벽", "보장", "지적 0건" 등 보장·공포 표현
- 특정 회수 업체·제품명 식별 (사례는 "A사" 또는 업종으로 지칭)

[구성]
- 첫 3초(hook): 숫자·기한·사례 중 하나로 시작. 질문형이어도 숫자를 포함할 것.
  예: "이번 달 표시기준 위반 18건 중 9건이 같은 항목입니다."
- 가운데 4~5씬: stat / flow / compare / checklist 중 3종 이상. 각 씬은 fact_id 1개 이상.
- 마지막 씬(outro): 오늘 할 일 1개(체크리스트 1줄) + 최신 고시·사업장 기준 확인 안내.
- 화면 텍스트는 낭독문을 복사하지 말고, 낭독문의 '숫자·결론'만 뽑아 짧게.
- 씬마다 narration 1~2문장 28~85자, 전체 260~340자, hook 첫 narration은 30자 이내.
- headline은 줄당 12자 이내(\\n으로 2줄), 항목 문구 22자 이내.

[씬 스키마 — fact_ids 필수]
hook:      {"type":"hook","kicker":"...","headline":"...","sub":"...","narration":"...","fact_ids":["F1"]}
stat:      {"type":"stat","label":"...","value":"...","caption":"...","note":"출처명","narration":"...","fact_ids":["F2"]}
flow:      {"type":"flow","title":"...","steps":["..."],"narration":"...","fact_ids":["F3"]}
compare:   {"type":"compare","title":"...","bad":{"label":"현장에서 흔한 실수","items":["..."]},
            "good":{"label":"이렇게","items":["..."]},"narration":"...","fact_ids":["F1"]}
checklist: {"type":"checklist","title":"...","items":["..."],"narration":"...","fact_ids":["F4"]}
outro:     {"type":"outro","takeaway":"...","narration":"...","fact_ids":["F1"]}

JSON 객체 하나만 반환: {"badge":"...","scenes":[...],"cited_facts":["F1","F2","F3"]}"""


# ───────────────────────── 인포그래픽 본문(1차 자료) ─────────────────────────
INFOGRAPHIC_FILE = BASE_DIR / "knowledge" / "infographic_texts.json"
INFOGRAPHIC_MAX_CHARS = 5500
INFOGRAPHIC_MIN_CHARS = 80  # OCR이 비었거나 너무 짧으면 근거로 쓰지 않는다


def _norm(v: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]+", "", v).lower()


def load_infographic(topic: str, topic_id: int | None = None) -> dict | None:
    """큐 id(우선) 또는 주제명 유사 일치로 인포그래픽 OCR 본문을 찾는다. 없으면 None."""
    try:
        data = json.loads(INFOGRAPHIC_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    item = data.get(str(topic_id)) if topic_id is not None else None
    if item is None and topic:
        key = _norm(re.sub(r"^[A-Z]{2,4}\d{3}\s+", "", topic))  # 'FSC008 ' 같은 분류코드 제거
        if len(key) >= 6:
            for k, v in data.items():
                title = _norm(re.sub(r"^\d+_QA\+_", "", v["title"]))
                if key in title or title in key:
                    item, topic_id = v, int(k)
                    break
    if not item or len(item.get("text", "")) < INFOGRAPHIC_MIN_CHARS:
        return None
    return {"id": topic_id, "title": item["title"], "text": item["text"][:INFOGRAPHIC_MAX_CHARS]}


# ───────────────────────── LLM 공급자 ─────────────────────────
def _user_prompt(topic: str, angle: dict, sources: list, avoid: list[str], info: dict | None = None,
                 sheet: dict | None = None) -> str:
    info_block = (
        f"\n\n대표 인포그래픽 본문 (OCR, 파일: {info['title']}):\n{info['text']}" if info else
        "\n\n대표 인포그래픽 본문: 없음 (공식 출처 문맥만 근거로 사용)"
    )
    fact_block = f"\n\n{fact_sheet.fact_context(sheet)}" if sheet else ""
    return (
        f"주제: {topic}\n이번 앵글: {angle['id']} — {angle['opening'].format(topic=topic)}\n"
        f"피해야 할 최근 주제: {', '.join(avoid) if avoid else '없음'}\n"
        f"오늘 날짜: {aud.kst_date_str()}\n"
        f"{fact_block}\n\n공식 출처 문맥:\n{eng._source_context(sources)}{info_block}"
    )


def _llm_claude_cli(system: str, user: str) -> str | None:
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or not shutil.which("claude"):
        return None
    model = os.environ.get("QA_CLAUDE_MODEL", "sonnet")
    res = subprocess.run(
        ["claude", "-p", "--output-format", "text", "--model", model, "--max-turns", "2",
         "--append-system-prompt", system],
        input=user, capture_output=True, text=True, timeout=300,
    )
    if res.returncode != 0:
        print(f"  [LLM] claude_cli 실패: {res.stderr.strip()[:200]}")
        return None
    return res.stdout


def _llm_codex_cli(system: str, user: str) -> str | None:
    auth = os.environ.get("CODEX_AUTH_JSON", "").strip()
    if not auth or not shutil.which("codex"):
        return None
    home = Path.home() / ".codex"
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(auth, encoding="utf-8")
    out = RUN_DIR / "codex_last.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        ["codex", "exec", "--skip-git-repo-check", "-s", "read-only", "--output-last-message", str(out), "-"],
        input=system + "\n\n" + user, capture_output=True, text=True, timeout=300,
    )
    if res.returncode != 0 or not out.exists():
        print(f"  [LLM] codex_cli 실패: {res.stderr.strip()[:200]}")
        return None
    return out.read_text(encoding="utf-8")


def _llm_cheapai(system: str, user: str) -> str | None:
    key = os.environ.get("CHEAPAI_API_KEY", "").strip()
    if not key:
        return None
    base = os.environ.get("CHEAPAI_BASE_URL", "https://api.cheapai.im/v1").rstrip("/")
    for model in (os.environ.get("CHEAPAI_STORY_MODEL", "claude-sonnet-5"), os.environ.get("CHEAPAI_STORY_FALLBACK_MODEL", "gpt-5.6-sol")):
        try:
            r = requests.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": model, "temperature": 1.0,
                      "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
                timeout=60,
            )
            if r.ok:
                return r.json()["choices"][0]["message"]["content"]
            print(f"  [LLM] cheapai/{model} HTTP {r.status_code}")
        except (requests.RequestException, KeyError, IndexError, ValueError) as exc:
            print(f"  [LLM] cheapai/{model} 실패: {type(exc).__name__}")
    return None


PROVIDERS = {"claude_cli": _llm_claude_cli, "codex_cli": _llm_codex_cli, "cheapai": _llm_cheapai}


# ───────────────────────── 대본 검증 ─────────────────────────
def _s(v: Any, n: int) -> str:
    return re.sub(r"[ \t]+", " ", str(v or "")).strip()[:n]


def _list(v: Any, lo: int, hi: int, n: int) -> list[str] | None:
    if not isinstance(v, list):
        return None
    items = [_s(x, n) for x in v if _s(x, n)]
    return items[:hi] if len(items) >= lo else None


#: 대본 v2에서 반복을 막는 일반론 문구
CLICHE_PATTERN = re.compile(r"중요합니다|확인하세요|철저히|꼼꼼히|기본을")
#: 기준·측정값 성격의 단위(법적 수치). 대본에서 인용 팩트에 있는지 반드시 확인한다.
#: 건·회·년 같은 집계 단위는 문장 프레이밍에도 쓰이므로 검사 대상에서 뺀다.
_UNIT_NUMBER = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:℃|°C|%|mm|cm|mg|kg|g|mL|L|CFU|log|ppm|ppb)"
)


def _fact_items(facts: Any) -> list[dict]:
    if not facts:
        return []
    if isinstance(facts, dict):
        items = facts.get("items")
        return [f for f in items if isinstance(f, dict)] if isinstance(items, list) else []
    if isinstance(facts, list):
        return [f for f in facts if isinstance(f, dict)]
    return []


def _fact_text(fact: dict) -> str:
    parts = [str(fact.get("title", "")), str(fact.get("quote", "")),
             str(fact.get("doc_no", "")), str(fact.get("effective_date", "")),
             str(fact.get("why_it_matters", "")), str(fact.get("check_point", ""))]
    for number in fact.get("numbers") or []:
        if isinstance(number, dict):
            parts.append(f"{number.get('value', '')}{number.get('unit', '')}")
    return " ".join(p for p in parts if p)


def _unit_numbers(text: str) -> list[str]:
    found: list[str] = []
    for match in _UNIT_NUMBER.findall(text or ""):
        normalized = re.sub(r"\s+", "", match).replace(",", "")
        if normalized not in found:
            found.append(normalized)
    return found


def validate_script(raw: Any, sources: list, extra_source_text: str = "", diagnostics: list[str] | None = None,
                    facts: Any = None) -> dict | None:
    """스키마·분량·금지표현·수치 근거를 검사하고 정규화한다. 실패 사유는 코드로만 기록한다.

    `facts`(팩트시트 dict 또는 팩트 목록)가 주어지면 v2 규칙을 추가로 적용한다:
    씬마다 fact_ids 필수·팩트에 없는 단위 수치 금지·상투어 횟수·화면 문구 복사·같은 유형 씬 중복.
    """
    fact_items = _fact_items(facts)
    fact_map = {str(f.get("fact_id")): f for f in fact_items} if fact_items else {}

    def reject(code: str) -> None:
        if diagnostics is not None:
            diagnostics.append(code)
        return None

    if not isinstance(raw, dict) or not isinstance(raw.get("scenes"), list):
        return reject("root_schema")
    scenes_in = raw["scenes"]
    if not 6 <= len(scenes_in) <= 7:
        return reject("scene_count")
    if any(not isinstance(scene, dict) for scene in scenes_in):
        return reject("scene_shape")
    if scenes_in[0].get("type") != "hook" or scenes_in[-1].get("type") != "outro":
        return reject("scene_order")
    source_text = " ".join(s["snippet"] + s["title"] for s in sources) + " " + extra_source_text
    if fact_map:  # P2: 팩트시트 수치도 '공식 근거'로 인정한다(인용 여부는 아래에서 따로 검사)
        source_text += " " + " ".join(_fact_text(f) for f in fact_map.values())
    out: list[dict] = []
    for sc in scenes_in:
        t = sc.get("type")
        if t not in SCENE_TYPES:
            return reject("unsupported_scene_type")
        nar = _s(sc.get("narration"), 120)
        if not 15 <= len(nar) <= 100:
            return reject("narration_length")
        o: dict[str, Any] = {"type": t, "narration": nar}
        if t == "hook":
            o.update(kicker=_s(sc.get("kicker"), 12), headline="\n".join(_s(x, 14) for x in str(sc.get("headline", "")).splitlines()[:2]), sub=_s(sc.get("sub"), 32))
            if not (o["kicker"] and o["headline"] and o["sub"]):
                return reject("hook_fields")
        elif t == "stat":
            o.update(label=_s(sc.get("label"), 18), value=_s(sc.get("value"), 12), caption=_s(sc.get("caption"), 30), note=_s(sc.get("note"), 40))
            nums = re.findall(r"\d+(?:\.\d+)?", o["value"])
            if not (o["label"] and o["value"] and o["caption"]) or not nums or not any(n in source_text for n in nums):
                return reject("stat_source_number")
        elif t == "flow":
            steps = _list(sc.get("steps"), 3, 4, 22)
            o.update(title=_s(sc.get("title"), 22), steps=steps)
            if not (o["title"] and steps):
                return reject("flow_fields")
        elif t == "compare":
            bad, good = sc.get("bad") or {}, sc.get("good") or {}
            if not isinstance(bad, dict) or not isinstance(good, dict):
                return reject("compare_shape")
            bi, gi = _list(bad.get("items"), 2, 3, 24), _list(good.get("items"), 2, 3, 24)
            o.update(title=_s(sc.get("title"), 22), bad={"label": _s(bad.get("label"), 10), "items": bi}, good={"label": _s(good.get("label"), 10), "items": gi})
            if not (o["title"] and bi and gi and o["bad"]["label"] and o["good"]["label"]):
                return reject("compare_fields")
        elif t == "checklist":
            items = _list(sc.get("items"), 3, 4, 24)
            o.update(title=_s(sc.get("title"), 22), items=items)
            if not (o["title"] and items):
                return reject("checklist_fields")
        elif t == "outro":
            o.update(takeaway=_s(sc.get("takeaway"), 34), cta=CTA)
            if not o["takeaway"]:
                return reject("outro_field")
        if fact_map:
            ids = sc.get("fact_ids")
            if not isinstance(ids, list) or not ids:
                return reject("fact_ids_missing")
            cleaned = [str(x).strip() for x in ids if str(x).strip()]
            if not cleaned:
                return reject("fact_ids_missing")
            unknown = [x for x in cleaned if x not in fact_map]
            if unknown:
                return reject("fact_id_unknown")
            o["fact_ids"] = list(dict.fromkeys(cleaned))[:4]
        if any(eng._has_banned_phrase(v) for v in json.dumps(o, ensure_ascii=False).split('"')):
            return reject("banned_phrase")
        out.append(o)
    total = sum(len(x["narration"]) for x in out)
    if not 240 <= total <= 380:
        return reject("total_narration_length")
    if len({x["type"] for x in out[1:-1]}) < 3:
        return reject("scene_variety")
    if fact_map:
        cited = {fid for scene in out for fid in scene.get("fact_ids", [])}
        if len(cited) < 3:
            return reject("fact_citation_shortage")
        cited_text = re.sub(r"\s+", "", " ".join(_fact_text(fact_map[fid]) for fid in cited)).replace(",", "")
        citation_text = " ".join(s["narration"] for s in out)
        for number in _unit_numbers(citation_text):
            if number not in cited_text:
                return reject("number_not_in_facts")
        body_text = " ".join(s["narration"] for s in out if s["type"] != "outro")
        if len(CLICHE_PATTERN.findall(body_text)) > 1:
            return reject("cliche_repetition")
        copies = 0
        for scene in out:
            screen = re.sub(r"\s+", "", scene.get("headline") or scene.get("title") or scene.get("takeaway") or "")
            narration = re.sub(r"\s+", "", scene["narration"])
            if len(screen) >= 6 and screen in narration:
                copies += 1
        if copies > 1:
            return reject("screen_copies_narration")
        for i, scene in enumerate(out):
            for other in out[i + 1:]:
                if scene["type"] != other["type"]:
                    continue
                if difflib.SequenceMatcher(None, scene["narration"], other["narration"]).ratio() >= 0.6:
                    return reject("duplicate_scene")
    return {"badge": _s(raw.get("badge"), 10) or "품질 실무", "scenes": out,
            "cited_facts": sorted({fid for s in out for fid in s.get("fact_ids", [])}) if fact_map else []}


def _fingerprint(script: dict) -> str:
    norm = re.sub(r"[^0-9A-Za-z가-힣]+", "", "".join(s["narration"] for s in script["scenes"]))
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _local_fallback(topic: str, angle: dict, story_id: str) -> dict:
    """LLM이 모두 실패했을 때: 기존 검증형 로컬 대본을 모션 씬으로 매핑 (수치 없음)."""
    old = eng.local_verified_fallback(topic, angle, story_id)
    sc = []
    for i, o in enumerate(old):
        nar = o["narration"]
        if i == 0:
            sc.append({"type": "hook", "kicker": "현장 실무", "headline": o["title"], "sub": o["subtitle"], "narration": nar})
        elif i == 2:
            sc.append({"type": "flow", "title": o["subtitle"][:22], "steps": o["key_points"] + [o["senior_tip"][:22]], "narration": nar})
        elif i == 4:
            sc.append({"type": "outro", "takeaway": o["senior_tip"][:34], "cta": CTA, "narration": nar})
        else:
            sc.append({"type": "checklist", "title": o["title"].replace("\n", " ")[:22], "items": o["key_points"] + [o["senior_tip"][:24]], "narration": nar})
    return {"badge": "품질 실무", "scenes": sc}


def _narration_metrics(parsed: Any) -> str:
    """검증 실패 로그용: 실제 narration 글자 수(씬별·합계)를 요약한다. 값은 로그에만 쓴다."""
    try:
        lens = [len(_s(sc.get("narration"), 500)) for sc in parsed["scenes"]]
        return f"씬별 {lens}, 합계 {sum(lens)}자 (기준 전체 260~340자, 씬 28~85자)"
    except (TypeError, KeyError, AttributeError):
        return "글자 수 측정 불가(응답 구조 오류)"


def generate_motion_script(topic: str, topic_id: int | None = None) -> tuple[dict, dict]:
    topic = eng._topic(topic)
    story_id = eng._story_id()
    angle = eng._angle(topic, story_id)
    recent = eng._recent_story_fingerprints()
    sources = eng.fetch_official_sources(topic)
    avoid = _recent_topics()
    info = load_infographic(topic, topic_id)
    print(f"  [인포그래픽] {'본문 ' + str(len(info['text'])) + '자 반영 (' + info['title'] + ')' if info else '본문 없음 — 공식 출처만 사용'}")
    sheet = fact_sheet.load_for_seed(topic)
    if sheet:
        print(f"  [팩트시트] {sheet['pack_id']} · 팩트 {len(sheet['items'])}건을 대본 근거로 사용(v2)")
    else:
        print("  [팩트시트] 없음 — 기존 v1 근거 경로로 대본을 씁니다")
    user = _user_prompt(topic, angle, sources, avoid, info, sheet)
    try:
        max_attempts = int(os.environ.get("QA_LLM_MAX_ATTEMPTS_PER_MODEL", "5"))
    except (TypeError, ValueError):
        max_attempts = 5
    max_attempts = min(max(1, max_attempts), 5)
    script, provider = None, "local_verified_fallback"
    got_response = False
    last_codes: list[str] = []
    feedback_by_code = {
        "invalid_json": "마크다운이나 설명 없이 파싱 가능한 JSON 객체 하나만 반환하세요.",
        "root_schema": "최상위 JSON은 badge 문자열과 scenes 배열을 포함해야 합니다.",
        "scene_count": "씬은 6~7개로 구성하세요.",
        "scene_shape": "scenes 배열의 모든 항목은 JSON 객체여야 합니다.",
        "scene_order": "첫 씬은 hook, 마지막 씬은 outro여야 합니다.",
        "unsupported_scene_type": "씬 type은 hook/stat/flow/compare/checklist/outro 중 하나만 사용하세요.",
        "narration_length": "각 narration은 28~85자 범위로 작성하세요.",
        "hook_fields": "hook은 kicker, headline, sub 필수 항목을 모두 채우세요.",
        "stat_source_number": "stat은 숫자가 공식 출처 문맥에 실제로 있을 때만 사용하고, 없으면 다른 씬 유형을 쓰세요.",
        "flow_fields": "flow는 title과 3~4개의 steps를 채우세요.",
        "compare_shape": "compare의 bad와 good은 각각 객체여야 합니다.",
        "compare_fields": "compare는 title, bad/good label, 각 2~3개 항목을 채우세요.",
        "checklist_fields": "checklist는 title과 3~4개 items를 채우세요.",
        "outro_field": "outro는 takeaway를 채우세요.",
        "banned_phrase": "보장·과장 표현 및 금지 문구를 제거하세요.",
        "total_narration_length": "전체 narration 합계는 260~340자 범위로 맞추세요.",
        "scene_variety": "hook/outro 사이에서 서로 다른 가운데 씬 유형을 3종 이상 사용하세요.",
        "duplicate_fingerprint": "최근 대본과 문장·표현을 겹치지 않도록 새 앵글과 완전히 새로운 narration으로 작성하세요.",
        "malformed_response": "필수 필드와 자료형을 확인하고 JSON 스키마에 맞춰 작성하세요.",
        "fact_ids_missing": "모든 씬에 fact_ids를 1개 이상 넣으세요. 팩트시트의 fact_id만 쓸 수 있습니다.",
        "fact_id_unknown": "fact_ids에는 팩트시트에 실제로 있는 fact_id(F1~)만 넣으세요.",
        "fact_citation_shortage": "서로 다른 팩트를 전체에서 최소 3개 인용하세요.",
        "number_not_in_facts": "낭독문의 단위 수치는 인용한 팩트의 수치만 쓰세요. 팩트에 없는 수치는 빼세요.",
        "cliche_repetition": "'중요합니다/확인하세요/철저히/꼼꼼히' 같은 일반론을 빼고 구체적 사실로 바꾸세요.",
        "screen_copies_narration": "화면 문구는 낭독문을 복사하지 말고 숫자·결론만 짧게 뽑으세요.",
        "duplicate_scene": "같은 유형의 씬을 비슷한 문장으로 반복하지 마세요. 각 씬은 다른 사실을 다루세요.",
    }
    providers = [p.strip() for p in os.environ.get("QA_LLM_PROVIDERS", "claude_cli").split(",") if p.strip()]

    def attempt(system_prompt: str, facts_for_validation: Any) -> tuple[dict | None, str, list[str], bool]:
        """공급자 순서대로 대본 생성·검증을 시도한다. 성공하면 (script, provider, [], got_response)."""
        got = False
        codes: list[str] = []
        for name in providers:
            fn = PROVIDERS.get(name)
            if not fn:
                continue
            retry_feedback = ""
            for attempt_no in range(1, max_attempts + 1):
                try:
                    raw = fn(system_prompt, user + retry_feedback + "\n\n생성 시도 " + str(attempt_no) + ": 직전 시도와 다르게 새로 작성.")
                except (subprocess.SubprocessError, OSError) as exc:
                    print(f"  [LLM] {name} 호출 실패: {type(exc).__name__}")
                    break
                if raw is None:
                    break
                got = True
                diagnostics: list[str] = []
                parsed: Any = None
                try:
                    parsed = json.loads(eng._strip_json_fence(raw))
                    cand = validate_script(parsed, sources, info["text"] if info else "", diagnostics, facts_for_validation)
                except json.JSONDecodeError:
                    cand = None
                    diagnostics.append("invalid_json")
                except (ValueError, TypeError, AttributeError, KeyError):
                    cand = None
                    diagnostics.append("malformed_response")
                if cand is not None:
                    if _fingerprint(cand) not in recent:
                        return cand, name, [], got
                    diagnostics = ["duplicate_fingerprint"]
                if not diagnostics:
                    diagnostics = ["malformed_response"]
                codes = list(dict.fromkeys(diagnostics))
                print("  [LLM] " + name + " 검증 실패 코드: " + ",".join(codes) + " (시도 " + str(attempt_no) + "/" + str(max_attempts) + ")")
                if parsed is not None:
                    print("  [LLM] 측정: " + _narration_metrics(parsed))
                guidance = " ".join(feedback_by_code.get(code, "JSON 스키마와 모든 검증 조건을 다시 확인하세요.") for code in codes)
                retry_feedback = "\n\n[직전 응답 수정 요청]\n" + guidance + " 안전·근거·중복검사 기준은 완화하지 말고, JSON 객체 하나만 반환하세요."
        return None, "", codes, got

    script, provider, last_codes, got_response = attempt(
        SYSTEM_PROMPT_V2 if sheet else SYSTEM_PROMPT, sheet if sheet else None)
    if script is None and sheet and os.environ.get("QA_SCRIPT_V2_STRICT") != "1":
        # v2(팩트 인용) 검증을 끝내 통과하지 못하면, 방송을 세우지 않고 v1 근거 대본으로 폴백한다.
        print("  [대본] v2(팩트 인용) 미통과 — v1 근거 대본으로 안전 폴백")
        v1_script, v1_provider, v1_codes, v1_got = attempt(SYSTEM_PROMPT, None)
        got_response = got_response or v1_got
        if v1_script is not None:
            script, provider = v1_script, v1_provider
        else:
            last_codes = v1_codes or last_codes
    if not script:
        if os.environ.get("QA_ALLOW_FALLBACK") != "1":
            if got_response:
                raise RuntimeError(
                    "Claude 응답은 받았지만 대본 검증을 통과하지 못했습니다. "
                    f"마지막 사유: {','.join(last_codes) or '알 수 없음'}. "
                    "시크릿 문제가 아니므로 재실행하거나 검증 로그의 글자 수 측정값을 확인하세요. "
                    "(다른 모델·로컬 대본으로 대체하지 않습니다)"
                )
            raise RuntimeError(
                "Claude 구독 모델 호출이 응답하지 않았습니다. CLAUDE_CODE_OAUTH_TOKEN(claude setup-token) 시크릿과 "
                "Claude Code CLI 설치를 확인하세요. (다른 모델·로컬 대본으로 대체하지 않습니다)"
            )
        script = _local_fallback(topic, angle, story_id)
    meta = {"story_id": story_id, "topic": topic, "story_angle": angle["id"], "generation_mode": provider,
            "renderer": "remotion", "script_fingerprint": _fingerprint(script),
            "official_sources": sources, "source_count": len(sources),
            "infographic_id": info["id"] if info else None, "infographic_chars": len(info["text"]) if info else 0,
            "fact_sheet_pack": sheet["pack_id"] if sheet else None,
            "fact_sheet_seed": (sheet.get("seed_keyword") if sheet else None),
            "cited_facts": script.get("cited_facts") or [],
            "script_prompt": "v2_fact_cited" if (sheet and script.get("cited_facts")) else "v1",
            "generated_at": aud.kst_now().isoformat(timespec="seconds"),
            "review_note": "게시 전 최신 고시 원문·사업장 유효성 평가·표현 적정성을 최종 확인하세요."}
    eng.METADATA_DIR.mkdir(parents=True, exist_ok=True)
    eng._metadata_path(topic, story_id).write_text(json.dumps({**meta, "script": script}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [대본] 생성 완료 · provider={provider} · 씬 {len(script['scenes'])}개")
    return script, meta


def _recent_topics(limit: int = 10) -> list[str]:
    topics: list[str] = []
    if eng.METADATA_DIR.exists():
        for p in sorted(eng.METADATA_DIR.glob("*_sources.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            try:
                topics.append(json.loads(p.read_text(encoding="utf-8")).get("topic", ""))
            except (OSError, ValueError):
                pass
    return [t for t in topics if t]


# ───────────────────────── TTS · 자막 · 타이밍 ─────────────────────────
def _probe(path: Path) -> float:
    return aud.probe_duration(path)


async def _edge_tts(text: str, out: Path, rate: str) -> None:
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate=rate).save(str(out))


def _atempo(scenes: list[dict], factor: float) -> None:
    """Gemini TTS처럼 속도 인자가 없는 음성을 ffmpeg atempo로 미세 압축한다(피치 유지)."""
    factor = max(1.0, min(1.30, float(factor)))
    if factor <= 1.001:
        return
    for s in scenes:
        src = BASE_DIR / "qa-shorts" / "public" / s["audio"]
        tmp = src.with_name(src.stem + "_speed.wav")
        res = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src),
                              "-af", f"atempo={factor:.3f}", "-ar", "48000", "-ac", "1",
                              "-c:a", "pcm_s16le", str(tmp)],
                             capture_output=True, text=True, timeout=180)
        if res.returncode == 0 and tmp.exists() and tmp.stat().st_size > 2048:
            tmp.replace(src)
            s["_sec"] = aud.probe_duration(src)


def _synthesize_scenes(scenes: list[dict], run: Path, rate: str, engine: str) -> dict:
    """씬별 TTS → 무음 트리밍 → 48kHz WAV. Gemini 실패는 그 씬만 edge-tts로 안전 폴백."""
    stats = {"requested": engine, "gemini": 0, "edge": 0}
    engine_now = engine
    for i, s in enumerate(scenes, 1):
        source: Path | None = None
        used = "edge"
        if engine_now == "gemini":
            gem = run / f"scene_{i:02d}.gemini.wav"
            try:
                info = qa_tts_gemini.synthesize(s["narration"], gem, scene_type=s.get("type"))
                source, used = gem, "gemini"
                print(f"  [TTS] 씬{i:02d} Gemini({info['voice']}) {aud.probe_duration(gem):.1f}s")
            except Exception as exc:  # noqa: BLE001 - 어떤 실패든 edge-tts로 내려간다
                print(f"  [TTS] 씬{i:02d} Gemini 실패 → edge-tts 폴백: {str(exc)[:140]}")
                if i == 1:
                    engine_now = "edge"  # 첫 씬부터 실패하면 실행 전체를 edge-tts로 통일(음색 혼합 방지)
        if source is None:
            mp3 = run / f"scene_{i:02d}.mp3"
            asyncio.run(_edge_tts(s["narration"], mp3, rate))
            source = mp3
        trimmed = aud.trim_silence(source, run / f"scene_{i:02d}.wav")
        s["audio"] = f"run/{run.name}/{trimmed.name}"
        s["_sec"] = aud.probe_duration(trimmed)
        s["_tts"] = used
        stats[used] += 1
    return stats


def _captions(text: str, frames: int, lead: int = 5, max_chars: int | None = None) -> list[dict]:
    """문장→어절 묶음(기본 18자) 단위 자막. 글자 수 비례로 음성 구간에 배분한다."""
    limit = max_chars or int(os.environ.get("QA_CAPTION_CHARS", "18"))
    chunks: list[str] = []
    for sent in re.split(r"(?<=[.!?])\s+", text.strip()):
        cur = ""
        for w in sent.split():
            if cur and len(cur) + 1 + len(w) > limit:
                chunks.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            chunks.append(cur)
    span = max(1, frames - lead - 6)
    total = sum(len(c) for c in chunks) or 1
    caps, t = [], lead
    for c in chunks:
        n = max(8, round(span * len(c) / total))
        caps.append({"text": c.rstrip(".!?"), "start": t, "end": min(frames, t + n)})
        t += n
    return caps


def build_props(script: dict, run: Path) -> dict:
    scenes = script["scenes"]
    engine = qa_tts_gemini.requested_engine()
    if engine == "gemini" and not qa_tts_gemini.is_available():
        print("  [TTS] GEMINI_API_KEY 없음 → edge-tts로 진행")
        engine = "edge"
    rates = ("+5%", "+15%", "+25%") if engine == "edge" else ("+0%",)
    stats: dict = {"requested": engine}
    total = 0.0
    for rate in rates:
        stats = _synthesize_scenes(scenes, run, rate, engine)
        voice = sum(s["_sec"] for s in scenes)
        total = voice + SCENE_GAP * len(scenes)
        print(f"  [TTS] engine={stats['requested']}(gemini {stats['gemini']}/edge {stats['edge']}) "
              f"낭독 {voice:.1f}s → 총 {total:.1f}s")
        if engine == "gemini" and total > MAX_SEC - 1:  # 속도 인자가 없어 atempo로 한 번만 압축
            _atempo(scenes, total / (MAX_SEC - 1))
            voice = sum(s["_sec"] for s in scenes)
            total = voice + SCENE_GAP * len(scenes)
            print(f"  [TTS] atempo 보정 후 총 {total:.1f}s")
            break
        if total <= MAX_SEC - 1:
            break
    if total > MAX_SEC:
        raise RuntimeError(f"영상 길이 {total:.1f}s > {MAX_SEC}s — 대본이 너무 깁니다")
    pad = max(0.0, MIN_SEC + 0.5 - total)  # 40초 미만이면 마지막 씬 여운으로 보충
    if pad > 6:
        raise RuntimeError(f"영상 길이 {total:.1f}s < {MIN_SEC}s — 대본이 너무 짧습니다")
    cursor = 0
    for i, s in enumerate(scenes):
        frames = round((s["_sec"] + SCENE_GAP + (pad if i == len(scenes) - 1 else 0)) * FPS)
        s["startFrame"], s["durationFrames"] = cursor, frames
        s["captions"] = _captions(s["narration"], round((s["_sec"] + 0.2) * FPS))
        cursor += frames
        s.pop("_sec", None)
    assets = aud.ensure_audio_assets(AUDIO_DIR)
    bgm = "run/bgm.wav" if assets.get("bgm") and _stage_file(assets["bgm"], run.parent / "bgm.wav") else None
    sfx = "run/sfx.wav" if assets.get("whoosh") and _stage_file(assets["whoosh"], run.parent / "sfx.wav") else None
    return {"topic": "", "badge": script["badge"], "scenes": scenes, "totalFrames": cursor,
            "bgm": bgm, "sfx": sfx, "tts": stats, "scene_gap_sec": SCENE_GAP}


def _stage_file(src: Path, dst: Path) -> bool:
    if src.exists():
        shutil.copyfile(src, dst)
        return True
    return False


# ───────────────────────── 렌더 ─────────────────────────
def render(props: dict, out: Path) -> None:
    props_file = RUN_DIR / "props.json"
    props_file.write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")
    if not (PROJ / "node_modules").exists():
        subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=PROJ, check=True)
    cmd = ["npx", "remotion", "render", "src/index.ts", "QaShort", str(out), f"--props={props_file}",
           "--concurrency=2", "--log=error"]
    browser = os.environ.get("REMOTION_BROWSER_EXECUTABLE", "")
    if browser:
        cmd.append(f"--browser-executable={browser}")
    subprocess.run(cmd, cwd=PROJ, check=True)


def build_motion_short(topic: str, topic_id: int | None = None) -> dict:
    """주제 → MP4. 반환: {path, filename, scenes(메타용), meta}"""
    VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = aud.kst_stamp("%H%M%S")
    run = RUN_DIR / stamp
    run.mkdir(parents=True, exist_ok=True)
    print("\n[1/3] 모션 대본 생성")
    script, meta = generate_motion_script(topic, topic_id)
    print("[2/3] TTS 음성 · 무음 트리밍 · 자막 타이밍")
    props = build_props(script, run)
    props["topic"] = topic
    clean = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", topic).strip("_")[:30] or "topic"
    filename = f"{aud.kst_date_str()}_{clean}_shorts.mp4"  # 파일명 날짜는 KST 기준
    out = VIDEOS_DIR / filename
    print(f"[3/3] Remotion 렌더 ({props['totalFrames'] / FPS:.1f}s, {len(props['scenes'])}씬)")
    render(props, out)
    mastering = aud.master_loudness(out)
    shutil.rmtree(run, ignore_errors=True)
    meta_scenes = []
    for s in script["scenes"]:
        meta_scenes.append({"title": s.get("headline") or s.get("title") or s.get("takeaway", ""), "subtitle": s.get("sub") or s.get("caption") or ""})
    return {"path": str(out), "filename": filename, "scenes": meta_scenes, "meta": meta,
            "duration_sec": aud.probe_duration(out) or props["totalFrames"] / FPS, "props": props,
            "mastering": mastering}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", required=True)
    r = build_motion_short(ap.parse_args().topic)
    print(json.dumps({k: r[k] for k in ("path", "duration_sec")}, ensure_ascii=False))
