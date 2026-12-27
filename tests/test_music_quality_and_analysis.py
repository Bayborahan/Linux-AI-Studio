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

    def test_live_stem_mixer_byte_alignment_smooth_gain_and_soft_limiter(self):
        from core.music.stem_mixer import LiveStemMixer, soft_limit_stereo

        # 1) Soft limiter: <= 0.88 birebir şeffaf, > 1.5 aşırı kazançta sert kırpma yerine pürüzsüz sınırlama + NaN koruması
        x = np.array([[0.25, -0.5], [2.5, -3.0], [np.nan, np.inf]], dtype=np.float32)
        lim = soft_limit_stereo(x)
        self.assertAlmostEqual(float(lim[0, 0]), 0.25, places=5)
        self.assertAlmostEqual(float(lim[0, 1]), -0.5, places=5)
        self.assertTrue(0.90 < float(lim[1, 0]) <= 0.991)
        self.assertTrue(-0.991 <= float(lim[1, 1]) < -0.90)
        self.assertEqual(float(lim[2, 0]), 0.0)
        self.assertTrue(np.isfinite(lim).all())

        # 2) LiveStemMixer readData(maxlen) ASLA maxlen'i aşmamalı ve HER ZAMAN 4 bayt katı döndürmeli
        mixer = LiveStemMixer()
        sr = 44100
        t = np.linspace(0, 1.0, sr, endpoint=False, dtype=np.float32)
        tone = np.stack([0.8 * np.sin(2 * np.pi * 440.0 * t), 0.8 * np.sin(2 * np.pi * 440.0 * t)], axis=1)
        mixer._stems = {"vocals": tone.copy(), "bass": tone.copy(), "drums": tone.copy(), "other": tone.copy()}
        mixer.n_frames = sr
        mixer._mix_state = {k: {"gain": 1.0, "mute": False, "solo": False} for k in mixer._stems}
        mixer._cur_gains = {k: 1.0 for k in mixer._stems}
        mixer._is_playing = True
        mixer._master_vol = 1.0
        mixer._cur_master = 1.0

        for bad_maxlen in (0, 1, 2, 3, 4, 7, 15, 255, 512, 513, 1022, 1023, 1024, 2049):
            chunk = mixer._render_next_pcm_bytes(bad_maxlen)
            self.assertLessEqual(len(chunk), bad_maxlen, f"Overflow for maxlen={bad_maxlen}")
            self.assertEqual(len(chunk) % 4, 0, f"Misaligned stereo Int16 for maxlen={bad_maxlen}")

        # 3) Aşırı kazanç (4 kanal x 1.8 = 5.76x) + ani sürgü değişimi yumuşak rampalanmalı ve kırpma taşması olmamalı
        mixer.update_mix_state({k: {"gain": 1.8, "mute": False, "solo": False} for k in mixer._stems})
        pcm_bytes = mixer._render_next_pcm_bytes(4096)
        samples = np.frombuffer(pcm_bytes, dtype="<i2")
        self.assertTrue(len(samples) == 2048)
        self.assertLessEqual(int(np.max(np.abs(samples))), 32445)  # ceiling 0.99 * 32767 ~ 32439


if __name__ == "__main__":
    unittest.main()
