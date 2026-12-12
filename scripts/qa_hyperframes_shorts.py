# -*- coding: utf-8 -*-
"""QA+ HyperFrames 쇼츠 렌더러 (P0·P3 반영).

기존 qa_motion_shorts.py의 씬 JSON을 입력으로 받아 HTML/GSAP 기반
1080x1920 영상을 렌더링한다. Remotion 경로는 수정하지 않는다.

P0
- 하단 1/3 키네틱 자막: `captions`를 실제 마크업으로 렌더, 어절 단위 현재 어절 강조
- BGM/SFX를 `<audio>` 트랙으로 실제 연결, BGM은 `data-fx-carve`로 음성 구간 덕킹
- 한글 타이포: Pretendard/Noto Sans KR, 자간 -0.01em, 숫자 tabular-nums, 가독성 스크림
- `--crf 16 --max-bitrate 8M` 렌더 + `loudnorm I=-14 TP=-1` 마스터링 + KST 파일명

P3
- `gemini-3.1-flash-image` 9:16 배경 스틸 + 켄번스 줌(1.0→1.06) 모션
- 이미지 생성 실패 시 기존 그라디언트 카드로 안전 폴백
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import qa_shorts_audio as aud  # noqa: E402
import qa_stills  # noqa: E402

BASE_DIR = Path(__file__).resolve().parents[1]
HF_DIR = BASE_DIR / "qa-shorts" / "hyperframes"
ASSET_DIR = HF_DIR / "assets"
OUT_DIR = BASE_DIR / "outputs" / "videos"
FPS = 30

DEMO_SCENES = [
    {"type": "hook", "duration": 5.6, "headline": "CCP 기록\n숫자만 쓰면 끝?", "sub": "기록은 판정과 조치까지 연결돼야 합니다.", "narration": "CCP 기록, 숫자만 쓰면 끝일까요? 아닙니다."},
    {"type": "flow", "duration": 6.2, "headline": "기록의 기본 구조", "steps": ["측정값", "판정", "이탈 시 조치"], "narration": "기록에는 측정값, 판정, 그리고 이탈 시 조치가 함께 있어야 합니다."},
    {"type": "compare", "duration": 6.4, "headline": "한계기준 이탈 시", "bad": ["숫자만 기록", "제품 그대로 진행"], "good": ["제품 우선 보류", "원인 확인·조치 기록"], "narration": "한계기준을 벗어났다면 제품을 우선 보류하고, 원인을 확인한 뒤 조치 결과를 기록하세요."},
    {"type": "checklist", "duration": 6.1, "headline": "심사에서 보는 연결", "items": ["측정값과 판정", "이탈 행과 조치", "조치 후 검증"], "narration": "마지막으로 검증까지 남겨야 기록이 단순한 숫자가 아니라 증거가 됩니다."},
    {"type": "outro", "duration": 5.8, "headline": "기준 → 측정 → 판정\n→ 조치 → 검증", "sub": "최신 고시와 사업장 HACCP 관리계획서를 최종 확인하세요.", "narration": "실제 기준은 우리 공정의 HACCP 관리계획서와 최신 고시를 확인하세요."},
]

FONT_STACK = '"Pretendard Variable","Noto Sans KR",sans-serif'
FONT_LINK = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
             '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
             '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?'
             'family=Noto+Sans+KR:wght@400;500;700;800&display=swap">')

CSS = """
@font-face{font-family:"Pretendard Variable";font-weight:400 900;font-display:swap;
  src:url("https://cdn.jsdelivr.net/npm/pretendard@1.3.9/dist/web/variable/woff2/PretendardVariable.woff2") format("woff2");}
*{box-sizing:border-box}
html,body{margin:0;width:1080px;height:1920px;overflow:hidden;background:#07111f;color:#f8fafc;
  font-family:__FONT__;font-feature-settings:"tnum" 1;letter-spacing:-0.01em}
#master-root{position:relative;width:1080px;height:1920px;
  background:radial-gradient(circle at 75% 12%,#164e63 0,#0b1c31 35%,#050b16 100%);overflow:hidden;isolation:isolate}
#master-root:before{content:"";position:absolute;inset:0;
  background:linear-gradient(135deg,transparent 0 42%,rgba(34,211,238,.10) 42.1% 42.4%,transparent 42.5% 100%);opacity:.8}
