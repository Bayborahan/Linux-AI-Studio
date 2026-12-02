"""
Linux AI Studio — Çevrimdışı Sohbet Önizleme Derleyicileri (Saf Python)
- Mermaid (flowchart / graph / sequenceDiagram) -> Yerel SVG
- CSV / TSV / JSON Dizi -> Yapısal Tablo
- Unified Diff / Patch -> Renkli Satır & İstatistik Ayrıştırıcı
- LaTeX Matematik -> Yüksek DPI PNG (matplotlib varsa) veya Unicode Biçimlendirici
"""
import io
import re
import csv
import html
import json
from collections import deque


def _xml_esc(text: str) -> str:
    return html.escape(str(text or ""), quote=True)


def _wrap_svg_lines(text: str, max_chars: int = 20) -> list:
    words = str(text or "").strip().split()
    if not words:
        return [""]
    lines = []
    cur = words[0]
    for w in words[1:]:
        if len(cur) + 1 + len(w) <= max_chars:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines[:3]


def _parse_mermaid_node_token(tok: str) -> tuple:
    """Düğüm tanımından (node_id, label, shape) çıkarır."""
    s = (tok or "").strip()
    if not s:
        return "", "", "rect"
    patterns = [
        (r"^([A-Za-z0-9_\-]+)\s*\(\((.+)\)\)$", "circle"),
        (r"^([A-Za-z0-9_\-]+)\s*\(\[(.+)\]\)$", "stadium"),
        (r"^([A-Za-z0-9_\-]+)\s*\{(.+)\}$", "diamond"),
        (r"^([A-Za-z0-9_\-]+)\s*\((.+)\)$", "round"),
        (r"^([A-Za-z0-9_\-]+)\s*\[(.+)\]$", "rect"),
    ]
    for pat, shape in patterns:
        m = re.match(pat, s)
        if m:
            nid = m.group(1).strip()
            lbl = m.group(2).strip().strip('"').strip("'")
            return nid, lbl or nid, shape
    m_id = re.match(r"^([A-Za-z0-9_\-]+)$", s)
    if m_id:
        nid = m_id.group(1)
        return nid, nid, "rect"
    clean_id = re.sub(r"[^A-Za-z0-9_\-]", "_", s)[:24] or "node"
    return clean_id, s.strip('"').strip("'"), "rect"


def _render_sequence_svg(lines: list) -> str:
    participants = []
    part_labels = {}
    messages = []

    def _ensure_part(pid: str, lbl: str = ""):
        if pid not in participants:
            participants.append(pid)
        if lbl:
            part_labels[pid] = lbl
        elif pid not in part_labels:
            part_labels[pid] = pid

    for raw in lines[1:]:
        s = raw.strip()
        if not s or s.startswith("%%"):
            continue
        m_p = re.match(r"^(?:participant|actor)\s+([A-Za-z0-9_\-]+)(?:\s+as\s+(.+))?$", s, re.IGNORECASE)
        if m_p:
            _ensure_part(m_p.group(1), (m_p.group(2) or "").strip())
            continue
        m_msg = re.match(r"^([A-Za-z0-9_\-]+)\s*(-->>|->>|-->|->)\s*([A-Za-z0-9_\-]+)\s*:\s*(.*)$", s)
        if m_msg:
            src, arrow, dst, txt = m_msg.group(1), m_msg.group(2), m_msg.group(3), m_msg.group(4).strip()
            _ensure_part(src)
            _ensure_part(dst)
            messages.append((src, dst, txt, arrow.startswith("--")))

    if not participants:
        return ""

    col_w = 155
    pad_x = 36
    top_y = 26
    box_w = 122
    box_h = 34
    step_y = 48
    width = max(420, pad_x * 2 + len(participants) * col_w)
    body_h = max(1, len(messages)) * step_y + 36
    bot_y = top_y + box_h + body_h
    height = bot_y + box_h + 24

    cx_map = {pid: pad_x + i * col_w + col_w // 2 for i, pid in enumerate(participants)}

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
        '<defs><marker id="seq-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8"/></marker></defs>',
        f'<rect width="{width}" height="{height}" rx="10" fill="#0f172a"/>',
    ]

    for pid in participants:
        cx = cx_map[pid]
        lbl = _xml_esc(part_labels.get(pid, pid)[:18])
        parts.append(f'<line x1="{cx}" y1="{top_y + box_h}" x2="{cx}" y2="{bot_y}" stroke="#334155" stroke-width="1.5" stroke-dasharray="5,4"/>')
        for y in (top_y, bot_y):
            parts.append(f'<rect x="{cx - box_w // 2}" y="{y}" width="{box_w}" height="{box_h}" rx="7" fill="#1e293b" stroke="#38bdf8" stroke-width="1.5"/>')
            parts.append(f'<text x="{cx}" y="{y + 21}" text-anchor="middle" fill="#f1f5f9" font-family="sans-serif" font-size="12" font-weight="600">{lbl}</text>')

    for idx, (src, dst, txt, is_dashed) in enumerate(messages):
        y = top_y + box_h + 30 + idx * step_y
        x1, x2 = cx_map[src], cx_map[dst]
        dash = ' stroke-dasharray="6,4"' if is_dashed else ""
        if x1 == x2:
            parts.append(f'<path d="M {x1} {y - 8} C {x1 + 48} {y - 8}, {x1 + 48} {y + 12}, {x1 + 4} {y + 12}" fill="none" stroke="#38bdf8" stroke-width="1.6"{dash} marker-end="url(#seq-arrow)"/>')
            mx = x1 + 52
            anchor = "start"
        else:
            parts.append(f'<line x1="{x1}" y1="{y}" x2="{x2}" y2="{y}" stroke="#38bdf8" stroke-width="1.6"{dash} marker-end="url(#seq-arrow)"/>')
            mx = (x1 + x2) // 2
            anchor = "middle"
        if txt:
            parts.append(f'<text x="{mx}" y="{y - 7}" text-anchor="{anchor}" fill="#cbd5e1" font-family="sans-serif" font-size="11">{_xml_esc(txt[:36])}</text>')

    parts.append("</svg>")
    return "\n".join(parts)


