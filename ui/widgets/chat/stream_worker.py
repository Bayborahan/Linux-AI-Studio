"""Sohbet girdi kutusu, Qt-güvenli akış iş parçacığı ve geçmiş satır bileşeni."""
import json
import os
import time

import requests
from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import QHBoxLayout, QPushButton, QTextEdit, QWidget

from core.i18n import i18n
from ui.widgets.music.icons import load_svg_icon


class ChatInputEdit(QTextEdit):
    send_requested = pyqtSignal()
    files_pasted = pyqtSignal(list)
    image_pasted = pyqtSignal(object)
    slash_nav_key = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._min_h = 44
        self._max_h = 172
        self._slash_active = False
        self.setFixedHeight(self._min_h)
        self.textChanged.connect(self._adjust_height)

    def set_slash_active(self, active: bool):
        self._slash_active = bool(active)

    def _adjust_height(self):
        try:
            doc_h = int(self.document().size().height()) + 14
            target = max(self._min_h, min(self._max_h, doc_h))
            if self.height() != target:
                self.setFixedHeight(target)
        except Exception:
            pass

    def keyPressEvent(self, event):
        key = event.key()
        if self._slash_active and key in (
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_Tab,
            Qt.Key.Key_Escape,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
            self.slash_nav_key.emit(int(key))
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.send_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source):
        if source is not None:
            if source.hasUrls():
                local_files = [u.toLocalFile() for u in source.urls() if u.isLocalFile() and os.path.isfile(u.toLocalFile())]
                if local_files:
                    self.files_pasted.emit(local_files)
                    return
            if source.hasImage():
                img = source.imageData()
                if img is not None:
                    self.image_pasted.emit(img)
                    return
        super().insertFromMimeData(source)


