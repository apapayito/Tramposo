from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import cv2
import mss
import numpy as np
from rapidocr import RapidOCR

# Silence verbose RapidOCR startup/info logs
logging.getLogger("RapidOCR").setLevel(logging.WARNING)

OPTION_START_RE = re.compile(
    r"^([A-Ha-h][\)\.\:\-]|[\(\[][A-Ha-h0-9][\)\]]|[0-9]{1,2}[\)\.]|[•○●▪▫□☑✓])\s*"
)


@dataclass
class MonitorInfo:
    mss_index: int
    label: str
    left: int
    top: int
    width: int
    height: int
    is_primary: bool


@dataclass
class OcrBlock:
    id: int
    text: str
    bbox: tuple[int, int, int, int]  # Global screen (x, y, width, height)
    score: float = 1.0


def list_monitors() -> list[MonitorInfo]:
    with mss.MSS() as sct:
        result: list[MonitorInfo] = []
        for idx, mon in enumerate(sct.monitors[1:], start=1):
            is_prim = bool(mon.get("is_primary", idx == 1))
            tag = "Principal" if is_prim else f"Monitor {idx}"
            label = f"{tag} ({mon['width']}x{mon['height']})"
            result.append(
                MonitorInfo(
                    mss_index=idx,
                    label=label,
                    left=int(mon["left"]),
                    top=int(mon["top"]),
                    width=int(mon["width"]),
                    height=int(mon["height"]),
                    is_primary=is_prim,
                )
            )
        # Put primary monitor first
        result.sort(key=lambda m: (not m.is_primary, m.mss_index))
        return result


