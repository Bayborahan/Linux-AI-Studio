import os
import wave
import tempfile
import unittest
import numpy as np
from core.music.audio_utils import inspect_audio_quality
from core.music.prompt_adapter import (
    analyze_lyrics_duration_fit,
    detect_prompt_conflicts,
)


def _write_wav(path: str, samples_f32: np.ndarray, sr: int = 44100):
    pcm16 = np.clip(samples_f32 * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())


class TestMusicQualityAndAnalysis(unittest.TestCase):
    def test_audio_qa_gate_healthy_silent_and_clipped(self):
        sr = 16000
        t = np.linspace(0, 2.0, sr * 2, endpoint=False, dtype=np.float32)

        with tempfile.TemporaryDirectory() as td:
            healthy = os.path.join(td, "ok.wav")
            _write_wav(healthy, 0.35 * np.sin(2 * np.pi * 440.0 * t), sr=sr)
            qa_ok = inspect_audio_quality(healthy)
            self.assertTrue(qa_ok["ok"])
            self.assertEqual(qa_ok["issue"], "")
            self.assertGreater(qa_ok["rms"], 0.1)
            self.assertAlmostEqual(qa_ok["duration_sec"], 2.0, places=1)

            silent = os.path.join(td, "silent.wav")
            _write_wav(silent, np.zeros_like(t), sr=sr)
            qa_sil = inspect_audio_quality(silent)
            self.assertFalse(qa_sil["ok"])
            self.assertEqual(qa_sil["issue"], "silent")

            clipped = os.path.join(td, "clipped.wav")
            _write_wav(clipped, np.ones_like(t), sr=sr)
            qa_clip = inspect_audio_quality(clipped)
            self.assertFalse(qa_clip["ok"])
            self.assertEqual(qa_clip["issue"], "clipped")

    def test_lyrics_duration_fit_detects_tight_and_balanced(self):
        long_lyrics = "[Verse 1]\n" + "\n".join(
            f"Walking down the neon highway under electric rain line {i}" for i in range(28)
        )
        fit_tight = analyze_lyrics_duration_fit("synthwave, 110 bpm", long_lyrics, target_dur=60, bpm=110)
        self.assertEqual(fit_tight["status"], "tight")
        self.assertGreater(fit_tight["recommended_sec"], 120)

        fit_ok = analyze_lyrics_duration_fit("synthwave, 110 bpm", long_lyrics, target_dur=fit_tight["recommended_sec"], bpm=110)
        self.assertEqual(fit_ok["status"], "ok")

    def test_prompt_conflict_detector(self):
        # BPM mismatch
        c1 = detect_prompt_conflicts("uplifting trance, 140 bpm", "", bpm=90, vocal_mode="instrumental")
        self.assertTrue(any(c["code"] == "bpm_mismatch" for c in c1))

        # Instrumental + lyrics
        c2 = detect_prompt_conflicts("deep house", "[Verse]\nSing this melody loudly tonight", vocal_mode="instrumental")
        self.assertTrue(any(c["code"] == "instrumental_with_lyrics" for c in c2))

        # Vocal gender mismatch
        c3 = detect_prompt_conflicts("rock ballad, male vocals", "[Verse]\nHello world", vocal_mode="female")
        self.assertTrue(any(c["code"] == "vocal_gender_mismatch" for c in c3))

        # Clean consistent prompt has no warnings
        c4 = detect_prompt_conflicts("melodic techno, 126 bpm, instrumental", "[Intro]\n\n[Drop]\n\n[Outro]", bpm=126, vocal_mode="instrumental", target_dur=120)
        self.assertEqual([c for c in c4 if c["severity"] == "warn"], [])


if __name__ == "__main__":
    unittest.main()