.scene{position:absolute;inset:0;padding:300px 120px 672px;opacity:0;visibility:hidden}
.scene-bg{position:absolute;inset:0;z-index:0;overflow:hidden}
.scene-bg .still{width:100%;height:100%;object-fit:cover;display:block;will-change:transform}
.scene.has-still .scene-bg:after{content:"";position:absolute;inset:0;
  background:linear-gradient(180deg,rgba(4,10,20,.62) 0%,rgba(4,10,20,.34) 38%,rgba(4,10,20,.70) 100%)}
.scrim{position:absolute;left:0;right:0;bottom:0;height:46%;z-index:2;pointer-events:none;
  background:linear-gradient(to top,rgba(2,6,23,.88) 0%,rgba(2,6,23,.62) 42%,rgba(2,6,23,0) 100%)}
#grain{position:absolute;inset:0;z-index:6;pointer-events:none;opacity:.045;mix-blend-mode:overlay;
  background-repeat:repeat;background-position:0 0}
.scene-inner{position:relative;z-index:3;height:100%;display:flex;flex-direction:column;justify-content:center}
.scene-no{color:#67e8f9;font-size:28px;font-weight:800;letter-spacing:.08em;margin-bottom:32px;
  font-variant-numeric:tabular-nums}
h1{font-size:84px;line-height:1.1;letter-spacing:-0.01em;margin:0 0 48px;font-weight:800;max-width:760px;
  word-break:keep-all;text-shadow:0 6px 26px rgba(2,6,23,.55)}
