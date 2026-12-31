"""Per-app text formats that keep editors' auto-formatting from garbling the text.

A format profile is turned into a ``FormatPlan``: characters to skip because the
app inserts them itself, and extra key presses to make before a given character.
Indices refer to the text after pause tags have been stripped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from .win_input import VK_DELETE, VK_HOME, VK_RETURN, VK_TAB

KeyPress = tuple[int, bool]  # (virtual key, with Shift)


@dataclass(frozen=True, slots=True)
class FormatProfile:
    """How a kind of app treats typed text."""

    id: str
    label: str
    hint: str
    shift_enter: bool = False
    clear_indent: bool = False
    auto_lists: bool = False
    auto_brackets: bool = False


FORMAT_PROFILES: dict[str, FormatProfile] = {
    p.id: p
    for p in (
        FormatProfile("plain", "Exact keys", "Types every character as written."),
        FormatProfile("auto", "Detect from window", "Picks a format from the window title when typing starts."),
        FormatProfile(
            "docs",
            "Documents",
            "Lets Google Docs or Word continue bullets and numbering.",
            auto_lists=True,
        ),
        FormatProfile(
            "chat",
            "Chat",
            "New lines use Shift+Enter, so messages aren't sent early.",
            shift_enter=True,
        ),
        FormatProfile(
            "code",
            "Code editor",
            "Removes automatic indents and brackets. Start on an empty line at the end of the file.",
            clear_indent=True,
            auto_brackets=True,
        ),
    )
}

# Compared with whole segments of a window title, so a document that merely
# mentions an app ("Slack notes - Google Docs") is not mistaken for it.
_TITLE_NAMES: dict[str, str] = {
    "google docs": "docs",
    "word": "docs",
    "microsoft word": "docs",
    "libreoffice writer": "docs",
    "slack": "chat",
    "discord": "chat",
    "microsoft teams": "chat",
    "whatsapp": "chat",
    "messenger": "chat",
    "telegram": "chat",
    "telegram web": "chat",
    "chatgpt": "chat",
    "claude": "chat",
    "visual studio code": "code",
    "cursor": "code",
    "windsurf": "code",
    "microsoft visual studio": "code",
    "sublime text": "code",
    "pycharm": "code",
    "intellij idea": "code",
    "webstorm": "code",
}


def detect_profile(window_title: str) -> FormatProfile:
    """Pick a profile from a window title, or the plain one if it isn't recognised."""
    for segment in reversed(re.split(r"\s+[-|–—]\s+", window_title)):
        name = re.sub(r"^\(\d+\)\s*", "", segment.strip()).lower()
        if name in _TITLE_NAMES:
            return FORMAT_PROFILES[_TITLE_NAMES[name]]
    return FORMAT_PROFILES["plain"]


def resolve_profile(profile_id: str, window_title: str) -> FormatProfile:
    if profile_id == "auto":
        return detect_profile(window_title)
    return FORMAT_PROFILES.get(profile_id, FORMAT_PROFILES["plain"])


@dataclass(slots=True)
class FormatPlan:
    """Adjustments for one text: indices to skip and keys to press before an index."""

    shift_enter: bool = False
    skip: set[int] = field(default_factory=set)
    before: dict[int, list[KeyPress]] = field(default_factory=dict)

    def press_before(self, index: int, *keys: KeyPress) -> None:
        if keys:
            self.before.setdefault(index, []).extend(keys)


_LIST_ITEM_RE = re.compile(r"([ \t]*)([-*]|\d+[.)])[ ]+(?=\S)")
_ENTER: KeyPress = (VK_RETURN, False)


def build_plan(text: str, profile: FormatProfile) -> FormatPlan:
    plan = FormatPlan(shift_enter=profile.shift_enter)
    if profile.auto_brackets:
        _plan_brackets(text, plan)
    if profile.clear_indent:
        # Select whatever indent the editor added; the next character replaces it.
        for i, ch in enumerate(text[:-1]):
            if ch == "\n":
                plan.press_before(i + 1, (VK_HOME, True))
    if profile.auto_lists:
        _plan_lists(text, plan)
    return plan


def _plan_brackets(text: str, plan: FormatPlan) -> None:
    """Delete the closing bracket or quote an editor inserts after an opening one."""
    for i, ch in enumerate(text):
        prev = text[i - 1] if i else ""
        opens_quote = ch in "\"'" and (not prev or prev.isspace() or prev in "([{=,:")
        if ch in "([{" or opens_quote:
            plan.press_before(i + 1, (VK_DELETE, False))


def _plan_lists(text: str, plan: FormatPlan) -> None:
    """Skip markers the app repeats after Enter, and leave or nest lists by key."""
    indents: list[int] = []  # indent of each open list level
    kinds: list[str] = []
    pos = 0
    for line in text.split("\n"):
        match = _LIST_ITEM_RE.match(line)
        if match:
            indent = len(match.group(1).expandtabs(4))
            kind = "number" if match.group(2)[0].isdigit() else "bullet"
            indent_end = pos + match.end(1)
            old_depth = len(indents)
            while len(indents) > 1 and indent < indents[-1]:
                indents.pop()
                kinds.pop()
            continues = bool(indents)
            if not indents or indent > indents[-1]:
                indents.append(indent)
                kinds.append(kind)
            elif kinds[-1] != kind:
                # A different marker at the same level starts a new list.
                plan.press_before(pos, *[_ENTER] * old_depth)
                indents[:], kinds[:] = [indent], [kind]
                continues = False
            if continues:
                plan.skip.update(range(pos, pos + match.end()))
                shift = len(indents) - old_depth
                plan.press_before(pos, *[(VK_TAB, shift < 0)] * abs(shift))
            else:
                plan.skip.update(range(pos, indent_end))
        elif indents and pos < len(text):
            # Each Enter on an empty item leaves one level
            plan.press_before(pos, *[_ENTER] * len(indents))
            indents.clear()
            kinds.clear()
        pos += len(line) + 1
