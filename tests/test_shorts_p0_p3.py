# -*- coding: utf-8 -*-
"""P0~P3 쇼츠 파이프라인 단위 테스트.

외부 API(Claude/Gemini/식약처)는 호출하지 않는다. 네트워크·ffmpeg·이미지 생성기는
모두 주입 또는 로컬 생성으로 대체해 CI에서 결정적으로 돈다.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


aud = _load("qa_shorts_audio")
tts = _load("qa_tts_gemini")
facts_mod = _load("qa_fact_sheet")
stills = _load("qa_stills")
hf = _load("qa_hyperframes_shorts")
motion = _load("qa_motion_shorts")

HAS_FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)


class CaptionTests(unittest.TestCase):
    def test_chunks_respect_limit_and_increase(self):
        caps = motion._captions("첫 문장은 여기서 끝납니다. 두 번째 문장은 조금 더 길게 이어집니다.", 300)
        self.assertTrue(caps)
        for cap in caps:
            self.assertLessEqual(len(cap["text"]), 18)
            self.assertGreaterEqual(cap["end"], cap["start"])
        starts = [c["start"] for c in caps]
        self.assertEqual(starts, sorted(starts))
        self.assertGreaterEqual(caps[0]["start"], 5)  # lead frames

    def test_single_long_sentence_is_split(self):
        caps = motion._captions("가" * 10 + " " + "나" * 10 + " " + "다" * 10, 200)
        self.assertGreaterEqual(len(caps), 2)


class HtmlTests(unittest.TestCase):
    SCENES = [
        {"type": "hook", "duration": 5.0, "headline": "기록의 빈칸", "sub": "판정 칸", "narration": "일지에 시각만 있고 판정이 없습니다.",
         "captions": [{"text": "일지에 시각만 있고", "start": 5, "end": 60}, {"text": "판정이 없습니다", "start": 60, "end": 120}]},
        {"type": "stat", "duration": 5.0, "headline": "85℃", "value": "85℃", "caption": "중심온도", "narration": "중심온도 85℃를 확인합니다.",
         "captions": [{"text": "중심온도 85℃를", "start": 5, "end": 70}]},
        {"type": "checklist", "duration": 5.0, "headline": "오늘 점검", "items": ["측정", "판정"], "narration": "측정과 판정을 함께 남기세요.",
         "captions": [{"text": "측정과 판정을", "start": 5, "end": 60}]},
    ]

    def test_write_html_contains_p0_p3_markup(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = hf.write_html(
                [dict(s) for s in self.SCENES], "테스트 주제",
                ["assets/s1.wav", "assets/s2.wav", None],
                bgm="assets/bgm.wav", sfx={"whoosh": "assets/whoosh.wav", "pop": "assets/pop.wav"},
                stills=["still_01.jpg", None, None], grain="grain.png", out_dir=tmp,
            )
            html_text = Path(out).read_text(encoding="utf-8")
        self.assertIn('class="cap-row"', html_text)
        self.assertIn('class="w"', html_text)
        self.assertIn("Pretendard", html_text)
        self.assertIn("letter-spacing:-0.01em", html_text)
        self.assertIn('id="bgm-bed"', html_text)
        self.assertIn("data-fx-carve=", html_text)
        self.assertIn('id="sfx-whoosh-2"', html_text)
        self.assertIn('id="sfx-whoosh-3"', html_text)   # whoosh on every scene after the first
        self.assertIn('id="sfx-pop-2"', html_text)      # pop on stat scene
        self.assertIn('class="still clip"', html_text)
        self.assertIn("scale:1.06", html_text)          # Ken Burns
        self.assertIn('<div id="scrim"' if False else 'class="scrim"', html_text)
        self.assertIn('data-duration="15.000"', html_text)
        self.assertIn("track-index", html_text)

    def test_carve_json_is_valid_after_unescape(self):
        import html as html_mod
        with tempfile.TemporaryDirectory() as tmp:
            out = hf.write_html([dict(s) for s in self.SCENES], "t",
                                ["assets/s1.wav", "assets/s2.wav", None], bgm="assets/bgm.wav", out_dir=tmp)
            text = Path(out).read_text(encoding="utf-8")
        attr = text.split('data-fx-carve="', 1)[1].split('"', 1)[0]
        carve = json.loads(html_mod.unescape(attr))
        self.assertTrue(carve["enabled"])
        self.assertEqual(carve["sources"], ["voiceover"])
        self.assertIn('<hf-audio-group id="voiceover"', text)
        self.assertIn('data-audio-group="voiceover"', text)

    def test_render_command_has_p0_flags(self):
        cmd = hf.render_command(Path("out.mp4"))
        self.assertIn("--crf", cmd)
        self.assertEqual(cmd[cmd.index("--crf") + 1], "16")
        self.assertEqual(cmd[cmd.index("--max-bitrate") + 1], "8M")
        self.assertIn("portrait", cmd)


class AudioTests(unittest.TestCase):
    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg 필요")
    def test_trim_silence_removes_edges_and_caps_interior(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            silence = tmp / "s.wav"
            tone = tmp / "t.wav"
            _ffmpeg("-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "1.2", "-c:a", "pcm_s16le", str(silence))
            _ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=1.0", "-af", "volume=0.3",
                    "-ar", "48000", "-ac", "1", str(tone))
            joined = tmp / "joined.wav"
            _ffmpeg("-i", str(silence), "-i", str(tone), "-i", str(silence),
                    "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[o]", "-map", "[o]",
                    "-ar", "48000", "-ac", "1", str(joined))
            self.assertAlmostEqual(aud.probe_duration(joined), 3.2, delta=0.2)
            out = aud.trim_silence(joined, tmp / "trim.wav")
            self.assertLess(aud.probe_duration(out), 1.3)
            self.assertGreater(aud.probe_duration(out), 0.85)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg 필요")
    def test_master_loudness_hits_youtube_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "in.wav"
            _ffmpeg("-f", "lavfi", "-i", "sine=frequency=320:duration=3",
                    "-af", "volume=0.25", "-ar", "48000", "-ac", "2", str(src))
            result = aud.master_loudness(src)
            self.assertTrue(result["applied"], result)
            after = result.get("after") or {}
            self.assertAlmostEqual(float(after["input_i"]), -14.0, delta=1.5)
            self.assertLessEqual(float(after["input_tp"]), -0.5)

    def test_scene_duration_uses_gap(self):
        self.assertAlmostEqual(aud.scene_duration(3.0), 3.15, places=3)
        self.assertAlmostEqual(aud.total_duration([1.0, 2.0]), 3.30, places=3)

    def test_kst_helpers(self):
        self.assertEqual(len(aud.kst_date_str()), 10)
        self.assertEqual(aud.kst_now().tzinfo.key, "Asia/Seoul")


class TtsTests(unittest.TestCase):
    def test_engine_selection_and_availability(self):
        old = os.environ.get("QA_TTS")
        old_key = os.environ.get("GEMINI_API_KEY")
        try:
            os.environ.pop("QA_TTS", None)
            self.assertEqual(tts.requested_engine(), "gemini")
            os.environ["QA_TTS"] = "edge"
            self.assertEqual(tts.requested_engine(), "edge")
            os.environ.pop("GEMINI_API_KEY", None)
            self.assertFalse(tts.is_available())
            os.environ["GEMINI_API_KEY"] = "test-key"
            self.assertTrue(tts.is_available())
        finally:
            if old is None:
                os.environ.pop("QA_TTS", None)
            else:
                os.environ["QA_TTS"] = old
            if old_key is None:
                os.environ.pop("GEMINI_API_KEY", None)
            else:
                os.environ["GEMINI_API_KEY"] = old_key

    def test_payload_schema_and_style(self):
        body = tts._payload("문장입니다.", tts.scene_style("compare"), "Kore", "gemini-3.8-flash-tts")
        self.assertEqual(body["model"], "gemini-3.8-flash-tts")
        self.assertEqual(body["response_format"], {"type": "audio"})
        annotation = body["input"][0]["content"][0]["annotations"][0]
        self.assertEqual(annotation["type"], "speech_metadata")
        self.assertIn("cautionary", annotation["style"])
        self.assertEqual(body["generation_config"]["speech_config"], [{"voice": "Kore"}])

    def test_parse_audio_from_rest_steps(self):
        import base64
        payload = {"steps": [{"content": [{"type": "audio", "data": base64.b64encode(b"RIFFxxxx").decode()}]}]}
        raw, mime = tts.parse_audio(payload)
        self.assertEqual(raw, b"RIFFxxxx")
        self.assertEqual(mime, "audio/wav")
        with self.assertRaises(RuntimeError):
            tts.parse_audio({"steps": []})

    def test_apply_speech_tags_only_after_first_sentence(self):
        self.assertEqual(tts.apply_speech_tags("첫 문장. 둘째 문장."), "첫 문장. <short pause> 둘째 문장.")
        self.assertEqual(tts.apply_speech_tags("태그 없는 한 문장"), "태그 없는 한 문장")

    def test_cost_estimate(self):
        self.assertAlmostEqual(tts.estimate_cost_usd(55), 55 * 25 / 1_000_000 * 9.0, places=6)


class FactSheetTests(unittest.TestCase):
    def _fetchers(self):
        return {
            "recalls": lambda: [
                {"kind": "recall", "company": "가나다식품", "product": "가나다 사과주스",
                 "category": "음료류", "reason": "가나다 사과주스 세균수 기준 초과(5,000,000 CFU/g)", "grade": "2등급",
                 "date": "2026-12-10", "place": "", "url": "https://www.foodsafetykorea.go.kr/portal/recall/recallList.do"},
                {"kind": "recall", "company": "라마바공장", "product": "라마바 김치",
                 "category": "김치류", "reason": "라마바 김치 보존료 검출(0.12 g/kg)", "grade": "1등급",
                 "date": "2026-12-09", "place": "", "url": "https://www.foodsafetykorea.go.kr/"},
            ],
            "notices": lambda: [
                {"kind": "notice", "title": "식품의 기준 및 규격 일부개정고시 제2026-60호 (시행 2026.12.30)",
                 "url": "https://www.mfds.go.kr/brd/m_74/view.do?seq=1"},
                {"kind": "report", "title": "가공식품 표시기준 점검 결과 발표", "url": "https://www.mfds.go.kr/brd/m_99/view.do?seq=2"},
            ],
            "haccp": lambda: [
                {"kind": "haccp_notice", "title": "2026년 HACCP 심사 주요 지적사례 안내",
                 "url": "https://www.haccp.or.kr/board/noticeView.do?seq=3"},
            ],
        }

    def test_build_fact_sheet_schema_and_anonymization(self):
        sheet = facts_mod.build_fact_sheet("회수", fetchers=self._fetchers())
        self.assertIsNotNone(sheet)
        self.assertGreaterEqual(len(sheet["items"]), 3)
        ids = [i["fact_id"] for i in sheet["items"]]
        self.assertEqual(ids, [f"F{n}" for n in range(1, len(ids) + 1)])
        blob = json.dumps(sheet, ensure_ascii=False)
        self.assertNotIn("가나다식품", blob)
        self.assertNotIn("라마바공장", blob)
        self.assertIn("A사", blob)
        for item in sheet["items"]:
            self.assertTrue(item["quote"])
            self.assertTrue(item["title"])
            self.assertIn("check_point", item)

    def test_write_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            sheet = facts_mod.build_fact_sheet("CCP", fetchers=self._fetchers())
            path = facts_mod.write_fact_sheet(sheet, tmp)
            self.assertTrue(Path(path).exists())
            loaded = facts_mod.load_latest(7, tmp)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["pack_id"], sheet["pack_id"])
            context = facts_mod.fact_context(loaded)
            self.assertIn("fact_id: F1", context)

    def test_insufficient_facts_returns_none(self):
        sheet = facts_mod.build_fact_sheet("회수", fetchers={"recalls": lambda: [], "notices": lambda: [], "haccp": lambda: []})
        self.assertIsNone(sheet)

    def test_numbers_and_doc_no(self):
        self.assertEqual(facts_mod.extract_doc_no("식약처고시 제2026-60호"), "제2026-60호")
        nums = facts_mod.extract_numbers("중심온도 85℃에서 3분 이상", "가열")
        self.assertIn({"label": "가열", "value": "85", "unit": "℃"}, nums)


GOOD_SCRIPT = {
    "badge": "표시기준",
    "scenes": [
        {"type": "hook", "kicker": "회수 2건", "headline": "같은 사유가\n반복됩니다", "sub": "음료류 회수 사례",
         "narration": "이번 주 음료류 회수 2건이 모두 같은 세균수 초과 사유였습니다. 같은 항목이 반복됩니다.", "fact_ids": ["F1"]},
        {"type": "stat", "label": "회수 사유", "value": "5,000,000 CFU", "caption": "기준 초과",
         "narration": "세균수 5,000,000 CFU 기준을 넘기면 회수 2등급으로 분류되고 판매가 곧바로 중지됩니다.", "fact_ids": ["F1"]},
        {"type": "flow", "title": "이탈 확인 순서", "steps": ["측정값 확인", "판정 기록", "격리 조치"],
         "narration": "중심온도 85℃ 기록이 있으면 판정과 격리 조치까지 같은 줄에 함께 남겨야 합니다.", "fact_ids": ["F2"]},
        {"type": "compare", "title": "기록 비교", "bad": {"label": "흔한 실수", "items": ["시각만 기록", "판정 칸 공란"]},
         "good": {"label": "이렇게", "items": ["측정값과 판정", "조치와 확인"]},
         "narration": "시각만 적힌 일지와 판정까지 적힌 일지는 같은 심사 자리에서 결론이 갈립니다.", "fact_ids": ["F3"]},
        {"type": "checklist", "title": "오늘 점검", "items": ["측정값", "판정", "조치"],
         "narration": "오늘 점검할 것은 측정값, 판정, 조치 세 칸이 모두 채워졌는지입니다.", "fact_ids": ["F2"]},
        {"type": "outro", "takeaway": "판정 칸을 먼저 채우세요",
         "narration": "세 칸을 채우고 최신 고시와 사업장 관리계획서를 확인하세요.", "fact_ids": ["F3"]},
    ],
}

FACTS = [
    {"fact_id": "F1", "title": "음료류 회수", "quote": "세균수 기준 초과(5,000,000 CFU/g)", "numbers": [{"value": "5,000,000", "unit": "CFU"}]},
    {"fact_id": "F2", "title": "가열 공정", "quote": "중심온도 85℃ 이상", "numbers": [{"value": "85", "unit": "℃"}]},
    {"fact_id": "F3", "title": "심사 지적사례", "quote": "판정 칸 공란 3건", "numbers": [{"value": "3", "unit": "건"}]},
]


class ValidatorV2Tests(unittest.TestCase):
    SOURCES = [{"title": "식약처 보도자료", "snippet": "세균수 5,000,000 CFU 기준 초과, 중심온도 85℃",
                "url": "https://www.mfds.go.kr/"}]

    def _validate(self, script, facts=FACTS):
        diag = []
        out = motion.validate_script(script, self.SOURCES, "", diag, facts)
        return out, diag

    def test_good_script_passes(self):
        out, diag = self._validate(json.loads(json.dumps(GOOD_SCRIPT)))
        self.assertIsNotNone(out, diag)
        self.assertEqual(out["cited_facts"], ["F1", "F2", "F3"])
        self.assertEqual(out["scenes"][0]["fact_ids"], ["F1"])

    def test_missing_fact_ids_rejected(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        script["scenes"][1].pop("fact_ids")
        out, diag = self._validate(script)
        self.assertIsNone(out)
        self.assertIn("fact_ids_missing", diag)

    def test_unknown_fact_id_rejected(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        script["scenes"][0]["fact_ids"] = ["F9"]
        out, diag = self._validate(script)
        self.assertIsNone(out)
        self.assertIn("fact_id_unknown", diag)

    def test_number_not_in_cited_facts_rejected(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        script["scenes"][1]["narration"] = "세균수 7,700,000 CFU 기준을 넘기면 회수 2등급입니다."
        out, diag = self._validate(script)
        self.assertIsNone(out)
        self.assertIn("number_not_in_facts", diag)

    def test_cliche_repetition_rejected(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        script["scenes"][2]["narration"] = "중요합니다. 중심온도 85℃ 기록을 확인하세요. 철저히 남기세요."
        out, diag = self._validate(script)
        self.assertIsNone(out)
        self.assertIn("cliche_repetition", diag)

    def test_screen_copy_rejected(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        script["scenes"][2]["title"] = "측정값 확인 판정 기록 격리 조치"
        script["scenes"][2]["narration"] = "측정값 확인 판정 기록 격리 조치를 85℃ 기준으로 하세요."
        script["scenes"][3]["headline"] = ""
        script["scenes"][3]["title"] = "시각만 적힌 일지와 판정까지 적힌 일지"
        out, diag = self._validate(script)
        self.assertIsNone(out)
        self.assertIn("screen_copies_narration", diag)

    def test_v1_mode_unchanged_without_facts(self):
        script = json.loads(json.dumps(GOOD_SCRIPT))
        for scene in script["scenes"]:
            scene.pop("fact_ids", None)
        out, diag = self._validate(script, facts=None)
        self.assertIsNotNone(out, diag)
        self.assertEqual(out["cited_facts"], [])


class StillTests(unittest.TestCase):
    def test_disabled_without_key(self):
        old = os.environ.pop("GEMINI_API_KEY", None)
        try:
            self.assertFalse(stills.enabled())
            with tempfile.TemporaryDirectory() as tmp:
                names = stills.generate_scene_stills([{"type": "hook"}], "주제", tmp)
                self.assertEqual(names, [None])
        finally:
            if old is not None:
                os.environ["GEMINI_API_KEY"] = old

    def test_prompt_blocks_text_and_faces(self):
        prompt = stills.scene_prompt({"type": "hook", "headline": "CCP 기록"}, "CCP")
        self.assertIn("9:16", prompt)
        self.assertIn("No text", prompt)
        self.assertIn("identifiable faces", prompt)
        self.assertIn("lower third", prompt)

    @unittest.skipUnless(HAS_FFMPEG, "ffmpeg 필요")
    def test_normalize_image_to_1080x1920(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = tmp / "src.png"
            Image.new("RGB", (1024, 1024), (30, 60, 90)).save(src)
            dst = tmp / "out.jpg"
            self.assertTrue(stills.normalize_image(src, dst))
            with Image.open(dst) as img:
                self.assertEqual(img.size, (1080, 1920))


if __name__ == "__main__":
    unittest.main(verbosity=2)
