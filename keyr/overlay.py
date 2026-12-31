"""Keyr — Calm monochrome WebView2 desktop utility with 3 switchable layouts."""

from __future__ import annotations

import ctypes
from dataclasses import asdict
import json
from pathlib import Path
import sys
import threading

import pyperclip
import webview

from .formats import FORMAT_PROFILES
from .pause_tags import strip_pause_tags
from .personas import (
    CUSTOM_NAME,
    PERSONA_FIELDS,
    all_personas,
    apply_persona,
    delete_custom_persona,
    find_persona,
    save_custom_persona,
)
from .preview import PreviewKeyboard, preview_config
from .settings import apply_settings
from .state import (
    Checkpoint,
    clear_checkpoint,
    load_checkpoint,
    load_prefs,
    save_checkpoint,
    save_prefs,
)
from .typing_engine import (
    HumanTypingEngine,
    TypingConfig,
    TypingEvent,
    estimate_duration_seconds,
)
from .win_input import HOTKEY_VKS, WindowsKeyboard

VALID_LAYOUTS = ("minimal", "studio", "pill")


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    mins, rem = divmod(sec, 60)
    if mins >= 60:
        hrs, mins = divmod(mins, 60)
        return f"{hrs}h {mins:02d}m"
    if mins > 0:
        return f"{mins}m {rem:02d}s"
    return f"{rem}s"


def _ui_file(name: str) -> Path:
    """Resolve a file in ui/ both in dev and inside PyInstaller --onefile."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "keyr" / "ui" / name
    return Path(__file__).resolve().parent / "ui" / name


def _use_own_taskbar_icon() -> None:
    """Stop Windows grouping Keyr with, and showing the icon of, python.exe."""
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Keyr.Keyr")
    except (AttributeError, OSError):
        pass


def _get_screen_size() -> tuple[int, int]:
    if sys.platform == "win32":
        try:
            u = ctypes.windll.user32
            return (int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1)))
        except Exception:
            pass
    return (1920, 1080)


def _apply_win11_style(window_title: str) -> None:
    """Apply native Windows 11 rounded corners and dark mode."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, window_title)
        if not hwnd:
            return
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref)
        )
        dark = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)
        )
    except Exception:
        pass


