from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import sys
import threading
import time

from PyQt6.QtCore import QPoint, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication

from ai_client import AnalysisResult, OllamaAnalyzer, SolvedItem
from config import AppConfig
from ocr_engine import MonitorInfo, OcrBlock, ScreenCapture, ScreenOcrEngine, list_monitors
from overlay_ui import (
    FloatingHUD,
    GlobalHotkeyFilter,
    HOTKEY_COPY_ANSWER,
    HOTKEY_FORCE_SCAN,
    HOTKEY_SELECT_REGION,
    HOTKEY_TOGGLE_HUD,
    HOTKEY_TOGGLE_PAUSE,
    HighlightOverlay,
    RegionSelector,
    broadcast_show_hud,
    clamp_point_to_screens,
)

ERROR_ALREADY_EXISTS = 183
SINGLE_INSTANCE_MUTEX_NAME = "Local\\AsistentePantallaIA_SingleInstance_v1"
_INSTANCE_MUTEX_HANDLE = None


def _acquire_single_instance_lock() -> bool:
    """Evita múltiples instancias ocultas de pythonw.exe; si ya está abierto, pide mostrar su HUD."""
    global _INSTANCE_MUTEX_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        create_mutex = kernel32.CreateMutexW
        create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        create_mutex.restype = wintypes.HANDLE
        get_last_error = kernel32.GetLastError
        get_last_error.argtypes = []
        get_last_error.restype = wintypes.DWORD

        handle = create_mutex(None, False, SINGLE_INSTANCE_MUTEX_NAME)
        if not handle:
            return True
        if get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(wintypes.HANDLE(handle))
            return False
        _INSTANCE_MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def _region_intersects_monitors(rect: tuple[int, int, int, int], monitors: list[MonitorInfo]) -> bool:
    rx, ry, rw, rh = rect
    if rw < 20 or rh < 20:
        return False
    for m in monitors:
        ix1 = max(rx, m.left)
        iy1 = max(ry, m.top)
        ix2 = min(rx + rw, m.left + m.width)
        iy2 = min(ry + rh, m.top + m.height)
        if (ix2 - ix1) >= 40 and (iy2 - iy1) >= 30:
            return True
    return False


def _enable_dpi_awareness() -> None:
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _text_fingerprint(blocks: list[OcrBlock]) -> str:
    joined = " | ".join(b.text.strip().lower() for b in blocks if b.text.strip())
    return re.sub(r"\s+", " ", joined).strip()


