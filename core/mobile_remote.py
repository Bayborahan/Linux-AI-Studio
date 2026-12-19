"""
Linux AI Studio — Telefon / Tablet Web Uzaktan Kumandası (/app) & Saf Python QR Kod Üreticisi
Harici pip bağımlılığı olmadan standart ISO/IEC 18004 QR Kod (Version 1-6, ECC Level L) üretir
ve yerel/LAN API Ağ Geçidi üzerinde çalışan mobil uyumlu karanlık temalı sohbet + kütüphane arayüzünü sunar.
"""
import html as _html

# ---------------------------------------------------------------------------
# 1) SAF PYTHON ISO/IEC 18004 QR KOD ÜRETİCİSİ (Byte Modu, ECC Level L, v1..v6)
# ---------------------------------------------------------------------------

# (version, total_codewords, ecc_codewords, alignment_centers)
_QR_SPECS = [
    (1, 26, 7, []),
    (2, 44, 10, [6, 18]),
    (3, 70, 15, [6, 22]),
    (4, 100, 20, [6, 26]),
    (5, 134, 26, [6, 30]),
    (6, 172, 36, [6, 34]),  # 2 blocks of (68 data + 18 ecc) -> wait: v6-L has 2 blocks! Let's keep single-block v1..v5 (up to 106 bytes = plenty for http://192.168.x.x:8080/app!)
]
_QR_SINGLE_BLOCK_SPECS = _QR_SPECS[:5]  # v1..v5: up to 106 UTF-8 bytes, 100% single RS block!

