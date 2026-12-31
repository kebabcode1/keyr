"""Unit and render tests for Keyr multitool CLI."""

from __future__ import annotations

import ctypes
import io
import os
from pathlib import Path
import random
import tempfile
import threading
import unittest
from unittest import mock

from rich.console import Console

from keyr.app import KeyrMultitool, SessionHUDState, build_banner
from keyr.misspellings import COMMON_MISSPELLINGS, pick_common_misspelling
from keyr.pause_tags import parse_pause_tags, strip_pause_tags, total_pause_tag_seconds
from keyr.personas import BUILTIN_PERSONAS
from keyr.state import clear_checkpoint, load_checkpoint, load_prefs, save_checkpoint, save_prefs
from keyr.typing_engine import (
    HumanTypingEngine,
    TypingConfig,
    TypingEvent,
    compute_char_delay,
    compute_context_pause,
    compute_key_hold_seconds,
    effective_typo_rates,
    estimate_duration_seconds,
    pick_neighbor_typo,
)
from keyr.win_input import INPUT, WindowsKeyboard


_tmp_appdata = tempfile.TemporaryDirectory()
_env_patch = mock.patch.dict(os.environ, {"LOCALAPPDATA": _tmp_appdata.name})


def setUpModule() -> None:
    """Keep tests away from the user's real prefs and checkpoint."""
    _env_patch.start()


def tearDownModule() -> None:
    _env_patch.stop()
    _tmp_appdata.cleanup()


class MockKeyboard:
    """In-memory keyboard backend that simulates a real text buffer."""

    def __init__(self) -> None:
        self.buffer: list[str] = []
        self.backspaces: int = 0
        self.hwnd: int = 1001
        self.title: str = "Presentation - Google Slides - Chrome"
        self.keys_down: set[int] = set()

    def type_char(self, ch: str, hold_seconds: float = 0.0) -> None:
        self.buffer.append(ch)

    def press_backspace(self, hold_seconds: float = 0.0) -> None:
        self.backspaces += 1
        if self.buffer:
            self.buffer.pop()

    def press_key(self, vk: int, hold_seconds: float = 0.0, shift: bool = False) -> None:
        raise AssertionError("The plain format needs no extra keys")

    def get_foreground_window(self) -> tuple[int, str]:
        return (self.hwnd, self.title)

    def is_own_window(self, hwnd: int) -> bool:
        return False

    def focus_window(self, hwnd: int) -> None:
        self.hwnd = hwnd

    def is_key_down(self, vk_code: int) -> bool:
        return vk_code in self.keys_down

    @property
    def text(self) -> str:
        return "".join(self.buffer)


class TestWinInputStruct(unittest.TestCase):
    def test_input_struct_size_matches_win32(self) -> None:
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(INPUT), expected)

    def test_foreground_window_query(self) -> None:
        kb = WindowsKeyboard()
        hwnd, title = kb.get_foreground_window()
        self.assertIsInstance(hwnd, int)
        self.assertIsInstance(title, str)


