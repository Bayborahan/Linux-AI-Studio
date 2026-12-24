"""ChatView Mixin — Süper güçler (Hafıza, Makro, Ses, AI Konsey), mesaj düzenleme ve oturum geçmişi."""
import datetime
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

import requests
from PyQt6.QtCore import QEvent, Qt, pyqtSlot
from PyQt6.QtWidgets import QHBoxLayout, QInputDialog, QLabel, QListWidgetItem, QMessageBox

from core.i18n import i18n
from core.voice_transcriber import extract_clickable_timestamps, transcribe_audio_wav
from ui.widgets.chat.stream_worker import _HistoryRowWidget
from ui.widgets.chat.terminal_card import InlineTerminalCard
from ui.widgets.chat.turn_widgets import AssistantTurnWidget, UserTurnWidget
from ui.widgets.chat_media_cards import InlineStudioTaskCard
from ui.widgets.music.icons import load_svg_icon
from ui.widgets.chat_superpowers_ui import (
    InlineCouncilCard,
    InlineTimestampJumpBar,
    MacroManagerDialog,
    MemoryManagerDialog,
)

_DEFAULT_CHATS_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/chats.json"))


def _get_chats_db_path() -> Path:
    mod = sys.modules.get("ui.views.chat_view")
    return getattr(mod, "CHATS_DB_PATH", _DEFAULT_CHATS_DB_PATH) if mod is not None else _DEFAULT_CHATS_DB_PATH


