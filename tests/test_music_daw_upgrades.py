"""Birim testleri: Müzik Studio Mini DAW (Pan, 3-Bant EQ, Reverb, Spektrum, Pitch Shift, Loop/Mixtape, Klip & Demucs)."""
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from core.music.audio_utils import process_audio_mastering
from core.music.stem_mixer import (
    LiveStemMixer,
    _StereoReverbTank,
    apply_3band_eq_stereo,
    compute_log_spectrum_24,
)
from core.music.studio_tools import (
    create_seamless_loop_wav,
    generate_default_cover_png,
    merge_tracks_crossfade_wav,
    separate_stems_demucs,
)


def _write_sine_wav(path: str, freq_hz: float, dur_sec: float = 2.0, sr: int = 44100, amp: float = 0.45):
    n = int(round(dur_sec * sr))
    t = np.arange(n, dtype=np.float32) / float(sr)
    sig = amp * np.sin(2.0 * np.pi * freq_hz * t)
    stereo = np.stack([sig, sig], axis=1)
    pcm = np.clip(stereo * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


class TestMusicStudioDAWUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_stem_mixer_pan_3band_eq_reverb_spectrum_and_framing(self):
        sr = 44100
        t = np.arange(sr // 2, dtype=np.float32) / float(sr)
        low_s = 0.25 * np.sin(2.0 * np.pi * 120.0 * t)
        high_s = 0.25 * np.sin(2.0 * np.pi * 6000.0 * t)
        low_st = np.stack([low_s, low_s], axis=1)
        high_st = np.stack([high_s, high_s], axis=1)

        # Flat EQ -> identity
        flat_out, _ = apply_3band_eq_stereo(low_st, None, 0.0, 0.0, 0.0, sr=sr)
        self.assertTrue(np.allclose(flat_out, low_st, atol=1e-5))

        # +12 dB Bass boosts 120 Hz significantly while 6 kHz stays close to original
        low_boosted, _ = apply_3band_eq_stereo(low_st, None, 12.0, 0.0, 0.0, sr=sr)
        high_with_bass, _ = apply_3band_eq_stereo(high_st, None, 12.0, 0.0, 0.0, sr=sr)
        rms_low_in = float(np.sqrt(np.mean(low_st[200:-200] ** 2)))
        rms_low_out = float(np.sqrt(np.mean(low_boosted[200:-200] ** 2)))
        rms_hi_in = float(np.sqrt(np.mean(high_st[200:-200] ** 2)))
        rms_hi_out = float(np.sqrt(np.mean(high_with_bass[200:-200] ** 2)))
        self.assertGreater(rms_low_out / rms_low_in, 2.2)
        self.assertLess(abs(rms_hi_out / rms_hi_in - 1.0), 0.25)

        # Stereo reverb tank produces finite reverberation tail after impulse
        tank = _StereoReverbTank(sr=sr)
        imp = np.zeros((4096, 2), dtype=np.float32)
        imp[10] = 0.9
        wet1 = tank.process_block(imp)
        wet2 = tank.process_block(np.zeros((4096, 2), dtype=np.float32))
        self.assertTrue(np.all(np.isfinite(wet1)) and np.all(np.isfinite(wet2)))
        self.assertGreater(float(np.max(np.abs(wet2))), 0.02)

        # 24-band FFT spectrum peak on 1 kHz sine + ZERO dead low-end bars at 48 kHz / 44.1 kHz / 22.05 kHz
        s1k = 0.5 * np.sin(2.0 * np.pi * 1000.0 * (np.arange(2048, dtype=np.float32) / sr))
        bars = compute_log_spectrum_24(np.stack([s1k, s1k], axis=1), sr=sr, n_bands=24)
        self.assertEqual(len(bars), 24)
        self.assertTrue(all(0.0 <= b <= 1.0 for b in bars))
        peak_idx = int(np.argmax(bars))
        self.assertTrue(8 <= peak_idx <= 17, f"Expected mid-band peak for 1kHz, got idx={peak_idx}, bars={bars}")

        rng = np.random.default_rng(42)
        for test_sr in (22050, 44100, 48000):
            tt = np.arange(2048, dtype=np.float32) / float(test_sr)
            # Broadband signal covering every sub-bass / bass / mid / treble band
            sig_bb = (
                0.25 * rng.standard_normal(2048).astype(np.float32)
                + 0.25 * np.sin(2.0 * np.pi * 55.0 * tt)
                + 0.25 * np.sin(2.0 * np.pi * 72.0 * tt)
                + 0.25 * np.sin(2.0 * np.pi * 120.0 * tt)
            )
            bb_bars = compute_log_spectrum_24(np.stack([sig_bb, sig_bb], axis=1), sr=test_sr, n_bands=24)
            self.assertEqual(len(bb_bars), 24)
            for dead_idx in (0, 1, 2, 3, 4, 5):
                self.assertGreater(bb_bars[dead_idx], 0.15, f"Bar {dead_idx + 1} dead at {test_sr}Hz: {bb_bars}")

        # LiveStemMixer Pan isolation + strict framing + offline bounce with FX
        with tempfile.TemporaryDirectory() as td:
            wav_v = os.path.join(td, "vocals.wav")
            wav_b = os.path.join(td, "bass.wav")
            _write_sine_wav(wav_v, 440.0, dur_sec=1.0, sr=sr, amp=0.4)
            _write_sine_wav(wav_b, 110.0, dur_sec=1.0, sr=sr, amp=0.4)
            stems_info = {"vocals": {"path": wav_v}, "bass": {"path": wav_b}}

            mixer = LiveStemMixer()
            ok = mixer.load_stems(
                "trk_pan",
                stems_info,
                {
                    "vocals": {"gain": 1.0, "mute": False, "solo": True, "pan": -1.0, "eq_low": 3.0, "eq_mid": 0.0, "eq_high": 2.0, "reverb": 0.0},
                    "bass": {"gain": 1.0, "mute": False, "solo": False, "pan": 0.0},
                },
            )
            self.assertTrue(ok)

            # Frame-alignment check across awkward maxlen values
            for mlen in (0, 3, 7, 100, 513, 2048):
                chunk = mixer._render_next_pcm_bytes(mlen)
                self.assertLessEqual(len(chunk), mlen)
                self.assertEqual(len(chunk) % 4, 0)

            # Hard-left pan check on bounced WAV
            out_l = os.path.join(td, "bounce_left.wav")
            self.assertTrue(mixer.bounce_current_mix_wav(out_l))
            with wave.open(out_l, "rb") as wf:
                arr = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).reshape(-1, 2).astype(np.float32) / 32768.0
            self.assertGreater(float(np.max(np.abs(arr[:, 0]))), 0.15)
            self.assertLess(float(np.max(np.abs(arr[:, 1]))), 0.005)

            # Hard-right pan + reverb bounce
            mixer.update_mix_state({
                "vocals": {"gain": 1.0, "mute": False, "solo": True, "pan": 1.0, "eq_low": 0.0, "eq_mid": 2.0, "eq_high": 4.0, "reverb": 0.35},
                "bass": {"gain": 1.0, "mute": True, "solo": False},
            })
            out_r = os.path.join(td, "bounce_right.wav")
            self.assertTrue(mixer.bounce_current_mix_wav(out_r))
            self.assertTrue(os.path.isfile(out_r) and os.path.getsize(out_r) > 4096)

    def test_seamless_loop_and_dj_crossfade_mixtape(self):
        with tempfile.TemporaryDirectory() as td:
            w1 = os.path.join(td, "t1.wav")
            w2 = os.path.join(td, "t2.wav")
            _write_sine_wav(w1, 330.0, dur_sec=3.0, sr=44100, amp=0.4)
            _write_sine_wav(w2, 550.0, dur_sec=3.0, sr=44100, amp=0.4)

            loop_out = os.path.join(td, "loop.wav")
            ok_l, msg_l = create_seamless_loop_wav(w1, loop_out, start_sec=0.0, end_sec=3.0, crossfade_sec=0.5, fade_in_sec=0.1, fade_out_sec=0.1)
            self.assertTrue(ok_l, msg_l)
            with wave.open(loop_out, "rb") as wf:
                dur_l = wf.getnframes() / float(wf.getframerate())
            self.assertAlmostEqual(dur_l, 2.5, delta=0.08)

            mix_out = os.path.join(td, "mixtape.wav")
            ok_m, msg_m = merge_tracks_crossfade_wav([w1, w2], mix_out, crossfade_sec=0.5)
            self.assertTrue(ok_m, msg_m)
            with wave.open(mix_out, "rb") as wf:
                dur_m = wf.getnframes() / float(wf.getframerate())
            self.assertAlmostEqual(dur_m, 5.5, delta=0.08)

    def test_cover_generator_and_demucs_bridge_mocked(self):
        with tempfile.TemporaryDirectory() as td:
            cov = os.path.join(td, "cover.png")
            self.assertTrue(generate_default_cover_png(cov, title="Neon Horizon", subtitle="Linux AI Studio", size=(512, 512)))
            self.assertTrue(os.path.isfile(cov) and os.path.getsize(cov) > 1024)

            src = os.path.join(td, "song.wav")
            _write_sine_wav(src, 440.0, dur_sec=1.0)
            out_dir = os.path.join(td, "stems_out")

            def _fake_demucs_run(cmd, **_kw):
                o_idx = cmd.index("-o") + 1
                tmp_out = Path(cmd[o_idx]) / "htdemucs" / "song"
                tmp_out.mkdir(parents=True, exist_ok=True)
                for sname in ("vocals", "drums", "bass", "other"):
                    _write_sine_wav(str(tmp_out / f"{sname}.wav"), 220.0, dur_sec=0.5)
                class _R:
                    returncode = 0
                    stderr = ""
                    stdout = ""
                return _R()

            with patch("core.music.studio_tools.detect_demucs_cli", return_value=["demucs"]), \
                 patch("core.music.studio_tools.subprocess.run", side_effect=_fake_demucs_run):
                stems_d, eng_lbl, dur_d = separate_stems_demucs(src, Path(out_dir), num_stems=4)
            self.assertIn("Demucs", eng_lbl)
            self.assertGreater(dur_d, 0.2)
            for k in ("vocals", "drums", "bass", "other"):
                self.assertIn(k, stems_d)
                self.assertTrue(os.path.isfile(stems_d[k]["path"]))

    def test_mastering_pitch_shift_ffmpeg_filter(self):
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.wav")
            dst = os.path.join(td, "out.wav")
            _write_sine_wav(src, 440.0, dur_sec=1.0)
            captured_cmds = []

            def _fake_ff(cmd, **_kw):
                captured_cmds.append(cmd)
                _write_sine_wav(dst, 392.0, dur_sec=1.0)
                class _R:
                    returncode = 0
                    stderr = ""
                    stdout = ""
                return _R()

            with patch("core.music.audio_utils.shutil.which", return_value="/usr/bin/ffmpeg"), \
                 patch("core.music.audio_utils.subprocess.run", side_effect=_fake_ff):
                ok, msg = process_audio_mastering(src, dst, pitch_semitones=-2.0)
            self.assertTrue(ok, msg)
            self.assertEqual(len(captured_cmds), 1)
            af_idx = captured_cmds[0].index("-af") + 1
            af_str = captured_cmds[0][af_idx]
            self.assertIn("asetrate=", af_str)
            self.assertIn("atempo=", af_str)

    def test_music_daw_ui_widgets_smoke(self):
        from ui.widgets.music.mastering_dialog import MusicMasteringDialog
        from ui.widgets.music.stem_panel import TrackStemMidiDrawer
        from ui.widgets.music.studio_tools_dialogs import MusicVideoExportDialog, SeamlessLoopAndMixDialog
        from ui.widgets.music.visualizer import LiveSpectrumMonitorWidget

        with tempfile.TemporaryDirectory() as td:
            wav_p = os.path.join(td, "demo.wav")
            _write_sine_wav(wav_p, 440.0, dur_sec=2.0)
            track = {"id": "t_ui_1", "title": "Cyber Dream", "path": wav_p, "duration_sec": 2.0, "prompt": "synthwave neon night"}

            viz = LiveSpectrumMonitorWidget()
            viz.update_telemetry({"master_l": 0.65, "master_r": 0.7, "clipped": False, "spectrum": [0.4] * 24})
            self.assertGreater(viz._master_l, 0.5)
            viz.reset()
            self.assertEqual(viz._master_l, 0.0)

            drawer = TrackStemMidiDrawer(track)
            drawer._apply_bundle({
                "num_stems": 4,
                "stem_engine": "DSP Test",
                "midi_engine": "MIDI Test",
                "stems": {
                    k: {"key": k, "label_tr": k.title(), "label_en": k.title(), "color": "#38bdf8", "path": wav_p, "peaks": [0.2] * 32}
                    for k in ("vocals", "bass", "drums", "other")
                },
            })
            drawer.apply_mix_preset("karaoke")
            st = drawer.collect_mix_state()
            self.assertTrue(st["vocals"]["mute"])
            drawer.apply_mix_preset("wide_stage")
            st2 = drawer.collect_mix_state()
            self.assertNotEqual(st2["other"]["pan"], 0.0)
            self.assertGreater(st2["vocals"]["reverb"], 0.0)
            drawer.set_channel_levels({"vocals": 0.8, "bass": 0.5})

            from ui.widgets.music.mastering_dialog import MASTERING_PRESETS
            mdlg = MusicMasteringDialog(track)
            self.assertIn("pitch", mdlg._sliders)
            slowed_vals = next(v for k, _lbl, v in MASTERING_PRESETS if k == "slowed")
            mdlg._apply_preset(slowed_vals)
            self.assertEqual(mdlg._sliders["pitch"].value(), -2)

            ldlg = SeamlessLoopAndMixDialog(active_track=track, all_tracks=[track, track], initial_tab=0)
            self.assertEqual(ldlg.tabs.count(), 2)

            vdlg = MusicVideoExportDialog(track)
            emitted = []
            vdlg.generate_ai_cover_requested.connect(lambda p, tr: emitted.append((p, tr)))
            vdlg._request_ai_cover()
            self.assertEqual(len(emitted), 1)
            self.assertIn("Cyber Dream", emitted[0][0])


    def test_24bit_and_32bit_float_wav_decode_without_ffmpeg_and_48khz_mixer(self):
        import struct
        from core.music.stem_midi import decode_audio_to_stereo_f32
        from core.music.audio_utils import extract_waveform_and_duration

        sr = 48000
        n = 4800
        t = np.arange(n, dtype=np.float32) / float(sr)
        sine = 0.5 * np.sin(2.0 * np.pi * 440.0 * t)
        stereo = np.stack([sine, -sine], axis=1)

        with tempfile.TemporaryDirectory() as td:
            # 1) 24-bit PCM Stereo @ 48 kHz (ACE-Step çıktısı formatı)
            wav24 = os.path.join(td, "acestep_24bit.wav")
            i24 = np.clip(np.rint(stereo * 8388607.0), -8388608, 8388607).astype(np.int32)
            raw24 = np.stack([
                (i24 & 0xFF).astype(np.uint8),
                ((i24 >> 8) & 0xFF).astype(np.uint8),
                ((i24 >> 16) & 0xFF).astype(np.uint8),
            ], axis=-1).tobytes()
            with wave.open(wav24, "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(3)
                wf.setframerate(sr)
                wf.writeframes(raw24)

            # 2) 32-bit IEEE Float WAV @ 48 kHz
            wav32f = os.path.join(td, "studio_32f.wav")
            raw32f = stereo.astype("<f4").tobytes()
            hdr = (
                b"RIFF" + struct.pack("<I", 36 + len(raw32f)) + b"WAVE"
                + b"fmt " + struct.pack("<IHHIIHH", 16, 3, 2, sr, sr * 8, 8, 32)
                + b"data" + struct.pack("<I", len(raw32f)) + raw32f
            )
            Path(wav32f).write_bytes(hdr)

            with patch("core.music.stem_midi.shutil.which", return_value=None):
                arr24, sr24 = decode_audio_to_stereo_f32(wav24, sr=44100)
                arr32, sr32 = decode_audio_to_stereo_f32(wav32f, sr=44100)

                self.assertEqual(sr24, 48000)
                self.assertEqual(arr24.shape, (n, 2))
                self.assertTrue(np.allclose(arr24, stereo, atol=1e-4))

                self.assertEqual(sr32, 48000)
                self.assertEqual(arr32.shape, (n, 2))
                self.assertTrue(np.allclose(arr32, stereo, atol=1e-5))

                # LiveStemMixer 48 kHz örnekleme hızını otomatik benimsemeli (44.1 kHz'e düşürüp yavaşlatmamalı)
                mixer = LiveStemMixer()
                self.assertTrue(mixer.load_stems("trk_48k", {"vocals": {"path": wav24}}))
                self.assertEqual(mixer.sr, 48000)
                self.assertEqual(mixer.n_frames, n)

                # Dalga formu da 24-bit WAV'da FFmpeg olmadan gerçek dinamik çubuklar üretmeli
                peaks, dur = extract_waveform_and_duration(wav24, num_bars=32)
                self.assertEqual(len(peaks), 32)
                self.assertAlmostEqual(dur, 0.1, delta=0.02)
                self.assertGreater(max(peaks), 0.5)


if __name__ == "__main__":
    unittest.main()
