"""Tests for interruptions, text formats, hotkeys, personas, test runs and estimates.

The engine runs on a simulated clock here, so interrupting it at many random
moments is quick and repeatable.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
import random
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from rich.console import Console

from keyr import typing_engine
from keyr.app import KeyrMultitool
from keyr.formats import FORMAT_PROFILES, detect_profile
from keyr.overlay import KeyrBridge
from keyr.personas import (
    BUILTIN_PERSONAS,
    apply_persona,
    delete_custom_persona,
    find_persona,
    load_custom_personas,
    save_custom_persona,
)
from keyr.settings import apply_settings
from keyr.state import load_checkpoint, load_prefs, save_checkpoint, save_prefs
from keyr.typing_engine import HumanTypingEngine, TimeEstimator, TypingConfig, TypingEvent
from keyr.win_input import (
    HOTKEY_VKS,
    KEYEVENTF_EXTENDEDKEY,
    VK_DELETE,
    VK_ESCAPE,
    VK_HOME,
    VK_RETURN,
    VK_TAB,
    WindowsKeyboard,
)

F8 = HOTKEY_VKS["F8"]
DOC, OTHER, KEYR = 1, 2, 3
SAMPLE = "The school definitely received because their friend, Bob, believes it.\nNext line here."

_tmp_appdata = tempfile.TemporaryDirectory()
_env_patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": _tmp_appdata.name})


def setUpModule() -> None:
    _env_patch.start()


def tearDownModule() -> None:
    _env_patch.stop()
    _tmp_appdata.cleanup()


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def perf_counter(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.001)


class TextBox:
    """A plain text field."""

    def __init__(self) -> None:
        self.text = ""

    def type(self, ch: str) -> None:
        self.text += ch

    def backspace(self) -> None:
        assert self.text, "Backspace pressed in an empty document"
        self.text = self.text[:-1]

    def key(self, vk: int, shift: bool) -> None:
        raise AssertionError(f"Unexpected key {vk}")


class ChatBox(TextBox):
    def type(self, ch: str) -> None:
        assert ch != "\n", "Enter would send the message"
        super().type(ch)

    def key(self, vk: int, shift: bool) -> None:
        assert (vk, shift) == (VK_RETURN, True)
        self.text += "\n"


class CodeEditor(TextBox):
    """Copies the indent on Enter and closes brackets and quotes automatically."""

    PAIRS = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'"}

    def __init__(self) -> None:
        super().__init__()
        self.after = ""  # text right of the cursor
        self.selected = 0

    def _replace_selection(self) -> None:
        self.text = self.text[: len(self.text) - self.selected]
        self.selected = 0

    def type(self, ch: str) -> None:
        self._replace_selection()
        if self.after.startswith(ch):
            self.after = self.after[1:]
            self.text += ch
        elif ch == "\n":
            line = self.text.rsplit("\n", 1)[-1]
            indent = line[: len(line) - len(line.lstrip())]
            self.text += "\n" + indent + ("    " if line.endswith((":", "{")) else "")
        else:
            is_quote = ch in "\"'"
            after_word = self.text[-1:].isalnum()
            self.text += ch
            if ch in self.PAIRS and not (is_quote and after_word):
                self.after = self.PAIRS[ch] + self.after

    def key(self, vk: int, shift: bool) -> None:
        if (vk, shift) == (VK_HOME, True):
            self.selected = len(self.text.rsplit("\n", 1)[-1])
        elif (vk, shift) == (VK_DELETE, False):
            self.after = self.after[1:]
        else:
            super().key(vk, shift)


class DocsEditor(TextBox):
    """Turns "- " and "1. " into lists and continues them on Enter."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[list] = [[None, 0, ""]]  # kind, depth, text

    def type(self, ch: str) -> None:
        line = self.lines[-1]
        if ch == "\n":
            self.key(VK_RETURN, False)
            return
        line[2] += ch
        if line[0] is None and line[2] in ("- ", "* ", "1. "):
            line[0], line[2] = ("number" if line[2] == "1. " else "bullet"), ""

    def backspace(self) -> None:
        assert self.lines[-1][2], "Backspace pressed on an empty line"
        self.lines[-1][2] = self.lines[-1][2][:-1]

    def key(self, vk: int, shift: bool) -> None:
        line = self.lines[-1]
        if (vk, shift) == (VK_RETURN, False):
            if line[0] and not line[2]:
                if line[1]:
                    line[1] -= 1
                else:
                    line[0] = None
            else:
                self.lines.append([line[0], line[1], ""])
        elif vk == VK_TAB:
            line[1] += -1 if shift else 1
        else:
            super().key(vk, shift)


