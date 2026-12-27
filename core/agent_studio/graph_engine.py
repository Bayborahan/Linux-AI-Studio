"""
Linux AI Studio — Ajan Studio Görsel Düğüm & İplikçik Akış Motoru (DAG Executor + Scheduler)
Düğümleri (Tetikleyici -> Ajan/LLM -> Araç -> Çıktı) topolojik sırayla çalıştırır,
çıktıları {{input}} ve {{node_id}} şablonlarıyla birbirine aktarır ve arka planda
zamanlayıcı / klasör izleyici / sistem eşiği otomasyonlarını yürütür.
"""
import copy
import json
import os
import re
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests
from PyQt6.QtCore import QObject, QThread, QTimer, pyqtSignal

from core.api_gateway import resolve_llm_endpoint
from core.command_safety import assess_command_safety
from core.config_manager import ConfigManager
from core.i18n import i18n
from core.local_tts import LocalTTSSpeaker
from core.logger import get_logger
from core.system_doctor import collect_system_doctor_snapshot, format_system_doctor_markdown

logger = get_logger("agent_studio.graph")

FLOWS_DB_PATH = Path(os.path.expanduser("~/.config/linux_ai_studio/agent_flows.json"))
REPORTS_DIR = Path(os.path.expanduser("~/Documents/LinuxAIStudio/Reports"))

# Düğüm kategorileri ve renkleri
CATEGORY_COLORS = {
    "trigger": "#f59e0b",  # Kehribar
    "agent":   "#a855f7",  # Mor
    "tool":    "#38bdf8",  # Camgöbeği
    "output":  "#22c55e",  # Zümrüt
}

