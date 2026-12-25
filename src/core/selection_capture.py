"""Universal Windows selection capture and modifier-safe keyboard input (Task 38).

Solves three Windows-wide failure modes without per-application hacks:
1. Menu-Mask Key (`VK = 0xE8` via SendInput) on Alt/Win hotkeys prevents Office Ribbon
   KeyTips, Win32 Menu Bars, and Start Menu focus theft across Excel and all apps.
2. Waiting briefly for physical modifier release (`GetAsyncKeyState`) and sending an
   atomic `SendInput` Ctrl+C sequence prevents `Ctrl+Alt+Win+C` corruption without ever
   sending a blind `Esc` (which would cancel Excel cell editing or close dialogs).
3. Tracking `GetClipboardSequenceNumber()` instead of wiping the clipboard with
   `EmptyClipboard()` avoids breaking Excel's OLE clipboard/copy state, while
   retrying `OpenClipboard()` handles transient locks from Excel and Clipboard History.

Two rules come before the copy key (Decision 118): text the app copied by itself when the user selected
it is used as it is (`clipboard_watch`), and a terminal window never receives Ctrl+C, which interrupts or
closes the program running in it when that program has no selection.
"""
import ctypes
from ctypes import wintypes
import logging
import os
import time
from typing import Callable, Optional, Sequence, Tuple

from src.core.clipboard import ClipboardManager
from src.core.clipboard_watch import watcher as clipboard_watcher
from src.core.translation_task import TranslationStopped, check_current
from src.utils.log_events import log_event

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

# Unassigned virtual key code used by Windows automation tools (AutoHotkey / PowerToys)
# to suppress Alt menu activation and Win Start Menu popups after RegisterHotKey fires.
VK_MENU_MASK = 0xE8

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_INSERT = 0x2D
VK_C = 0x43
VK_V = 0x56
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5

ALL_MODIFIER_VKS = (
    VK_LWIN, VK_RWIN,
    VK_MENU, VK_LMENU, VK_RMENU,
    VK_SHIFT, VK_LSHIFT, VK_RSHIFT,
    VK_CONTROL, VK_LCONTROL, VK_RCONTROL,
)

# Modifiers that must not stay logically down while injecting Ctrl+C / Ctrl+V.
NON_CTRL_MODIFIER_VKS = (
    VK_LWIN, VK_RWIN,
    VK_LMENU, VK_RMENU,
    VK_LSHIFT, VK_RSHIFT,
)