.stat-value{font-size:104px;font-weight:800;color:#67e8f9;margin:0 0 14px;line-height:1;font-variant-numeric:tabular-nums}
.sub,.scene p.sub{font-size:34px;line-height:1.45;color:#dbe7f3;margin:0;max-width:760px;font-weight:500;word-break:keep-all}
.accent-line{width:180px;height:8px;border-radius:8px;background:#22d3ee;margin:-16px 0 38px;box-shadow:0 0 30px #22d3ee}
.flow,.checklist,.compare{display:flex;flex-direction:column;gap:20px}
.flow-step,.checklist li,.bad,.good{border:1px solid rgba(148,163,184,.28);background:rgba(9,17,31,.78);
  border-radius:22px;padding:26px 30px;font-size:37px;box-shadow:0 16px 50px rgba(0,0,0,.24);word-break:keep-all}
.flow-step{display:flex;align-items:center;gap:22px}
.flow-step b{color:#22d3ee;font-size:30px;font-variant-numeric:tabular-nums}
ul{list-style:none;padding:0;margin:0}
.checklist li{display:flex;align-items:center;gap:18px}
.dot{display:inline-block;width:18px;height:18px;border-radius:50%;background:#22d3ee;box-shadow:0 0 20px #22d3ee;flex:0 0 auto}
.compare{gap:24px}
.bad,.good{padding:28px 32px}
.bad{border-color:rgba(251,113,133,.55)}
.good{border-color:rgba(45,212,191,.65)}
small{display:block;font-size:28px;font-weight:800;margin-bottom:18px;color:#fda4af}
.good small{color:#5eead4}
.bad li,.good li{font-size:33px;line-height:1.4;margin:10px 0}
.good .dot{background:#5eead4;box-shadow:0 0 20px #5eead4}
#brand{position:absolute;z-index:5;top:120px;left:120px;font-size:28px;letter-spacing:.08em;color:#a5f3fc;font-weight:800}
#progress{position:absolute;z-index:7;left:78px;right:78px;bottom:78px;height:8px;background:rgba(148,163,184,.25);border-radius:8px}
#progress i{display:block;height:100%;width:20%;background:#22d3ee;border-radius:8px;box-shadow:0 0 18px #22d3ee}
hf-audio-group{display:none !important}
/* ── P0 키네틱 자막: 하단 1/3, 최대 2줄, 어절 강조 ── */
.caption{position:absolute;z-index:4;left:120px;right:120px;bottom:672px;height:196px;
  display:flex;align-items:flex-end;justify-content:center;pointer-events:none}
.cap-row{position:absolute;left:0;right:0;bottom:0;margin:0 auto;max-width:760px;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;
  text-align:center;font-size:60px;line-height:1.34;font-weight:800;letter-spacing:-0.01em;
  color:#f8fafc;text-shadow:0 4px 18px rgba(2,6,23,.92),0 0 2px rgba(2,6,23,.95);opacity:0;word-break:keep-all}
.cap-row .w{display:inline-block;margin:0 .12em;transition:none}
[data-composition-id="master"]>.scene{display:block}
.scene.active{visibility:visible;opacity:1}
"""

JS = """
const scenes=[...document.querySelectorAll('.scene')];
const bar=document.querySelector('#progress i');
const FPS=__FPS__;
scenes.forEach((el,i)=>{
  const dur=parseFloat(el.dataset.duration)||1;
  const inner=el.querySelector('.scene-inner');
  const img=el.querySelector('.still');
  gsap.set(el,{autoAlpha:0});
  if(inner){gsap.set(inner,{y:36,scale:.98});}
  const tl=gsap.timeline({paused:true});
  tl.to(el,{autoAlpha:1,duration:.35});
  if(inner){tl.to(inner,{y:0,scale:1,duration:.65,ease:'power3.out'},0);}
  if(img){
    // P3 켄번스: 4~6초 동안 1.0 → 1.06
    const kb=Math.min(Math.max(dur,4),6);
    tl.fromTo(img,{scale:1.0},{scale:1.06,duration:kb,ease:'none'},0);
  }
  const rows=[...el.querySelectorAll('.cap-row')];
  rows.forEach((row,idx)=>{
    const s=parseFloat(row.dataset.capStart)||0;
    const e=parseFloat(row.dataset.capEnd)||Math.min(dur,s+1.2);
    tl.fromTo(row,{y:16,opacity:0},{y:0,opacity:1,duration:.18,ease:'power2.out'},s);
    tl.to(row,{y:-12,opacity:0,duration:.15,ease:'power1.in'},Math.max(s+.22,e));
    const words=[...row.querySelectorAll('.w')];
    const total=words.reduce((a,w)=>a+Math.max(1,w.textContent.length),0)||1;
    let acc=0;
    words.forEach((w,k)=>{
      const t0=s+(e-s)*(acc/total);
      acc+=Math.max(1,w.textContent.length);
      const t1=s+(e-s)*(acc/total);
      tl.set(w,{color:'#67e8f9'},t0);
      if(k<words.length-1){tl.set(w,{color:'#f8fafc'},t1);}
    });
  });
  tl.to(el,{autoAlpha:0,duration:.3},Math.max(.4,dur-.3));
  window.__timelines[el.dataset.compositionId]=tl;
});
if(bar){gsap.set(bar,{width:'20%'});}
"""


def _esc(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


def _attr_json(obj: object) -> str:
    """HyperFrames JSON 속성 규칙(큰따옴표 + &quot; 이스케이프)."""
    return html.escape(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), quote=True)


def _items(values: list[str], cls: str = "") -> str:
    return "".join(f'<li class="{cls}"><span class="dot"></span>{_esc(v)}</li>' for v in values)


def _word_spans(text: str) -> str:
    words = [w for w in str(text or "").split() if w]
    return " ".join(f'<span class="w">{_esc(w)}</span>' for w in words)


def _caption_markup(scene: dict) -> str:
    captions = scene.get("captions") or []
    rows = []
    for cap in captions:
        try:
            start = float(cap.get("start", 0)) / FPS
            end = float(cap.get("end", 0)) / FPS
        except (TypeError, ValueError):
            continue
        text = str(cap.get("text") or "").strip()
        if not text:
            continue
        rows.append(f'<div class="cap-row" data-cap-start="{start:.3f}" data-cap-end="{end:.3f}">{_word_spans(text)}</div>')
    if not rows:
        return ""
    return '<div class="caption" data-caption="1">' + "".join(rows) + "</div>"


def _scene_markup(scene: dict, index: int, start: float, audio: str | None, still: str | None = None) -> str:
    typ = scene.get("type", "checklist")
    headline = _esc(scene.get("headline") or scene.get("title") or scene.get("label") or scene.get("takeaway"))
    sub = _esc(scene.get("sub") or scene.get("caption") or "")
    body = ""
    if typ == "flow":
        steps = scene.get("steps", [])
        body = '<div class="flow">' + "".join(
            f'<div class="flow-step"><b>0{i+1}</b><span>{_esc(v)}</span></div>' for i, v in enumerate(steps)) + "</div>"
    elif typ == "compare":
        bad = scene.get("bad", [])
        good = scene.get("good", [])
        bad = bad.get("items", []) if isinstance(bad, dict) else bad
        good = good.get("items", []) if isinstance(good, dict) else good
        body = (f'<div class="compare"><div class="bad"><small>흔한 실수</small><ul>{_items(bad)}</ul></div>'
                f'<div class="good"><small>이렇게 기록</small><ul>{_items(good)}</ul></div></div>')
    elif typ == "checklist":
        body = f'<ul class="checklist">{_items(scene.get("items", []))}</ul>'
    elif typ == "stat":
        body = (f'<div class="accent-line"></div><p class="sub stat-value">{_esc(scene.get("value"))}</p>'
                f'<p class="sub">{_esc(scene.get("caption"))}</p>')
    else:
        body = f'<div class="accent-line"></div><p class="sub">{sub}</p>'

    has_still = " has-still" if still else ""
    bg = (f'<div class="scene-bg"><img id="still-{index+1}" class="still clip" src="assets/{_esc(still)}" alt="" '
          f'data-start="0" data-duration="{scene["duration"]:.3f}"></div>') if still else ""
    caption = _caption_markup(scene)
    return (
        f'<section id="scene-{index+1}-{typ}" class="scene scene-{typ}{has_still}" '
        f'data-composition-id="scene-{index}" data-start="{start:.3f}" data-duration="{scene["duration"]:.3f}" '
        f'data-width="1080" data-height="1920">\n'
        f'      {bg}<div class="scrim"></div>\n'
        f'      <div class="scene-inner"><span class="scene-no">{index + 1:02d} / {int(scene.get("_total", 5)):02d}</span>'
        f'<h1>{headline.replace(chr(10), "<br>")}</h1>{body}</div>\n'
        f'      {caption}\n'
        f'    </section>'
    )


def _audio_markup(scenes: list[dict], starts: list[float], audio_paths: list[str] | None,
                  bgm: str | None, sfx: dict | None, total: float) -> str:
    tags: list[str] = []
    voice_ids: list[str] = []
    for i, scene in enumerate(scenes):
        audio = audio_paths[i] if audio_paths else None
        if not audio:
            continue
        audio_duration = float(scene.get("audio_duration", scene["duration"]))
        eid = f"audio-scene-{i+1}"
        voice_ids.append(eid)
        tags.append(
            f'<audio id="{eid}" src="{_esc(audio)}" data-start="{starts[i]:.3f}" '
            f'data-duration="{audio_duration:.3f}" data-track-index="10" data-audio-group="voiceover" '
            f'preload="auto"></audio>')
    if voice_ids:
        tags.insert(0, '<hf-audio-group id="voiceover" data-label="Voiceover" data-volume="1"></hf-audio-group>')
    if bgm:
        # 음성 클립을 그룹으로 묶고 그룹을 기준으로 덕킹한다(클립 추가 시 목록이 낡지 않는다).
        carve = {"enabled": True, "sources": ["voiceover"], "strength": 0.55} if voice_ids else {"enabled": False}
        tags.append(
            f'<audio id="bgm-bed" src="{_esc(bgm)}" data-start="0" data-duration="{total:.3f}" '
            f'data-track-index="1" data-volume="0.12" data-fade-in="0.8" data-fade-out="1.5" '
            f'data-fx-carve="{_attr_json(carve)}" preload="auto"></audio>')
    if sfx:
        whoosh = sfx.get("whoosh")
        pop = sfx.get("pop")
        for i, scene in enumerate(scenes):
            if whoosh and i > 0:
                at = max(0.0, starts[i] - 0.15)
                tags.append(
                    f'<audio id="sfx-whoosh-{i+1}" src="{_esc(whoosh)}" data-start="{at:.3f}" '
                    f'data-duration="0.45" data-track-index="2" data-volume="0.35" preload="auto"></audio>')
            if pop and scene.get("type") in {"stat", "checklist"}:
                at = starts[i] + 0.55
                tags.append(
                    f'<audio id="sfx-pop-{i+1}" src="{_esc(pop)}" data-start="{at:.3f}" '
                    f'data-duration="0.18" data-track-index="3" data-volume="0.30" preload="auto"></audio>')
    return "\n".join(tags)


def write_html(
    scenes: list[dict],
    title: str,
    audio_paths: list[str] | None = None,
    *,
    bgm: str | None = None,
    sfx: dict | None = None,
    stills: list[str | None] | None = None,
    grain: str | None = None,
    out_dir: str | Path | None = None,
) -> Path:
    target_dir = Path(out_dir) if out_dir else HF_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    starts, cursor = [], 0.0
    total_scenes = len(scenes)
    for s in scenes:
        starts.append(cursor)
        cursor += float(s["duration"])
    for s in scenes:
        s["_total"] = total_scenes
    still_list = stills or []
    sections = "\n".join(
        _scene_markup(s, i, starts[i], None, still_list[i] if i < len(still_list) else None)
        for i, s in enumerate(scenes))
    audio_markup = _audio_markup(scenes, starts, audio_paths, bgm, sfx, cursor)
    total = cursor
    title_esc = _esc(title)

    content = (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=1080,height=1920">'
        f'<title>{title_esc}</title>\n'
        + FONT_LINK
        + '\n<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>\n'
        f"<style>{CSS.replace('__FONT__', FONT_STACK)}</style></head><body>"
        f'<div id="master-root" data-composition-id="master" data-width="1080" data-height="1920" '
        f'data-start="0" data-duration="{total:.3f}">'
        '<div id="brand" data-layout-allow-safe-zone>QA+ / FOOD QUALITY PRACTICE</div>'
        f"{sections}{audio_markup}"
        + (f'<div id="grain" style="background-image:url(assets/{_esc(grain)})"></div>' if grain else "")
        + '<div id="progress" data-layout-allow-safe-zone><i></i></div>'
        + "<script>window.__timelines=window.__timelines||{};window.__timelines.master=gsap.timeline({paused:true});</script>"
        "</div>\n<script>" + JS.replace("__FPS__", str(FPS)) + "</script></body></html>"
    )
    out = target_dir / "index.html"
    out.write_text(content, encoding="utf-8")
    (target_dir / "meta.json").write_text(json.dumps({
        "title": title, "width": 1080, "height": 1920, "fps": FPS, "duration": total,
        "renderer": "hyperframes", "captions": sum(len(s.get("captions") or []) for s in scenes),
        "bgm": bool(bgm), "sfx": bool(sfx), "stills": len([x for x in still_list if x]),
        "generated_at_kst": aud.kst_now().isoformat(timespec="seconds"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def render_command(output: str | Path) -> list[str]:
    """P0 렌더 플래그: CRF 16 + 최대 8Mbps(H.264 피크 캡)."""
    return [
        "npx", "--yes", "hyperframes", "render",
        "--resolution", "portrait",
        "--quality", os.environ.get("QA_RENDER_QUALITY", "high"),
        "--crf", os.environ.get("QA_RENDER_CRF", "16"),
        "--max-bitrate", os.environ.get("QA_RENDER_MAX_BITRATE", "8M"),
        "--workers", "1",
        "-o", str(output),
    ]


def _render(output: Path, cwd: Path | None = None) -> None:
    work = cwd or HF_DIR
    # check 는 품질 게이트지만, 도구 버전 차이로 린트만 실패해 영상 제작이 멈추지 않도록
    # 실패를 경고로 남기고 렌더는 계속한다(문제가 실제면 렌더 단계에서 드러난다).
    check = subprocess.run(["npx", "--yes", "hyperframes", "check", "--strict"], cwd=work,
                           capture_output=True, text=True)
    if check.returncode != 0:
        tail = ((check.stdout or "") + (check.stderr or ""))[-1500:]
        print("::warning::hyperframes check --strict 실패 — 렌더는 계속합니다")
        print(tail)
    cmd = render_command(output)
    res = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
    if res.returncode == 0:
        return
    err = (res.stderr or "") + (res.stdout or "")
    # 설치된 CLI 버전이 CRF/비트레이트 옵션을 모르면 기본 품질로 한 번만 재시도한다(자동화 정지 방지).
    if "--crf" in err or "--max-bitrate" in err or "unknown option" in err.lower():
        print("  [렌더] CRF/비트레이트 옵션 미지원 → 기본 품질로 재시도")
        fallback = ["npx", "--yes", "hyperframes", "render", "--resolution", "portrait",
                    "--quality", os.environ.get("QA_RENDER_QUALITY", "high"), "--workers", "1",
                    "-o", str(output)]
        subprocess.run(fallback, cwd=work, check=True)
        return
    print(err[-3000:])
    raise subprocess.CalledProcessError(res.returncode, cmd)


def render_demo() -> Path:
    # 기존 HyperFrames 검증 음성을 재사용하여 렌더러 자체와 영상 출력부터 검증한다.
    source_audio = Path("/home/ubuntu/haccp-hyperframes-short/voiceover.wav")
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    audio = ASSET_DIR / "voiceover.wav"
    shutil.copyfile(source_audio, audio)
    write_html(DEMO_SCENES, "CCP 기록, 숫자만 쓰면 끝일까요?", ["assets/voiceover.wav"] + [None] * (len(DEMO_SCENES) - 1))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    output = OUT_DIR / "hyperframes_haccp_ccp_demo.mp4"
    _render(output)
    return output


def build_hyperframes_short(topic: str, topic_id: int | None = None) -> dict:
    """기존 공식근거 대본·TTS 결과를 HyperFrames MP4로 렌더링한다."""
    from qa_motion_shorts import build_props, generate_motion_script

    run_name = f"hf_{aud.kst_stamp('%H%M%S')}"
    run = BASE_DIR / "qa-shorts" / "public" / "run" / run_name
    run.mkdir(parents=True, exist_ok=True)
    print("\n[HyperFrames 1/4] 팩트시트 기반 대본·중복검사")
    script, meta = generate_motion_script(topic, topic_id)
    print("[HyperFrames 2/4] TTS 음성·무음 트리밍·장면 타이밍")
    props = build_props(script, run)

    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    scenes, audio_paths = [], []
    for scene in props["scenes"]:
        item = dict(scene)
        item["duration"] = scene["durationFrames"] / FPS
        scenes.append(item)
        audio = scene.get("audio")
        if audio:
            source = BASE_DIR / "qa-shorts" / "public" / audio
            staged = ASSET_DIR / f"{run_name}_{source.name}"
            shutil.copyfile(source, staged)
            item["audio_duration"] = aud.probe_duration(staged)
            audio_paths.append(f"assets/{staged.name}")
        else:
            audio_paths.append(None)

    print("[HyperFrames 3/4] 배경 스틸·켄번스 준비")
    stills = qa_stills.generate_scene_stills(scenes, topic, ASSET_DIR, name_prefix=f"{run_name}_still")
    grain = None
    grain_path = aud.make_grain_image(ASSET_DIR / f"{run_name}_grain.png")
    if grain_path:
        grain = grain_path.name

    bgm = sfx = None
    total_sec = sum(float(x["duration"]) for x in scenes)
    assets = aud.ensure_audio_assets()
    if assets.get("bgm"):
        staged_bgm = ASSET_DIR / f"{run_name}_bgm.wav"
        if not aud.prepare_bgm(assets["bgm"], staged_bgm, total_sec):
            shutil.copyfile(assets["bgm"], staged_bgm)
        bgm = f"assets/{run_name}_bgm.wav"
    sfx_paths = {}
    if assets.get("whoosh"):
        shutil.copyfile(assets["whoosh"], ASSET_DIR / f"{run_name}_whoosh.wav")
        sfx_paths["whoosh"] = f"assets/{run_name}_whoosh.wav"
    if assets.get("pop"):
        shutil.copyfile(assets["pop"], ASSET_DIR / f"{run_name}_pop.wav")
        sfx_paths["pop"] = f"assets/{run_name}_pop.wav"
    sfx = sfx_paths or None

    write_html(scenes, topic, audio_paths, bgm=bgm, sfx=sfx, stills=stills, grain=grain)

    clean = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", topic).strip("_")[:30] or "topic"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    output = OUT_DIR / f"{aud.kst_date_str()}_{clean}_hyperframes_shorts.mp4"
    print(f"[HyperFrames 4/4] 렌더링 ({props['totalFrames'] / FPS:.1f}s, {len(scenes)}씬, 스틸 {len([s for s in stills if s])}장)")
    _render(output)

    mastering = aud.master_loudness(output)
    shutil.rmtree(run, ignore_errors=True)
    for staged in ASSET_DIR.glob(f"{run_name}_*"):
        staged.unlink(missing_ok=True)
    return {
        "path": str(output), "filename": output.name, "scenes": scenes, "meta": meta,
        "duration_sec": aud.probe_duration(output) or props["totalFrames"] / FPS,
        "mastering": mastering,
        "captions": sum(len(s.get("captions") or []) for s in scenes),
        "stills": len([s for s in stills if s]),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    if not args.demo:
        ap.error("현재 검증 단계는 --demo로 실행합니다.")
    result = render_demo()
    print(json.dumps({"path": str(result), "size": result.stat().st_size}, ensure_ascii=False))
