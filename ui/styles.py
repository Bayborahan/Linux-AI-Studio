from core.config_manager import DEFAULT_FONT_SIZES

def get_stylesheet(theme: str = "dark", font_sizes: dict = None, chat_font_family: str = "") -> str:
    is_dark = (theme != "light")

    fs = dict(DEFAULT_FONT_SIZES)
    if isinstance(font_sizes, int):
        fs = {k: font_sizes for k in fs}
    elif isinstance(font_sizes, dict):
        for k in fs:
            if k in font_sizes:
                fs[k] = int(font_sizes[k])

    fs_ui = fs["ui"]
    fs_side = fs["sidebar"]
    fs_chat = fs["chat"]
    fs_models = fs["models"]
    fs_term = fs["terminal"]

    safe_ff = (chat_font_family or "").replace('"', "").replace(";", "").replace("\n", "").strip()
    chat_ff_css = f'font-family: "{safe_ff}", "Inter", "Noto Sans", sans-serif;' if safe_ff else ""

    if is_dark:
        bg_main = "#1a1b1e"
        bg_sidebar = "#131417"
        bg_surface = "#22242a"
        bg_input = "#1e2026"
        bg_hover = "#2b2e36"
        border = "#2f333d"
        text = "#e4e8ef"
        text_muted = "#8f98a8"
        accent = "#3584e4"
        accent_hover = "#1c71d8"
        user_bubble = "#26558a"
        ai_bubble = "#252830"
        tab_bg = "#17191e"
        slider_groove = "#343844"
        terminal_bg = "#0d0f13"
        terminal_fg = "#5af78e"
        preview_bg = "#121317"
    else:
        bg_main = "#f4f5f7"
        bg_sidebar = "#e7e9ee"
        bg_surface = "#ffffff"
        bg_input = "#ffffff"
        bg_hover = "#dfe3ec"
        border = "#cfd4de"
        text = "#1c2026"
        text_muted = "#596270"
        accent = "#2672d4"
        accent_hover = "#1b5cb0"
        user_bubble = "#2672d4"
        ai_bubble = "#e7eaf0"
        tab_bg = "#e0e3ea"
        slider_groove = "#c7cdd9"
        terminal_bg = "#161920"
        terminal_fg = "#5af78e"
        preview_bg = "#e9ecf2"

    return f"""
QMainWindow, QDialog, QWidget#CentralWidget, QStackedWidget {{
    background-color: {bg_main};
    color: {text};
    font-size: {fs_ui}px;
}}

QWidget {{
    color: {text};
    font-size: {fs_ui}px;
}}

/* ---- SOL MENÜ (Bölge: sidebar) ---- */
#SidebarWidget {{
    background-color: {bg_sidebar};
    border-right: 1px solid {border};
    min-width: 256px;
    max-width: 276px;
}}

#SidebarWidget QLabel[role="app-title"] {{
    font-size: {fs_side + 1}px;
    font-weight: 800;
    color: {text};
}}

#SidebarWidget QLabel[role="app-subtitle"] {{
    font-size: {max(fs_side - 3, 9)}px;
    font-weight: 600;
    color: {accent};
}}

#SidebarWidget QPushButton[class="nav-button"] {{
    text-align: left;
    padding: 10px 14px;
    font-size: {fs_side}px;
    font-weight: 500;
    color: {text_muted};
    background-color: transparent;
    border: none;
    border-radius: 6px;
    margin: 2px 8px;
}}

#SidebarWidget QPushButton[class="nav-button"]:hover {{
    background-color: {bg_hover};
    color: {text};
}}

#SidebarWidget QPushButton[class="nav-button"]:checked {{
    background-color: {bg_surface};
    color: {accent};
    font-weight: 700;
    border: 1px solid {border};
}}

/* ---- GENEL ROLLER (Bölge: ui) ---- */
QLabel[role="page-title"] {{
    font-size: {fs_ui + 5}px;
    font-weight: 700;
    color: {text};
}}

QLabel[role="section-title"] {{
    font-size: {fs_ui + 1}px;
    font-weight: 700;
    color: {accent};
}}

QLabel[role="card-title"] {{
    font-size: {fs_ui + 1}px;
    font-weight: 700;
    color: {text};
}}

QLabel[role="muted"] {{
    font-size: {max(fs_ui - 1, 10)}px;
    color: {text_muted};
}}

QLabel[role="mono-path"] {{
    font-family: monospace;
    font-size: {max(fs_ui - 1, 10)}px;
    color: {accent};
}}

QLabel[role="preview-box"] {{
    background-color: {preview_bg};
    border: 1px solid {border};
    border-radius: 8px;
    color: {text_muted};
}}

QPushButton {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 6px 12px;
    font-size: {fs_ui}px;
}}

QPushButton:hover {{
    background-color: {bg_hover};
}}

QPushButton:disabled {{
    color: {text_muted};
    background-color: {tab_bg};
}}

QPushButton[class="primary-btn"] {{
    background-color: {accent};
    color: #ffffff;
    font-weight: 600;
    border: none;
    border-radius: 6px;
    padding: 8px 16px;
    font-size: {fs_ui}px;
}}

QPushButton[class="primary-btn"]:hover {{
    background-color: {accent_hover};
}}

QPushButton[class="primary-btn"]:disabled {{
    background-color: {slider_groove};
    color: {text_muted};
}}

QScrollArea, QScrollArea > QWidget > QWidget {{
    background-color: transparent;
    border: none;
}}

/* ---- SOHBET BÖLGESİ (Bölge: chat) ---- */
#ChatContainer {{
    background-color: {bg_main};
}}

#ChatView QLabel[class="user-bubble"] {{
    background-color: {user_bubble};
    color: #ffffff;
    border-radius: 12px;
    padding: 10px 14px;
    margin: 4px 12px 4px 60px;
    font-size: {fs_chat}px;
}}

#ChatView QLabel[class="assistant-bubble"] {{
    background-color: {ai_bubble};
    color: {text};
    border: 1px solid {border};
    border-radius: 12px;
    padding: 10px 14px;
    margin: 4px 60px 4px 12px;
    font-size: {fs_chat}px;
}}

/* ---- MODEL LİSTESİ BÖLGESİ (Bölge: models) ---- */
#ModelsView QLabel[role="card-title"] {{
    font-size: {fs_models + 2}px;
    font-weight: 700;
    color: {text};
}}

#ModelsView QLabel[role="muted"] {{
    font-size: {max(fs_models - 1, 10)}px;
    color: {text_muted};
}}

#ModelsView QLabel[class="badge"] {{
    font-size: {max(fs_models - 2, 10)}px;
}}

#ModelsView QTabBar::tab {{
    font-size: {fs_models}px;
}}

QTextEdit, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QListWidget {{
    background-color: {bg_input};
    color: {text};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 6px 10px;
    font-size: {fs_ui}px;
}}

QTextEdit#ChatInput {{
    font-size: {fs_chat}px;
    {chat_ff_css}
}}

QComboBox QAbstractItemView {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {border};
    selection-background-color: {accent};
    selection-color: #ffffff;
}}

QCheckBox {{
    color: {text};
    spacing: 8px;
    font-size: {fs_ui}px;
}}

QSlider::groove:horizontal {{
    height: 6px;
    background: {slider_groove};
    border-radius: 3px;
}}

QSlider::sub-page:horizontal {{
    background: {accent};
    border-radius: 3px;
}}

QSlider::handle:horizontal {{
    background: #ffffff;
    border: 2px solid {accent};
    width: 16px;
    margin: -5px 0;
    border-radius: 8px;
}}

QTabWidget::pane {{
    border: 1px solid {border};
    background-color: {bg_main};
    border-radius: 6px;
}}

QTabBar::tab {{
    background-color: {tab_bg};
    color: {text_muted};
    padding: 8px 18px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    margin-right: 2px;
    font-size: {fs_ui}px;
}}

QTabBar::tab:selected {{
    background-color: {bg_surface};
    color: {text};
    font-weight: 700;
    border: 1px solid {border};
    border-bottom: none;
}}

QFrame[class="settings-group"], QFrame[class="engine-card"], QFrame[class="model-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 12px;
    margin-bottom: 10px;
}}

QLabel[class="badge"] {{
    background-color: {bg_hover};
    color: {accent};
    border: 1px solid {border};
    border-radius: 4px;
    padding: 2px 6px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QProgressBar {{
    background-color: {slider_groove};
    border: none;
    border-radius: 5px;
}}

QProgressBar::chunk {{
    background-color: {accent};
    border-radius: 5px;
}}

QMenu {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {border};
}}

QMenu::item:selected {{
    background-color: {accent};
    color: #ffffff;
}}

/* ---- TERMİNAL VE GÜNLÜK (Bölge: terminal) ---- */

QFrame[class="terminal-card"] {{
    background-color: {bg_surface};
    border: 1px solid {accent};
    border-radius: 10px;
    margin: 4px 12px;
}}

QFrame[class="assistant-bubble-frame"] {{
    background-color: {ai_bubble};
    border: 1px solid {border};
    border-radius: 12px;
    margin: 4px 12px;
}}

#ChatView QLabel[role="chat-body"] {{
    font-size: {fs_chat}px;
    {chat_ff_css}
    color: {text};
}}

#ChatView QFrame[class="code-card"] QTextEdit#TerminalBox,
#ChatView QFrame[class="code-card"] QTextBrowser#TerminalBox {{
    font-size: {max(fs_chat - 2, 11)}px;
}}

QLabel[role="math-body"] {{
    font-size: {fs_chat + 3}px;
    font-weight: 600;
    padding: 6px 8px;
    color: {text};
}}

QPushButton[class="mini-btn"] {{
    padding: 2px 8px;
    font-size: {max(fs_ui - 2, 10)}px;
    border-radius: 4px;
}}


/* ---- SOL ALT DİL MODELİ (LLM) KONTROL KARTI ---- */
QFrame[class="llm-status-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-top: 2px solid {accent};
    border-radius: 10px;
}}

QLabel[role="llm-card-title"] {{
    font-size: {max(fs_side - 1, 10)}px;
    font-weight: 800;
    color: {accent};
}}

QLabel[role="llm-mini-muted"] {{
    font-size: {max(fs_side - 2, 10)}px;
    color: {text_muted};
}}

QLabel[class="metric-box"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 5px 8px;
    font-size: {max(fs_side - 2, 10)}px;
    color: {text_muted};
}}

QLabel[class="metric-box-active"] {{
    background-color: {bg_input};
    border: 1px solid #bd93f9;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: #bd93f9;
}}

QLabel[class="metric-pill-green"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px 6px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: #3fb950;
}}

QLabel[class="metric-pill-blue"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px 6px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: {accent};
}}

QLabel[class="metric-pill-purple"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px 6px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: #a371f7;
}}

QLabel[class="metric-pill-amber"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 4px 6px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 600;
    color: #d29922;
}}

QPushButton[class="stop-pill-btn"] {{
    background-color: {bg_input};
    color: #f85149;
    border: 1px solid {border};
    border-radius: 6px;
    padding: 3px 8px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
}}

QPushButton[class="stop-pill-btn"]:hover {{
    background-color: #3a1f22;
    border-color: #f85149;
}}

QPushButton[class="stop-pill-btn"]:disabled {{
    color: {text_muted};
}}

QPushButton[class="load-btn"] {{
    background-color: #2ea043;
    color: #ffffff;
    border: none;
    border-radius: 7px;
    padding: 6px 10px;
    font-size: {max(fs_side - 1, 11)}px;
    font-weight: 800;
}}

QPushButton[class="load-btn"]:hover {{
    background-color: #238636;
}}

QPushButton[class="unload-btn"] {{
    background-color: #cf3c36;
    color: #ffffff;
    border: none;
    border-radius: 7px;
    padding: 6px 10px;
    font-size: {max(fs_side - 1, 11)}px;
    font-weight: 800;
}}

QPushButton[class="unload-btn"]:hover {{
    background-color: #b52f2a;
}}

QPushButton[class="ram-btn"] {{
    background-color: {bg_input};
    color: {accent};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 5px 8px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
}}

QPushButton[class="ram-btn"]:disabled {{
    color: {text_muted};
    background-color: {tab_bg};
    border-color: {border};
}}

QPushButton[class="ram-btn"]:hover {{
    background-color: {bg_hover};
    border-color: {accent};
}}

QFrame[class="card-sep"] {{
    color: {border};
    background-color: {border};
    max-height: 1px;
}}


/* ---- TARAYICI BENZERİ MODEL SEKMELERİ VE METADATA KARTLARI ---- */
QTabWidget[class="browser-tabs"]::pane {{
    border: 1px solid {border};
    background-color: {bg_main};
    border-radius: 0 8px 8px 8px;
    top: -1px;
}}

QTabWidget[class="browser-tabs"] QTabBar::tab {{
    background-color: {tab_bg};
    color: {text_muted};
    padding: 9px 18px;
    border: 1px solid {border};
    border-bottom: none;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    margin-right: 4px;
    font-size: {fs_models}px;
    font-weight: 500;
}}

QTabWidget[class="browser-tabs"] QTabBar::tab:selected {{
    background-color: {bg_surface};
    color: {text};
    font-weight: 700;
    border-top: 2px solid {accent};
}}

QFrame[class="model-card"]:hover {{
    border: 1px solid {accent};
    background-color: {bg_hover};
}}

QFrame[class="model-card-active"] {{
    background-color: {bg_surface};
    border: 1px solid #3fb950;
    border-left: 3px solid #3fb950;
    border-radius: 8px;
    margin-bottom: 8px;
}}

QLabel[role="model-name"] {{
    font-size: {fs_models + 2}px;
    font-weight: 700;
    color: {text};
}}

QLabel[role="model-meta"] {{
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 400;
    color: {text_muted};
}}

QLabel[class="badge-live"] {{
    background-color: #1c3826;
    color: #3fb950;
    border: 1px solid #2ea043;
    border-radius: 5px;
    padding: 3px 8px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
}}

QLabel[class="cap-chip-tech"] {{
    background-color: {bg_input};
    color: {accent};
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 7px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 600;
}}

QLabel[class="cap-chip-vision"] {{
    background-color: {bg_input};
    color: #38bdf8;
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 7px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 600;
}}

QLabel[class="cap-chip-audio"] {{
    background-color: {bg_input};
    color: #f59e0b;
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 7px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 600;
}}

QLabel[class="cap-chip-think"] {{
    background-color: {bg_input};
    color: #c084fc;
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 7px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 600;
}}

QLabel[class="cap-chip-tool"] {{
    background-color: {bg_input};
    color: #3fb950;
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 7px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 600;
}}


/* ---- SAĞDAN KAYARAK AÇILAN MODEL AYARLARI PANELİ & VRAM BARI ---- */
QFrame[class="settings-drawer"] {{
    background-color: {bg_sidebar};
    border: 1px solid {border};
    border-left: 2px solid {accent};
    border-radius: 10px;
}}

QFrame[class="model-card-selected"] {{
    background-color: {bg_hover};
    border: 1px solid {accent};
    border-left: 3px solid {accent};
    border-radius: 8px;
    margin-bottom: 8px;
}}

QProgressBar[class="vram-bar-ok"] {{
    background-color: {slider_groove};
    border: 1px solid {border};
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: {text};
}}
QProgressBar[class="vram-bar-ok"]::chunk {{
    background-color: #2ea043;
    border-radius: 6px;
}}

QProgressBar[class="vram-bar-warn"] {{
    background-color: {slider_groove};
    border: 1px solid #d29922;
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: {text};
}}
QProgressBar[class="vram-bar-warn"]::chunk {{
    background-color: #d29922;
    border-radius: 6px;
}}

QProgressBar[class="vram-bar-over"] {{
    background-color: {slider_groove};
    border: 1px solid #f85149;
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: #ffffff;
}}
QProgressBar[class="vram-bar-over"]::chunk {{
    background-color: #cf3c36;
    border-radius: 6px;
}}


QTabWidget[class="drawer-tabs"]::pane {{
    border: 1px solid {border};
    background-color: {bg_surface};
    border-radius: 0 8px 8px 8px;
    top: -1px;
}}

QTabWidget[class="drawer-tabs"] QTabBar::tab {{
    background-color: {tab_bg};
    color: {text_muted};
    padding: 6px 12px;
    border: 1px solid {border};
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    margin-right: 3px;
    font-size: {max(fs_ui - 1, 11)}px;
    font-weight: 500;
}}

QTabWidget[class="drawer-tabs"] QTabBar::tab:selected {{
    background-color: {bg_surface};
    color: {text};
    font-weight: 700;
    border-top: 2px solid {accent};
}}


/* ---- TEK TİP CİHAZ İSİMLİ BELLEK/VRAM BARLARI, YÜKLEME BARI VE KİLİT ŞERİDİ ---- */
QLabel[role="meter-device-name"] {{
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: {text};
}}

QProgressBar[class="mem-bar-ok"],
QProgressBar[class="mem-bar-warn"],
QProgressBar[class="mem-bar-over"],
QProgressBar[class="mem-bar-ram"],
QProgressBar[class="load-progress-bar"] {{
    background-color: {slider_groove};
    border: 1px solid {border};
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: #ffffff;
}}

QProgressBar[class="mem-bar-ok"]::chunk {{
    background-color: #2ea043;
    border-radius: 6px;
}}

QProgressBar[class="mem-bar-warn"]::chunk {{
    background-color: #c68a15;
    border-radius: 6px;
}}

QProgressBar[class="mem-bar-over"]::chunk {{
    background-color: #cf3c36;
    border-radius: 6px;
}}

QProgressBar[class="mem-bar-ram"]::chunk {{
    background-color: {accent};
    border-radius: 6px;
}}

QProgressBar[class="load-progress-bar"]::chunk {{
    background-color: {accent};
    border-radius: 6px;
}}

QLabel[class="lock-banner"] {{
    background-color: {bg_input};
    color: #d29922;
    border: 1px solid #d29922;
    border-radius: 7px;
    padding: 6px 8px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QLineEdit:disabled, QCheckBox:disabled {{
    color: {text_muted};
    background-color: {tab_bg};
}}


/* ---- AYRI DÜŞÜNCE KARTI VE BALON ALTI TOKEN/SÜRE ÇUBUĞU ---- */
QFrame[class="thinking-card"] {{
    background-color: {bg_input};
    border: 1px solid #7c5cbf;
    border-left: 3px solid #a371f7;
    border-radius: 10px;
    margin: 2px 12px 2px 12px;
}}

QLabel[role="thinking-title"] {{
    font-size: {max(fs_chat - 1, 11)}px;
    font-weight: 700;
    color: #c084fc;
}}

QLabel[role="thinking-body"] {{
    font-size: {max(fs_chat - 1, 11)}px;
    color: {text_muted};
}}

QLabel[role="bubble-stats"] {{
    font-size: {max(fs_chat - 3, 10)}px;
    color: {text_muted};
}}


QFrame[class="user-bubble-frame"] {{
    background-color: {user_bubble};
    color: #ffffff;
    border-radius: 12px;
    margin: 4px 12px 2px 60px;
}}

QFrame[class="user-bubble-frame"] QLabel[role="user-chat-body"],
#ChatView QLabel[role="user-chat-body"] {{
    font-size: {fs_chat}px;
    {chat_ff_css}
    color: #ffffff;
    background: transparent;
}}


/* ---- SOL KART KALICI MODEL YÜKLÜ / BOŞTA / ÜRETİYOR BARLARI ---- */
QProgressBar[class="load-bar-idle"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 600;
    color: {text_muted};
}}

QProgressBar[class="load-bar-ready"] {{
    background-color: #1c3826;
    border: 1px solid #2ea043;
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 800;
    color: #ffffff;
}}
QProgressBar[class="load-bar-ready"]::chunk {{
    background-color: #2ea043;
    border-radius: 6px;
}}

QProgressBar[class="load-bar-active"] {{
    background-color: #2b1f42;
    border: 1px solid #a371f7;
    border-radius: 7px;
    text-align: center;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 800;
    color: #ffffff;
}}
QProgressBar[class="load-bar-active"]::chunk {{
    background-color: #8957e5;
    border-radius: 6px;
}}

QLabel[class="metric-box-loaded"] {{
    background-color: {bg_input};
    border: 1px solid #2ea043;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: #3fb950;
}}

QLabel[role="llm-model-ready"] {{
    font-size: {max(fs_side - 2, 10)}px;
    font-weight: 700;
    color: #3fb950;
}}


/* ---- SOHBET ÇALIŞMA MASASI KARTLARI (SVG, PAINT, KOD, STÜDYO KÖPRÜSÜ, MESAJ AKSİYONLARI) ---- */
QFrame[class="code-card"],
QFrame[class="svg-card"],
QFrame[class="paint-card"],
QFrame[class="studio-bridge-card"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 9px;
    margin: 4px 0px;
}}

QFrame[class="svg-card"] {{
    border-left: 3px solid #38bdf8;
}}

QFrame[class="paint-card"] {{
    border-left: 3px solid #f59e0b;
    margin: 4px 12px;
}}

QFrame[class="studio-bridge-card"] {{
    border-left: 3px solid #a371f7;
}}

QPushButton[class="msg-action-btn"] {{
    background-color: transparent;
    color: {text_muted};
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 1px 5px;
    font-size: {max(fs_ui - 2, 10)}px;
}}

QPushButton[class="msg-action-btn"]:hover {{
    background-color: {bg_hover};
    color: {text};
    border-color: {border};
}}

QPushButton[class="history-title-btn"] {{
    text-align: left;
    background-color: transparent;
    color: {text};
    border: none;
    padding: 4px 6px;
    font-size: {max(fs_ui - 1, 11)}px;
}}

QPushButton[class="history-title-btn"]:hover {{
    background-color: {bg_hover};
    border-radius: 5px;
}}

QPushButton[class="history-title-btn-active"] {{
    text-align: left;
    background-color: {bg_hover};
    color: {accent};
    font-weight: 700;
    border: 1px solid {border};
    border-radius: 5px;
    padding: 4px 6px;
    font-size: {max(fs_ui - 1, 11)}px;
}}

QLabel[class="file-chip"] {{
    background-color: rgba(255, 255, 255, 0.16);
    color: #ffffff;
    border-radius: 5px;
    padding: 2px 6px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QProgressBar[class="ctx-bar"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
    text-align: center;
    font-size: {max(fs_ui - 3, 10)}px;
    font-weight: 600;
    color: {text};
}}

QProgressBar[class="ctx-bar"]::chunk {{
    background-color: {accent};
    border-radius: 5px;
}}


QFrame[class="agent-terminal-card"] {{
    background-color: {bg_input};
    border: 1px solid #2ea043;
    border-left: 3px solid #3fb950;
    border-radius: 10px;
    margin: 2px 12px;
}}

QPushButton[class="agent-toggle-btn"] {{
    background-color: {bg_surface};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 5px 10px;
    font-size: {max(fs_ui - 1, 11)}px;
    font-weight: 600;
}}

QPushButton[class="agent-toggle-btn"]:checked {{
    background-color: #1c3826;
    color: #3fb950;
    border: 1px solid #2ea043;
    font-weight: 700;
}}


/* ---- HUGGING FACE ALT TARAYICI SEKMELERİ, HIZLI FİLTRE VE DOSYA SATIRLARI ---- */
QTabWidget[class="sub-browser-tabs"]::pane {{
    border: 1px solid {border};
    background-color: {bg_main};
    border-radius: 0 8px 8px 8px;
    top: -1px;
}}

QTabWidget[class="sub-browser-tabs"] QTabBar::tab {{
    background-color: {tab_bg};
    color: {text_muted};
    padding: 6px 14px;
    border: 1px solid {border};
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    margin-right: 3px;
    font-size: {max(fs_models - 1, 11)}px;
    font-weight: 500;
}}

QTabWidget[class="sub-browser-tabs"] QTabBar::tab:selected {{
    background-color: {bg_surface};
    color: {accent};
    font-weight: 700;
    border-top: 2px solid {accent};
}}

QPushButton[class="quick-filter-pill"] {{
    background-color: {bg_surface};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 12px;
    padding: 3px 11px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QPushButton[class="quick-filter-pill"]:hover {{
    background-color: {bg_hover};
    color: {text};
    border-color: {accent};
}}

QFrame[class="hf-file-row"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 7px;
}}

QFrame[class="hf-file-row"]:hover {{
    border-color: {accent};
}}


/* ---- BELİRGİN MODEL FORMAT ROZETLERİ (GGUF / CMF / SAFETENSORS / ONNX) & PAKET KARTLARI ---- */
QLabel[class="fmt-chip-gguf"] {{
    background-color: #16304d;
    color: #58a6ff;
    border: 1px solid #3584e4;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 800;
}}

QLabel[class="fmt-chip-cmf"] {{
    background-color: #2d1b46;
    color: #d2a8ff;
    border: 1px solid #a371f7;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 800;
}}

QLabel[class="fmt-chip-st"] {{
    background-color: #163626;
    color: #3fb950;
    border: 1px solid #2ea043;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 800;
}}

QLabel[class="fmt-chip-onnx"] {{
    background-color: #133842;
    color: #38bdf8;
    border: 1px solid #0ea5e9;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 800;
}}

QLabel[class="fmt-chip-other"] {{
    background-color: #3a2b14;
    color: #f59e0b;
    border: 1px solid #d29922;
    border-radius: 5px;
    padding: 2px 8px;
    font-size: {max(fs_models - 2, 10)}px;
    font-weight: 800;
}}

QFrame[class="missing-warn-card"] {{
    background-color: {bg_surface};
    border: 1px solid #d29922;
    border-left: 3px solid #f59e0b;
    border-radius: 8px;
}}

QFrame[class="bundle-file-row"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 6px;
}}


/* ---- MÜZİK STUDIO (SUNO / UDIO + PRO DAW STİLLERİ) ---- */
QPushButton[class="music-model-pill"] {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {accent};
    border-radius: 8px;
    padding: 6px 12px;
    font-size: {max(fs_ui - 1, 11)}px;
    font-weight: 700;
}}

QPushButton[class="music-model-pill"]:hover,
QPushButton[class="music-model-pill"]:checked {{
    background-color: {bg_hover};
    color: {accent};
}}

QFrame[class="music-dropdown-panel"] {{
    background-color: {bg_sidebar};
    border: 1px solid {accent};
    border-top: 2px solid {accent};
    border-radius: 10px;
}}

QPushButton[class="lyrics-tag-btn"] {{
    background-color: {bg_input};
    color: {accent};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 3px 8px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QPushButton[class="lyrics-tag-btn"]:hover {{
    background-color: {bg_hover};
    border-color: {accent};
}}

QPushButton[class="music-generate-btn"] {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3584e4, stop:1 #8957e5);
    color: #ffffff;
    border: none;
    border-radius: 9px;
    font-size: {fs_ui + 1}px;
    font-weight: 800;
    padding: 8px 16px;
}}

QPushButton[class="music-generate-btn"]:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #4a95f0, stop:1 #9d6ef5);
}}

QPushButton[class="music-preload-btn"] {{
    background-color: {bg_input};
    color: #3fb950;
    border: 1px solid #2ea043;
    border-radius: 7px;
    font-weight: 700;
}}

QPushButton[class="music-preload-btn"]:hover {{
    background-color: #1c3826;
}}

QFrame[class="music-track-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-radius: 10px;
}}

QFrame[class="music-track-card"]:hover {{
    border-color: {accent};
}}

QFrame[class="music-track-card-active"] {{
    background-color: {bg_surface};
    border: 1px solid {accent};
    border-left: 3px solid #a371f7;
    border-radius: 10px;
}}

QPushButton[class="music-play-circle"] {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {accent}, stop:1 #8957e5);
    color: #ffffff;
    border: none;
    border-radius: 18px;
    padding: 0px;
}}

QPushButton[class="music-play-circle"]:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #4a95f0, stop:1 #a371f7);
}}

QPushButton[class="music-icon-btn"] {{
    background-color: {bg_input};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 2px;
}}

QPushButton[class="music-icon-btn"]:hover {{
    background-color: {bg_hover};
    border-color: {accent};
    color: {text};
}}

QPushButton[class="music-icon-btn"]::menu-indicator {{
    image: none;
    width: 0px;
}}

QFrame[class="music-player-deck"] {{
    background-color: {bg_sidebar};
    border: 1px solid {border};
    border-top: 2px solid {accent};
    border-radius: 10px;
}}


QLabel[role="music-track-title"] {{
    font-size: {fs_ui}px;
    font-weight: 700;
    color: {text};
}}

QLabel[class="stage-pill-idle"] {{
    background-color: {bg_input};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 5px;
    padding: 2px 4px;
    font-size: {max(fs_ui - 3, 9)}px;
    font-weight: 600;
}}

QLabel[class="stage-pill-active"] {{
    background-color: #16304d;
    color: #58a6ff;
    border: 1px solid #3584e4;
    border-radius: 5px;
    padding: 2px 4px;
    font-size: {max(fs_ui - 3, 9)}px;
    font-weight: 700;
}}

QLabel[class="stage-pill-done"] {{
    background-color: #163626;
    color: #3fb950;
    border: 1px solid #2ea043;
    border-radius: 5px;
    padding: 2px 4px;
    font-size: {max(fs_ui - 3, 9)}px;
    font-weight: 700;
}}

QLabel[class="stage-pill-err"] {{
    background-color: #3a1f22;
    color: #f85149;
    border: 1px solid #f85149;
    border-radius: 5px;
    padding: 2px 4px;
    font-size: {max(fs_ui - 3, 9)}px;
    font-weight: 700;
}}


/* ---- GÖRSEL STUDIO (PRO CANVAS, STİL ÇİPLERİ, ORAN KARTLARI, GALERİ) ---- */
QFrame[class="photo-drop-zone"] {{
    background-color: {bg_input};
    border: 1.5px dashed {border};
    border-radius: 9px;
}}

QFrame[class="photo-drop-zone"]:hover {{
    border-color: {accent};
    background-color: {bg_hover};
}}

QPushButton[class="photo-style-chip"],
QPushButton[class="photo-ratio-btn"],
QPushButton[class="photo-seg-btn"] {{
    background-color: {bg_input};
    color: {text_muted};
    border: 1px solid {border};
    border-radius: 7px;
    padding: 6px 8px;
    font-size: {max(fs_ui - 1, 11)}px;
    font-weight: 600;
}}

QPushButton[class="photo-style-chip"]:hover,
QPushButton[class="photo-ratio-btn"]:hover,
QPushButton[class="photo-seg-btn"]:hover {{
    background-color: {bg_hover};
    color: {text};
    border-color: {accent};
}}

QPushButton[class="photo-style-chip"]:checked,
QPushButton[class="photo-ratio-btn"]:checked,
QPushButton[class="photo-seg-btn"]:checked {{
    background-color: #16304d;
    color: #58a6ff;
    border: 1.5px solid {accent};
    font-weight: 700;
}}

QPushButton[class="photo-fab-btn"] {{
    background-color: rgba(18, 20, 28, 215);
    color: #e2e8f0;
    border: 1px solid {border};
    border-radius: 18px;
    font-size: 14px;
    padding: 0px;
}}

QPushButton[class="photo-fab-btn"]:hover,
QPushButton[class="photo-fab-btn"]:checked {{
    background-color: {accent};
    color: #ffffff;
    border-color: {accent};
}}

QPushButton[class="photo-import-tile"] {{
    background-color: {bg_input};
    color: {text_muted};
    border: 1.5px dashed {border};
    border-radius: 8px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
}}

QPushButton[class="photo-import-tile"]:hover {{
    border-color: {accent};
    color: {accent};
    background-color: {bg_hover};
}}

QPushButton[class="photo-thumb"],
QPushButton[class="photo-preset-tile"] {{
    background-color: {bg_input};
    border: 1.5px solid {border};
    border-radius: 7px;
    padding: 0px;
}}

QPushButton[class="photo-thumb"]:hover,
QPushButton[class="photo-preset-tile"]:hover {{
    border-color: {accent};
}}

QPushButton[class="photo-thumb-active"] {{
    background-color: {bg_input};
    border: 2px solid {accent};
    border-radius: 7px;
    padding: 0px;
}}


/* ---- OKUNAKLI TEMA UYUMLU TOOLTIP & İNCE MODERN KAYDIRMA ÇUBUKLARI ---- */
QToolTip {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {accent};
    border-radius: 6px;
    padding: 5px 9px;
    font-size: {max(fs_ui - 1, 11)}px;
}}

QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 1px;
}}
QScrollBar::handle:vertical {{
    background: {slider_groove};
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: {accent};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    height: 0px;
    background: transparent;
}}

QScrollBar:horizontal {{
    background: transparent;
    height: 7px;
    margin: 1px 2px;
}}
QScrollBar::handle:horizontal {{
    background: {slider_groove};
    border-radius: 3px;
    min-width: 24px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {accent};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    width: 0px;
    background: transparent;
}}

#TerminalBox {{
    background-color: {terminal_bg};
    color: {terminal_fg};
    font-family: monospace;
    font-size: {fs_term}px;
    border: 1px solid {border};
    border-radius: 6px;
    padding: 8px;
}}

/* ---- DARALTILABİLİR SOL MENÜ (Compact Sidebar) ---- */
#SidebarWidget[compact="true"] {{
    min-width: 64px;
    max-width: 64px;
}}

#SidebarWidget[compact="true"] QPushButton[class="nav-button"] {{
    text-align: center;
    padding: 10px 6px;
    margin: 2px 6px;
}}

/* ---- MODERN SOHBET COMPOSER, KARŞILAMA, ARAÇ KARTI & AKILLI KAYDIRMA ---- */
QFrame[class="composer-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-radius: 12px;
}}

QFrame[class="composer-card"] QTextEdit#ChatInput {{
    background-color: transparent;
    border: none;
    padding: 4px 6px;
}}

QListWidget[class="slash-popup"] {{
    background-color: {bg_surface};
    border: 1px solid {accent};
    border-radius: 8px;
    padding: 4px;
}}

QListWidget[class="slash-popup"]::item {{
    padding: 6px 10px;
    border-radius: 5px;
}}

QListWidget[class="slash-popup"]::item:selected {{
    background-color: {accent};
    color: #ffffff;
}}

QFrame[class="welcome-panel"] {{
    background-color: transparent;
    border: none;
}}

QPushButton[class="welcome-card-btn"] {{
    background-color: {bg_surface};
    color: {text};
    border: 1px solid {border};
    border-radius: 10px;
    padding: 10px 14px;
    text-align: left;
    font-size: {max(fs_ui - 1, 11)}px;
}}

QPushButton[class="welcome-card-btn"]:hover {{
    background-color: {bg_hover};
    border-color: {accent};
}}

QFrame[class="tool-activity-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-left: 3px solid {accent};
    border-radius: 8px;
    margin: 2px 12px;
}}

QPushButton[class="jump-bottom-btn"] {{
    background-color: {accent};
    color: #ffffff;
    border: none;
    border-radius: 14px;
    padding: 5px 14px;
    font-size: {max(fs_ui - 2, 11)}px;
    font-weight: 700;
}}

QPushButton[class="jump-bottom-btn"]:hover {{
    background-color: {accent_hover};
}}

QLabel[class="history-date-header"] {{
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
    color: {text_muted};
    background-color: transparent;
}}

QPushButton[class="badge"] {{
    background-color: {bg_hover};
    color: {accent};
    border: 1px solid {border};
    border-radius: 6px;
    padding: 3px 9px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 600;
}}

QPushButton[class="badge"]:hover {{
    border-color: {accent};
}}

QPushButton[class="badge-live"] {{
    background-color: rgba(63, 185, 80, 0.16);
    color: #3fb950;
    border: 1px solid rgba(63, 185, 80, 0.55);
    border-radius: 6px;
    padding: 3px 9px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
}}

QPushButton[class="badge-live"]:hover {{
    background-color: rgba(63, 185, 80, 0.26);
}}

QLabel[class="badge-warn"] {{
    background-color: rgba(245, 158, 11, 0.18);
    color: #f59e0b;
    border: 1px solid rgba(245, 158, 11, 0.5);
    border-radius: 4px;
    padding: 2px 6px;
    font-size: {max(fs_ui - 2, 10)}px;
    font-weight: 700;
}}

/* ---- KALICI ALT MİNİ MÜZİK ÇALAR & SOHBET İÇİ ÇALMA LİSTESİ ---- */
#PersistentMiniPlayerBar {{
    background-color: {bg_surface};
    border: none;
    border-top: 1px solid {border};
    padding: 0px;
    margin: 0px;
}}

#MiniPlayerQueuePanel {{
    background-color: {bg_sidebar};
    border: none;
    border-bottom: 1px solid {border};
    padding: 0px;
    margin: 0px;
}}

#MiniPlayerQueueList {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 8px;
    padding: 3px;
}}

#MiniPlayerQueueList::item {{
    padding: 5px 8px;
    border-radius: 5px;
}}

#MiniPlayerQueueList::item:selected {{
    background-color: {accent};
    color: #ffffff;
}}

#MiniPlayerArtBadge {{
    background-color: {bg_hover};
    border: 1px solid {border};
    border-radius: 8px;
}}

QLabel[role="mini-player-title"] {{
    font-size: {fs_ui}px;
    font-weight: 700;
    color: {text};
}}

QLabel[role="mini-player-sub"] {{
    font-size: {max(fs_ui - 2, 10)}px;
    color: {text_muted};
}}

QLabel[role="mini-player-time"] {{
    font-family: monospace;
    font-size: {max(fs_ui - 2, 10)}px;
    color: {text_muted};
}}

QPushButton[class="mini-player-play-btn"] {{
    background-color: {accent};
    color: #ffffff;
    border: none;
    border-radius: 14px;
    padding: 0px;
}}

QPushButton[class="mini-player-play-btn"]:hover {{
    background-color: {accent_hover};
}}

QPushButton[class="mini-player-icon-btn"] {{
    background-color: transparent;
    color: {text_muted};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0px;
    font-size: {max(fs_ui - 3, 9)}px;
    font-weight: 700;
}}

QPushButton[class="mini-player-icon-btn"]:hover {{
    background-color: {bg_hover};
    color: {text};
}}

QPushButton[class="mini-player-icon-btn"]:checked {{
    background-color: {bg_hover};
    border-color: {accent};
    color: {accent};
}}

QPushButton[class="track-row-btn"] {{
    background-color: transparent;
    color: {text};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 10px;
    text-align: left;
    font-size: {max(fs_ui - 1, 11)}px;
}}

QPushButton[class="track-row-btn"]:hover {{
    background-color: {bg_hover};
    border-color: {border};
}}

QPushButton[class="track-row-btn-active"] {{
    background-color: {bg_hover};
    color: {accent};
    border: 1px solid {accent};
    border-radius: 6px;
    padding: 5px 10px;
    text-align: left;
    font-size: {max(fs_ui - 1, 11)}px;
    font-weight: 700;
}}

/* ---- ONAYLI AI DOSYA İŞLEM KARTI & BAĞLI DİSK SATIRLARI ---- */
QFrame[class="file-action-card"] {{
    background-color: {bg_surface};
    border: 1px solid {border};
    border-left: 3px solid #f59e0b;
    border-radius: 10px;
    margin: 4px 0px;
}}

QFrame[class="file-action-card-danger"] {{
    background-color: {bg_surface};
    border: 1px solid #f85149;
    border-left: 4px solid #f85149;
    border-radius: 10px;
    margin: 4px 0px;
}}

QPushButton[class="danger-btn"] {{
    background-color: #cf3c36;
    color: #ffffff;
    border: 1px solid #f85149;
    border-radius: 7px;
    padding: 6px 14px;
    font-size: {fs_ui}px;
    font-weight: 700;
}}

QPushButton[class="danger-btn"]:hover {{
    background-color: #e04a44;
}}

QFrame[class="disk-row-card"] {{
    background-color: {bg_input};
    border: 1px solid {border};
    border-radius: 8px;
}}
"""
