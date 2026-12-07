from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = APP_DIR / "settings.json"


@dataclass
class AppConfig:
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3:14b"
    think_mode: bool = False
    poll_interval_ms: int = 180
    settle_ticks: int = 2
    motion_threshold: float = 1.8
    change_threshold: float = 1.1
    # Logical region [x, y, width, height] or None for full primary screen
    watch_region: list[int] | None = None
    hud_pos: list[int] | None = None

    @classmethod
    def load(cls) -> "AppConfig":
        if SETTINGS_PATH.exists():
            try:
                data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
                valid_keys = {f for f in cls.__dataclass_fields__}
                filtered = {k: v for k, v in data.items() if k in valid_keys}
                return cls(**filtered)
            except Exception:
                pass
        return cls()

    def save(self) -> None:
        try:
            SETTINGS_PATH.write_text(
                json.dumps(asdict(self), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
