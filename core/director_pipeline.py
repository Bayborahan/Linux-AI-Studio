"""
Linux AI Studio — AI Kısa Film Yönetmeni (End-to-End Short-Film Director Pipeline)
Tek bir hikaye fikrinden:
  1. Yerel LLM ile sahne senaryosu (görsel prompt + kamera hareketi + dış ses + müzik tarzı)
  2. Görsel Studio ile sahne ana kareleri (keyframes)
  3. Video Studio (I2V) veya kurulu video modeli yoksa ffmpeg Ken Burns sinematik hareket
  4. Müzik Studio ile özgün fon müziği + isteğe bağlı yerel TTS dış ses
  5. ffmpeg ile sahne birleştirme, ses miksajı ve .srt altyazılı final MP4 montajı!
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional

import requests
from PyQt6.QtCore import QThread, pyqtSignal

from core.video.library import get_video_output_dir


def _extract_json_block(text: str) -> Optional[dict]:
    s = (text or "").strip()
    if not s:
        return None
    # Strip <think>...</think> blocks from reasoning models
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.DOTALL | re.IGNORECASE).strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, flags=re.DOTALL | re.IGNORECASE)
    cand = m.group(1) if m else s
    start = cand.find("{")
    end = cand.rfind("}")
    if start >= 0 and end > start:
        cand = cand[start : end + 1]
    try:
        obj = json.loads(cand)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _normalize_film_plan(raw: Optional[dict], idea: str, num_scenes: int, style: str) -> dict:
    n = max(1, min(12, int(num_scenes or 4)))
    clean_idea = (idea or "A lone traveler discovers a glowing ancient city at dusk").strip()
    title = clean_idea[:64]
    music_prompt = f"{style.lower()} cinematic film score, emotional atmospheric soundtrack, instrumental"
    scenes: List[Dict] = []

    if isinstance(raw, dict):
        if raw.get("title"):
            title = str(raw["title"]).strip()[:80]
        if raw.get("music_prompt"):
            music_prompt = str(raw["music_prompt"]).strip()[:240]
        raw_scenes = raw.get("scenes")
        if isinstance(raw_scenes, list):
            for idx, sc in enumerate(raw_scenes[:n], start=1):
                if not isinstance(sc, dict):
                    continue
                img_p = str(sc.get("image_prompt") or "").strip()
                if not img_p:
                    continue
                scenes.append({
                    "idx": idx,
                    "narration": str(sc.get("narration") or "").strip(),
                    "image_prompt": img_p,
                    "motion_prompt": str(sc.get("motion_prompt") or "slow cinematic camera push-in, subtle atmospheric motion").strip(),
                    "duration_sec": max(2.0, min(12.0, float(sc.get("duration_sec") or 4.0))),
                })

    if not scenes:
        # Çevrimdışı / LLM yokken deterministik sinematik sahne şablonu
        beats = [
            ("Establishing wide shot", "slow aerial pan across the landscape"),
            ("Medium dramatic shot", "gentle camera dolly forward, dramatic lighting"),
            ("Emotional close-up", "subtle push-in with shallow depth of field"),
            ("Climactic wide reveal", "sweeping cinematic crane shot at golden hour"),
            ("Quiet epilogue shot", "slow fade-out pull-back under twilight sky"),
            ("Final horizon frame", "steady atmospheric drift with soft lens flare"),
        ]
        for i in range(n):
            shot, motion = beats[i % len(beats)]
            scenes.append({
                "idx": i + 1,
                "narration": f"Sahne {i + 1}: {clean_idea[:90]}",
                "image_prompt": f"{shot} depicting {clean_idea}, {style} style, ultra-detailed cinematography, volumetric lighting, 8k film still",
                "motion_prompt": motion,
                "duration_sec": 4.0,
            })

    return {
        "title": title,
        "music_prompt": music_prompt,
        "style": style,
        "scenes": scenes,
    }


def plan_short_film_scenes(
    idea: str,
    num_scenes: int = 4,
    language: str = "tr",
    gateway_url: str = "",
    api_key: str = "",
    model_name: str = "local-model",
    style: str = "Cinematic",
    timeout: int = 45,
) -> dict:
    """Yerel LLM'e bağlanıp sahne senaryosu JSON'ı üretir; LLM kapalıysa yerel şablonla döner."""
    n = max(1, min(12, int(num_scenes or 4)))
    if gateway_url:
        url = gateway_url.rstrip("/") + "/v1/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        nar_lang = "Turkish" if (language or "tr").lower().startswith("tr") else "English"
        sys_prompt = (
            "You are an acclaimed AI Film Director. Output ONLY valid JSON (no markdown commentary) with schema:\n"
            '{"title": "...", "music_prompt": "English instrumental film soundtrack description", '
            '"scenes": [{"idx": 1, "narration": "short voiceover subtitle line in ' + nar_lang + '", '
            '"image_prompt": "vivid English visual keyframe prompt in ' + style + ' style", '
            '"motion_prompt": "short English camera/subject motion description", "duration_sec": 4.0}]}'
        )
        payload = {
            "model": model_name or "local-model",
            "temperature": 0.7,
            "max_tokens": 1600,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": f"Create a {n}-scene short film storyboard for this idea:\n{idea}"},
            ],
        }
        try:
            sess = requests.Session()
            sess.trust_env = False
            resp = sess.post(url, headers=headers, json=payload, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
                parsed = _extract_json_block(content)
                if parsed:
                    return _normalize_film_plan(parsed, idea, n, style)
        except Exception:
            pass
    return _normalize_film_plan(None, idea, n, style)


def _fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000.0)))
    hrs, rem = divmod(ms_total, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def build_subtitles_srt(scenes: List[Dict]) -> str:
    """Sahne anlatılarından standart .srt altyazı içeriği oluşturur."""
    blocks = []
    cursor = 0.0
    for idx, sc in enumerate(scenes, start=1):
        dur = max(1.0, float(sc.get("duration_sec") or 4.0))
        text = str(sc.get("narration") or "").strip()
        if text:
            blocks.append(f"{idx}\n{_fmt_srt_time(cursor)} --> {_fmt_srt_time(cursor + dur - 0.1)}\n{text}\n")
        cursor += dur
    return "\n".join(blocks)


def render_ken_burns_clip(
    image_path: str,
    out_mp4: str,
    duration_sec: float = 4.0,
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
    zoom_in: bool = True,
) -> bool:
    """Tek bir hareketsiz görseli ffmpeg zoompan ile sinematik hareketli MP4 klibe çevirir."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not os.path.isfile(image_path):
        return False
    dur = max(1.0, float(duration_sec or 4.0))
    frames = max(12, int(round(dur * fps)))
    if zoom_in:
        z_expr = f"min(1.14,1.0+0.14*on/{frames})"
    else:
        z_expr = f"max(1.0,1.14-0.14*on/{frames})"
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        f"zoompan=z='{z_expr}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-loop", "1", "-i", image_path,
        "-vf", vf,
        "-t", f"{dur:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an",
        out_mp4,
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        return res.returncode == 0 and os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 512
    except Exception:
        return False