class Desktop:
    """Keyboard backend with a document, another window and scheduled user actions."""

    def __init__(self, clock: Clock, doc: TextBox | None = None, title: str = "Doc") -> None:
        self.clock = clock
        self.windows = {DOC: doc or TextBox(), OTHER: TextBox(), KEYR: TextBox()}
        self.titles = {DOC: title, OTHER: "Other", KEYR: "Keyr"}
        self.focus_works = True
        self.presses: list[tuple[float, int]] = []  # (time, key)
        self.focus: list[tuple[float, int]] = [(0.0, DOC)]  # (from time, window)
        self.fail_after: int | None = None

    @property
    def doc(self) -> TextBox:
        return self.windows[DOC]

    def _focused(self) -> int:
        return [w for t, w in self.focus if t <= self.clock.now][-1]

    def type_char(self, ch: str, hold_seconds: float = 0.0) -> None:
        if self.fail_after is not None:
            if self.fail_after == 0:
                raise OSError("SendInput failed")
            self.fail_after -= 1
        self.windows[self._focused()].type(ch)
        self.clock.sleep(hold_seconds)

    def press_backspace(self, hold_seconds: float = 0.0) -> None:
        self.windows[self._focused()].backspace()
        self.clock.sleep(hold_seconds)

    def press_key(self, vk: int, hold_seconds: float = 0.0, shift: bool = False) -> None:
        self.windows[self._focused()].key(vk, shift)
        self.clock.sleep(hold_seconds)

    def get_foreground_window(self) -> tuple[int, str]:
        window = self._focused()
        return (window, self.titles[window])

    def is_own_window(self, hwnd: int) -> bool:
        return hwnd == KEYR

    def focus_window(self, hwnd: int) -> None:
        if self.focus_works and self._focused() == KEYR:
            self.focus.append((self.clock.now, hwnd))

    def is_key_down(self, vk_code: int) -> bool:
        return any(vk == vk_code and t <= self.clock.now < t + 0.15 for t, vk in self.presses)


def fast_config(**changes: object) -> TypingConfig:
    values = {"wpm": 90.0, "start_delay": 0.0, "typo_rate": 0.15, "common_misspell_rate": 0.6}
    return TypingConfig(**{**values, **changes})


def run(desktop: Desktop, text: str, config: TypingConfig, seed: int = 0, start: int = 0,
        on_event=None, clicks: list[tuple[float, bool]] = ()) -> list[TypingEvent]:
    """Type ``text`` on the simulated clock and return the engine's events.

    ``clicks`` are (time, paused) uses of the UI's Pause/Resume button.
    """
    events: list[TypingEvent] = []

    def record(event: TypingEvent) -> None:
        events.append(event)
        if on_event is not None:
            on_event(event)
        if desktop.clock.now > 3600:
            engine.stop()

    engine = HumanTypingEngine(desktop, record, seed=seed)
    engine._running = True
    pending = list(clicks)

    def sleep(seconds: float) -> None:
        desktop.clock.sleep(seconds)
        while pending and pending[0][0] <= desktop.clock.now:
            engine.set_paused(pending.pop(0)[1])
        if desktop.clock.now > 3600:  # nothing will happen any more; fail rather than hang
            engine.stop()

    with mock.patch.object(
        typing_engine, "time", SimpleNamespace(perf_counter=desktop.clock.perf_counter, sleep=sleep)
    ):
        engine._run(text, config, start)
    return events


