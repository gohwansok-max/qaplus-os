# -*- coding: utf-8 -*-
"""Nano Banana 2(`gemini-3.1-flash-image`) 배경 스틸 생성 (P3).

씬마다 9:16 1K 세로 사진을 1장 생성하고, ffmpeg로 1080×1920으로 정규화한다.
생성에 실패한 씬은 None을 돌려주고 렌더러는 기존 그라디언트 카드로 안전하게 대체한다.

금지(프롬프트에 명시): 텍스트·로고·워터마크·얼굴 식별·CGI/일러스트 느낌.
톤: 한국 식품공장 실사, 스테인리스, 그린 에폭시 바닥, 5000~5600K.
"""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import requests

DEFAULT_MODEL = "gemini-3.1-flash-image"
DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"
MAX_STILLS = int(os.environ.get("QA_STILLS_MAX", "6"))

SCENE_DIRECTION = {
    "hook": "조금 떨어진 시점에서 공장 라인 전체가 보이는 진입 컷, 좌측에 여백",
    "stat": "계기·기록지·온도계 등 수치를 암시하는 클로즈업, 얕은 심도",
    "flow": "공정이 이어지는 라인을 따라가는 시점, 스테인리스 배관과 컨베이어",
    "compare": "두 구역이 나뉘어 보이는 시점(정리된 구역과 어수선한 구역의 대비)",
    "checklist": "작업대 위 점검 도구·클립보드·장갑이 정돈된 오버헤드 컷",
    "outro": "창가 자연광이 들어오는 조용한 공장 출구나 라인 끝, 여백이 넓은 컷",
}


def _key() -> str:
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def enabled() -> bool:
    return (os.environ.get("QA_STILLS", "1").strip().lower() not in {"0", "off", "false", "no"}) and bool(_key())


def _base_url() -> str:
    return (os.environ.get("GEMINI_API_BASE") or DEFAULT_BASE).rstrip("/")


def model_name() -> str:
    return os.environ.get("GEMINI_IMAGE_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def scene_prompt(scene: dict[str, Any], topic: str = "") -> str:
    """씬 1장에 대한 사진 프롬프트. 텍스트·로고·얼굴 금지 문구를 항상 포함한다."""
    direction = SCENE_DIRECTION.get(str(scene.get("type", "")), SCENE_DIRECTION["flow"])
    headline = str(scene.get("headline") or scene.get("title") or scene.get("takeaway") or topic)[:60]
    return (
        "Create one vertical 9:16 photorealistic documentary still for a Korean food quality-control short video.\n"
        f"Scene direction: {direction}.\n"
        f"Mood subject (do not render as text): {headline}\n"
        "Tone: real Korean food factory interior, worn stainless-steel equipment, glossy green epoxy floor, "
        "clean 5000-5600K LED lighting, light steam or water sheen, natural depth. "
        "No people, or if equipment needs a human presence, only gloved hands with faces fully out of frame. "
        "No text, letters, numbers, labels, signage, logos, watermarks, UI, charts, infographic, cartoon, CGI, "
        "3D render, showroom, futurologistic lab, or identifiable faces. "
        "Leave the lower third visually calm and slightly darker for captions."
    )


def extract_image(payload: Any) -> tuple[bytes, str]:
    for candidate in (payload or {}).get("candidates", []) or []:
        for part in (candidate.get("content") or {}).get("parts", []) or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"]), inline.get("mimeType") or "image/png"
    raise RuntimeError("Gemini 이미지 응답에서 이미지 데이터를 찾지 못했습니다.")


def normalize_image(src: str | Path, dst: str | Path, width: int = 1080, height: int = 1920) -> bool:
    """9:16 1080×1920으로 크롭·스케일하고 JPEG로 저장한다."""
    res = subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,"
               f"crop={width}:{height},format=yuvj420p",
        "-q:v", "2", str(dst),
    ], capture_output=True, text=True, timeout=120)
    return res.returncode == 0 and Path(dst).exists() and Path(dst).stat().st_size > 4096


