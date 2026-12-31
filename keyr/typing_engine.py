"""Human-like typing engine with realistic keystroke dynamics, pauses, and typos.

Models real human typing behavior:
- Speed-coupled error scaling (faster WPM naturally produces more slips)
- QWERTY finger assignment (same-finger penalty vs. hand-alternation bonus)
- Fast muscle-memory bursts on common words & bigrams
- Multi-scale flow drift, subtle fatigue, and paragraph-break recovery
- Warmup ramp on the first keystrokes after any long pause
- Log-normal inter-key latency and dwell (key-hold) durations
- 1,100+ commonly misspelled words (with partial or full backspace correction)
- Three random typo modes: neighbor key, adjacent-letter transposition, double-tap
- Delayed detection (0-2 overshoot chars before noticing) & brisk backspace cadence
- Context-aware pauses (punctuation, quotes/parens, sentences, paragraphs, rereading)
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from itertools import accumulate
import math
import random
import re
import threading
import time
from typing import Callable

from .formats import FormatPlan, build_plan, resolve_profile
from .misspellings import COMMON_MISSPELLINGS, pick_common_misspelling
from .pause_tags import (
    PauseDirective,
    parse_pause_tags,
    strip_pause_tags,
    total_pause_tag_seconds,
)
from .win_input import (
    HOTKEY_VKS,
    HotkeyEdgeDetector,
    KeyboardBackend,
    VK_ESCAPE,
    VK_RETURN,
)

# Common fast English bigrams typed in muscle-memory bursts
FAST_BIGRAMS: frozenset[str] = frozenset(
    {
        "th", "he", "in", "er", "an", "re", "on", "at", "en", "nd",
        "ti", "es", "or", "te", "of", "ed", "is", "it", "al", "ar",
        "st", "to", "nt", "ng", "se", "ha", "as", "ou", "io", "le",
        "ve", "co", "me", "de", "hi", "ri", "ro", "ic", "ne", "ea",
        "ra", "ce", "li", "ch", "ll", "be", "ma", "si", "om", "ur",
        "ca", "el", "ta", "la", "ns", "di", "fo", "ho", "pe", "pr",
    }
)

# High-frequency short words typed in automatic motor chunks
FAST_WORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "are", "but", "not", "you", "all", "can", "her",
        "was", "one", "our", "out", "day", "get", "has", "him", "his", "how",
        "man", "new", "now", "old", "see", "two", "way", "who", "did", "its",
        "let", "put", "say", "she", "too", "use", "that", "with", "have", "this",
        "will", "your", "from", "they", "been", "more", "when", "into", "some",
        "what", "than", "then", "also", "very", "just", "over", "like", "make",
    }
)

# Touch-typing finger assignment (0-3 left pinky..index, 4 thumb, 5-8 right index..pinky)
KEY_FINGER: dict[str, int] = {
    # Left pinky
    "1": 0, "`": 0, "q": 0, "a": 0, "z": 0, "!": 0, "~": 0,
    # Left ring
    "2": 1, "w": 1, "s": 1, "x": 1, "@": 1,
    # Left middle
    "3": 2, "e": 2, "d": 2, "c": 2, "#": 2,
    # Left index
    "4": 3, "5": 3, "r": 3, "t": 3, "f": 3, "g": 3, "v": 3, "b": 3, "$": 3, "%": 3,
    # Thumb
    " ": 4,
    # Right index
    "6": 5, "7": 5, "y": 5, "u": 5, "h": 5, "j": 5, "n": 5, "m": 5, "^": 5, "&": 5,
    # Right middle
    "8": 6, "i": 6, "k": 6, ",": 6, "<": 6, "*": 6,
    # Right ring
    "9": 7, "o": 7, "l": 7, ".": 7, ">": 7, "(": 7,
    # Right pinky
    "0": 8, "-": 8, "=": 8, "p": 8, "[": 8, "]": 8, "\\": 8, ";": 8, "'": 8, "/": 8,
    ")": 8, "_": 8, "+": 8, "{": 8, "}": 8, "|": 8, ":": 8, '"': 8, "?": 8,
}

# Physical QWERTY neighbor map for realistic mistypes
QWERTY_NEIGHBORS: dict[str, str] = {
    "a": "qwsz",
    "b": "vghn",
    "c": "xdfv",
    "d": "erfcxs",
    "e": "wsdr",
    "f": "rtgvcd",
    "g": "tyhbvf",
    "h": "yujnbg",
    "i": "ujko",
    "j": "uikmnh",
    "k": "iolmj",
    "l": "opk",
    "m": "njk",
    "n": "bhjm",
    "o": "iklp",
    "p": "ol",
    "q": "wa",
    "r": "edft",
    "s": "wedxza",
    "t": "rfgy",
    "u": "yhji",
    "v": "cfgb",
    "w": "qase",
    "x": "zsdc",
    "y": "tghu",
    "z": "asx",
}


@dataclass(slots=True)
class TypingConfig:
    """Configuration controlling human-like typing behavior."""

    wpm: float = 62.0
    typo_enabled: bool = True
    typo_rate: float = 0.02
    common_misspell_rate: float = 0.18
    pause_scale: float = 1.0
    start_delay: float = 5.0
    focus_guard: bool = True
    scale_typos_with_speed: bool = True
    # Persona feel tuning
    burst_variance: float = 1.0
    thinking_chance: float = 0.055
    hunt_and_peck: bool = False
    # Inline pause tag controls
    pause_tags_enabled: bool = True
    default_pause_seconds: float = 2.0
    # How the target app treats typed text; a key of formats.FORMAT_PROFILES
    format_profile: str = "plain"
    # Global hotkeys; names from win_input.HOTKEY_VKS
    pause_key: str = "F8"
    stop_key: str = "F9"
    esc_stops: bool = True

    @property
    def stop_label(self) -> str:
        return "Esc" if self.esc_stops else self.stop_key


@dataclass(slots=True)
class TypingEvent:
    """Telemetry event emitted by the typing engine to the UI."""

    kind: str
    index: int
    total: int
    char: str = ""
    detail: str = ""
    live_wpm: float = 0.0
    typos_made: int = 0
    eta_seconds: float = 0.0
    countdown_remaining: float = 0.0
    window_title: str = ""
    active_seconds: float = 0.0  # time spent typing, without pauses
    stray_chars: int = 0  # typo characters still in the document


EventCallback = Callable[[TypingEvent], None]


def effective_typo_rates(config: TypingConfig) -> tuple[float, float]:
    """Return ``(char_typo_rate, common_misspell_rate)`` scaled naturally by WPM.

    Faster typing produces noticeably more slips (speed-accuracy tradeoff):
    - 35 WPM -> ~0.48x base rate
    - 60 WPM -> 1.00x base rate
    - 90 WPM -> ~1.73x base rate
    - 120 WPM -> ~2.55x base rate
    """
    if not config.typo_enabled:
        return (0.0, 0.0)
    if not config.scale_typos_with_speed:
        return (max(0.0, config.typo_rate), max(0.0, config.common_misspell_rate))

    wpm = max(15.0, min(180.0, config.wpm))
    factor = max(0.45, min(2.85, (wpm / 60.0) ** 1.35))
    char_rate = min(0.18, max(0.0, config.typo_rate) * factor)
    word_rate = min(0.65, max(0.0, config.common_misspell_rate) * factor)
    return (char_rate, word_rate)


def _extract_word_at(text: str, index: int) -> str:
    """Extract an ASCII word (allowing internal apostrophe) starting at ``index``."""
    n = len(text)
    if index >= n or not (text[index].isascii() and text[index].isalpha()):
        return ""
    if index > 0 and (
        (text[index - 1].isascii() and text[index - 1].isalpha())
        or text[index - 1] == "'"
    ):
        return ""
    end = index
    while end < n:
        c = text[end]
        if c.isascii() and c.isalpha():
            end += 1
        elif (
            c == "'"
            and end + 1 < n
            and text[end + 1].isascii()
            and text[end + 1].isalpha()
        ):
            end += 1
        else:
            break
    return text[index:end]


_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)*")
_PAUSE_COST = {
    **dict.fromkeys(",;:", 0.28),
    **dict.fromkeys(".!?", 0.65),
    "\n": 0.85,
    " ": 0.055 * 0.55,
}


def cumulative_cost(text: str, config: TypingConfig) -> list[float]:
    """Return modelled seconds spent before each index of ``text`` (length + 1 values)."""
    wpm = max(10.0, config.wpm)
    dwell_avg = max(0.025, min(0.060, 0.052 - (wpm - 40.0) * 0.00028))
    per_char = 60.0 / (5.0 * wpm) + dwell_avg
    pause_scale = max(0.0, config.pause_scale)
    char_rate, word_rate = effective_typo_rates(config)
    slip_cost = char_rate * 0.68

    costs = [
        per_char + _PAUSE_COST.get(ch, 0.0) * pause_scale + (slip_cost if ch.isalpha() else 0.0)
        for ch in text
    ]
    if word_rate > 0:
        for match in _WORD_RE.finditer(text):
            if match.group().lower() in COMMON_MISSPELLINGS:
                costs[match.start()] += word_rate * 1.25
    return list(accumulate(costs, initial=0.0))


def estimate_duration_seconds(text: str, config: TypingConfig) -> float:
    """Roughly estimate how long typing ``text`` will take in seconds."""
    tag_seconds = 0.0
    if config.pause_tags_enabled and "[" in text:
        tag_seconds = total_pause_tag_seconds(text, config.default_pause_seconds)
        text = strip_pause_tags(text)
    return cumulative_cost(text, config)[-1] + tag_seconds


class TimeEstimator:
    """Estimates time left, correcting the model by how fast this session really goes."""

    # Seconds of modelled typing it takes for the measured pace to count for half
    PRIOR_SECONDS = 10.0

    def __init__(self, text: str, config: TypingConfig, start_index: int = 0) -> None:
        self._cost = cumulative_cost(text, config)
        self._start = start_index

    def remaining(self, index: int, active_seconds: float) -> float:
        """Seconds of typing left at ``index`` after ``active_seconds`` of actual typing."""
        expected = self._cost[index] - self._cost[self._start]
        pace = (active_seconds + self.PRIOR_SECONDS) / (expected + self.PRIOR_SECONDS)
        return (self._cost[-1] - self._cost[index]) * pace


def compute_key_hold_seconds(ch: str, wpm: float, rng: random.Random) -> float:
    """Compute realistic key dwell (hold) time, subtly shorter for faster typists."""
    # Faster typists release keys quicker (~24ms at 120 WPM vs ~55ms at 35 WPM)
    speed_norm = max(0.0, min(1.0, (wpm - 25.0) / 105.0))
    mean_hold = 0.056 - 0.028 * speed_norm
    if ch == " ":
        mean_hold *= 0.86  # thumb tap is crisp
    elif ch.isupper():
        mean_hold *= 1.12
    sigma = 0.22
    mu = math.log(max(0.014, mean_hold)) - 0.5 * sigma * sigma
    return max(0.016, min(0.095, rng.lognormvariate(mu, sigma)))


def compute_char_delay(
    prev_char: str,
    curr_char: str,
    config: TypingConfig,
    flow_phase: float,
    rng: random.Random,
    *,
    fatigue: float = 0.0,
    in_fast_word: bool = False,
    warmup_factor: float = 1.0,
) -> float:
    """Compute a realistic inter-key delay in seconds for ``curr_char``."""
    wpm = max(10.0, min(200.0, config.wpm))
    base_mean = 60.0 / (5.0 * wpm)

    # Log-normal jitter produces natural right-skewed human reaction timing
    sigma = max(0.14, min(0.45, 0.27 * config.burst_variance))
    mu = math.log(max(0.012, base_mean)) - 0.5 * sigma * sigma
    delay = rng.lognormvariate(mu, sigma)

    # Two overlapping flow waves: short bursts + slower concentration drift
    wave_amp = max(0.4, min(1.8, config.burst_variance))
    flow_multiplier = (
        1.0
        + 0.13 * wave_amp * math.sin(flow_phase)
        + 0.07 * wave_amp * math.sin(flow_phase * 0.27 + 1.3)
    )
    delay *= flow_multiplier

    # Hunt & peck adds extra visual search pauses between keys
    if config.hunt_and_peck and curr_char.isalnum() and rng.random() < 0.18:
        delay *= rng.uniform(1.35, 2.05)

    # Subtle fatigue drift over long sessions (up to +14% slower before a break)
    delay *= 1.0 + max(0.0, min(0.14, fatigue))

    # Slight acceleration ramp right after a long pause
    delay *= max(1.0, warmup_factor)

    low_prev = prev_char.lower()
    low_curr = curr_char.lower()
    bigram = low_prev + low_curr

    if in_fast_word and low_curr.isalpha():
        delay *= 0.87

    if bigram in FAST_BIGRAMS:
        delay *= 0.77
    elif low_prev and low_prev == low_curr and low_curr.isalpha():
        # Same key double-tap is quick once finger is already on it
        delay *= 0.82
    else:
        f_prev = KEY_FINGER.get(low_prev)
        f_curr = KEY_FINGER.get(low_curr)
        if f_prev is not None and f_curr is not None and f_prev != 4 and f_curr != 4:
            if f_prev == f_curr:
                # Same finger jumping to a DIFFERENT key is genuinely slower
                delay *= 1.24
            elif (f_prev < 4) != (f_curr < 4):
                # Alternating hands is faster
                delay *= 0.89
            elif abs(f_prev - f_curr) == 1:
                # Smooth adjacent-finger roll
                delay *= 0.94

    if curr_char.isupper():
        delay *= rng.uniform(1.18, 1.38)
    elif curr_char.isdigit():
        delay *= rng.uniform(1.16, 1.36)
    elif curr_char in '({["\'':
        # Slight hesitation before opening a quote or parenthesis
        delay *= rng.uniform(1.15, 1.42)
    elif not curr_char.isalnum() and not curr_char.isspace():
        delay *= rng.uniform(1.16, 1.40)
    elif curr_char == " ":
        delay *= rng.uniform(0.86, 1.08)

    # Rare micro-stutter on a random letter (like finger momentarily hesitating)
    if curr_char.isalpha() and rng.random() < 0.015:
        delay *= rng.uniform(1.45, 2.05)

    return max(0.016, min(delay, base_mean * 3.6))


def compute_context_pause(
    text: str,
    index: int,
    config: TypingConfig,
    rng: random.Random,
) -> tuple[float, str]:
    """Return ``(pause_seconds, reason)`` to take *after* typing ``text[index]``."""
    scale = max(0.0, config.pause_scale)
    if scale <= 0.0:
        return (0.0, "")

    ch = text[index]
    next_ch = text[index + 1] if index + 1 < len(text) else ""
    prev_ch = text[index - 1] if index > 0 else ""

    # Paragraph break (\n\n) — breathing/thinking reset
    if ch == "\n" and prev_ch == "\n":
        return (rng.uniform(1.25, 2.95) * scale, "paragraph pause")

    # Single line break
    if ch == "\n":
        if next_ch == "\n":
            return (rng.uniform(0.20, 0.45) * scale, "line break")
        return (rng.uniform(0.45, 1.15) * scale, "newline pause")

    # End of sentence (avoid pausing on decimals like 3.14)
    if ch in ".!?" and (next_ch in (" ", "\n", '"', "'", ")", "”", "")):
        # Occasional longer "reread what I just wrote" pause
        if rng.random() < 0.14:
            return (rng.uniform(1.15, 2.35) * scale, "rereading pause")
        return (rng.uniform(0.40, 0.96) * scale, "sentence pause")

    # Closing quote or paren
    if ch in '")]”':
        return (rng.uniform(0.14, 0.34) * scale, "punctuation pause")

    # Clause punctuation
    if ch in ",;:":
        return (rng.uniform(0.18, 0.44) * scale, "punctuation pause")

    # Word-boundary hesitation before a long/complex word or random thinking beat
    if ch == " " and next_ch.isalpha():
        next_word = _extract_word_at(text, index + 1)
        if len(next_word) >= 9 and rng.random() < 0.20:
            return (rng.uniform(0.22, 0.58) * scale, "thinking pause")
        if rng.random() < max(0.0, config.thinking_chance):
            return (rng.uniform(0.32, 0.88) * scale, "thinking pause")

    return (0.0, "")


def pick_neighbor_typo(ch: str, rng: random.Random) -> str | None:
    """Choose a realistic adjacent QWERTY key for ``ch`` (preserving case)."""
    neighbors = QWERTY_NEIGHBORS.get(ch.lower())
    if not neighbors:
        return None
    wrong = rng.choice(neighbors)
    return wrong.upper() if ch.isupper() else wrong


class _Interrupted(Exception):
    """A stop, pause or focus change cut the current action short."""


@dataclass(slots=True)
class _Session:
    """Everything the worker thread knows about the text being typed."""

    text: str
    config: TypingConfig
    directives: dict[int, list[PauseDirective]]
    hotkeys: HotkeyEdgeDetector
    pause_vk: int
    estimator: TimeEstimator
    index: int  # characters of ``text`` that are in the document
    flow_phase: float
    # Characters in the document after ``text[:index]``: a typo being made or fixed
    extra: list[str] = field(default_factory=list)
    plan: FormatPlan = field(default_factory=FormatPlan)
    typos: int = 0
    key_times: deque[float] = field(default_factory=lambda: deque(maxlen=40))
    fatigue: float = 0.0
    warmup_left: int = 2  # start slightly gentler on the very first keys
    fast_word_chars_left: int = 0
    prev_char: str = ""
    started_at: float | None = None
    idle_seconds: float = 0.0  # paused or waiting on a tag

    @property
    def total(self) -> int:
        return len(self.text)

    @property
    def active_seconds(self) -> float:
        if self.started_at is None:
            return 0.0
        return max(0.0, time.perf_counter() - self.started_at - self.idle_seconds)

    @property
    def eta_seconds(self) -> float:
        tags = sum(
            d.average_seconds()
            for index, group in self.directives.items()
            if index >= self.index
            for d in group
        )
        return self.estimator.remaining(self.index, self.active_seconds) + tags


class HumanTypingEngine:
    """Threaded human-like autotyper with global hotkeys and focus guard."""

    def __init__(
        self,
        backend: KeyboardBackend,
        on_event: EventCallback,
        seed: int | None = None,
    ) -> None:
        self._backend = backend
        self._on_event = on_event
        self._rng = random.Random(seed)

        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()  # set == paused
        self._returning = False  # resumed from our own window; go back to the document first
        self._lock = threading.Lock()

        self._locked_hwnd: int = 0
        self._locked_title: str = ""
        self._running: bool = False

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    @property
    def target_hwnd(self) -> int:
        """The window being typed into, or 0 if none has been chosen yet."""
        return self._locked_hwnd

    def start(self, text: str, config: TypingConfig, start_index: int = 0) -> None:
        """Start typing ``text`` from ``start_index`` in a background worker thread."""
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._pause_event.clear()
            self._returning = False
            self._locked_hwnd = 0
            self._locked_title = ""
            self._running = True

        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        self._thread = threading.Thread(
            target=self._run,
            args=(normalized, config, start_index),
            name="HumanTypingWorker",
            daemon=True,
        )
        self._thread.start()

    def set_paused(self, paused: bool) -> None:
        """Pause or resume from the UI.

        Clicking the UI takes focus from the document, so resuming returns there first.
        """
        if not self._running:
            return
        if paused:
            self._returning = False
            self._pause_event.set()
        elif self._pause_event.is_set():
            self._returning = True
            self._pause_event.clear()

    def stop(self) -> None:
        """Request immediate stop."""
        self._stop_event.set()
        self._pause_event.clear()

    # ---- events -----------------------------------------------------------

    def _emit(self, event: TypingEvent) -> None:
        try:
            self._on_event(event)
        except Exception:
            pass

    def _report(self, s: _Session, kind: str, **details: object) -> None:
        """Emit an event describing the session's current position."""
        values: dict = {
            "index": s.index,
            "total": s.total,
            "live_wpm": self._calc_live_wpm(s.key_times),
            "typos_made": s.typos,
            "eta_seconds": s.eta_seconds,
            "active_seconds": s.active_seconds,
            "stray_chars": len(s.extra),
            "window_title": self._locked_title,
        }
        self._emit(TypingEvent(kind=kind, **{**values, **details}))

    # ---- interruption -----------------------------------------------------

    def _poll_hotkeys(self, s: _Session) -> None:
        for vk in s.hotkeys.poll():
            if vk != s.pause_vk:
                self._stop_event.set()
            elif self._pause_event.is_set() or self._returning:
                hwnd, title = self._backend.get_foreground_window()
                if self._backend.is_own_window(hwnd):
                    self._returning = True  # never type into Keyr itself
                    self._pause_event.clear()
                    continue
                if hwnd and hwnd != self._locked_hwnd:
                    self._lock_window(s, hwnd, title)
                self._returning = False
                self._pause_event.clear()
                self._report(s, "resumed", detail="Resumed")
            else:
                self._pause_event.set()
                self._report(s, "paused", detail=f"Paused · press {s.config.pause_key} to continue")

    def _lock_window(self, s: _Session, hwnd: int, title: str) -> None:
        """Make ``hwnd`` the target window and plan for its text format."""
        moved = bool(self._locked_hwnd)
        self._locked_hwnd, self._locked_title = hwnd, title
        if moved:
            s.extra.clear()  # left behind in the old window; nothing to fix in this one
        if not moved or s.config.format_profile == "auto":
            s.plan = build_plan(s.text, resolve_profile(s.config.format_profile, title))
            if moved:
                s.plan.before.pop(s.index, None)

    def _in_target_window(self) -> bool:
        return not self._locked_hwnd or (
            self._backend.get_foreground_window()[0] == self._locked_hwnd
        )

    def _focus_ok(self, s: _Session) -> bool:
        """Pause and return False if the window changed and we shouldn't type into it.

        That is any other window with the focus guard on, and always Keyr's own.
        """
        if self._in_target_window():
            return True
        hwnd, title = self._backend.get_foreground_window()
        if not s.config.focus_guard and not self._backend.is_own_window(hwnd):
            return True
        self._pause_event.set()
        self._report(s, "focus_lost", detail=f"Switched to: {title or 'Another window'}")
        return False

    def _checkpoint(self, s: _Session) -> None:
        """Raise ``_Interrupted`` if a stop or pause was requested."""
        self._poll_hotkeys(s)
        if self._stop_event.is_set() or self._pause_event.is_set() or self._returning:
            raise _Interrupted

    def _before_key(self, s: _Session) -> None:
        """Raise ``_Interrupted`` unless it is fine to press a key right now."""
        self._checkpoint(s)
        if not self._focus_ok(s):
            raise _Interrupted

    def _sleep(self, s: _Session, seconds: float) -> None:
        """Sleep in 20ms slices, raising ``_Interrupted`` on a stop or pause."""
        end_time = time.perf_counter() + max(0.0, seconds)
        while True:
            self._checkpoint(s)
            remaining = end_time - time.perf_counter()
            if remaining <= 0:
                return
            time.sleep(min(0.02, remaining))

    def _wait_while_paused(self, s: _Session) -> None:
        began = time.perf_counter()
        while self._pause_event.is_set() and not self._stop_event.is_set():
            self._poll_hotkeys(s)
            time.sleep(0.025)
        s.idle_seconds += time.perf_counter() - began
        s.warmup_left = 2

    def _return_to_target(self, s: _Session) -> None:
        """After a resume from the UI, get back to the document before typing."""
        began = time.perf_counter()
        if not self._in_target_window():
            self._backend.focus_window(self._locked_hwnd)
        asked = False
        while self._returning and not (self._stop_event.is_set() or self._pause_event.is_set()):
            if self._in_target_window():
                time.sleep(0.15)  # let the app put the cursor back
                self._returning = False
                self._report(s, "resumed", detail="Resumed")
                break
            if not asked and time.perf_counter() - began > 0.5:
                asked = True
                self._report(s, "refocus", detail="Click your document to continue")
            self._poll_hotkeys(s)
            time.sleep(0.025)
        s.idle_seconds += time.perf_counter() - began
        s.warmup_left = 2

    def _repair(self, s: _Session) -> None:
        """Remove what an interrupted typo left behind, keeping the part that is correct.

        Runs even while pausing or stopping, so it doesn't raise ``_Interrupted``. If the
        document isn't focused the characters stay recorded in ``s.extra``.
        """
        keep = 0
        for typed, wanted in zip(s.extra, s.text[s.index : s.index + len(s.extra)]):
            if typed != wanted:
                break
            keep += 1
        while len(s.extra) > keep:
            if not self._in_target_window():
                return
            self._backend.press_backspace(hold_seconds=0.02)
            s.extra.pop()
            time.sleep(0.02)
        s.index += keep
        s.extra.clear()

    # ---- keystrokes -------------------------------------------------------

    def _hold(self, s: _Session, ch: str) -> float:
        return compute_key_hold_seconds(ch, s.config.wpm, self._rng)

    def _key_delay(self, s: _Session, prev: str, ch: str, **feel: float) -> float:
        return compute_char_delay(prev, ch, s.config, s.flow_phase, self._rng, **feel)

    def _type_extra(self, s: _Session, ch: str) -> None:
        """Type a character that is part of a typo or its correction."""
        self._before_key(s)
        self._backend.type_char(ch, hold_seconds=self._hold(s, ch))
        s.extra.append(ch)
        s.key_times.append(time.perf_counter())

    def _type_extra_run(self, s: _Session, chars: str) -> None:
        for i, ch in enumerate(chars):
            if i:
                self._sleep(s, self._key_delay(s, chars[i - 1], ch, fatigue=s.fatigue))
            self._type_extra(s, ch)

    def _backspace(self, s: _Session, count: int) -> None:
        """Press backspace ``count`` times with realistic brisk accelerating cadence."""
        for n in range(count):
            self._before_key(s)
            self._backend.press_backspace(hold_seconds=self._hold(s, "\b"))
            s.extra.pop()
            # First backspace slightly deliberate; repeated taps speed up slightly
            low, high = (0.075, 0.135) if n == 0 else (0.042, 0.088)
            self._sleep(s, self._rng.uniform(low, high))

    def _type_wanted(self, s: _Session, ch: str) -> None:
        self._before_key(s)
        if ch == "\n" and s.plan.shift_enter:
            self._backend.press_key(VK_RETURN, hold_seconds=self._hold(s, ch), shift=True)
        else:
            self._backend.type_char(ch, hold_seconds=self._hold(s, ch))
        s.key_times.append(time.perf_counter())
        self._advance(s, 1)

    def _advance(self, s: _Session, count: int) -> None:
        """Record that the next ``count`` characters are correctly in the document."""
        s.extra.clear()
        s.index += count
        s.prev_char = s.text[s.index - 1]
        self._report(s, "typing", char=s.prev_char)

    # ---- typos ------------------------------------------------------------

    def _maybe_misspell_word(self, s: _Session, word: str, rate: float) -> bool:
        """Sometimes misspell ``word`` and fix it. Returns True if the word got typed."""
        if rate <= 0 or word.lower() not in COMMON_MISSPELLINGS or self._rng.random() >= rate:
            return False
        wrong = pick_common_misspelling(word, self._rng)
        if not wrong or wrong == word:
            return False

        s.typos += 1
        self._type_extra_run(s, wrong)
        self._report(s, "typo", char=wrong, detail=f"'{wrong}' -> '{word}'")
        self._sleep(s, self._rng.uniform(0.24, 0.58))

        same = 0
        while same < min(len(wrong), len(word)) and wrong[same] == word[same]:
            same += 1
        if self._rng.random() < 0.25:
            same = 0  # sometimes retype the whole word
        self._backspace(s, len(wrong) - same)
        self._sleep(s, self._rng.uniform(0.06, 0.16))
        self._type_extra_run(s, word[same:])

        s.fast_word_chars_left = 0
        self._advance(s, len(word))
        return True

    def _maybe_slip(self, s: _Session, ch: str, rate: float) -> bool:
        """Sometimes hit a wrong key and fix it. Returns True if ``ch`` got typed."""
        if rate <= 0 or not (ch.isalpha() and ch.isascii()) or self._rng.random() >= rate:
            return False
        following = s.text[s.index + 1 : s.index + 3]
        roll = self._rng.random()

        # 1. Adjacent-letter transposition (e.g. "the" -> "hte"), common at high WPM
        if (
            roll < 0.28
            and following[:1].isalpha()
            and following[0].isascii()
            and following[0].lower() != ch.lower()
        ):
            swapped = following[0] + ch
            s.typos += 1
            self._type_extra(s, swapped[0])
            self._sleep(s, max(0.02, self._key_delay(s, swapped[0], ch) * 0.78))
            self._type_extra(s, ch)
            self._report(s, "typo", char=swapped, detail=f"'{swapped}' -> '{swapped[::-1]}'")
            self._sleep(s, self._rng.uniform(0.18, 0.44))
            self._backspace(s, 2)
            self._sleep(s, self._rng.uniform(0.06, 0.14))
            return False

        # 2. Accidental double-tap: the first copy is correct, so only one is removed
        if roll < 0.42:
            s.typos += 1
            self._type_extra(s, ch)
            self._sleep(s, self._rng.uniform(0.04, 0.09))
            self._type_extra(s, ch)
            self._report(s, "typo", char=ch + ch, detail=f"'{ch}{ch}' -> '{ch}'")
            self._sleep(s, self._rng.uniform(0.16, 0.36))
            self._backspace(s, 1)
            self._advance(s, 1)
            return True

        # 3. Neighbor QWERTY key slip (with optional 1-2 char overshoot)
        wrong = pick_neighbor_typo(ch, self._rng)
        if not wrong:
            return False
        s.typos += 1
        self._type_extra(s, wrong)
        for next_ch, chance in zip(following, (0.32, 0.25)):
            if not next_ch.isalpha() or self._rng.random() >= chance:
                break
            self._sleep(s, self._key_delay(s, s.extra[-1], next_ch))
            self._type_extra(s, next_ch)
        self._report(s, "typo", char=wrong, detail=f"'{wrong}' -> '{ch}'")
        self._sleep(s, self._rng.uniform(0.20, 0.48))
        self._backspace(s, len(s.extra))
        self._sleep(s, self._rng.uniform(0.06, 0.16))
        return False

    # ---- main loop --------------------------------------------------------

    def _run_directive(self, s: _Session, directive: PauseDirective) -> None:
        """Execute one inline [pause:...] or [wait] tag."""
        s.warmup_left = 2
        if directive.kind == "wait":
            self._pause_event.set()
            self._report(s, "paused", detail=f"Waiting · press {s.config.pause_key} to continue")
            raise _Interrupted

        began = time.perf_counter()
        end_time = began + directive.sample_seconds(self._rng)
        last_tenth = -1
        try:
            while (remaining := end_time - time.perf_counter()) > 0:
                self._checkpoint(s)
                tenth = math.ceil(remaining * 10)
                if tenth != last_tenth:
                    last_tenth = tenth
                    self._report(
                        s,
                        "tag_pause",
                        countdown_remaining=remaining,
                        detail=f"Pausing · {remaining:.1f}s left",
                    )
                time.sleep(min(0.025, remaining))
        finally:
            s.idle_seconds += time.perf_counter() - began

    def _step(self, s: _Session, char_rate: float, word_rate: float) -> None:
        """Do the next thing at ``s.index``: a tag, a format key, or a character."""
        i = s.index
        if group := s.directives.get(i):
            self._run_directive(s, group.pop(0))
            return
        if keys := s.plan.before.get(i):
            self._sleep(s, self._rng.uniform(0.04, 0.08))
            self._before_key(s)
            vk, shift = keys.pop(0)
            self._backend.press_key(vk, hold_seconds=0.03, shift=shift)
            return
        if i in s.plan.skip:
            self._advance(s, 1)
            return

        ch = s.text[i]
        s.flow_phase += self._rng.uniform(0.09, 0.22)
        s.fatigue = min(0.14, s.fatigue + 0.00035)
        warmup_factor = 1.0 + 0.14 * s.warmup_left
        s.warmup_left = max(0, s.warmup_left - 1)

        word = _extract_word_at(s.text, i)
        if word.lower() in FAST_WORDS:
            s.fast_word_chars_left = len(word)

        if not (word and self._maybe_misspell_word(s, word, word_rate)):
            if not self._maybe_slip(s, ch, char_rate):
                self._type_wanted(s, ch)
        in_fast_word = s.fast_word_chars_left > 0
        s.fast_word_chars_left = max(0, s.fast_word_chars_left - 1)

        if s.index >= s.total:
            return
        self._sleep(
            s,
            self._key_delay(
                s,
                s.prev_char,
                s.text[s.index],
                fatigue=s.fatigue,
                in_fast_word=in_fast_word,
                warmup_factor=warmup_factor,
            ),
        )
        pause, reason = compute_context_pause(s.text, s.index - 1, s.config, self._rng)
        if pause > 0:
            if pause >= 0.40:
                s.warmup_left = 2
            if "paragraph" in reason:
                s.fatigue *= 0.45  # breathing break refreshes you
            self._report(s, "pause_beat", char=s.prev_char, detail=f"{reason} ({pause:.2f}s)")
            self._sleep(s, pause)

    def _countdown(self, s: _Session) -> bool:
        """Give the user time to click into their document. Returns False if stopped."""
        end_time = time.perf_counter() + max(0.0, s.config.start_delay)
        last_tenth = -1
        while True:
            self._poll_hotkeys(s)
            if self._stop_event.is_set():
                return False
            remaining = end_time - time.perf_counter()
            if remaining <= 0:
                return True
            tenth = math.ceil(remaining * 10)
            if tenth != last_tenth:
                last_tenth = tenth
                self._report(
                    s,
                    "countdown",
                    countdown_remaining=remaining,
                    window_title=self._backend.get_foreground_window()[1],
                    detail=f"Click your document... {remaining:.1f}s",
                )
            time.sleep(0.025)

    def _lock_target(self, s: _Session) -> bool:
        """Lock onto the focused window, waiting while it is Keyr's own. False if stopped."""
        self._locked_hwnd = 0
        asked = False
        candidate, since = 0, 0.0
        while True:
            self._poll_hotkeys(s)
            if self._stop_event.is_set():
                return False
            if self._locked_hwnd:
                return True  # chosen by resuming with the hotkey
            hwnd, title = self._backend.get_foreground_window()
            if self._pause_event.is_set() or not hwnd or self._backend.is_own_window(hwnd):
                candidate = 0
                if not asked and not self._pause_event.is_set():
                    asked = True
                    self._report(s, "refocus", detail="Click your document to start")
            else:
                now = time.perf_counter()
                if hwnd != candidate:
                    candidate, since = hwnd, now
                # After asking, allow a moment to place the cursor or pass other windows
                if not asked or now - since >= 1.0:
                    self._lock_window(s, hwnd, title)
                    return True
            time.sleep(0.025)

    def _type_all(self, s: _Session) -> None:
        char_rate, word_rate = effective_typo_rates(s.config)
        while True:
            try:
                self._poll_hotkeys(s)
                if s.extra:
                    self._repair(s)
                if self._stop_event.is_set():
                    return
                if self._pause_event.is_set():
                    self._wait_while_paused(s)
                    continue
                if self._returning:
                    self._return_to_target(s)
                    continue
                if not self._focus_ok(s):
                    continue
                s.extra.clear()  # only left if the window changed with the guard off
                if s.index >= s.total and not (
                    s.directives.get(s.total) or s.plan.before.get(s.total)
                ):
                    return
                self._step(s, char_rate, word_rate)
            except _Interrupted:
                continue

    def _run(self, raw_text: str, config: TypingConfig, start_index: int = 0) -> None:
        s: _Session | None = None
        try:
            text, directives = raw_text, {}
            if config.pause_tags_enabled:
                text, directives = parse_pause_tags(raw_text, config.default_pause_seconds)
            start_index = max(0, min(start_index, len(text)))
            pause_vk = HOTKEY_VKS[config.pause_key]
            stop_vks = {HOTKEY_VKS[config.stop_key]} | ({VK_ESCAPE} if config.esc_stops else set())
            s = _Session(
                text=text,
                config=config,
                directives=directives,
                hotkeys=HotkeyEdgeDetector(self._backend, (*stop_vks, pause_vk)),
                pause_vk=pause_vk,
                estimator=TimeEstimator(text, config, start_index),
                index=start_index,
                flow_phase=self._rng.uniform(0.0, math.tau),
                prev_char=text[start_index - 1] if start_index else "",
            )

            if not self._countdown(s):
                self._report(s, "stopped", detail="Cancelled during countdown")
                return

            if not self._lock_target(s):
                self._report(s, "stopped", detail="Stopped before typing started")
                return
            s.started_at = time.perf_counter()
            self._report(s, "window_locked", detail=f"Locked to: {self._locked_title}")

            self._type_all(s)
            if s.index >= s.total:
                self._report(s, "completed", detail="Finished typing!")
            else:
                self._report(s, "stopped", detail="Stopped by user")
        except Exception as exc:
            detail = f"Error: {exc}"
            if s is not None:
                self._report(s, "error", detail=detail)
            else:
                self._emit(TypingEvent("error", start_index, len(raw_text), detail=detail))
        finally:
            self._running = False
            self._pause_event.clear()

    @staticmethod
    def _calc_live_wpm(timestamps: deque[float]) -> float:
        if len(timestamps) < 2:
            return 0.0
        elapsed = timestamps[-1] - timestamps[0]
        if elapsed <= 0.05:
            return 0.0
        chars = len(timestamps) - 1
        return (chars / 5.0) / (elapsed / 60.0)