# GF(256) poly 0x11D
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(nsym: int) -> list:
    g = [1]
    for i in range(nsym):
        ng = [0] * (len(g) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(g):
            ng[j] ^= coef
            ng[j + 1] ^= _gf_mul(coef, root)
        g = ng
    return g


def _rs_encode(data: list, nsym: int) -> list:
    gen = _rs_generator_poly(nsym)
    res = list(data) + [0] * nsym
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


def _format_bits(mask_id: int) -> int:
    # ECC Level L = 01
    data = (0b01 << 3) | (mask_id & 0b111)
    d = data << 10
    poly = 0b10100110111
    for shift in range(14, 9, -1):
        if d & (1 << shift):
            d ^= poly << (shift - 10)
    return ((data << 10) | d) ^ 0b101010000010010


def generate_qr_matrix(text: str) -> list:
    """Verilen URL/metin için standart taranabilir QR kod matrisi (NxN list[list[bool]]) döndürür."""
    raw = (text or "http://127.0.0.1:8080/app").encode("utf-8")[:106]
    chosen = None
    for ver, total_cw, ecc_cw, aligns in _QR_SINGLE_BLOCK_SPECS:
        data_cap = total_cw - ecc_cw
        # Mode (4 bits) + Count (8 bits) + payload + terminator <= data_cap * 8
        if 2 + len(raw) <= data_cap:
            chosen = (ver, total_cw, ecc_cw, aligns, data_cap)
            break
    if chosen is None:
        ver, total_cw, ecc_cw, aligns = _QR_SINGLE_BLOCK_SPECS[-1]
        data_cap = total_cw - ecc_cw
        raw = raw[:data_cap - 2]
        chosen = (ver, total_cw, ecc_cw, aligns, data_cap)

    ver, total_cw, ecc_cw, aligns, data_cap = chosen
    size = 17 + 4 * ver

    # Bit akışı: Byte mode (0100) + len (8 bit) + bytes + terminator + pad bytes
    bits = [0, 1, 0, 0]
    for sh in range(7, -1, -1):
        bits.append((len(raw) >> sh) & 1)
    for b in raw:
        for sh in range(7, -1, -1):
            bits.append((b >> sh) & 1)
    rem_bits = data_cap * 8 - len(bits)
    bits.extend([0] * min(4, rem_bits))
    while len(bits) % 8 != 0:
        bits.append(0)
    data_cw = []
    for i in range(0, len(bits), 8):
        v = 0
        for j in range(8):
            v = (v << 1) | bits[i + j]
        data_cw.append(v)
    pad_seq = (0xEC, 0x11)
    pi = 0
    while len(data_cw) < data_cap:
        data_cw.append(pad_seq[pi % 2])
        pi += 1

    ecc = _rs_encode(data_cw, ecc_cw)
    all_cw = data_cw + ecc
    bit_stream = []
    for cw in all_cw:
        for sh in range(7, -1, -1):
            bit_stream.append((cw >> sh) & 1)

    grid = [[None] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, val: bool):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            reserved[r][c] = True

    # 3 Finder pattern + separator
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if 0 <= dr <= 6 and 0 <= dc <= 6:
                    on = (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                else:
                    on = False
                _set_func(r, c, on)

    # Alignment patterns
    for ar in aligns:
        for ac in aligns:
            if reserved[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    on = (max(abs(dr), abs(dc)) in (0, 2))
                    _set_func(ar + dr, ac + dc, on)

    # Timing patterns
    for i in range(8, size - 8):
        if not reserved[6][i]:
            _set_func(6, i, (i % 2 == 0))
        if not reserved[i][6]:
            _set_func(i, 6, (i % 2 == 0))

    # Dark module & format info reservations
    _set_func(size - 8, 8, True)
    for i in range(9):
        if not reserved[8][i]:
            reserved[8][i] = True
        if not reserved[i][8]:
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # Veri yerleştirme (zig-zag) + Mask 0 ((r + c) % 2 == 0)
    mask_id = 0
    b_idx = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if reserved[r][c]:
                    continue
                bit = bit_stream[b_idx] if b_idx < len(bit_stream) else 0
                b_idx += 1
                if (r + c) % 2 == 0:
                    bit ^= 1
                grid[r][c] = bool(bit)
        col -= 2
        up = not up

    # Format bits yerleştirme
    fb = _format_bits(mask_id)
    fmt_coords_1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    fmt_coords_2 = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for i in range(15):
        bit = bool((fb >> (14 - i)) & 1)
        r1, c1 = fmt_coords_1[i]
        r2, c2 = fmt_coords_2[i]
        grid[r1][c1] = bit
        grid[r2][c2] = bit

    return [[bool(cell) for cell in row] for row in grid]


def generate_qr_svg(text: str, module_px: int = 5, border: int = 3) -> str:
    """Saf SVG QR kod dizesi üretir (QPixmap.loadFromData ile doğrudan çizilir)."""
    mat = generate_qr_matrix(text)
    n = len(mat)
    full = (n + 2 * border) * module_px
    rects = []
    for r, row in enumerate(mat):
        for c, on in enumerate(row):
            if on:
                x = (c + border) * module_px
                y = (r + border) * module_px
                rects.append(f'<rect x="{x}" y="{y}" width="{module_px}" height="{module_px}"/>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {full} {full}" width="{full}" height="{full}">'
        f'<rect width="{full}" height="{full}" fill="#ffffff" rx="8"/>'
        f'<g fill="#0b1220">{"".join(rects)}</g></svg>'
    )


# ---------------------------------------------------------------------------
# 2) MOBİL / TABLET UYUMLU KARANLIK TEMALI WEB UZAKTAN KUMANDA (/app)
# ---------------------------------------------------------------------------

def render_mobile_remote_html(model_name: str = "", requires_key: bool = False, lang: str = None) -> str:
    if lang is None:
        try:
            from core.i18n import i18n
            lang = i18n.current_lang or "tr"
        except Exception:
            lang = "tr"
    is_en = str(lang).lower().startswith("en")
    t = (lambda tr_s, en_s: en_s if is_en else tr_s)
    m_safe = _html.escape(model_name or t("Model Yüklenmedi", "No Model Loaded"))
    key_vis = "flex" if requires_key else "none"
    html_lang = "en" if is_en else "tr"
    page_title = t("Linux AI Studio — Mobil Uzaktan Kumanda", "Linux AI Studio — Mobile Web Remote")
    tab_chat = t("💬 Yerel Sohbet", "💬 Local Chat")
    tab_lib = t("📚 Kütüphane Ara", "📚 Search Library")
    ph_key = t("API Anahtarı (Bearer)...", "API Key (Bearer)...")
    welcome = t(
        "Merhaba! Evdeki Linux AI Studio GPU sunucuna bağlandın. Doğrudan mesaj yazıp sohbet edebilirsin.",
        "Hello! You are connected to your local Linux AI Studio GPU server. Type a message below to start chatting.",
    )
    ph_lib = t("Kitap, şarkı, film, dizi, belge ara...", "Search books, music, movies, series, docs...")
    btn_search = t("Ara", "Search")
    ph_msg = t("Mesaj yaz...", "Type a message...")
    btn_send = t("Gönder", "Send")
    js_err_http = t("Hata: HTTP ", "Error: HTTP ")
    js_err_conn = t("Bağlantı hatası: ", "Connection error: ")
    js_searching = t("Aranıyor...", "Searching...")
    js_err_pref = t("Hata: ", "Error: ")
    js_no_res = t("Sonuç bulunamadı.", "No results found.")
    return f"""<!DOCTYPE html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no"/>
<title>{page_title}</title>
<style>
  :root {{ --bg:#0d1117; --card:#161b22; --bdr:#30363d; --acc:#38bdf8; --txt:#e6edf3; --mut:#8b949e; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:system-ui,-apple-system,sans-serif; background:var(--bg); color:var(--txt); display:flex; flex-direction:column; height:100dvh; }}
  header {{ padding:12px 14px; background:var(--card); border-bottom:1px solid var(--bdr); display:flex; align-items:center; justify-content:space-between; gap:8px; }}
  .brand {{ font-weight:700; font-size:15px; display:flex; align-items:center; gap:8px; }}
  .badge {{ font-size:11px; padding:3px 8px; border-radius:999px; background:rgba(56,189,248,.16); color:var(--acc); max-width:48vw; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }}
  .tabs {{ display:flex; background:var(--card); border-bottom:1px solid var(--bdr); }}
  .tab {{ flex:1; padding:10px; text-align:center; font-size:13px; color:var(--mut); border:none; background:none; cursor:pointer; border-bottom:2px solid transparent; }}
  .tab.active {{ color:var(--acc); border-bottom-color:var(--acc); font-weight:600; }}
  #keyBar {{ display:{key_vis}; padding:8px 12px; gap:6px; background:#1c2128; border-bottom:1px solid var(--bdr); }}
  #keyBar input {{ flex:1; padding:8px; border-radius:8px; border:1px solid var(--bdr); background:var(--bg); color:var(--txt); }}
  main {{ flex:1; overflow-y:auto; padding:12px; display:flex; flex-direction:column; gap:10px; }}
  .msg {{ max-width:90%; padding:10px 13px; border-radius:14px; line-height:1.45; font-size:14px; white-space:pre-wrap; word-break:break-word; }}
  .msg.user {{ align-self:flex-end; background:#1d4ed8; color:#fff; border-bottom-right-radius:4px; }}
  .msg.ai {{ align-self:flex-start; background:var(--card); border:1px solid var(--bdr); border-bottom-left-radius:4px; }}
  .composer {{ padding:10px; background:var(--card); border-top:1px solid var(--bdr); display:flex; gap:8px; }}
  .composer textarea {{ flex:1; resize:none; height:44px; padding:10px 12px; border-radius:12px; border:1px solid var(--bdr); background:var(--bg); color:var(--txt); font-size:14px; font-family:inherit; }}
  .btn {{ padding:0 16px; border-radius:12px; border:none; background:var(--acc); color:#04111d; font-weight:700; cursor:pointer; }}
  .lib-item {{ background:var(--card); border:1px solid var(--bdr); border-radius:10px; padding:10px; }}
  .lib-meta {{ color:var(--mut); font-size:12px; margin-top:4px; }}
</style>
</head>
<body>
<header>
  <div class="brand">🐧 Linux AI Studio</div>
  <div class="badge" id="mdlBadge">{m_safe}</div>
</header>
<div class="tabs">
  <button class="tab active" onclick="switchTab('chat', this)">{tab_chat}</button>
  <button class="tab" onclick="switchTab('lib', this)">{tab_lib}</button>
</div>
<div id="keyBar">
  <input id="apiKeyInput" type="password" placeholder="{ph_key}" onchange="localStorage.setItem('las_key', this.value)"/>
</div>
<main id="chatPane">
  <div class="msg ai">{welcome}</div>
</main>
<main id="libPane" style="display:none;">
  <div style="display:flex;gap:8px;">
    <input id="libQ" style="flex:1;padding:10px;border-radius:10px;border:1px solid var(--bdr);background:var(--card);color:var(--txt);" placeholder="{ph_lib}"/>
    <button class="btn" onclick="searchLib()">{btn_search}</button>
  </div>
  <div id="libRes" style="display:flex;flex-direction:column;gap:8px;"></div>
</main>
<div class="composer" id="composerBar">
  <textarea id="promptBox" placeholder="{ph_msg}" onkeydown="if(event.key==='Enter'&&!event.shiftKey){{event.preventDefault();sendMsg();}}"></textarea>
  <button class="btn" id="sendBtn" onclick="sendMsg()">{btn_send}</button>
</div>
<script>
const historyMsgs = [];
const keyEl = document.getElementById('apiKeyInput');
if (localStorage.getItem('las_key')) keyEl.value = localStorage.getItem('las_key');
function authHeaders() {{
  const h = {{'Content-Type':'application/json'}};
  if (keyEl && keyEl.value.trim()) h['Authorization'] = 'Bearer ' + keyEl.value.trim();
  return h;
}}
function switchTab(name, btn) {{
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  btn.classList.add('active');
  document.getElementById('chatPane').style.display = name==='chat' ? 'flex' : 'none';
  document.getElementById('composerBar').style.display = name==='chat' ? 'flex' : 'none';
  document.getElementById('libPane').style.display = name==='lib' ? 'flex' : 'none';
}}
function addBubble(cls, text) {{
  const d = document.createElement('div');
  d.className = 'msg ' + cls;
  d.textContent = text;
  const p = document.getElementById('chatPane');
  p.appendChild(d);
  p.scrollTop = p.scrollHeight;
  return d;
}}
async function sendMsg() {{
  const box = document.getElementById('promptBox');
  const txt = box.value.trim();
  if (!txt) return;
  box.value = '';
  addBubble('user', txt);
  historyMsgs.push({{role:'user', content:txt}});
  const aiDiv = addBubble('ai', '...');
  try {{
    const r = await fetch('/v1/chat/completions', {{
      method:'POST',
      headers:authHeaders(),
      body:JSON.stringify({{model:'local', messages:historyMsgs, stream:true}})
    }});
    if (!r.ok) {{ aiDiv.textContent = '{js_err_http}' + r.status; return; }}
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let acc = '', buf = '';
    while (true) {{
      const {{done, value}} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {{stream:true}});
      const lines = buf.split('\\n');
      buf = lines.pop();
      for (const ln of lines) {{
        if (!ln.startsWith('data:')) continue;
        const ds = ln.slice(5).trim();
        if (ds === '[DONE]') break;
        try {{
          const obj = JSON.parse(ds);
          const tok = obj.choices?.[0]?.delta?.content || '';
          if (tok) {{ acc += tok; aiDiv.textContent = acc; document.getElementById('chatPane').scrollTop = 999999; }}
        }} catch(e) {{}}
      }}
    }}
    historyMsgs.push({{role:'assistant', content:acc}});
  }} catch(e) {{
    aiDiv.textContent = '{js_err_conn}' + e;
  }}
}}
function setLibStatus(box, msg) {{
  box.textContent = '';
  const m = document.createElement('div');
  m.className = 'lib-meta';
  m.textContent = msg;
  box.appendChild(m);
}}
async function searchLib() {{
  const q = document.getElementById('libQ').value.trim();
  const box = document.getElementById('libRes');
  setLibStatus(box, '{js_searching}');
  try {{
    const r = await fetch('/api/remote/library?q=' + encodeURIComponent(q), {{headers:authHeaders()}});
    const d = await r.json();
    if (!r.ok) {{ setLibStatus(box, '{js_err_pref}' + (d.error?.message || r.status)); return; }}
    box.textContent = '';
    (d.items || []).forEach(it => {{
      const el = document.createElement('div');
      el.className = 'lib-item';
      const titleEl = document.createElement('b');
      titleEl.textContent = '[' + (it.category||'').toUpperCase() + '] ' + (it.title||it.name||'');
      const metaEl = document.createElement('div');
      metaEl.className = 'lib-meta';
      metaEl.textContent = it.path || '';
      el.appendChild(titleEl);
      el.appendChild(metaEl);
      box.appendChild(el);
    }});
    if (!(d.items || []).length) setLibStatus(box, '{js_no_res}');
  }} catch(e) {{ setLibStatus(box, '{js_err_pref}' + e); }}
}}
</script>
</body>
</html>"""