class TestInterruptions(unittest.TestCase):
    SEEDS = range(250)

    def test_pausing_leaves_no_typo_behind(self) -> None:
        cut_typos = 0
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                desktop = Desktop(Clock())
                at = random.Random(seed).uniform(0.5, 12.0)
                desktop.presses = [(at, F8), (at + 5.0, F8)]
                seen: list[str] = []
                desktop_sleep = desktop.clock.sleep

                def sleep(seconds: float) -> None:
                    desktop_sleep(seconds)
                    if at + 3.0 < desktop.clock.now < at + 4.9:
                        seen.append(desktop.doc.text)

                desktop.clock.sleep = sleep
                events = run(desktop, SAMPLE, fast_config(), seed)
                self.assertTrue(seen)
                self.assertTrue(all(SAMPLE.startswith(t) for t in seen), seen[:1])
                self.assertEqual(len(set(seen)), 1, "typed while paused")
                self.assertEqual(desktop.doc.text, SAMPLE)
                self.assertEqual(events[-1].kind, "completed")
                cut_typos += any(e.kind == "paused" and e.stray_chars for e in events)
        self.assertGreater(cut_typos, 20, "too few pauses landed inside a typo")

    def test_losing_focus_never_touches_the_other_window(self) -> None:
        cut_typos = 0
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                desktop = Desktop(Clock())
                at = random.Random(seed).uniform(0.5, 12.0)
                desktop.focus += [(at, OTHER), (at + 3.0, DOC)]
                desktop.presses = [(at + 4.0, F8)]
                events = run(desktop, SAMPLE, fast_config(), seed)
                self.assertEqual(desktop.windows[OTHER].text, "")
                self.assertEqual(desktop.doc.text, SAMPLE)
                cut_typos += any(e.kind == "focus_lost" and e.stray_chars for e in events)
        self.assertGreater(cut_typos, 20)

    def test_stopping_reports_exactly_what_is_in_the_document(self) -> None:
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                desktop = Desktop(Clock())
                desktop.presses = [(random.Random(seed).uniform(0.5, 10.0), VK_ESCAPE)]
                last = run(desktop, SAMPLE, fast_config(), seed)[-1]
                self.assertEqual(last.kind, "stopped")
                self.assertEqual(last.stray_chars, 0)
                self.assertEqual(desktop.doc.text, SAMPLE[: last.index])
                run(desktop, SAMPLE, fast_config(), seed, start=last.index)
                self.assertEqual(desktop.doc.text, SAMPLE)

    def test_stopping_in_another_window_reports_stray_letters(self) -> None:
        stray = 0
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                desktop = Desktop(Clock())
                at = random.Random(seed).uniform(0.5, 10.0)
                desktop.focus.append((at, OTHER))
                desktop.presses = [(at + 2.0, VK_ESCAPE)]
                last = run(desktop, SAMPLE, fast_config(), seed)[-1]
                self.assertEqual(desktop.windows[OTHER].text, "")
                self.assertEqual(len(desktop.doc.text), last.index + last.stray_chars)
                self.assertTrue(desktop.doc.text.startswith(SAMPLE[: last.index]))
                stray += last.stray_chars > 0
        self.assertGreater(stray, 20)

    def test_error_reports_position(self) -> None:
        desktop = Desktop(Clock())
        desktop.fail_after = 20
        last = run(desktop, SAMPLE, fast_config(typo_enabled=False))[-1]
        self.assertEqual((last.kind, last.index), ("error", 20))
        self.assertEqual(desktop.doc.text, SAMPLE[:20])

    def test_wait_tag_and_timed_tags(self) -> None:
        desktop = Desktop(Clock())
        desktop.presses = [(30.0, F8)]
        events = run(desktop, "One[wait] two[pause:4s][pause:3s] three", fast_config())
        self.assertEqual(desktop.doc.text, "One two three")
        self.assertGreater(desktop.clock.now, 37.0)
        self.assertLess(events[-1].active_seconds, 15.0)


