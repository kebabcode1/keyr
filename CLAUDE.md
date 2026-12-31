# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Keyr: a Windows-only autotyper that sends text to whichever window is focused, with human-like timing, typos and corrections.

## Commands

There is a checked-out virtualenv in `.venv` (Python 3.15); use its interpreter directly.

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.py                 # floating overlay (default); run.bat does the same
.venv\Scripts\python.exe main.py --cli           # Rich terminal menu
.venv\Scripts\python.exe main.py -f notes.txt --wpm 80

.venv\Scripts\python.exe -m unittest discover -s tests                              # all tests (~20s)
.venv\Scripts\python.exe -m unittest tests.test_features.TestFormats               # one class; append .test_name for one test

.venv\Scripts\pyinstaller.exe Keyr.spec --noconfirm              # builds the folder dist\Keyr
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" Keyr.iss    # then packs it into dist\Keyr-Setup.exe
```

- Bare `python -m unittest` finds 0 tests because `tests/` has no `__init__.py`; name the module or use `discover -s tests`.
- `requirements.txt` is UTF-16 with a BOM. pip reads it, but grep and many editors don't; keep the encoding consistent when editing.
- No linter is configured.

## Architecture

Two independent front ends drive one engine:

- `overlay.py` (default): a frameless pywebview window. `KeyrBridge` is the `js_api` object, so its public methods are what `ui/index.html` calls as `api.*`.
- `app.py` (`--cli`): a Rich menu and live HUD.
- `typing_engine.py`: `HumanTypingEngine` types on a daemon thread and reports through an `on_event(TypingEvent)` callback.
- `win_input.py`: `WindowsKeyboard` (ctypes `SendInput`), behind the `KeyboardBackend` protocol. `preview.py` implements the same protocol for test runs, typing into a buffer shown in the front end.

Shared by both front ends: `personas.py` (built-in and saved personas), `settings.py` (`apply_settings`, the only place that validates and clamps `TypingConfig` values), `formats.py` (per-app text formats) and `state.py` (files).

### Engine

- `_type_all` loops over `_step`; each step handles one thing at `s.index`: a pause tag, a format key press, or a character with its possible typo and following delay.
- `s.index` counts characters correctly in the document. `s.extra` holds anything typed after them (a typo being made or fixed). Every keystroke must keep the two accurate: use `_type_extra`, `_backspace`, `_type_wanted` and `_advance`, not the backend directly.
- Stop, pause and focus loss raise `_Interrupted` from any key press or `_sleep`. The loop catches it and `_repair` removes `s.extra`, but only while the target window is focused. If it can't, events carry `stray_chars`.
- Hotkeys are polled, not hooked, so all waiting must go through `_sleep` or a loop that polls. Keys are configurable (`pause_key`, `stop_key`, `esc_stops`).
- Resuming with the hotkey re-locks onto the window focused at that moment. Resuming with the UI button instead sets `_returning`: `_return_to_target` gives focus back to the locked window, or waits for it. Focus moving to one of Keyr's own windows always pauses, even with the focus guard off. If one is focused when the countdown ends, `_lock_target` waits for another window.
- `_emit` swallows exceptions from the callback, so a bug in a UI event handler fails silently.
- Randomness goes through `self._rng` (seedable by constructor argument).
- `TimeEstimator` scales the modelled cost of the remaining text by the pace measured so far.

### Text formats

`build_plan` turns a profile into indices to skip and keys to press before an index. The default is `plain` (no changes). The `code` profile presses Delete after opening brackets, which removes real text if the editor didn't insert a closing one and text follows the cursor.

### Text indices

`[pause:...]` and `[wait]` tags are stripped by `parse_pause_tags` inside `_run`. Event `index`/`total` and checkpoint `index` therefore refer to the stripped text, while `Checkpoint.text` and the front ends hold the raw text with tags.

### Overlay and page

Python pushes to the page via `window.__keyrUpdate({kind, pct, title, sub})`; test-run events also have `preview: true`. A new event kind needs a branch in both `_event_payload` and `__keyrUpdate`; the CLI handles its own in `_apply_event`. Window sizes are constants on `KeyrBridge` and must match the page's CSS layouts (`minimal`, `studio`, `pill`).

The page sends only the settings that changed to `update_config` and redraws from the reply.

### Adding a setting

Add the field to `TypingConfig`, plus `LIMITS` or `CHOICES` in `settings.py` unless it is a bool. The overlay then saves and restores it automatically. Add it to `PERSONA_FIELDS` if personas control it, or `SHARED_FIELDS` if the CLI should remember it too, and add controls to the page and the CLI settings menu. `Checkpoint` lists its fields by hand.

### Tests

`test_features.py` runs the engine on a simulated clock (`run()` with a `Desktop`), which makes it cheap to interrupt at hundreds of random moments. Prefer it for engine tests over the real-time ones in `test_engine.py`.

### Persistence

`state.py` writes `checkpoint.json` and `prefs.json` to `%LOCALAPPDATA%\Keyr`. Custom personas are in `personas.json`. Both front ends share all three, though the CLI only reads and writes `SHARED_FIELDS` in the prefs; `save_prefs` merges. `data_dir()` renames the pre-rename `GhostType` folder on first use. Load failures are silent, and adding a `Checkpoint` field without a default makes existing checkpoints unloadable. Test modules point `LOCALAPPDATA` at a temp folder so tests never touch real user data.

### Packaging

`ui/` is bundled through `datas` in `Keyr.spec` and located through `_ui_file()`, which handles PyInstaller's `_MEIPASS`. `ui/keyr.ico` is generated by `tools/make_icon.py`; rerun it to change the icon. The app is built as a folder rather than a self-extracting file, and `Keyr.iss` (Inno Setup) makes the per-user installer from it, reading the version from the built exe. Never change its `AppId`, or updates will install a second copy. Uninstalling leaves `%LOCALAPPDATA%\Keyr` alone. `Keyr.spec` takes the exe's version details from `keyr/__init__.py`. Release builds use a PyInstaller bootloader compiled from source (see README), and UPX stays off, both to avoid antivirus false positives. Reinstalling from `requirements.txt` into a new virtualenv brings back the stock bootloader. The exe is built with `console=False`, so `--cli` is only usable from source.