def render_mermaid_to_svg(mermaid_code: str) -> str:
    """
    Mermaid (flowchart / graph / sequenceDiagram) kodunu tamamen çevrimdışı saf SVG'ye dönüştürür.
    Desteklenmeyen veya boş girişlerde boş dize döndürür.
    """
    raw = (mermaid_code or "").strip()
    if not raw:
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("%%")]
    if not lines:
        return ""

    first = lines[0]
    if first.lower().startswith("sequencediagram"):
        return _render_sequence_svg(lines)

    m_hdr = re.match(r"^(?:flowchart|graph)\s+(TD|TB|BT|LR|RL)\b", first, re.IGNORECASE)
    direction = m_hdr.group(1).upper() if m_hdr else "TD"
    is_horiz = direction in ("LR", "RL")
    start_idx = 1 if m_hdr else 0

    nodes = {}      # nid -> {"label": str, "shape": str}
    node_order = []
    edges = []      # (src, dst, label, dashed)

    def _reg_node(nid: str, lbl: str, shape: str):
        if not nid:
            return
        if nid not in nodes:
            nodes[nid] = {"label": lbl, "shape": shape}
            node_order.append(nid)
        else:
            if lbl != nid and nodes[nid]["label"] == nid:
                nodes[nid]["label"] = lbl
            if shape != "rect" and nodes[nid]["shape"] == "rect":
                nodes[nid]["shape"] = shape

    edge_re = re.compile(
        r"^(.+?)\s*(?:(-->|-.->|==>|---)\s*(?:\|([^|]+)\|)?|--\s+(.+?)\s+-->)\s*(.+)$"
    )

    for ln in lines[start_idx:]:
        low = ln.lower()
        if low.startswith(("subgraph ", "end", "classdef ", "class ", "style ", "linkstyle ", "click ")):
            continue
        for sub_stmt in [s.strip() for s in ln.split(";") if s.strip()]:
            m_e = edge_re.match(sub_stmt)
            if m_e:
                left_tok = m_e.group(1).strip()
                arrow_tok = m_e.group(2) or "-->"
                lbl_pipe = (m_e.group(3) or m_e.group(4) or "").strip()
                right_tok = m_e.group(5).strip()
                s_id, s_lbl, s_sh = _parse_mermaid_node_token(left_tok)
                d_id, d_lbl, d_sh = _parse_mermaid_node_token(right_tok)
                _reg_node(s_id, s_lbl, s_sh)
                _reg_node(d_id, d_lbl, d_sh)
                if s_id and d_id:
                    edges.append((s_id, d_id, lbl_pipe, arrow_tok == "-.->"))
            else:
                nid, nlbl, nsh = _parse_mermaid_node_token(sub_stmt)
                if nid and nlbl != sub_stmt:
                    _reg_node(nid, nlbl, nsh)

    if not nodes:
        return ""

    # Katmanlı (BFS) yerleşim hesabı
    indeg = {n: 0 for n in node_order}
    adj = {n: [] for n in node_order}
    for s, d, _, _ in edges:
        if s in adj and d in indeg:
            adj[s].append(d)
            indeg[d] += 1

    levels = {}
    q = deque([n for n in node_order if indeg[n] == 0] or [node_order[0]])
    for n in q:
        levels[n] = 0
    while q:
        u = q.popleft()
        for v in adj.get(u, []):
            cand_lvl = levels[u] + 1
            if v not in levels:
                levels[v] = cand_lvl
                q.append(v)
            elif cand_lvl > levels[v] and cand_lvl < len(node_order):
                levels[v] = cand_lvl
    for n in node_order:
        levels.setdefault(n, 0)

    by_level = {}
    for n in node_order:
        by_level.setdefault(levels[n], []).append(n)
    max_lvl = max(by_level.keys()) if by_level else 0
    if direction in ("RL", "BT"):
        by_level = {max_lvl - k: v for k, v in by_level.items()}

    node_w, node_h = 156, 52
    gap_x = 54 if is_horiz else 36
    gap_y = 34 if is_horiz else 58
    pad = 30

    pos = {}
    max_per_lvl = max((len(v) for v in by_level.values()), default=1)
    if is_horiz:
        width = pad * 2 + (max_lvl + 1) * node_w + max_lvl * gap_x
        height = pad * 2 + max_per_lvl * node_h + max(0, max_per_lvl - 1) * gap_y
        for lvl, grp in sorted(by_level.items()):
            col_h = len(grp) * node_h + max(0, len(grp) - 1) * gap_y
            y0 = (height - col_h) / 2.0
            x = pad + lvl * (node_w + gap_x)
            for idx, nid in enumerate(grp):
                pos[nid] = (x + node_w / 2.0, y0 + idx * (node_h + gap_y) + node_h / 2.0)
    else:
        width = pad * 2 + max_per_lvl * node_w + max(0, max_per_lvl - 1) * gap_x
        height = pad * 2 + (max_lvl + 1) * node_h + max_lvl * gap_y
        for lvl, grp in sorted(by_level.items()):
            row_w = len(grp) * node_w + max(0, len(grp) - 1) * gap_x
            x0 = (width - row_w) / 2.0
            y = pad + lvl * (node_h + gap_y)
            for idx, nid in enumerate(grp):
                pos[nid] = (x0 + idx * (node_w + gap_x) + node_w / 2.0, y + node_h / 2.0)

    width = int(max(360, width))
    height = int(max(180, height))

    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">',
        '<defs><marker id="mmd-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
        '<path d="M 0 1 L 10 5 L 0 9 z" fill="#60a5fa"/></marker></defs>',
        f'<rect width="{width}" height="{height}" rx="10" fill="#0f172a"/>',
    ]

    # Önce kenarlar
    for s, d, elbl, dashed in edges:
        if s not in pos or d not in pos:
            continue
        x1, y1 = pos[s]
        x2, y2 = pos[d]
        if is_horiz:
            sx = x1 + (node_w / 2.0 if x2 >= x1 else -node_w / 2.0)
            sy = y1
            dx = x2 - (node_w / 2.0 if x2 >= x1 else -node_w / 2.0)
            dy = y2
            cx1, cy1 = (sx + dx) / 2.0, sy
            cx2, cy2 = (sx + dx) / 2.0, dy
        else:
            sx = x1
            sy = y1 + (node_h / 2.0 if y2 >= y1 else -node_h / 2.0)
            dx = x2
            dy = y2 - (node_h / 2.0 if y2 >= y1 else -node_h / 2.0)
            cx1, cy1 = sx, (sy + dy) / 2.0
            cx2, cy2 = dx, (sy + dy) / 2.0
        dash_attr = ' stroke-dasharray="6,4"' if dashed else ""
        svg.append(
            f'<path d="M {sx:.1f} {sy:.1f} C {cx1:.1f} {cy1:.1f}, {cx2:.1f} {cy2:.1f}, {dx:.1f} {dy:.1f}" '
            f'fill="none" stroke="#60a5fa" stroke-width="1.8"{dash_attr} marker-end="url(#mmd-arrow)"/>'
        )
        if elbl:
            mx, my = (sx + dx) / 2.0, (sy + dy) / 2.0
            lw = min(130, max(32, len(elbl) * 7 + 12))
            svg.append(f'<rect x="{mx - lw / 2:.1f}" y="{my - 10:.1f}" width="{lw:.1f}" height="18" rx="5" fill="#1e293b" stroke="#475569" stroke-width="1"/>')
            svg.append(f'<text x="{mx:.1f}" y="{my + 3:.1f}" text-anchor="middle" fill="#e2e8f0" font-family="sans-serif" font-size="10">{_xml_esc(elbl[:20])}</text>')

    # Sonra düğümler
    for nid in node_order:
        cx, cy = pos[nid]
        info = nodes[nid]
        sh = info["shape"]
        x, y = cx - node_w / 2.0, cy - node_h / 2.0
        if sh == "diamond":
            pts = f"{cx:.1f},{y - 4:.1f} {x + node_w + 4:.1f},{cy:.1f} {cx:.1f},{y + node_h + 4:.1f} {x - 4:.1f},{cy:.1f}"
            svg.append(f'<polygon points="{pts}" fill="#1e293b" stroke="#f59e0b" stroke-width="1.8"/>')
        elif sh == "circle":
            r = node_h / 2.0 + 4
            svg.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="#1e293b" stroke="#a78bfa" stroke-width="1.8"/>')
        elif sh == "stadium":
            svg.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{node_w}" height="{node_h}" rx="{node_h / 2.0:.1f}" fill="#1e293b" stroke="#34d399" stroke-width="1.8"/>')
        elif sh == "round":
            svg.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{node_w}" height="{node_h}" rx="12" fill="#1e293b" stroke="#38bdf8" stroke-width="1.8"/>')
        else:
            svg.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{node_w}" height="{node_h}" rx="6" fill="#1e293b" stroke="#818cf8" stroke-width="1.8"/>')

        wlines = _wrap_svg_lines(info["label"], max_chars=18)
        line_h = 14
        start_ty = cy - ((len(wlines) - 1) * line_h) / 2.0 + 4
        for li, ltxt in enumerate(wlines):
            svg.append(
                f'<text x="{cx:.1f}" y="{start_ty + li * line_h:.1f}" text-anchor="middle" '
                f'fill="#f8fafc" font-family="sans-serif" font-size="12" font-weight="600">{_xml_esc(ltxt)}</text>'
            )

    svg.append("</svg>")
    return "\n".join(svg)


