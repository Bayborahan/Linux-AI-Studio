"""ChatView Mixin — Stüdyo orkestrasyonu (Görsel/Müzik/Video), Kütüphane ve Canlı Web araç yürütücüsü."""
import json
import os
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import QTimer, Qt, pyqtSlot
from PyQt6.QtWidgets import QHBoxLayout

from core.config_manager import DEFAULT_FONT_SIZES
from core.data_lab import run_python_data_lab
from core.file_manager_tools import (
    disk_usage_report,
    execute_file_action,
    find_files,
    list_directory,
    plan_file_action,
    read_file_text,
)
from core.i18n import i18n
from core.library.subtitles import prepare_subtitle_for_video
from core.music.engine import MusicEngineManager
from core.photo.engine import PhotoEngineManager
from core.system_doctor import run_system_doctor
from core.video.engine import VideoEngineManager
from core.voice_transcriber import transcribe_media
from core.web_tools import (
    fetch_rss_news,
    fetch_webpage,
    fetch_youtube_transcript,
    get_weather_and_rates,
    internet_archive_search,
    wayback_lookup,
    web_deep_research,
    web_download_file,
    web_search,
)
from core.youtube_player import (
    canonical_youtube_url,
    is_youtube_url,
    search_youtube_with_ytdlp,
    youtube_thumbnail_url,
)
from ui.widgets.chat_library_cards import (
    InlineLibraryFontCard,
    InlineLibraryMusicCard,
    InlineLibraryVideoCard,
)
from ui.widgets.chat_media_cards import InlineStudioTaskCard, _InlineImagePreview
from ui.widgets.chat_superpowers_ui import InlineDataLabCard
from ui.widgets.chat.file_action_card import InlineFileActionCard
from ui.widgets.chat.tool_activity_card import InlineToolActivityCard
from ui.widgets.chat.youtube_card import InlineYouTubeVideoCard
from ui.widgets.web_result_cards import InlineWebGalleryCard


def _resolve_chat_view_attr(name: str, fallback):
    mod = sys.modules.get("ui.views.chat_view")
    return getattr(mod, name, fallback) if mod is not None else fallback


