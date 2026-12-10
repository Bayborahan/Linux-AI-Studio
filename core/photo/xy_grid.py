"""
Linux AI Studio — Görsel Studio X/Y Karşılaştırma Izgarası (Comparison Grid)
Aynı prompt ve aynı seed ile iki eksen (örn. CFG x Steps, Model x Sampler,
LoRA ağırlığı x CFG) boyunca görsel üretir ve Pillow ile etiketli tek bir
yüksek kaliteli PNG karşılaştırma tablosuna birleştirir.
"""
import os
import random
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont
from PyQt6.QtCore import QThread, pyqtSignal

from core.photo.library import get_photo_output_dir


SUPPORTED_XY_AXES = {
    "cfg_scale": "CFG Scale",
    "steps": "Adım Sayısı (Steps)",
    "sampler": "Sampler",
    "model_path": "Model",
    "lora_weight": "LoRA Ağırlığı",
    "strength": "Güç (Strength)",
    "seed": "Seed",
    "none": "Yok (Tek Eksen)",
}


def parse_axis_values(axis_key: str, raw_text: str) -> List:
    """Virgülle ayrılmış eksen değerlerini uygun tipe dönüştürür."""
    parts = [p.strip() for p in (raw_text or "").split(",") if p.strip()]
    if axis_key == "none" or not parts:
        return [None]
    out = []
    for p in parts:
        if axis_key in ("steps", "seed"):
            try:
                out.append(int(float(p)))
            except ValueError:
                continue
        elif axis_key in ("cfg_scale", "lora_weight", "strength"):
            try:
                out.append(round(float(p), 3))
            except ValueError:
                continue
        else:
            out.append(p)
    return out or [None]


def format_axis_label(axis_key: str, val) -> str:
    if axis_key == "none" or val is None:
        return "Base"
    if axis_key == "model_path":
        return os.path.basename(str(val))[:28]
    return f"{axis_key}={val}"


def build_xy_jobs(
    base_params: Dict,
    x_axis: str,
    x_values: List,
    y_axis: str = "none",
    y_values: Optional[List] = None,
) -> Tuple[List[Dict], List[str], List[str]]:
    """
    Aynı seed garantisi ile (row, col) kombinasyonlarını üretir.
    Döner: (jobs_list, x_labels, y_labels)
    """
    xv = x_values if x_values else [None]
    yv = y_values if (y_axis != "none" and y_values) else [None]

    fixed_seed = int(base_params.get("seed", -1))
    if fixed_seed < 0:
        fixed_seed = random.randint(1, 2_147_483_647)

    x_labels = [format_axis_label(x_axis, v) for v in xv]
    y_labels = [format_axis_label(y_axis, v) for v in yv]

    jobs = []
    for r, yv_item in enumerate(yv):
        for c, xv_item in enumerate(xv):
            p = dict(base_params)
            p["seed"] = fixed_seed
            p["batch_count"] = 1
            if x_axis != "none" and xv_item is not None:
                p[x_axis] = xv_item
            if y_axis != "none" and yv_item is not None:
                p[y_axis] = yv_item
            jobs.append({
                "row": r,
                "col": c,
                "x_label": x_labels[c],
                "y_label": y_labels[r],
                "params": p,
            })
    return jobs, x_labels, y_labels


