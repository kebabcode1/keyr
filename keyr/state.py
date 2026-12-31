"""Lightweight local checkpoint persistence for resuming interrupted typing sessions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path


@dataclass(slots=True)
class Checkpoint:
    """Saved state of an unfinished typing session."""

    text: str
    index: int
    source_label: str
    persona_name: str
    wpm: float
    typo_enabled: bool
    typo_rate: float
    common_misspell_rate: float
    pause_scale: float
    scale_typos_with_speed: bool
    focus_guard: bool
    saved_at: str
    text_hash: str

    @property
    def remaining(self) -> int:
        return max(0, len(self.text) - self.index)

    @property
    def percent_done(self) -> float:
        if not self.text:
            return 0.0
        return min(100.0, (self.index / len(self.text)) * 100.0)


def data_dir() -> Path:
    """Return the app data folder, adopting the one from before the rename to Keyr."""
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    current = base / "Keyr"
    legacy = base / "GhostType"
    if not current.exists() and legacy.is_dir():
        try:
            legacy.rename(current)
        except OSError:
            return legacy
    return current


def default_checkpoint_path() -> Path:
    return data_dir() / "checkpoint.json"


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def save_checkpoint(
    *,
    text: str,
    index: int,
    source_label: str,
    persona_name: str,
    wpm: float,
    typo_enabled: bool,
    typo_rate: float,
    common_misspell_rate: float,
    pause_scale: float,
    scale_typos_with_speed: bool,
    focus_guard: bool,
    path: Path | None = None,
) -> Checkpoint | None:
    """Save a checkpoint if typing stopped mid-text. Returns None if nothing left."""
    if not text or index <= 0 or index >= len(text):
        return None
    target = path or default_checkpoint_path()
    cp = Checkpoint(
        text=text,
        index=index,
        source_label=source_label,
        persona_name=persona_name,
        wpm=wpm,
        typo_enabled=typo_enabled,
        typo_rate=typo_rate,
        common_misspell_rate=common_misspell_rate,
        pause_scale=pause_scale,
        scale_typos_with_speed=scale_typos_with_speed,
        focus_guard=focus_guard,
        saved_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        text_hash=_hash_text(text),
    )
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(cp), ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return None
    return cp


def load_checkpoint(path: Path | None = None) -> Checkpoint | None:
    """Load the saved checkpoint, or None if missing/corrupt/finished."""
    target = path or default_checkpoint_path()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        cp = Checkpoint(**data)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if not cp.text or cp.index <= 0 or cp.index >= len(cp.text):
        return None
    return cp


def clear_checkpoint(path: Path | None = None) -> None:
    """Remove any saved checkpoint file."""
    target = path or default_checkpoint_path()
    try:
        if target.is_file():
            target.unlink()
    except OSError:
        pass


def default_prefs_path() -> Path:
    return data_dir() / "prefs.json"


def write_json(target: Path, data: object) -> bool:
    """Write ``data`` as JSON. Returns False if the file can't be written."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return False
    return True


def read_json(target: Path) -> object | None:
    """Return the parsed file, or None if it is missing or corrupt."""
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_prefs(prefs: dict, path: Path | None = None) -> None:
    """Merge ``prefs`` into the saved preferences."""
    target = path or default_prefs_path()
    write_json(target, {**load_prefs(target), **prefs})


def load_prefs(path: Path | None = None) -> dict:
    """Load persisted preferences, or an empty dict if missing/corrupt."""
    data = read_json(path or default_prefs_path())
    return data if isinstance(data, dict) else {}