NODE_CATALOG: Dict[str, dict] = {
    # ---- TETİKLEYİCİLER ----
    "manual_trigger": {
        "category": "trigger",
        "title_tr": "Elle Başlat",
        "title_en": "Manual Trigger",
        "desc_tr": "Tek tıkla veya sohbetten/Telegram'dan akışı tetikler.",
        "desc_en": "Starts the workflow manually or via Chat/Telegram.",
        "has_in": False,
        "has_out": True,
        "defaults": {"initial_input": ""},
    },
    "schedule_trigger": {
        "category": "trigger",
        "title_tr": "Zamanlayıcı",
        "title_en": "Schedule Timer",
        "desc_tr": "Belirlenen dakika aralığında veya günlük saatte otomatik çalışır.",
        "desc_en": "Triggers automatically at a set interval or daily time.",
        "has_in": False,
        "has_out": True,
        "defaults": {"interval_min": 60, "daily_time": "", "initial_input": "Günlük özet hazırla"},
    },
    "folder_watch_trigger": {
        "category": "trigger",
        "title_tr": "Klasör İzleyici",
        "title_en": "Folder Watcher",
        "desc_tr": "Seçilen klasöre yeni dosya eklendiğinde otomatik tetiklenir.",
        "desc_en": "Triggers automatically when new files appear in a folder.",
        "has_in": False,
        "has_out": True,
        "defaults": {"folder_path": "~/Downloads", "extensions": ".pdf,.md,.txt,.png,.jpg"},
    },
    "health_alert_trigger": {
        "category": "trigger",
        "title_tr": "Sistem Eşiği",
        "title_en": "Health Threshold",
        "desc_tr": "GPU sıcaklığı veya disk/RAM kullanımı eşiği aşarsa tetiklenir.",
        "desc_en": "Triggers when GPU temp or disk/RAM exceeds threshold.",
        "has_in": False,
        "has_out": True,
        "defaults": {"max_gpu_temp": 85, "max_disk_pct": 90, "max_ram_pct": 92},
    },
    # ---- YAPAY ZEKA & AJANLAR ----
    "llm_prompt": {
        "category": "agent",
        "title_tr": "Yerel LLM Ajanı",
        "title_en": "Local LLM Agent",
        "desc_tr": "Gelen veriyi ({{input}}) yerel dil modeliyle işler, özetler veya karar verir.",
        "desc_en": "Processes upstream data ({{input}}) with your local LLM.",
        "has_in": True,
        "has_out": True,
        "defaults": {
            "system_prompt": "Sen Linux AI Studio otonom ajanısın. Net, yapılandırılmış ve eyleme dönük yanıt ver.",
            "prompt": "Aşağıdaki girdiyi analiz et ve kısa, net bir Türkçe özet çıkar:\n\n{{input}}",
            "temperature": 0.4,
            "max_tokens": 900,
        },
    },
    "screen_vision": {
        "category": "agent",
        "title_tr": "Ekranı Gör (Vision)",
        "title_en": "Screen Vision",
        "desc_tr": "Aktif ekran görüntüsünü yakalar ve Vision LLM'e inceletir.",
        "desc_en": "Captures the current screen and sends it to a Vision LLM.",
        "has_in": True,
        "has_out": True,
        "defaults": {
            "prompt": "Ekranda ne görüyorsun? Varsa hata mesajlarını ve çözüm önerilerini kısaca özetle.",
        },
    },
    "rag_search": {
        "category": "agent",
        "title_tr": "İkinci Beyin (RAG)",
        "title_en": "Second Brain (RAG)",
        "desc_tr": "Canlı izlenen not ve belgelerinizde hibrit arama yapar.",
        "desc_en": "Runs hybrid FTS5 + semantic search across your watched notes.",
        "has_in": True,
        "has_out": True,
        "defaults": {"query": "{{input}}", "top_k": 5},
    },
    "director_clip": {
        "category": "agent",
        "title_tr": "Yönetmen Senaryo",
        "title_en": "Director Storyboard",
        "desc_tr": "Tek fikirden çok sahneli görsel, hareket ve müzik prodüksiyon planı üretir.",
        "desc_en": "Generates a multi-scene visual, motion, and soundtrack storyboard.",
        "has_in": True,
        "has_out": True,
        "defaults": {"idea": "{{input}}", "num_scenes": 4, "style": "Cinematic"},
    },
    # ---- ARAÇLAR ----
    "web_news": {
        "category": "tool",
        "title_tr": "Web & Kaynak Takip",
        "title_en": "Web & Source Monitor",
        "desc_tr": "Eklediğiniz web siteleri, RSS/Atom akışları, blog, forum veya GitHub sürümlerini takip eder ya da web araması yapar.",
        "desc_en": "Monitors your custom website URLs, RSS/Atom feeds, blogs, forums, or GitHub releases — or runs a web search.",
        "has_in": True,
        "has_out": True,
        "defaults": {"urls": "", "query": "", "limit": 6},
    },
    "internet_archive": {
        "category": "tool",
        "title_tr": "Internet Archive & Wayback",
        "title_en": "Internet Archive & Wayback",
        "desc_tr": "Wayback Machine ile kapanmış/eski sayfaların tarihli kopyalarını okur veya archive.org açık koleksiyonlarında arama yapar.",
        "desc_en": "Reads historical Wayback Machine snapshots by date or searches Internet Archive open collections.",
        "has_in": True,
        "has_out": True,
        "defaults": {"mode": "archive_search", "query_or_url": "", "year_from": "", "year_to": "", "limit": 6},
    },
    "system_doctor": {
        "category": "tool",
        "title_tr": "Sistem Doktoru",
        "title_en": "System Doctor",
        "desc_tr": "CPU, GPU sıcaklığı, VRAM, RAM ve disk sağlık raporunu toplar.",
        "desc_en": "Collects live CPU, GPU temperature, VRAM, RAM, and disk metrics.",
        "has_in": True,
        "has_out": True,
        "defaults": {},
    },
    "file_inspector": {
        "category": "tool",
        "title_tr": "Klasör / Dosya Oku",
        "title_en": "Folder / File Reader",
        "desc_tr": "Klasör içeriğini listeler veya son eklenen dosyayı özet için okur.",
        "desc_en": "Lists folder contents or reads the latest text/PDF file.",
        "has_in": True,
        "has_out": True,
        "defaults": {"folder_path": "~/Downloads", "limit": 20},
    },
    "shell_readonly": {
        "category": "tool",
        "title_tr": "Güvenli Komut",
        "title_en": "Safe Shell Command",
        "desc_tr": "Salt-okunur güvenli Linux komutunu çalıştırıp çıktısını aktarır.",
        "desc_en": "Runs a safe read-only Linux command and forwards stdout.",
        "has_in": True,
        "has_out": True,
        "defaults": {"command": "uname -a && uptime"},
    },
    # ---- ÇIKTILAR ----
    "notify_output": {
        "category": "output",
        "title_tr": "Masaüstü Bildirimi",
        "title_en": "Desktop Notify",
        "desc_tr": "Sonucu Linux masaüstü bildirimi olarak gösterir.",
        "desc_en": "Displays the result as a native Linux desktop notification.",
        "has_in": True,
        "has_out": False,
        "defaults": {"title": "Linux AI Studio — Ajan"},
    },
    "speak_tts": {
        "category": "output",
        "title_tr": "Jarvis Sesli Oku",
        "title_en": "Jarvis Speak (TTS)",
        "desc_tr": "Akış sonucunu yerel TTS ile sesli okur.",
        "desc_en": "Reads the flow output aloud via local TTS.",
        "has_in": True,
        "has_out": False,
        "defaults": {"lang": "tr"},
    },
    "telegram_send": {
        "category": "output",
        "title_tr": "Telegram'a Gönder",
        "title_en": "Send to Telegram",
        "desc_tr": "Sonucu yapılandırılmış kişisel Telegram sohbetinize iletir.",
        "desc_en": "Pushes the output directly to your configured Telegram chat.",
        "has_in": True,
        "has_out": False,
        "defaults": {"prefix": "🤖 Ajan Studio Raporu:\n"},
    },
    "save_markdown": {
        "category": "output",
        "title_tr": "Rapor Kaydet (.md)",
        "title_en": "Save Report (.md)",
        "desc_tr": "Çıktıyı ~/Documents/LinuxAIStudio/Reports/ altına tarihli kaydeder.",
        "desc_en": "Saves timestamped Markdown report to ~/Documents/LinuxAIStudio/Reports/.",
        "has_in": True,
        "has_out": False,
        "defaults": {"filename_prefix": "ajan_rapor"},
    },
}