def _load_font(size: int) -> ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def build_xy_comparison_grid(
    cells: Dict[Tuple[int, int], str],
    x_labels: List[str],
    y_labels: List[str],
    title: str = "Linux AI Studio — X/Y Comparison Grid",
    out_path: Optional[str] = None,
    max_cell_edge: int = 512,
) -> str:
    """
    Üretilen (row, col) -> image_path haritasını Pillow ile koyu temalı,
    etiketli tek bir PNG karşılaştırma tablosu olarak kaydeder.
    """
    rows = max(1, len(y_labels))
    cols = max(1, len(x_labels))

    # Hücre boyutunu ilk geçerli görselden belirle
    cell_w, cell_h = 384, 384
    for p in cells.values():
        if p and os.path.isfile(p):
            try:
                with Image.open(p) as im:
                    w, h = im.size
                    scale = min(1.0, float(max_cell_edge) / float(max(w, h, 1)))
                    cell_w = max(128, int(round(w * scale)))
                    cell_h = max(128, int(round(h * scale)))
                break
            except Exception:
                continue

    has_y_hdr = not (rows == 1 and y_labels == ["Base"])
    pad = 16
    title_h = 54
    col_hdr_h = 36
    row_hdr_w = 176 if has_y_hdr else 0

    total_w = pad + row_hdr_w + cols * (cell_w + pad)
    total_h = pad + title_h + col_hdr_h + rows * (cell_h + pad)

    canvas = Image.new("RGB", (total_w, total_h), (15, 23, 42))
    draw = ImageDraw.Draw(canvas)

    font_title = _load_font(20)
    font_hdr = _load_font(15)
    font_small = _load_font(13)

    # Üst başlık şeridi
    draw.rectangle([(0, 0), (total_w, title_h)], fill=(30, 41, 59))
    draw.text((pad, 16), title[:110], fill=(241, 245, 249), font=font_title)

    # X ekseni sütun başlıkları
    for c, xl in enumerate(x_labels):
        cx = pad + row_hdr_w + c * (cell_w + pad)
        cy = title_h + 6
        draw.rounded_rectangle([(cx, cy), (cx + cell_w, cy + col_hdr_h - 6)], radius=6, fill=(51, 65, 85))
        draw.text((cx + 10, cy + 7), str(xl)[:34], fill=(147, 197, 253), font=font_hdr)

    # Y ekseni satır başlıkları ve hücreler
    for r, yl in enumerate(y_labels):
        ry = title_h + col_hdr_h + pad // 2 + r * (cell_h + pad)
        if has_y_hdr:
            draw.rounded_rectangle([(pad, ry), (pad + row_hdr_w - 10, ry + cell_h)], radius=8, fill=(30, 41, 59))
            draw.text((pad + 10, ry + cell_h // 2 - 10), str(yl)[:20], fill=(196, 181, 253), font=font_hdr)

        for c in range(cols):
            cx = pad + row_hdr_w + c * (cell_w + pad)
            img_path = cells.get((r, c), "")
            if img_path and os.path.isfile(img_path):
                try:
                    with Image.open(img_path) as im:
                        im_rgb = im.convert("RGB")
                        im_rgb.thumbnail((cell_w, cell_h), Image.Resampling.LANCZOS)
                        ox = cx + (cell_w - im_rgb.width) // 2
                        oy = ry + (cell_h - im_rgb.height) // 2
                        canvas.paste(im_rgb, (ox, oy))
                except Exception:
                    draw.rectangle([(cx, ry), (cx + cell_w, ry + cell_h)], fill=(51, 65, 85))
                    draw.text((cx + 16, ry + cell_h // 2), "Image Read Error", fill=(248, 113, 113), font=font_small)
            else:
                draw.rectangle([(cx, ry), (cx + cell_w, ry + cell_h)], fill=(30, 41, 59))
                draw.text((cx + 16, ry + cell_h // 2), "Failed / Empty", fill=(148, 163, 184), font=font_small)
            draw.rectangle([(cx, ry), (cx + cell_w, ry + cell_h)], outline=(71, 85, 105), width=2)

    if not out_path:
        out_dir = get_photo_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = str(out_dir / f"xy_grid_{int(time.time())}.png")
    else:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)

    canvas.save(out_path, format="PNG")
    return os.path.abspath(out_path)


class XYGridRunner(QThread):
    """X/Y matrisindeki tüm hücreleri sırayla üretip final PNG ızgarasını oluşturur."""

    cell_progress = pyqtSignal(int, int, str)  # completed_idx, total, label
    grid_finished = pyqtSignal(bool, str, str)  # ok, grid_png_path, message

    def __init__(
        self,
        base_params: Dict,
        x_axis: str,
        x_values: List,
        y_axis: str = "none",
        y_values: Optional[List] = None,
        title: str = "",
        out_path: Optional[str] = None,
        cell_executor: Optional[Callable[[Dict], Optional[str]]] = None,
        parent=None,
    ):
        super().__init__(parent)
        self.base_params = dict(base_params or {})
        self.x_axis = x_axis
        self.x_values = list(x_values or [])
        self.y_axis = y_axis
        self.y_values = list(y_values or []) if y_values else []
        self.title = title
        self.out_path = out_path
        self._cell_executor = cell_executor
        self._stop_flag = False
        self._active_engine = None

    def request_stop(self):
        self._stop_flag = True
        if self._active_engine and hasattr(self._active_engine, "stop_generation"):
            try:
                self._active_engine.stop_generation()
            except Exception:
                pass

    def _run_photo_cell(self, params: Dict) -> Optional[str]:
        from core.photo.engine import PhotoEngineManager
        eng = PhotoEngineManager()
        self._active_engine = eng
        out = {"path": ""}
        eng.image_generated.connect(lambda rec: out.__setitem__("path", str(rec.get("path", ""))))
        eng.generate_image(params)
        self._active_engine = None
        return out["path"] or None

    def run(self):
        jobs, x_labels, y_labels = build_xy_jobs(
            self.base_params, self.x_axis, self.x_values, self.y_axis, self.y_values
        )
        total = len(jobs)
        cells: Dict[Tuple[int, int], str] = {}

        for idx, jb in enumerate(jobs):
            if self._stop_flag:
                self.grid_finished.emit(False, "", "X/Y grid cancelled by user.")
                return
            lbl = f"{jb['y_label']} × {jb['x_label']}"
            self.cell_progress.emit(idx, total, lbl)
            try:
                if self._cell_executor is not None:
                    img_path = self._cell_executor(jb["params"])
                else:
                    img_path = self._run_photo_cell(jb["params"])
            except Exception:
                img_path = None
            if img_path:
                cells[(jb["row"], jb["col"])] = img_path

        if not cells:
            self.grid_finished.emit(False, "", "No images were generated for X/Y grid.")
            return

        seed_used = jobs[0]["params"].get("seed", "")
        grid_title = self.title or f"X/Y Grid ({self.x_axis} vs {self.y_axis}) • Seed: {seed_used}"
        try:
            final_png = build_xy_comparison_grid(
                cells, x_labels, y_labels, title=grid_title, out_path=self.out_path
            )
            self.cell_progress.emit(total, total, "Grid ready!")
            self.grid_finished.emit(True, final_png, f"X/Y Grid ({len(cells)}/{total}) saved.")
        except Exception as exc:
            self.grid_finished.emit(False, "", str(exc))