class TestPauseButton(unittest.TestCase):
    """Clicking Keyr's own buttons moves focus from the document to Keyr."""

    SEEDS = range(150)

    def check(self, desktop: Desktop, seed: int, clicks: list[tuple[float, bool]], **config) -> list:
        events = run(desktop, SAMPLE, fast_config(**config), seed, clicks=clicks)
        self.assertEqual(desktop.windows[KEYR].text, "")
        self.assertEqual(desktop.windows[OTHER].text, "")
        self.assertEqual(desktop.doc.text, SAMPLE)
        self.assertEqual(events[-1].kind, "completed")
        return [e.kind for e in events if e.kind in ("resumed", "refocus", "focus_lost")]

    def test_resume_returns_to_the_document(self) -> None:
        for guard in (True, False):
            for seed in self.SEEDS:
                with self.subTest(seed=seed, guard=guard):
                    desktop = Desktop(Clock())
                    at = random.Random(seed).uniform(0.5, 10.0)
                    desktop.focus.append((at, KEYR))
                    kinds = self.check(
                        desktop, seed, [(at + 0.1, True), (at + 3.0, False)], focus_guard=guard
                    )
                    self.assertNotIn("refocus", kinds)
                    self.assertEqual(kinds.count("resumed"), 1)

    def test_resume_waits_if_focus_cannot_be_moved(self) -> None:
        for seed in self.SEEDS:
            with self.subTest(seed=seed):
                desktop = Desktop(Clock())
                desktop.focus_works = False
                at = random.Random(seed).uniform(0.5, 10.0)
                desktop.focus += [(at, KEYR), (at + 6.0, DOC)]
                kinds = self.check(desktop, seed, [(at, True), (at + 3.0, False)])
                self.assertEqual(kinds[-2:], ["refocus", "resumed"])

    def test_pausing_again_while_waiting(self) -> None:
        desktop = Desktop(Clock())
        desktop.focus_works = False
        desktop.focus += [(2.0, KEYR), (8.0, DOC)]
        clicks = [(2.0, True), (4.0, False), (6.0, True), (12.0, False)]
        self.check(desktop, 0, clicks)
        self.assertGreater(desktop.clock.now, 12.0)

    def test_hotkey_never_targets_keyr_itself(self) -> None:
        desktop = Desktop(Clock())
        desktop.focus.append((2.0, KEYR))
        desktop.presses = [(5.0, F8)]
        self.check(desktop, 0, [(2.0, True)])

    def test_hotkey_picks_a_new_window_while_waiting(self) -> None:
        desktop = Desktop(Clock())
        desktop.focus_works = False
        desktop.focus += [(2.0, KEYR), (6.0, OTHER)]
        desktop.presses = [(7.0, F8)]
        run(desktop, SAMPLE, fast_config(typo_enabled=False), clicks=[(2.0, True), (4.0, False)])
        self.assertEqual(desktop.doc.text + desktop.windows[OTHER].text, SAMPLE)


class TestCountdown(unittest.TestCase):
    """The countdown can end while Keyr's own window still has focus."""

    def start(self, focus: list, presses: list = (), clicks: list = ()) -> tuple[Desktop, list]:
        desktop = Desktop(Clock())
        desktop.focus = [(0.0, KEYR), *focus]
        desktop.presses = list(presses)
        events = run(desktop, SAMPLE, fast_config(start_delay=2.0), clicks=clicks)
        self.assertEqual(desktop.windows[KEYR].text, "")
        return desktop, [e for e in events if e.kind not in ("typing", "typo", "pause_beat", "countdown")]

    def test_waits_for_a_document(self) -> None:
        desktop, events = self.start([(6.0, DOC)])
        self.assertEqual([e.kind for e in events], ["refocus", "window_locked", "completed"])
        self.assertEqual(desktop.doc.text, SAMPLE)

    def test_ignores_windows_passed_on_the_way(self) -> None:
        desktop, _ = self.start([(6.0, OTHER), (6.5, DOC)])
        self.assertEqual((desktop.windows[OTHER].text, desktop.doc.text), ("", SAMPLE))

    def test_starts_at_once_if_a_document_is_focused(self) -> None:
        _, events = self.start([(1.0, DOC)])
        self.assertEqual([e.kind for e in events], ["window_locked", "completed"])

    def test_can_be_stopped_while_waiting(self) -> None:
        desktop, events = self.start([], presses=[(5.0, VK_ESCAPE)])
        self.assertEqual([e.kind for e in events], ["refocus", "stopped"])
        self.assertEqual(desktop.doc.text, "")

    def test_paused_while_waiting(self) -> None:
        # Visiting another window while paused doesn't make it the target
        desktop, _ = self.start([(5.0, OTHER), (9.0, KEYR), (12.0, DOC)], clicks=[(4.0, True), (10.0, False)])
        self.assertEqual((desktop.windows[OTHER].text, desktop.doc.text), ("", SAMPLE))

    def test_hotkey_resume_while_waiting(self) -> None:
        desktop, _ = self.start([(5.0, DOC)], presses=[(7.0, F8)], clicks=[(4.0, True)])
        self.assertEqual(desktop.doc.text, SAMPLE)


