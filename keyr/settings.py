"""Validation shared by everything that changes a ``TypingConfig``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields
import math

from .formats import FORMAT_PROFILES
from .typing_engine import TypingConfig
from .win_input import HOTKEY_VKS

LIMITS: dict[str, tuple[float, float]] = {
    "wpm": (15.0, 180.0),
    "typo_rate": (0.0, 0.15),
    "common_misspell_rate": (0.0, 0.65),
    "pause_scale": (0.0, 3.0),
    "start_delay": (0.0, 30.0),
    "burst_variance": (0.0, 3.0),
    "thinking_chance": (0.0, 1.0),
    "default_pause_seconds": (0.1, 600.0),
}

CHOICES: dict[str, tuple[str, ...]] = {
    "format_profile": tuple(FORMAT_PROFILES),
    "pause_key": tuple(HOTKEY_VKS),
    "stop_key": tuple(HOTKEY_VKS),
}

# Saved by either front end and used by both.
SHARED_FIELDS = ("format_profile", "pause_key", "stop_key", "esc_stops")


def apply_settings(config: TypingConfig, values: Mapping[str, object]) -> set[str]:
    """Update ``config`` in place from untrusted values; return the changed field names.

    Unknown names and unusable values are ignored, and numbers are clamped.
    """
    before = {f.name: getattr(config, f.name) for f in fields(config)}
    for name in before.keys() & values.keys():
        value = values[name]
        if name in LIMITS:
            try:
                number = float(value)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if math.isfinite(number):
                low, high = LIMITS[name]
                setattr(config, name, max(low, min(high, number)))
        elif name in CHOICES:
            if value in CHOICES[name]:
                setattr(config, name, value)
        else:
            setattr(config, name, bool(value))

    if config.pause_key == config.stop_key:
        config.pause_key, config.stop_key = before["pause_key"], before["stop_key"]
    return {name for name, old in before.items() if getattr(config, name) != old}
