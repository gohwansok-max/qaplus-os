# -*- coding: utf-8 -*-
"""QA+ 쇼츠 오디오 유틸리티 (P0).

쇼츠 파이프라인에서 반복해서 쓰는 오디오·시간 처리만 모아 둔 모듈이다.

- KST(Asia/Seoul) 기준 시각·파일명 날짜
- TTS 문두/문미 무음 트리밍 + 씬 내 문장 간 무음 상한(`silenceremove`)
- 씬 사이 여백(기본 0.15초) 계산
- 최종 마스터 음량 정규화 `loudnorm I=-14 TP=-1` (2-pass)
- BGM·SFX 자산 확인/생성, 그라디언트 밴딩 완화용 그레인 이미지 생성

렌더러(qa_hyperframes_shorts)·대본 모듈(qa_motion_shorts)·오토파일럿이 함께 쓴다.
ffmpeg/ffprobe는 CI(GitHub Actions ubuntu-latest)에 이미 설치되어 있다.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parents[1]
AUDIO_DIR = BASE_DIR / "outputs" / "audio"

KST = ZoneInfo("Asia/Seoul")

#: 씬과 씬 사이에 남기는 여백(초). TTS 무음을 잘라낸 뒤 이 값만 남긴다.
SCENE_GAP_SEC = 0.15
#: 씬 안에서 문장과 문장 사이에 허용하는 최대 무음(초). 넘는 구간은 잘라 낸다.
MAX_INTERIOR_SILENCE_SEC = 0.25
#: 무음 판정 기준. TTS 잔향·숨소리를 지우지 않도록 peak 기준 -45dB를 쓴다.
SILENCE_THRESHOLD = "-45dB"

#: YouTube 정규화 기준(-14 LUFS)에 맞춘 최종 마스터 목표값
TARGET_LUFS = -14.0
TARGET_TRUE_PEAK = -1.0
TARGET_LRA = 7.0

BGM_FILENAME = "bgm_ambient_tech.wav"
SFX_WHOOSH_FILENAME = "sfx_whoosh.wav"
SFX_POP_FILENAME = "sfx_pop.wav"


# ───────────────────────── 시각 ─────────────────────────
def kst_now() -> dt.datetime:
    """현재 시각(KST). 파일명·원장 날짜를 KST로 통일하기 위해 쓴다."""
    return dt.datetime.now(KST)


def kst_date_str() -> str:
    """KST 기준 오늘 날짜(YYYY-MM-DD)."""
    return kst_now().date().isoformat()


def kst_stamp(fmt: str = "%Y%m%d-%H%M%S") -> str:
    return kst_now().strftime(fmt)


# ───────────────────────── ffmpeg 헬퍼 ─────────────────────────
def _run(cmd: list[str], timeout: int = 600) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def probe_duration(path: str | Path) -> float:
    """미디어 길이(초). 실패하면 0.0."""
    res = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1", str(path),
    ], timeout=60)
    try:
        return max(0.0, float(res.stdout.strip()))
    except (TypeError, ValueError):
        return 0.0


def _has_audio_stream(path: str | Path) -> bool:
    res = _run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1", str(path),
    ], timeout=60)
    return "audio" in res.stdout


def _has_video_stream(path: str | Path) -> bool:
    res = _run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_type", "-of", "default=nw=1:nk=1", str(path),
    ], timeout=60)
    return "video" in res.stdout


# ───────────────────────── 무음 트리밍 ─────────────────────────
def silence_trim_filter(
    threshold: str = SILENCE_THRESHOLD,
    max_interior: float = MAX_INTERIOR_SILENCE_SEC,
) -> str:
    """문두/문미 무음 제거 + 씬 내부 무음 상한 필터 문자열.

    1) 앞쪽 무음 제거
    2) 내부 무음은 `max_interior`초까지만 남김(Edge-TTS의 1.2~1.4초 문장 경계 붕괴 방지)
    3) 뒤집어서 뒤쪽 무음 제거 후 되돌림
    """
    return (
        f"silenceremove=start_periods=1:start_duration=0:start_threshold={threshold}:detection=peak,"
        f"silenceremove=stop_periods=-1:stop_duration={max_interior:.2f}:"
        f"stop_threshold={threshold}:detection=peak,"
        "areverse,"
        f"silenceremove=start_periods=1:start_duration=0:start_threshold={threshold}:detection=peak,"
        "areverse"
    )


def trim_silence(
    src: str | Path,
    dst: str | Path | None = None,
    *,
    threshold: str = SILENCE_THRESHOLD,
    max_interior: float = MAX_INTERIOR_SILENCE_SEC,
    sample_rate: int = 48000,
) -> Path:
    """TTS 결과물의 무음을 잘라 48kHz 모노 WAV로 저장한다.

    원본이 없거나 ffmpeg가 실패하면 원본 경로를 그대로 돌려준다(렌더는 계속 진행).
    """
    src = Path(src)
    if not src.exists():
        return src
    dst = Path(dst) if dst else src.with_name(f"{src.stem}_trim.wav")
    filter_str = silence_trim_filter(threshold, max_interior)
    res = _run([
        "ffmpeg", "-y", "-v", "error", "-i", str(src),
        "-af", filter_str, "-ar", str(sample_rate), "-ac", "1",
        "-c:a", "pcm_s16le", str(dst),
    ])
    if res.returncode != 0 or not dst.exists() or dst.stat().st_size < 1024:
        print(f"  [오디오] 무음 트리밍 실패({src.name}) — 원본 사용: {res.stderr.strip()[:160]}")
        return src
    return dst


# ───────────────────────── 음량 정규화 ─────────────────────────
_LOUDNORM_JSON = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.S)


def measure_loudness(path: str | Path) -> dict[str, Any] | None:
    """ffmpeg loudnorm 측정 패스로 입력 음량을 읽는다(수정 없음)."""
    if not Path(path).exists() or not _has_audio_stream(path):
        return None
    res = _run([
        "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
        "-af", f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TRUE_PEAK}:LRA={TARGET_LRA}:print_format=json",
        "-f", "null", "-",
    ])
    match = _LOUDNORM_JSON.search(res.stderr or "")
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except ValueError:
        return None


def master_loudness(
    path: str | Path,
    *,
    target_lufs: float = TARGET_LUFS,
    target_tp: float = TARGET_TRUE_PEAK,
    target_lra: float = TARGET_LRA,
) -> dict[str, Any]:
    """최종 산출물의 음량을 YouTube 기준으로 정규화한다(2-pass loudnorm).

    MP4는 비디오를 다시 인코딩하지 않고 오디오만 AAC 192k/48kHz로 교체한다.
    오디오 파일이면 같은 확장자로 다시 쓴다. 실패하면 원본을 건드리지 않는다.
    """
    path = Path(path)
    result: dict[str, Any] = {"applied": False, "path": str(path)}
    if not path.exists() or not _has_audio_stream(path):
        result["reason"] = "no_audio_stream"
        return result

    measured = measure_loudness(path)
    if not measured:
        result["reason"] = "measure_failed"
        return result
    result["before"] = measured

    ln = (
        f"loudnorm=I={target_lufs}:TP={target_tp}:LRA={target_lra}"
        f":measured_I={measured.get('input_i')}:measured_TP={measured.get('input_tp')}"
        f":measured_LRA={measured.get('input_lra')}:measured_thresh={measured.get('input_thresh')}"
        f":offset={measured.get('target_offset')}:linear=true:print_format=json"
    )

    is_video = _has_video_stream(path)
    suffix = path.suffix.lower()
    with tempfile.TemporaryDirectory(dir=str(path.parent)) as tmpdir:
        tmp_out = Path(tmpdir) / ("mastered" + (".mp4" if is_video else (suffix or ".wav")))
        if is_video:
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(path),
                   "-map", "0:v?", "-map", "0:a:0",
                   "-c:v", "copy", "-af", ln,
                   "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                   "-movflags", "+faststart", str(tmp_out)]
        elif suffix == ".wav":
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(path), "-af", ln,
                   "-c:a", "pcm_s16le", "-ar", "48000", str(tmp_out)]
        else:
            cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(path), "-af", ln,
                   "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(tmp_out)]
        res = _run(cmd)
        if res.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size < 2048:
            result["reason"] = "loudnorm_failed"
            result["stderr"] = (res.stderr or "").strip()[:300]
            return result
        shutil.move(str(tmp_out), str(path))

    after = measure_loudness(path)
    result.update(applied=True, after=after,
                  target={"I": target_lufs, "TP": target_tp, "LRA": target_lra})
    if after:
        print(f"  [마스터] 음량 {measured.get('input_i')} → {after.get('input_i')} LUFS "
              f"(TP {measured.get('input_tp')} → {after.get('input_tp')} dBTP)")
    return result


# ───────────────────────── 자산 ─────────────────────────
def ensure_audio_assets(audio_dir: str | Path | None = None) -> dict[str, Path | None]:
    """BGM·SFX 파일이 없으면 프로시저럴 생성기로 만든다(외부 음원 미사용 → 저작권 안전)."""
    target = Path(audio_dir) if audio_dir else AUDIO_DIR
    target.mkdir(parents=True, exist_ok=True)
    files = {
        "bgm": target / BGM_FILENAME,
        "whoosh": target / SFX_WHOOSH_FILENAME,
        "pop": target / SFX_POP_FILENAME,
    }
    missing = [k for k, v in files.items() if not v.exists() or v.stat().st_size < 1024]
    if missing:
        try:
            import generate_audio_assets as gas  # 같은 scripts/ 디렉터리
            if "whoosh" in missing:
                gas.generate_whoosh()
            if "pop" in missing:
                gas.generate_pop()
            if "bgm" in missing:
                gas.generate_ambient_bgm()
        except Exception as exc:  # 자산 생성 실패는 렌더 실패로 이어지지 않는다
            print(f"  [오디오] 자산 생성 실패: {type(exc).__name__} {exc}")
    return {k: (v if v.exists() and v.stat().st_size >= 1024 else None) for k, v in files.items()}


def prepare_bgm(src: str | Path, dst: str | Path, duration: float,
                target_lufs: float = -30.0) -> Path | None:
    """BGM 루프를 영상 길이에 맞춰 늘리고, 음성 아래에서 들릴 수준으로 음량을 맞춘다.

    HyperFrames는 `data-duration`보다 미디어가 짧으면 슬롯을 미디어 길이로 줄이므로
    영상 길이만큼 늘린 트랙을 만들고, 측정 음량을 `target_lufs`(기본 −30 LUFS)에 맞춘다.
    이렇게 해야 `data-volume`이 도구 버전과 무관하게 예측 가능해진다.
    """
    src, dst = Path(src), Path(dst)
    if not src.exists() or duration <= 0:
        return None
    with tempfile.TemporaryDirectory(dir=str(dst.parent)) as tmpdir:
        looped = Path(tmpdir) / "looped.wav"
        res = _run([
            "ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(src),
            "-t", f"{float(duration):.3f}", "-ar", "48000", "-ac", "2",
            "-c:a", "pcm_s16le", str(looped),
        ], timeout=180)
        if res.returncode != 0 or not looped.exists():
            print(f"  [오디오] BGM 연장 실패 — 원본 사용: {(res.stderr or '').strip()[:120]}")
            return None
        measured = measure_loudness(looped)
        try:
            gain = float(target_lufs) - float(measured["input_i"]) if measured else 0.0
        except (KeyError, TypeError, ValueError):
            gain = 0.0
        gain = max(-24.0, min(18.0, gain))
        res = _run([
            "ffmpeg", "-y", "-v", "error", "-i", str(looped),
            "-af", f"volume={gain:.1f}dB", "-ar", "48000", "-ac", "2",
            "-c:a", "pcm_s16le", str(dst),
        ], timeout=180)
    if res.returncode != 0 or not dst.exists() or dst.stat().st_size < 2048:
        print(f"  [오디오] BGM 음량 보정 실패 — 원본 사용: {(res.stderr or '').strip()[:120]}")
        return None
    print(f"  [오디오] BGM {duration:.1f}s · 음량 {target_lufs:+.0f} LUFS 목표(gain {gain:+.1f}dB)")
    return dst


def make_grain_image(dst: str | Path, width: int = 360, height: int = 640, seed: int = 7) -> Path | None:
    """그라디언트 밴딩 완화용 미세 그레인 PNG(타일 반복용). 실패하면 None."""
    try:
        import numpy as np
        from PIL import Image
    except Exception:
        return None
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    noise = rng.integers(96, 160, size=(height, width, 1), dtype=np.uint8)
    rgb = np.repeat(noise, 3, axis=2)
    Image.fromarray(rgb, mode="RGB").save(dst, optimize=True)
    return dst


def scene_duration(audio_seconds: float, gap: float = SCENE_GAP_SEC) -> float:
    """무음을 자른 음성 길이에 씬 사이 여백만 더한 씬 길이."""
    return max(0.6, float(audio_seconds) + float(gap))


def total_duration(audio_seconds: Iterable[float], gap: float = SCENE_GAP_SEC) -> float:
    return sum(scene_duration(s, gap) for s in audio_seconds)
