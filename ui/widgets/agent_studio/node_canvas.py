"""
Linux AI Studio — Etkileşimli Görsel Düğüm & İplikçik Tuvali (QGraphicsView / Bezier Threads)
Düğümleri sürükle-bırak ile yerleştirme, çıkış soketinden giriş soketine parlayan
Bezier iplikçikleriyle bağlantı kurma ve çalışma sırasında canlı durum parlaması.
"""
import math
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QMenu,
)

from core.agent_studio.graph_engine import CATEGORY_COLORS, NODE_CATALOG
from core.i18n import i18n


NODE_W = 196.0
NODE_H = 74.0
PORT_R = 6.5


def _bezier_path(p1: QPointF, p2: QPointF) -> QPainterPath:
    path = QPainterPath(p1)
    dx = max(48.0, abs(p2.x() - p1.x()) * 0.52)
    c1 = QPointF(p1.x() + dx, p1.y())
    c2 = QPointF(p2.x() - dx, p2.y())
    path.cubicTo(c1, c2, p2)
    return path


class _FlowEdgeItem(QGraphicsPathItem):
    """İki düğümü birbirine bağlayan parlayan Bezier iplikçiği."""

    def __init__(self, src_node: "_FlowNodeItem", dst_node: "_FlowNodeItem", canvas_ref: "AgentFlowCanvasWidget"):
        super().__init__()
        self.src_node = src_node
        self.dst_node = dst_node
        self._canvas = canvas_ref
        self._state = "idle"  # idle | active | done | error
        self.setZValue(1)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptHoverEvents(True)
        self._hovered = False
        self.refresh_path()

    def refresh_path(self):
        self.setPath(_bezier_path(self.src_node.out_port_scene_pos(), self.dst_node.in_port_scene_pos()))

    def boundingRect(self) -> QRectF:
        return super().boundingRect().adjusted(-6.0, -6.0, 6.0, 6.0)

    def set_state(self, state: str):
        self._state = state
        self.update()

    def hoverEnterEvent(self, event):
        self._hovered = True
        self.update()
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu()
        act_del = menu.addAction(i18n.pick("Bağlantıyı Kaldır", "Remove Connection"))
        chosen = menu.exec(event.screenPos())
        if chosen == act_del:
            self._canvas.remove_edge(self)

    def paint(self, painter: QPainter, option, widget=None):
        p = self.path()
        if p.isEmpty():
            return
        c_src = QColor(CATEGORY_COLORS.get(self.src_node.category, "#38bdf8"))
        c_dst = QColor(CATEGORY_COLORS.get(self.dst_node.category, "#a855f7"))
        if self._state == "active":
            c_src = QColor("#38bdf8")
            c_dst = QColor("#c084fc")
        elif self._state == "done":
            c_src = QColor("#22c55e")
            c_dst = QColor("#4ade80")
        elif self._state == "error":
            c_src = QColor("#ef4444")
            c_dst = QColor("#f87171")

        # Yumuşak neon dış parlama (glow)
        glow_c = QColor(c_src)
        glow_c.setAlpha(105 if (self._hovered or self.isSelected() or self._state == "active") else 45)
        painter.setPen(QPen(glow_c, 7.0 if (self._hovered or self.isSelected()) else 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(p)

        grad = QLinearGradient(self.src_node.out_port_scene_pos(), self.dst_node.in_port_scene_pos())
        grad.setColorAt(0.0, c_src)
        grad.setColorAt(1.0, c_dst)
        w = 3.2 if (self._hovered or self.isSelected() or self._state == "active") else 2.2
        painter.setPen(QPen(QBrush(grad), w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(p)


class _FlowNodeItem(QGraphicsItem):
    """Sürüklenebilir cam kart düğümü (sol giriş soketi, sağ çıkış soketi, canlı durum halkası)."""

    def __init__(self, node_data: dict, canvas_ref: "AgentFlowCanvasWidget"):
        super().__init__()
        self._canvas = canvas_ref
        self.node_id = str(node_data["id"])
        self.node_type = str(node_data.get("type") or "llm_prompt")
        self.config = dict(node_data.get("config") or {})
        meta = NODE_CATALOG.get(self.node_type, {})
        self.category = str(meta.get("category") or "agent")
        self.has_in = bool(meta.get("has_in", True))
        self.has_out = bool(meta.get("has_out", True))
        self.accent = QColor(CATEGORY_COLORS.get(self.category, "#a855f7"))
        self._status = "idle"  # idle | running | done | error
        self._status_note = ""
        self._edges: List[_FlowEdgeItem] = []

        self.setPos(float(node_data.get("x") or 80.0), float(node_data.get("y") or 120.0))
        self.setZValue(3)
        self.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )

    def boundingRect(self) -> QRectF:
        return QRectF(-PORT_R - 4, -6, NODE_W + (PORT_R + 4) * 2, NODE_H + 12)

    def in_port_local(self) -> QPointF:
        return QPointF(0.0, NODE_H * 0.5)

    def out_port_local(self) -> QPointF:
        return QPointF(NODE_W, NODE_H * 0.5)

    def in_port_scene_pos(self) -> QPointF:
        return self.mapToScene(self.in_port_local())

    def out_port_scene_pos(self) -> QPointF:
        return self.mapToScene(self.out_port_local())

    def hit_out_port(self, local_pos: QPointF) -> bool:
        if not self.has_out:
            return False
        return math.hypot(local_pos.x() - NODE_W, local_pos.y() - NODE_H * 0.5) <= (PORT_R + 7.0)

    def hit_in_port(self, scene_pos: QPointF) -> bool:
        if not self.has_in:
            return False
        p = self.in_port_scene_pos()
        return math.hypot(scene_pos.x() - p.x(), scene_pos.y() - p.y()) <= (PORT_R + 12.0)

    def set_status(self, status: str, note: str = ""):
        self._status = status
        self._status_note = note or ""
        if note:
            self.setToolTip(f"{self.display_title()}\n\n{note[:360]}")
        self.update()

    def display_title(self) -> str:
        meta = NODE_CATALOG.get(self.node_type, {})
        return i18n.pick(meta.get("title_tr", self.node_type), meta.get("title_en", self.node_type))

    def subtitle_preview(self) -> str:
        if self._status == "running":
            return i18n.pick("⏳ Çalışıyor...", "⏳ Running...")
        if self._status == "done":
            return i18n.pick("✓ Tamamlandı", "✓ Done")
        if self._status == "error":
            return i18n.pick("✖ Hata", "✖ Error")
        raw_urls = str(self.config.get("urls") or "").strip()
        if raw_urls:
            lines = [ln.strip() for ln in raw_urls.splitlines() if ln.strip()]
            if len(lines) == 1:
                one = lines[0].replace("https://", "").replace("http://", "")
                return one[:26] + ("…" if len(one) > 26 else "")
            return i18n.pick(f"{len(lines)} özel kaynak URL", f"{len(lines)} custom source URLs")
        for k in ("prompt", "command", "folder_path", "query", "daily_time", "idea", "title", "initial_input"):
            v = str(self.config.get(k) or "").strip()
            if v:
                one = v.replace("\n", " ")
                return one[:26] + ("…" if len(one) > 26 else "")
        meta = NODE_CATALOG.get(self.node_type, {})
        return i18n.pick(meta.get("desc_tr", ""), meta.get("desc_en", ""))[:28]

    def itemChange(self, change, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            for e in self._edges:
                e.refresh_path()
            self._canvas.graph_modified.emit()
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            if value:
                self._canvas.node_selected.emit(self.node_id)
        return super().itemChange(change, value)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.hit_out_port(event.pos()):
            self._canvas.begin_wire_drag(self, event.scenePos())
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu()
        act_del = menu.addAction(i18n.pick("Düğümü Sil", "Delete Node"))
        chosen = menu.exec(event.screenPos())
        if chosen == act_del:
            self._canvas.remove_node(self.node_id)

    def to_dict(self) -> dict:
        return {
            "id": self.node_id,
            "type": self.node_type,
            "x": round(float(self.pos().x()), 1),
            "y": round(float(self.pos().y()), 1),
            "config": dict(self.config),
        }

    def paint(self, painter: QPainter, option, widget=None):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, NODE_W, NODE_H)

        # Çalışma / Seçim dış parlama çerçevesi
        border_c = QColor(self.accent)
        border_w = 1.6
        if self._status == "running":
            border_c = QColor("#38bdf8")
            border_w = 2.6
        elif self._status == "done":
            border_c = QColor("#22c55e")
            border_w = 2.2
        elif self._status == "error":
            border_c = QColor("#ef4444")
            border_w = 2.4
        elif self.isSelected():
            border_c = QColor("#f8fafc")
            border_w = 2.2

        if self._status in ("running", "done", "error") or self.isSelected():
            halo = QColor(border_c)
            halo.setAlpha(60)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawRoundedRect(rect.adjusted(-3.5, -3.5, 3.5, 3.5), 13, 13)

        # Ana kart zemini
        bg = QLinearGradient(0, 0, 0, NODE_H)
        bg.setColorAt(0.0, QColor("#161d2f"))
        bg.setColorAt(1.0, QColor("#0f172a"))
        painter.setBrush(bg)
        painter.setPen(QPen(border_c, border_w))
        painter.drawRoundedRect(rect, 10, 10)

        # Üst kategori şeridi
        hdr_path = QPainterPath()
        hdr_path.addRoundedRect(QRectF(1, 1, NODE_W - 2, 24), 9, 9)
        hdr_c = QColor(self.accent)
        hdr_c.setAlpha(42)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(hdr_c)
        painter.drawPath(hdr_path)

        # Kategori nokta rozeti + Başlık
        painter.setBrush(self.accent)
        painter.drawEllipse(QPointF(14, 13), 4.0, 4.0)

        painter.setPen(QColor("#f1f5f9"))
        f_title = QFont()
        f_title.setPointSize(9)
        f_title.setBold(True)
        painter.setFont(f_title)
        painter.drawText(QRectF(24, 3, NODE_W - 34, 20), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.display_title())

        # Alt özet metni + düğüm kimliği
        painter.setPen(QColor("#94a3b8"))
        f_sub = QFont()
        f_sub.setPointSize(8)
        painter.setFont(f_sub)
        painter.drawText(QRectF(12, 30, NODE_W - 24, 22), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.subtitle_preview())

        painter.setPen(QColor("#64748b"))
        f_id = QFont()
        f_id.setPointSize(7)
        painter.setFont(f_id)
        painter.drawText(QRectF(12, 52, NODE_W - 24, 16), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, f"{{{{{self.node_id}}}}}")

        # Soketler (sol giriş, sağ çıkış)
        if self.has_in:
            painter.setPen(QPen(QColor("#0f172a"), 1.6))
            painter.setBrush(QColor("#94a3b8"))
            painter.drawEllipse(self.in_port_local(), PORT_R, PORT_R)
        if self.has_out:
            painter.setPen(QPen(QColor("#0f172a"), 1.6))
            painter.setBrush(self.accent)
            painter.drawEllipse(self.out_port_local(), PORT_R, PORT_R)


class AgentFlowCanvasWidget(QGraphicsView):
    """Hermes tarzı iplikçikli görsel ajan & araç akış tuvali."""
    node_selected = pyqtSignal(str)
    graph_modified = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self._scene.setSceneRect(-2400, -1800, 6400, 4800)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setCacheMode(QGraphicsView.CacheModeFlag.CacheBackground)
        self.setBackgroundBrush(self._build_grid_brush())
        self.setStyleSheet("QGraphicsView { background: #090d16; border: 1px solid #1e293b; border-radius: 10px; }")

        self._nodes: Dict[str, _FlowNodeItem] = {}
        self._edges: List[_FlowEdgeItem] = []
        self._wire_src: Optional[_FlowNodeItem] = None
        self._temp_wire: Optional[QGraphicsPathItem] = None
        self._id_counter = 1
        self._needs_fit = False
        self._mid_panning = False
        self._mid_pan_start = None

    @staticmethod
    def _build_grid_brush() -> QBrush:
        """C++ katmanında önbelleklenen 26x26 noktalı ızgara karosu (sıfır Python döngüsü, 60 FPS)."""
        grid = 26
        tile = QPixmap(grid, grid)
        tile.fill(QColor("#090d16"))
        p = QPainter(tile)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(148, 163, 184, 38))
        p.drawEllipse(QPointF(grid * 0.5, grid * 0.5), 1.15, 1.15)
        p.end()
        return QBrush(tile)

    def showEvent(self, event):
        super().showEvent(event)
        if self._needs_fit:
            QTimer.singleShot(0, self.fit_all)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._needs_fit and self.viewport().width() >= 140 and self.viewport().height() >= 140:
            QTimer.singleShot(0, self.fit_all)

    def clear_graph(self):
        self._scene.clear()
        self._nodes.clear()
        self._edges.clear()
        self._wire_src = None
        self._temp_wire = None
        self._id_counter = 1

    def load_flow(self, flow: dict):
        self.clear_graph()
        max_num = 0
        for nd in (flow.get("nodes") or []):
            nid = str(nd.get("id") or f"n{self._id_counter}")
            if nid.startswith("n") and nid[1:].isdigit():
                max_num = max(max_num, int(nid[1:]))
            item = _FlowNodeItem(nd, self)
            self._scene.addItem(item)
            self._nodes[nid] = item
        self._id_counter = max_num + 1

        for ed in (flow.get("edges") or []):
            s_id, d_id = str(ed.get("from") or ""), str(ed.get("to") or "")
            if s_id in self._nodes and d_id in self._nodes and s_id != d_id:
                self.connect_nodes(s_id, d_id, emit_change=False)

        self.fit_all()

    def export_graph(self) -> Tuple[List[dict], List[dict]]:
        nodes = [n.to_dict() for n in self._nodes.values()]
        edges = [{"from": e.src_node.node_id, "to": e.dst_node.node_id} for e in self._edges]
        return nodes, edges

    def add_node(self, node_type: str, pos: QPointF = None) -> str:
        meta = NODE_CATALOG.get(node_type)
        if not meta:
            return ""
        while f"n{self._id_counter}" in self._nodes:
            self._id_counter += 1
        nid = f"n{self._id_counter}"
        self._id_counter += 1

        if pos is None:
            idx = len(self._nodes)
            if self.isVisible() and self.viewport().width() >= 140:
                center = self.mapToScene(self.viewport().rect().center())
                offset = (idx % 5) * 28.0
                pos = QPointF(center.x() - NODE_W * 0.5 + offset, center.y() - NODE_H * 0.5 + offset)
            else:
                pos = QPointF(60.0 + (idx % 4) * 235.0, 90.0 + (idx // 4) * 125.0)
        nd = {
            "id": nid,
            "type": node_type,
            "x": pos.x(),
            "y": pos.y(),
            "config": dict(meta.get("defaults") or {}),
        }
        item = _FlowNodeItem(nd, self)
        self._scene.addItem(item)
        self._nodes[nid] = item
        self._scene.clearSelection()
        item.setSelected(True)
        if self.transform().m11() < 0.45:
            self.resetTransform()
        self.ensureVisible(item, 40, 40)
        self.node_selected.emit(nid)
        self.graph_modified.emit()
        return nid

    def get_node_item(self, node_id: str) -> Optional[_FlowNodeItem]:
        return self._nodes.get(node_id)

    def update_node_config(self, node_id: str, new_cfg: dict):
        it = self._nodes.get(node_id)
        if it is not None:
            it.config = dict(new_cfg or {})
            it.update()
            self.graph_modified.emit()

    def connect_nodes(self, src_id: str, dst_id: str, emit_change: bool = True) -> bool:
        if src_id == dst_id or src_id not in self._nodes or dst_id not in self._nodes:
            return False
        src_n, dst_n = self._nodes[src_id], self._nodes[dst_id]
        if not src_n.has_out or not dst_n.has_in:
            return False
        for e in self._edges:
            if e.src_node is src_n and e.dst_node is dst_n:
                return False
        edge = _FlowEdgeItem(src_n, dst_n, self)
        self._scene.addItem(edge)
        self._edges.append(edge)
        src_n._edges.append(edge)
        dst_n._edges.append(edge)
        if emit_change:
            self.graph_modified.emit()
        return True

    def remove_edge(self, edge: _FlowEdgeItem):
        if edge in self._edges:
            self._edges.remove(edge)
        if edge in edge.src_node._edges:
            edge.src_node._edges.remove(edge)
        if edge in edge.dst_node._edges:
            edge.dst_node._edges.remove(edge)
        self._scene.removeItem(edge)
        self.graph_modified.emit()

    def remove_node(self, node_id: str):
        node = self._nodes.pop(node_id, None)
        if node is None:
            return
        for e in list(node._edges):
            self.remove_edge(e)
        self._scene.removeItem(node)
        self.graph_modified.emit()

    def reset_statuses(self):
        for n in self._nodes.values():
            n.set_status("idle", "")
        for e in self._edges:
            e.set_state("idle")

    def set_node_status(self, node_id: str, status: str, note: str = ""):
        n = self._nodes.get(node_id)
        if n is not None:
            n.set_status(status, note)
            for e in n._edges:
                if e.dst_node is n and status == "running":
                    e.set_state("active")
                elif e.src_node is n and status == "done":
                    e.set_state("done")
                elif e.dst_node is n and status == "error":
                    e.set_state("error")

    def begin_wire_drag(self, src_node: _FlowNodeItem, scene_pos: QPointF):
        self._wire_src = src_node
        if self._temp_wire is not None:
            self._scene.removeItem(self._temp_wire)
        self._temp_wire = QGraphicsPathItem()
        self._temp_wire.setZValue(10)
        pen = QPen(src_node.accent, 2.4, Qt.PenStyle.DashLine, Qt.PenCapStyle.RoundCap)
        self._temp_wire.setPen(pen)
        self._temp_wire.setPath(_bezier_path(src_node.out_port_scene_pos(), scene_pos))
        self._scene.addItem(self._temp_wire)

    def mousePressEvent(self, event):
        # Orta tuşla herhangi bir yerden tuvali kaydır (pan)
        if event.button() == Qt.MouseButton.MiddleButton:
            self._mid_panning = True
            self._mid_pan_start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        # Shift + Sol tık ile kutu seçimi; normal sol tık boş alanda pan (ScrollHandDrag)
        if event.button() == Qt.MouseButton.LeftButton:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
            else:
                self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._mid_panning and self._mid_pan_start is not None:
            delta = event.position() - self._mid_pan_start
            self._mid_pan_start = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            event.accept()
            return
        if self._wire_src is not None and self._temp_wire is not None:
            sp = self.mapToScene(event.pos())
            self._temp_wire.setPath(_bezier_path(self._wire_src.out_port_scene_pos(), sp))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._mid_panning and event.button() == Qt.MouseButton.MiddleButton:
            self._mid_panning = False
            self._mid_pan_start = None
            self.unsetCursor()
            event.accept()
            return
        if self._wire_src is not None:
            sp = self.mapToScene(event.pos())
            src = self._wire_src
            self._wire_src = None
            if self._temp_wire is not None:
                self._scene.removeItem(self._temp_wire)
                self._temp_wire = None
            # En yakın hedef giriş soketini bul
            for cand in self._nodes.values():
                if cand is not src and (cand.hit_in_port(sp) or cand.sceneBoundingRect().contains(sp)):
                    self.connect_nodes(src.node_id, cand.node_id, emit_change=True)
                    break
            event.accept()
            return
        super().mouseReleaseEvent(event)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            for it in list(self._scene.selectedItems()):
                if isinstance(it, _FlowEdgeItem):
                    self.remove_edge(it)
                elif isinstance(it, _FlowNodeItem):
                    self.remove_node(it.node_id)
            return
        super().keyPressEvent(event)

    def zoom_by(self, factor: float):
        cur_scale = self.transform().m11()
        nxt = cur_scale * factor
        if nxt < 0.28:
            factor = 0.28 / max(cur_scale, 1e-6)
        elif nxt > 2.40:
            factor = 2.40 / max(cur_scale, 1e-6)
        if abs(factor - 1.0) > 1e-4:
            self.scale(factor, factor)

    def zoom_in(self):
        self.zoom_by(1.18)

    def zoom_out(self):
        self.zoom_by(1.0 / 1.18)

    def reset_zoom(self):
        self.resetTransform()
        if self._nodes:
            self.centerOn(self._scene.itemsBoundingRect().center())

    def wheelEvent(self, event):
        # Doğrudan fare tekerleği ile imleç merkezli akıcı büyütme / küçültme
        dy = event.angleDelta().y()
        if dy != 0:
            steps = dy / 120.0
            factor = 1.14 ** steps
            self.zoom_by(factor)
            event.accept()
            return
        super().wheelEvent(event)

    def fit_all(self):
        if not self._nodes:
            self._needs_fit = False
            self.resetTransform()
            return
        # Pencere / sekme henüz gerçek boyutuna yerleşmediyse fitInView'u ertele (nokta gibi küçülmeyi önle!)
        vp = self.viewport()
        if not self.isVisible() or vp.width() < 140 or vp.height() < 140:
            self._needs_fit = True
            self.resetTransform()
            return
        self._needs_fit = False
        rect = self._scene.itemsBoundingRect().adjusted(-50, -50, 50, 50)
        if rect.width() > 10 and rect.height() > 10:
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)
            sc = self.transform().m11()
            if sc > 1.05:
                self.resetTransform()
                self.centerOn(rect.center())
            elif sc < 0.48:
                self.resetTransform()
                self.scale(0.65, 0.65)
                self.centerOn(rect.center())
