from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from ocr_engine import OcrBlock


SYSTEM_PROMPT = """Analiza los bloques OCR de la pantalla actual e identifica preguntas de cuestionarios o formularios.
Cada consulta es independiente. Formato de entrada: [ID] (y=POS) TEXTO

REGLAS:
1. Si NO hay preguntas en pantalla, responde: {"q": false, "items": []}
2. Si hay preguntas, responde {"q": true, "items": [...]} donde cada elemento tiene ESTE ORDEN:
   - "qid": entero con el ID del primer bloque del enunciado de la pregunta.
   - "r": razonamiento clave MUY conciso (máximo 12 palabras) verificando trampas, negaciones o ley/cálculo aplicable.
   - "a":
     * Si hay opciones para marcar (A/B/C/D, Verdadero/Falso): pon solo la letra y primeras palabras de la opción correcta (ej: "D. Permanecen afectos").
     * Si es PREGUNTA ABIERTA para escribir texto: redacta aquí la respuesta completa, clara y directa lista para pegar en el formulario.
   - "ids":
     * Si hay opciones para marcar: [ID] del primer bloque donde empieza la opción correcta en pantalla.
     * Si es PREGUNTA ABIERTA para escribir (sin opciones): pon [].
3. Nunca incluyas en "ids" el enunciado ni textos como "Tu respuesta", "Enviar" o "Siguiente".

Responde SOLO JSON válido."""

PLACEHOLDER_PATTERNS = re.compile(
    r"^(tu respuesta|escribe tu respuesta|escribe aqui|escribe aquí|respuesta corta|"
    r"texto de respuesta|ingresa tu respuesta|responde aqui|responde aquí|"
    r"your answer|type your answer|short answer|answer here)\b",
    re.IGNORECASE,
)

UI_BUTTON_PATTERNS = re.compile(
    r"^(enviar|siguiente|anterior|atras|atrás|borrar formulario|limpiar|comprobar|"
    r"submit|next|back|clear|obligatorio|\* obligatorio)$",
    re.IGNORECASE,
)

LEADING_RADIO_NOISE_RE = re.compile(r"^[○●◯□■▪▫•◦\(\)\[\]]+\s*")
OPT_PREFIX_RE = re.compile(r"^([a-h])[\)\.\:\-]\s*(.*)$", re.IGNORECASE)


def _clean_ocr_option(text: str) -> str:
    t = LEADING_RADIO_NOISE_RE.sub("", text.strip())
    t = re.sub(r"^[oO0]\s+(?=[A-Ha-h][\)\.\:\-])", "", t)
    return t.strip()