class TestTypingEngine(unittest.TestCase):
    def test_char_delay_and_pauses(self) -> None:
        cfg = TypingConfig(wpm=60.0, pause_scale=1.0)
        rng = random.Random(42)
        d = compute_char_delay("t", "h", cfg, 0.0, rng)
        self.assertGreater(d, 0.01)
        self.assertLess(d, 1.0)

        pause, reason = compute_context_pause("Hello. World", 5, cfg, rng)
        self.assertGreater(pause, 0.3)
        self.assertEqual(reason, "sentence pause")

        p2, r2 = compute_context_pause("Para1\n\nPara2", 6, cfg, rng)
        self.assertGreater(p2, 1.0)
        self.assertEqual(r2, "paragraph pause")

        est = estimate_duration_seconds("Hello, world! This is a test.", cfg)
        self.assertGreater(est, 2.0)

    def test_neighbor_typo_preserves_case(self) -> None:
        rng = random.Random(7)
        wrong_lower = pick_neighbor_typo("a", rng)
        wrong_upper = pick_neighbor_typo("A", rng)
        self.assertIsNotNone(wrong_lower)
        self.assertIsNotNone(wrong_upper)
        self.assertTrue(wrong_lower.islower())
        self.assertTrue(wrong_upper.isupper())
        self.assertNotEqual(wrong_lower, "a")

    def test_engine_types_exact_text_even_with_typos(self) -> None:
        kb = MockKeyboard()
        events: list[TypingEvent] = []
        done = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            events.append(ev)
            if ev.kind in ("completed", "stopped", "error"):
                done.set()

        engine = HumanTypingEngine(kb, on_event, seed=123)
        sample = "Hello, Slides! 100% real."
        cfg = TypingConfig(
            wpm=180.0,
            typo_enabled=True,
            typo_rate=0.25,
            pause_scale=0.0,
            start_delay=0.0,
            focus_guard=True,
        )
        engine.start(sample, cfg)
        self.assertTrue(done.wait(timeout=10.0), "Engine did not finish in time")

        self.assertEqual(kb.text, sample)
        self.assertGreater(kb.backspaces, 0, "Expected at least one simulated typo + backspace")
        self.assertTrue(any(e.kind == "completed" for e in events))

    def test_focus_guard_auto_pauses(self) -> None:
        kb = MockKeyboard()
        focus_lost_event = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            if ev.kind == "typing" and ev.index == 3:
                kb.hwnd = 9999
                kb.title = "Slack - Different Window"
            elif ev.kind == "focus_lost":
                focus_lost_event.set()

        engine = HumanTypingEngine(kb, on_event, seed=5)
        cfg = TypingConfig(
            wpm=180.0,
            typo_enabled=False,
            pause_scale=0.0,
            start_delay=0.0,
            focus_guard=True,
        )
        engine.start("This should pause when focus switches away.", cfg)
        self.assertTrue(focus_lost_event.wait(timeout=5.0), "Focus guard did not trigger")
        self.assertTrue(engine.is_paused)
        engine.stop()


class TestCommonMisspellings(unittest.TestCase):
    def test_dictionary_has_over_500_valid_entries(self) -> None:
        self.assertGreaterEqual(len(COMMON_MISSPELLINGS), 500)
        self.assertIn("school", COMMON_MISSPELLINGS)
        self.assertIn("definitely", COMMON_MISSPELLINGS)
        self.assertIn("because", COMMON_MISSPELLINGS)
        for word, variants in COMMON_MISSPELLINGS.items():
            self.assertEqual(word, word.lower())
            self.assertTrue(len(variants) >= 1)
            for v in variants:
                self.assertTrue(len(v) >= 1)
                self.assertNotEqual(v.lower(), word.lower(), f"Self-match for {word}")

    def test_case_preservation(self) -> None:
        rng = random.Random(1)
        lower = pick_common_misspelling("school", rng)
        title = pick_common_misspelling("School", rng)
        upper = pick_common_misspelling("SCHOOL", rng)
        self.assertIsNotNone(lower)
        self.assertIsNotNone(title)
        self.assertIsNotNone(upper)
        self.assertTrue(lower.islower())
        self.assertTrue(title[0].isupper())
        self.assertTrue(upper.isupper())

    def test_engine_misspells_common_word_and_corrects_exact_text(self) -> None:
        kb = MockKeyboard()
        events: list[TypingEvent] = []
        done = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            events.append(ev)
            if ev.kind in ("completed", "stopped", "error"):
                done.set()

        engine = HumanTypingEngine(kb, on_event, seed=42)
        sample = "School is definitely important because we receive knowledge."
        cfg = TypingConfig(
            wpm=180.0,
            typo_enabled=True,
            typo_rate=0.0,
            common_misspell_rate=1.0,
            pause_scale=0.0,
            start_delay=0.0,
            focus_guard=True,
        )
        engine.start(sample, cfg)
        self.assertTrue(done.wait(timeout=15.0), "Engine did not finish in time")

        self.assertEqual(kb.text, sample)
        typo_events = [e for e in events if e.kind == "typo"]
        self.assertGreaterEqual(len(typo_events), 3)
        self.assertTrue(any("School" in e.detail for e in typo_events))
        self.assertGreater(kb.backspaces, 0)

    def test_speed_coupled_typo_scaling_and_key_hold(self) -> None:
        slow = TypingConfig(wpm=35.0, typo_rate=0.02, common_misspell_rate=0.18)
        mid = TypingConfig(wpm=60.0, typo_rate=0.02, common_misspell_rate=0.18)
        fast = TypingConfig(wpm=105.0, typo_rate=0.02, common_misspell_rate=0.18)

        sc, sw = effective_typo_rates(slow)
        mc, mw = effective_typo_rates(mid)
        fc, fw = effective_typo_rates(fast)

        self.assertLess(sc, mc)
        self.assertLess(mc, fc)
        self.assertLess(sw, mw)
        self.assertLess(mw, fw)

        rng = random.Random(99)
        slow_holds = sum(compute_key_hold_seconds("a", 35.0, rng) for _ in range(100)) / 100
        fast_holds = sum(compute_key_hold_seconds("a", 120.0, rng) for _ in range(100)) / 100
        self.assertGreater(slow_holds, fast_holds)

    def test_same_finger_slower_than_alternating_hands(self) -> None:
        cfg = TypingConfig(wpm=70.0)
        # "f" and "v" are both left index (same finger); "f" and "j" alternate hands
        same_avg = sum(
            compute_char_delay("f", "v", cfg, 0.0, random.Random(i)) for i in range(120)
        ) / 120
        alt_avg = sum(
            compute_char_delay("f", "j", cfg, 0.0, random.Random(i)) for i in range(120)
        ) / 120
        self.assertGreater(same_avg, alt_avg)