class ChatStreamWorker(QThread):
    """
    Qt-güvenli, 55ms tamponlu, native OpenAI tool_calls destekli akış iş parçacığı.
    Model/sunucu `tools` parametresini reddederse (HTTP 400/422/500) otomatik olarak
    tools'suz yedek moda düşer.
    """
    chunk = pyqtSignal(str, str, str)
    finished_stream = pyqtSignal(str, str, list, dict, str)  # (answer, thinking, tool_calls, stats, error)

    def __init__(self, url: str, headers: dict, payload: dict, llm_engine, est_prompt_tok: int, parent=None):
        super().__init__(parent)
        self.url = url
        self.headers = headers
        self.payload = payload
        self.llm_engine = llm_engine
        self.est_prompt_tok = est_prompt_tok
        self._stop = False
        self._resp = None

    def abort(self):
        self._stop = True
        try:
            if self._resp is not None:
                self._resp.close()
        except Exception:
            pass

    @staticmethod
    def _strip_tools_fallback(payload: dict) -> dict:
        """Native tool şemasını reddeden modellerde mesajları güvenli metin biçimine indirger."""
        fb = dict(payload)
        fb.pop("tools", None)
        fb.pop("tool_choice", None)
        new_msgs = []
        for m in fb.get("messages", []):
            role = m.get("role")
            if role == "tool":
                new_msgs.append({
                    "role": "user",
                    "content": f"[OTONOM TERMİNAL ÇIKTISI]\n{m.get('content', '')}\n\n(Bu bir terminal aracı dönüşüdür; inceleyip devam et veya nihai yanıtı ver.)",
                })
            elif role == "assistant" and m.get("tool_calls"):
                tc_lines = []
                for tc in m["tool_calls"]:
                    fn = tc.get("function") or {}
                    tc_lines.append(f"[RUN_CMD]{fn.get('arguments', '')}[/RUN_CMD]")
                txt = (m.get("content") or "") + ("\n" if m.get("content") else "") + "\n".join(tc_lines)
                new_msgs.append({"role": "assistant", "content": txt})
            else:
                new_msgs.append(m)
        fb["messages"] = new_msgs
        return fb

    def run(self):
        ans_parts, think_parts = [], []
        tool_calls_map = {}
        in_think_tag = False
        pending_buf = ""
        ui_think_buf, ui_ans_buf = [], []
        last_ui_flush = 0.0
        last_think_stat, last_ans_stat = "", ""

        t_req = time.monotonic()
        t_first = t_think_start = t_think_end = t_ans_start = t_ans_end = None
        think_toks = ans_toks = 0
        last_card_emit = 0.0
        usage_prompt_tok = usage_comp_tok = 0

        use_stream_metrics = not getattr(self.llm_engine.slots_poller, "_active", False)
        if use_stream_metrics:
            self.llm_engine.update_metrics(
                prompt_pct=15,
                tokens=0,
                speed_tps=0.0,
                ctx_used=self.est_prompt_tok,
                ctx_total=self.llm_engine.ctx_size,
                client_status="Prompt işleniyor...",
            )

        def _flush_ui(now: float, force: bool = False):
            nonlocal last_ui_flush
            if not force and (now - last_ui_flush) < 0.055:
                return
            last_ui_flush = now
            if ui_think_buf:
                self.chunk.emit("think", "".join(ui_think_buf), last_think_stat)
                ui_think_buf.clear()
            if ui_ans_buf:
                self.chunk.emit("answer", "".join(ui_ans_buf), last_ans_stat)
                ui_ans_buf.clear()

        def _push_sidebar_metrics(now: float, force: bool = False):
            nonlocal last_card_emit
            if not use_stream_metrics:
                return
            if not force and (now - last_card_emit) < 0.25:
                return
            last_card_emit = now
            tot = usage_comp_tok if (force and usage_comp_tok > 0) else (think_toks + ans_toks)
            p_tok = usage_prompt_tok if usage_prompt_tok > 0 else self.est_prompt_tok
            gen_dt = max(now - (t_first or t_req), 0.05)
            tps_now = (tot / gen_dt) if tot > 0 else 0.0
            self.llm_engine.update_metrics(
                speed_tps=round(tps_now, 1),
                prompt_pct=100,
                tokens=tot,
                ctx_used=p_tok + tot,
                ctx_total=self.llm_engine.ctx_size,
                client_status="İstek Bekleniyor..." if force else "Yanıt üretiliyor...",
            )

        def _emit_think(txt: str):
            nonlocal t_first, t_think_start, t_think_end, think_toks, last_think_stat
            if not txt:
                return
            now = time.monotonic()
            if t_first is None:
                t_first = now
                self.llm_engine.update_metrics(prompt_pct=100)
            if t_think_start is None:
                t_think_start = now
            t_think_end = now
            think_toks += 1
            think_parts.append(txt)
            ui_think_buf.append(txt)
            dt = max(now - t_think_start, 0.05)
            last_think_stat = f"🧠 {think_toks} token • {dt:.1f} sn • {think_toks / dt:.1f} t/s"
            _push_sidebar_metrics(now, force=(think_toks == 1))
            _flush_ui(now, force=(think_toks == 1))

        def _emit_answer(txt: str):
            nonlocal t_first, t_ans_start, t_ans_end, ans_toks, last_ans_stat
            if not txt:
                return
            now = time.monotonic()
            if t_first is None:
                t_first = now
                self.llm_engine.update_metrics(prompt_pct=100)
            if t_ans_start is None:
                t_ans_start = now
            t_ans_end = now
            ans_toks += 1
            ans_parts.append(txt)
            ui_ans_buf.append(txt)
            dt = max(now - t_ans_start, 0.05)
            last_ans_stat = f"{ans_toks} token • {dt:.1f} sn • {ans_toks / dt:.1f} t/s"
            _push_sidebar_metrics(now, force=(ans_toks == 1))
            _flush_ui(now, force=(ans_toks == 1))

        def _route_content(chunk_str: str):
            nonlocal in_think_tag, pending_buf
            pending_buf += chunk_str
            while pending_buf:
                if not in_think_tag:
                    idx = pending_buf.find("<think>")
                    if idx != -1:
                        if idx > 0:
                            _emit_answer(pending_buf[:idx])
                        pending_buf = pending_buf[idx + 7:]
                        in_think_tag = True
                        continue
                    hold = 0
                    for k in range(1, min(7, len(pending_buf) + 1)):
                        if "<think>".startswith(pending_buf[-k:]):
                            hold = k
                    if hold:
                        if len(pending_buf) > hold:
                            _emit_answer(pending_buf[:-hold])
                            pending_buf = pending_buf[-hold:]
                        break
                    _emit_answer(pending_buf)
                    pending_buf = ""
                else:
                    idx = pending_buf.find("</think>")
                    if idx != -1:
                        if idx > 0:
                            _emit_think(pending_buf[:idx])
                        pending_buf = pending_buf[idx + 8:]
                        in_think_tag = False
                        continue
                    hold = 0
                    for k in range(1, min(8, len(pending_buf) + 1)):
                        if "</think>".startswith(pending_buf[-k:]):
                            hold = k
                    if hold:
                        if len(pending_buf) > hold:
                            _emit_think(pending_buf[:-hold])
                            pending_buf = pending_buf[-hold:]
                        break
                    _emit_think(pending_buf)
                    pending_buf = ""

        def _read_stream(resp):
            nonlocal usage_prompt_tok, usage_comp_tok, t_first
            for raw in resp.iter_lines(chunk_size=1):
                if self._stop:
                    break
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="ignore").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                    u = obj.get("usage")
                    if isinstance(u, dict):
                        if u.get("prompt_tokens"):
                            usage_prompt_tok = int(u["prompt_tokens"])
                        if u.get("completion_tokens"):
                            usage_comp_tok = int(u["completion_tokens"])
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    tcs = delta.get("tool_calls")
                    if isinstance(tcs, list):
                        if t_first is None:
                            t_first = time.monotonic()
                            self.llm_engine.update_metrics(prompt_pct=100)
                        self.llm_engine.set_tool_active(True, "run_terminal")
                        for tc in tcs:
                            idx = int(tc.get("index", 0))
                            entry = tool_calls_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["arguments"] += str(fn["arguments"])

                    r_tok = delta.get("reasoning_content") or delta.get("reasoning")
                    c_tok = delta.get("content")
                    if r_tok:
                        _emit_think(r_tok)
                    if c_tok:
                        _route_content(c_tok)
                except Exception:
                    pass

        try:
            sess = requests.Session()
            sess.trust_env = False
            req_payload = self.payload

            def _post_stream(target_url: str, target_headers: dict, body: dict):
                return sess.post(target_url, headers=target_headers, json=body, stream=True, timeout=600)

            active_url = self.url
            active_headers = dict(self.headers or {})
            try:
                resp_ctx = _post_stream(active_url, active_headers, req_payload)
            except requests.exceptions.ConnectionError:
                int_port = int(getattr(self.llm_engine, "internal_port", 0) or 0)
                direct_url = f"http://127.0.0.1:{int_port}/v1/chat/completions" if int_port else ""
                if direct_url and direct_url != active_url and getattr(self.llm_engine, "is_running", lambda: False)():
                    active_url = direct_url
                    active_headers = {}
                    resp_ctx = _post_stream(active_url, active_headers, req_payload)
                else:
                    raise

            with resp_ctx as resp:
                self._resp = resp
                if resp.status_code in (400, 422, 500) and "tools" in req_payload:
                    fb_payload = self._strip_tools_fallback(req_payload)
                    with _post_stream(active_url, active_headers, fb_payload) as resp2:
                        self._resp = resp2
                        if resp2.status_code != 200:
                            self.finished_stream.emit("", "", [], {}, f"Sunucu HTTP {resp2.status_code}: {resp2.text[:300]}")
                            return
                        _read_stream(resp2)
                elif resp.status_code != 200:
                    self.finished_stream.emit("", "", [], {}, f"Sunucu HTTP {resp.status_code}: {resp.text[:300]}")
                    return
                else:
                    _read_stream(resp)

            if pending_buf:
                if in_think_tag:
                    _emit_think(pending_buf)
                else:
                    _emit_answer(pending_buf)

            assembled_tcs = []
            for idx in sorted(tool_calls_map.keys()):
                e = tool_calls_map[idx]
                assembled_tcs.append({
                    "id": e["id"] or f"call_{int(time.time() * 1000)}_{idx}",
                    "type": "function",
                    "function": {
                        "name": e["name"].strip() or "run_terminal",
                        "arguments": e["arguments"],
                    },
                })

            t_end = time.monotonic()
            _flush_ui(t_end, force=True)
            total_dt = max(t_end - t_req, 0.05)
            ttft = (t_first - t_req) if t_first else total_dt
            tot_toks = think_toks + ans_toks
            think_dt = max((t_think_end - t_think_start), 0.05) if (t_think_start and t_think_end) else 0.0
            ans_dt = max((t_ans_end - t_ans_start), 0.05) if (t_ans_start and t_ans_end) else total_dt

            think_stats_str = (
                f"🧠 Düşünce: {think_toks} token • {think_dt:.1f} sn • {think_toks / think_dt:.1f} t/s"
                if think_toks > 0 else ""
            )
            ans_tps = (ans_toks / ans_dt) if ans_toks > 0 else 0.0
            answer_stats_str = (
                f"TTFT: {ttft * 1000:.0f} ms  •  {ans_toks} token  •  {ans_dt:.1f} sn  •  {ans_tps:.1f} t/s  •  Toplam: {tot_toks} tok / {total_dt:.1f} sn"
            )
            stats = {
                "think_tokens": think_toks,
                "answer_tokens": ans_toks,
                "total_sec": round(total_dt, 2),
                "think_stats_str": think_stats_str,
                "answer_stats_str": answer_stats_str,
            }
            _push_sidebar_metrics(t_end, force=True)
            self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), assembled_tcs, stats, "")
        except Exception as e:
            _flush_ui(time.monotonic(), force=True)
            if self._stop:
                self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), [], {}, "")
            else:
                self.finished_stream.emit("".join(ans_parts).strip(), "".join(think_parts).strip(), [], {}, str(e))
        finally:
            self._resp = None