def generate_still(scene: dict[str, Any], topic: str, out_path: str | Path) -> bool:
    """씬 1장 생성. 실패하면 False(예외를 올리지 않는다)."""
    key = _key()
    if not key:
        return False
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prompt = scene_prompt(scene, topic)
    url = f"{_base_url()}/models/{model_name()}:generateContent"
    payloads = [
        {"contents": [{"parts": [{"text": prompt}]}],
         "generationConfig": {"responseModalities": ["TEXT", "IMAGE"],
                              "imageConfig": {"aspectRatio": "9:16", "imageSize": "1K"}}},
        # imageConfig를 모르는 모델/엔드포인트 대비 2차 시도
        {"contents": [{"parts": [{"text": prompt}]}],
         "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}},
    ]
    for body in payloads:
        try:
            res = requests.post(url, json=body, timeout=int(os.environ.get("QA_STILLS_TIMEOUT", "120")),
                                headers={"x-goog-api-key": key, "Content-Type": "application/json"})
        except requests.RequestException as exc:
            print(f"  [스틸] 요청 실패: {type(exc).__name__}")
            continue
        if res.status_code == 429:
            print("  [스틸] Gemini 할당량 초과(429) — 이번 편은 그라디언트 카드로 렌더합니다.")
            raise RuntimeError("quota")
        if res.status_code != 200:
            continue
        try:
            raw, _mime = extract_image(res.json())
        except (RuntimeError, ValueError):
            continue
        with tempfile.TemporaryDirectory(dir=str(out_path.parent)) as tmpdir:
            tmp = Path(tmpdir) / "raw.png"
            tmp.write_bytes(raw)
            if normalize_image(tmp, out_path):
                return True
    print(f"  [스틸] 생성 실패 — 씬은 그라디언트 카드로 대체합니다 ({scene.get('type')})")
    return False


def generate_scene_stills(
    scenes: list[dict[str, Any]],
    topic: str,
    out_dir: str | Path,
    *,
    max_stills: int | None = None,
    name_prefix: str = "still",
) -> list[str | None]:
    """씬 순서와 같은 길이의 파일명 목록을 돌려준다(실패한 씬은 None)."""
    if not enabled():
        return [None] * len(scenes)
    out_dir = Path(out_dir)
    limit = MAX_STILLS if max_stills is None else max_stills
    results: list[str | None] = []
    made = 0
    for idx, scene in enumerate(scenes, 1):
        if made >= limit:
            results.append(None)
            continue
        digest = hashlib.sha256(f"{topic}|{scene.get('type')}|{scene.get('headline') or scene.get('title')}"
                                .encode("utf-8")).hexdigest()[:8]
        name = f"{name_prefix}_{idx:02d}_{digest}"
        path = out_dir / f"{name}.jpg"
        if path.exists() and path.stat().st_size > 4096:
            results.append(path.name)
            made += 1
            continue
        try:
            ok = generate_still(scene, topic, path)
        except RuntimeError:
            results.extend([None] * (len(scenes) - len(results)))
            break
        if ok:
            results.append(path.name)
            made += 1
        else:
            results.append(None)
    print(f"  [스틸] 배경 이미지 {made}/{len(scenes)}장 생성")
    return results[: len(scenes)]


def cleanup_stills(out_dir: str | Path, names: list[str | None]) -> None:
    for name in names:
        if name:
            (Path(out_dir) / name).unlink(missing_ok=True)


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser(description="씬 배경 스틸 단발 생성 테스트")
    ap.add_argument("--topic", default="CCP 기록")
    ap.add_argument("--type", default="hook")
    ap.add_argument("--out", default="stills/test.jpg")
    args = ap.parse_args()
    ok = generate_still({"type": args.type, "headline": args.topic}, args.topic, args.out)
    print(json.dumps({"ok": ok, "path": args.out if ok else None}, ensure_ascii=False))
    if not ok:
        raise SystemExit(1)
