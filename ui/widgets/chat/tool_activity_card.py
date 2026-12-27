"""Sohbet içi Canlı Araç Aktivite Kartı (Web araması, kütüphane, altyazı, doktor vb. adım göstergesi)."""
import json
import time

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from core.i18n import i18n


def _tool_meta(fn_name: str, args: dict) -> tuple[str, str]:
    """Araç adı için (ikon, insan-dostu kısa açıklama) döndürür."""
    args = args or {}
    q = (
        args.get("query")
        or args.get("topic")
        or args.get("url")
        or args.get("video_path")
        or args.get("file_path")
        or args.get("path")
        or args.get("root_dir")
        or args.get("topic_or_url")
        or args.get("title")
        or args.get("focus")
        or ""
    )
    q_short = str(q).strip()
    if len(q_short) > 64:
        q_short = q_short[:61] + "..."

    labels = {
        "search_library": ("📚", i18n.pick("Kütüphanede aranıyor", "Searching library")),
        "read_library_item": ("📖", i18n.pick("Kütüphane dosyası okunuyor", "Reading library item")),
        "play_library_media": ("🎬", i18n.pick("Medya oynatıcı hazırlanıyor", "Opening media player")),
        "prepare_subtitle": ("💬", i18n.pick("Altyazı hazırlanıyor / çevriliyor", "Preparing / translating subtitles")),
        "library_insights": ("📊", i18n.pick("Kütüphane analizi", "Analyzing library")),
        "list_directory": ("📂", i18n.pick("Klasör içeriği listeleniyor", "Listing directory")),
        "find_files": ("🔎", i18n.pick("Disklerde dosya aranıyor", "Finding files on disk")),
        "read_file_text": ("📄", i18n.pick("Dosya içeriği okunuyor", "Reading file content")),
        "disk_usage_report": ("💾", i18n.pick("Disk kullanımı analiz ediliyor", "Analyzing disk usage")),
        "web_search": ("🌐", i18n.pick("İnternette aranıyor", "Searching the web")),
        "fetch_webpage": ("🔗", i18n.pick("Web sayfası okunuyor", "Reading webpage")),
        "web_deep_research": ("🔬", i18n.pick("Derin web araştırması", "Deep web research")),
        "fetch_rss_news": ("📰", i18n.pick("Güncel haberler çekiliyor", "Fetching RSS news")),
        "wayback_lookup": ("🕰️", i18n.pick("Wayback Machine arşivi taranıyor", "Looking up Wayback Machine archive")),
        "internet_archive_search": ("🏛️", i18n.pick("Internet Archive'de aranıyor", "Searching Internet Archive")),
        "fetch_youtube_transcript": ("📺", i18n.pick("YouTube altyazısı alınıyor", "Fetching YouTube transcript")),
        "play_youtube_video": ("▶", i18n.pick("YouTube videosu hazırlanıyor", "Opening YouTube video")),
        "web_download_file": ("⬇", i18n.pick("Dosya indiriliyor", "Downloading file")),
        "get_weather_and_rates": ("🌤️", i18n.pick("Hava / kur bilgisi alınıyor", "Fetching weather / rates")),
        "save_user_memory": ("🧠", i18n.pick("Hafızaya kaydediliyor", "Saving to memory")),
        "recall_user_memory": ("🧠", i18n.pick("Hafıza taranıyor", "Recalling memory")),
        "run_python_data_lab": ("📈", i18n.pick("Python Veri Laboratuvarı çalışıyor", "Running Python Data Lab")),
        "run_system_doctor": ("🩺", i18n.pick("Sistem Doktoru taranıyor", "Running System Doctor")),
        "transcribe_media": ("🎙️", i18n.pick("Ses dökümü çıkarılıyor", "Transcribing media")),
        "open_live_artifact": ("🧩", i18n.pick("Canlı Artifact açılıyor", "Opening Live Artifact")),
    }
    icon, base = labels.get(fn_name, ("🔧", fn_name))
    desc = f"{base}: {q_short}" if q_short else base
    return icon, desc