class ChatToolsAndMediaMixin:
    """Sohbetten Stüdyo üretimi, yerel kütüphane kartları ve çoklu web araç yürütme akışları."""

    def _get_llm_gpu_context(self) -> tuple:
        """Aktif LLM'in bellek kullanımını ve GPU indeksini (loaded, vram_gb, gpu_idx) döndürür."""
        loaded = self.llm_engine.is_running()
        if not loaded:
            return False, 0.0, None
        vram_gb = self.llm_engine.get_process_memory_gb()
        try:
            mp = self.llm_engine.current_model_path
            if mp and os.path.isfile(mp):
                vram_gb = max(vram_gb, os.path.getsize(mp) / (1024 ** 3))
        except Exception:
            pass
        gpu_idx = None
        try:
            llm_hw = (self.config.get("hardware_allocation", {}) or {}).get("llm", {}) or {}
            pk = str(llm_hw.get("primary_gpu", "auto"))
            if pk.startswith("gpu_"):
                gpu_idx = int(pk.split("_", 1)[1])
            elif pk != "cpu":
                gpu_idx = 0
        except Exception:
            gpu_idx = 0
        return True, round(vram_gb, 1), gpu_idx

    def _present_studio_generation_requests(self, req_items: list):
        """
        LLM'in talep ettiği Görsel/Müzik/Video üretimlerini planlar, VRAM denetimi yapar
        ve kullanıcı onay kartı (InlineStudioTaskCard) olarak sohbete ekler.
        """
        llm_loaded, llm_vram_gb, llm_gpu_idx = self._get_llm_gpu_context()
        error_tools = []
        for tc_id, tool_name, cat, args, is_native in req_items[:3]:
            plan = self.studio_orchestrator.plan_generation(
                category=cat,
                args=args,
                llm_loaded=llm_loaded,
                llm_vram_gb=llm_vram_gb,
                llm_gpu_index=llm_gpu_idx,
                fallback_ref_image=self._last_user_img_path,
            )
            if not plan.get("ok"):
                err_msg = plan.get("error") or i18n.pick("Uygun stüdyo modeli bulunamadı.", "No suitable studio model found.")
                if is_native:
                    error_tools.append((tc_id, tool_name, err_msg))
                else:
                    aid = self._new_msg_id()
                    self._add_assistant_widget(
                        {"id": aid, "role": "assistant", "content": f"⚠ {err_msg}", "thinking": "", "stats": {}},
                        render_rich=True,
                    )
                continue

            card = InlineStudioTaskCard(
                plan=plan,
                tool_call_id=tc_id if is_native else "",
                llm_loaded=llm_loaded,
                parent=self.messages_widget,
            )
            card._tool_name = tool_name
            card._is_native_tool = is_native
            card.approved.connect(self._on_studio_card_approved)
            card.rejected.connect(self._on_studio_card_rejected)
            card.cancel_requested.connect(self._on_studio_card_cancel)
            card.open_in_studio_requested.connect(self.studio_open_result_requested.emit)
            card.send_to_video_i2v_requested.connect(self.studio_send_to_video_i2v.emit)

            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()

        if error_tools:
            for tc_id, tool_name, err_msg in error_tools:
                self._messages.append({
                    "id": self._new_msg_id(),
                    "role": "tool",
                    "name": tool_name,
                    "tool_call_id": tc_id,
                    "native_tool": True,
                    "hidden_replay": True,
                    "content": json.dumps({"status": "error", "error": err_msg}, ensure_ascii=False),
                })
            self._save_current_session()
            if self.llm_engine.is_running() and self._loop_turn < 8:
                self._loop_turn += 1
                self._trigger_llm_for_current_history(allow_tools=True)

    def _on_studio_card_rejected(self, card: InlineStudioTaskCard):
        if getattr(card, "_is_native_tool", False) and card.tool_call_id:
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": getattr(card, "_tool_name", "generate_image"),
                "tool_call_id": card.tool_call_id,
                "native_tool": True,
                "hidden_replay": True,
                "content": json.dumps({"status": "cancelled_by_user"}, ensure_ascii=False),
            })
            self._save_current_session()

    def _on_studio_card_cancel(self, card: InlineStudioTaskCard):
        job = self._active_studio_jobs.get(id(card))
        if job and job.get("engine"):
            eng = job["engine"]
            try:
                if hasattr(eng, "stop_generation"):
                    eng.stop_generation()
                elif hasattr(eng, "stop"):
                    eng.stop()
            except Exception:
                pass

    def _on_studio_card_approved(self, card: InlineStudioTaskCard, temp_unload_llm: bool):
        plan = card.plan
        cat = plan.get("category", "photo")
        params = dict(plan.get("params") or {})

        reload_llm_info = None
        if temp_unload_llm and self.llm_engine.is_running() and self.llm_engine.current_model_path:
            mp = self.llm_engine.current_model_path
            reload_llm_info = {
                "model_path": mp,
                "model_cfg": self.model_store.get_model_config(mp),
                "hw_alloc": (self.config.get("hardware_allocation", {}) or {}).get("llm", {}) or {},
            }

        if cat == "photo":
            eng = _resolve_chat_view_attr("PhotoEngineManager", PhotoEngineManager)()
        elif cat == "music":
            eng = _resolve_chat_view_attr("MusicEngineManager", MusicEngineManager)()
        else:
            eng = _resolve_chat_view_attr("VideoEngineManager", VideoEngineManager)()

        job = {
            "engine": eng,
            "card": card,
            "category": cat,
            "records": [],
            "reload_llm_info": reload_llm_info,
        }
        self._active_studio_jobs[id(card)] = job

        start_msg = i18n.pick("Stüdyo motoru başlatılıyor...", "Starting studio engine...")
        card.set_stage_status(3, start_msg)
        self.studio_job_started.emit(cat, dict(plan))
        self.studio_progress_updated.emit(cat, 3, start_msg, "")

        eng.generation_progress.connect(
            lambda pct, msg, c=card, ct=cat: (c.set_stage_status(pct, msg), self.studio_progress_updated.emit(ct, pct, msg, "")),
            Qt.ConnectionType.QueuedConnection,
        )
        eng.log_received.connect(
            lambda ln, c=card, ct=cat: (c.append_log(ln), self.studio_log_received.emit(ct, ln)),
            Qt.ConnectionType.QueuedConnection,
        )
        if cat == "photo" and hasattr(eng, "preview_updated"):
            eng.preview_updated.connect(
                lambda pp, c=card, ct=cat: (c.set_live_preview(pp), self.studio_progress_updated.emit(ct, -1, "", pp)),
                Qt.ConnectionType.QueuedConnection,
            )

        def _on_media(rec: dict, c=card, ct=cat, j=job):
            j["records"].append(dict(rec))
            if ct == "photo" and rec.get("path"):
                self._last_user_img_path = rec["path"]
            c.add_result_record(rec)
            self.studio_media_generated.emit(ct, dict(rec))
            self._scroll_to_bottom()

        if cat == "photo":
            eng.image_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)
        elif cat == "music":
            eng.track_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)
        else:
            eng.video_generated.connect(_on_media, Qt.ConnectionType.QueuedConnection)

        eng.generation_finished.connect(
            lambda ok, msg, c=card: self._on_studio_job_finished(c, ok, msg),
            Qt.ConnectionType.QueuedConnection,
        )

        def _runner():
            try:
                if reload_llm_info is not None:
                    QTimer.singleShot(
                        0,
                        lambda c=card: c.set_stage_status(
                            2, i18n.tr("chat.studio_unloading_llm", "LLM geçici olarak bellekten çıkarılıyor...")
                        ),
                    )
                    try:
                        self.llm_engine.stop_server()
                        time.sleep(0.4)
                    except Exception:
                        pass
                if cat == "photo":
                    eng.generate_image(params)
                elif cat == "music":
                    eng.generate_batch(params)
                else:
                    eng.generate_video(params)
            except Exception as exc:
                eng.log_received.emit(f"[HATA] {exc}")
                eng.generation_finished.emit(False, str(exc))

        threading.Thread(target=_runner, daemon=True).start()

    def _on_studio_job_finished(self, card: InlineStudioTaskCard, ok: bool, msg: str):
        job = self._active_studio_jobs.pop(id(card), None)
        card.mark_finished(ok, msg)
        self._scroll_to_bottom()
        if not job:
            return
        cat = job["category"]
        self.studio_progress_updated.emit(cat, 100 if ok else 0, msg, "")
        records = job.get("records") or []
        reload_info = job.get("reload_llm_info")
        is_native = bool(getattr(card, "_is_native_tool", False) and card.tool_call_id)
        tool_name = getattr(card, "_tool_name", f"generate_{cat}")

        if ok and records:
            first_rec = records[0]
            tool_payload = {
                "status": "ok",
                "category": cat,
                "file_path": first_rec.get("path", ""),
                "model": first_rec.get("model_name", ""),
                "summary": card.plan.get("summary", ""),
                "count": len(records),
            }
            if cat == "photo":
                tool_payload["width"] = first_rec.get("width", 0)
                tool_payload["height"] = first_rec.get("height", 0)
            elif cat == "music":
                tool_payload["duration_sec"] = first_rec.get("duration_sec", 0)
            elif cat == "video":
                tool_payload["duration_sec"] = first_rec.get("duration_sec", 0)
                tool_payload["fps"] = first_rec.get("fps", 0)

            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": tool_name,
                "tool_call_id": card.tool_call_id or f"studio_{int(time.time() * 1000)}",
                "native_tool": is_native,
                "studio_media": {
                    "category": cat,
                    "plan": {
                        "category": cat,
                        "summary": card.plan.get("summary", ""),
                        "params": {"prompt": (card.plan.get("params") or {}).get("prompt", "")},
                    },
                    "record": first_rec,
                },
                "content": json.dumps(tool_payload, ensure_ascii=False),
            })
            self._save_current_session()
            self._update_context_bar()
        elif is_native:
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "tool",
                "name": tool_name,
                "tool_call_id": card.tool_call_id,
                "native_tool": True,
                "hidden_replay": True,
                "content": json.dumps({"status": "error", "error": msg}, ensure_ascii=False),
            })
            self._save_current_session()

        if reload_info is not None:
            def _reload_worker():
                reloaded = self.llm_engine.start_model(
                    reload_info["model_path"],
                    model_cfg=reload_info["model_cfg"],
                    hardware_alloc=reload_info["hw_alloc"],
                )
                if reloaded and is_native and self._loop_turn < 8:
                    QTimer.singleShot(250, self._continue_after_studio_tool)

            threading.Thread(target=_reload_worker, daemon=True).start()
        elif is_native and self.llm_engine.is_running() and self._loop_turn < 8:
            QTimer.singleShot(200, self._continue_after_studio_tool)

    def _continue_after_studio_tool(self):
        if self._is_generating or not self.llm_engine.is_running():
            return
        self._loop_turn += 1
        self._trigger_llm_for_current_history(allow_tools=True)

    def _run_library_and_web_tools(self, calls: list):
        """Kütüphane ve canlı web araçlarını arayüzü kilitlemeden arka planda çalıştırır."""
        self.llm_engine.set_tool_active(True, calls[0][1] if calls else "library")
        try:
            activity_card = InlineToolActivityCard(calls[:4], parent=self.messages_widget)
            h_act = QHBoxLayout()
            h_act.addWidget(activity_card, 92)
            h_act.addStretch(8)
            self.messages_layout.addLayout(h_act)
            if hasattr(self, "_set_welcome_visible"):
                self._set_welcome_visible(False)
            self._pending_tool_activity_card = activity_card
            self._scroll_to_bottom()
        except Exception:
            self._pending_tool_activity_card = None

        def _worker():
            tool_msgs = []
            media_cards = []
            for tc_id, fn_name, args, is_native in calls[:4]:
                args = dict(args or {})
                try:
                    if fn_name == "search_library":
                        q = str(args.get("query") or "")
                        cat = str(args.get("category") or "")
                        lim = max(1, min(30, int(args.get("limit") or 12)))
                        rows = self.library_mgr.search(q, category=cat, limit=lim)
                        slim = [
                            {
                                "category": r["category"], "title": r["title"], "path": r["path"],
                                "author": r.get("author", ""), "album": r.get("album", ""),
                                "series_name": r.get("series_name", ""), "season": r.get("season", 0),
                                "episode": r.get("episode", 0), "year": r.get("year", ""),
                                "size_bytes": r.get("size_bytes", 0), "ext": r.get("ext", ""),
                            }
                            for r in rows
                        ]
                        res = {"ok": True, "count": len(slim), "items": slim}

                    elif fn_name == "read_library_item":
                        fp = str(args.get("file_path") or "")
                        mc = max(2000, min(32000, int(args.get("max_chars") or 18000)))
                        res = self.library_mgr.read_item_content(fp, max_chars=mc)

                    elif fn_name == "play_library_media":
                        fp = str(args.get("file_path") or "")
                        mtype = str(args.get("media_type") or "music").lower()
                        tlang = str(args.get("target_lang") or i18n.current_lang or "tr").lower()
                        auto_sub = bool(args.get("auto_subtitle", True))
                        pl_paths = args.get("playlist_paths") or []
                        if not fp or not os.path.exists(fp):
                            res = {"ok": False, "error": f"Medya dosyası bulunamadı: {fp}"}
                        else:
                            sub_info = {}
                            if mtype in ("movies", "series") and auto_sub:
                                sub_info = prepare_subtitle_for_video(fp, target_lang=tlang)
                            card_payload = {
                                "media_type": mtype,
                                "file_path": fp,
                                "subtitle_path": sub_info.get("subtitle_path", ""),
                                "target_lang": tlang,
                                "auto_subtitle": False,
                                "playlist_paths": [fp] + [str(p) for p in pl_paths if str(p) != fp and os.path.isfile(str(p))],
                            }
                            media_cards.append(card_payload)
                            res = {
                                "ok": True,
                                "opened_in_chat": True,
                                "media_type": mtype,
                                "file_path": fp,
                                "subtitle": sub_info,
                            }

                    elif fn_name == "prepare_subtitle":
                        vp = str(args.get("video_path") or "")
                        tlang = str(args.get("target_lang") or i18n.current_lang or "tr").lower()
                        force_re = bool(args.get("force_retranslate", False))
                        backend = str(args.get("backend") or "auto").strip().lower()
                        res = prepare_subtitle_for_video(
                            vp,
                            target_lang=tlang,
                            force_retranslate=force_re,
                            preferred_backend=backend,
                        )

                    elif fn_name == "library_insights":
                        act = str(args.get("action") or "counts")
                        if act == "counts":
                            res = {"ok": True, "counts": self.library_mgr.get_counts(), "folders": self.library_mgr.get_folders()}
                        elif act == "duplicates":
                            dups = self.library_mgr.find_duplicates(category=str(args.get("category") or ""), limit_groups=15)
                            res = {"ok": True, "duplicate_groups": dups}
                        elif act == "next_episode":
                            ep = self.library_mgr.get_next_episode(str(args.get("series_name") or ""))
                            res = {"ok": bool(ep), "episode": ep} if ep else {"ok": False, "error": "Dizi bölümü bulunamadı."}
                        else:
                            res = {"ok": False, "error": f"Bilinmeyen action: {act}"}

                    elif fn_name == "list_directory":
                        res = list_directory(
                            path=str(args.get("path") or "~"),
                            max_depth=int(args.get("max_depth") or 1),
                            max_entries=int(args.get("max_entries") or 120),
                            include_hidden=bool(args.get("include_hidden", False)),
                        )

                    elif fn_name == "find_files":
                        res = find_files(
                            query=str(args.get("query") or ""),
                            root_dir=str(args.get("root_dir") or ""),
                            ext=str(args.get("ext") or ""),
                            min_size_mb=float(args.get("min_size_mb") or 0.0),
                            modified_days=int(args.get("modified_days") or 0),
                            limit=int(args.get("limit") or 40),
                            library_mgr=self.library_mgr,
                        )

                    elif fn_name == "read_file_text":
                        res = read_file_text(
                            file_path=str(args.get("file_path") or args.get("path") or ""),
                            start_line=int(args.get("start_line") or 1),
                            end_line=int(args.get("end_line") or 200),
                            max_chars=int(args.get("max_chars") or 16000),
                        )

                    elif fn_name == "disk_usage_report":
                        res = disk_usage_report(
                            path=str(args.get("path") or ""),
                            top_n=int(args.get("top_n") or 12),
                        )

                    elif fn_name == "web_search":
                        q_ws = str(args.get("query") or "")
                        cat_ws = str(args.get("category") or "web").strip().lower()
                        enrich_arg = args.get("enrich_top", None)
                        res = web_search(
                            q_ws,
                            max_results=int(args.get("max_results") or 8),
                            category=cat_ws,
                            engine=str(args.get("engine") or "auto"),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                            enrich_top=int(enrich_arg) if enrich_arg is not None else None,
                        )
                        if cat_ws in ("images", "videos", "books", "torrents") and res.get("ok") and res.get("results"):
                            media_cards.append({
                                "media_type": "web_gallery",
                                "category": cat_ws,
                                "query": q_ws,
                                "results": list(res["results"])[:6],
                            })

                    elif fn_name == "fetch_webpage":
                        res = fetch_webpage(
                            str(args.get("url") or ""),
                            max_chars=int(args.get("max_chars") or 12000),
                            title_hint=str(args.get("title_hint") or ""),
                            source_domain=str(args.get("source_domain") or ""),
                        )

                    elif fn_name == "web_deep_research":
                        topic_dr = str(args.get("topic") or "")
                        res = web_deep_research(
                            topic_dr,
                            max_sources=int(args.get("max_sources") or 4),
                            include_videos=bool(args.get("include_videos", True)),
                        )
                        if res.get("ok") and res.get("videos"):
                            media_cards.append({
                                "media_type": "web_gallery",
                                "category": "videos",
                                "query": topic_dr,
                                "results": list(res["videos"])[:4],
                            })

                    elif fn_name == "fetch_rss_news":
                        res = fetch_rss_news(
                            str(args.get("topic_or_url") or "yapay zeka"),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                            limit=int(args.get("limit") or 10),
                        )

                    elif fn_name == "wayback_lookup":
                        res = wayback_lookup(
                            url=str(args.get("url") or ""),
                            year_from=str(args.get("year_from") or ""),
                            year_to=str(args.get("year_to") or ""),
                            target_date=str(args.get("target_date") or ""),
                            read_snapshot=bool(args.get("read_snapshot", True)),
                            max_snapshots=int(args.get("max_snapshots") or 8),
                        )

                    elif fn_name == "internet_archive_search":
                        res = internet_archive_search(
                            query=str(args.get("query") or ""),
                            mediatype=str(args.get("mediatype") or "all"),
                            year_from=str(args.get("year_from") or ""),
                            year_to=str(args.get("year_to") or ""),
                            include_files=bool(args.get("include_files", False)),
                            limit=int(args.get("limit") or 8),
                        )

                    elif fn_name == "fetch_youtube_transcript":
                        res = fetch_youtube_transcript(
                            str(args.get("url") or ""),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                        )

                    elif fn_name == "play_youtube_video":
                        raw_u = str(args.get("url") or "").strip()
                        q_yt = str(args.get("query") or "").strip()
                        yt_title = str(args.get("title") or "").strip()
                        yt_thumb = ""
                        tlang = str(args.get("target_lang") or i18n.current_lang or "tr").lower()
                        qual = str(args.get("quality") or "720p")

                        if not is_youtube_url(raw_u) and q_yt:
                            # URL yoksa YouTube'da arayıp en iyi eşleşmeyi aç
                            vr = web_search(q_yt, max_results=5, category="videos", lang=tlang)
                            cand_list = [it for it in (vr.get("results") or []) if is_youtube_url(str(it.get("url") or ""))]
                            if not cand_list:
                                cand_list = search_youtube_with_ytdlp(q_yt, max_results=3)
                            if cand_list:
                                raw_u = str(cand_list[0].get("url") or "")
                                yt_title = yt_title or str(cand_list[0].get("title") or "")
                                yt_thumb = str(cand_list[0].get("thumbnail_url") or "")

                        if not is_youtube_url(raw_u):
                            res = {"ok": False, "error": "Oynatılacak geçerli bir YouTube videosu bulunamadı."}
                        else:
                            canon = canonical_youtube_url(raw_u)
                            yt_thumb = yt_thumb or youtube_thumbnail_url(canon)
                            media_cards.append({
                                "media_type": "youtube",
                                "url": canon,
                                "title": yt_title or canon,
                                "thumbnail_url": yt_thumb,
                                "target_lang": tlang,
                                "quality": qual,
                            })
                            res = {
                                "ok": True,
                                "opened_in_chat": True,
                                "url": canon,
                                "title": yt_title or canon,
                            }

                    elif fn_name == "web_download_file":
                        res = web_download_file(
                            str(args.get("url") or ""),
                            filename=str(args.get("filename") or ""),
                            save_dir=str(args.get("save_dir") or ""),
                            target_video_path=str(args.get("target_video_path") or ""),
                            target_lang=str(args.get("target_lang") or i18n.current_lang or "tr"),
                            extract_subtitles=bool(args.get("extract_subtitles", True)),
                        )

                    elif fn_name == "get_weather_and_rates":
                        res = get_weather_and_rates(str(args.get("kind") or "weather"), str(args.get("query") or ""))

                    elif fn_name == "save_user_memory":
                        res = self.memory_store.add_memory(
                            str(args.get("fact") or ""),
                            category=str(args.get("category") or "notes"),
                            source="llm",
                        )

                    elif fn_name == "recall_user_memory":
                        items = self.memory_store.list_memories(query=str(args.get("query") or ""), limit=40)
                        res = {"ok": True, "count": len(items), "memories": items}

                    elif fn_name == "run_python_data_lab":
                        res = run_python_data_lab(
                            str(args.get("code") or ""),
                            title=str(args.get("title") or "Veri Analizi"),
                        )
                        media_cards.append({"media_type": "datalab", "result": res})

                    elif fn_name == "run_system_doctor":
                        res = run_system_doctor(focus=str(args.get("focus") or "all"))

                    elif fn_name == "transcribe_media":
                        res = transcribe_media(
                            str(args.get("source") or ""),
                            lang=str(args.get("lang") or i18n.current_lang or "tr"),
                        )

                    elif fn_name == "open_live_artifact":
                        art_title = str(args.get("title") or "Mini Uygulama")
                        art_kind = str(args.get("kind") or "html")
                        art_code = str(args.get("code") or "")
                        media_cards.append({"media_type": "artifact", "title": art_title, "kind": art_kind, "code": art_code})
                        res = {"ok": True, "opened_in_drawer": True, "title": art_title, "kind": art_kind, "chars": len(art_code)}

                    elif self.mcp_mgr and self.mcp_mgr.is_mcp_tool(fn_name):
                        res = self.mcp_mgr.call_tool(fn_name, args)

                    else:
                        res = {"ok": False, "error": f"Bilinmeyen araç: {fn_name}"}
                except Exception as exc:
                    res = {"ok": False, "error": str(exc)}

                tool_msgs.append({
                    "id": self._new_msg_id(),
                    "role": "tool",
                    "name": fn_name,
                    "tool_call_id": tc_id,
                    "native_tool": is_native,
                    "hidden_replay": True,
                    "content": json.dumps(res, ensure_ascii=False),
                })

            self._lib_web_tools_done.emit(tool_msgs, media_cards)

        threading.Thread(target=_worker, daemon=True).start()

    @pyqtSlot(list, list)
    def _on_lib_web_tools_done(self, tool_msgs: list, media_cards: list):
        self.llm_engine.set_tool_active(False, "")
        act_card = getattr(self, "_pending_tool_activity_card", None)
        self._pending_tool_activity_card = None
        if act_card is not None:
            try:
                act_card.mark_done(tool_msgs or [])
            except Exception:
                pass
        self._refresh_memory_badge()
        for mc in (media_cards or []):
            self.open_library_media_card(mc)
        for tm in (tool_msgs or []):
            self._messages.append(tm)
        self._save_current_session()
        self._update_context_bar()

        queued_mut = list(getattr(self, "_queued_file_mut_calls", None) or [])
        if queued_mut:
            self._queued_file_mut_calls = []
            self._present_file_action_requests(queued_mut)
            return

        self._loop_turn += 1
        if self.llm_engine.is_running() and self._loop_turn <= 8 and not self._stop_stream:
            self._trigger_llm_for_current_history(allow_tools=True)

    # ---- Onaylı AI Dosya Değiştirme / Taşıma / Silme Akışı ----
    def _present_file_action_requests(self, req_items: list):
        """
        AI'ın talep ettiği dosya düzenleme / taşıma / silme / klasör açma işlemlerini planlar
        ve diske dokunmadan önce sohbet içinde kullanıcı onay kartı (InlineFileActionCard) gösterir.
        """
        if not hasattr(self, "_pending_file_action_cards"):
            self._pending_file_action_cards = []
        error_tools = []
        added_cards = 0

        for tc_id, fn_name, args, is_native in (req_items or [])[:4]:
            plan = plan_file_action(fn_name, args or {})
            if not plan.get("ok"):
                err_msg = plan.get("error") or i18n.pick("Dosya işlemi güvenlik kontrolünden geçemedi.", "File action blocked by safety check.")
                error_tools.append((tc_id, fn_name, err_msg, is_native))
                continue

            card = InlineFileActionCard(
                plan=plan,
                tool_call_id=tc_id if is_native else "",
                parent=self.messages_widget,
            )
            card._tool_name = fn_name
            card._is_native_tool = is_native
            card._raw_tc_id = tc_id
            card.approved.connect(self._on_file_action_approved)
            card.rejected.connect(self._on_file_action_rejected)

            if hasattr(self, "_set_welcome_visible"):
                self._set_welcome_visible(False)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._pending_file_action_cards.append(card)
            added_cards += 1
            self._scroll_to_bottom()

        if error_tools:
            for tc_id, fn_name, err_msg, is_native in error_tools:
                self._messages.append({
                    "id": self._new_msg_id(),
                    "role": "tool",
                    "name": fn_name,
                    "tool_call_id": tc_id,
                    "native_tool": is_native,
                    "hidden_replay": True,
                    "content": json.dumps({"ok": False, "status": "blocked_or_error", "error": err_msg}, ensure_ascii=False),
                })
            self._save_current_session()
            if added_cards == 0 and self.llm_engine.is_running() and self._loop_turn < 8 and not self._stop_stream:
                self._loop_turn += 1
                self._trigger_llm_for_current_history(allow_tools=True)

    def _on_file_action_approved(self, card: InlineFileActionCard, create_backup: bool, delete_mode: str):
        res = execute_file_action(card.plan, create_backup=create_backup, delete_mode=delete_mode)
        ok = bool(res.get("ok"))
        msg = str(res.get("message") or res.get("error") or ("Tamamlandı" if ok else "Hata"))
        card.mark_finished(ok, msg)
        self._finalize_file_action_card(card, res)

    def _on_file_action_rejected(self, card: InlineFileActionCard):
        self._finalize_file_action_card(
            card,
            {"ok": False, "status": "cancelled_by_user", "message": "Kullanıcı dosya işlemini reddetti."},
        )

    def _finalize_file_action_card(self, card: InlineFileActionCard, result_payload: dict):
        pending = getattr(self, "_pending_file_action_cards", None)
        if isinstance(pending, list) and card in pending:
            pending.remove(card)

        tc_id = getattr(card, "_raw_tc_id", "") or card.tool_call_id
        is_native = bool(getattr(card, "_is_native_tool", False) and tc_id)
        self._messages.append({
            "id": self._new_msg_id(),
            "role": "tool",
            "name": getattr(card, "_tool_name", "edit_or_create_file"),
            "tool_call_id": tc_id or f"file_{int(time.time() * 1000)}",
            "native_tool": is_native,
            "hidden_replay": True,
            "content": json.dumps(result_payload, ensure_ascii=False),
        })
        self._save_current_session()
        self._update_context_bar()

        # Aynı turdaki tüm onay kartları yanıtlandıysa modele sonucu bildir
        if not pending and self.llm_engine.is_running() and not self._is_generating and self._loop_turn < 8 and not self._stop_stream:
            self._loop_turn += 1
            QTimer.singleShot(150, lambda: self._trigger_llm_for_current_history(allow_tools=True))

    def open_library_media_card(self, payload: dict):
        """Kütüphaneden veya LLM araç çağrısından gelen medya/font/grafik/artifact'ı doğrudan sohbet içine gömer."""
        if not isinstance(payload, dict):
            return
        mtype = str(payload.get("media_type") or "").lower()

        if mtype == "artifact":
            self.artifact_drawer.load_artifact(
                title=str(payload.get("title") or "Mini Uygulama"),
                code=str(payload.get("code") or ""),
                kind=str(payload.get("kind") or "html"),
                show_panel=True,
            )
            return

        if mtype == "datalab":
            card = InlineDataLabCard(payload.get("result") or {}, parent=self.messages_widget)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()
            return

        if mtype == "web_gallery":
            card = InlineWebGalleryCard(
                category=str(payload.get("category") or "web"),
                query=str(payload.get("query") or ""),
                results=payload.get("results") or [],
                parent=self.messages_widget,
            )
            card.summarize_video_requested.connect(self._on_summarize_web_video)
            card.play_video_requested.connect(self._on_play_web_video)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()
            return

        if mtype == "youtube":
            yt_u = str(payload.get("url") or "").strip()
            if not yt_u:
                return
            prev_yt = getattr(self, "_last_youtube_card", None)
            if prev_yt is not None:
                try:
                    prev_yt.stop_media()
                except RuntimeError:
                    pass
            card = InlineYouTubeVideoCard(
                url=yt_u,
                title=str(payload.get("title") or ""),
                thumbnail_url=str(payload.get("thumbnail_url") or ""),
                target_lang=str(payload.get("target_lang") or i18n.current_lang or "tr"),
                quality=str(payload.get("quality") or "720p"),
                auto_resolve=bool(payload.get("auto_resolve", True)),
                autoplay=bool(payload.get("autoplay", True)),
                parent=self.messages_widget,
            )
            card.summarize_requested.connect(self._on_summarize_web_video)
            self._last_youtube_card = card
            if hasattr(self, "_set_welcome_visible"):
                self._set_welcome_visible(False)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()
            return

        fp = str(payload.get("file_path") or "")
        if not fp or not os.path.exists(fp):
            return

        card = None
        if mtype == "music":
            pl_paths = payload.get("playlist_paths") or [fp]
            tracks = []
            for p in pl_paths:
                it = self.library_mgr.get_item_by_path(p) or {}
                tracks.append({
                    "path": p,
                    "title": it.get("title") or Path(p).stem,
                    "artist": it.get("author", ""),
                    "album": it.get("album", ""),
                })
            card = InlineLibraryMusicCard(tracks, parent=self.messages_widget)
            card.play_requested.connect(self.play_library_music_requested.emit)
            self._last_music_card = card
            self.play_library_music_requested.emit(tracks, 0)
        elif mtype in ("movies", "series"):
            card = InlineLibraryVideoCard(
                video_path=fp,
                category=mtype,
                subtitle_path=str(payload.get("subtitle_path") or ""),
                target_lang=str(payload.get("target_lang") or i18n.current_lang or "tr"),
                auto_prepare_subtitle=bool(payload.get("auto_subtitle", True)),
                parent=self.messages_widget,
            )
            card.watch_progress_updated.connect(self.library_mgr.save_watch_progress)
            self._last_video_card = card
        elif mtype == "fonts":
            card = InlineLibraryFontCard(fp, parent=self.messages_widget)
        elif mtype == "images":
            card = _InlineImagePreview({"path": fp, "model_name": Path(fp).name}, parent=self.messages_widget)
            card.send_to_video.connect(self.studio_send_to_video_i2v.emit)

        if card is not None:
            if hasattr(self, "_set_welcome_visible"):
                self._set_welcome_visible(False)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            self._scroll_to_bottom()

    def sync_active_music_track(self, file_path: str, _index: int = 0):
        """Alt mini çalarda aktif parça değiştiğinde son sohbet içi müzik kartındaki vurguyu günceller."""
        card = getattr(self, "_last_music_card", None)
        if card is not None and file_path:
            try:
                card.set_active_track_path(file_path)
            except RuntimeError:
                self._last_music_card = None

    def _on_play_web_video(self, url: str, title: str, thumbnail_url: str = ""):
        if not url:
            return
        self.open_library_media_card({
            "media_type": "youtube",
            "url": url,
            "title": title,
            "thumbnail_url": thumbnail_url,
            "target_lang": i18n.current_lang or "tr",
            "quality": "720p",
        })

    def _on_summarize_web_video(self, url: str, title: str):
        if not url:
            return
        prompt = i18n.pick(
            f"Şu YouTube videosunun altyazısını çekip zaman damgalarıyla detaylı özetle: {title} ({url})",
            f"Fetch the transcript of this YouTube video and summarize it with timestamps: {title} ({url})",
        )
        self.ask_about_library_item(prompt, {"url": url, "title": title})

    def _adjust_chat_font(self, delta: int):
        """Sohbet içinde Ctrl+/Ctrl-/Ctrl+0 ile anlık yazı boyutu yakınlaştırma (10..24 px)."""
        fs = dict(self.config.get_font_sizes())
        cur = int(fs.get("chat", DEFAULT_FONT_SIZES["chat"]))
        new_sz = DEFAULT_FONT_SIZES["chat"] if delta == 0 else max(10, min(24, cur + int(delta)))
        if new_sz == cur and delta != 0:
            return
        fs["chat"] = new_sz
        self.config.set("font_sizes", fs)
        self.chat_font_changed.emit(fs)

    def ask_about_library_item(self, prompt_text: str, item: dict):
        """Kütüphane sekmesindeki 'Sohbette Özetle' butonundan gelen istemi doğrudan sohbete iletir."""
        if not prompt_text:
            return
        if self.llm_engine.is_running() and not self._is_generating:
            self._dispatch_user_message(display_text=prompt_text, api_content=prompt_text)
        else:
            self.input_field.setPlainText(prompt_text)
            self.input_field.setFocus()