class ScreenCapture:
    """Captura rápida en RAM usando MSS (sin guardar archivos en disco)."""

    def __init__(self) -> None:
        self._sct: mss.base.MSSBase | None = None

    def _ensure_sct(self) -> mss.base.MSSBase:
        if self._sct is None:
            self._sct = mss.MSS()
        return self._sct

    def grab_rgb(self, rect: tuple[int, int, int, int]) -> np.ndarray:
        left, top, width, height = rect
        sct = self._ensure_sct()
        shot = sct.grab(
            {
                "left": int(left),
                "top": int(top),
                "width": max(10, int(width)),
                "height": max(10, int(height)),
            }
        )
        # MSS returns BGRA; convert directly to RGB in RAM
        bgra = np.asarray(shot, dtype=np.uint8)
        return cv2.cvtColor(bgra, cv2.COLOR_BGRA2RGB)

    @staticmethod
    def signature(rgb: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        small = cv2.resize(gray, (240, 135), interpolation=cv2.INTER_AREA)
        return small.astype(np.float32)

    @staticmethod
    def diff(sig_a: np.ndarray | None, sig_b: np.ndarray | None) -> float:
        if sig_a is None or sig_b is None or sig_a.shape != sig_b.shape:
            return 999.0
        adiff = np.abs(sig_a - sig_b)
        # Ignorar variaciones suaves de brillo (< 36 niveles de gris) causadas por pasar el ratón (hover)
        # sobre tarjetas u opciones; el cambio real de texto produce saltos de 90 a 240 niveles.
        text_diff = np.where(adiff < 36.0, 0.0, adiff)
        mean_d = float(np.mean(text_diff))
        flat = text_diff.ravel()
        top_k = min(16, flat.size)
        local_d = float(np.mean(np.partition(flat, -top_k)[-top_k:])) * 0.22
        return max(mean_d, local_d)

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None


class ScreenOcrEngine:
    """Motor OCR local en CPU (PP-OCRv6 Español) con 0 consumo de VRAM."""

    def __init__(self) -> None:
        self._engine = RapidOCR(
            params={
                "Rec.lang_type": "es",
                "Global.use_cls": False,
            }
        )

    def extract_blocks(
        self,
        rgb: np.ndarray,
        origin: tuple[int, int] = (0, 0),
    ) -> list[OcrBlock]:
        ox, oy = origin
        h, w = rgb.shape[:2]

        raw_items: list[dict] = []

        if h > 720:
            # Dividir pantallas altas (ej. 1080p completo) en 2 franjas horizontales con solapamiento
            # evita que el detector reduzca la resolución y pierda opciones cortas como "A) 10".
            mid = h // 2
            bands = [(0, min(h, mid + 50)), (max(0, mid - 50), h)]
            for y_off, y_end in bands:
                sub = rgb[y_off:y_end, :]
                if float(np.std(sub)) < 1.0:
                    continue
                for it in self._ocr_single_region(sub, scale=1.0):
                    it["y"] += y_off
                    raw_items.append(it)
            raw_items = self._dedup_overlapping(raw_items)
        else:
            scale = 1.5 if max(h, w) < 500 else 1.0
            raw_items = self._ocr_single_region(rgb, scale=scale)

        if not raw_items:
            return []

        merged = self._group_and_merge(raw_items)
        blocks: list[OcrBlock] = []
        for idx, item in enumerate(merged):
            blocks.append(
                OcrBlock(
                    id=idx,
                    text=item["text"],
                    bbox=(
                        ox + item["x"],
                        oy + item["y"],
                        item["w"],
                        item["h"],
                    ),
                    score=item["score"],
                )
            )
        return blocks

    def _ocr_single_region(self, rgb: np.ndarray, scale: float = 1.0) -> list[dict]:
        work_img = rgb
        if scale != 1.0:
            h, w = rgb.shape[:2]
            work_img = cv2.resize(
                rgb,
                (int(w * scale), int(h * scale)),
                interpolation=cv2.INTER_CUBIC,
            )

        out = self._engine(work_img, use_cls=False)
        if out is None or out.boxes is None or out.txts is None:
            return []

        items: list[dict] = []
        scores = out.scores if out.scores is not None else [1.0] * len(out.txts)
        for box, txt, score in zip(out.boxes, out.txts, scores):
            clean = (txt or "").strip()
            if not clean or float(score) < 0.40:
                continue
            xs = box[:, 0] / scale
            ys = box[:, 1] / scale
            x1 = int(round(float(np.min(xs))))
            y1 = int(round(float(np.min(ys))))
            x2 = int(round(float(np.max(xs))))
            y2 = int(round(float(np.max(ys))))
            items.append(
                {
                    "text": clean,
                    "x": x1,
                    "y": y1,
                    "w": max(4, x2 - x1),
                    "h": max(4, y2 - y1),
                    "score": float(score),
                }
            )
        return items

    @staticmethod
    def _dedup_overlapping(items: list[dict]) -> list[dict]:
        kept: list[dict] = []
        for it in sorted(items, key=lambda d: -d["score"]):
            cx = it["x"] + it["w"] * 0.5
            cy = it["y"] + it["h"] * 0.5
            dup = False
            for k in kept:
                kcx = k["x"] + k["w"] * 0.5
                kcy = k["y"] + k["h"] * 0.5
                if abs(cy - kcy) <= max(10, min(it["h"], k["h"]) * 0.6) and abs(cx - kcx) <= max(20, min(it["w"], k["w"]) * 0.5):
                    dup = True
                    break
            if not dup:
                kept.append(it)
        return kept

    @staticmethod
    def _group_and_merge(items: list[dict]) -> list[dict]:
        """Ordena de arriba a abajo y de izquierda a derecha, uniendo fragmentos de la misma frase pero separando opciones."""
        items = sorted(items, key=lambda it: (it["y"] + it["h"] * 0.5, it["x"]))
        rows: list[list[dict]] = []

        for it in items:
            cy = it["y"] + it["h"] * 0.5
            placed = False
            for row in rows:
                rcy = sum(r["y"] + r["h"] * 0.5 for r in row) / len(row)
                avg_h = sum(r["h"] for r in row) / len(row)
                if abs(cy - rcy) <= max(10.0, avg_h * 0.55):
                    row.append(it)
                    placed = True
                    break
            if not placed:
                rows.append([it])

        merged_all: list[dict] = []
        for row in rows:
            row.sort(key=lambda r: r["x"])
            cur = dict(row[0])
            for nxt in row[1:]:
                gap = nxt["x"] - (cur["x"] + cur["w"])
                max_merge_gap = max(18.0, min(cur["h"], nxt["h"]) * 0.95)
                starts_new_opt = bool(OPTION_START_RE.match(nxt["text"]))
                if gap <= max_merge_gap and not starts_new_opt:
                    x1 = min(cur["x"], nxt["x"])
                    y1 = min(cur["y"], nxt["y"])
                    x2 = max(cur["x"] + cur["w"], nxt["x"] + nxt["w"])
                    y2 = max(cur["y"] + cur["h"], nxt["y"] + nxt["h"])
                    cur = {
                        "text": f"{cur['text']} {nxt['text']}",
                        "x": x1,
                        "y": y1,
                        "w": x2 - x1,
                        "h": y2 - y1,
                        "score": min(cur["score"], nxt["score"]),
                    }
                else:
                    merged_all.append(cur)
                    cur = dict(nxt)
            merged_all.append(cur)

        return merged_all