def synthesize_local_narration_wav(text: str, out_wav: str, language: str = "tr") -> bool:
    """espeak-ng mevcutsa sahne dış sesini hızlıca WAV olarak sentezler."""
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if not espeak or not (text or "").strip():
        return False
    voice = "tr" if (language or "tr").lower().startswith("tr") else "en"
    try:
        res = subprocess.run(
            [espeak, "-v", voice, "-s", "150", "-w", out_wav, text.strip()[:400]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
        )
        return res.returncode == 0 and os.path.isfile(out_wav) and os.path.getsize(out_wav) > 256
    except Exception:
        return False


def assemble_short_film_mp4(
    scene_media: List[Dict],
    out_mp4: str,
    music_path: str = "",
    subtitles_srt: str = "",
    width: int = 1280,
    height: int = 720,
    fps: int = 24,
) -> tuple:
    """
    Sahne klip/görsel listesini birleştirir, müzik + dış ses miksler, yanına .srt kaydeder.
    scene_media elemanları: {"video_path": str, "image_path": str, "duration_sec": float, "audio_path": str}
    Döner: (ok: bool, final_mp4_path: str, srt_path: str, error_msg: str)
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "", "", "ffmpeg sistemde bulunamadı. Kısa film birleştirme için ffmpeg gereklidir."
    if not scene_media:
        return False, "", "", "Birleştirilecek sahne bulunamadı."

    Path(out_mp4).parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="las_director_"))
    try:
        normalized_clips: List[str] = []
        for idx, item in enumerate(scene_media):
            dur = max(1.0, float(item.get("duration_sec") or 4.0))
            clip_out = str(work_dir / f"scene_{idx:03d}.mp4")
            vpath = str(item.get("video_path") or "")
            ipath = str(item.get("image_path") or "")

            if vpath and os.path.isfile(vpath):
                # Video klibini aynı çözünürlük/fps'e normalize et
                vf = (
                    f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,fps={fps},format=yuv420p"
                )
                cmd = [
                    ffmpeg, "-y", "-loglevel", "error",
                    "-i", vpath, "-vf", vf,
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-an",
                    clip_out,
                ]
                res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
                if res.returncode == 0 and os.path.isfile(clip_out):
                    normalized_clips.append(clip_out)
                    continue

            if ipath and os.path.isfile(ipath):
                ok_kb = render_ken_burns_clip(
                    ipath, clip_out, duration_sec=dur, width=width, height=height, fps=fps, zoom_in=(idx % 2 == 0)
                )
                if ok_kb:
                    normalized_clips.append(clip_out)

        if not normalized_clips:
            return False, "", "", "Hiçbir sahne klibi oluşturulamadı."

        concat_txt = work_dir / "concat.txt"
        concat_txt.write_text(
            "\n".join(f"file '{os.path.abspath(c)}'" for c in normalized_clips) + "\n",
            encoding="utf-8",
        )
        video_only = str(work_dir / "video_merged.mp4")
        res_cat = subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_txt),
                "-c", "copy", video_only,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        if res_cat.returncode != 0 or not os.path.isfile(video_only):
            return False, "", "", f"ffmpeg concat hatası: {res_cat.stderr.decode('utf-8', 'ignore')[:240]}"

        # Ses kanalı (müzik veya dış ses varsa birleştir)
        voice_wavs = [str(it.get("audio_path") or "") for it in scene_media if it.get("audio_path") and os.path.isfile(str(it.get("audio_path")))]
        merged_voice = ""
        if voice_wavs:
            vlist = work_dir / "voice.txt"
            vlist.write_text(
                "\n".join(f"file '{os.path.abspath(w)}'" for w in voice_wavs) + "\n",
                encoding="utf-8",
            )
            mv_path = str(work_dir / "voice_merged.wav")
            rv = subprocess.run(
                [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(vlist), "-c:a", "pcm_s16le", mv_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
            )
            if rv.returncode == 0 and os.path.isfile(mv_path):
                merged_voice = mv_path

        has_music = bool(music_path and os.path.isfile(music_path))
        if has_music and merged_voice:
            cmd_mux = [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", video_only, "-i", merged_voice, "-i", music_path,
                "-filter_complex", "[1:a]volume=1.0[v];[2:a]volume=0.25[m];[v][m]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                "-map", "0:v", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", out_mp4,
            ]
        elif has_music:
            cmd_mux = [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", video_only, "-i", music_path,
                "-map", "0:v", "-map", "1:a",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", out_mp4,
            ]
        elif merged_voice:
            cmd_mux = [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", video_only, "-i", merged_voice,
                "-map", "0:v", "-map", "1:a",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", out_mp4,
            ]
        else:
            shutil.copy2(video_only, out_mp4)
            cmd_mux = None

        if cmd_mux:
            rm = subprocess.run(cmd_mux, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            if rm.returncode != 0 or not os.path.isfile(out_mp4):
                # Ses miksi başarısız olsa bile sessiz videoyu kurtar
                shutil.copy2(video_only, out_mp4)

        srt_path = ""
        if (subtitles_srt or "").strip():
            srt_file = Path(out_mp4).with_suffix(".srt")
            srt_file.write_text(subtitles_srt, encoding="utf-8")
            srt_path = str(srt_file)

        return True, os.path.abspath(out_mp4), srt_path, ""
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


class DirectorPipelineWorker(QThread):
    """Senaryo -> Görsel -> (I2V veya Ken Burns) -> Müzik/TTS -> MP4 montaj iş parçacığı."""

    stage_progress = pyqtSignal(int, str)
    log_line = pyqtSignal(str)
    film_finished = pyqtSignal(bool, str, str, str)  # ok, mp4_path, srt_path, message

    def __init__(
        self,
        plan: dict,
        use_video_i2v: bool = False,
        use_music: bool = False,
        use_tts: bool = True,
        language: str = "tr",
        width: int = 1280,
        height: int = 720,
        parent=None,
    ):
        super().__init__(parent)
        self.plan = dict(plan or {})
        self.use_video_i2v = bool(use_video_i2v)
        self.use_music = bool(use_music)
        self.use_tts = bool(use_tts)
        self.language = language
        self.width = int(width)
        self.height = int(height)
        self._stop_flag = False
        self._active_engine = None

    def request_stop(self):
        self._stop_flag = True
        if self._active_engine and hasattr(self._active_engine, "stop_generation"):
            try:
                self._active_engine.stop_generation()
            except Exception:
                pass

    def run(self):
        from core.studio_orchestrator import StudioOrchestrator
        from core.photo.engine import PhotoEngineManager

        scenes = list(self.plan.get("scenes") or [])
        if not scenes:
            self.film_finished.emit(False, "", "", "Senaryoda hiç sahne bulunamadı.")
            return

        orch = StudioOrchestrator()
        total_scenes = len(scenes)
        media_items: List[Dict] = []
        tts_dir = Path(tempfile.mkdtemp(prefix="las_dir_tts_"))

        try:
            # 1) Her sahne için Görsel Ana Kare (Keyframe)
            for idx, sc in enumerate(scenes):
                if self._stop_flag:
                    self.film_finished.emit(False, "", "", "Yönetmen hattı kullanıcı tarafından durduruldu.")
                    return

                pct = int(5 + (idx / float(max(1, total_scenes))) * 50)
                self.stage_progress.emit(pct, f"🎨 Sahne {idx + 1}/{total_scenes} görseli üretiliyor...")
                self.log_line.emit(f"[Director] Sahne {idx + 1}: {sc.get('image_prompt', '')[:90]}")

                plan_res = orch.prepare_image_plan({
                    "prompt": sc.get("image_prompt", ""),
                    "style": self.plan.get("style", "Cinematic"),
                    "aspect_ratio": "16:9",
                })
                if not plan_res.get("ok"):
                    self.film_finished.emit(False, "", "", f"Görsel model bulunamadı: {plan_res.get('error', '')}")
                    return

                eng = PhotoEngineManager()
                self._active_engine = eng
                img_out = {"path": "", "ok": False, "err": ""}
                eng.image_generated.connect(lambda rec: img_out.__setitem__("path", str(rec.get("path", ""))))
                eng.generation_finished.connect(
                    lambda ok, m: (img_out.__setitem__("ok", bool(ok)), img_out.__setitem__("err", str(m)))
                )
                eng.generate_image(plan_res["params"])
                self._active_engine = None

                if not img_out["path"] or not os.path.isfile(img_out["path"]):
                    self.film_finished.emit(False, "", "", f"Sahne {idx + 1} görseli üretilemedi: {img_out['err']}")
                    return

                item = {
                    "image_path": img_out["path"],
                    "video_path": "",
                    "duration_sec": float(sc.get("duration_sec") or 4.0),
                    "audio_path": "",
                }

                # 2) İsteğe bağlı Video Studio I2V canlandırma
                if self.use_video_i2v and not self._stop_flag:
                    vplan = orch.prepare_video_plan({
                        "prompt": sc.get("motion_prompt") or sc.get("image_prompt", ""),
                        "init_image": img_out["path"],
                        "aspect_ratio": "16:9",
                    })
                    if vplan.get("ok"):
                        from core.video.engine import VideoEngineManager
                        self.stage_progress.emit(min(75, pct + 8), f"🎬 Sahne {idx + 1}/{total_scenes} I2V canlandırılıyor...")
                        veng = VideoEngineManager()
                        self._active_engine = veng
                        vout = {"path": ""}
                        veng.video_generated.connect(lambda rec: vout.__setitem__("path", str(rec.get("path", ""))))
                        veng.generate_video(vplan["params"])
                        self._active_engine = None
                        if vout["path"] and os.path.isfile(vout["path"]):
                            item["video_path"] = vout["path"]

                # 3) İsteğe bağlı yerel TTS dış ses
                if self.use_tts and sc.get("narration"):
                    wav_p = str(tts_dir / f"nar_{idx:03d}.wav")
                    if synthesize_local_narration_wav(sc["narration"], wav_p, language=self.language):
                        item["audio_path"] = wav_p

                media_items.append(item)

            # 4) İsteğe bağlı Müzik Studio fon müziği
            music_path = ""
            if self.use_music and not self._stop_flag:
                mplan = orch.prepare_music_plan({
                    "prompt": self.plan.get("music_prompt") or "cinematic instrumental soundtrack",
                    "duration_sec": int(sum(float(s.get("duration_sec") or 4.0) for s in scenes)) + 4,
                    "vocal_mode": "instrumental",
                })
                if mplan.get("ok"):
                    from core.music.engine import MusicEngineManager
                    self.stage_progress.emit(78, "🎵 Özgün film müziği besteleniyor...")
                    meng = MusicEngineManager()
                    self._active_engine = meng
                    mout = {"path": ""}
                    meng.track_generated.connect(lambda rec: mout.__setitem__("path", str(rec.get("path", ""))))
                    meng.generate_batch(mplan["params"])
                    self._active_engine = None
                    if mout["path"] and os.path.isfile(mout["path"]):
                        music_path = mout["path"]

            if self._stop_flag:
                self.film_finished.emit(False, "", "", "Yönetmen hattı durduruldu.")
                return

            # 5) Final ffmpeg montajı + .srt altyazı
            self.stage_progress.emit(88, "🎞️ Final kısa film montajlanıyor (ffmpeg + altyazı)...")
            srt_text = build_subtitles_srt(scenes)
            safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (self.plan.get("title") or "short_film"))[:40].strip("_") or "short_film"
            out_dir = get_video_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out_mp4 = str(out_dir / f"director_{safe_slug}_{int(time.time())}.mp4")

            ok, mp4_path, srt_path, err = assemble_short_film_mp4(
                media_items,
                out_mp4=out_mp4,
                music_path=music_path,
                subtitles_srt=srt_text,
                width=self.width,
                height=self.height,
            )
            if ok:
                self.stage_progress.emit(100, "✅ Kısa film hazır!")
                self.film_finished.emit(True, mp4_path, srt_path, f"Kısa film oluşturuldu: {os.path.basename(mp4_path)}")
            else:
                self.film_finished.emit(False, "", "", err or "Montaj başarısız.")
        finally:
            shutil.rmtree(tts_dir, ignore_errors=True)