class TestHotkeys(unittest.TestCase):
    def test_custom_keys(self) -> None:
        config = fast_config(pause_key="F2", stop_key="Pause", esc_stops=False)
        desktop = Desktop(Clock())
        desktop.presses = [
            (1.0, VK_ESCAPE),
            (2.0, F8),
            (3.0, HOTKEY_VKS["F2"]),
            (5.0, HOTKEY_VKS["F2"]),
            (6.0, HOTKEY_VKS["Pause"]),
        ]
        events = run(desktop, SAMPLE, config)
        kinds = [e.kind for e in events if e.kind in ("paused", "resumed", "stopped", "completed")]
        self.assertEqual(kinds, ["paused", "resumed", "stopped"])
        self.assertGreater(desktop.clock.now, 5.9)

    def test_navigation_keys_are_sent_as_extended(self) -> None:
        keyboard = WindowsKeyboard()
        with mock.patch.object(keyboard, "_send_keybd") as send:
            keyboard.press_key(VK_DELETE, hold_seconds=0)
        self.assertTrue(all(call.args[2] & KEYEVENTF_EXTENDEDKEY for call in send.call_args_list))
        self.assertEqual(send.call_count, 2)


class TestFormats(unittest.TestCase):
    def check(self, editor: TextBox, profile: str, text: str) -> None:
        for seed in range(20):
            editor.__init__()
            events = run(Desktop(Clock(), editor), text, fast_config(format_profile=profile), seed)
            self.assertEqual(events[-1].kind, "completed", events[-1].detail)

    def test_code(self) -> None:
        code = (
            'def greet(names):\n    for n in names:\n        print("Hi", {n: [1, (2)]})\n\n'
            "    return \"it's fine\"\n\nif (a) {\n    call('x');\n}\nend"
        )
        editor = CodeEditor()
        self.check(editor, "code", code)
        self.assertEqual(editor.text + editor.after, code)
        with self.assertRaises(AssertionError):
            self.check(editor, "plain", code)
            self.assertEqual(editor.text + editor.after, code)

    def test_chat(self) -> None:
        editor = ChatBox()
        self.check(editor, "chat", "Hello\n\nSecond because line\n")
        self.assertEqual(editor.text, "Hello\n\nSecond because line\n")

    def test_docs(self) -> None:
        text = (
            "Intro\n- one\n- two\n  - deep\n    - deeper\n- three\nAfter\n"
            "1. first\n2. second\n\nEnd - not a list\n- a\n1. b\nLast"
        )
        editor = DocsEditor()
        self.check(editor, "docs", text)
        self.assertEqual(
            [tuple(line) for line in editor.lines],
            [
                (None, 0, "Intro"),
                ("bullet", 0, "one"),
                ("bullet", 0, "two"),
                ("bullet", 1, "deep"),
                ("bullet", 2, "deeper"),
                ("bullet", 0, "three"),
                (None, 0, "After"),
                ("number", 0, "first"),
                ("number", 0, "second"),
                (None, 0, ""),
                (None, 0, "End - not a list"),
                ("bullet", 0, "a"),
                ("number", 0, "b"),
                (None, 0, "Last"),
            ],
        )

    def test_window_titles(self) -> None:
        for title, expected in {
            "Slack notes - Google Docs - Google Chrome": "docs",
            "Report.docx - Word": "docs",
            "app.py - keyr - Visual Studio Code": "code",
            "(3) WhatsApp - Google Chrome": "chat",
            "general | Acme - Slack": "chat",
            "Chat | Dana | Microsoft Teams": "chat",
            "Word of the day - Firefox": "plain",
            "": "plain",
        }.items():
            self.assertEqual(detect_profile(title).id, expected, title)

    def test_auto_uses_the_window_title(self) -> None:
        desktop = Desktop(Clock(), ChatBox(), title="general - Discord")
        events = run(desktop, "a\nb", fast_config(format_profile="auto"))
        self.assertEqual(events[-1].kind, "completed", events[-1].detail)