class InlineToolActivityCard(QFrame):
    """LLM arka planda araç çalıştırırken sohbet içinde canlı durum ve açılır sonuç özeti gösterir."""

    def __init__(self, calls: list, parent=None):
        super().__init__(parent)
        self.setProperty("class", "tool-activity-card")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._started_at = time.monotonic()
        self._dot_phase = 0
        self._finished = False
        self._calls = list(calls or [])

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)

        first_fn = self._calls[0][1] if self._calls else "tool"
        first_args = self._calls[0][2] if self._calls else {}
        icon, desc = _tool_meta(first_fn, first_args)
        if len(self._calls) > 1:
            desc = f"{desc} (+{len(self._calls) - 1})"

        self.status_badge = QLabel("⏳")
        self.status_badge.setProperty("class", "badge")
        top.addWidget(self.status_badge)

        self.title_lbl = QLabel(f"{icon} {desc}")
        self.title_lbl.setProperty("role", "section-title")
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setMinimumWidth(0)
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        top.addWidget(self.title_lbl, 1)

        self.elapsed_lbl = QLabel(i18n.pick("çalışıyor", "running"))
        self.elapsed_lbl.setProperty("role", "muted")
        self.elapsed_lbl.setFixedWidth(122)
        self.elapsed_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.elapsed_lbl)

        self.toggle_btn = QPushButton(i18n.pick("Detay ▾", "Details ▾"))
        self.toggle_btn.setProperty("class", "mini-btn")
        self.toggle_btn.setVisible(False)
        self.toggle_btn.clicked.connect(self._toggle_details)
        top.addWidget(self.toggle_btn)

        lay.addLayout(top)

        self.details_lbl = QLabel("")
        self.details_lbl.setProperty("role", "model-meta")
        self.details_lbl.setWordWrap(True)
        self.details_lbl.setMinimumWidth(0)
        self.details_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.details_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details_lbl.setVisible(False)
        lay.addWidget(self.details_lbl)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick_running)
        self._timer.start()

    def _tick_running(self):
        if self._finished:
            self._timer.stop()
            return
        elapsed = time.monotonic() - self._started_at
        self.elapsed_lbl.setText(f"{elapsed:.1f} s")

    def mark_done(self, tool_msgs: list):
        self._finished = True
        self._timer.stop()
        elapsed = max(0.05, time.monotonic() - self._started_at)

        any_err = False
        lines = []
        for tm in (tool_msgs or []):
            name = tm.get("name", "tool")
            raw = tm.get("content", "")
            summary = ""
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
                if isinstance(parsed, dict):
                    ok = parsed.get("ok", True)
                    if ok is False:
                        any_err = True
                        summary = f"Hata: {parsed.get('error', '?')}"
                    elif "count" in parsed:
                        summary = i18n.pick(f"{parsed['count']} sonuç bulundu", f"{parsed['count']} results found")
                    elif "results" in parsed and isinstance(parsed["results"], list):
                        engs = ", ".join(parsed.get("engines_used") or [])
                        eng_s = f" ({engs})" if engs else ""
                        summary = i18n.pick(
                            f"{len(parsed['results'])} web sonucu{eng_s}",
                            f"{len(parsed['results'])} web results{eng_s}",
                        )
                    elif parsed.get("message"):
                        summary = str(parsed["message"])[:180]
                    elif parsed.get("saved_path"):
                        summary = f"Kaydedildi: {parsed['saved_path']}"
                    elif parsed.get("title"):
                        summary = str(parsed["title"])[:160]
                    else:
                        summary = i18n.pick("Tamamlandı", "Completed")
            except Exception:
                summary = str(raw)[:140]
            lines.append(f"• {name}: {summary}")

        if any_err:
            self.status_badge.setText("⚠")
            self.status_badge.setProperty("class", "badge-warn")
        else:
            self.status_badge.setText("✓")
            self.status_badge.setProperty("class", "badge-live")
        self.status_badge.style().unpolish(self.status_badge)
        self.status_badge.style().polish(self.status_badge)

        self.elapsed_lbl.setText(i18n.pick(f"Tamamlandı • {elapsed:.1f} sn", f"Done • {elapsed:.1f}s"))
        if lines:
            self.details_lbl.setText("\n".join(lines))
            self.toggle_btn.setVisible(True)

    def _toggle_details(self):
        vis = not self.details_lbl.isVisible()
        self.details_lbl.setVisible(vis)
        self.toggle_btn.setText(i18n.pick("Gizle ▴", "Hide ▴") if vis else i18n.pick("Detay ▾", "Details ▾"))