class _HistoryRowWidget(QWidget):
    select_clicked = pyqtSignal(str)
    pin_clicked = pyqtSignal(str)
    rename_clicked = pyqtSignal(str)
    delete_clicked = pyqtSignal(str)

    def __init__(self, sid: str, title: str, is_current: bool = False, is_pinned: bool = False, parent=None):
        super().__init__(parent)
        self.sid = sid
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 3, 4, 3)
        row.setSpacing(3)

        prefix = "● " if is_current else ""
        self.title_btn = QPushButton(f"{prefix}{title}")
        self.title_btn.setProperty("class", "history-title-btn-active" if is_current else "history-title-btn")
        self.title_btn.setToolTip(title)
        self.title_btn.clicked.connect(lambda: self.select_clicked.emit(self.sid))
        row.addWidget(self.title_btn, 1)

        self.pin_btn = QPushButton()
        self.pin_btn.setProperty("class", "msg-action-btn")
        self.pin_btn.setFixedSize(22, 22)
        self.pin_btn.setIcon(load_svg_icon("ui_pin.svg", "#f59e0b" if is_pinned else "#94a3b8", 13))
        self.pin_btn.setToolTip(
            i18n.tr("chat.history_unpin_tip", "Sabitlemeyi kaldır")
            if is_pinned
            else i18n.tr("chat.history_pin_tip", "Sohbeti üstte sabitle")
        )
        self.pin_btn.clicked.connect(lambda: self.pin_clicked.emit(self.sid))

        b_ren = QPushButton()
        b_ren.setProperty("class", "msg-action-btn")
        b_ren.setFixedSize(22, 22)
        b_ren.setIcon(load_svg_icon("ui_edit.svg", "#94a3b8", 13))
        b_ren.setToolTip(i18n.tr("chat.history_rename_tip", "Sohbeti yeniden adlandır"))
        b_ren.clicked.connect(lambda: self.rename_clicked.emit(self.sid))

        b_del = QPushButton()
        b_del.setProperty("class", "msg-action-btn")
        b_del.setFixedSize(22, 22)
        b_del.setIcon(load_svg_icon("music_trash.svg", "#f85149", 13))
        b_del.setToolTip(i18n.tr("chat.history_delete_tip", "Bu sohbeti sil"))
        b_del.clicked.connect(lambda: self.delete_clicked.emit(self.sid))

        row.addWidget(self.pin_btn)
        row.addWidget(b_ren)
        row.addWidget(b_del)