BUILTIN_FLOW_TEMPLATES: List[dict] = [
    {
        "id": "tpl_morning_news",
        "name": "Sabah Teknoloji & Linux Özeti",
        "name_en": "Morning Tech & Linux Digest",
        "description": "Güncel teknoloji haberlerini toplar, yerel LLM ile özetler ve sesli/bildirim olarak sunar.",
        "enabled": False,
        "nodes": [
            {"id": "n1", "type": "schedule_trigger", "x": 40, "y": 140, "config": {"interval_min": 720, "daily_time": "09:00", "initial_input": ""}},
            {"id": "n2", "type": "web_news", "x": 280, "y": 140, "config": {"urls": "", "query": "Linux & AI news", "limit": 6}},
            {"id": "n3", "type": "llm_prompt", "x": 520, "y": 140, "config": {"system_prompt": "Kısa ve net bir teknoloji bülteni spikerisin.", "prompt": "Bu haberleri 5 maddede özetle:\n\n{{input}}", "temperature": 0.4, "max_tokens": 700}},
            {"id": "n4", "type": "notify_output", "x": 780, "y": 80, "config": {"title": "Sabah Teknoloji Özeti"}},
            {"id": "n5", "type": "speak_tts", "x": 780, "y": 210, "config": {"lang": "tr"}},
        ],
        "edges": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n3", "to": "n4"},
            {"from": "n3", "to": "n5"},
        ],
    },
    {
        "id": "tpl_system_guardian",
        "name": "Akıllı Sistem Bekçisi (GPU & Disk)",
        "name_en": "Smart System Guardian (GPU & Disk)",
        "description": "Donanım sıcaklığını ve disk doluluğunu izler, sorun varsa LLM teşhisiyle bildirir.",
        "enabled": False,
        "nodes": [
            {"id": "n1", "type": "health_alert_trigger", "x": 40, "y": 140, "config": {"max_gpu_temp": 85, "max_disk_pct": 90, "max_ram_pct": 92}},
            {"id": "n2", "type": "system_doctor", "x": 280, "y": 140, "config": {}},
            {"id": "n3", "type": "llm_prompt", "x": 520, "y": 140, "config": {"system_prompt": "Linux sistem mühendisisin.", "prompt": "Bu sistem teşhisini incele, risk varsa 3 somut öneri ver:\n\n{{input}}", "temperature": 0.3, "max_tokens": 600}},
            {"id": "n4", "type": "notify_output", "x": 780, "y": 80, "config": {"title": "Sistem Sağlık Raporu"}},
            {"id": "n5", "type": "telegram_send", "x": 780, "y": 210, "config": {"prefix": "🩺 Sistem Bekçisi:\n"}},
        ],
        "edges": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n3", "to": "n4"},
            {"from": "n3", "to": "n5"},
        ],
    },
    {
        "id": "tpl_second_brain_watch",
        "name": "İkinci Beyin Klasör Analizcisi",
        "name_en": "Second Brain Folder Analyzer",
        "description": "İzlenen klasördeki yeni belgeleri okuyup İkinci Beyin hafızasıyla ilişkilendirerek raporlar.",
        "enabled": False,
        "nodes": [
            {"id": "n1", "type": "folder_watch_trigger", "x": 40, "y": 140, "config": {"folder_path": "~/Downloads", "extensions": ".pdf,.md,.txt"}},
            {"id": "n2", "type": "file_inspector", "x": 280, "y": 140, "config": {"folder_path": "~/Downloads", "limit": 15}},
            {"id": "n3", "type": "llm_prompt", "x": 520, "y": 140, "config": {"system_prompt": "Kişisel bilgi asistanısın.", "prompt": "Klasördeki dosyaları kategorize et ve önemli noktaları çıkar:\n\n{{input}}", "temperature": 0.3, "max_tokens": 800}},
            {"id": "n4", "type": "save_markdown", "x": 780, "y": 140, "config": {"filename_prefix": "klasor_ozeti"}},
        ],
        "edges": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n3", "to": "n4"},
        ],
    },
    {
        "id": "tpl_jarvis_vision",
        "name": "Ekranı Gör & Hata Çöz (Jarvis Vision)",
        "name_en": "Screen Vision & Debug (Jarvis)",
        "description": "Aktif ekranın görüntüsünü yakalar, Vision LLM ile hatayı tespit edip sesli anlatır.",
        "enabled": False,
        "nodes": [
            {"id": "n1", "type": "manual_trigger", "x": 40, "y": 140, "config": {"initial_input": ""}},
            {"id": "n2", "type": "screen_vision", "x": 300, "y": 140, "config": {"prompt": "Ekranda ne görüyorsun? Varsa hata mesajını ve kesin çözüm adımlarını Türkçe özetle."}},
            {"id": "n3", "type": "notify_output", "x": 580, "y": 80, "config": {"title": "Jarvis Ekran Analizi"}},
            {"id": "n4", "type": "speak_tts", "x": 580, "y": 210, "config": {"lang": "tr"}},
        ],
        "edges": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n2", "to": "n4"},
        ],
    },
    {
        "id": "tpl_director_storyboard",
        "name": "Tek Tıkla Klip Yönetmeni",
        "name_en": "1-Click Music & Video Director",
        "description": "Tek fikirden çok sahneli görsel prompt, kamera hareketi, dış ses ve müzik senaryosu üretir.",
        "enabled": False,
        "nodes": [
            {"id": "n1", "type": "manual_trigger", "x": 40, "y": 140, "config": {"initial_input": "Yağmurlu neon bir cyberpunk şehrinde tek başına yürüyen gezgin"}},
            {"id": "n2", "type": "director_clip", "x": 310, "y": 140, "config": {"idea": "{{input}}", "num_scenes": 4, "style": "Cyberpunk"}},
            {"id": "n3", "type": "save_markdown", "x": 600, "y": 80, "config": {"filename_prefix": "yonetmen_senaryo"}},
            {"id": "n4", "type": "notify_output", "x": 600, "y": 210, "config": {"title": "Yönetmen Senaryosu Hazır"}},
        ],
        "edges": [
            {"from": "n1", "to": "n2"},
            {"from": "n2", "to": "n3"},
            {"from": "n2", "to": "n4"},
        ],
    },
]


def topological_sort_flow(nodes: List[dict], edges: List[dict]) -> Tuple[bool, List[str], str]:
    """Düğüm grafını topolojik sıraya dizer; döngü (cycle) varsa hata döndürür."""
    node_ids = [str(n.get("id")) for n in (nodes or []) if n.get("id")]
    id_set = set(node_ids)
    indeg = {nid: 0 for nid in node_ids}
    adj = {nid: [] for nid in node_ids}

    for e in (edges or []):
        src = str(e.get("from") or "")
        dst = str(e.get("to") or "")
        if src in id_set and dst in id_set and src != dst:
            if dst not in adj[src]:
                adj[src].append(dst)
                indeg[dst] += 1

    q = deque([nid for nid in node_ids if indeg[nid] == 0])
    order = []
    while q:
        cur = q.popleft()
        order.append(cur)
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)

    if len(order) != len(node_ids):
        return False, [], i18n.pick(
            "Akışta döngüsel bağlantı (sonsuz döngü) tespit edildi — lütfen döngüyü kaldırın.",
            "Circular dependency (cycle) detected in flow — please break the loop.",
        )
    return True, order, ""


