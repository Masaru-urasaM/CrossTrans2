"""Recognize text that the active app copied by itself when the user selected it.

Some programs copy a selection the moment the mouse is released (terminal programs that draw their own
highlight, such as Claude Code; PuTTY; VS Code's terminal with copy on selection). A later copy key brings
nothing new there, and Ctrl+C can interrupt or close the program. Windows cannot say which selection a
clipboard entry came from, so `ClipboardWatcher` goes by evidence. The clipboard holds the selection when:

1. the last mouse gesture in that window selected something (a drag, or a double/triple click),
2. the clipboard changed within `AUTO_COPY_SECONDS` of the release with the same window in front,
3. Ctrl was not held in between (that would be the user's own copy), and no click came later,
4. nothing, CrossTrans included, wrote to the clipboard afterwards.

Only metadata is kept: the clipboard's sequence number, times, window handles and the pointer position of
the current gesture. The clipboard is never opened here. No hook is installed and no key other than the
primary mouse button and Ctrl is looked at (Ctrl only in the seconds after a selection).
"""
import ctypes
from ctypes import wintypes
import logging
import os
import threading
import time
from typing import Callable, Optional

POLL_SECONDS = 0.015
# A program that starts PowerShell to copy needs most of a second; longer than this is another action.
AUTO_COPY_SECONDS = 3.0
# How long an unchanged clipboard still counts as the current selection.
MAX_AGE_SECONDS = 60.0
# After a stall the order of a click and a clipboard change is unknown.
STALL_SECONDS = 0.25
MULTI_CLICK_SECONDS = 0.5
DRAG_PIXELS = 4

VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_CONTROL = 0x11
SM_SWAPBUTTON = 23
GA_ROOT = 2


class _Gesture:
    """A finished mouse selection and the clipboard change that followed it."""

    def __init__(self, hwnd: int, released: float):
        self.hwnd = hwnd
        self.released = released
        self.manual_copy = False
        self.sequence = 0
        self.changed = 0.0


class ClipboardWatcher:
    def __init__(self, user32=None, monotonic: Callable[[], float] = time.monotonic,
                 own_pid: Optional[int] = None):
        self._injected = user32
        self._monotonic = monotonic
        self._own_pid = os.getpid() if own_pid is None else own_pid
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sequence: Optional[int] = None
        self._own_sequence = 0
        self._polled: Optional[float] = None
        self._down = False
        self._press_hwnd = 0
        self._press_time = float('-inf')
        self._press_point = (0, 0)
        self._point = (0, 0)
        self._multi = False
        self._gesture: Optional[_Gesture] = None

    @property
    def _user32(self):
        return self._injected if self._injected is not None else ctypes.windll.user32

    # -- thread ------------------------------------------------------------- #
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='ClipboardWatcher', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        failures = 0
        while not self._stop.wait(POLL_SECONDS):
            try:
                self.poll()
                failures = 0
            except Exception as exc:
                failures += 1
                with self._lock:
                    self._gesture = None
                if failures == 1:
                    logging.warning('[Capture] Clipboard watcher poll failed: %s', exc)
                self._stop.wait(1.0)

    # -- observation --------------------------------------------------------- #
    def poll(self) -> None:
        """Take one sample. Only the watcher's own thread calls this."""
        api = self._user32
        button = VK_RBUTTON if api.GetSystemMetrics(SM_SWAPBUTTON) else VK_LBUTTON
        state = api.GetAsyncKeyState(button)
        down = bool(state & 0x8000)
        clicked = bool(state & 1)               # pressed since the previous sample, even if up again
        foreground = int(api.GetForegroundWindow() or 0)
        sequence = int(api.GetClipboardSequenceNumber() or 0)
        now = self._monotonic()
        with self._lock:
            stalled = self._polled is not None and now - self._polled > STALL_SECONDS
            self._polled = now
            if down and not self._down:
                self._pressed(api, now)
            elif down:
                self._point = self._cursor(api)
            elif self._down:
                self._released(api, now)
            elif clicked:
                self._pressed(api, now)         # a click shorter than one sample
                self._released(api, now)
            self._down = down
            self._note_ctrl(api, now)
            if sequence != self._sequence:
                if self._sequence is not None:
                    self._changed(sequence, foreground, now, stalled)
                self._sequence = sequence

    def _pressed(self, api, now: float) -> None:
        point = self._cursor(api)
        hwnd = self._window_at(api, point)
        near = max(abs(point[0] - self._press_point[0]), abs(point[1] - self._press_point[1])) <= DRAG_PIXELS
        self._multi = near and hwnd == self._press_hwnd and now - self._press_time <= MULTI_CLICK_SECONDS
        self._press_hwnd, self._press_time, self._press_point, self._point = hwnd, now, point, point
        if self._is_own(api, hwnd):
            # Our popup leaves the source app active and its highlight in place. The gesture stays valid,
            # but what the clipboard receives from now on is ours (the Copy button), not the app's.
            if self._gesture is not None:
                self._gesture.manual_copy = True
        else:
            self._gesture = None

    def _released(self, api, now: float) -> None:
        if not self._press_hwnd or self._is_own(api, self._press_hwnd):
            return
        point = self._cursor(api)
        moved = max(abs(point[0] - self._press_point[0]), abs(point[1] - self._press_point[1])) > DRAG_PIXELS
        if moved or self._multi:
            self._gesture = _Gesture(self._press_hwnd, now)

    def _note_ctrl(self, api, now: float) -> None:
        gesture = self._gesture
        if gesture is None or gesture.manual_copy or now - gesture.released > AUTO_COPY_SECONDS:
            return
        if api.GetAsyncKeyState(VK_CONTROL) & 0x8000:
            gesture.manual_copy = True

    def _changed(self, sequence: int, foreground: int, now: float, stalled: bool) -> None:
        gesture = self._gesture
        if (gesture is not None and not stalled and not gesture.manual_copy and foreground == gesture.hwnd
                and now - gesture.released <= AUTO_COPY_SECONDS):
            gesture.sequence, gesture.changed = sequence, now

    @staticmethod
    def _cursor(api) -> tuple:
        point = wintypes.POINT()
        api.GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    @staticmethod
    def _window_at(api, point) -> int:
        hwnd = int(api.WindowFromPoint(wintypes.POINT(*point)) or 0)
        return int(api.GetAncestor(hwnd, GA_ROOT) or hwnd) if hwnd else 0

    def _is_own(self, api, hwnd: int) -> bool:
        pid = wintypes.DWORD(0)
        api.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == self._own_pid

    # -- answers ------------------------------------------------------------- #
    def note_own_write(self, sequence: int) -> None:
        """CrossTrans itself put the clipboard into the state numbered `sequence`."""
        with self._lock:
            self._own_sequence = sequence

    def auto_copied(self, hwnd: int, sequence: int) -> bool:
        """Does clipboard state `sequence` hold what the user selected in window `hwnd`?"""
        with self._lock:
            gesture = self._gesture
            return bool(gesture is not None and hwnd and sequence
                        and gesture.hwnd == hwnd and gesture.sequence == sequence
                        and sequence != self._own_sequence
                        and self._monotonic() - gesture.changed <= MAX_AGE_SECONDS)


watcher = ClipboardWatcher()
