import unittest
from core.music.prompt_adapter import (
    compile_prompt_for_engine,
    classify_vocal_intent,
    detect_vocal_language,
    translate_offline_music_terms,
)


class TestMusicPromptAdapter(unittest.TestCase):
    def test_offline_tr_translation_leaves_english_intact(self):
        en = "90s uplifting trance, 138 bpm, punchy kick, supersaw lead"
        self.assertEqual(translate_offline_music_terms(en), en)

        tr = "karanlık tekno, derin bas, enstrümantal"
        translated = translate_offline_music_terms(tr)
        self.assertIn("dark techno", translated)
        self.assertIn("deep sub-bass", translated)
        self.assertIn("instrumental", translated)

    def test_detect_vocal_language(self):
        self.assertEqual(detect_vocal_language("[Instrumental]"), "unknown")
        self.assertEqual(detect_vocal_language("[Verse]\nGecenin sessiz rüzgarı kalbimde eser"), "tr")
        self.assertEqual(detect_vocal_language("[Chorus]\nThrough the night I feel the light in my heart"), "en")
        self.assertEqual(detect_vocal_language("[Verse]\n夜空に光る星を見上げて"), "ja")

    def test_classify_vocal_intent(self):
        self.assertEqual(classify_vocal_intent("deep house", "", vocal_mode="instrumental"), "instrumental")
        self.assertEqual(classify_vocal_intent("ballad", "[Verse]\nHello world", vocal_mode="female"), "female")
        self.assertEqual(classify_vocal_intent("cinematic choir", "", vocal_mode="auto"), "choir")

    def test_raw_prompt_mode_does_not_mutate_inputs(self):
        raw_p = "karanlık tekno, ham istem"
        raw_l = "[Intro]\nÖzel ham sözler"
        out = compile_prompt_for_engine("ace_step", {
            "prompt": raw_p,
            "lyrics": raw_l,
            "raw_prompt": True,
            "vocal_mode": "female",
        })
        self.assertEqual(out["prompt"], raw_p)
        self.assertEqual(out["lyrics"], raw_l)
        self.assertFalse(out["use_cot_caption"])

    def test_all_engines_compile_cleanly(self):
        for eng in ("ace_music", "ace_step", "yue2", "minimax_music", "levo2", "heartmula", "cortiq"):
            with self.subTest(engine=eng):
                res = compile_prompt_for_engine(eng, {
                    "prompt": "melodic techno, atmospheric pads, 126 bpm",
                    "lyrics": "",
                    "vocal_mode": "instrumental",
                    "fidelity": 50,
                    "creativity": 50,
                    "duration": 120,
                    "model_path": "model-turbo.gguf",
                })
                self.assertTrue(res["is_instrumental"])
                self.assertGreater(res["cfg_dit"], 0)
                self.assertGreater(res["temperature"], 0)
                self.assertEqual(res["bpm"], 126)

    def test_ace_music_v1_flash_bundle_missing_incompatible_and_engine_registration(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        from core.engine_installer import ENGINES_CATALOG, MUSIC_ENGINE_IDS, infer_required_engines_for_model
        from core.media_bundle_analyzer import analyze_media_bundle
        from core.music.library import inspect_music_bundle
        from core.music.engine import MusicEngineManager, NATIVE_MUSIC_BINS
        from core.music.prompt_adapter import describe_engine_params

        self.assertIn("ace_music", ENGINES_CATALOG)
        self.assertIn("ace_music", MUSIC_ENGINE_IDS)
        self.assertIn("ace_music", NATIVE_MUSIC_BINS)
        self.assertEqual(
            infer_required_engines_for_model("music", "Serveurperso/ACE-Music-V1-Flash-GGUF", "ACE-Music-V1-Flash-dit-Q8_0.gguf"),
            ["ace_music"],
        )
        self.assertEqual(
            infer_required_engines_for_model("music", "Serveurperso/ACE-Step-1.5-GGUF", "acestep-v15-turbo-Q8_0.gguf"),
            ["ace_step"],
        )
        self.assertIn("ACE Music Flash", describe_engine_params("ace_music", 50, 50))

        with tempfile.TemporaryDirectory() as td:
            d = Path(td) / "ACE-Music-V1-Flash-GGUF"
            d.mkdir()
            dit = d / "ACE-Music-V1-Flash-dit-Q8_0.gguf"
            lm = d / "ACE-Music-V1-Flash-lm-Q8_0.gguf"
            dec = d / "ACE-Music-V1-Flash-decoder-F32.gguf"
            ss = d / "SheetSage2-Q8_0.gguf"
            mert = d / "MERT-v2-FullSong-Q8_0.gguf"
            for f in (dit, lm, dec, ss, mert):
                f.write_bytes(b"FAKE")

            # 1) Tam paket: hazır, eksik yok, roller kusursuz ayrılmış
            full_b = analyze_media_bundle(
                str(d),
                [
                    (str(dit), 3_200_000_000),
                    (str(lm), 2_090_000_000),
                    (str(dec), 724_000_000),
                    (str(ss), 106_000_000),
                    (str(mert), 902_000_000),
                ],
                category="music",
                model_folder="ACE-Music-V1-Flash-GGUF",
            )
            self.assertEqual(full_b["family_id"], "ace_music")
            self.assertEqual(full_b["missing_components"], [])
            ins = inspect_music_bundle(full_b)
            self.assertEqual(ins["engine_key"], "ace_music")
            self.assertTrue(ins["is_ready"])
            self.assertEqual([x["filename"] for x in ins["main_files"]], ["ACE-Music-V1-Flash-dit-Q8_0.gguf"])
            self.assertEqual([x["filename"] for x in ins["lm_files"]], ["ACE-Music-V1-Flash-lm-Q8_0.gguf"])
            self.assertEqual([x["filename"] for x in ins["codec_files"]], ["ACE-Music-V1-Flash-decoder-F32.gguf"])
            self.assertEqual(len(ins["encoder_files"]), 2)

            # 2) Eksik dosya denetimi: yalnızca DiT varken LM + Decoder eksik raporlanmalı
            part_b = analyze_media_bundle(
                str(d),
                [(str(dit), 3_200_000_000)],
                category="music",
                model_folder="ACE-Music-V1-Flash-GGUF",
            )
            miss_keys = [m["key"] for m in part_b["missing_components"]]
            self.assertIn("ace_music_lm", miss_keys)
            self.assertIn("ace_music_decoder", miss_keys)

            # 3) Uyumsuz dosya denetimi: ACE-Step 1.5 VAE dosyası ACE Music klasöründe uyumsuz işaretlenmeli
            bad_vae = d / "vae-BF16.gguf"
            bad_vae.write_bytes(b"BAD")
            mixed_b = analyze_media_bundle(
                str(d),
                [(str(dit), 3_200_000_000), (str(lm), 2_090_000_000), (str(bad_vae), 322_000_000)],
                category="music",
                model_folder="ACE-Music-V1-Flash-GGUF",
            )
            by_name = {f["filename"]: f for f in mixed_b["files"]}
            self.assertFalse(by_name["vae-BF16.gguf"]["compatible"])
            self.assertIn("ace_music_decoder", [m["key"] for m in mixed_b["missing_components"]])

            # 4) AceMusicRunnerMixin CLI komutu doğrulaması
            mgr = MusicEngineManager()
            captured_cmds = []
            captured_reqs = []

            def _fake_stream(cmd, env, cwd, tag, bp, sp, lbl, detect_vae=False):
                captured_cmds.append(list(cmd))
                if "--request" in cmd:
                    req_p = Path(cmd[cmd.index("--request") + 1])
                    captured_reqs.append(json.loads(req_p.read_text(encoding="utf-8")))
                if "--out" in cmd:
                    out_p = Path(cmd[cmd.index("--out") + 1])
                    # Küçük geçerli WAV yaz
                    import wave
                    with wave.open(str(out_p), "wb") as wf:
                        wf.setnchannels(2)
                        wf.setsampwidth(2)
                        wf.setframerate(48000)
                        wf.writeframes(b"\x00\x10" * 4800)
                return 0, ["done"]

            fake_bin = d / "am-synth"
            fake_bin.write_bytes(b"#!/bin/sh\n")
            done_events = []
            mgr.generation_finished.connect(lambda ok, msg: done_events.append((ok, msg)))
            with mock.patch.object(mgr, "_get_help_text", return_value="--lm --dit --decoder --request --out --device --steps --seed --lm-seed --low-vram"), \
                 mock.patch.object(mgr, "_pick_best_output_format", return_value=("wav", ".wav")), \
                 mock.patch.object(mgr, "_run_subprocess_stream", side_effect=_fake_stream), \
                 mock.patch("core.music.runners.acemusic.get_music_output_dir", return_value=d / "out"):
                (d / "out").mkdir()
                mgr._run_acemusic_pipeline(fake_bin, "vulkan", {
                    "model_path": str(dit),
                    "lm_path": str(lm),
                    "codec_path": str(dec),
                    "folder_path": str(d),
                    "prompt": "energetic synthwave, 124 bpm",
                    "lyrics": "[verse]\nNeon nights",
                    "steps": 30,
                    "seed": 42,
                    "lm_seed": 7,
                    "batch_count": 1,
                }, 0.0)
            self.assertEqual(len(captured_cmds), 1)
            cmd0 = captured_cmds[0]
            self.assertIn("--lm", cmd0)
            self.assertIn(str(lm), cmd0)
            self.assertIn("--dit", cmd0)
            self.assertIn(str(dit), cmd0)
            self.assertIn("--decoder", cmd0)
            self.assertIn(str(dec), cmd0)
            self.assertEqual(captured_reqs[0]["seed"], 42)
            self.assertEqual(captured_reqs[0]["lm_seed"], 7)
            self.assertEqual(captured_reqs[0]["steps"], 30)
            self.assertTrue(done_events and done_events[0][0], done_events)


if __name__ == "__main__":
    unittest.main()