def _render_template(template: str, primary_input: str, outputs: Dict[str, str]) -> str:
    txt = str(template or "")
    txt = txt.replace("{{input}}", str(primary_input or ""))
    for nid, val in (outputs or {}).items():
        txt = txt.replace("{{" + str(nid) + "}}", str(val or ""))
    return txt


class AgentFlowStore:
    """Kullanıcı akışlarını (~/.config/linux_ai_studio/agent_flows.json) güvenle saklar."""

    def __init__(self, db_path: Path = FLOWS_DB_PATH):
        self.db_path = Path(db_path)
        self.flows: List[dict] = []
        self.load()

    def load(self) -> List[dict]:
        if self.db_path.is_file():
            try:
                data = json.loads(self.db_path.read_text(encoding="utf-8"))
                if isinstance(data, list) and data:
                    self.flows = data
                    return self.flows
            except Exception as exc:
                logger.warning("Akış deposu okunamadı: %s", exc)
        self.flows = copy.deepcopy(BUILTIN_FLOW_TEMPLATES)
        self.save()
        return self.flows

    def save(self):
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.db_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.flows, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.db_path)
        except Exception as exc:
            logger.warning("Akış deposu kaydedilemedi: %s", exc)

    def get_flow(self, flow_id: str) -> Optional[dict]:
        for fl in self.flows:
            if fl.get("id") == flow_id:
                return fl
        return None

    def upsert_flow(self, flow: dict):
        fid = str(flow.get("id") or f"flow_{int(time.time() * 1000)}")
        flow = copy.deepcopy(flow)
        flow["id"] = fid
        for idx, fl in enumerate(self.flows):
            if fl.get("id") == fid:
                self.flows[idx] = flow
                self.save()
                return flow
        self.flows.append(flow)
        self.save()
        return flow

    def delete_flow(self, flow_id: str) -> bool:
        before = len(self.flows)
        self.flows = [f for f in self.flows if f.get("id") != flow_id]
        if len(self.flows) != before:
            self.save()
            return True
        return False


def _call_local_llm_chat(
    prompt: str,
    system_prompt: str = "",
    temperature: float = 0.4,
    max_tokens: int = 900,
    image_b64: str = "",
    gateway=None,
    llm_engine=None,
    timeout: int = 90,
) -> Tuple[bool, str]:
    base_url, api_key = resolve_llm_endpoint(gateway=gateway, llm_engine=llm_engine)
    url = base_url.rstrip("/") + "/v1/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    if image_b64:
        messages.append({
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
            ],
        })
    else:
        messages.append({"role": "user", "content": prompt})

    payload = {
        "model": (getattr(llm_engine, "current_model_name", None) or "local-model"),
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    try:
        sess = requests.Session()
        sess.trust_env = False
        r = sess.post(url, headers=headers, json=payload, timeout=timeout)
        if r.status_code != 200:
            return False, f"LLM HTTP {r.status_code}: {(r.text or '')[:200]}"
        data = r.json()
        txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL | re.IGNORECASE).strip()
        return True, txt or "(boş yanıt)"
    except Exception as exc:
        return False, i18n.pick(
            f"Yerel LLM'e bağlanılamadı (model yüklü değil olabilir): {exc}",
            f"Could not connect to local LLM (model may not be loaded): {exc}",
        )


def get_saved_tracked_sources(config: Optional[ConfigManager] = None) -> List[str]:
    """Kullanıcının uygulama genelinde takip ettiği kayıtlı web/RSS/kaynak URL'lerini döndürür."""
    cfg = config or ConfigManager()
    raw = cfg.get("tracked_sources", []) or []
    out: List[str] = []
    seen = set()
    for item in raw:
        u = str(item or "").strip()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def save_tracked_sources(urls: List[str], config: Optional[ConfigManager] = None) -> List[str]:
    """Kullanıcının takip ettiği web/RSS/kaynak URL listesini kalıcı olarak kaydeder."""
    cfg = config or ConfigManager()
    cleaned = _parse_source_urls("\n".join(str(x or "") for x in (urls or [])))
    cfg.set("tracked_sources", cleaned)
    return cleaned


def _parse_source_urls(raw_text: str) -> List[str]:
    """Satır veya virgülle ayrılmış site/RSS/Atom/GitHub URL'lerini temizleyip normalleştirir."""
    out: List[str] = []
    seen = set()
    for chunk in re.split(r"[\r\n,;]+", str(raw_text or "")):
        u = chunk.strip()
        if not u or u.startswith("#"):
            continue
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", u):
            if "." in u and " " not in u:
                u = "https://" + u
            else:
                continue
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _discover_feed_url(html_text: str, base_url: str) -> str:
    """Normal bir web sayfasının HTML başlığındaki RSS/Atom <link rel='alternate'> adresini keşfeder."""
    from urllib.parse import urljoin
    if not html_text:
        return ""
    for m in re.finditer(r"<link\b[^>]+>", html_text[:40000], flags=re.IGNORECASE):
        tag = m.group(0)
        low = tag.lower()
        if "alternate" not in low:
            continue
        if not any(t in low for t in ("application/rss+xml", "application/atom+xml", "application/feed+json", "text/xml")):
            continue
        hm = re.search(r"""href\s*=\s*['"]([^'"]+)['"]""", tag, flags=re.IGNORECASE)
        if hm and hm.group(1).strip():
            return urljoin(base_url, hm.group(1).strip())
    return ""