class ScreenWatcherThread(QThread):
    status_changed = pyqtSignal(str, str, float)  # state, text, elapsed_ms
    highlights_updated = pyqtSignal(list)         # list[SolvedItem]
    highlights_cleared = pyqtSignal()
    results_updated = pyqtSignal(list, object)    # list[SolvedItem], error_or_None

    def __init__(self, config: AppConfig, initial_rect: tuple[int, int, int, int]) -> None:
        super().__init__()
        self.config = config
        self._lock = threading.Lock()
        self._running = True
        self._paused = False
        self._force_scan = True
        self._think_mode = bool(config.think_mode)
        self._model_name = config.model
        self._model_changed = False
        self._watch_rect = initial_rect
        self._state_epoch = 0

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = paused
            self._state_epoch += 1
            if not paused:
                self._force_scan = True

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def set_watch_rect(self, rect: tuple[int, int, int, int]) -> None:
        with self._lock:
            self._watch_rect = rect
            self._force_scan = True
            self._state_epoch += 1

    def set_think_mode(self, enabled: bool) -> None:
        with self._lock:
            self._think_mode = enabled
            self._force_scan = True
            self._state_epoch += 1

    def set_model_name(self, model_name: str) -> None:
        with self._lock:
            self._model_name = model_name
            self._model_changed = True
            self._force_scan = True
            self._state_epoch += 1

    def request_force_scan(self) -> None:
        with self._lock:
            self._force_scan = True
            self._state_epoch += 1

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._state_epoch += 1

    def run(self) -> None:
        capture = ScreenCapture()
        self.status_changed.emit("thinking", "Iniciando OCR y cargando IA...", 0.0)

        try:
            ocr = ScreenOcrEngine()
        except Exception as exc:
            self.status_changed.emit("error", "Error al iniciar OCR", 0.0)
            self.results_updated.emit([], f"No se pudo cargar OCR: {exc}")
            return

        ai = OllamaAnalyzer(base_url=self.config.ollama_url, model=self.config.model)
        ok, msg = ai.check_connection()
        if not ok:
            self.status_changed.emit("error", "Ollama no disponible", 0.0)
            self.results_updated.emit([], msg)
        else:
            self.status_changed.emit("thinking", f"Cargando {self.config.model} en VRAM...", 0.0)
            ai.warmup()
            self.status_changed.emit("watching", "Vigilando en tiempo real", 0.0)

        prev_sig = None
        last_analyzed_sig = None
        last_fingerprint = ""
        last_result: AnalysisResult | None = None
        stable_count = 0
        highlights_visible = False

        try:
            while True:
                with self._lock:
                    if not self._running:
                        break
                    paused = self._paused
                    rect = self._watch_rect
                    think_mode = self._think_mode
                    force = self._force_scan
                    model_changed = self._model_changed
                    new_model = self._model_name
                    epoch = self._state_epoch
                    if force:
                        self._force_scan = False
                    if model_changed:
                        self._model_changed = False

                if model_changed and ai.model != new_model:
                    ai.model = new_model
                    self.status_changed.emit("thinking", f"Cargando {new_model}...", 0.0)
                    ai.warmup()
                    last_fingerprint = ""
                    last_analyzed_sig = None

                if paused:
                    if highlights_visible:
                        self.highlights_cleared.emit()
                        highlights_visible = False
                    self.status_changed.emit("paused", "En pausa (F8 para reanudar)", 0.0)
                    time.sleep(0.20)
                    continue

                try:
                    rgb = capture.grab_rgb(rect)
                except Exception:
                    time.sleep(0.25)
                    continue

                sig = capture.signature(rgb)
                diff_prev = capture.diff(sig, prev_sig)
                diff_analyzed = capture.diff(sig, last_analyzed_sig)
                prev_sig = sig

                # Clear stale highlight immediately when screen content moves/changes
                if highlights_visible and diff_analyzed > self.config.change_threshold:
                    self.highlights_cleared.emit()
                    highlights_visible = False

                should_analyze = False
                if force:
                    should_analyze = True
                    stable_count = 0
                elif diff_analyzed > self.config.change_threshold:
                    if diff_prev <= self.config.motion_threshold:
                        stable_count += 1
                    else:
                        stable_count = 0
                    if stable_count >= self.config.settle_ticks:
                        should_analyze = True
                        stable_count = 0
                else:
                    stable_count = 0

                if not should_analyze:
                    time.sleep(self.config.poll_interval_ms / 1000.0)
                    continue

                # Run OCR on settled frame
                if highlights_visible:
                    self.highlights_cleared.emit()
                    highlights_visible = False

                t_ocr = time.perf_counter()
                blocks = ocr.extract_blocks(rgb, origin=(rect[0], rect[1]))
                ocr_ms = (time.perf_counter() - t_ocr) * 1000.0

                with self._lock:
                    if not self._running or self._paused or self._state_epoch != epoch:
                        continue

                fp = _text_fingerprint(blocks)

                if not blocks or len(fp) < 5:
                    last_analyzed_sig = sig
                    last_fingerprint = fp
                    last_result = None
                    self.highlights_cleared.emit()
                    highlights_visible = False
                    self.results_updated.emit([], None)
                    self.status_changed.emit("watching", "Activo", ocr_ms)
                    continue

                # Avoid re-calling Ollama ONLY if exact same OCR text AND positions have not changed
                if not force and fp == last_fingerprint and last_result is not None:
                    last_analyzed_sig = sig
                    if last_result.has_questions:
                        self.highlights_updated.emit(last_result.items)
                        highlights_visible = any(
                            bool(it.bboxes or it.write_pos) for it in last_result.items
                        )
                    continue

                self.status_changed.emit("thinking", "...", 0.0)
                res = ai.analyze_blocks(blocks, think_mode=think_mode)

                with self._lock:
                    if not self._running or self._paused or self._state_epoch != epoch:
                        continue

                # Solo descartar si cambió gran cantidad de texto real (ej. cambio completo de página),
                # nunca por mover el ratón o efectos hover.
                try:
                    post_rgb = capture.grab_rgb(rect)
                    post_sig = capture.signature(post_rgb)
                    if capture.diff(post_sig, sig) > 6.5:
                        last_analyzed_sig = None
                        last_fingerprint = ""
                        last_result = None
                        self.highlights_cleared.emit()
                        highlights_visible = False
                        continue
                except Exception:
                    pass

                last_analyzed_sig = sig
                last_fingerprint = fp
                last_result = res
                total_ms = ocr_ms + res.elapsed_ms

                if res.error:
                    self.highlights_cleared.emit()
                    highlights_visible = False
                    self.results_updated.emit([], res.error)
                    self.status_changed.emit("error", "Error", total_ms)
                elif res.has_questions:
                    self.highlights_updated.emit(res.items)
                    highlights_visible = any(
                        bool(it.bboxes or it.write_pos) for it in res.items
                    )
                    self.results_updated.emit(res.items, None)
                    self.status_changed.emit("watching", "Listo", total_ms)
                else:
                    self.highlights_cleared.emit()
                    highlights_visible = False
                    self.results_updated.emit([], None)
                    self.status_changed.emit("watching", "Activo", total_ms)

        finally:
            capture.close()
            ai.close()


