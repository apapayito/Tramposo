from __future__ import annotations

import ctypes
from ctypes import wintypes

from PyQt6.QtCore import (
    QAbstractNativeEventFilter,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ai_client import SolvedItem

WDA_EXCLUDEFROMCAPTURE = 0x00000011
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WM_HOTKEY = 0x0312

HOTKEY_TOGGLE_PAUSE = 101   # F8
HOTKEY_FORCE_SCAN = 102     # F9
HOTKEY_SELECT_REGION = 103  # F10
HOTKEY_COPY_ANSWER = 104    # F11
HOTKEY_TOGGLE_HUD = 105     # F7

VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
VK_F11 = 0x7A

HWND_BROADCAST = 0xFFFF
SHOW_HUD_MESSAGE_NAME = "AsistentePantallaIA_ShowHUD_v1"


def get_show_hud_message_id() -> int:
    try:
        fn = ctypes.windll.user32.RegisterWindowMessageW
        fn.argtypes = [wintypes.LPCWSTR]
        fn.restype = wintypes.UINT
        return int(fn(SHOW_HUD_MESSAGE_NAME))
    except Exception:
        return 0


def broadcast_show_hud() -> None:
    msg_id = get_show_hud_message_id()
    if msg_id:
        try:
            post_fn = ctypes.windll.user32.PostMessageW
            post_fn.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            post_fn.restype = wintypes.BOOL
            post_fn(wintypes.HWND(HWND_BROADCAST), msg_id, 0, 0)
        except Exception:
            pass


def clamp_point_to_screens(pos: QPoint, size: QSize, margin: int = 6) -> QPoint:
    """Garantiza que una ventana (pos, size) quede completamente visible dentro de algún monitor conectado."""
    screens = QApplication.screens()
    if not screens:
        return pos

    w = max(40, size.width())
    h = max(20, size.height())
    center = QPoint(pos.x() + w // 2, pos.y() + h // 2)

    target_scr = QApplication.screenAt(center) or QApplication.screenAt(pos)
    if target_scr is None:
        def _dist_sq(scr) -> int:
            ag = scr.availableGeometry()
            cx = max(ag.left(), min(center.x(), ag.left() + ag.width()))
            cy = max(ag.top(), min(center.y(), ag.top() + ag.height()))
            return (center.x() - cx) ** 2 + (center.y() - cy) ** 2

        target_scr = min(screens, key=_dist_sq)

    avail = target_scr.availableGeometry()
    min_x = avail.left() + margin
    max_x = max(min_x, avail.left() + avail.width() - w - margin)
    min_y = avail.top() + margin
    max_y = max(min_y, avail.top() + avail.height() - h - margin)

    clamped_x = max(min_x, min(pos.x(), max_x))
    clamped_y = max(min_y, min(pos.y(), max_y))
    return QPoint(clamped_x, clamped_y)


def exclude_window_from_capture(widget: QWidget) -> None:
    """Oculta la ventana ante capturas de pantalla (MSS) sin ocultarla al ojo humano."""
    try:
        hwnd = int(widget.winId())
        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass


def make_window_click_through(widget: QWidget) -> None:
    """Garantiza que los clics atraviesen el overlay hacia el navegador."""
    try:
        hwnd = int(widget.winId())
        user32 = ctypes.windll.user32
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(
            hwnd,
            GWL_EXSTYLE,
            ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE,
        )
    except Exception:
        pass


def virtual_desktop_rect() -> QRect:
    screens = QApplication.screens()
    if not screens:
        return QRect(0, 0, 1920, 1080)
    rect = screens[0].geometry()
    for scr in screens[1:]:
        rect = rect.united(scr.geometry())
    return rect


def physical_to_logical_rect(bbox: tuple[int, int, int, int]) -> QRectF:
    px, py, pw, ph = bbox
    for scr in QApplication.screens():
        dpr = scr.devicePixelRatio() or 1.0
        geo = scr.geometry()
        phys_left = geo.x() * dpr
        phys_top = geo.y() * dpr
        phys_right = phys_left + geo.width() * dpr
        phys_bottom = phys_top + geo.height() * dpr
        if phys_left - 2 <= px <= phys_right + 2 and phys_top - 2 <= py <= phys_bottom + 2:
            lx = geo.x() + (px - phys_left) / dpr
            ly = geo.y() + (py - phys_top) / dpr
            return QRectF(lx, ly, pw / dpr, ph / dpr)
    dpr = (QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0) or 1.0
    return QRectF(px / dpr, py / dpr, pw / dpr, ph / dpr)


def logical_to_physical_rect(rect: QRect) -> tuple[int, int, int, int]:
    center = rect.center()
    scr = QApplication.screenAt(center) or QApplication.primaryScreen()
    dpr = (scr.devicePixelRatio() if scr else 1.0) or 1.0
    if scr:
        geo = scr.geometry()
        phys_left = round(geo.x() * dpr)
        phys_top = round(geo.y() * dpr)
        px = phys_left + round((rect.x() - geo.x()) * dpr)
        py = phys_top + round((rect.y() - geo.y()) * dpr)
    else:
        px = round(rect.x() * dpr)
        py = round(rect.y() * dpr)
    return (px, py, max(20, round(rect.width() * dpr)), max(20, round(rect.height() * dpr)))


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, on_hotkey, on_show_hud=None):
        super().__init__()
        self._on_hotkey = on_hotkey
        self._on_show_hud = on_show_hud
        self._show_hud_msg = get_show_hud_message_id()
        self._registered: list[int] = []

    def register_all(self) -> None:
        user32 = ctypes.windll.user32
        bindings = [
            (HOTKEY_TOGGLE_HUD, VK_F7),
            (HOTKEY_TOGGLE_PAUSE, VK_F8),
            (HOTKEY_FORCE_SCAN, VK_F9),
            (HOTKEY_SELECT_REGION, VK_F10),
            (HOTKEY_COPY_ANSWER, VK_F11),
        ]
        for hk_id, vk in bindings:
            if user32.RegisterHotKey(None, hk_id, 0, vk):
                self._registered.append(hk_id)

    def unregister_all(self) -> None:
        user32 = ctypes.windll.user32
        for hk_id in self._registered:
            user32.UnregisterHotKey(None, hk_id)
        self._registered.clear()

    def nativeEventFilter(self, eventType, message):
        if eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    self._on_hotkey(int(msg.wParam))
                elif self._show_hud_msg and msg.message == self._show_hud_msg:
                    if self._on_show_hud is not None:
                        self._on_show_hud()
            except Exception:
                pass
        return False, 0


class HighlightOverlay(QWidget):
    """Capa transparente click-through que dibuja únicamente un punto gris apagado junto a la respuesta."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._items: list[SolvedItem] = []
        self._custom_region: tuple[int, int, int, int] | None = None
        self.sync_geometry()

    def sync_geometry(self) -> None:
        self.setGeometry(virtual_desktop_rect())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        exclude_window_from_capture(self)
        make_window_click_through(self)

    def set_custom_region_outline(self, region: tuple[int, int, int, int] | None) -> None:
        self._custom_region = region
        self.update()

    def set_highlights(self, items: list[SolvedItem]) -> None:
        self._items = items
        self.update()

    def clear_highlights(self) -> None:
        if self._items:
            self._items = []
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        offset = self.geometry().topLeft()

        # Esquinas tenues en gris muy apagado cuando hay región seleccionada
        if self._custom_region is not None:
            r = physical_to_logical_rect(self._custom_region).translated(-offset.x(), -offset.y())
            painter.setPen(QPen(QColor(125, 125, 130, 65), 1.2))
            clen = min(12.0, r.width() * 0.12, r.height() * 0.12)
            x1, y1, x2, y2 = r.left(), r.top(), r.right(), r.bottom()
            painter.drawLine(QPointF(x1, y1), QPointF(x1 + clen, y1))
            painter.drawLine(QPointF(x1, y1), QPointF(x1, y1 + clen))
            painter.drawLine(QPointF(x2 - clen, y1), QPointF(x2, y1))
            painter.drawLine(QPointF(x2, y1), QPointF(x2, y1 + clen))
            painter.drawLine(QPointF(x1, y2 - clen), QPointF(x1, y2))
            painter.drawLine(QPointF(x1, y2), QPointF(x1 + clen, y2))
            painter.drawLine(QPointF(x2, y2 - clen), QPointF(x2, y2))
            painter.drawLine(QPointF(x2 - clen, y2), QPointF(x2, y2))

        # Punto pequeño, gris neutro y semitransparente junto a la respuesta correcta
        dot_radius = 3.2  # ~6.4 px de diámetro
        fill_color = QColor(120, 120, 128, 95)
        edge_color = QColor(85, 85, 92, 80)

        write_font = QFont("Segoe UI", 11, QFont.Weight.Medium)
        painter.setFont(write_font)
        fm = painter.fontMetrics()

        for item in self._items:
            if item.bboxes:
                log_rects = [
                    physical_to_logical_rect(bb).translated(-offset.x(), -offset.y())
                    for bb in item.bboxes
                ]
                union_rect = log_rects[0]
                for lr in log_rects[1:]:
                    union_rect = union_rect.united(lr)

                cx = union_rect.right() + 8.0
                if cx + dot_radius > self.width() - 6:
                    cx = max(8.0, union_rect.left() - 8.0)
                cy = union_rect.center().y()

                painter.setPen(QPen(edge_color, 0.7))
                painter.setBrush(fill_color)
                painter.drawEllipse(QPointF(cx, cy), dot_radius, dot_radius)

            elif item.write_pos is not None and item.answer:
                wx, wy = item.write_pos
                log_pt = physical_to_logical_rect((wx, wy, 10, 20)).translated(
                    -offset.x(), -offset.y()
                )
                tx = log_pt.left()
                ty = log_pt.top() + fm.ascent()

                # Sombra clara sutil para legibilidad sobre cualquier fondo + texto en tono gris
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QColor(255, 255, 255, 145))
                painter.drawText(QPointF(tx + 0.8, ty + 0.8), item.answer)
                painter.setPen(QColor(88, 88, 96, 232))
                painter.drawText(QPointF(tx, ty), item.answer)


class RegionSelector(QWidget):
    """Selector interactivo para elegir qué zona de la pantalla vigilar."""

    region_selected = pyqtSignal(tuple)
    cancelled = pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        self._start: QPoint | None = None
        self._end: QPoint | None = None

    def start_selection(self) -> None:
        self._start = None
        self._end = None
        self.setGeometry(virtual_desktop_rect())
        self.show()
        self.raise_()
        self.activateWindow()
        exclude_window_from_capture(self)

    def _current_local_rect(self) -> QRect | None:
        if self._start is None or self._end is None:
            return None
        return QRect(self._start, self._end).normalized()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        full = QRectF(self.rect())

        sel = self._current_local_rect()
        overlay_path = QPainterPath()
        overlay_path.addRect(full)
        if sel and sel.width() > 5 and sel.height() > 5:
            cutout = QPainterPath()
            cutout.addRoundedRect(QRectF(sel), 3, 3)
            overlay_path = overlay_path.subtracted(cutout)

        painter.fillPath(overlay_path, QColor(20, 20, 22, 110))

        if sel and sel.width() > 5 and sel.height() > 5:
            painter.setPen(QPen(QColor(150, 150, 155, 190), 1.5))
            painter.drawRoundedRect(QRectF(sel), 3, 3)

        prim = QApplication.primaryScreen()
        if prim:
            pgeo = prim.geometry().translated(-self.geometry().topLeft())
            banner = QRectF(pgeo.center().x() - 210, pgeo.top() + 30, 420, 32)
            bpath = QPainterPath()
            bpath.addRoundedRect(banner, 8, 8)
            painter.fillPath(bpath, QColor(28, 28, 30, 210))
            painter.setPen(QColor(190, 190, 195))
            painter.setFont(QFont("Segoe UI", 9))
            painter.drawText(
                banner,
                Qt.AlignmentFlag.AlignCenter,
                "Arrastra la zona a vigilar  •  ESC cancelar",
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = event.position().toPoint()
            self._end = self._start
            self.update()
        elif event.button() == Qt.MouseButton.RightButton:
            self.hide()
            self.cancelled.emit()

    def mouseMoveEvent(self, event) -> None:
        if self._start is not None:
            self._end = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._start is not None:
            self._end = event.position().toPoint()
            sel = self._current_local_rect()
            self.hide()
            if sel and sel.width() >= 40 and sel.height() >= 30:
                global_rect = sel.translated(self.geometry().topLeft())
                phys = logical_to_physical_rect(global_rect)
                self.region_selected.emit(phys)
            else:
                self.cancelled.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            self.cancelled.emit()


class FloatingHUD(QWidget):
    """Micro-barra flotante muy discreta en gris apagado."""

    toggle_hud_requested = pyqtSignal()
    toggle_pause_requested = pyqtSignal()
    select_region_requested = pyqtSignal()
    cycle_monitor_requested = pyqtSignal()
    force_scan_requested = pyqtSignal()
    copy_answer_requested = pyqtSignal()
    toggle_think_requested = pyqtSignal()
    cycle_model_requested = pyqtSignal()
    quit_requested = pyqtSignal()
    position_changed = pyqtSignal(int, int)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._drag_offset: QPoint | None = None
        self._collapsed = False
        self._build_ui()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        exclude_window_from_capture(self)
        self.adjustSize()
        self.ensure_on_screen()

    def ensure_on_screen(self, emit_if_moved: bool = True) -> bool:
        size = self.size()
        if size.width() <= 1 or size.height() <= 1:
            size = self.sizeHint()
        cur = self.pos()
        clamped = clamp_point_to_screens(cur, size)
        if clamped != cur:
            self.move(clamped)
            if emit_if_moved:
                self.position_changed.emit(clamped.x(), clamped.y())
            return True
        return False

    def expand(self) -> None:
        if self._collapsed:
            self._collapsed = False
            self.controls_wrap.setVisible(True)
            self.collapse_btn.setText("–")
            self._resize_and_clamp()

    def _resize_and_clamp(self) -> None:
        self.adjustSize()
        if self.isVisible():
            self.ensure_on_screen()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self.card = QWidget(self)
        self.card.setObjectName("hudCard")
        self.card.setStyleSheet(
            """
            QWidget#hudCard {
                background-color: rgba(32, 32, 35, 185);
                border: 1px solid rgba(75, 75, 80, 120);
                border-radius: 7px;
            }
            QLabel {
                color: #8E8E93;
                font-family: 'Segoe UI';
                font-size: 10px;
            }
            QPushButton {
                background-color: rgba(48, 48, 52, 160);
                color: #8E8E93;
                border: 1px solid rgba(75, 75, 80, 100);
                border-radius: 4px;
                padding: 1px 5px;
                font-family: 'Segoe UI';
                font-size: 9px;
            }
            QPushButton:hover {
                background-color: rgba(68, 68, 74, 200);
                color: #C7C7CC;
            }
            """
        )
        outer.addWidget(self.card)

        layout = QVBoxLayout(self.card)
        layout.setContentsMargins(7, 4, 7, 4)
        layout.setSpacing(3)

        # Micro control row
        top_row = QHBoxLayout()
        top_row.setSpacing(3)

        self.status_dot = QLabel("•")
        self.status_dot.setStyleSheet("color: #71717A; font-size: 12px;")
        top_row.addWidget(self.status_dot)

        self.status_label = QLabel("Listo")
        self.status_label.setStyleSheet("color: #8E8E93; font-size: 10px;")
        top_row.addWidget(self.status_label)

        top_row.addStretch(1)

        self.controls_wrap = QWidget(self.card)
        ctrl_row = QHBoxLayout(self.controls_wrap)
        ctrl_row.setContentsMargins(0, 0, 0, 0)
        ctrl_row.setSpacing(3)

        self.hide_btn = QPushButton("F7")
        self.hide_btn.setToolTip("Ocultar / Mostrar esta barra sin detener el asistente (F7)")
        self.hide_btn.clicked.connect(self.toggle_hud_requested.emit)
        ctrl_row.addWidget(self.hide_btn)

        self.pause_btn = QPushButton("F8")
        self.pause_btn.setToolTip("Pausar / Reanudar (F8)")
        self.pause_btn.clicked.connect(self.toggle_pause_requested.emit)
        ctrl_row.addWidget(self.pause_btn)

        self.region_btn = QPushButton("F10")
        self.region_btn.setToolTip("Seleccionar región (F10)")
        self.region_btn.clicked.connect(self.select_region_requested.emit)
        ctrl_row.addWidget(self.region_btn)

        self.screen_btn = QPushButton("Mon")
        self.screen_btn.setToolTip("Cambiar monitor completo")
        self.screen_btn.clicked.connect(self.cycle_monitor_requested.emit)
        ctrl_row.addWidget(self.screen_btn)

        self.scan_btn = QPushButton("F9")
        self.scan_btn.setToolTip("Re-analizar ahora (F9)")
        self.scan_btn.clicked.connect(self.force_scan_requested.emit)
        ctrl_row.addWidget(self.scan_btn)

        self.copy_btn = QPushButton("F11")
        self.copy_btn.setToolTip("Copiar respuesta al portapapeles para pegar y editar (F11)")
        self.copy_btn.clicked.connect(self.copy_answer_requested.emit)
        ctrl_row.addWidget(self.copy_btn)

        self.think_btn = QPushButton("Ráp")
        self.think_btn.setToolTip("Alternar modo rápido / razonamiento profundo")
        self.think_btn.clicked.connect(self.toggle_think_requested.emit)
        ctrl_row.addWidget(self.think_btn)

        self.model_btn = QPushButton("14b")
        self.model_btn.setToolTip("Cambiar entre modelos instalados en Ollama (ej. qwen3:14b / qwen3:8b)")
        self.model_btn.clicked.connect(self.cycle_model_requested.emit)
        ctrl_row.addWidget(self.model_btn)

        top_row.addWidget(self.controls_wrap)

        self.collapse_btn = QPushButton("–")
        self.collapse_btn.setFixedSize(16, 16)
        self.collapse_btn.setToolTip("Minimizar barra (F7 la oculta por completo)")
        self.collapse_btn.clicked.connect(self._toggle_collapse)
        top_row.addWidget(self.collapse_btn)

        self.close_btn = QPushButton("×")
        self.close_btn.setFixedSize(16, 16)
        self.close_btn.setToolTip("Cerrar")
        self.close_btn.clicked.connect(self.quit_requested.emit)
        top_row.addWidget(self.close_btn)

        layout.addLayout(top_row)

        # Compact subtle line (only shown when there is an answer without on-screen bbox or minimal text)
        self.answer_box = QLabel("")
        self.answer_box.setWordWrap(True)
        self.answer_box.setMaximumWidth(230)
        self.answer_box.setStyleSheet("color: #9CA3AF; font-size: 10px; padding-top: 1px;")
        self.answer_box.setVisible(False)
        layout.addWidget(self.answer_box)

        self.adjustSize()

    def _toggle_collapse(self) -> None:
        self._collapsed = not self._collapsed
        self.controls_wrap.setVisible(not self._collapsed)
        if self._collapsed:
            self.answer_box.setVisible(False)
        self.collapse_btn.setText("+" if self._collapsed else "–")
        self._resize_and_clamp()

    def set_status(self, state: str, text: str, elapsed_ms: float | None = None) -> None:
        # All muted gray shades (no bright colors)
        tones = {
            "watching": "#787880",
            "thinking": "#A1A1AA",
            "paused": "#52525B",
            "error": "#8E7070",
        }
        self.status_dot.setStyleSheet(f"color: {tones.get(state, '#787880')}; font-size: 12px;")
        short = "Pausa" if state == "paused" else ("..." if state == "thinking" else "Activo")
        self.status_label.setText(short)
        self._resize_and_clamp()

    def set_zone_text(self, text: str) -> None:
        self.screen_btn.setToolTip(f"Zona actual: {text} (clic para cambiar monitor)")

    def set_think_mode(self, enabled: bool) -> None:
        self.think_btn.setText("Raz" if enabled else "Ráp")

    def set_model_label(self, model_name: str) -> None:
        short = model_name.split(":")[-1] if ":" in model_name else model_name[:5]
        self.model_btn.setText(short)
        self.model_btn.setToolTip(f"Modelo activo: {model_name} (clic para alternar)")

    def flash_copied(self) -> None:
        prev = self.status_label.text()
        self.status_label.setText("Copiado")
        QTimer.singleShot(
            1200,
            lambda: self.status_label.setText("Activo")
            if self.status_label.text() == "Copiado"
            else None,
        )

    def set_results(self, items: list[SolvedItem], error: str | None = None) -> None:
        if self._collapsed:
            self.answer_box.setVisible(False)
            self._resize_and_clamp()
            return

        if error:
            self.answer_box.setText(f"err: {error[:55]}")
            self.answer_box.setVisible(True)
            self._resize_and_clamp()
            return

        if not items:
            self.answer_box.setText("")
            self.answer_box.setVisible(False)
            self._resize_and_clamp()
            return

        # Show concise answer text quietly (especially useful for open questions without options)
        parts = [f"• {it.answer}" for it in items if it.answer]
        if parts:
            self.answer_box.setText("  ".join(parts))
            self.answer_box.setVisible(True)
        else:
            self.answer_box.setVisible(False)
        self._resize_and_clamp()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            self.move(new_pos)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_offset is not None:
            self._drag_offset = None
            if not self.ensure_on_screen(emit_if_moved=True):
                pos = self.pos()
                self.position_changed.emit(pos.x(), pos.y())
