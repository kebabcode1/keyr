"""Keyboard backend for test runs: types into a buffer instead of a real window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import threading
import time

from .typing_engine import TypingConfig
from .win_input import KeyboardBackend


class PreviewKeyboard:
    """Collects keystrokes in memory. Hotkeys still come from the real keyboard."""

    def __init__(
        self,
        real: KeyboardBackend,
        on_change: Callable[[str], None] | None = None,
        tail: int = 4000,
    ) -> None:
        self._real = real
        self._on_change = on_change
        self._tail = tail
        self._buffer: list[str] = []
        self._lock = threading.Lock()

    @property
    def text(self) -> str:
        with self._lock:
            return "".join(self._buffer)

    def _changed(self) -> None:
        if self._on_change is not None:
            with self._lock:
                recent = "".join(self._buffer[-self._tail :])
            self._on_change(recent)

    def type_char(self, ch: str, hold_seconds: float = 0.04) -> None:
        time.sleep(max(0.0, hold_seconds))
        with self._lock:
            self._buffer.append(ch)
        self._changed()

    def press_backspace(self, hold_seconds: float = 0.04) -> None:
        time.sleep(max(0.0, hold_seconds))
        with self._lock:
            if self._buffer:
                self._buffer.pop()
        self._changed()

    def press_key(self, vk: int, hold_seconds: float = 0.04, shift: bool = False) -> None:
        """Ignored: test runs use the plain format, which needs no extra keys."""

    def get_foreground_window(self) -> tuple[int, str]:
        return (1, "Keyr test run")

    def is_own_window(self, hwnd: int) -> bool:
        return False

    def focus_window(self, hwnd: int) -> None:
        """Nothing to focus: the buffer is always the target."""

    def is_key_down(self, vk_code: int) -> bool:
        return self._real.is_key_down(vk_code)


def preview_config(config: TypingConfig) -> TypingConfig:
    """Settings for a test run: same typing feel, no countdown or window rules."""
    return replace(config, start_delay=0.0, focus_guard=False, format_profile="plain")