class TestPersonasAndCheckpoints(unittest.TestCase):
    def test_personas_configured(self) -> None:
        names = {p.name for p in BUILTIN_PERSONAS}
        self.assertIn("Natural", names)
        self.assertIn("Sleepy Student", names)
        self.assertIn("Essay Rush", names)
        self.assertIn("Clean Touch Typist", names)
        self.assertIn("Hunt & Peck", names)

    def test_checkpoint_save_load_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cp_path = Path(tmp) / "checkpoint.json"
            self.assertIsNone(load_checkpoint(cp_path))
            saved = save_checkpoint(
                text="Hello world from Keyr.",
                index=12,
                source_label="clipboard",
                persona_name="Essay Rush",
                wpm=92.0,
                typo_enabled=True,
                typo_rate=0.02,
                common_misspell_rate=0.18,
                pause_scale=0.72,
                scale_typos_with_speed=True,
                focus_guard=True,
                path=cp_path,
            )
            self.assertIsNotNone(saved)
            loaded = load_checkpoint(cp_path)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.index, 12)
            self.assertEqual(loaded.persona_name, "Essay Rush")
            self.assertEqual(loaded.remaining, len("Hello world from Keyr.") - 12)
            clear_checkpoint(cp_path)
            self.assertIsNone(load_checkpoint(cp_path))

    def test_legacy_data_folder_is_adopted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            legacy = Path(tmp) / "GhostType"
            save_prefs({"wpm": 77.0}, legacy / "prefs.json")
            self.assertEqual(load_prefs(), {"wpm": 77.0})
            self.assertTrue((Path(tmp) / "Keyr" / "prefs.json").is_file())
            self.assertFalse(legacy.exists())

    def test_engine_resumes_from_start_index(self) -> None:
        kb = MockKeyboard()
        done = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            if ev.kind in ("completed", "stopped", "error"):
                done.set()

        engine = HumanTypingEngine(kb, on_event, seed=11)
        full_text = "First part. Second part!"
        cfg = TypingConfig(
            wpm=180.0,
            typo_enabled=False,
            pause_scale=0.0,
            start_delay=0.0,
            focus_guard=True,
        )
        engine.start(full_text, cfg, start_index=12)
        self.assertTrue(done.wait(timeout=5.0))
        self.assertEqual(kb.text, "Second part!")


