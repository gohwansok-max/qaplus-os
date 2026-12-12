# -*- coding: utf-8 -*-
"""Gemini 3.8 Flash TTS 모듈 (P1).

낭독문(`text`)과 씬별 연기 지시(`speech_metadata.style`)를 분리해서 보내고,
인라인 태그(`<short pause>` / `<breath>`)로 문장 사이 호흡을 넣는다.
키가 없거나 호출이 실패하면 호출부가 edge-tts로 안전하게 폴백한다.

REST 계약(2026-12-12 확인, Gemini 3.8 TTS)
------------------------------------------
POST {GEMINI_API_BASE}/interactions
  {
    "model": "gemini-3.8-flash-tts",
    "input": [{"type": "user_input", "content": [{
        "type": "text",
        "text": "낭독문",
        "annotations": [{"type": "speech_metadata", "style": "clear, instructional, steady"}]
    }]}],
    "response_format": {"type": "audio"},
    "generation_config": {"speech_config": [{"voice": "Kore"}]}
  }
응답의 base64 오디오는 `steps[].content[].data`(REST) 또는 `output_audio.data`(SDK)에 있다.
unary 요청의 기본 출력은 24kHz 모노 WAV(`audio/wav`)다.

이 모듈은 ffmpeg로 48kHz 모노 WAV로 변환해 돌려준다. 후속 무음 트리밍·마스터링은
`qa_shorts_audio.py`가 맡는다.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import requests

DEFAULT_MODEL = "gemini-3.8-flash-tts"
DEFAULT_VOICE = "Kore"
DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"

#: 씬 타입별 고정 연기 지시(design: 2026-12-12)
SCENE_STYLE = {
    "hook": "calm but arresting, slight urgency",
    "stat": "matter-of-fact, precise, steady",
    "flow": "clear, instructional, steady",
    "compare": "matter-of-fact, mildly cautionary",
    "checklist": "clear, practical, encouraging",
    "outro": "warm, reassuring",
    "default": "clear, instructional, steady",
}

#: 전용 목소리 설계 문구(참고: Voice design으로 voice_... 를 만들어 QA_TTS_VOICE_ID로 넘긴다)
VOICE_DESIGN_PROMPT = (
    "40대 후반 한국 남성, 20년 현장 품질관리 경력, 낮고 안정된 톤, "
    "과장 없이 또렷하게, 사무실이 아니라 공장 안에서 말하는 느낌"
)

# 2026-12-31까지 단가(입력 $0.50/1M, 오디오 출력 $9.00/1M, 25토큰/초)
OUTPUT_USD_PER_MILLION_TOKENS = float(os.environ.get("QA_TTS_USD_PER_MTOK", "9.0"))
TOKENS_PER_SECOND = 25.0


def _api_key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def _base_url() -> str:
    return (os.environ.get("GEMINI_API_BASE") or DEFAULT_BASE).rstrip("/")


def model_name() -> str:
    return os.environ.get("QA_TTS_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def voice_name() -> str:
    return (os.environ.get("QA_TTS_VOICE_ID") or os.environ.get("QA_TTS_GEMINI_VOICE") or DEFAULT_VOICE).strip()


def requested_engine() -> str:
    """`QA_TTS` 해석: gemini(기본) | edge | auto. 미지정은 gemini."""
    value = (os.environ.get("QA_TTS") or "gemini").strip().lower()
    if value in {"edge", "edge-tts", "edgetts"}:
        return "edge"
    if value in {"auto", "gemini", "gemini-tts", ""}:
        return "gemini"
    return "gemini"


def is_available() -> bool:
    """Gemini TTS를 실제로 호출할 수 있는 상태인가(키 존재)."""
    return bool(_api_key())


def tags_enabled() -> bool:
    """인라인 호흡 태그 지원 여부. auto면 3.8 계열에서만 켠다."""
    value = (os.environ.get("QA_TTS_TAGS") or "auto").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return "3.8" in model_name()


def apply_speech_tags(text: str) -> str:
    """첫 문장 뒤에 짧은 호흡 태그 1개만 넣는다(길이 증가·태그 노출 위험 최소화)."""
    text = (text or "").strip()
    if not text:
        return text
    for idx, char in enumerate(text):
        if char in ".?!" and idx < len(text) - 1:
            head, tail = text[: idx + 1], text[idx + 1:].lstrip()
            return f"{head} <short pause> {tail}"
    return text


def scene_style(scene_type: str | None) -> str:
    return SCENE_STYLE.get((scene_type or "default").lower(), SCENE_STYLE["default"])


def _payload(text: str, style: str, voice: str, model: str) -> dict[str, Any]:
    return {
        "model": model,
        "input": [{
            "type": "user_input",
            "content": [{
                "type": "text",
                "text": text,
                "annotations": [{"type": "speech_metadata", "style": style}],
            }],
        }],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }


def parse_audio(payload: Any) -> tuple[bytes, str]:
    """interactions 응답에서 (오디오 바이트, mime)을 꺼낸다. 실패하면 RuntimeError."""
    if isinstance(payload, dict):
        # SDK 편의 속성과 동일한 위치(REST: steps[].content[].data)
        direct = payload.get("output_audio") or payload.get("outputAudio")
        if isinstance(direct, dict) and direct.get("data"):
            return base64.b64decode(direct["data"]), direct.get("mime_type") or direct.get("mimeType") or "audio/wav"
        for step in payload.get("steps") or []:
            if not isinstance(step, dict):
                continue
            for block in step.get("content") or []:
                if not isinstance(block, dict):
                    continue
                data = block.get("data") or block.get("inline_data") or block.get("inlineData")
                if isinstance(data, dict) and data.get("data"):
                    return (base64.b64decode(data["data"]),
                            data.get("mime_type") or data.get("mimeType") or "audio/wav")
                if isinstance(data, str) and data:
                    return base64.b64decode(data), "audio/wav"
        # generateContent 폴백 응답
        for candidate in payload.get("candidates") or []:
            for part in (candidate.get("content") or {}).get("parts") or []:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline and inline.get("data"):
                    return base64.b64decode(inline["data"]), inline.get("mimeType", "audio/wav")
    raise RuntimeError("Gemini TTS 응답에서 오디오 데이터를 찾지 못했습니다.")


def _write_audio(raw: bytes, mime: str, out_path: Path) -> None:
    """응답 오디오를 48kHz 모노 WAV로 저장한다."""
    suffix = ".pcm" if "l16" in mime.lower() else ".wav"
    with tempfile.TemporaryDirectory(dir=str(out_path.parent)) as tmpdir:
        src = Path(tmpdir) / f"raw{suffix}"
        src.write_bytes(raw)
        cmd = ["ffmpeg", "-y", "-v", "error", "-f", "s16le" if suffix == ".pcm" else "wav",
               "-ar", "24000", "-ac", "1", "-i", str(src)] if suffix == ".pcm" else [
            "ffmpeg", "-y", "-v", "error", "-i", str(src)]
        cmd += ["-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(out_path)]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if res.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 2048:
        raise RuntimeError((res.stderr or "Gemini TTS 오디오 변환 실패").strip()[:300])


def synthesize(
    text: str,
    out_path: str | Path,
    *,
    scene_type: str | None = None,
    style: str | None = None,
    voice: str | None = None,
) -> dict[str, Any]:
    """Gemini TTS로 한 씬을 합성한다. 실패하면 RuntimeError(호출부가 edge-tts로 폴백)."""
    text = (text or "").strip()
    if not text:
        raise RuntimeError("빈 낭독문")
    key = _api_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY 없음")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    spoken = apply_speech_tags(text) if tags_enabled() else text
    model = model_name()
    body = _payload(spoken, style or scene_style(scene_type), voice or voice_name(), model)
    url = f"{_base_url()}/interactions"
    last_error = ""
    for attempt in (1, 2):
        try:
            res = requests.post(
                url, json=body, timeout=int(os.environ.get("QA_TTS_TIMEOUT", "120")),
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            )
        except requests.RequestException as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            continue
        if res.status_code == 200:
            raw, mime = parse_audio(res.json())
            _write_audio(raw, mime, out_path)
            return {"engine": "gemini", "model": model, "voice": voice or voice_name(),
                    "style": body["input"][0]["content"][0]["annotations"][0]["style"],
                    "tagged": spoken != text, "bytes": out_path.stat().st_size}
        last_error = f"HTTP {res.status_code}: {res.text[:200]}"
        if res.status_code in (400, 401, 403, 404):
            break  # 재시도해도 같은 결과 → 바로 edge-tts 폴백
    raise RuntimeError(last_error or "Gemini TTS 호출 실패")


def estimate_cost_usd(audio_seconds: float) -> float:
    """오디오 길이로 출력 토큰 비용을 추정한다(입력 토큰은 무시할 수준)."""
    tokens = max(0.0, float(audio_seconds)) * TOKENS_PER_SECOND
    return tokens / 1_000_000.0 * OUTPUT_USD_PER_MILLION_TOKENS


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Gemini 3.8 Flash TTS 단발 테스트")
    ap.add_argument("text")
    ap.add_argument("--out", default="tts_test.wav")
    ap.add_argument("--scene", default="hook")
    ap.add_argument("--voice", default=None)
    args = ap.parse_args()
    info = synthesize(args.text, args.out, scene_type=args.scene, voice=args.voice)
    print(json.dumps(info, ensure_ascii=False, indent=2))
