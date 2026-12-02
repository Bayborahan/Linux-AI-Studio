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
        for eng in ("ace_step", "yue2", "minimax_music", "levo2", "heartmula", "cortiq"):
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


if __name__ == "__main__":
    unittest.main()