def parse_tabular_data(lang: str, code: str) -> tuple:
    """
    CSV / TSV veya nesne dizisi JSON kodunu (headers: list[str], rows: list[list[str]]) biçimine çevirir.
    Geçerli bir tablo değilse ([], []) döndürür.
    """
    raw = (code or "").strip()
    if not raw:
        return [], []
    lk = (lang or "").strip().lower()

    if lk in ("csv", "tsv"):
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        if len(lines) < 2:
            return [], []
        delim = "\t" if lk == "tsv" else (";" if (lines[0].count(";") > lines[0].count(",") and lines[0].count(";") >= 1) else ",")
        try:
            reader = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
        except Exception:
            return [], []
        if len(reader) < 2 or len(reader[0]) < 2:
            return [], []
        headers = [h.strip() for h in reader[0]]
        n_cols = len(headers)
        rows = []
        for r in reader[1:]:
            if not any(c.strip() for c in r):
                continue
            padded = [c.strip() for c in r[:n_cols]] + [""] * max(0, n_cols - len(r))
            rows.append(padded)
        return (headers, rows) if rows else ([], [])

    if lk == "json":
        try:
            obj = json.loads(raw)
        except Exception:
            return [], []
        if isinstance(obj, list) and len(obj) >= 2 and all(isinstance(x, dict) for x in obj):
            headers = []
            for d in obj:
                for k in d.keys():
                    sk = str(k)
                    if sk not in headers:
                        headers.append(sk)
            if len(headers) < 2 or len(headers) > 20:
                return [], []
            rows = []
            for d in obj:
                row = []
                for h in headers:
                    v = d.get(h, "")
                    if isinstance(v, (dict, list)):
                        row.append(json.dumps(v, ensure_ascii=False))
                    else:
                        row.append("" if v is None else str(v))
                rows.append(row)
            return headers, rows
    return [], []


