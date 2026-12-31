"""Keyr — Sleek consumer-friendly multitool CLI UI."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import queue
import sys
import threading
import time

import pyperclip
from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .formats import FORMAT_PROFILES
from .pause_tags import strip_pause_tags
from .personas import (
    CUSTOM_NAME,
    all_personas,
    apply_persona,
    delete_custom_persona,
    save_custom_persona,
)
from .preview import PreviewKeyboard, preview_config
from .settings import SHARED_FIELDS, apply_settings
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
    effective_typo_rates,
    estimate_duration_seconds,
)
from .win_input import HOTKEY_VKS, WindowsKeyboard

BANNER_LINES = [
    r"  ██╗  ██╗███████╗██╗   ██╗██████╗ ",
    r"  ██║ ██╔╝██╔════╝╚██╗ ██╔╝██╔══██╗",
    r"  █████╔╝ █████╗   ╚████╔╝ ██████╔╝",
    r"  ██╔═██╗ ██╔══╝    ╚██╔╝  ██╔══██╗",
    r"  ██║  ██╗███████╗   ██║   ██║  ██║",
    r"  ╚═╝  ╚═╝╚══════╝   ╚═╝   ╚═╝  ╚═╝",
]

# Cyan -> Electric Blue -> Neon Violet gradient stops
GRADIENT_STOPS = [
    (34, 211, 238),   # #22d3ee cyan
    (56, 189, 248),   # #38bdf8 sky
    (99, 102, 241),   # #6366f1 indigo
    (168, 85, 247),   # #a855f7 violet
]

def _lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
    r = int(c1[0] + (c2[0] - c1[0]) * t)
    g = int(c1[1] + (c2[1] - c1[1]) * t)
    b = int(c1[2] + (c2[2] - c1[2]) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def _gradient_color(pos: float) -> str:
    """Sample the multi-stop gradient at pos in [0.0, 1.0]."""
    pos = max(0.0, min(1.0, pos))
    segments = len(GRADIENT_STOPS) - 1
    scaled = pos * segments
    idx = min(int(scaled), segments - 1)
    frac = scaled - idx
    return _lerp_rgb(GRADIENT_STOPS[idx], GRADIENT_STOPS[idx + 1], frac)


def build_banner() -> Text:
    """Render the diagonal neon-gradient ASCII logo."""
    txt = Text()
    max_len = max(len(line) for line in BANNER_LINES)
    num_lines = len(BANNER_LINES)
    for row_idx, line in enumerate(BANNER_LINES):
        for col_idx, ch in enumerate(line):
            if ch == " ":
                txt.append(" ")
            else:
                pos = 0.72 * (col_idx / max(1, max_len - 1)) + 0.28 * (row_idx / max(1, num_lines - 1))
                txt.append(ch, style=f"bold {_gradient_color(pos)}")
        if row_idx < num_lines - 1:
            txt.append("\n")
    return txt


def format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    mins, rem = divmod(sec, 60)
    if mins >= 60:
        hrs, mins = divmod(mins, 60)
        return f"{hrs}h {mins:02d}m {rem:02d}s"
    if mins > 0:
        return f"{mins}m {rem:02d}s"
    return f"{rem}s"


def clear_screen() -> None:
    os.system("cls" if sys.platform == "win32" else "clear")


@dataclass
class SessionHUDState:
    status: str = "GET READY"
    status_color: str = "#fbbf24"
    index: int = 0
    total: int = 1
    live_wpm: float = 0.0
    eta_seconds: float = 0.0
    typos_made: int = 0
    countdown_remaining: float = 0.0
    window_title: str = ""
    pause_key: str = "F8"
    stray_chars: int = 0
    logs: deque[tuple[str, str, str]] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.logs is None:
            self.logs = deque(maxlen=5)

    def add_log(self, msg: str, color: str = "#94a3b8") -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        self.logs.append((ts, msg, color))


class KeyrMultitool:
    """Clean, consumer-friendly multitool terminal interface for Keyr."""

    def __init__(
        self,
        initial_text: str | None = None,
        initial_wpm: float = 62.0,
        console: Console | None = None,
    ) -> None:
        self.console = console or Console(force_terminal=True)
        self.config = TypingConfig(wpm=initial_wpm)
        prefs = load_prefs()
        apply_settings(self.config, {k: prefs[k] for k in SHARED_FIELDS if k in prefs})
        self.profile_name = "Natural" if abs(initial_wpm - 62.0) < 0.5 else "Custom"
        self.text: str = initial_text or ""
        self.source_label: str = "loaded" if initial_text else ""
        self.last_notice: tuple[str, str] | None = None
        self.checkpoint: Checkpoint | None = load_checkpoint()
        self._backend = WindowsKeyboard()

    def _render_header(self, compact: bool = False) -> Group:
        parts: list[object] = []
        if not compact:
            parts.append(Align.center(build_banner()))
        else:
            title = Text()
            title.append("KEYR ", style="bold #22d3ee")
            title.append("·", style="#475569")
            title.append(" HUMAN AUTOTYPER", style="bold #a855f7")
            parts.append(Align.center(title))

        sub = Text()
        sub.append(f"  {self.profile_name.upper()}", style="bold #c084fc")
        sub.append("  │  ", style="#334155")
        sub.append(f"{int(self.config.wpm)} WPM", style="bold #38bdf8")
        sub.append("  │  ", style="#334155")
        eff_char, eff_word = effective_typo_rates(self.config)
        typo_str = f"{eff_char * 100:.1f}% / {eff_word * 100:.0f}%" if self.config.typo_enabled else "OFF"
        sub.append(f"TYPOS: {typo_str}", style="#f472b6" if self.config.typo_enabled else "#64748b")
        sub.append("  │  ", style="#334155")
        guard_str = "ON" if self.config.focus_guard else "OFF"
        sub.append(f"AUTO-PAUSE: {guard_str}", style="#34d399" if self.config.focus_guard else "#64748b")
        parts.append(Align.center(sub))
        parts.append(Align.center(Text("─" * 78, style="#1e293b")))
        return Group(*parts)

    def _render_text_strip(self) -> Panel:
        if not self.text.strip():
            body = Text.assemble(
                ("  YOUR TEXT   ", "bold #64748b"),
                ("Nothing added yet — press ", "#94a3b8"),
                ("02", "bold #22d3ee"),
                (" to paste or ", "#94a3b8"),
                ("03", "bold #22d3ee"),
                (" to type it in.", "#94a3b8"),
            )
        else:
            words = len(self.text.split())
            chars = len(self.text)
            est = format_duration(estimate_duration_seconds(self.text, self.config))
            snippet = " ".join(self.text.split())
            if len(snippet) > 54:
                snippet = snippet[:51] + "..."
            body = Text()
            body.append("  YOUR TEXT  ", style="bold #22d3ee")
            if self.source_label:
                body.append(f"({self.source_label}) ", style="#64748b")
            body.append(f'"{snippet}"\n', style="#e2e8f0")
            body.append("  ESTIMATE   ", style="bold #a855f7")
            body.append(f"{words} words", style="#38bdf8")
            body.append("  ·  ", style="#475569")
            body.append(f"{chars} chars", style="#38bdf8")
            body.append("  ·  ", style="#475569")
            body.append(f"~{est}", style="#34d399")
            body.append("  ·  ", style="#475569")
            body.append(f"{self.config.start_delay:.0f}s countdown", style="#fbbf24")
        return Panel(
            body,
            box=box.ROUNDED,
            border_style="#1e293b",
            padding=(0, 1),
            width=78,
        )

    def _render_menu_panel(self) -> Panel:
        grid = Table.grid(expand=True, padding=(0, 2))
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)

        rows = [
            (("01", "Start Typing", "#34d399"), ("05", "Open Text File", "#38bdf8")),
            (("02", "Paste from Clipboard", "#22d3ee"), ("06", "Typing Personas", "#c084fc")),
            (("03", "Enter Text Manually", "#22d3ee"), ("07", "Settings", "#c084fc")),
            (("04", "View Your Text", "#38bdf8"), ("08", "Quit", "#f43f5e")),
        ]

        for left, right in rows:
            l_txt = Text.assemble(
                ("[", "#475569"),
                (left[0], f"bold {left[2]}"),
                ("]  ", "#475569"),
                (left[1], "#e2e8f0"),
            )
            r_txt = Text.assemble(
                ("[", "#475569"),
                (right[0], f"bold {right[2]}"),
                ("]  ", "#475569"),
                (right[1], "#e2e8f0"),
            )
            grid.add_row(l_txt, r_txt)

        test_row = Text.assemble(
            ("[", "#475569"),
            ("10", "bold #22d3ee"),
            ("]  ", "#475569"),
            ("Test Run (no document)", "#e2e8f0"),
        )
        if self.checkpoint is None:
            grid.add_row(test_row, Text(""))
        else:
            resume_row = Text.assemble(
                ("[", "#475569"),
                ("09", "bold #fbbf24"),
                ("]  ", "#475569"),
                ("Resume Session ", "bold #fde68a"),
                (f"({self.checkpoint.percent_done:.0f}% done)", "#94a3b8"),
            )
            grid.add_row(test_row, resume_row)

        footer = Text()
        footer.append("\n  SHORTCUTS  ", style="bold #64748b")
        footer.append(f"[{self.config.pause_key}]", style="bold #fbbf24")
        footer.append(" Pause / Resume   ", style="#94a3b8")
        footer.append(f"[{self._stop_keys()}]", style="bold #f43f5e")
        footer.append(" Stop Anytime", style="#94a3b8")

        return Panel(
            Group(grid, footer),
            title="[bold #38bdf8] MENU [/]",
            title_align="left",
            box=box.ROUNDED,
            border_style="#334155",
            padding=(1, 2),
            width=78,
        )

    def _stop_keys(self) -> str:
        return f"Esc / {self.config.stop_key}" if self.config.esc_stops else self.config.stop_key

    def _draw_main_screen(self) -> None:
        clear_screen()
        self.console.print()
        self.console.print(self._render_header(compact=False))
        self.console.print()
        self.console.print(Align.center(self._render_text_strip()))
        self.console.print(Align.center(self._render_menu_panel()))
        if self.last_notice:
            msg, color = self.last_notice
            self.console.print(Align.center(Text(f"▸ {msg}", style=f"bold {color}")))
            self.last_notice = None
        self.console.print()

    def _prompt(self, label: str = "Select") -> str:
        try:
            return self.console.input(
                f"      [bold #22d3ee]{label}[/] [#475569]▸[/] "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            return "08"

    def _render_hud(
        self, text: str, state: SessionHUDState, preview: str | None = None
    ) -> Group:
        """Render the live screen. ``preview`` is the output of a test run so far."""
        pct = (state.index / max(1, state.total)) * 100.0
        bar_width = 38
        filled = int(round((pct / 100.0) * bar_width))
        bar = Text()
        bar.append("█" * filled, style="#22d3ee")
        bar.append("░" * (bar_width - filled), style="#1e293b")
        bar.append(f"  {pct:5.1f}%", style="bold #e2e8f0")
        bar.append(f"   ({state.index}/{state.total})", style="#64748b")

        stats_line = Text()
        stats_line.append("  STATUS   ", style="bold #64748b")
        stats_line.append(f"● {state.status:<14}", style=f"bold {state.status_color}")
        stats_line.append("  SPEED ", style="#64748b")
        stats_line.append(f"{int(round(state.live_wpm)):>3} WPM", style="bold #38bdf8")
        stats_line.append("   LEFT ", style="#64748b")
        stats_line.append(f"{format_duration(state.eta_seconds):<8}", style="bold #34d399")
        stats_line.append("  FIXES ", style="#64748b")
        stats_line.append(f"{state.typos_made}", style="bold #f472b6")

        win_line = Text()
        win_line.append("  WINDOW   ", style="bold #64748b")
        win_title = (state.window_title or "Click into your document or slide...")[:60]
        win_line.append(win_title, style="#e2e8f0")

        if state.status == "GET READY":
            stage_content = Text.assemble(
                ("\n   CLICK INTO YOUR DOCUMENT OR SLIDE NOW!\n\n", "bold #fbbf24"),
                (f"   Typing starts in  {state.countdown_remaining:.1f}s ...\n", "bold #22d3ee"),
            )
        elif preview is not None:
            stage_content = Text(preview[-270:], style="#34d399")
            stage_content.append("█", style="#22d3ee")
        else:
            start = max(0, state.index - 110)
            end = min(len(text), state.index + 160)
            stage_content = Text()
            if start > 0:
                stage_content.append("…", style="#475569")
            stage_content.append(text[start : state.index], style="#34d399")
            if state.index < len(text):
                curr = text[state.index]
                disp = "↵\n" if curr == "\n" else curr
                stage_content.append(disp, style="bold #090d16 on #22d3ee")
                stage_content.append(text[state.index + 1 : end], style="#94a3b8")
            if end < len(text):
                stage_content.append("…", style="#475569")

        stage_panel = Panel(
            stage_content,
            title=f"[bold #22d3ee] {'NOW TYPING' if preview is None else 'TEST RUN'} [/]",
            title_align="left",
            box=box.ROUNDED,
            border_style="#1e293b",
            padding=(0, 1),
            height=8,
            width=78,
        )

        log_text = Text()
        if not state.logs:
            log_text.append("  Getting ready...", style="#475569")
        else:
            for idx, (ts, msg, color) in enumerate(state.logs):
                log_text.append(f"  [{ts}] ", style="#475569")
                log_text.append(f"▸ {msg}", style=color)
                if idx < len(state.logs) - 1:
                    log_text.append("\n")

        hud_panel = Panel(
            Group(
                stats_line,
                win_line,
                Text(""),
                Text("  ") + bar,
            ),
            title="[bold #a855f7] PROGRESS [/]",
            title_align="left",
            box=box.ROUNDED,
            border_style="#334155",
            padding=(0, 1),
            width=78,
        )

        log_panel = Panel(
            log_text,
            title=Text(
                f" ACTIVITY  ([{self.config.pause_key}] Pause/Resume · [{self._stop_keys()}] Stop) ",
                style="bold #64748b",
            ),
            title_align="left",
            box=box.ROUNDED,
            border_style="#1e293b",
            padding=(0, 1),
            height=7,
            width=78,
        )

        return Group(
            Text(""),
            self._render_header(compact=True),
            Text(""),
            Align.center(hud_panel),
            Align.center(stage_panel),
            Align.center(log_panel),
        )

    def _run_typing_session(self, start_index: int = 0, test_run: bool = False) -> None:
        """Type the text into the focused window, or into the HUD if ``test_run``."""
        if not self.text.strip():
            self.last_notice = ("Add some text first! Press 02 to paste or 03 to enter text.", "#fbbf24")
            return

        normalized = self.text.replace("\r\n", "\n").replace("\r", "\n")
        # Engine positions don't count pause tags
        shown = strip_pause_tags(normalized) if self.config.pause_tags_enabled else normalized
        start_index = max(0, min(start_index, len(shown)))
        config = preview_config(self.config) if test_run else self.config
        backend = PreviewKeyboard(self._backend) if test_run else self._backend
        state = SessionHUDState(
            status="GET READY",
            status_color="#fbbf24",
            index=start_index,
            total=max(1, len(shown)),
            eta_seconds=estimate_duration_seconds(shown[start_index:], config),
            countdown_remaining=config.start_delay,
            pause_key=config.pause_key,
        )
        if start_index > 0:
            state.add_log(
                f"Resuming from {start_index}/{len(shown)} chars ({len(shown) - start_index} left)",
                "#fbbf24",
            )
        else:
            state.add_log(f"Starting ({len(shown)} chars at ~{int(self.config.wpm)} WPM)", "#22d3ee")

        ev_queue: queue.Queue[TypingEvent] = queue.Queue()
        finished = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            ev_queue.put(ev)
            if ev.kind in ("completed", "stopped", "error"):
                finished.set()

        def render() -> Group:
            preview = backend.text if isinstance(backend, PreviewKeyboard) else None
            return self._render_hud(shown, state, preview)

        engine = HumanTypingEngine(backend=backend, on_event=on_event)
        clear_screen()
        engine.start(normalized, config, start_index=start_index)

        try:
            with Live(
                render(),
                console=self.console,
                refresh_per_second=20,
                screen=False,
            ) as live:
                while True:
                    drained = False
                    while True:
                        try:
                            ev = ev_queue.get_nowait()
                        except queue.Empty:
                            break
                        drained = True
                        self._apply_event(state, ev)

                    if drained:
                        live.update(render())

                    if finished.is_set() and ev_queue.empty():
                        break
                    time.sleep(0.03)
        except KeyboardInterrupt:
            engine.stop()
            state.status = "STOPPED"
            state.status_color = "#f43f5e"

        # Save checkpoint if stopped mid-text; clear it if finished!
        if test_run:
            pass
        elif state.status == "DONE" or state.index >= len(shown):
            clear_checkpoint()
            self.checkpoint = None
        elif state.index > 0:
            self.checkpoint = save_checkpoint(
                text=normalized,
                index=state.index,
                source_label=self.source_label or "session",
                persona_name=self.profile_name,
                wpm=self.config.wpm,
                typo_enabled=self.config.typo_enabled,
                typo_rate=self.config.typo_rate,
                common_misspell_rate=self.config.common_misspell_rate,
                pause_scale=self.config.pause_scale,
                scale_typos_with_speed=self.config.scale_typos_with_speed,
                focus_guard=self.config.focus_guard,
            )
            if self.checkpoint is not None:
                self.last_notice = (
                    f"Checkpoint saved at {self.checkpoint.percent_done:.0f}% — press 09 anytime to resume.",
                    "#fbbf24",
                )
                if state.stray_chars:
                    self.last_notice = (
                        f"Checkpoint saved. Delete {state.stray_chars} stray letter(s) "
                        "at the end of your document before resuming.",
                        "#fbbf24",
                    )

        self.console.print()
        try:
            self.console.input("      [#64748b]Press Enter to return to menu...[/] ")
        except (EOFError, KeyboardInterrupt):
            pass

    def _action_resume_checkpoint(self) -> None:
        cp = self.checkpoint or load_checkpoint()
        if cp is None:
            self.last_notice = ("No saved session to resume.", "#64748b")
            return
        self.text = cp.text
        self.source_label = cp.source_label
        self.profile_name = cp.persona_name
        self.config.wpm = cp.wpm
        self.config.typo_enabled = cp.typo_enabled
        self.config.typo_rate = cp.typo_rate
        self.config.common_misspell_rate = cp.common_misspell_rate
        self.config.pause_scale = cp.pause_scale
        self.config.scale_typos_with_speed = cp.scale_typos_with_speed
        self.config.focus_guard = cp.focus_guard
        self._run_typing_session(start_index=cp.index)

    @staticmethod
    def _apply_event(state: SessionHUDState, ev: TypingEvent) -> None:
        if ev.window_title:
            state.window_title = ev.window_title
        state.index = ev.index
        state.total = max(1, ev.total)
        state.typos_made = ev.typos_made
        state.stray_chars = ev.stray_chars
        if ev.live_wpm > 0:
            state.live_wpm = ev.live_wpm
        if ev.eta_seconds >= 0:
            state.eta_seconds = ev.eta_seconds

        if ev.kind == "countdown":
            state.status = "GET READY"
            state.status_color = "#fbbf24"
            state.countdown_remaining = ev.countdown_remaining
        elif ev.kind == "window_locked":
            state.status = "TYPING"
            state.status_color = "#34d399"
            state.add_log(f"Typing into: {ev.window_title[:48]}", "#34d399")
        elif ev.kind == "typing":
            state.status = "TYPING"
            state.status_color = "#34d399"
        elif ev.kind == "typo":
            state.add_log(f"Fixed small typo ({ev.detail})", "#f43f5e")
        elif ev.kind == "pause_beat":
            if "paragraph" in ev.detail or "thinking" in ev.detail:
                state.add_log(f"Natural pause ({ev.detail})", "#fbbf24")
        elif ev.kind == "paused":
            state.status = "PAUSED"
            state.status_color = "#fbbf24"
            state.add_log(f"Paused — press {state.pause_key} to continue", "#fbbf24")
        elif ev.kind == "resumed":
            state.status = "TYPING"
            state.status_color = "#34d399"
            state.add_log("Resumed typing", "#34d399")
        elif ev.kind == "refocus":
            state.status = "WAITING"
            state.status_color = "#fbbf24"
            state.add_log(ev.detail, "#fbbf24")
        elif ev.kind == "focus_lost":
            state.status = "AUTO-PAUSED"
            state.status_color = "#f43f5e"
            state.add_log(
                f"Window switched — click back & press {state.pause_key} to resume", "#fb7185"
            )
        elif ev.kind == "completed":
            state.status = "DONE"
            state.status_color = "#22d3ee"
            state.eta_seconds = 0.0
            state.add_log(f"All done! Typed {ev.total} characters.", "#22d3ee")
        elif ev.kind == "stopped":
            state.status = "STOPPED"
            state.status_color = "#f59e0b"
            state.add_log(f"Stopped at {ev.index}/{ev.total} characters.", "#f59e0b")
        elif ev.kind == "error":
            state.status = "ERROR"
            state.status_color = "#f43f5e"
            state.add_log(ev.detail, "#f43f5e")

    def _action_paste_clipboard(self) -> None:
        try:
            clip = pyperclip.paste()
        except Exception as exc:
            self.last_notice = (f"Couldn't read clipboard: {exc}", "#f43f5e")
            return
        if not clip or not clip.strip():
            self.last_notice = ("Your clipboard is empty.", "#fbbf24")
            return
        self.text = clip
        self.source_label = "clipboard"
        self.last_notice = (f"Pasted {len(clip.split())} words ({len(clip)} chars).", "#34d399")

    def _action_enter_text(self) -> None:
        clear_screen()
        self.console.print()
        self.console.print(self._render_header(compact=True))
        self.console.print()
        self.console.print(
            Align.center(
                Panel(
                    Text.assemble(
                        ("  Type or paste your text below.\n", "#e2e8f0"),
                        ("  Type ", "#94a3b8"),
                        (":done", "bold #22d3ee"),
                        (" on a new line when finished (or ", "#94a3b8"),
                        (":cancel", "bold #f43f5e"),
                        (" to go back).", "#94a3b8"),
                    ),
                    title="[bold #22d3ee] ENTER TEXT [/]",
                    box=box.ROUNDED,
                    border_style="#334155",
                    width=78,
                )
            )
        )
        self.console.print()
        lines: list[str] = []
        while True:
            try:
                line = input("      │ ")
            except (EOFError, KeyboardInterrupt):
                break
            if line.strip().lower() == ":done":
                break
            if line.strip().lower() == ":cancel":
                self.last_notice = ("Cancelled.", "#64748b")
                return
            lines.append(line)

        combined = "\n".join(lines)
        if combined.strip():
            self.text = combined
            self.source_label = "typed"
            self.last_notice = (f"Saved {len(combined.split())} words ({len(combined)} chars).", "#34d399")
        else:
            self.last_notice = ("No text entered.", "#fbbf24")

    def _action_preview_text(self) -> None:
        clear_screen()
        self.console.print()
        self.console.print(self._render_header(compact=True))
        self.console.print()
        content = self.text if self.text.strip() else "(empty)"
        self.console.print(
            Align.center(
                Panel(
                    Text(content, style="#e2e8f0"),
                    title=f"[bold #38bdf8] YOUR TEXT ({len(self.text)} chars) [/]",
                    box=box.ROUNDED,
                    border_style="#334155",
                    padding=(1, 2),
                    width=78,
                )
            )
        )
        self.console.print()
        try:
            self.console.input("      [#64748b]Press Enter to return to menu...[/] ")
        except (EOFError, KeyboardInterrupt):
            pass

    def _action_load_file(self) -> None:
        clear_screen()
        self.console.print()
        self.console.print(self._render_header(compact=True))
        self.console.print()
        self.console.print(
            Align.center(
                Panel(
                    Text("  Drag and drop a .txt or .md file here, or type its path (blank to cancel).", style="#94a3b8"),
                    title="[bold #38bdf8] OPEN TEXT FILE [/]",
                    box=box.ROUNDED,
                    border_style="#334155",
                    width=78,
                )
            )
        )
        self.console.print()
        raw = self._prompt("File path").strip().strip('"').strip("'")
        if not raw:
            return
        p = Path(raw).expanduser()
        if not p.is_file():
            self.last_notice = (f"Couldn't find file: {p}", "#f43f5e")
            return
        try:
            self.text = p.read_text(encoding="utf-8")
        except Exception as exc:
            self.last_notice = (f"Couldn't open file: {exc}", "#f43f5e")
            return
        self.source_label = p.name
        self.last_notice = (f"Opened {p.name} ({len(self.text.split())} words).", "#34d399")

    def _action_presets(self) -> None:
        clear_screen()
        self.console.print()
        self.console.print(self._render_header(compact=True))
        self.console.print()

        tbl = Table.grid(expand=True, padding=(0, 2))
        tbl.add_column(width=8)
        tbl.add_column(width=22)
        tbl.add_column()
        personas = {str(n): p for n, p in enumerate(all_personas(), start=1)}
        for key, p in personas.items():
            tbl.add_row(
                Text.assemble(("[", "#475569"), (f"{key:0>2}", "bold #22d3ee"), ("]", "#475569")),
                Text(p.name, style="bold #e2e8f0"),
                Text(f"{int(p.config.wpm)} WPM  ·  {p.description}", style="#94a3b8"),
            )
        for key, label in (("S", "Save current settings"), ("D", "Delete one of yours")):
            tbl.add_row(
                Text.assemble(("[", "#475569"), (key, "bold #fbbf24"), ("]", "#475569")),
                Text(label, style="#94a3b8"),
                Text(""),
            )

        self.console.print(
            Align.center(
                Panel(
                    tbl,
                    title="[bold #c084fc] TYPING PERSONAS [/]",
                    box=box.ROUNDED,
                    border_style="#334155",
                    padding=(1, 2),
                    width=78,
                )
            )
        )
        self.console.print()
        choice = self._prompt("Persona").lstrip("0").lower()
        try:
            if choice in personas:
                persona = personas[choice]
                self.config = apply_persona(self.config, persona)
                self.profile_name = persona.name
                self.last_notice = (
                    f"Switched persona to {persona.name} ({int(persona.config.wpm)} WPM).",
                    "#c084fc",
                )
            elif choice == "s":
                persona = save_custom_persona(self._prompt("Name"), self.config)
                self.profile_name = persona.name
                self.last_notice = (f"Saved persona {persona.name}.", "#34d399")
            elif choice == "d":
                doomed = personas.get(self._prompt("Number to delete").lstrip("0"))
                if doomed is None or not doomed.custom:
                    self.last_notice = ("Only your own personas can be deleted.", "#fbbf24")
                    return
                delete_custom_persona(doomed.name)
                if self.profile_name == doomed.name:
                    self.profile_name = CUSTOM_NAME
                self.last_notice = (f"Deleted persona {doomed.name}.", "#34d399")
        except ValueError as exc:
            self.last_notice = (str(exc), "#f43f5e")

    def _action_settings(self) -> None:
        while True:
            clear_screen()
            self.console.print()
            self.console.print(self._render_header(compact=True))
            self.console.print()

            tbl = Table.grid(expand=True, padding=(0, 2))
            tbl.add_column(width=8)
            tbl.add_column(width=30)
            tbl.add_column()
            eff_char, eff_word = effective_typo_rates(self.config)
            items = [
                ("01", "Typing Speed (WPM)", f"{int(self.config.wpm)} WPM", "#38bdf8"),
                ("02", "Random Slip Chance (%)", f"{self.config.typo_rate * 100:.1f}%  (now {eff_char * 100:.1f}%)", "#f472b6"),
                ("03", "Common Word Slips (%)", f"{self.config.common_misspell_rate * 100:.0f}%  (now {eff_word * 100:.0f}%)", "#f472b6"),
                ("04", "Pause Length", f"{self.config.pause_scale:.2f}x", "#fbbf24"),
                ("05", "Start Countdown", f"{self.config.start_delay:.0f}s", "#22d3ee"),
                ("06", "Occasional Human Typos", "ON" if self.config.typo_enabled else "OFF", "#34d399" if self.config.typo_enabled else "#64748b"),
                ("07", "More Typos When Faster", "ON" if self.config.scale_typos_with_speed else "OFF", "#34d399" if self.config.scale_typos_with_speed else "#64748b"),
                ("08", "Auto-Pause on Window Switch", "ON" if self.config.focus_guard else "OFF", "#34d399" if self.config.focus_guard else "#64748b"),
                ("09", "Text Format", FORMAT_PROFILES[self.config.format_profile].label, "#22d3ee"),
                ("10", "Pause / Resume Key", self.config.pause_key, "#fbbf24"),
                ("11", "Stop Key", self.config.stop_key, "#f43f5e"),
                ("12", "Esc Also Stops", "ON" if self.config.esc_stops else "OFF", "#34d399" if self.config.esc_stops else "#64748b"),
                ("00", "Back to Menu", "", "#64748b"),
            ]
            for num, label, val, color in items:
                tbl.add_row(
                    Text.assemble(("[", "#475569"), (num, "bold #22d3ee"), ("]", "#475569")),
                    Text(label, style="#e2e8f0"),
                    Text(val, style=f"bold {color}"),
                )

            self.console.print(
                Align.center(
                    Panel(
                        tbl,
                        title="[bold #c084fc] SETTINGS [/]",
                        box=box.ROUNDED,
                        border_style="#334155",
                        padding=(1, 2),
                        width=78,
                    )
                )
            )
            self.console.print()
            sel = self._prompt("Setting").lstrip("0")
            if sel in ("", "0", "q", "back"):
                return
            elif sel == "1":
                val = self._prompt("Speed in WPM (15–180)")
                try:
                    self.config.wpm = max(15.0, min(180.0, float(val)))
                    self.profile_name = CUSTOM_NAME
                except ValueError:
                    pass
            elif sel == "2":
                val = self._prompt("Random slip chance % (0–15)")
                try:
                    self.config.typo_rate = max(0.0, min(15.0, float(val))) / 100.0
                    self.profile_name = CUSTOM_NAME
                except ValueError:
                    pass
            elif sel == "3":
                val = self._prompt("Common word slip chance % (0–60)")
                try:
                    self.config.common_misspell_rate = max(0.0, min(60.0, float(val))) / 100.0
                    self.profile_name = CUSTOM_NAME
                except ValueError:
                    pass
            elif sel == "4":
                val = self._prompt("Pause multiplier (0.0–3.0)")
                try:
                    self.config.pause_scale = max(0.0, min(3.0, float(val)))
                    self.profile_name = CUSTOM_NAME
                except ValueError:
                    pass
            elif sel == "5":
                val = self._prompt("Countdown seconds (0–30)")
                try:
                    self.config.start_delay = max(0.0, min(30.0, float(val)))
                except ValueError:
                    pass
            elif sel == "6":
                self.config.typo_enabled = not self.config.typo_enabled
                self.profile_name = CUSTOM_NAME
            elif sel == "7":
                self.config.scale_typos_with_speed = not self.config.scale_typos_with_speed
                self.profile_name = CUSTOM_NAME
            elif sel == "8":
                self.config.focus_guard = not self.config.focus_guard
            elif sel == "9":
                self._choose_format()
            elif sel in ("10", "11"):
                field_name = "pause_key" if sel == "10" else "stop_key"
                val = self._prompt(f"Key ({', '.join(HOTKEY_VKS)})").casefold()
                key = next((k for k in HOTKEY_VKS if k.casefold() == val), None)
                if key is not None:
                    self._change_shared({field_name: key})
            elif sel == "12":
                self._change_shared({"esc_stops": not self.config.esc_stops})

    def _change_shared(self, values: dict) -> None:
        """Change settings that the overlay uses too, and remember them."""
        apply_settings(self.config, values)
        save_prefs({k: getattr(self.config, k) for k in SHARED_FIELDS})

    def _choose_format(self) -> None:
        self.console.print()
        for n, profile in enumerate(FORMAT_PROFILES.values(), start=1):
            self.console.print(
                Text.assemble(
                    (f"      {n}  ", "bold #22d3ee"),
                    (f"{profile.label:<20}", "#e2e8f0"),
                    (profile.hint, "#94a3b8"),
                )
            )
        choice = self._prompt("Text format").lstrip("0")
        by_number = {str(n): id_ for n, id_ in enumerate(FORMAT_PROFILES, start=1)}
        if choice in by_number:
            self._change_shared({"format_profile": by_number[choice]})

    def run(self) -> None:
        """Run the main multitool menu loop."""
        while True:
            self._draw_main_screen()
            cmd = self._prompt("Select").lower().lstrip("0")

            if cmd in ("1", "start", "run"):
                self._run_typing_session()
            elif cmd in ("2", "paste"):
                self._action_paste_clipboard()
            elif cmd in ("3", "enter", "edit"):
                self._action_enter_text()
            elif cmd in ("4", "view", "preview"):
                self._action_preview_text()
            elif cmd in ("5", "open", "load", "file"):
                self._action_load_file()
            elif cmd in ("6", "persona", "personas", "preset", "presets"):
                self._action_presets()
            elif cmd in ("7", "settings", "config"):
                self._action_settings()
            elif cmd in ("8", "exit", "quit", "q"):
                clear_screen()
                self.console.print("  [bold #22d3ee]Keyr[/] [#64748b]closed.[/]")
                return
            elif cmd in ("9", "resume"):
                self._action_resume_checkpoint()
            elif cmd in ("10", "test"):
                self._run_typing_session(test_run=True)
            elif cmd:
                self.last_notice = (f"Invalid option '{cmd}'. Pick a number from 01 to 10.", "#f43f5e")