def _norm(text: str) -> str:
    text = _clean_ocr_option(text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip().lower()


def _split_opt_prefix(text: str) -> tuple[str, str]:
    normed = _norm(text)
    m = OPT_PREFIX_RE.match(normed)
    if m:
        return m.group(1).lower(), m.group(2).strip()
    return "", normed


def _strip_opt_prefix_preserve_case(text: str) -> str:
    cleaned = _clean_ocr_option(text)
    return OPT_PREFIX_RE.sub(r"\2", cleaned).strip() or cleaned


def _is_ui_or_placeholder(text: str) -> bool:
    t = text.strip()
    return bool(PLACEHOLDER_PATTERNS.search(t) or UI_BUTTON_PATTERNS.match(t))


@dataclass
class SolvedItem:
    question: str
    answer: str
    copy_text: str = ""
    matched_ids: list[int] = field(default_factory=list)
    bboxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    write_pos: tuple[int, int] | None = None


@dataclass
class AnalysisResult:
    has_questions: bool = False
    items: list[SolvedItem] = field(default_factory=list)
    elapsed_ms: float = 0.0
    error: str | None = None


class OllamaAnalyzer:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", model: str = "qwen3:14b"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._client = httpx.Client(timeout=httpx.Timeout(45.0, connect=4.0))

    def check_connection(self) -> tuple[bool, str]:
        try:
            models = self.list_models()
            if self.model in models or any(m.startswith(self.model.split(":")[0]) for m in models):
                return True, f"Conectado a Ollama ({self.model})"
            return False, f"Modelo '{self.model}' no encontrado. Disponibles: {', '.join(models)}"
        except Exception as exc:
            return False, f"No se pudo conectar con Ollama: {exc}"

    def list_models(self) -> list[str]:
        resp = self._client.get(f"{self.base_url}/api/tags")
        resp.raise_for_status()
        return [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]

    def warmup(self) -> None:
        """Carga el modelo en VRAM con num_ctx=2048."""
        try:
            self._client.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": "ok"}],
                    "stream": False,
                    "think": False,
                    "keep_alive": "30m",
                    "options": {
                        "num_ctx": 2048,
                        "num_predict": 1,
                        "temperature": 0.0,
                    },
                },
                timeout=90.0,
            )
        except Exception:
            pass

    def analyze_blocks(
        self,
        blocks: list["OcrBlock"],
        think_mode: bool = False,
    ) -> AnalysisResult:
        import time

        if not blocks:
            return AnalysisResult(has_questions=False)

        total_chars = sum(len(b.text.strip()) for b in blocks)
        if total_chars < 6:
            return AnalysisResult(has_questions=False)

        # Limitar ruido extremo si en pantalla completa hay > 45 bloques ajenos
        work_blocks = blocks[:55]
        lines_for_prompt = [f"[{b.id}] (y={b.bbox[1]}) {b.text}" for b in work_blocks]
        user_prompt = "\n".join(lines_for_prompt)

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "stream": False,
            "think": bool(think_mode),
            "format": "json",
            "keep_alive": "30m",
            "options": {
                "num_ctx": 2048,
                "temperature": 0.0,
                "num_predict": 900 if think_mode else 360,
            },
        }

        t0 = time.perf_counter()
        try:
            resp = self._client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "").strip()
            parsed = json.loads(content)
        except Exception as exc:
            return AnalysisResult(
                has_questions=False,
                elapsed_ms=(time.perf_counter() - t0) * 1000,
                error=str(exc),
            )

        elapsed_ms = (time.perf_counter() - t0) * 1000
        has_q = bool(parsed.get("q", parsed.get("has_questions", False)))
        if not has_q:
            return AnalysisResult(has_questions=False, elapsed_ms=elapsed_ms)

        block_map = {b.id: b for b in work_blocks}
        solved_items: list[SolvedItem] = []

        raw_items = parsed.get("items") or []
        for idx, raw in enumerate(raw_items):
            a_text = (raw.get("a") or raw.get("answer") or "").strip()
            q_id = raw.get("qid", raw.get("question_id", -1))
            if not a_text:
                continue

            q_block = block_map.get(q_id)
            q_text = q_block.text if q_block is not None else (raw.get("question") or "")
            q_y = q_block.bbox[1] if q_block is not None else 0

            next_q_y = 999999
            for next_raw in raw_items[idx + 1 :]:
                nid = next_raw.get("qid", next_raw.get("question_id", -1))
                nb = block_map.get(nid)
                if nb is not None and nb.bbox[1] > q_y:
                    next_q_y = nb.bbox[1]
                    break

            raw_ids_field = raw.get("ids") if "ids" in raw else raw.get("matched_ids")
            raw_ids = [mid for mid in (raw_ids_field or []) if isinstance(mid, int)]

            valid_ids = self._reconcile_matched_ids(
                answer_text=a_text,
                question_text=q_text,
                raw_ids=raw_ids,
                blocks=work_blocks,
                block_map=block_map,
                q_id=q_id,
                min_y=q_y - 18,
                max_y=next_q_y + 18,
            )

            bboxes = [block_map[i].bbox for i in valid_ids if i in block_map]
            write_pos: tuple[int, int] | None = None

            if not bboxes and a_text:
                write_pos = self._compute_write_position(
                    q_block=q_block,
                    blocks=work_blocks,
                    min_y=q_y,
                    max_y=next_q_y,
                )
                copy_val = a_text
            else:
                # Si el usuario pulsa F11 en opción múltiple, también copia el texto limpio
                if valid_ids and valid_ids[0] in block_map:
                    copy_val = _strip_opt_prefix_preserve_case(block_map[valid_ids[0]].text)
                else:
                    copy_val = _strip_opt_prefix_preserve_case(a_text)

            solved_items.append(
                SolvedItem(
                    question=q_text,
                    answer=a_text,
                    copy_text=copy_val,
                    matched_ids=valid_ids,
                    bboxes=bboxes,
                    write_pos=write_pos,
                )
            )

        return AnalysisResult(
            has_questions=bool(solved_items),
            items=solved_items,
            elapsed_ms=elapsed_ms,
        )

    @staticmethod
    def _compute_write_position(
        q_block: "OcrBlock | None",
        blocks: list["OcrBlock"],
        min_y: int,
        max_y: int,
    ) -> tuple[int, int] | None:
        for b in blocks:
            if min_y <= b.bbox[1] < max_y and PLACEHOLDER_PATTERNS.search(b.text.strip()):
                px, py, pw, ph = b.bbox
                return (px + pw + 18, py + max(0, (ph - 18) // 2))

        if q_block is not None:
            qx, qy, qw, qh = q_block.bbox
            return (qx + 12, qy + qh + 12)

        if blocks:
            bx, by, bw, bh = blocks[0].bbox
            return (bx + 12, by + bh + 12)
        return None

    @classmethod
    def _reconcile_matched_ids(
        cls,
        answer_text: str,
        question_text: str,
        raw_ids: list[int],
        blocks: list["OcrBlock"],
        block_map: dict[int, "OcrBlock"],
        q_id: int,
        min_y: int,
        max_y: int,
    ) -> list[int]:
        norm_q = _norm(question_text)
        ans_letter, ans_body = _split_opt_prefix(answer_text)
        norm_ans = _norm(answer_text)

        cleaned_llm_ids: list[int] = []
        for mid in raw_ids:
            if mid not in block_map or mid == q_id:
                continue
            cand = block_map[mid]
            ctext = cand.text.strip()
            if _is_ui_or_placeholder(ctext):
                continue
            if norm_q and _norm(ctext) == norm_q:
                continue
            cand_letter, _ = _split_opt_prefix(ctext)
            if ans_letter and cand_letter and cand_letter != ans_letter:
                continue
            cleaned_llm_ids.append(mid)

        # If LLM explicitly left ids=[] AND there is no option prefix (open question), respect []!
        if not raw_ids and not ans_letter:
            # Only match if an exact short option like "Verdadero"/"Falso" exists in blocks
            for b in blocks:
                if b.id != q_id and min_y <= b.bbox[1] <= max_y and _norm(b.text) == norm_ans:
                    return [b.id]
            return []

        text_matched = cls._find_blocks_by_answer(
            norm_ans=norm_ans,
            ans_letter=ans_letter,
            ans_body=ans_body,
            blocks=blocks,
            q_id=q_id,
            norm_q=norm_q,
            min_y=min_y,
            max_y=max_y,
        )

        if cleaned_llm_ids:
            return cleaned_llm_ids[:1]
        return text_matched[:1]

    @staticmethod
    def _find_blocks_by_answer(
        norm_ans: str,
        ans_letter: str,
        ans_body: str,
        blocks: list["OcrBlock"],
        q_id: int,
        norm_q: str,
        min_y: int,
        max_y: int,
    ) -> list[int]:
        if not norm_ans:
            return []
        candidates = [
            b
            for b in blocks
            if b.id != q_id
            and min_y <= b.bbox[1] <= max_y
            and not _is_ui_or_placeholder(b.text.strip())
            and _norm(b.text) != norm_q
        ]
        for b in candidates:
            if _norm(b.text) == norm_ans:
                return [b.id]

        if ans_letter:
            for b in candidates:
                bl, bb = _split_opt_prefix(b.text)
                if bl == ans_letter:
                    return [b.id]

        if ans_body and len(ans_body) >= 4:
            for b in candidates:
                _, bb = _split_opt_prefix(b.text)
                if bb == ans_body or bb.startswith(ans_body[:18]) or ans_body.startswith(bb[:18]):
                    return [b.id]

        return []

    def close(self) -> None:
        self._client.close()
