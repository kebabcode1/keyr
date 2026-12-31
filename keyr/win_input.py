"""Native Windows keyboard input, window focus detection, and global hotkeys.

Uses Win32 ``SendInput`` via ``ctypes`` so web browsers and canvas-based editors
(Google Docs, Google Slides, Word Online, Notion, etc.) receive genuine,
hardware-level OS keyboard events (``isTrusted === true``).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import random
import sys
import time
from typing import Protocol


# Win32 constants
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

MAPVK_VK_TO_VSC = 0

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_LSHIFT = 0xA0
VK_ESCAPE = 0x1B
VK_F8 = 0x77
VK_F9 = 0x78
VK_HOME = 0x24
VK_DELETE = 0x2E

# Keys on the navigation cluster; without the flag Windows treats them as numpad keys
_EXTENDED_VKS = frozenset({VK_HOME, VK_DELETE})

# Keys offered as pause/stop hotkeys
HOTKEY_VKS: dict[str, int] = {
    **{f"F{n}": 0x6F + n for n in range(1, 13)},
    "Pause": 0x13,
    "Scroll Lock": 0x91,
}

# Pointer-sized unsigned integer for dwExtraInfo
ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class MOUSEINPUT(ctypes.Structure):
    """Included in INPUT union so sizeof(INPUT) matches Win32 (40 bytes on x64)."""

    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_union",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_union", _INPUT_UNION),
    ]


class KeyboardBackend(Protocol):
    """Interface for sending keystrokes and inspecting active window focus."""

    def type_char(self, ch: str, hold_seconds: float = 0.04) -> None: ...
    def press_backspace(self, hold_seconds: float = 0.04) -> None: ...
    def press_key(self, vk: int, hold_seconds: float = 0.04, shift: bool = False) -> None: ...
    def get_foreground_window(self) -> tuple[int, str]: ...
    def is_key_down(self, vk_code: int) -> bool: ...
    def is_own_window(self, hwnd: int) -> bool: ...
    def focus_window(self, hwnd: int) -> None: ...


class WindowsKeyboard:
    """Genuine OS-level Windows keyboard input using Win32 SendInput."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsKeyboard requires Windows (win32).")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)

        self._user32.SendInput.argtypes = (
            wintypes.UINT,
            ctypes.POINTER(INPUT),
            ctypes.c_int,
        )
        self._user32.SendInput.restype = wintypes.UINT

        self._user32.VkKeyScanW.argtypes = (wintypes.WCHAR,)
        self._user32.VkKeyScanW.restype = ctypes.c_short

        self._user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
        self._user32.MapVirtualKeyW.restype = wintypes.UINT

        self._user32.GetForegroundWindow.argtypes = ()
        self._user32.GetForegroundWindow.restype = wintypes.HWND

        self._user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        self._user32.GetWindowTextLengthW.restype = ctypes.c_int

        self._user32.GetWindowTextW.argtypes = (
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        )
        self._user32.GetWindowTextW.restype = ctypes.c_int

        self._user32.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        self._user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        self._user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
        self._user32.SetForegroundWindow.restype = wintypes.BOOL

        self._user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        self._user32.GetAsyncKeyState.restype = ctypes.c_short

    def _send_keybd(self, vk: int, scan: int, flags: int) -> None:
        inp = INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(
                wVk=vk,
                wScan=scan,
                dwFlags=flags,
                time=0,
                dwExtraInfo=0,
            ),
        )
        sent = self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if sent != 1:
            err = ctypes.get_last_error()
            raise OSError(f"SendInput failed (Win32 error {err})")

    def _press_vk(self, vk: int, hold_seconds: float, shift: bool = False) -> None:
        scan = self._user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
        shift_scan = self._user32.MapVirtualKeyW(VK_LSHIFT, MAPVK_VK_TO_VSC)

        if shift:
            self._send_keybd(VK_LSHIFT, shift_scan, 0)
            time.sleep(random.uniform(0.010, 0.024))

        flags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
        self._send_keybd(vk, scan, flags)
        if hold_seconds > 0:
            time.sleep(hold_seconds)
        self._send_keybd(vk, scan, flags | KEYEVENTF_KEYUP)

        if shift:
            time.sleep(random.uniform(0.008, 0.020))
            self._send_keybd(VK_LSHIFT, shift_scan, KEYEVENTF_KEYUP)

    def _type_unicode(self, ch: str, hold_seconds: float) -> None:
        utf16 = ch.encode("utf-16-le")
        for i in range(0, len(utf16), 2):
            code_unit = int.from_bytes(utf16[i : i + 2], "little")
            self._send_keybd(0, code_unit, KEYEVENTF_UNICODE)
            if hold_seconds > 0:
                time.sleep(hold_seconds)
            self._send_keybd(0, code_unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)

    def press_backspace(self, hold_seconds: float = 0.04) -> None:
        self._press_vk(VK_BACK, hold_seconds=hold_seconds, shift=False)

    def press_key(self, vk: int, hold_seconds: float = 0.04, shift: bool = False) -> None:
        self._press_vk(vk, hold_seconds=hold_seconds, shift=shift)

    def type_char(self, ch: str, hold_seconds: float = 0.04) -> None:
        if not ch:
            return
        if ch == "\r":
            return
        if ch == "\n":
            self._press_vk(VK_RETURN, hold_seconds=hold_seconds)
            return
        if ch == "\t":
            self._press_vk(VK_TAB, hold_seconds=hold_seconds)
            return
        if ch == "\b":
            self.press_backspace(hold_seconds=hold_seconds)
            return

        # For standard printable ASCII, send real virtual-key + hardware scan code
        if 0x20 <= ord(ch) <= 0x7E:
            vk_result = self._user32.VkKeyScanW(ch)
            if vk_result != -1:
                vk = vk_result & 0xFF
                shift_state = (vk_result >> 8) & 0xFF
                # Use direct VK when only Shift (or no modifier) is needed
                if shift_state in (0, 1):
                    self._press_vk(vk, hold_seconds=hold_seconds, shift=bool(shift_state & 1))
                    return

        # Fallback for smart quotes, em-dashes, accents, emoji, etc.
        self._type_unicode(ch, hold_seconds=hold_seconds)

    def get_foreground_window(self) -> tuple[int, str]:
        hwnd = int(self._user32.GetForegroundWindow() or 0)
        if not hwnd:
            return (0, "")
        length = self._user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return (hwnd, "(Untitled Window)")
        buf = ctypes.create_unicode_buffer(length + 1)
        self._user32.GetWindowTextW(hwnd, buf, length + 1)
        return (hwnd, buf.value or "(Untitled Window)")

    def is_own_window(self, hwnd: int) -> bool:
        """Whether ``hwnd`` belongs to this process, such as the overlay."""
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def focus_window(self, hwnd: int) -> None:
        """Ask Windows to focus ``hwnd``. It only agrees while one of our windows has focus."""
        self._user32.SetForegroundWindow(hwnd)

    def is_key_down(self, vk_code: int) -> bool:
        return bool(self._user32.GetAsyncKeyState(vk_code) & 0x8000)


class HotkeyEdgeDetector:
    """Detects fresh key presses (rising edges) for global hotkeys."""

    def __init__(self, backend: KeyboardBackend, vk_codes: tuple[int, ...]) -> None:
        self._backend = backend
        self._prev_state: dict[int, bool] = {
            vk: backend.is_key_down(vk) for vk in vk_codes
        }

    def poll(self) -> list[int]:
        """Return list of vk_codes newly pressed since the last poll."""
        triggered: list[int] = []
        for vk, was_down in self._prev_state.items():
            is_down = self._backend.is_key_down(vk)
            if is_down and not was_down:
                triggered.append(vk)
            self._prev_state[vk] = is_down
        return triggered