class TestEstimates(unittest.TestCase):
    def test_follows_the_measured_pace(self) -> None:
        config = TypingConfig(wpm=60.0)
        text = "Some ordinary words to type. " * 40
        estimator = TimeEstimator(text, config)
        half = len(text) // 2
        expected = typing_engine.cumulative_cost(text, config)
        self.assertAlmostEqual(estimator.remaining(half, expected[half]), expected[-1] - expected[half])
        doubled = estimator.remaining(half, expected[half] * 2)
        self.assertGreater(doubled, 1.8 * (expected[-1] - expected[half]))

    def test_beats_the_fixed_estimate(self) -> None:
        text = "Plain words follow other plain words, again and again. " * 30
        for persona in BUILTIN_PERSONAS:
            config = apply_persona(TypingConfig(start_delay=0.0), persona)
            learned = fixed = 0.0
            for seed in range(5):
                events = [e for e in run(Desktop(Clock()), text, config, seed) if e.kind == "typing"]
                total_time = events[-1].active_seconds
                middle = events[len(events) // 2]
                actual = total_time - middle.active_seconds
                cost = typing_engine.cumulative_cost(text, config)
                learned += abs(middle.eta_seconds - actual) / actual
                fixed += abs(cost[-1] - cost[middle.index] - actual) / actual
                self.assertAlmostEqual(events[-1].eta_seconds, 0.0)
            self.assertLess(learned / 5, 0.08, persona.name)
            if fixed / 5 > 0.10:  # the model alone is clearly off for this persona
                self.assertLess(learned, fixed / 2, persona.name)


class TestSettingsAndPersonas(unittest.TestCase):
    def test_apply_settings_rejects_bad_values(self) -> None:
        config = TypingConfig()
        changed = apply_settings(
            config,
            {"wpm": "fast", "typo_rate": 9, "pause_scale": float("nan"), "format_profile": "x",
             "pause_key": "F9", "nonsense": 1, "typo_enabled": False},
        )
        self.assertEqual(changed, {"typo_rate", "typo_enabled"})
        self.assertEqual((config.wpm, config.typo_rate, config.pause_key), (62.0, 0.15, "F8"))

    def test_custom_personas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "personas.json"
            save_custom_persona("  My   pace ", TypingConfig(wpm=81.0, hunt_and_peck=True), path)
            save_custom_persona("my pace", TypingConfig(wpm=82.0), path)
            self.assertEqual([(p.name, p.config.wpm) for p in load_custom_personas(path)], [("my pace", 82.0)])
            for bad in ("", "natural", "Custom", "x" * 40):
                with self.assertRaises(ValueError):
                    save_custom_persona(bad, TypingConfig(), path)
            self.assertFalse(delete_custom_persona("Natural", path))
            self.assertTrue(delete_custom_persona("my pace", path))
            path.write_text("[1, {\"name\": 3}, {\"name\": \"ok\", \"wpm\": \"?\"}]", encoding="utf-8")
            self.assertEqual([p.name for p in load_custom_personas(path)], ["ok"])

    def test_persona_keeps_the_users_own_settings(self) -> None:
        mine = TypingConfig(start_delay=9.0, focus_guard=False, pause_key="F3", format_profile="chat")
        result = apply_persona(mine, find_persona("Hunt & Peck"))
        self.assertTrue(result.hunt_and_peck)
        self.assertEqual(
            (result.start_delay, result.focus_guard, result.pause_key, result.format_profile),
            (9.0, False, "F3", "chat"),
        )


class TestBridge(unittest.TestCase):
    def setUp(self) -> None:
        for name in ("prefs.json", "checkpoint.json", "personas.json"):
            (Path(_tmp_appdata.name) / "Keyr" / name).unlink(missing_ok=True)
        self.bridge = KeyrBridge()
        self.pushed: list[dict] = []
        self.bridge._push_js = self.pushed.append

    def test_settings_survive_a_restart(self) -> None:
        self.bridge.select_persona("Essay Rush")
        result = self.bridge.update_config({"pause_key": "F4", "format_profile": "docs"})
        self.assertEqual(result["persona_name"], "Essay Rush")
        self.assertEqual(self.bridge.update_config({"wpm": 70})["persona_name"], "Custom")
        self.assertNotIn("error", self.bridge.save_persona("Mine"))
        self.assertIn("error", self.bridge.save_persona("Natural"))

        again = KeyrBridge()
        self.assertEqual(again.config, self.bridge.config)
        self.assertEqual(again.persona_name, "Mine")
        self.assertEqual(again.delete_persona("Mine")["persona_name"], "Custom")

    def test_minimize_keeps_typing_only_if_asked(self) -> None:
        for running, keep, expected in (
            (True, True, ["paused=True", "focus 7", "minimize", "paused=False"]),
            (True, False, ["minimize"]),
            (False, True, ["minimize"]),
        ):
            with self.subTest(running=running, keep=keep):
                calls: list[str] = []
                self.bridge._window = SimpleNamespace(minimize=lambda: calls.append("minimize"))
                self.bridge._backend = SimpleNamespace(focus_window=lambda h: calls.append(f"focus {h}"))
                self.bridge._engine = SimpleNamespace(
                    is_running=running,
                    target_hwnd=7,
                    set_paused=lambda p: calls.append(f"paused={p}"),
                )
                self.bridge.minimize(keep)
                self.assertEqual(calls, expected)

    def test_error_saves_a_checkpoint(self) -> None:
        self.bridge._active_text = SAMPLE
        self.bridge._on_engine_event(TypingEvent("error", 12, len(SAMPLE), detail="Error: x", stray_chars=2))
        self.assertEqual(load_checkpoint().index, 12)
        self.assertIn("Checkpoint saved", self.pushed[-1]["sub"])
        self.assertIn("2 stray", self.pushed[-1]["sub"])

    def test_test_run_types_only_into_the_page(self) -> None:
        self.bridge._active_text = SAMPLE
        self.bridge._on_engine_event(TypingEvent("stopped", 12, len(SAMPLE)))
        self.bridge.update_config({"wpm": 180, "format_profile": "chat", "start_delay": 20})
        with mock.patch.object(WindowsKeyboard, "_send_keybd", side_effect=AssertionError):
            self.assertTrue(self.bridge.start_preview("Hello\nthere"))
            self.assertFalse(self.bridge.start_preview("again"))
            deadline = time.monotonic() + 20
            while self.bridge._preview_engine.is_running and time.monotonic() < deadline:
                time.sleep(0.02)
        texts = [p["text"] for p in self.pushed if p["kind"] == "preview_text"]
        self.assertEqual(texts[-1], "Hello\nthere")
        self.assertEqual(self.pushed[-1]["kind"], "completed")
        self.assertIn("WPM average", self.pushed[-1]["sub"])
        self.assertIsNotNone(load_checkpoint(), "a test run must not clear the saved session")


class TestCli(unittest.TestCase):
    def drive(self, *answers: str) -> tuple[KeyrMultitool, str]:
        out = io.StringIO()
        ui = KeyrMultitool("Hi there", console=Console(file=out, width=100))
        replies = iter(answers)
        ui._prompt = lambda label="Select": next(replies)
        ui.console.input = lambda *_: ""
        with mock.patch("keyr.app.clear_screen"):
            ui.run()
        return ui, out.getvalue()

    def test_menus(self) -> None:
        save_prefs({"layout": "studio"})
        ui, out = self.drive(
            "07", "01", "111", "09", "4", "10", "f5", "11", "F5", "12", "00",
            "06", "s", "Quick one", "06", "1", "06", "6", "06", "d", "6", "08",
        )
        self.assertIn("Quick one", out)
        self.assertEqual((ui.config.wpm, ui.config.pause_key, ui.config.stop_key), (111.0, "F5", "F9"))
        self.assertEqual((ui.config.format_profile, ui.config.esc_stops), ("chat", False))
        self.assertEqual(ui.profile_name, "Custom")
        self.assertEqual(load_custom_personas(), [])
        self.assertEqual(load_prefs()["layout"], "studio", "other preferences are kept")
        self.assertEqual(KeyrBridge().config.pause_key, "F5")

    def test_test_run(self) -> None:
        save_checkpoint(text=SAMPLE, index=5, source_label="", persona_name="Natural", wpm=62.0,
                        typo_enabled=True, typo_rate=0.0, common_misspell_rate=0.0, pause_scale=1.0,
                        scale_typos_with_speed=True, focus_guard=True)
        with mock.patch.object(WindowsKeyboard, "_send_keybd", side_effect=AssertionError):
            _, out = self.drive("07", "01", "180", "00", "10", "08")
        self.assertIn("TEST RUN", out)
        self.assertIn("All done", out)
        self.assertIsNotNone(load_checkpoint())

    def test_formats_are_all_described(self) -> None:
        self.assertTrue(all(p.label and p.hint for p in FORMAT_PROFILES.values()))


if __name__ == "__main__":
    unittest.main()