def fetch_tracked_web_sources(
    raw_urls: str = "",
    query: str = "",
    limit: int = 6,
    lang: str = "en",
    legacy_source: str = "",
    config: Optional[ConfigManager] = None,
    timeout: int = 12,
) -> Tuple[bool, str]:
    """
    Evrensel, küresel web & kaynak takip motoru:
      1) Kullanıcının düğüme girdiği URL'ler (veya boşsa kayıtlı `tracked_sources` listesi):
         - Doğrudan RSS/Atom akışıysa öğeleri çeker
         - Normal web sitesiyse önce sayfa içinden RSS/Atom linki keşfeder, yoksa temiz metni okur
         - Tüm URL'ler SSRF güvenlik süzgecinden geçer
      2) İsteğe bağlı arama sorgusu (`query`) varsa çoklu motorla güncel web araması yapar
      3) Hiç URL ve sorgu girilmemişse kayıtlı kaynak yoksa kullanıcıya yol gösterir / genel sorgu yapar
    """
    from urllib.parse import urlparse
    from core.web_search_engines import parse_rss_feed_xml
    from core.web_tools import _is_safe_public_url, fetch_rss_news, fetch_webpage, web_search

    lim = max(2, min(15, int(limit or 6)))
    urls = _parse_source_urls(raw_urls)
    if not urls and not (query or "").strip():
        urls = get_saved_tracked_sources(config=config)

    blocks: List[str] = []
    errors: List[str] = []

    if urls:
        per_site = max(2, min(lim, max(3, lim // max(1, len(urls)) + 1)))
        headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Linux-AI-Studio/2.0"}
        for u in urls[:12]:
            ok_u, err_u = _is_safe_public_url(u)
            if not ok_u:
                errors.append(f"⛔ {u}: {err_u}")
                continue
            host = urlparse(u).netloc or u
            try:
                r = requests.get(u, headers=headers, timeout=timeout, allow_redirects=True)
                r.raise_for_status()
                ok_fin, err_fin = _is_safe_public_url(str(getattr(r, "url", "") or u))
                if not ok_fin:
                    errors.append(f"⛔ {u}: {err_fin}")
                    continue
                ctype = str((getattr(r, "headers", None) or {}).get("Content-Type", "")).lower()
                raw_bytes = r.content or b""
                head_txt = raw_bytes[:1024].decode("utf-8", errors="ignore").lstrip().lower()
                is_xml_feed = (
                    any(k in ctype for k in ("xml", "rss", "atom"))
                    or head_txt.startswith("<?xml")
                    or "<rss" in head_txt
                    or "<feed" in head_txt
                    or "<rdf:rdf" in head_txt
                )
                items = []
                if is_xml_feed:
                    items = parse_rss_feed_xml(raw_bytes, limit=per_site, source_override=host)
                else:
                    html_txt = r.text or ""
                    feed_link = _discover_feed_url(html_txt, str(getattr(r, "url", "") or u))
                    if feed_link and _is_safe_public_url(feed_link)[0]:
                        rf = fetch_rss_news(topic_or_url=feed_link, lang=lang, limit=per_site, timeout=timeout)
                        if rf.get("ok") and rf.get("items"):
                            items = rf["items"]

                if items:
                    sec = [f"### 🌐 {host}"]
                    for it in items[:per_site]:
                        ttl = str(it.get("title") or "").strip()
                        lnk = str(it.get("url") or it.get("link") or "").strip()
                        summ = str(it.get("summary") or "").strip()[:160]
                        sec.append(f"- **{ttl}**" + (f" ({lnk})" if lnk else "") + (f" — {summ}" if summ else ""))
                    blocks.append("\n".join(sec))
                else:
                    pg = fetch_webpage(u, max_chars=1800, timeout=timeout)
                    if pg.get("ok") and pg.get("content"):
                        blocks.append(f"### 🌐 {pg.get('title') or host}\n({pg.get('url') or u})\n{pg['content'][:1200]}")
                    else:
                        errors.append(f"⚠ {host}: {pg.get('error') or 'İçerik çıkarılamadı.'}")
            except Exception as exc:
                errors.append(f"⚠ {host}: {exc}")

    q = (query or "").strip()
    if q:
        res = web_search(q, max_results=lim, lang=lang)
        items = res.get("results") or []
        if items:
            sec = [f"### 🔎 {q}"]
            for it in items[:lim]:
                sec.append(f"- **{it.get('title', '')}** ({it.get('url', '')}): {str(it.get('snippet') or '')[:160]}")
            blocks.append("\n".join(sec))
        elif not blocks:
            errors.append(res.get("error") or i18n.pick("Web araması sonuç döndürmedi.", "Web search returned no results."))

    # Geriye dönük uyumluluk: eski akışlarda yalnızca `source` kalmışsa
    if not blocks and not urls and not q and legacy_source:
        topic_map = {"tech_tr": "technology", "linux": "linux open source", "ai": "artificial intelligence", "world": "world news"}
        rf = fetch_rss_news(topic_or_url=topic_map.get(legacy_source, legacy_source), lang=lang, limit=lim, timeout=timeout)
        items = rf.get("items") or []
        if items:
            blocks.append("\n".join(
                f"- **{it.get('title', '')}** ({it.get('source', '')}) — {str(it.get('summary') or '')[:160]}"
                for it in items[:lim]
            ))

    if blocks:
        if errors:
            blocks.append("\n".join(errors))
        return True, "\n\n".join(blocks)

    if errors:
        return False, "\n".join(errors)

    return False, i18n.pick(
        "Henüz takip edilecek site URL'si veya arama sorgusu girilmedi. 'Kaynaklarım (URL)' butonundan istediğiniz web/RSS sitelerini ekleyin veya düğüme URL / arama sorgusu yazın.",
        "No website URLs or search query configured yet. Add your favorite sites/RSS feeds via 'My Sources (URLs)' or enter URLs / a search query on the node.",
    )


def execute_single_node(
    node: dict,
    upstream_text: str,
    all_outputs: Dict[str, str],
    gateway=None,
    llm_engine=None,
    second_brain=None,
    trigger_override: str = "",
) -> Tuple[bool, str]:
    """Tek bir akış düğümünü güvenli şekilde çalıştırır ve (ok, çıktı_metni) döndürür."""
    ntype = str(node.get("type") or "")
    cfg = dict(node.get("config") or {})

    if ntype in ("manual_trigger", "schedule_trigger"):
        txt = trigger_override or str(cfg.get("initial_input") or "") or f"Tetiklendi ({time.strftime('%H:%M:%S')})"
        return True, txt

    if ntype == "folder_watch_trigger":
        folder = os.path.expanduser(str(cfg.get("folder_path") or "~/Downloads"))
        if trigger_override:
            return True, trigger_override
        if not os.path.isdir(folder):
            return False, f"Klasör bulunamadı: {folder}"
        entries = sorted(Path(folder).iterdir(), key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        names = [p.name for p in entries[:10] if p.is_file()]
        return True, f"Klasör: {folder}\nSon dosyalar: {', '.join(names) if names else '(boş)'}"

    if ntype == "health_alert_trigger":
        snap = collect_system_doctor_snapshot()
        return True, trigger_override or format_system_doctor_markdown(snap)

    if ntype == "system_doctor":
        snap = collect_system_doctor_snapshot()
        return True, format_system_doctor_markdown(snap)

    if ntype == "web_news":
        raw_urls = _render_template(str(cfg.get("urls") or ""), upstream_text, all_outputs).strip()
        query = _render_template(str(cfg.get("query") or ""), upstream_text, all_outputs).strip()
        legacy_src = str(cfg.get("source") or "").strip()
        lim = max(2, min(15, int(cfg.get("limit") or 6)))
        return fetch_tracked_web_sources(
            raw_urls=raw_urls,
            query=query,
            limit=lim,
            lang=i18n.current_lang or "en",
            legacy_source=legacy_src,
        )

    if ntype == "internet_archive":
        from core.internet_archive import internet_archive_search, wayback_lookup
        mode = str(cfg.get("mode") or "archive_search").strip().lower()
        q_or_u = _render_template(str(cfg.get("query_or_url") or "{{input}}"), upstream_text, all_outputs).strip()
        yf = str(cfg.get("year_from") or "").strip()
        yt = str(cfg.get("year_to") or "").strip()
        lim = max(1, min(15, int(cfg.get("limit") or 6)))
        if mode == "wayback_url" or q_or_u.startswith(("http://", "https://")):
            res = wayback_lookup(url=q_or_u, year_from=yf, year_to=yt, read_snapshot=True, max_snapshots=lim)
            if not res.get("ok"):
                return False, str(res.get("error") or "Wayback kaydı bulunamadı.")
            sel = res.get("selected_snapshot") or {}
            lines = [
                f"## 🕰️ Wayback Machine — {res.get('url', q_or_u)}",
                f"- **Seçili Kopya:** {sel.get('date', '')} ({sel.get('archive_url', '')})",
                f"- **Bulunan Kopyalar ({res.get('snapshot_count', 0)}):**",
            ]
            for sn in (res.get("snapshots") or [])[:lim]:
                lines.append(f"  - {sn.get('date', '')} → {sn.get('archive_url', '')}")
            if res.get("content"):
                lines.append(f"\n### {res.get('title') or 'Arşiv İçeriği'}\n{res['content'][:3200]}")
            return True, "\n".join(lines)
        res = internet_archive_search(query=q_or_u, year_from=yf, year_to=yt, limit=lim)
        if not res.get("ok"):
            return False, str(res.get("error") or "Internet Archive araması başarısız.")
        items = res.get("results") or []
        if not items:
            return True, i18n.pick("Internet Archive'de eşleşen kayıt bulunamadı.", "No matching items found on Internet Archive.")
        lines = [f"## 🏛️ Internet Archive — '{q_or_u}' ({res.get('total_found', len(items))} kayıt)"]
        for it in items[:lim]:
            lines.append(
                f"- **{it.get('title', '')}** [{it.get('mediatype', '')} • {it.get('date', '')}] "
                f"({it.get('details_url', '')}) — Torrent: {it.get('torrent_url', '')}"
            )
        return True, "\n".join(lines)

    if ntype == "file_inspector":
        folder = os.path.expanduser(_render_template(str(cfg.get("folder_path") or "~/Downloads"), upstream_text, all_outputs))
        if not os.path.isdir(folder):
            return False, f"Klasör bulunamadı: {folder}"
        lim = max(5, min(60, int(cfg.get("limit") or 20)))
        items = []
        for p in sorted(Path(folder).iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)[:lim]:
            if p.is_file():
                sz_kb = round(p.stat().st_size / 1024.0, 1)
                items.append(f"- {p.name} ({sz_kb} KB)")
        return True, f"Klasör: {folder} ({len(items)} dosya)\n" + "\n".join(items)

    if ntype == "shell_readonly":
        cmd = _render_template(str(cfg.get("command") or ""), upstream_text, all_outputs).strip()
        if not cmd:
            return False, "Komut boş."
        safety = assess_command_safety(cmd)
        if not safety.is_safe_auto:
            why = "; ".join(safety.reasons) if safety.reasons else "Yalnızca salt-okunur komutlara izin verilir."
            return False, f"Güvenlik engeli ({safety.risk_level}): {why}"
        try:
            proc = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True, timeout=20)
            out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
            return proc.returncode == 0, out.strip()[:4000] or "(çıktı yok)"
        except Exception as exc:
            return False, str(exc)

    if ntype == "rag_search":
        q = _render_template(str(cfg.get("query") or "{{input}}"), upstream_text, all_outputs).strip()
        top_k = max(1, min(10, int(cfg.get("top_k") or 5)))
        if second_brain is not None:
            hits = second_brain.hybrid_query(q, top_k=top_k)
        else:
            from core.rag_manager import RAGManager
            hits = RAGManager().query_relevant_chunks(q, top_k=top_k)
        if not hits:
            return True, i18n.pick("İkinci Beyin deposunda eşleşen kayıt bulunamadı.", "No matching entries in Second Brain.")
        lines = [f"[{fn} #{idx}] {txt[:420]}" for fn, idx, txt in hits]
        return True, "\n\n".join(lines)

    if ntype == "llm_prompt":
        prompt = _render_template(str(cfg.get("prompt") or "{{input}}"), upstream_text, all_outputs)
        sys_p = str(cfg.get("system_prompt") or "")
        return _call_local_llm_chat(
            prompt=prompt,
            system_prompt=sys_p,
            temperature=float(cfg.get("temperature") or 0.4),
            max_tokens=int(cfg.get("max_tokens") or 900),
            gateway=gateway,
            llm_engine=llm_engine,
        )

    if ntype == "screen_vision":
        import base64
        from core.agent_studio.jarvis_voice import capture_screen_to_png
        ok_cap, img_path, err_cap = capture_screen_to_png()
        if not ok_cap:
            return False, f"Ekran görüntüsü alınamadı: {err_cap}"
        try:
            b64 = base64.b64encode(Path(img_path).read_bytes()).decode("ascii")
        except Exception as exc:
            return False, str(exc)
        prompt = _render_template(str(cfg.get("prompt") or "Ekranda ne görüyorsun?"), upstream_text, all_outputs)
        return _call_local_llm_chat(
            prompt=prompt,
            system_prompt="Sen ekrandaki içeriği gören yardımcı bir Linux asistanısın.",
            image_b64=b64,
            gateway=gateway,
            llm_engine=llm_engine,
        )

    if ntype == "director_clip":
        from core.director_pipeline import plan_short_film_scenes
        idea = _render_template(str(cfg.get("idea") or "{{input}}"), upstream_text, all_outputs).strip()
        n_sc = max(2, min(8, int(cfg.get("num_scenes") or 4)))
        style = str(cfg.get("style") or "Cinematic")
        base_url, api_key = resolve_llm_endpoint(gateway=gateway, llm_engine=llm_engine)
        plan = plan_short_film_scenes(
            idea=idea or "Neon futuristic city at dusk",
            num_scenes=n_sc,
            language=i18n.current_lang or "tr",
            gateway_url=base_url if (llm_engine and getattr(llm_engine, "is_running", lambda: False)()) else "",
            api_key=api_key,
            style=style,
        )
        md_lines = [f"# 🎬 {plan.get('title', 'Senaryo')}", f"**Müzik Stili:** {plan.get('music_prompt', '')}", ""]
        for sc in (plan.get("scenes") or []):
            md_lines.append(f"### Sahne {sc['idx']} ({sc.get('duration_sec', 4)}s)")
            if sc.get("narration"):
                md_lines.append(f"- **Dış Ses:** {sc['narration']}")
            md_lines.append(f"- **Görsel:** {sc.get('image_prompt', '')}")
            md_lines.append(f"- **Kamera:** {sc.get('motion_prompt', '')}")
            md_lines.append("")
        return True, "\n".join(md_lines)

    if ntype == "notify_output":
        title = str(cfg.get("title") or "Linux AI Studio")
        body = (upstream_text or "Akış tamamlandı.")[:280]
        try:
            subprocess.Popen(["notify-send", title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        return True, f"Bildirim gönderildi: {title}\n{body}"

    if ntype == "speak_tts":
        lang = str(cfg.get("lang") or i18n.current_lang or "tr")
        ok_s, info_s = LocalTTSSpeaker.speak(upstream_text or "", lang=lang)
        return ok_s, f"Sesli okuma ({info_s})" if ok_s else str(info_s)

    if ntype == "telegram_send":
        from core.agent_studio.telegram_bridge import send_telegram_message
        c = ConfigManager()
        tok = str(c.get("telegram_bot_token", "") or "").strip()
        cid = str(c.get("telegram_chat_id", "") or "").strip()
        if not tok or not cid:
            return False, "Telegram Bot Token veya Chat ID ayarlı değil (Ajan Studio → Telegram sekmesinden girin)."
        pref = str(cfg.get("prefix") or "")
        ok_t, msg_t = send_telegram_message(tok, cid, pref + (upstream_text or ""))
        return ok_t, msg_t

    if ntype == "save_markdown":
        pref = re.sub(r"[^A-Za-z0-9_-]+", "_", str(cfg.get("filename_prefix") or "ajan_rapor")).strip("_") or "ajan_rapor"
        out_dir = Path(os.path.expanduser(str(cfg.get("output_dir") or "").strip())) if cfg.get("output_dir") else REPORTS_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        fp = out_dir / f"{pref}_{time.strftime('%Y%m%d_%H%M%S')}.md"
        fp.write_text(upstream_text or "", encoding="utf-8")
        return True, f"Rapor kaydedildi: {fp}"

    return False, f"Bilinmeyen düğüm türü: {ntype}"


class FlowExecutionWorker(QThread):
    """Görsel akışı topolojik sırayla arka planda çalıştırır ve her düğümün canlı durumunu yayınlar."""
    node_started = pyqtSignal(str)
    node_finished = pyqtSignal(str, bool, str)
    flow_finished = pyqtSignal(bool, str, dict)

    def __init__(self, flow: dict, gateway=None, llm_engine=None, second_brain=None, trigger_override: str = "", parent=None):
        super().__init__(parent)
        self.flow = copy.deepcopy(flow)
        self.gateway = gateway
        self.llm_engine = llm_engine
        self.second_brain = second_brain
        self.trigger_override = trigger_override

    def run(self):
        nodes = self.flow.get("nodes") or []
        edges = self.flow.get("edges") or []
        ok_sort, order, err = topological_sort_flow(nodes, edges)
        if not ok_sort:
            self.flow_finished.emit(False, err, {})
            return

        by_id = {str(n["id"]): n for n in nodes if n.get("id")}
        parents_of: Dict[str, List[str]] = {nid: [] for nid in order}
        for e in edges:
            src, dst = str(e.get("from") or ""), str(e.get("to") or "")
            if src in by_id and dst in by_id and src != dst:
                parents_of[dst].append(src)

        outputs: Dict[str, str] = {}
        last_ok_text = ""
        all_ok = True

        for nid in order:
            if self.isInterruptionRequested():
                self.flow_finished.emit(False, "Akış iptal edildi.", outputs)
                return
            node = by_id[nid]
            self.node_started.emit(nid)
            up_chunks = [outputs[p] for p in parents_of.get(nid, []) if p in outputs and outputs[p]]
            up_text = "\n\n---\n\n".join(up_chunks)
            ok_n, out_txt = execute_single_node(
                node,
                upstream_text=up_text,
                all_outputs=outputs,
                gateway=self.gateway,
                llm_engine=self.llm_engine,
                second_brain=self.second_brain,
                trigger_override=self.trigger_override if not parents_of.get(nid) else "",
            )
            outputs[nid] = out_txt
            self.node_finished.emit(nid, ok_n, out_txt)
            if ok_n:
                last_ok_text = out_txt
            else:
                all_ok = False
                # Kritik upstream düğüm hata verirse akışı durdur
                if NODE_CATALOG.get(node.get("type", ""), {}).get("category") != "output":
                    self.flow_finished.emit(False, f"[{nid}] {out_txt}", outputs)
                    return

        self.flow_finished.emit(all_ok, last_ok_text or "Akış tamamlandı.", outputs)


class AutomationScheduler(QObject):
    """Etkinleştirilmiş akışların zamanlayıcı, klasör izleyici ve sistem eşiği tetikleyicilerini arka planda kontrol eder."""
    flow_triggered = pyqtSignal(str, str)  # (flow_id, trigger_reason)

    def __init__(self, store: AgentFlowStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._last_run_ts: Dict[str, float] = {}
        self._last_daily_key: Dict[str, str] = {}
        self._folder_snapshots: Dict[str, set] = {}
        self._timer = QTimer(self)
        self._timer.setInterval(30_000)  # Her 30 sn hafif kontrol
        self._timer.timeout.connect(self.check_triggers)

    def start(self):
        if not self._timer.isActive():
            self._timer.start()

    def stop(self):
        self._timer.stop()

    def check_triggers(self):
        now = time.time()
        hm_now = time.strftime("%H:%M")
        day_now = time.strftime("%Y-%m-%d")

        for fl in list(self.store.flows):
            if not fl.get("enabled"):
                continue
            fid = str(fl.get("id") or "")
            for node in (fl.get("nodes") or []):
                nt = node.get("type")
                cfg = node.get("config") or {}

                if nt == "schedule_trigger":
                    daily = str(cfg.get("daily_time") or "").strip()
                    if daily and daily == hm_now and self._last_daily_key.get(fid) != day_now:
                        self._last_daily_key[fid] = day_now
                        self._last_run_ts[fid] = now
                        self.flow_triggered.emit(fid, f"Günlük zamanlayıcı ({daily})")
                        break
                    ival_s = max(60, int(cfg.get("interval_min") or 60) * 60)
                    if not daily and (now - self._last_run_ts.get(fid, 0.0)) >= ival_s:
                        self._last_run_ts[fid] = now
                        self.flow_triggered.emit(fid, f"Periyodik zamanlayıcı ({ival_s // 60} dk)")
                        break

                elif nt == "folder_watch_trigger":
                    folder = os.path.expanduser(str(cfg.get("folder_path") or ""))
                    if not folder or not os.path.isdir(folder):
                        continue
                    exts = {e.strip().lower() for e in str(cfg.get("extensions") or "").split(",") if e.strip()}
                    try:
                        cur_files = {
                            p.name for p in Path(folder).iterdir()
                            if p.is_file() and (not exts or p.suffix.lower() in exts)
                        }
                    except OSError:
                        continue
                    prev = self._folder_snapshots.get(fid)
                    self._folder_snapshots[fid] = cur_files
                    if prev is not None:
                        added = sorted(cur_files - prev)
                        if added:
                            self.flow_triggered.emit(fid, f"Yeni dosya algılandı ({folder}): {', '.join(added[:5])}")
                            break

                elif nt == "health_alert_trigger":
                    if (now - self._last_run_ts.get(fid, 0.0)) < 300:
                        continue
                    snap = collect_system_doctor_snapshot()
                    max_gpu = float(cfg.get("max_gpu_temp") or 85)
                    max_disk = float(cfg.get("max_disk_pct") or 90)
                    max_ram = float(cfg.get("max_ram_pct") or 92)
                    reasons = []
                    ram_pct = float((snap.get("ram") or {}).get("percent") or 0)
                    if ram_pct >= max_ram:
                        reasons.append(f"RAM %{ram_pct:.0f} >= %{max_ram:.0f}")
                    for d in (snap.get("disks") or []):
                        if float(d.get("percent") or 0) >= max_disk:
                            reasons.append(f"Disk {d.get('mount', '/')} %{d['percent']:.0f}")
                    for g in (snap.get("gpus") or []):
                        if float(g.get("temp_c") or 0) >= max_gpu:
                            reasons.append(f"GPU {g.get('temp_c')}°C >= {max_gpu:.0f}°C")
                    if reasons:
                        self._last_run_ts[fid] = now
                        self.flow_triggered.emit(fid, "Sistem eşiği aşıldı: " + "; ".join(reasons))
                        break
