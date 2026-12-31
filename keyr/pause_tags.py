"""Inline pause & wait marker parser for controlled pauses inside pasted text.

Supported tags (case-insensitive):
- ``[pause]``            -> configurable default pause (e.g. 2.0s)
- ``[pause:10s]``        -> 10.0s exact pause
- ``[pause:1.5s]``       -> 1.5s exact pause
- ``[pause:500ms]``      -> 0.5s exact pause
- ``[pause:1m]``         -> 60.0s exact pause
- ``[pause:1m30s]``      -> 90.0s exact pause
- ``[pause:10-15s]``     -> random pause between 10.0s and 15.0s
- ``[pause:30-45s]``     -> random pause between 30.0s and 45.0s
- ``[pause:1m-1m30s]``   -> random pause between 60.0s and 90.0s
- ``[wait]``             -> pause until user presses F8 or clicks Resume
"""

from __future__ import annotations

from dataclasses import dataclass
import random
import re

_DURATION_ATOM = r"(?:\d+(?:\.\d+)?\s*m(?:\s*\d+(?:\.\d+)?\s*s?)?|\d+(?:\.\d+)?\s*(?:ms|s)?)"
_SPEC_PATTERN = rf"\s*{_DURATION_ATOM}(?:\s*-\s*{_DURATION_ATOM})?\s*"

# Matches [pause], [pause:...], or [wait]
PAUSE_TAG_RE = re.compile(
    rf"\[(?:(?P<wait>wait)|pause(?::(?P<spec>{_SPEC_PATTERN}))?)\]",
    re.IGNORECASE,
)


@dataclass(slots=True)
class PauseDirective:
    """A timed pause or manual wait placed at a specific character index."""

    kind: str  # "pause" | "wait"
    min_seconds: float = 0.0
    max_seconds: float = 0.0
    raw: str = ""

    def sample_seconds(self, rng: random.Random) -> float:
        if self.kind != "pause":
            return 0.0
        if self.max_seconds <= self.min_seconds:
            return max(0.0, self.min_seconds)
        return rng.uniform(self.min_seconds, self.max_seconds)

    def average_seconds(self) -> float:
        if self.kind != "pause":
            return 0.0
        return (self.min_seconds + self.max_seconds) * 0.5


def _parse_single_duration(token: str, fallback_scale: float = 1.0) -> float:
    t = token.strip().lower().replace(" ", "")
    if not t:
        return 0.0
    m_combo = re.fullmatch(r"(\d+(?:\.\d+)?)m(?:(\d+(?:\.\d+)?)s?)?", t)
    if m_combo:
        mins = float(m_combo.group(1))
        secs = float(m_combo.group(2)) if m_combo.group(2) else 0.0
        return mins * 60.0 + secs
    if t.endswith("ms"):
        return float(t[:-2]) * 0.001
    if t.endswith("s"):
        return float(t[:-1])
    return float(t) * fallback_scale


def _parse_spec(spec: str | None, default_seconds: float) -> tuple[float, float]:
    if not spec or not spec.strip():
        d = max(0.1, float(default_seconds))
        return (d, d)

    cleaned = spec.strip().lower()
    if "-" in cleaned:
        left, right = cleaned.split("-", 1)
        # If the right side has a unit like ms/s and left side is bare number, inherit unit
        r_trim = right.strip()
        fallback = 0.001 if r_trim.endswith("ms") else 1.0
        a = max(0.0, _parse_single_duration(left, fallback_scale=fallback))
        b = max(0.0, _parse_single_duration(right, fallback_scale=fallback))
        lo, hi = (a, b) if a <= b else (b, a)
        return (min(lo, 600.0), min(hi, 600.0))

    val = max(0.0, min(600.0, _parse_single_duration(cleaned, fallback_scale=1.0)))
    return (val, val)


def parse_pause_tags(
    text: str,
    default_seconds: float = 2.0,
) -> tuple[str, dict[int, list[PauseDirective]]]:
    """Strip inline pause/wait tags from ``text`` and return ``(clean_text, directives)``."""
    if "[" not in text:
        return (text, {})

    out_parts: list[str] = []
    directives: dict[int, list[PauseDirective]] = {}
    out_len = 0
    cursor = 0

    for match in PAUSE_TAG_RE.finditer(text):
        start, end = match.span()
        if start > cursor:
            chunk = text[cursor:start]
            out_parts.append(chunk)
            out_len += len(chunk)

        if match.group("wait"):
            d = PauseDirective(kind="wait", raw=match.group(0))
        else:
            lo, hi = _parse_spec(match.group("spec"), default_seconds)
            d = PauseDirective(kind="pause", min_seconds=lo, max_seconds=hi, raw=match.group(0))

        directives.setdefault(out_len, []).append(d)
        cursor = end

    if cursor < len(text):
        out_parts.append(text[cursor:])

    return ("".join(out_parts), directives)


def strip_pause_tags(text: str) -> str:
    """Return ``text`` with all inline pause/wait tags removed."""
    if "[" not in text:
        return text
    return PAUSE_TAG_RE.sub("", text)


def total_pause_tag_seconds(text: str, default_seconds: float = 2.0) -> float:
    """Estimate total seconds of inline ``[pause:...]`` tags in ``text``."""
    _clean, directives = parse_pause_tags(text, default_seconds=default_seconds)
    return sum(
        d.average_seconds()
        for group in directives.values()
        for d in group
    )