class ChatSessionsAndSuperpowersMixin:
    """Hafıza, makro, sesli sohbet, AI Konsey, mesaj aksiyonları ve sohbet geçmişi yönetimi."""

    def _refresh_memory_badge(self):
        if hasattr(self, "memory_btn"):
            self.memory_btn.setText(str(self.memory_store.count()))

    def _open_memory_dialog(self):
        dlg = MemoryManagerDialog(self.memory_store, auto_inject=self._memory_auto_inject, parent=self)
        dlg.exec()
        self._memory_auto_inject = dlg.chk_auto.isChecked()
        self._refresh_memory_badge()

    def _open_macros_dialog(self):
        dlg = MacroManagerDialog(self.macro_mgr, parent=self)
        dlg.run_macro_requested.connect(self._apply_macro_command)
        dlg.exec()

    @pyqtSlot(str)
    def _apply_macro_command(self, cmd: str):
        needs_arg = cmd in ("/derin-arastir", "/youtube", "/konsey")
        if needs_arg:
            self.input_field.setPlainText(f"{cmd} ")
            self.input_field.setFocus()
            cur = self.input_field.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            self.input_field.setTextCursor(cur)
        else:
            self.input_field.setPlainText(cmd)
            self._handle_send()

    def _run_quick_system_doctor(self):
        self.input_field.setPlainText("/sistem-doktoru")
        self._handle_send()

    def _on_voice_btn_toggled(self, checked: bool):
        if checked:
            ok, info = self._mic_recorder.start()
            if not ok:
                self.voice_btn.blockSignals(True)
                self.voice_btn.setChecked(False)
                self.voice_btn.blockSignals(False)
                QMessageBox.information(self, "Jarvis Sesli Sohbet", info)
                return
            self.voice_btn.setText("")
            self.voice_btn.setIcon(load_svg_icon("music_stop.svg", "#ffffff", 15))
            self.voice_btn.setStyleSheet("background: #dc2626; color: white; border-radius: 6px;")
            self.loop_badge.setText(i18n.tr("chat.voice_listening", "Dinleniyor... Durdurmak için tekrar tıklayın"))
            self.loop_badge.setVisible(True)
        else:
            self.voice_btn.setText("")
            self.voice_btn.setIcon(load_svg_icon("ui_mic.svg", "#f87171", 16))
            self.voice_btn.setStyleSheet("")
            wav = self._mic_recorder.stop()
            if not wav:
                self.loop_badge.setVisible(False)
                return
            self.loop_badge.setText(i18n.tr("chat.voice_transcribing", "Yerel Whisper ile çözümleniyor..."))
            self.loop_badge.setVisible(True)
            tlang = i18n.current_lang or "tr"

            def _tr_worker():
                res = transcribe_audio_wav(wav, lang=tlang)
                self._voice_done.emit(res)

            threading.Thread(target=_tr_worker, daemon=True).start()

    @pyqtSlot(dict)
    def _on_voice_transcribed(self, res: dict):
        self.loop_badge.setVisible(False)
        if not res.get("ok") or not (res.get("text") or "").strip():
            QMessageBox.information(
                self,
                i18n.pick("Jarvis Sesli Sohbet", "Jarvis Voice Chat"),
                res.get("error") or i18n.pick("Konuşma metne dönüştürülemedi.", "Could not transcribe speech."),
            )
            return
        spoken = res["text"].strip()
        self._jarvis_reply_speak = True
        self.input_field.setPlainText(spoken)
        self._handle_send()

    def _post_process_final_answer(self, answer_text: str):
        if not answer_text:
            return
        ts_list = extract_clickable_timestamps(answer_text)
        if len(ts_list) >= 2:
            bar = InlineTimestampJumpBar(ts_list, parent=self.messages_widget)
            bar.jump_requested.connect(self._seek_active_media_to)
            h = QHBoxLayout()
            h.addWidget(bar, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)

        hm = re.search(r"```html\s*\n([\s\S]*?)```", answer_text, flags=re.IGNORECASE)
        if hm:
            html_code = hm.group(1).strip()
            if len(html_code) >= 180 and ("<script" in html_code.lower() or "<!doctype html" in html_code.lower() or "<html" in html_code.lower()):
                self.artifact_drawer.load_artifact(
                    title=i18n.pick("Sohbet Mini Uygulaması", "Chat Mini App"),
                    code=html_code,
                    kind="html",
                    show_panel=False,
                )

        if self._jarvis_reply_speak:
            self._jarvis_reply_speak = False
            try:
                from core.local_tts import LocalTTSSpeaker, strip_markdown_for_speech
                clean_s = strip_markdown_for_speech(answer_text)[:1500]
                if clean_s:
                    LocalTTSSpeaker.speak(clean_s, lang=i18n.current_lang or "tr")
            except Exception:
                pass

    @pyqtSlot(int)
    def _seek_active_media_to(self, seconds: int):
        if self._last_video_card is not None:
            try:
                self._last_video_card.seek_to_seconds(seconds)
                return
            except RuntimeError:
                self._last_video_card = None
        self.seek_library_music_requested.emit(int(seconds))

    def _run_ai_council(self, question: str):
        """Aynı soruyu sırayla Mimar + Güvenlik/Risk Denetçisi + Hakem Sentezi olarak çözer (ek VRAM gerektirmez)."""
        q = (question or "").strip()
        if not q:
            return
        uid = self._new_msg_id()
        msg_obj = {"id": uid, "role": "user", "content": q, "display": f"⚔️ [AI Konsey] {q}", "ts": time.strftime("%H:%M")}
        self._messages.append(msg_obj)
        self._add_user_widget(msg_obj)
        self._save_current_session()

        if not self.llm_engine.is_running():
            aid = self._new_msg_id()
            self._add_assistant_widget(
                {
                    "id": aid,
                    "role": "assistant",
                    "content": i18n.pick("AI Konsey için önce bir yerel dil modeli yükleyin.", "Load a local LLM first to run AI Council."),
                    "thinking": "",
                    "stats": {},
                },
                render_rich=True,
            )
            return

        card = InlineCouncilCard(q, parent=self.messages_widget)
        h = QHBoxLayout()
        h.addWidget(card, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)
        self._scroll_to_bottom()

        self._is_generating = True
        self.send_btn.setVisible(False)
        self.stop_btn.setVisible(True)
        self._stop_stream = False

        gw_port = self.gateway.port if self.gateway else self.llm_engine.internal_port
        gw_key = self.gateway.api_key if self.gateway else ""
        url = f"http://127.0.0.1:{gw_port}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {gw_key}"} if gw_key else {}
        model_name = self.llm_engine.current_model_name or "local"

        def _call_role(sys_msg: str, user_msg: str) -> str:
            payload = {
                "model": model_name,
                "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": user_msg}],
                "stream": False,
                "temperature": 0.55,
            }
            r = requests.post(url, json=payload, headers=headers, timeout=180)
            r.raise_for_status()
            d = r.json()
            return (((d.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""

        def _council_worker():
            try:
                arch_txt = _call_role(
                    "Sen Kıdemli Sistem Mimarı'sın. Soruya en temiz, ölçeklenebilir, uygulanabilir mimari çözümü ve somut adımları sun (Türkçe, öz ve net).",
                    q,
                )
                self._council_step_done.emit(card, "architect", arch_txt, False)
                if self._stop_stream:
                    self._council_step_done.emit(card, "judge", "Kullanıcı tarafından durduruldu.", True)
                    return

                crit_txt = _call_role(
                    "Sen Güvenlik, Performans ve Risk Denetçisi'sin. Mimarin önerisini acımasızca ama yapıcı şekilde incele; gizli bug, güvenlik açığı, darboğaz ve alternatif yaklaşımları belirt (Türkçe, maddeli).",
                    f"Soru: {q}\n\nMimarın Önerisi:\n{arch_txt}",
                )
                self._council_step_done.emit(card, "critic", crit_txt, False)
                if self._stop_stream:
                    self._council_step_done.emit(card, "judge", "Kullanıcı tarafından durduruldu.", True)
                    return

                judge_txt = _call_role(
                    "Sen Baş Hakem'sin. Mimar ve Güvenlik Denetçisi'nin görüşlerini birleştirerek en sağlam, dengeli, doğrudan uygulanabilir nihai kararı ve eylem planını yaz (Türkçe).",
                    f"Soru: {q}\n\n[Mimar]:\n{arch_txt}\n\n[Güvenlik & Risk Denetçisi]:\n{crit_txt}",
                )
                self._council_step_done.emit(card, "judge", judge_txt, True)
            except Exception as exc:
                self._council_step_done.emit(card, "judge", f"⚠ Konsey hatası: {exc}", True)

        threading.Thread(target=_council_worker, daemon=True).start()

    @pyqtSlot(object, str, str, bool)
    def _on_council_step_done(self, card: InlineCouncilCard, role_key: str, text: str, finished_all: bool):
        status_map = {
            "architect": i18n.pick("🏗️ Mimar tamamladı • 🛡️ Denetçi inceliyor...", "🏗️ Architect done • 🛡️ Critic reviewing..."),
            "critic": i18n.pick("🛡️ Denetçi tamamladı • ⚖️ Hakem sentezliyor...", "🛡️ Critic done • ⚖️ Judge synthesizing..."),
            "judge": i18n.pick("✓ AI Konsey Tamamlandı", "✓ AI Council Completed"),
        }
        card.set_status(status_map.get(role_key, ""))
        card.set_role_text(role_key, text, select_tab=(role_key == "judge"))
        if finished_all:
            self._is_generating = False
            self.stop_btn.setVisible(False)
            self.send_btn.setVisible(True)
            self._messages.append({
                "id": self._new_msg_id(),
                "role": "assistant",
                "content": f"[AI Konsey — Hakem Sentezi]\n\n{text}",
                "thinking": "",
                "stats": {},
            })
            self._save_current_session()
            self._update_context_bar()
            self._scroll_to_bottom()

    def _find_msg_index(self, msg_id: str) -> int:
        for i, m in enumerate(self._messages):
            if m.get("id") == msg_id:
                return i
        return -1

    @pyqtSlot(str)
    def _delete_single_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        self._messages.pop(idx)
        self._rebuild_all_message_widgets()
        self._save_current_session()
        self._update_context_bar()

    @pyqtSlot(str)
    def _edit_user_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        cur_txt = str(self._messages[idx].get("display") or self._messages[idx].get("content") or "")
        new_txt, ok = QInputDialog.getMultiLineText(
            self, "Mesajı Düzenle", "Düzenlenmiş mesaj (bu noktadan sonrası yeniden üretilir):", cur_txt
        )
        if not ok or not new_txt.strip():
            return
        self._messages = self._messages[:idx]
        self._rebuild_all_message_widgets()
        self._dispatch_user_message(display_text=new_txt.strip(), api_content=new_txt.strip())

    @pyqtSlot(str)
    def _regenerate_assistant_message(self, msg_id: str):
        if self._is_generating or not self.llm_engine.is_running():
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        self._messages = self._messages[:idx]
        self._rebuild_all_message_widgets()
        self._save_current_session()
        self._loop_turn = 0
        self._trigger_llm_for_current_history(allow_tools=True)

    @pyqtSlot(str)
    def _fork_from_message(self, msg_id: str):
        if self._is_generating:
            return
        idx = self._find_msg_index(msg_id)
        if idx < 0:
            return
        cloned = [dict(m, id=self._new_msg_id()) for m in self._messages[:idx + 1]]
        new_sid = f"chat_{int(time.time() * 1000)}"
        orig_title = self._sessions.get(self._current_session_id, {}).get("title", "Sohbet")
        self._current_session_id = new_sid
        self._messages = cloned
        self._sessions[new_sid] = {"title": f"⑂ {orig_title[:28]}", "updated": int(time.time()), "messages": []}
        self._save_current_session(preserve_title=True)
        self._rebuild_all_message_widgets()
        self._update_context_bar()

    def _add_user_widget(self, msg_obj: dict):
        if hasattr(self, "_set_welcome_visible"):
            self._set_welcome_visible(False)
        w = UserTurnWidget(
            msg_id=msg_obj["id"],
            display_text=str(msg_obj.get("display") or msg_obj.get("content") or ""),
            img_path=msg_obj.get("img_path") or None,
            img_paths=msg_obj.get("img_paths") or [],
            attachments=msg_obj.get("attachments") or [],
            timestamp=msg_obj.get("ts") or "",
            parent=self.messages_widget,
        )
        w.delete_requested.connect(self._delete_single_message)
        w.edit_requested.connect(self._edit_user_message)
        w.fork_requested.connect(self._fork_from_message)
        self.messages_layout.addWidget(w)
        self._scroll_to_bottom()

    def _add_assistant_widget(self, msg_obj: dict, render_rich: bool = True) -> AssistantTurnWidget:
        if hasattr(self, "_set_welcome_visible"):
            self._set_welcome_visible(False)
        turn = AssistantTurnWidget(
            msg_id=msg_obj["id"],
            initial_answer=str(msg_obj.get("content") or ""),
            initial_thinking=str(msg_obj.get("thinking") or ""),
            stats=msg_obj.get("stats") or {},
            render_rich=render_rich,
            parent=self.messages_widget,
        )
        turn.delete_requested.connect(self._delete_single_message)
        turn.regenerate_requested.connect(self._regenerate_assistant_message)
        turn.fork_requested.connect(self._fork_from_message)
        turn.studio_bridge_requested.connect(self.studio_bridge_requested.emit)
        turn.sketch_attached.connect(self._on_sketch_attached)
        h = QHBoxLayout()
        h.addWidget(turn, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)
        self._scroll_to_bottom()
        return turn

    def _add_replay_tool_widget(self, msg_obj: dict):
        if msg_obj.get("hidden_replay"):
            return
        sm = msg_obj.get("studio_media")
        if isinstance(sm, dict) and isinstance(sm.get("record"), dict):
            card = InlineStudioTaskCard(
                plan=sm.get("plan") or {"category": sm.get("category", "photo")},
                replay_record=sm["record"],
                parent=self.messages_widget,
            )
            card.open_in_studio_requested.connect(self.studio_open_result_requested.emit)
            card.send_to_video_i2v_requested.connect(self.studio_send_to_video_i2v.emit)
            h = QHBoxLayout()
            h.addWidget(card, 92)
            h.addStretch(8)
            self.messages_layout.addLayout(h)
            return
        card = InlineTerminalCard(
            command=str(msg_obj.get("command") or "terminal"),
            auto_run=False,
            auto_feed=False,
            is_agent=True,
            cwd=str(msg_obj.get("cwd") or self._agent_cwd),
            replay_output=str(msg_obj.get("content") or ""),
            replay_exit_code=int(msg_obj.get("exit_code", 0)),
            parent=self.messages_widget,
        )
        h = QHBoxLayout()
        h.addWidget(card, 92)
        h.addStretch(8)
        self.messages_layout.addLayout(h)

    def _rebuild_all_message_widgets(self):
        self._clear_chat_widgets()
        if hasattr(self, "_set_welcome_visible"):
            self._set_welcome_visible(not bool(self._messages))
        for m in self._messages:
            if not m.get("id"):
                m["id"] = self._new_msg_id()
            r = m.get("role")
            if r == "user":
                self._add_user_widget(m)
            elif r == "tool":
                self._add_replay_tool_widget(m)
            else:
                turn = self._add_assistant_widget(m, render_rich=True)
                if not m.get("content") and m.get("tool_calls"):
                    cmd = self._extract_cmd_from_tool_call(m["tool_calls"][0])
                    if cmd:
                        turn.mark_tool_invoked(cmd)

    def eventFilter(self, obj, event):
        if (
            hasattr(self, "scroll_area")
            and obj is self.scroll_area.viewport()
            and event.type() == QEvent.Type.Resize
        ):
            vp_w = obj.width()
            if vp_w > 0:
                self.messages_widget.setMaximumWidth(vp_w)
            self._position_jump_bottom_btn()
        return super().eventFilter(obj, event)

    def _position_jump_bottom_btn(self):
        btn = getattr(self, "jump_bottom_btn", None)
        if btn is None or not hasattr(self, "scroll_area"):
            return
        vp = self.scroll_area.viewport()
        btn.adjustSize()
        x = max(8, vp.width() - btn.width() - 16)
        y = max(8, vp.height() - btn.height() - 14)
        btn.move(x, y)

    def _on_scroll_value_changed(self, value: int):
        if getattr(self, "_programmatic_scroll", False):
            return
        sb = self.scroll_area.verticalScrollBar()
        max_v = sb.maximum()
        scrolled_up = (max_v > 24) and (value < max_v - 48)
        self._user_scrolled_up = scrolled_up
        btn = getattr(self, "jump_bottom_btn", None)
        if btn is not None and btn.isVisible() != scrolled_up:
            btn.setVisible(scrolled_up)
            if scrolled_up:
                self._position_jump_bottom_btn()
                btn.raise_()

    def _on_scroll_range_changed(self, _min_v: int, max_v: int):
        if getattr(self, "_user_scrolled_up", False):
            return
        sb = self.scroll_area.verticalScrollBar()
        if max_v > 0 and sb.value() != max_v:
            self._programmatic_scroll = True
            try:
                sb.setValue(max_v)
            finally:
                self._programmatic_scroll = False

    def _apply_scroll_to_bottom(self):
        if getattr(self, "_user_scrolled_up", False):
            return
        sb = self.scroll_area.verticalScrollBar()
        max_v = sb.maximum()
        if sb.value() != max_v:
            self._programmatic_scroll = True
            try:
                sb.setValue(max_v)
            finally:
                self._programmatic_scroll = False

    def _jump_to_bottom(self):
        self._user_scrolled_up = False
        btn = getattr(self, "jump_bottom_btn", None)
        if btn is not None:
            btn.setVisible(False)
        self._scroll_to_bottom(force=True)

    def _scroll_to_bottom(self, force: bool = False):
        if force:
            self._user_scrolled_up = False
        elif getattr(self, "_user_scrolled_up", False):
            return
        self._apply_scroll_to_bottom()
        tmr = getattr(self, "_scroll_timer", None)
        if tmr is not None and not tmr.isActive():
            tmr.start()

    def _load_sessions(self) -> dict:
        db_path = _get_chats_db_path()
        if db_path.is_file():
            try:
                data = json.loads(db_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                pass
        return {}

    def _write_sessions_disk(self):
        db_path = _get_chats_db_path()
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = db_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._sessions, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, db_path)
        except Exception:
            pass

    def _save_current_session(self, preserve_title: bool = False):
        if not self._current_session_id:
            return
        if not self._messages:
            if self._current_session_id in self._sessions:
                del self._sessions[self._current_session_id]
                self._write_sessions_disk()
                self._populate_history_list()
            return

        existing_title = self._sessions.get(self._current_session_id, {}).get("title", "")
        if preserve_title and existing_title:
            title = existing_title
        elif existing_title and existing_title.startswith("⑂ "):
            title = existing_title
        else:
            first_c = self._messages[0].get("display") or self._messages[0].get("content", "")
            if isinstance(first_c, list):
                first_c = " ".join(p.get("text", "") for p in first_c if isinstance(p, dict) and p.get("type") == "text")
            title = str(first_c)[:36].replace("\n", " ").strip() or "Sohbet"

        compact_msgs = []
        for m in self._messages:
            c = m.get("content", "")
            if isinstance(c, list):
                c = "[Görsel] " + " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            rec = {
                "id": m.get("id") or self._new_msg_id(),
                "role": m.get("role", "user"),
                "content": c,
                "display": m.get("display", ""),
                "img_path": m.get("img_path", ""),
                "img_paths": m.get("img_paths", []),
                "attachments": m.get("attachments", []),
                "ts": m.get("ts", ""),
                "thinking": m.get("thinking", ""),
                "stats": m.get("stats", {}),
            }
            for extra_k in (
                "tool_calls", "tool_call_id", "name", "native_tool", "command",
                "exit_code", "cwd", "studio_media", "hidden_replay",
            ):
                if extra_k in m:
                    rec[extra_k] = m[extra_k]
            compact_msgs.append(rec)

        was_pinned = bool(self._sessions.get(self._current_session_id, {}).get("pinned", False))
        self._sessions[self._current_session_id] = {
            "title": title,
            "updated": int(time.time()),
            "pinned": was_pinned,
            "messages": compact_msgs,
        }
        self._write_sessions_disk()
        self._populate_history_list()

    @staticmethod
    def _session_matches_query(sdata: dict, query_low: str) -> bool:
        if not query_low:
            return True
        if query_low in str(sdata.get("title") or "").lower():
            return True
        for m in (sdata.get("messages") or []):
            if query_low in str(m.get("display") or "").lower():
                return True
            if query_low in str(m.get("content") or "").lower():
                return True
        return False

    @staticmethod
    def _history_date_bucket(updated_ts: int, is_pinned: bool) -> str:
        if is_pinned:
            return "pinned"
        try:
            today = datetime.date.today()
            dt = datetime.date.fromtimestamp(int(updated_ts or 0))
            delta = (today - dt).days
            if delta <= 0:
                return "today"
            if delta == 1:
                return "yesterday"
            if delta <= 7:
                return "week"
        except Exception:
            pass
        return "older"

    def _populate_history_list(self):
        self.history_list.clear()
        q = self.history_search.text().strip().lower() if hasattr(self, "history_search") else ""
        ordered = sorted(self._sessions.items(), key=lambda kv: kv[1].get("updated", 0), reverse=True)

        buckets = {"pinned": [], "today": [], "yesterday": [], "week": [], "older": []}
        for sid, sdata in ordered:
            if not self._session_matches_query(sdata, q):
                continue
            b = self._history_date_bucket(sdata.get("updated", 0), bool(sdata.get("pinned", False)))
            buckets[b].append((sid, sdata))

        group_labels = [
            ("pinned", i18n.tr("chat.history_pinned", "Sabitlenenler")),
            ("today", i18n.tr("chat.history_today", "Bugün")),
            ("yesterday", i18n.tr("chat.history_yesterday", "Dün")),
            ("week", i18n.tr("chat.history_week", "Bu Hafta")),
            ("older", i18n.tr("chat.history_older", "Daha Eski")),
        ]

        for key, label in group_labels:
            entries = buckets[key]
            if not entries:
                continue
            hdr_item = QListWidgetItem(self.history_list)
            hdr_item.setFlags(Qt.ItemFlag.NoItemFlags)
            hdr_lbl = QLabel(label)
            hdr_lbl.setProperty("class", "history-date-header")
            hdr_lbl.setContentsMargins(6, 4, 4, 2)
            hdr_item.setSizeHint(hdr_lbl.sizeHint())
            self.history_list.addItem(hdr_item)
            self.history_list.setItemWidget(hdr_item, hdr_lbl)

            for sid, sdata in entries:
                title = sdata.get("title", sid)
                is_pinned = bool(sdata.get("pinned", False))
                item = QListWidgetItem(self.history_list)
                row_w = _HistoryRowWidget(
                    sid,
                    title,
                    is_current=(sid == self._current_session_id),
                    is_pinned=is_pinned,
                    parent=self.history_list,
                )
                row_w.select_clicked.connect(self._open_session_by_id)
                row_w.pin_clicked.connect(self._toggle_pin_session)
                row_w.rename_clicked.connect(self._rename_session_by_id)
                row_w.delete_clicked.connect(self._delete_session_by_id)
                item.setSizeHint(row_w.sizeHint())
                self.history_list.addItem(item)
                self.history_list.setItemWidget(item, row_w)

    @pyqtSlot(str)
    def _toggle_pin_session(self, sid: str):
        sdata = self._sessions.get(sid)
        if not sdata:
            return
        sdata["pinned"] = not bool(sdata.get("pinned", False))
        self._write_sessions_disk()
        self._populate_history_list()

    @pyqtSlot(str)
    def _open_session_by_id(self, sid: str):
        if self._is_generating:
            return
        sdata = self._sessions.get(sid)
        if not sdata:
            return
        self._current_session_id = sid
        self._messages = [dict(m, id=m.get("id") or self._new_msg_id()) for m in sdata.get("messages", [])]
        self._rebuild_all_message_widgets()
        self._populate_history_list()
        self._update_context_bar()

    @pyqtSlot(str)
    def _rename_session_by_id(self, sid: str):
        sdata = self._sessions.get(sid)
        if not sdata:
            return
        new_t, ok = QInputDialog.getText(
            self,
            i18n.tr("chat.rename_title", "Sohbeti Yeniden Adlandır"),
            i18n.tr("chat.rename_prompt", "Yeni başlık:"),
            text=sdata.get("title", ""),
        )
        if ok and new_t.strip():
            sdata["title"] = new_t.strip()
            self._write_sessions_disk()
            self._populate_history_list()

    @pyqtSlot(str)
    def _delete_session_by_id(self, sid: str):
        if sid not in self._sessions:
            return
        title = self._sessions[sid].get("title", sid)
        ans = QMessageBox.question(
            self,
            i18n.tr("chat.delete_session_title", "Sohbeti Sil"),
            i18n.tr("chat.delete_session_msg", "'{title}' sohbetini kalıcı olarak silmek istiyor musunuz?", title=title),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        del self._sessions[sid]
        self._write_sessions_disk()
        if sid == self._current_session_id:
            self._new_chat()
        else:
            self._populate_history_list()

    def _clear_all_history(self):
        if not self._sessions:
            return
        ans = QMessageBox.question(
            self,
            i18n.tr("chat.clear_all_title", "Tüm Sohbet Geçmişini Temizle"),
            i18n.tr(
                "chat.clear_all_msg",
                "Kayıtlı tüm ({count} adet) sohbet geçmişi kalıcı olarak silinecek. Onaylıyor musunuz?",
                count=len(self._sessions),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._sessions.clear()
        self._write_sessions_disk()
        self._new_chat()

    def _clear_chat_widgets(self):
        while self.messages_layout.count():
            item = self.messages_layout.takeAt(0)
            if item.widget():
                w = item.widget()
                if hasattr(w, "stop_all_media"):
                    w.stop_all_media()
                w.deleteLater()
            elif item.layout():
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sw = sub.widget()
                        if hasattr(sw, "stop_all_media"):
                            sw.stop_all_media()
                        sw.deleteLater()

    def _new_chat(self):
        self._clear_chat_widgets()
        self._clear_all_attachments()
        self._messages = []
        self._loop_turn = 0
        self._pending_tool_batch = []
        self._current_tool_item = None
        self._user_scrolled_up = False
        if hasattr(self, "jump_bottom_btn"):
            self.jump_bottom_btn.setVisible(False)
        if hasattr(self, "_set_welcome_visible"):
            self._set_welcome_visible(True)
        self._agent_cwd = os.path.expanduser("~")
        self.loop_badge.setVisible(False)
        self._current_session_id = f"chat_{int(time.time() * 1000)}"
        self._populate_history_list()
        self._update_context_bar()

    def _refresh_mcp_badge(self):
        cnt = len(self.mcp_mgr.get_openai_tools()) if self.mcp_mgr else 0
        self.mcp_btn.setText(str(cnt) if cnt > 0 else "")
        self.mcp_btn.setFixedWidth(48 if cnt > 0 else 30)

    def _open_mcp_dialog(self):
        from ui.widgets.studio_pro_dialogs import MCPManagerDialog
        dlg = MCPManagerDialog(self.mcp_mgr, parent=self)
        dlg.exec()
        self._refresh_mcp_badge()