class TestPauseTags(unittest.TestCase):
    def test_parse_various_pause_and_wait_tags(self) -> None:
        raw = "Hello[pause:2s] world[pause:500ms]![pause:1-3s] Next[wait][pause]"
        clean, dirs = parse_pause_tags(raw, default_seconds=2.5)
        self.assertEqual(clean, "Hello world! Next")
        self.assertEqual(strip_pause_tags(raw), clean)
        self.assertAlmostEqual(total_pause_tag_seconds(raw, default_seconds=2.5), 7.0, places=2)
        self.assertEqual(dirs[5][0].kind, "pause")
        self.assertEqual(dirs[5][0].min_seconds, 2.0)
        self.assertEqual(dirs[11][0].min_seconds, 0.5)
        self.assertEqual(dirs[17][0].kind, "wait")
        self.assertEqual(dirs[17][1].min_seconds, 2.5)

    def test_parse_minute_and_long_ranges(self) -> None:
        raw = "A[pause:10s]B[pause:30s]C[pause:1m]D[pause:10-15s]E[pause:30-45s]F[pause:1m-1m30s]G"
        clean, dirs = parse_pause_tags(raw)
        self.assertEqual(clean, "ABCDEFG")
        self.assertEqual(dirs[1][0].min_seconds, 10.0)
        self.assertEqual(dirs[2][0].min_seconds, 30.0)
        self.assertEqual(dirs[3][0].min_seconds, 60.0)
        self.assertEqual((dirs[4][0].min_seconds, dirs[4][0].max_seconds), (10.0, 15.0))
        self.assertEqual((dirs[5][0].min_seconds, dirs[5][0].max_seconds), (30.0, 45.0))
        self.assertEqual((dirs[6][0].min_seconds, dirs[6][0].max_seconds), (60.0, 90.0))

    def test_engine_executes_pause_tag_without_typing_it(self) -> None:
        kb = MockKeyboard()
        events: list[TypingEvent] = []
        done = threading.Event()

        def on_event(ev: TypingEvent) -> None:
            events.append(ev)
            if ev.kind in ("completed", "stopped", "error"):
                done.set()

        engine = HumanTypingEngine(kb, on_event, seed=9)
        cfg = TypingConfig(
            wpm=180.0,
            typo_enabled=False,
            pause_scale=0.0,
            start_delay=0.0,
            focus_guard=True,
            pause_tags_enabled=True,
        )
        engine.start("Hi[pause:120ms] there!", cfg)
        self.assertTrue(done.wait(timeout=5.0))
        self.assertEqual(kb.text, "Hi there!")
        self.assertTrue(any(e.kind == "tag_pause" for e in events))


class TestMultitoolUI(unittest.TestCase):
    def test_banner_and_hud_render_cleanly(self) -> None:
        buf = io.StringIO()
        console = Console(file=buf, width=100, force_terminal=True)
        ui = KeyrMultitool(initial_text="Quarterly roadmap slide notes.", console=console)

        console.print(build_banner())
        console.print(ui._render_header(compact=False))
        console.print(ui._render_text_strip())
        console.print(ui._render_menu_panel())

        state = SessionHUDState(
            status="TYPING",
            status_color="#34d399",
            index=10,
            total=30,
            live_wpm=64.0,
            eta_seconds=4.0,
            typos_made=1,
            window_title="Deck - Google Slides - Chrome",
        )
        state.add_log("Typing into: Deck - Google Slides", "#34d399")
        console.print(ui._render_hud("Quarterly roadmap slide notes.", state))

        output = buf.getvalue()
        self.assertIn("MENU", output)
        self.assertIn("Start Typing", output)
        self.assertIn("NOW TYPING", output)
        self.assertIn("PROGRESS", output)


class TestOverlayBridge(unittest.TestCase):
    def test_select_persona_keeps_pause_tag_setting(self) -> None:
        from keyr.overlay import KeyrBridge

        bridge = KeyrBridge()
        for enabled in (False, True):
            bridge.update_config({"pause_tags_enabled": enabled})
            result = bridge.select_persona("Essay Rush")
            self.assertEqual(result["persona_name"], "Essay Rush")
            self.assertEqual(result["config"]["pause_tags_enabled"], enabled)


if __name__ == "__main__":
    unittest.main()