# Terminals, by window class or program: the one copy key each may receive, None for no key at all.
# Ctrl+Insert never interrupts. PuTTY and WezTerm copy on selection and would overwrite the clipboard with
# older or empty text; Alacritty has no Ctrl+Insert binding.
TERMINAL_CLASSES = {
    'cascadia_hosting_window_class': VK_INSERT,     # Windows Terminal
    'consolewindowclass': VK_INSERT,
    'mintty': VK_INSERT,                            # Git Bash
    'putty': None,
    'org.wezfurlong.wezterm': None,
}
TERMINAL_PROGRAMS = {
    'windowsterminal.exe': VK_INSERT,
    'mintty.exe': VK_INSERT,
    'putty.exe': None,
    'wezterm-gui.exe': None,
    'alacritty.exe': None,
}
# One wait for a terminal's single key: long enough for a copy the program itself has already started.
TERMINAL_WAIT = 1.2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', wintypes.WORD),
        ('wScan', wintypes.WORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', wintypes.LONG),
        ('dy', wintypes.LONG),
        ('mouseData', wintypes.DWORD),
        ('dwFlags', wintypes.DWORD),
        ('time', wintypes.DWORD),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ('uMsg', wintypes.DWORD),
        ('wParamL', wintypes.WORD),
        ('wParamH', wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ('ki', _KEYBDINPUT),
        ('mi', _MOUSEINPUT),
        ('hi', _HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ('type', wintypes.DWORD),
        ('union', _INPUT_UNION),
    ]


def _default_user32():
    return ctypes.windll.user32


def send_key_events(events: Sequence[Tuple[int, int]], user32=None) -> int:
    """Send a batch of `(vk, flags)` keyboard events atomically via `user32.SendInput`.

    Always routes through `ctypes.windll.user32` unless a fake is injected so
    `tests/quiet_session.py` continues to guard live keyboard injection.
    """
    if not events:
        return 0
    api = user32 if user32 is not None else _default_user32()
    array_type = INPUT * len(events)
    rows = array_type()
    for row, (vk, flags) in zip(rows, events):
        row.type = INPUT_KEYBOARD
        row.union.ki.wVk = int(vk)
        row.union.ki.wScan = 0
        row.union.ki.dwFlags = int(flags)
        row.union.ki.time = 0
        row.union.ki.dwExtraInfo = 0
    return int(api.SendInput(len(events), rows, ctypes.sizeof(INPUT)))


def inject_menu_mask_key(user32=None) -> bool:
    """Tap the unassigned VK 0xE8 key so releasing Alt/Win never activates Ribbon/Menu Mode."""
    try:
        accepted = send_key_events(((VK_MENU_MASK, 0), (VK_MENU_MASK, KEYEVENTF_KEYUP)), user32=user32)
        return accepted == 2
    except Exception as exc:
        logging.debug("[Hotkeys] Menu mask key injection skipped: %s", exc)
        return False


def is_key_down(vk: int, user32=None) -> bool:
    api = user32 if user32 is not None else _default_user32()
    return bool(api.GetAsyncKeyState(int(vk)) & 0x8000)


def wait_for_modifiers_release(
    timeout: float = 0.35,
    poll: float = 0.015,
    user32=None,
    check: Optional[Callable[[], None]] = check_current,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Tuple[bool, int]:
    """Wait briefly until the user releases held hotkey modifiers (Win/Alt/Shift/Ctrl)."""
    api = user32 if user32 is not None else _default_user32()
    started = monotonic()
    deadline = started + max(0.0, timeout)
    while True:
        if check is not None:
            check()
        if not any(api.GetAsyncKeyState(vk) & 0x8000 for vk in ALL_MODIFIER_VKS):
            return True, round((monotonic() - started) * 1000)
        if monotonic() >= deadline:
            return False, round((monotonic() - started) * 1000)
        sleep(poll)


def send_ctrl_combo(vk: int, user32=None, release_held_modifiers: bool = True) -> int:
    """Send an atomic Ctrl+<vk> keystroke via SendInput, neutralizing held Alt/Win/Shift."""
    api = user32 if user32 is not None else _default_user32()
    events = []
    if release_held_modifiers:
        for mod_vk in NON_CTRL_MODIFIER_VKS:
            try:
                if api.GetAsyncKeyState(mod_vk) & 0x8000:
                    events.append((mod_vk, KEYEVENTF_KEYUP))
            except Exception:
                break
    # Without the extended flag Insert is the numeric keypad's key.
    extended = KEYEVENTF_EXTENDEDKEY if int(vk) == VK_INSERT else 0
    events.extend([
        (VK_CONTROL, 0),
        (int(vk), extended),
        (int(vk), extended | KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    ])
    accepted = send_key_events(events, user32=api)
    if 0 < accepted < len(events):
        # Never leave Ctrl logically stuck down after a partial SendInput delivery.
        send_key_events(((int(vk), extended | KEYEVENTF_KEYUP), (VK_CONTROL, KEYEVENTF_KEYUP)), user32=api)
    return accepted


def window_pid(hwnd: int, user32=None) -> int:
    if not hwnd:
        return 0
    api = user32 if user32 is not None else _default_user32()
    pid = wintypes.DWORD(0)
    api.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _process_name(pid: int) -> str:
    kernel32 = ctypes.WinDLL('kernel32')
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ''
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ''
        return os.path.basename(path.value)
    finally:
        kernel32.CloseHandle(handle)


def describe_window(hwnd: int, user32=None, process_name: Callable[[int], str] = _process_name) -> Tuple[str, str]:
    """`(program file name, window class)` of a window; '' for what Windows does not tell."""
    api = user32 if user32 is not None else _default_user32()
    program = window_class = ''
    if hwnd:
        try:
            buffer = ctypes.create_unicode_buffer(256)
            api.GetClassNameW(int(hwnd), buffer, 256)
            window_class = buffer.value
        except Exception as exc:
            logging.debug("[Capture] Window class unavailable: %s", exc)
        try:
            pid = window_pid(hwnd, user32=api)
            program = process_name(pid) if pid else ''
        except Exception as exc:
            logging.debug("[Capture] Process name unavailable: %s", exc)
    return program, window_class


def terminal_copy_key(program: str, window_class: str) -> Tuple[bool, Optional[int]]:
    """`(is a known terminal, the copy key it may receive)`."""
    for table, name in ((TERMINAL_CLASSES, window_class), (TERMINAL_PROGRAMS, program)):
        if name.lower() in table:
            return True, table[name.lower()]
    return False, None


def is_terminal_window(hwnd: int, user32=None) -> bool:
    return terminal_copy_key(*describe_window(hwnd, user32=user32))[0]


def read_auto_copied(hwnd: int, clipboard=ClipboardManager, user32=None, watcher=clipboard_watcher) -> Optional[str]:
    """The text window `hwnd` copied by itself for the current selection, or None. Sends no key."""
    before = clipboard.get_sequence_number(user32=user32)
    if not watcher.auto_copied(hwnd, before) or clipboard.is_private():
        return None
    text = clipboard.get_text()
    if clipboard.get_sequence_number(user32=user32) != before:
        return None
    return text if text and text.strip() else None


def is_own_window(hwnd: int, own_pid: Optional[int] = None, user32=None) -> bool:
    if not hwnd:
        return False
    target_pid = os.getpid() if own_pid is None else own_pid
    try:
        return window_pid(hwnd, user32=user32) == target_pid
    except Exception:
        return False


def is_valid_external_window(hwnd: int, own_pid: Optional[int] = None, user32=None) -> bool:
    if not hwnd:
        return False
    api = user32 if user32 is not None else _default_user32()
    try:
        if not api.IsWindow(int(hwnd)) or not api.IsWindowVisible(int(hwnd)):
            return False
        return not is_own_window(hwnd, own_pid=own_pid, user32=api)
    except Exception:
        return False


def restore_foreground(
    hwnd: int,
    user32=None,
    timeout: float = 0.15,
    poll: float = 0.015,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Return foreground focus to an external window before capturing or pasting."""
    if not hwnd:
        return False
    api = user32 if user32 is not None else _default_user32()
    try:
        if int(api.GetForegroundWindow() or 0) == int(hwnd):
            return True
        api.SetForegroundWindow(int(hwnd))
        deadline = monotonic() + max(0.0, timeout)
        while int(api.GetForegroundWindow() or 0) != int(hwnd) and monotonic() < deadline:
            sleep(poll)
        return int(api.GetForegroundWindow() or 0) == int(hwnd)
    except Exception as exc:
        logging.debug("[Capture] Could not restore foreground window: %s", exc)
        return False


def capture_selected_text(
    *,
    clipboard=ClipboardManager,
    user32=None,
    attempts: int = 3,
    modifier_timeout: float = 0.35,
    poll_interval: float = 0.015,
    base_wait: float = 0.22,
    wait_step: float = 0.10,
    check: Optional[Callable[[], None]] = check_current,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    watcher=clipboard_watcher,
    report: Optional[dict] = None,
) -> Tuple[Optional[str], bool]:
    """Capture the active window's selection without wiping the clipboard first.

    `report`, when given, receives `source` ('auto_copy', 'copy_key' or '') and `terminal`.

    Returns:
        `(text_or_none, copy_failed)` where `copy_failed` is True if Win32 input/clipboard
        calls raised errors during capture.
    """
    started = monotonic()
    copy_failed = False
    any_seq_changed = False
    wait_mod_ms = 0

    try:
        released, wait_mod_ms = wait_for_modifiers_release(
            timeout=modifier_timeout, poll=poll_interval, user32=user32,
            check=check, monotonic=monotonic, sleep=sleep,
        )
    except TranslationStopped:
        raise
    except Exception as exc:
        released = True
        logging.debug("[Capture] Modifier release check skipped: %s", exc)

    api = user32 if user32 is not None else _default_user32()
    try:
        hwnd = int(api.GetForegroundWindow() or 0)
    except Exception:
        hwnd = 0
    program, window_class = describe_window(hwnd, user32=api)
    terminal, copy_key = terminal_copy_key(program, window_class)
    report = {} if report is None else report
    report.update(source='', terminal=terminal)

    auto_text = read_auto_copied(hwnd, clipboard=clipboard, user32=user32, watcher=watcher)
    if auto_text:
        report['source'] = 'auto_copy'
        log_event('Capture', 'selection', ok=True, source='auto_copy', terminal=terminal, attempts=0,
                  wait_mod_ms=wait_mod_ms, ms=round((monotonic() - started) * 1000), chars=len(auto_text))
        return auto_text, False

    if terminal:
        attempts, base_wait = (0 if copy_key is None else 1), TERMINAL_WAIT
    else:
        copy_key = VK_C

    original_clipboard = clipboard.save_clipboard() if attempts else None
    read_sequence = 0

    try:
        for attempt in range(attempts):
            try:
                if check is not None:
                    check()
                seq_before = clipboard.get_sequence_number(user32=user32)
                accepted = send_ctrl_combo(copy_key, user32=user32, release_held_modifiers=True)
                if accepted == 0:
                    copy_failed = True

                attempt_deadline = monotonic() + base_wait + (attempt * wait_step)
                seq_changed = False
                while True:
                    if check is not None:
                        check()
                    seq_now = clipboard.get_sequence_number(user32=user32)
                    if seq_before and seq_now and seq_now != seq_before:
                        seq_changed = True
                        any_seq_changed = True
                        break
                    if monotonic() >= attempt_deadline:
                        # Fallback when GetClipboardSequenceNumber is unavailable (returns 0)
                        if seq_before == 0 and seq_now == 0:
                            seq_changed = True
                        break
                    sleep(poll_interval)

                if seq_changed:
                    if check is not None:
                        check()
                    new_text = clipboard.get_text()
                    read_sequence = clipboard.get_sequence_number(user32=user32)
                    if new_text and new_text.strip():
                        report['source'] = 'copy_key'
                        total_ms = round((monotonic() - started) * 1000)
                        log_event(
                            'Capture', 'selection',
                            ok=True, source='copy_key', terminal=terminal, attempts=attempt + 1, wait_mod_ms=wait_mod_ms,
                            modifiers_released=released, seq_changed=True,
                            ms=total_ms, chars=len(new_text),
                        )
                        return new_text, False

            except TranslationStopped:
                raise
            except Exception as exc:
                copy_failed = True
                logging.warning("Selection capture attempt %s failed: %s", attempt + 1, exc)

        total_ms = round((monotonic() - started) * 1000)
        log_event(
            'Capture', 'selection', level=logging.WARNING,
            ok=False, attempts=attempts, wait_mod_ms=wait_mod_ms,
            modifiers_released=released, seq_changed=any_seq_changed,
            copy_failed=copy_failed, ms=total_ms, terminal=terminal,
            process=program, window_class=window_class,
        )
        return None, copy_failed
    finally:
        # Put the user's clipboard back, unless something newer than what we read is on it.
        if (any_seq_changed and original_clipboard is not None
                and clipboard.get_sequence_number(user32=user32) == read_sequence):
            clipboard.restore_clipboard(original_clipboard)
            watcher.note_own_write(clipboard.get_sequence_number(user32=user32))
