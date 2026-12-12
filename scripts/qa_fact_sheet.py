# -*- coding: utf-8 -*-
"""HACCP·식품 품질관리 팩트시트 수집기 (P2).

매일 공식 소스에서 최신 사실을 모아 `knowledge/fact_sheets/{KST날짜}.json`을 만든다.
대본은 이 팩트시트의 `fact_id`만 근거로 쓴다(정보 밀도·추적성 확보).

수집 소스와 폴백
----------------
1. 식약처 회수·판매중지 OpenAPI `I0490`
   - `FOODSAFETY_API_KEY`(또는 `MFDS_API_KEY`) 필요
   - 키가 없거나 호출이 실패하면 공식 웹 페이지(식품안전나라/식약처 보도자료) 파싱으로 폴백
2. `mfds.go.kr` 보도자료·고시·입법예고 목록(링크 제목 파싱)
3. `haccp.or.kr` 공지·자료실

수집 결과가 3건 미만이면 팩트시트를 만들지 않는다(None). 그러면 대본 파이프라인은
기존 v1 프롬프트·검증으로 안전하게 동작한다(자동화가 멈추지 않는다).

개인정보·비식별
---------------
회수 사례는 업체명·제품명·주소를 `A사`/`해당 제품`으로 치환하고 업종·회수등급만 남긴다.

CLI
---
    python scripts/qa_fact_sheet.py --seed "CCP 한계기준 관리"          # 오늘 팩트시트 생성
    python scripts/qa_fact_sheet.py --offline --seed "표시기준"          # 네트워크 없이(테스트)
    python scripts/qa_fact_sheet.py --show                               # 최신 팩트시트 요약
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

import requests
from urllib.parse import urljoin

BASE_DIR = Path(__file__).resolve().parents[1]
FACT_SHEET_DIR = BASE_DIR / "knowledge" / "fact_sheets"
QUEUE_FILE = BASE_DIR / "knowledge" / "qa_topics_queue.json"
KST = ZoneInfo("Asia/Seoul")

MIN_FACTS = 3
MAX_FACTS = 5
RECALL_URL = "https://openapi.foodsafetykorea.go.kr/api/{key}/I0490/json/1/{end}"
RECALL_WEB_URL = "https://www.foodsafetykorea.go.kr/portal/recall/recallList.do"
MFDS_PRESS_URL = "https://www.mfds.go.kr/brd/m_99/list.do"
MFDS_LAW_URL = "https://www.mfds.go.kr/brd/m_74/list.do"
HACCP_NOTICE_URL = "https://www.haccp.or.kr/board/noticeList.do"

USER_AGENT = "Mozilla/5.0 (compatible; QAplusBot/1.0; +https://qaplus.kr)"
TIMEOUT = 25

#: 소재 씨앗 키워드 → 팩트 수집·선정에 쓰는 동의어 묶음
SEED_KEYWORDS: dict[str, tuple[str, ...]] = {
    "표시기준": ("표시기준", "표시사항", "원산지", "알레르기", "영양표시", "한글표시"),
    "회수": ("회수", "판매중지", "부적합", "행정처분"),
    "이물": ("이물", "이물혼입", "금속검출", "X-ray"),
    "알레르겐": ("알레르겐", "알레르기", "교차오염"),
    "세척검증": ("세척", "살균", "위생검증", "ATP", "잔류"),
    "CCP": ("CCP", "한계기준", "중심온도", "가열", "냉각"),
    "냉각": ("냉각", "냉장", "온도관리", "콜드체인"),
    "HACCP": ("HACCP", "해썹", "선행요건", "PRP", "OPRP", "인증"),
    "FSSC": ("FSSC", "ISO 22000", "국제인증"),
    "검사": ("검사", "시험성적", "미생물", "잔류농약"),
    "기록": ("기록", "일지", "문서화", "추적성"),
    "공정": ("공정", "제조공정", "설비", "세척주기"),
    "원료": ("원료", "수입", "검수", "보관"),
    "용기": ("용기", "포장", "밀봉", "파손"),
}

_DOC_NO = re.compile(r"(?:식약처|식품의약품안전처)?\s*(?:고시|예규|훈령)?\s*제\s*(\d{4})\s*[-–]\s*(\d{1,4})\s*호")
_DATE = re.compile(r"(20\d{2})[.\-년/]\s*(\d{1,2})[.\-월/]\s*(\d{1,2})")
_NUMBER = re.compile(
    r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(℃|°C|%|mm|cm|mg|kg|g|mL|L|CFU|log|시간|분|초|일|개월|년|회|건|종|호|ppm|ppb)"
)


def _now() -> dt.datetime:
    return dt.datetime.now(KST)


def _pick(row: dict, keys: Iterable[str]) -> str:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _clean(text: str, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def extract_numbers(text: str, label: str = "") -> list[dict[str, str]]:
    """문장에서 단위가 붙은 수치를 뽑는다(대본 수치 검증의 기준)."""
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for value, unit in _NUMBER.findall(text or ""):
        key = f"{value}{unit}"
        if key in seen:
            continue
        seen.add(key)
        found.append({"label": label or "원문 수치", "value": value, "unit": unit})
    return found


def extract_doc_no(text: str) -> str:
    match = _DOC_NO.search(text or "")
    if not match:
        return ""
    return f"제{match.group(1)}-{int(match.group(2))}호"


def extract_date(text: str) -> str:
    match = _DATE.search(text or "")
    if not match:
        return ""
    year, month, day = (int(x) for x in match.groups())
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return ""


def match_seed(topic: str) -> str:
    """주제 문자열에서 가장 잘 맞는 씨앗 키워드를 고른다."""
    text = (topic or "").upper()
    best, best_score = "", 0
    for seed, words in SEED_KEYWORDS.items():
        score = sum(1 for w in words if w.upper() in text)
        if score > best_score:
            best, best_score = seed, score
    return best


def seed_words(seed: str | None) -> tuple[str, ...]:
    if not seed:
        return ()
    for key, words in SEED_KEYWORDS.items():
        if key.upper() == str(seed).upper():
            return words
    return (seed,)


# ───────────────────────── 수집기 ─────────────────────────

#: 대본 소재로 쓸 수 있는 관리·기준 키워드 / 제외할 행정 공지
RELEVANT_WORDS = ("고시", "입법", "개정", "기준", "규격", "회수", "판매중지", "알레르", "이물",
                  "표시", "검사", "위생", "세척", "온도", "한계기준", "HACCP", "해썹", "인증",
                  "부적합", "잔류", "미생물", "보존료", "유통기한", "원산지", "영양")
IRRELEVANT_WORDS = ("지정 현황", "채용", "입찰", "공모", "휴무", "시스템 점검", "서비스 점검",
                    "인사", "조직", "행사 안내", "설문", "만족도", "홈페이지", "앱 ", "업무협약",
                    "기념", "축하", "수상", "캠페인 신청")


def _is_relevant(title: str) -> bool:
    text = str(title or "")
    if any(word in text for word in IRRELEVANT_WORDS):
        return False
    return any(word.upper() in text.upper() for word in RELEVANT_WORDS)


def _title_key(title: str) -> str:
    """날짜·괄호·숫자를 지운 제목 키(같은 공지의 반복 게시를 하나로 묶는다)."""
    text = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", str(title or ""))
    text = re.sub(r"[0-9.\-/]+", "", text)
    return re.sub(r"\s+", "", text)[:24]


def _get(url: str, timeout: int | None = None, **kwargs) -> requests.Response | None:
    try:
        return requests.get(url, headers={"User-Agent": USER_AGENT},
                            timeout=timeout or TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        print(f"  [팩트시트] 요청 실패 {url[:70]}: {type(exc).__name__}")
        return None


def fetch_recalls(api_key: str | None = None, limit: int = 100) -> list[dict[str, str]]:
    """식약처 회수·판매중지 OpenAPI(I0490). 키가 없으면 빈 목록."""
    key = (api_key or os.environ.get("FOODSAFETY_API_KEY") or os.environ.get("MFDS_API_KEY") or "").strip()
    if not key:
        return []
    res = _get(RECALL_URL.format(key=key, end=limit))
    if res is None or res.status_code != 200:
        return []
    try:
        payload = res.json()
    except ValueError:
        return []
    body = payload.get("I0490") or payload.get("i0490") or {}
    rows = body.get("row") or []
    out: list[dict[str, str]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        out.append({
            "kind": "recall",
            "company": _pick(row, ("BSSH_NM", "PRDTNM", "업체명")),
            "product": _pick(row, ("PRDLST_NM", "PRDT_NM", "제품명")),
            "category": _pick(row, ("PRDLST_DCNM", "PRDLST_CD_NM", "식품분류", "PRDT_TYPE")),
            "reason": _pick(row, ("RTRVL_RESN", "RTRVL_RESN_ETC", "회수사유")),
            "grade": _pick(row, ("RTRVL_GRDCD_NM", "RTRVL_GRD_NM", "회수등급")),
            "date": _pick(row, ("CRET_DTM", "RTRVL_DT", "등록일")),
            "place": _pick(row, ("RTRVL_PLACE", "SALS_STAT_NM", "회수방법")),
            "url": "https://www.foodsafetykorea.go.kr/portal/recall/recallList.do",
        })
    return out


def fetch_recall_web(limit: int = 20) -> list[dict[str, str]]:
    """OpenAPI 키가 없을 때 쓰는 웹 폴백(공식 회수 목록 페이지).

    페이지 구조가 바뀌면 빈 목록을 돌려주고, 대본은 v1 경로로 내려간다.
    """
    res = _get(RECALL_WEB_URL)
    if res is None or res.status_code != 200:
        return []
    text = res.text or ""
    rows: list[dict[str, str]] = []
    for match in re.finditer(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", " ", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", match.group(1), re.S)]
        cells = [re.sub(r"\s+", " ", c) for c in cells if c]
        if len(cells) < 3:
            continue
        joined = " | ".join(cells)
        if not any(word in joined for word in ("회수", "판매중지", "부적합")):
            continue
        rows.append({
            "kind": "recall",
            "company": "", "product": cells[1] if len(cells) > 1 else "",
            "category": "", "reason": cells[-2] if len(cells) >= 2 else "",
            "grade": next((c for c in cells if "등급" in c or "등급" in joined and c.isdigit()), ""),
            "date": extract_date(joined), "place": "",
            "url": RECALL_WEB_URL,
        })
        if len(rows) >= limit:
            break
    return rows


def _parse_notice_list(url: str, kind: str, limit: int = 12) -> list[dict[str, str]]:
    """게시판 목록에서 제목·상세 링크만 뽑는다(구조 변경에 관대한 최소 파싱)."""
    res = _get(url)
    if res is None or res.status_code != 200:
        return []
    text = res.text or ""
    rows: list[dict[str, str]] = []
    for match in re.finditer(r"<a[^>]+href=\"([^\"]*(?:seq|brd|no)=\d+[^\"]*)\"[^>]*>(.*?)</a>", text, re.S):
        href, label = match.group(1).replace("&amp;", "&"), _clean(re.sub(r"<[^>]+>", " ", html.unescape(match.group(2))), 160)
        if len(label) < 8 or not _is_relevant(label):
            continue
        rows.append({"kind": kind, "title": label, "url": urljoin(url, href)})
        if len(rows) >= limit:
            break
    return rows


def fetch_mfds_notices(limit: int = 12) -> list[dict[str, str]]:
    out = _parse_notice_list(MFDS_PRESS_URL, "report", limit)
    out += _parse_notice_list(MFDS_LAW_URL, "notice", limit)
    return out


def fetch_haccp_notices(limit: int = 12) -> list[dict[str, str]]:
    return _parse_notice_list(HACCP_NOTICE_URL, "haccp_notice", limit)


# ───────────────────────── 팩트 생성 ─────────────────────────
def _anonymized(text: str, secrets: Iterable[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        secret = (secret or "").strip()
        if len(secret) >= 2:
            out = out.replace(secret, "A사")
    return out


def _recall_fact(row: dict[str, str], idx: int, seed: str | None) -> dict[str, Any] | None:
    reason = _clean(row.get("reason"), 200)
    if len(reason) < 4:
        return None
    category = _clean(row.get("category") or row.get("product") or "해당 식품", 40)
    grade = _clean(row.get("grade") or "회수", 20)
    quote = _clean(reason, 200)
    why = (
        f"{category} 유형에서 '{quote[:40]}' 사유가 반복되면 회수·판매중지로 이어지고, "
        f"회수등급({grade})에 따라 공지·회수 범위가 달라집니다."
    )
    check = (
        f"이번 주 {category} 공정 일지에서 같은 사유가 발생할 조건(온도·시간·표시값)이 "
        "판정·조치 칸과 함께 기록됐는지 확인하세요."
    )
    return {
        "fact_id": f"F{idx}",
        "kind": "recall",
        "title": f"{category} 회수·판매중지 사례",
        "source_url": row.get("url") or RECALL_WEB_URL,
        "doc_no": "",
        "effective_date": extract_date(row.get("date", "")),
        "quote": quote,
        "numbers": extract_numbers(reason, category),
        "why_it_matters": why,
        "check_point": check,
        "anonymize": True,
    }


def _notice_fact(row: dict[str, str], idx: int, seed: str | None) -> dict[str, Any] | None:
    title = _clean(row.get("title"), 160)
    if len(title) < 8:
        return None
    doc_no = extract_doc_no(title)
    effective = extract_date(title)
    kind = row.get("kind") or "notice"
    label = {"notice": "식약처 고시·입법예고", "report": "식약처 보도자료",
             "haccp_notice": "HACCP 인증원 공지"}.get(kind, "공식 공지")
    why = (
        f"{label}의 이번 건은 {doc_no or '개정 고시'}와 연결됩니다. "
        "현장 기준서·표시·검사 항목 중 바뀐 부분만 골라 이번 주에 반영해야 합니다."
    )
    check = (
        f"'{title[:28]}' 관련 항목이 우리 사업장 관리계획서·표시 도안에 이미 반영됐는지 "
        "담당자 1명을 지정해 오늘 확인하세요."
    )
    return {
        "fact_id": f"F{idx}",
        "kind": kind if kind in {"notice", "report", "haccp_notice", "law"} else "notice",
        "title": title,
        "source_url": row.get("url", ""),
        "doc_no": doc_no,
        "effective_date": effective,
        "quote": _clean(row.get("quote") or title, 200),
        "numbers": extract_numbers(row.get("quote") or title, label),
        "why_it_matters": why,
        "check_point": check,
        "anonymize": False,
    }


def _score(fact: dict[str, Any], seed: str | None) -> int:
    text = " ".join(str(fact.get(k, "")) for k in ("title", "quote", "why_it_matters"))
    score = 0
    if any(word.upper() in text.upper() for word in seed_words(seed)):
        score += 3
    if fact.get("kind") == "recall":
        score += 2
    if fact.get("doc_no"):
        score += 2
    if fact.get("numbers"):
        score += 1
    effective = fact.get("effective_date") or ""
    if effective:
        try:
            days = (_now().date() - dt.date.fromisoformat(effective)).days
            if 0 <= days <= 30:
                score += 2
            elif 0 <= days <= 120:
                score += 1
        except ValueError:
            pass
    if any(word in text for word in ("표시", "한계기준", "세척", "이물", "알레르", "온도", "기록")):
        score += 1
    return score



def _page_text(url: str, limit: int = 30000) -> str:
    """공지 상세 페이지의 본문 텍스트(태그 제거). 실패하면 빈 문자열."""
    res = _get(url, timeout=8)
    if res is None or res.status_code != 200:
        return ""
    raw = res.text or ""
    raw = re.sub(r"(?is)<(script|style|nav|header|footer)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = re.sub(r"\s+", " ", html.unescape(raw)).strip()
    return text[:limit]


_BOILERPLATE = ("첨부파일", "다운로드", "조회수", "게시판태그", "등록일", "미리보기", "본문 바로가기")


def _pick_quote(text: str, title: str) -> str:
    """본문에서 수치·기준이 들어간 문장을 인용문으로 뽑는다(없으면 제목)."""
    cleaned = text.replace(title[:20], " ") if title else text
    sentences = [x.strip() for x in re.split(r"(?<=[.다])\s+", cleaned) if len(x.strip()) >= 25]
    for sentence in sentences:
        if _NUMBER.search(sentence) or _DOC_NO.search(sentence):
            return _clean(sentence, 200)
    return ""


def enrich_notice(row: dict[str, str]) -> dict[str, str]:
    """공지 상세 본문을 읽어 인용문·수치·문서번호를 채운다(실패하면 원본 유지)."""
    try:
        text = _page_text(row.get("url", ""))
        if not text:
            return row
        title = row.get("title", "")
        head = title[:25] if title else ""
        at = text.find(head) if head else -1
        region = text[at:at + 6000] if at >= 0 else text[-8000:]
        quote = _pick_quote(region, title)
        # 첨부파일 안내·조회수 같은 게시판 부스러기는 인용문으로 쓰지 않는다.
        if not quote or any(word in quote for word in _BOILERPLATE):
            return row
        body = dict(row)
        body["quote"] = quote
        body["body_numbers"] = [f"{n['value']}{n['unit']}" for n in extract_numbers(quote)]
        body["doc_no"] = extract_doc_no(quote) or extract_doc_no(region[:1200])
        return body
    except Exception:  # noqa: BLE001 - 보강은 실패해도 수집을 막지 않는다
        return row


def build_fact_sheet(
    seed: str | None = None,
    *,
    api_key: str | None = None,
    offline: bool = False,
    fetchers: dict[str, Callable[[], list[dict[str, str]]]] | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any] | None:
    """수집 → 선정 → 팩트시트 dict. 쓸 만한 팩트가 3건 미만이면 None."""
    now = now or _now()
    if fetchers is not None:
        recalls = fetchers.get("recalls", lambda: [])()
        others = fetchers.get("notices", lambda: [])() + fetchers.get("haccp", lambda: [])()
    elif offline:
        recalls, others = [], []
    else:
        recalls = fetch_recalls(api_key)
        if not recalls:
            recalls = fetch_recall_web()
        others = fetch_mfds_notices() + fetch_haccp_notices()

    secrets: list[str] = []
    for row in recalls:
        secrets.extend([row.get("company", ""), row.get("product", "")])

    candidates: list[dict[str, Any]] = []
    for row in recalls:
        row = dict(row)
        for key in ("reason", "category", "product", "company", "place"):
            row[key] = _anonymized(row.get(key, ""), secrets)
        fact = _recall_fact(row, 0, seed)
        if fact:
            candidates.append(fact)
    # 수집기를 주입한 테스트에서는 네트워크 보강을 하지 않는다(결정적 실행).
    enriched = [enrich_notice(row) if (fetchers is None and idx < 3) else row
                for idx, row in enumerate(others[:40])]
    for row in enriched:
        fact = _notice_fact(row, 0, seed)
        if fact:
            candidates.append(fact)

    # 중복 제거(같은 제목·같은 사유)
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for fact in candidates:
        key = _title_key(fact["title"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(fact)

    ranked = sorted(unique, key=lambda f: _score(f, seed), reverse=True)[:MAX_FACTS]
    if len(ranked) < MIN_FACTS:
        return None
    for idx, fact in enumerate(ranked, 1):
        fact["fact_id"] = f"F{idx}"

    return {
        "pack_id": f"FS-{now.date().isoformat()}",
        "collected_at_kst": now.replace(microsecond=0).isoformat(),
        "theme": seed or "표시기준·회수사례·현장 위생",
        "seed_keyword": seed or "",
        "items": ranked,
        "sources": {
            "recall_api": bool(api_key or os.environ.get("FOODSAFETY_API_KEY") or os.environ.get("MFDS_API_KEY")),
            "recall_rows": len(recalls),
            "notice_rows": len(others),
        },
    }


def write_fact_sheet(sheet: dict[str, Any], out_dir: str | Path | None = None) -> Path:
    target = Path(out_dir) if out_dir else FACT_SHEET_DIR
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{sheet['pack_id'].replace('FS-', '')}.json"
    path.write_text(json.dumps(sheet, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "latest.json").write_text(json.dumps(sheet, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None
    if len(data["items"]) < MIN_FACTS:
        return None
    return data


def load_latest(max_age_days: int = 7, out_dir: str | Path | None = None) -> dict[str, Any] | None:
    """최신 팩트시트. 파일이 없거나 오래됐으면 None."""
    target = Path(out_dir) if out_dir else FACT_SHEET_DIR
    for name in ("latest.json",):
        sheet = _load(target / name) if (target / name).exists() else None
        if sheet:
            try:
                collected = dt.datetime.fromisoformat(sheet["collected_at_kst"])
                if collected.tzinfo is None:
                    collected = collected.replace(tzinfo=KST)
                if (_now() - collected).days <= max_age_days:
                    return sheet
            except (KeyError, ValueError):
                return None
    files = sorted([p for p in target.glob("20*.json")], key=lambda p: p.name, reverse=True) if target.exists() else []
    for path in files[:1]:
        sheet = _load(path)
        if sheet:
            return sheet
    return None


def load_for_seed(topic: str, max_age_days: int = 7, out_dir: str | Path | None = None) -> dict[str, Any] | None:
    """주제에 맞는 씨앗 키워드의 팩트시트를 우선 사용하고, 없으면 최신 것을 쓴다."""
    seed = match_seed(topic)
    sheet = load_latest(max_age_days, out_dir)
    if not sheet:
        return None
    if seed and str(sheet.get("seed_keyword", "")).upper() != seed.upper():
        # 다른 씨앗으로 만든 팩트시트라도 같은 날 수집물이면 근거로 쓸 수 있다.
        sheet = dict(sheet)
        sheet["requested_seed"] = seed
    return sheet


def fact_context(sheet: dict[str, Any] | None, limit: int = 5) -> str:
    """대본 프롬프트에 넣을 팩트시트 블록."""
    if not sheet:
        return "팩트시트가 없습니다."
    lines = [f"[팩트시트 {sheet['pack_id']} · 씨앗 키워드: {sheet.get('seed_keyword') or '없음'}]"]
    for item in sheet.get("items", [])[:limit]:
        numbers = ", ".join(f"{n['value']}{n['unit']}" for n in item.get("numbers", [])) or "없음"
        lines.append(
            "\n".join([
                f"- fact_id: {item['fact_id']} ({item['kind']})",
                f"  제목: {item['title']}",
                f"  인용문: {item['quote']}",
                f"  문서번호: {item.get('doc_no') or '없음'} / 시행일: {item.get('effective_date') or '없음'}",
                f"  수치: {numbers}",
                f"  왜 중요한가: {item.get('why_it_matters', '')}",
                f"  현장 체크: {item.get('check_point', '')}",
                f"  출처: {item.get('source_url', '')}",
            ])
        )
    return "\n".join(lines)


def next_queue_seed() -> str:
    """큐의 다음 대기 주제를 씨앗 키워드로 쓴다(큐는 폐기하지 않고 씨앗 풀로 공존)."""
    try:
        data = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    for item in data.get("topics", []):
        if item.get("status") == "pending":
            return str(item.get("topic", ""))
    return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="HACCP·식품 품질관리 팩트시트 수집")
    ap.add_argument("--seed", default="", help="씨앗 키워드(미지정 시 큐의 다음 주제)")
    ap.add_argument("--from-queue", action="store_true", help="큐의 다음 대기 주제를 씨앗으로 사용")
    ap.add_argument("--offline", action="store_true", help="네트워크 호출 없이 실행(검증용)")
    ap.add_argument("--out", default="", help="출력 디렉터리")
    ap.add_argument("--show", action="store_true", help="최신 팩트시트 요약 출력")
    args = ap.parse_args(argv)

    if args.show:
        sheet = load_latest(30, args.out or None)
        print(fact_context(sheet))
        return 0 if sheet else 1

    seed = args.seed or (next_queue_seed() if args.from_queue or not args.seed else "")
    seed = match_seed(seed) or seed
    sheet = build_fact_sheet(seed or None, offline=args.offline)
    if not sheet:
        print("[팩트시트] 쓸 만한 팩트 3건을 모으지 못했습니다. 대본은 기존 v1 근거 경로로 동작합니다.")
        return 1
    path = write_fact_sheet(sheet, args.out or None)
    print(f"[팩트시트] {path} · 팩트 {len(sheet['items'])}건 "
          f"(회수 {sheet['sources']['recall_rows']} / 공지 {sheet['sources']['notice_rows']})")
    print(fact_context(sheet))
    return 0


if __name__ == "__main__":
    sys.exit(main())