class KeyrBridge:
    """Python API exposed to the calm monochrome WebView2 UI."""

    MINIMAL_SIZE = (490, 346)
    SETTINGS_SIZE = (490, 620)
    STUDIO_SIZE = (756, 508)
    PILL_SIZE = (452, 56)

    def __init__(
        self,
        initial_text: str | None = None,
        initial_wpm: float | None = None,
    ) -> None:
        self._window: webview.Window | None = None
        self._backend = WindowsKeyboard()
        self._engine = HumanTypingEngine(
            backend=self._backend,
            on_event=self._on_engine_event,
        )
        self._preview_engine: HumanTypingEngine | None = None

        prefs = load_prefs()
        saved_layout = prefs.get("layout", "minimal")
        self.layout: str = saved_layout if saved_layout in VALID_LAYOUTS else "minimal"
        self.settings_open: bool = False

        self.config = TypingConfig()
        apply_settings(self.config, prefs)
        if initial_wpm is not None:
            apply_settings(self.config, {"wpm": initial_wpm})
        name = str(prefs.get("persona_name", "Natural"))
        self.persona_name: str = name if find_persona(name) else CUSTOM_NAME
        self.initial_text = initial_text or ""
        self.source_label = "loaded" if initial_text else ""
        self.checkpoint: Checkpoint | None = load_checkpoint()
        self._active_text = ""
        self._lock = threading.Lock()

    def attach(self, window: webview.Window) -> None:
        self._window = window

    def _persist_prefs(self) -> None:
        save_prefs({
            **asdict(self.config),
            "layout": self.layout,
            "persona_name": self.persona_name,
        })

    def _target_window_rect(self) -> tuple[int, int, int, int]:
        sw, sh = _get_screen_size()
        if self.layout == "pill" and not self.settings_open:
            w, h = self.PILL_SIZE
            return (max(0, (sw - w) // 2), 20, w, h)
        if self.layout == "studio":
            w, h = self.STUDIO_SIZE
        elif self.settings_open:
            w, h = self.SETTINGS_SIZE
        else:
            w, h = self.MINIMAL_SIZE
        if self.checkpoint is not None:
            h += 38
        return (max(0, (sw - w) // 2), max(40, (sh - h) // 2 - 20), w, h)

    def _apply_window_rect(self, *, recenter: bool = False) -> None:
        if self._window is None:
            return
        x, y, w, h = self._target_window_rect()
        self._window.resize(w, h)
        if recenter or (self.layout == "pill" and not self.settings_open):
            self._window.move(x, y)

    def _config_dict(self) -> dict:
        return {**asdict(self.config), "stop_label": self.config.stop_label}

    def _checkpoint_dict(self) -> dict | None:
        cp = self.checkpoint
        if cp is None:
            return None
        return {
            "percent_done": cp.percent_done,
            "remaining": cp.remaining,
            "persona_name": cp.persona_name,
            "saved_at": cp.saved_at,
        }

    def _meta_dict(self, text: str) -> dict:
        counted = strip_pause_tags(text) if self.config.pause_tags_enabled else text
        words = len(counted.split())
        eta = _format_duration(estimate_duration_seconds(text, self.config)) if text.strip() else "0s"
        return {"words": words, "eta": eta}

    def get_initial_state(self) -> dict:
        return {
            "text": self.initial_text,
            "layout": self.layout,
            "persona_name": self.persona_name,
            "config": self._config_dict(),
            "checkpoint": self._checkpoint_dict(),
            "personas": self._persona_dicts(),
            "formats": [
                {"id": p.id, "label": p.label, "hint": p.hint} for p in FORMAT_PROFILES.values()
            ],
            "hotkeys": list(HOTKEY_VKS),
        }

    def _persona_dicts(self) -> list[dict]:
        return [{"name": p.name, "wpm": p.config.wpm, "custom": p.custom} for p in all_personas()]

    def get_meta(self, text: str) -> dict:
        return self._meta_dict(text or "")

    def set_layout(self, layout: str, settings_open: bool = False) -> None:
        if layout in VALID_LAYOUTS:
            self.layout = layout
        self.settings_open = bool(settings_open)
        self._persist_prefs()
        self._apply_window_rect(recenter=True)

    def set_settings_open(self, settings_open: bool) -> None:
        self.settings_open = bool(settings_open)
        self._apply_window_rect(recenter=False)

    def refresh_window_size(self) -> None:
        self._apply_window_rect(recenter=False)

    def _persona_state(self) -> dict:
        return {
            "config": self._config_dict(),
            "persona_name": self.persona_name,
            "personas": self._persona_dicts(),
        }

    def select_persona(self, name: str) -> dict:
        persona = find_persona(name)
        if persona is not None:
            self.config = apply_persona(self.config, persona)
            self.persona_name = persona.name
            self._persist_prefs()
        return self._persona_state()

    def save_persona(self, name: str) -> dict:
        """Save the current feel under ``name``. The result has "error" if it can't be used."""
        try:
            self.persona_name = save_custom_persona(name, self.config).name
        except ValueError as exc:
            return {"error": str(exc)}
        self._persist_prefs()
        return self._persona_state()

    def delete_persona(self, name: str) -> dict:
        try:
            deleted = delete_custom_persona(name)
        except ValueError as exc:
            return {"error": str(exc)}
        if deleted and self.persona_name == name:
            self.persona_name = CUSTOM_NAME
            self._persist_prefs()
        return self._persona_state()

    def update_config(self, payload: dict) -> dict:
        changed = apply_settings(self.config, payload)
        if changed & set(PERSONA_FIELDS):
            self.persona_name = CUSTOM_NAME
        self._persist_prefs()
        return {"config": self._config_dict(), "persona_name": self.persona_name}

    def paste_clipboard(self) -> str:
        try:
            txt = pyperclip.paste() or ""
            if txt.strip():
                self.source_label = "clipboard"
            return txt
        except Exception:
            return ""

    def open_file(self) -> str | None:
        if self._window is None:
            return None
        result = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=("Text files (*.txt;*.md)", "All files (*.*)"),
        )
        if not result:
            return None
        p = Path(result[0])
        try:
            content = p.read_text(encoding="utf-8")
            self.source_label = p.name
            return content
        except OSError:
            return None

    def clear_source(self) -> None:
        self.source_label = ""

    def dismiss_checkpoint(self) -> None:
        clear_checkpoint()
        self.checkpoint = None

    def resume_checkpoint(self) -> bool:
        cp = self.checkpoint or load_checkpoint()
        if cp is None:
            return False
        self._active_text = cp.text
        self.source_label = cp.source_label
        self.persona_name = cp.persona_name
        self.config.wpm = cp.wpm
        self.config.typo_enabled = cp.typo_enabled
        self.config.typo_rate = cp.typo_rate
        self.config.common_misspell_rate = cp.common_misspell_rate
        self.config.pause_scale = cp.pause_scale
        self.config.scale_typos_with_speed = cp.scale_typos_with_speed
        self.config.focus_guard = cp.focus_guard
        self._enter_active_pill_geometry()
        self._engine.start(self._active_text, self.config, start_index=cp.index)
        return True

    def start_typing(self, text: str) -> bool:
        if not text or not text.strip():
            return False
        self._active_text = text.replace("\r\n", "\n").replace("\r", "\n")
        self._enter_active_pill_geometry()
        self._engine.start(self._active_text, self.config, start_index=0)
        return True

    def set_paused(self, paused: bool) -> None:
        """Pause or resume. The engine itself reports when typing has resumed."""
        if not self._engine.is_running:
            return
        self._engine.set_paused(bool(paused))
        if paused:
            self._push_js({
                "kind": "paused",
                "title": "Paused",
                "sub": f"{self.config.pause_key} or Resume to continue",
            })

    def stop_typing(self) -> None:
        if self._engine.is_running:
            self._engine.stop()

    def back_to_composer(self) -> dict | None:
        self._apply_window_rect(recenter=True)
        return self._checkpoint_dict()

    def start_preview(self, text: str) -> bool:
        """Type ``text`` into the page's test pane instead of another window."""
        if not text or not text.strip() or self._engine.is_running:
            return False
        if self._preview_engine is not None and self._preview_engine.is_running:
            return False
        backend = PreviewKeyboard(
            self._backend,
            on_change=lambda shown: self._push_js({"kind": "preview_text", "text": shown}),
        )
        self._preview_engine = HumanTypingEngine(backend, self._on_preview_event)
        self._preview_engine.start(text, preview_config(self.config))
        return True

    def set_preview_paused(self, paused: bool) -> None:
        engine = self._preview_engine
        if engine is not None and engine.is_running:
            engine.set_paused(bool(paused))
            if paused:
                self._push_js({"kind": "paused", "preview": True})

    def stop_preview(self) -> None:
        if self._preview_engine is not None:
            self._preview_engine.stop()

    def minimize(self, keep_typing: bool = False) -> None:
        """Minimize Keyr. With ``keep_typing``, hand focus back so typing carries on."""
        if self._window is None:
            return
        target = self._engine.target_hwnd
        keep_typing = bool(keep_typing and self._engine.is_running and target)
        if keep_typing:
            self._engine.set_paused(True)
            # Only allowed while Keyr still has focus, so before minimizing
            self._backend.focus_window(target)
        self._window.minimize()
        if keep_typing:
            self._engine.set_paused(False)

    def close_app(self) -> None:
        self.stop_preview()
        if self._engine.is_running:
            self._engine.stop()
        if self._window is not None:
            self._window.destroy()

    def _enter_active_pill_geometry(self) -> None:
        if self._window is None:
            return
        sw, _sh = _get_screen_size()
        w, h = self.PILL_SIZE
        self._window.resize(w, h)
        self._window.move(max(0, (sw - w) // 2), 20)

    def _push_js(self, payload: dict) -> None:
        if self._window is None:
            return
        with self._lock:
            try:
                encoded = json.dumps(payload)
                self._window.evaluate_js(f"window.__keyrUpdate && window.__keyrUpdate({encoded})")
            except Exception:
                pass

    def _event_payload(self, ev: TypingEvent) -> dict | None:
        """Describe an engine event for the page, or None if it isn't shown."""
        pct = (ev.index / max(1, ev.total)) * 100.0
        pause_key = self.config.pause_key
        payload: dict = {"kind": ev.kind, "pct": pct}

        if ev.kind == "countdown":
            title = f"Click your document · {ev.countdown_remaining:.1f}s"
            sub = (ev.window_title or "Select target window")[:48]
        elif ev.kind == "window_locked":
            title = "Typing"
            sub = (ev.window_title or "Active window")[:48]
        elif ev.kind == "typing":
            title = f"Typing · {pct:.0f}% · {round(ev.live_wpm or self.config.wpm)} WPM"
            sub = f"{_format_duration(ev.eta_seconds)} left · {ev.typos_made} fixes"
        elif ev.kind == "typo":
            return {**payload, "sub": f"Fixed {ev.detail}"}
        elif ev.kind == "tag_pause":
            title = ev.detail
            sub = f"Press {pause_key} to pause · {self.config.stop_label} to stop"
        elif ev.kind == "paused":
            title = f"Paused · {pct:.0f}%"
            sub = f"{pause_key} or Resume to continue"
        elif ev.kind == "resumed":
            title = f"Typing · {pct:.0f}%"
            sub = f"{round(self.config.wpm)} WPM"
        elif ev.kind == "refocus":
            title = ev.detail
            sub = f"Typing continues there · {self.config.stop_label} to stop"
        elif ev.kind == "focus_lost":
            title = "Paused (window changed)"
            sub = f"Return to your document and press {pause_key}"
        elif ev.kind == "completed":
            title = "Done"
            sub = f"{ev.total} characters typed"
        elif ev.kind == "stopped":
            title = f"Stopped · {pct:.0f}%"
            sub = ev.detail
        elif ev.kind == "error":
            title = f"Error · {pct:.0f}%"
            sub = ev.detail
        else:
            return None
        return {**payload, "title": title, "sub": sub}

    def _on_preview_event(self, ev: TypingEvent) -> None:
        payload = self._event_payload(ev)
        if payload is None:
            return
        if ev.kind == "completed" and ev.active_seconds > 0:
            wpm = (ev.total / 5.0) / (ev.active_seconds / 60.0)
            payload["sub"] = (
                f"{wpm:.0f} WPM average · {ev.typos_made} fixes · "
                f"{_format_duration(ev.active_seconds)} typing"
            )
        self._push_js({**payload, "preview": True})

    def _on_engine_event(self, ev: TypingEvent) -> None:
        payload = self._event_payload(ev)
        if payload is None:
            return
        if ev.kind == "completed":
            clear_checkpoint()
            self.checkpoint = None
        elif ev.kind in ("stopped", "error"):
            notes = [ev.detail] if ev.kind == "error" else []
            if 0 < ev.index < ev.total:
                self.checkpoint = save_checkpoint(
                    text=self._active_text,
                    index=ev.index,
                    source_label=self.source_label or "session",
                    persona_name=self.persona_name,
                    wpm=self.config.wpm,
                    typo_enabled=self.config.typo_enabled,
                    typo_rate=self.config.typo_rate,
                    common_misspell_rate=self.config.common_misspell_rate,
                    pause_scale=self.config.pause_scale,
                    scale_typos_with_speed=self.config.scale_typos_with_speed,
                    focus_guard=self.config.focus_guard,
                )
                if self.checkpoint is not None:
                    notes.append("Checkpoint saved")
            if ev.stray_chars:
                notes.append(f"delete {ev.stray_chars} stray letter(s) before resuming")
            payload["sub"] = " · ".join(notes) or ev.detail
        self._push_js(payload)


class KeyrOverlay:
    """Launcher for the calm monochrome WebView2 utility."""

    def __init__(
        self,
        initial_text: str | None = None,
        initial_wpm: float | None = None,
    ) -> None:
        self._bridge = KeyrBridge(initial_text=initial_text, initial_wpm=initial_wpm)

    def run(self) -> None:
        _use_own_taskbar_icon()
        html_path = _ui_file("index.html")
        x, y, w, h = self._bridge._target_window_rect()

        window = webview.create_window(
            title="Keyr",
            url=html_path.as_uri(),
            js_api=self._bridge,
            width=w,
            height=h,
            x=x,
            y=y,
            frameless=True,
            easy_drag=False,
            on_top=True,
            resizable=False,
            background_color="#131315",
        )
        self._bridge.attach(window)
        window.events.shown += lambda: _apply_win11_style("Keyr")
        webview.start(debug=False, icon=str(_ui_file("keyr.ico")))