class AssistantController:
    def __init__(self, app: QApplication) -> None:
        self.app = app
        self.config = AppConfig.load()
        self.monitors: list[MonitorInfo] = list_monitors()
        self._monitor_idx = 0
        self._latest_items: list[SolvedItem] = []

        self.overlay = HighlightOverlay()
        self.selector = RegionSelector()
        self.hud = FloatingHUD()

        # Determine initial watch region (fall back to primary monitor if saved region is off-screen)
        saved_rect: tuple[int, int, int, int] | None = None
        if self.config.watch_region and len(self.config.watch_region) == 4:
            candidate = tuple(int(v) for v in self.config.watch_region)
            if _region_intersects_monitors(candidate, self.monitors):
                saved_rect = candidate
            else:
                self.config.watch_region = None
                self.config.save()

        if saved_rect is not None:
            initial_rect = saved_rect
            self.overlay.set_custom_region_outline(initial_rect)
            self.hud.set_zone_text(f"Región ({initial_rect[2]}x{initial_rect[3]})")
        else:
            mon = self.monitors[0]
            initial_rect = (mon.left, mon.top, mon.width, mon.height)
            self.overlay.set_custom_region_outline(None)
            self.hud.set_zone_text(mon.label)

        self.hud.set_think_mode(self.config.think_mode)
        self.hud.set_model_label(self.config.model)
        self.hud.adjustSize()

        # Position HUD at top-right of primary screen (or saved position clamped to connected screens)
        if self.config.hud_pos and len(self.config.hud_pos) == 2:
            raw_pt = QPoint(int(self.config.hud_pos[0]), int(self.config.hud_pos[1]))
            safe_pt = clamp_point_to_screens(raw_pt, self.hud.size())
            self.hud.move(safe_pt)
            if [safe_pt.x(), safe_pt.y()] != self.config.hud_pos:
                self.config.hud_pos = [safe_pt.x(), safe_pt.y()]
                self.config.save()
        else:
            self._place_hud_default(save=False)

        self.worker = ScreenWatcherThread(self.config, initial_rect)
        self._connect_signals()
        self._connect_screen_signals()

        # Global Windows hotkeys (work while browser is focused)
        self.hotkey_filter = GlobalHotkeyFilter(self._on_global_hotkey, self.reveal_hud)
        self.hotkey_filter.register_all()
        self.app.installNativeEventFilter(self.hotkey_filter)

    def _connect_signals(self) -> None:
        self.worker.status_changed.connect(self.hud.set_status)
        self.worker.highlights_updated.connect(self.overlay.set_highlights)
        self.worker.highlights_cleared.connect(self.overlay.clear_highlights)
        self.worker.results_updated.connect(self._on_results_updated)

        self.hud.toggle_hud_requested.connect(self.toggle_hud_visibility)
        self.hud.toggle_pause_requested.connect(self.toggle_pause)
        self.hud.select_region_requested.connect(self.start_region_selection)
        self.hud.cycle_monitor_requested.connect(self.cycle_full_monitor)
        self.hud.force_scan_requested.connect(self.force_scan)
        self.hud.copy_answer_requested.connect(self.copy_latest_answer)
        self.hud.toggle_think_requested.connect(self.toggle_think_mode)
        self.hud.cycle_model_requested.connect(self.cycle_model)
        self.hud.quit_requested.connect(self.shutdown)
        self.hud.position_changed.connect(self._on_hud_moved)

        self.selector.region_selected.connect(self._on_region_selected)
        self.selector.cancelled.connect(self._on_region_cancelled)

    def _connect_screen_signals(self) -> None:
        self.app.screenAdded.connect(self._on_screen_added)
        self.app.screenRemoved.connect(lambda _scr: self._on_screens_changed())
        for scr in self.app.screens():
            scr.geometryChanged.connect(lambda _rect: self._on_screens_changed())
            scr.availableGeometryChanged.connect(lambda _rect: self._on_screens_changed())

    def _on_screen_added(self, scr) -> None:
        scr.geometryChanged.connect(lambda _rect: self._on_screens_changed())
        scr.availableGeometryChanged.connect(lambda _rect: self._on_screens_changed())
        self._on_screens_changed()

    def _on_screens_changed(self) -> None:
        self.monitors = list_monitors()
        self.overlay.sync_geometry()
        if self.hud.isVisible():
            self.hud.ensure_on_screen()

    def _place_hud_default(self, save: bool = True) -> None:
        prim = self.app.primaryScreen() or (self.app.screens()[0] if self.app.screens() else None)
        if prim:
            geo = prim.availableGeometry()
            self.hud.adjustSize()
            pt = clamp_point_to_screens(
                QPoint(geo.left() + geo.width() - self.hud.width() - 20, geo.top() + 12),
                self.hud.size(),
            )
            self.hud.move(pt)
            if save:
                self.config.hud_pos = [pt.x(), pt.y()]
                self.config.save()

    def reveal_hud(self) -> None:
        """Trae la barra flotante de vuelta a la esquina superior derecha si se vuelve a ejecutar el lanzador."""
        self.hud.expand()
        self._place_hud_default(save=True)
        self.hud.show()
        self.hud.raise_()

    def start(self) -> None:
        self.overlay.show()
        self.hud.show()
        self.hud.ensure_on_screen()
        self.hud.raise_()
        self.worker.start()

    def _on_results_updated(self, items: list[SolvedItem], error: object) -> None:
        self._latest_items = list(items) if items else []
        self.hud.set_results(items, error if isinstance(error, str) else None)

    def _on_global_hotkey(self, hk_id: int) -> None:
        if hk_id == HOTKEY_TOGGLE_HUD:
            self.toggle_hud_visibility()
        elif hk_id == HOTKEY_TOGGLE_PAUSE:
            self.toggle_pause()
        elif hk_id == HOTKEY_FORCE_SCAN:
            self.force_scan()
        elif hk_id == HOTKEY_SELECT_REGION:
            self.start_region_selection()
        elif hk_id == HOTKEY_COPY_ANSWER:
            self.copy_latest_answer()

    def toggle_hud_visibility(self) -> None:
        if self.hud.isVisible():
            self.hud.hide()
        else:
            self.hud.show()
            self.hud.ensure_on_screen()
            self.hud.raise_()

    def copy_latest_answer(self) -> None:
        if not self._latest_items:
            return
        # Priorizar respuestas de preguntas abiertas para escribir; si no hay, copiar la opción activa
        open_texts = [
            (it.copy_text or it.answer).strip()
            for it in self._latest_items
            if not it.bboxes and (it.copy_text or it.answer).strip()
        ]
        if open_texts:
            text = "\n".join(open_texts)
        else:
            all_texts = [
                (it.copy_text or it.answer).strip()
                for it in self._latest_items
                if (it.copy_text or it.answer).strip()
            ]
            text = "\n".join(all_texts)

        if text:
            self.app.clipboard().setText(text)
            self.hud.flash_copied()

    def toggle_pause(self) -> None:
        new_paused = not self.worker.is_paused()
        self.worker.set_paused(new_paused)
        if new_paused:
            self.overlay.clear_highlights()
            self.hud.set_status("paused", "En pausa (F8 para reanudar)")
        else:
            self.hud.set_status("watching", "Reanudando vigilancia...")

    def start_region_selection(self) -> None:
        self._was_paused_before_select = self.worker.is_paused()
        self.worker.set_paused(True)
        self.overlay.clear_highlights()
        self.selector.start_selection()

    def _on_region_selected(self, phys_rect: tuple[int, int, int, int]) -> None:
        self.config.watch_region = list(phys_rect)
        self.config.save()
        self.overlay.set_custom_region_outline(phys_rect)
        self.hud.set_zone_text(f"Región ({phys_rect[2]}x{phys_rect[3]})")
        self.worker.set_watch_rect(phys_rect)
        self.worker.set_paused(False)

    def _on_region_cancelled(self) -> None:
        if not getattr(self, "_was_paused_before_select", False):
            self.worker.set_paused(False)

    def cycle_full_monitor(self) -> None:
        self.monitors = list_monitors()
        if self.config.watch_region is not None:
            self._monitor_idx = 0
        else:
            self._monitor_idx = (self._monitor_idx + 1) % len(self.monitors)
        mon = self.monitors[self._monitor_idx]
        rect = (mon.left, mon.top, mon.width, mon.height)
        self.config.watch_region = None
        self.config.save()
        self.overlay.clear_highlights()
        self.overlay.set_custom_region_outline(None)
        self.hud.set_zone_text(mon.label)
        self.worker.set_watch_rect(rect)
        if self.worker.is_paused():
            self.worker.set_paused(False)

    def force_scan(self) -> None:
        if self.worker.is_paused():
            self.worker.set_paused(False)
        self.overlay.clear_highlights()
        self.worker.request_force_scan()

    def toggle_think_mode(self) -> None:
        self.config.think_mode = not self.config.think_mode
        self.config.save()
        self.hud.set_think_mode(self.config.think_mode)
        self.worker.set_think_mode(self.config.think_mode)

    def cycle_model(self) -> None:
        tmp = OllamaAnalyzer(base_url=self.config.ollama_url, model=self.config.model)
        try:
            models = tmp.list_models()
        except Exception:
            models = []
        finally:
            tmp.close()
        if len(models) < 2:
            return
        cur_idx = models.index(self.config.model) if self.config.model in models else -1
        next_model = models[(cur_idx + 1) % len(models)]
        self.config.model = next_model
        self.config.save()
        self.hud.set_model_label(next_model)
        self.overlay.clear_highlights()
        self.worker.set_model_name(next_model)

    def _on_hud_moved(self, x: int, y: int) -> None:
        self.config.hud_pos = [x, y]
        self.config.save()

    def shutdown(self) -> None:
        self.hotkey_filter.unregister_all()
        self.overlay.hide()
        self.selector.hide()
        self.hud.hide()
        self.worker.stop()
        self.worker.wait(3000)
        self.app.quit()


def main() -> None:
    _enable_dpi_awareness()
    if not _acquire_single_instance_lock():
        broadcast_show_hud()
        sys.exit(0)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    controller = AssistantController(app)
    controller.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