def parse_unified_diff(code: str) -> dict:
    """Unified diff / patch bloğunu satır tipleri ve + / - istatistikleriyle ayrıştırır."""
    lines_out = []
    files = []
    added = 0
    removed = 0
    for ln in (code or "").splitlines():
        if ln.startswith(("diff --git ", "+++ ", "--- ")):
            lines_out.append(("hdr", ln))
            if ln.startswith("+++ "):
                fn = ln[4:].strip().lstrip("b/")
                if fn and fn != "/dev/null" and fn not in files:
                    files.append(fn)
        elif ln.startswith("@@"):
            lines_out.append(("hunk", ln))
        elif ln.startswith("+"):
            added += 1
            lines_out.append(("add", ln))
        elif ln.startswith("-"):
            removed += 1
            lines_out.append(("del", ln))
        else:
            lines_out.append(("ctx", ln))
    return {"added": added, "removed": removed, "files": files, "lines": lines_out}


_LATEX_SYMBOLS = {
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ", r"\epsilon": "ε",
    r"\zeta": "ζ", r"\eta": "η", r"\theta": "θ", r"\lambda": "λ", r"\mu": "μ",
    r"\nu": "ν", r"\xi": "ξ", r"\pi": "π", r"\rho": "ρ", r"\sigma": "σ",
    r"\tau": "τ", r"\phi": "φ", r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    r"\Gamma": "Γ", r"\Delta": "Δ", r"\Theta": "Θ", r"\Lambda": "Λ", r"\Pi": "Π",
    r"\Sigma": "Σ", r"\Phi": "Φ", r"\Psi": "Ψ", r"\Omega": "Ω",
    r"\infty": "∞", r"\pm": "±", r"\mp": "∓", r"\times": "×", r"\cdot": "·",
    r"\div": "÷", r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\equiv": "≡", r"\sim": "∼",
    r"\sum": "∑", r"\prod": "∏", r"\int": "∫", r"\partial": "∂", r"\nabla": "∇",
    r"\forall": "∀", r"\exists": "∃", r"\in": "∈", r"\notin": "∉", r"\subset": "⊂",
    r"\cup": "∪", r"\cap": "∩", r"\rightarrow": "→", r"\to": "→", r"\leftarrow": "←",
    r"\Rightarrow": "⇒", r"\Leftrightarrow": "⇔", r"\degree": "°",
}
_SUP_MAP = str.maketrans("0123456789+-=()nijk", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱʲᵏ")
_SUB_MAP = str.maketrans("0123456789+-=()aeoxhklmnpstij", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼ")


def pretty_format_latex(expr: str) -> str:
    """Matplotlib yoksa bile LaTeX ifadelerini okunaklı Unicode matematik biçimine çevirir."""
    s = (expr or "").strip()
    if s.startswith("$$") and s.endswith("$$"):
        s = s[2:-2].strip()
    s = re.sub(r"\\left|\\right", "", s)
    # \frac{a}{b} -> (a) / (b)
    for _ in range(4):
        ns = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1) / (\2)", s)
        if ns == s:
            break
        s = ns
    s = re.sub(r"\\sqrt\{([^{}]+)\}", r"√(\1)", s)
    for k, v in sorted(_LATEX_SYMBOLS.items(), key=lambda x: len(x[0]), reverse=True):
        s = re.sub(re.escape(k) + r"(?![A-Za-z])", v, s)
    s = re.sub(r"\^\{([0-9+\-=()nijk]+)\}", lambda m: m.group(1).translate(_SUP_MAP), s)
    s = re.sub(r"\^([0-9n])", lambda m: m.group(1).translate(_SUP_MAP), s)
    s = re.sub(r"_\{([0-9+\-=()aeoxhklmnpstij]+)\}", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = re.sub(r"_([0-9ijkmn])", lambda m: m.group(1).translate(_SUB_MAP), s)
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit)\{([^{}]+)\}", r"\1", s)
    s = s.replace(r"\,", " ").replace(r"\;", " ").replace(r"\quad", "  ")
    return re.sub(r"\s{2,}", " ", s).strip()


def render_latex_png_bytes(expr: str) -> bytes:
    """Sistemde matplotlib kuruluysa LaTeX ifadesini yüksek DPI koyu temalı PNG olarak üretir; yoksa b'' döndürür."""
    clean = (expr or "").strip()
    if clean.startswith("$$") and clean.endswith("$$"):
        clean = clean[2:-2].strip()
    if not clean:
        return b""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig = plt.figure(figsize=(6.0, 0.9), dpi=170)
        fig.patch.set_facecolor("#0f172a")
        fig.text(0.5, 0.5, f"${clean}$", color="#f8fafc", fontsize=15, ha="center", va="center")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.18, facecolor=fig.get_facecolor())
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return b""
