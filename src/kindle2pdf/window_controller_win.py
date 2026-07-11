"""Kindle window control on Windows via ctypes (user32/dwmapi/kernel32).

Mirrors window_controller.py's (macOS) structure and public surface closely:
window activation, frontmost detection, title retrieval, cursor parking, and
page turning are all implemented here against plain Win32 APIs instead of
AppleScript/AppKit/Quartz. Command construction, key/scan-code lookup, and
process-name matching are pure functions so they can be unit tested without
touching any OS boundary; WindowsWindowController's methods and the
module-level enumerate_top_level_windows/get_process_image_path/... functions
are the thin, untested-in-isolation glue around ctypes.windll.

`import ctypes` is safe at module top on any OS (it is pure-Python stdlib);
`ctypes.windll` -- which only exists on Windows -- is referenced exclusively
inside function bodies, never at module import time. All Win32 struct
definitions below (RECT, the SendInput INPUT/KEYBDINPUT/MOUSEINPUT union)
use only plain ctypes primitive types (c_long, c_ulong, c_ushort, ...), not
`ctypes.wintypes` (whose importability across platforms/ctypes versions is
less certain), so this module stays importable -- and its pure functions
testable -- on any OS, the same guarantee window_controller.py provides via
its own pure/glue split.
"""

import ctypes
import os
import time
from collections.abc import Callable, Sequence

from kindle2pdf.models import PageMode, ScreenRegion, TurnDirection, TurnMethod
from kindle2pdf.window_utils import clean_window_title, derive_park_point

# Wait between ensure_frontmost() retry attempts, and the number of attempts
# before giving up. Copied from window_controller.py's mac constants: the
# same "poll is_frontmost, activate on mismatch, bounded retries" strategy
# applies regardless of OS.
_ENSURE_FRONTMOST_RETRY_INTERVAL_SECONDS = 0.5
_ENSURE_FRONTMOST_MAX_ATTEMPTS = 3

# Physical (vk, scan) key codes depend on binding direction, not just logical
# direction: in a right-bound (vertical Japanese) book, advancing to the next
# page moves the reading position rightward, which Kindle maps to the LEFT
# arrow key -- the opposite of a left-bound (horizontal) book. Carried over
# from window_controller.py's mac _KEY_CODES table by analogy; this Windows
# mapping itself (実機検証対象) has not yet been confirmed against a real
# right-bound book running under Kindle for PC (see feature spec PoC note).
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_SCAN_LEFT = 0x4B
_SCAN_RIGHT = 0x4D

_KEY_CODES: dict[PageMode, dict[TurnDirection, tuple[int, int]]] = {
    PageMode.HORIZONTAL: {
        TurnDirection.NEXT: (_VK_RIGHT, _SCAN_RIGHT),
        TurnDirection.PREV: (_VK_LEFT, _SCAN_LEFT),
    },
    PageMode.VERTICAL: {
        TurnDirection.NEXT: (_VK_LEFT, _SCAN_LEFT),  # right-bound: next = leftward
        TurnDirection.PREV: (_VK_RIGHT, _SCAN_RIGHT),
    },
}

# OpenProcess desired-access flag: enough to query the image path, nothing
# more (narrowest privilege that satisfies get_process_image_path's need).
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_PATH = 260

# DWMWA_EXTENDED_FRAME_BOUNDS: the visible window frame (excludes the
# invisible resize-border padding DWM adds around GetWindowRect on Windows
# 10/11), matching what a user actually sees as the window's edge.
_DWMWA_EXTENDED_FRAME_BOUNDS = 9

_SW_RESTORE = 9
_VK_MENU = 0x12
# Standard PC/AT "make" scan code for the (left) Alt key.
_ALT_SCAN_CODE = 0x38

_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_SCANCODE = 0x0008

_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1


class _RECT(ctypes.Structure):
    """Win32 RECT: (left, top, right, bottom), all plain c_long -- no wintypes."""

    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_short),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("union", _INPUT_UNION),
    ]


def key_codes_for(direction: TurnDirection, mode: PageMode) -> tuple[int, int]:
    """Map a page turn direction to its Windows (virtual key, scan code) pair.

    The mapping is mode-dependent: which physical arrow key advances the
    page depends on the book's binding direction (see module docstring).

    Args:
        direction: NEXT or PREV.
        mode: HORIZONTAL (left-bound) or VERTICAL (right-bound).

    Returns:
        (vk, scan) for the given direction and mode.
    """
    return _KEY_CODES[mode][direction]


def matches_kindle_process(image_path: str | None, exe_names: Sequence[str]) -> bool:
    """Check whether a process image path's basename matches a Kindle exe name.

    Args:
        image_path: Full path to the process's executable, or None if it
            could not be queried (e.g. access denied, or the process has
            already exited).
        exe_names: Candidate executable basenames (e.g. "kindle.exe"),
            compared case-insensitively.

    Returns:
        True if image_path's basename matches any name in exe_names.
    """
    if not image_path:
        return False
    basename = os.path.basename(image_path).lower()
    return basename in {name.lower() for name in exe_names}


def enumerate_top_level_windows() -> list[tuple[int, int]]:
    """List visible top-level windows as (hwnd, pid) tuples.

    Thin glue over `EnumWindows` + `IsWindowVisible` +
    `GetWindowThreadProcessId`, isolated so tests can monkeypatch it without
    touching the real Win32 API.
    """
    user32 = ctypes.windll.user32
    wndenumproc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
    results: list[tuple[int, int]] = []

    def _callback(hwnd, _lparam):
        if user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
            pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
            results.append((hwnd, pid.value))
        return 1

    user32.EnumWindows(wndenumproc(_callback), 0)
    return results


def get_process_image_path(pid: int) -> str | None:
    """Get a process's executable image path, or None if it cannot be queried.

    Thin glue over `OpenProcess` + `QueryFullProcessImageNameW`, isolated so
    tests can monkeypatch it without touching the real Win32 API. The handle
    is always closed via CloseHandle, even on failure.
    """
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(_MAX_PATH)
        size = ctypes.c_ulong(_MAX_PATH)
        ok = kernel32.QueryFullProcessImageNameW(
            ctypes.c_void_p(handle), 0, buffer, ctypes.byref(size)
        )
        if not ok:
            return None
        return buffer.value
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def get_foreground_window_pid() -> int | None:
    """Get the PID owning the current foreground window, or None if there is none.

    Thin glue over `GetForegroundWindow` + `GetWindowThreadProcessId`,
    isolated so tests can monkeypatch it without touching the real Win32 API.
    """
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    return pid.value


def get_window_text(hwnd: int) -> str | None:
    """Get a window's raw title text, or None if it has none / cannot be read.

    Thin glue over `GetWindowTextLengthW` + `GetWindowTextW`, isolated so
    tests can monkeypatch it without touching the real Win32 API.
    """
    user32 = ctypes.windll.user32
    length = user32.GetWindowTextLengthW(ctypes.c_void_p(hwnd))
    if length == 0:
        return None
    buffer = ctypes.create_unicode_buffer(length + 1)
    copied = user32.GetWindowTextW(ctypes.c_void_p(hwnd), buffer, length + 1)
    if copied == 0:
        return None
    return buffer.value


def get_extended_frame(hwnd: int) -> tuple[int, int, int, int] | None:
    """Get a window's visible frame (x, y, w, h), or None if it cannot be determined.

    Thin glue over `DwmGetWindowAttribute(DWMWA_EXTENDED_FRAME_BOUNDS)`,
    isolated so tests can monkeypatch it without touching the real Win32 API.
    Falls back to `GetWindowRect` (less precise -- includes any DWM
    drop-shadow padding -- but works even without DWM composition) if the
    DWM query fails.
    """
    rect = _RECT()
    hresult = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.c_void_p(hwnd),
        _DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect),
        ctypes.sizeof(rect),
    )
    if hresult == 0:
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)

    fallback_rect = _RECT()
    ok = ctypes.windll.user32.GetWindowRect(
        ctypes.c_void_p(hwnd), ctypes.byref(fallback_rect)
    )
    if not ok:
        return None
    return (
        fallback_rect.left,
        fallback_rect.top,
        fallback_rect.right - fallback_rect.left,
        fallback_rect.bottom - fallback_rect.top,
    )


def is_window_valid(hwnd: int) -> bool:
    """Check whether hwnd still refers to an existing window.

    Thin glue over `IsWindow`, isolated so tests can monkeypatch it without
    touching the real Win32 API. Used to invalidate a cached hwnd that may
    have gone stale (e.g. Kindle was closed and relaunched).
    """
    return bool(ctypes.windll.user32.IsWindow(ctypes.c_void_p(hwnd)))


def bring_to_foreground(hwnd: int) -> None:
    """Restore (if minimized) and bring a window to the foreground.

    Thin glue over `ShowWindow`/`SetForegroundWindow`, isolated so tests can
    monkeypatch it without touching the real Win32 API.

    Windows enforces a "foreground lock": SetForegroundWindow silently fails
    (returns FALSE, no error raised) unless the calling process generated
    the most recent input event. Synthesizing a harmless ALT key tap via
    SendInput first satisfies that check -- the tap itself counts as "this
    process generated input" -- letting the following SetForegroundWindow
    call actually take effect instead of being silently ignored. This is a
    well-known, widely-used workaround for the foreground-lock restriction.
    """
    user32 = ctypes.windll.user32
    hwnd_ptr = ctypes.c_void_p(hwnd)
    if user32.IsIconic(hwnd_ptr):
        user32.ShowWindow(hwnd_ptr, _SW_RESTORE)

    _tap_alt_key()
    user32.SetForegroundWindow(hwnd_ptr)


def send_key(vk: int, scan: int) -> None:
    """Synthesize a key press (down then up) via SendInput, by scan code.

    Thin glue over `SendInput`, isolated so tests can monkeypatch it without
    touching the real Win32 API. Sends via KEYEVENTF_SCANCODE (hardware scan
    code) rather than the virtual key, since some webview-hosted apps
    (Kindle for PC's UI is Qt/webview-based) ignore VK-only synthetic input
    but do honor scan-code input.

    Args:
        vk: Virtual key code. Kept for signature symmetry with key_codes_for
            (and any future non-scancode path); not transmitted to Win32
            when KEYEVENTF_SCANCODE is set, per Win32 semantics.
        scan: Hardware scan code to send.
    """
    flags_down = _KEYEVENTF_SCANCODE | _KEYEVENTF_EXTENDEDKEY
    flags_up = flags_down | _KEYEVENTF_KEYUP
    _send_key_input(scan, flags_down)
    _send_key_input(scan, flags_up)


def _tap_alt_key() -> None:
    """Synthesize a harmless ALT key down+up; see bring_to_foreground()."""
    flags_down = _KEYEVENTF_EXTENDEDKEY
    flags_up = flags_down | _KEYEVENTF_KEYUP
    _send_key_input_vk(_VK_MENU, _ALT_SCAN_CODE, flags_down)
    _send_key_input_vk(_VK_MENU, _ALT_SCAN_CODE, flags_up)


def _send_key_input(scan: int, flags: int) -> None:
    """Build and dispatch a single scan-code-only KEYBDINPUT via SendInput."""
    _dispatch_keybd_input(wVk=0, wScan=scan, flags=flags)


def _send_key_input_vk(vk: int, scan: int, flags: int) -> None:
    """Build and dispatch a single KEYBDINPUT with an explicit VK (used only
    for the internal ALT-tap workaround, which needs the actual VK_MENU)."""
    _dispatch_keybd_input(wVk=vk, wScan=scan, flags=flags)


def _dispatch_keybd_input(*, wVk: int, wScan: int, flags: int) -> None:
    keyboard_input = _KEYBDINPUT(wVk=wVk, wScan=wScan, dwFlags=flags, time=0, dwExtraInfo=None)
    input_struct = _INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=keyboard_input))
    ctypes.windll.user32.SendInput(1, ctypes.byref(input_struct), ctypes.sizeof(input_struct))


def send_click(x: int, y: int) -> None:
    """Move the cursor to (x, y) and synthesize a left-click via SendInput.

    Thin glue over `SetCursorPos` + `SendInput`, isolated so tests can
    monkeypatch it without touching the real Win32 API.

    Args:
        x: Target screen x coordinate (physical px, virtual-screen coords).
        y: Target screen y coordinate (physical px, virtual-screen coords).
    """
    set_cursor_pos(x, y)
    _dispatch_mouse_input(_MOUSEEVENTF_LEFTDOWN)
    _dispatch_mouse_input(_MOUSEEVENTF_LEFTUP)


def _dispatch_mouse_input(flags: int) -> None:
    mouse_input = _MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=None)
    input_struct = _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=mouse_input))
    ctypes.windll.user32.SendInput(1, ctypes.byref(input_struct), ctypes.sizeof(input_struct))


def set_cursor_pos(x: int, y: int) -> None:
    """Move the mouse cursor to (x, y), physical px, virtual-screen coordinates.

    Thin glue over `SetCursorPos`, isolated so tests can monkeypatch it
    without touching the real Win32 API.
    """
    ctypes.windll.user32.SetCursorPos(x, y)


class WindowsWindowController:
    """Controls the Kindle app window on Windows: activation, title, page turns.

    Mirrors mac's WindowController's public surface (activate/is_frontmost/
    ensure_frontmost/get_window_frame/get_window_title/park_cursor/
    turn_page) so Orchestrator can drive either controller interchangeably;
    every method here is backed by ctypes Win32 calls instead of
    AppleScript/AppKit/Quartz.
    """

    def __init__(
        self,
        exe_names: Sequence[str] = ("kindle.exe",),
        title_suffixes: Sequence[str] = (" - Kindle", " - Kindle for PC"),
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """Initialize WindowsWindowController.

        Args:
            exe_names: Candidate process executable basenames to match when
                resolving the Kindle window (case-insensitive).
            title_suffixes: Candidate trailing window-title suffixes to
                strip via window_utils.clean_window_title (first match
                wins). Kindle for PC 2.7.1's library-view title was
                confirmed on real hardware to be the account name, not a
                book title (e.g. "<氏名>さんの Kindle for PC"), so none of
                these suffixes match it and it passes through unchanged --
                callers should pass --title explicitly. The reader-view
                title format is still unconfirmed (the deprecated 2.7.1
                app could not open a book to check; 実機検証対象), so both a
                mac-style " - Kindle" and a "Kindle for PC" suffix are kept
                as tolerant candidates.
            sleep: Wait function used between ensure_frontmost() retry
                attempts. Defaults to `time.sleep`; tests inject a no-op (or
                recording stub) to run instantly.
        """
        self.exe_names = exe_names
        self.title_suffixes = title_suffixes
        self._sleep = sleep if sleep is not None else time.sleep
        self._hwnd: int | None = None
        self._pid: int | None = None

    def _resolve_hwnd(self) -> int | None:
        """Find (or reuse) the Kindle top-level window handle.

        The cached hwnd is revalidated with is_window_valid() before reuse:
        a cached hwnd can go stale if Kindle was closed and relaunched
        (recycling the handle value, or leaving it dangling), so a cache hit
        must not be trusted blindly. On a cache miss, re-resolves via a
        fresh window enumeration + exe-name match.
        """
        if self._hwnd is not None and is_window_valid(self._hwnd):
            return self._hwnd

        for hwnd, pid in enumerate_top_level_windows():
            image_path = get_process_image_path(pid)
            if matches_kindle_process(image_path, self.exe_names):
                self._hwnd = hwnd
                self._pid = pid
                return hwnd

        self._hwnd = None
        self._pid = None
        return None

    def activate(self) -> None:
        """Bring the Kindle application window to the foreground.

        Raises:
            RuntimeError: If no window matching exe_names could be found
                (e.g. Kindle for PC is not running).
        """
        hwnd = self._resolve_hwnd()
        if hwnd is None:
            raise RuntimeError(
                "Kindleのウィンドウが見つかりません。Kindle for PCが起動していることを確認してください。"
            )
        bring_to_foreground(hwnd)

    def is_frontmost(self) -> bool:
        """Check whether the Kindle process currently owns the foreground window.

        Revalidates the resolved window on every call (via _resolve_hwnd(),
        same as every other public method here) rather than trusting a
        cached pid indefinitely: if Kindle is closed and relaunched (new
        hwnd/pid) while the orchestrator is passively polling this method
        (`_recover_focus` deliberately never calls activate() during passive
        polling), a stale pid would otherwise never match the new window's
        foreground pid again. _resolve_hwnd() keeps this cheap in the common
        case -- a valid cached hwnd costs one is_window_valid() call, not a
        full re-enumeration.

        Returns:
            True if the foreground window's PID matches the resolved Kindle
            PID; False if it does not match or the Kindle window could not
            be resolved.
        """
        hwnd = self._resolve_hwnd()
        if hwnd is None:
            return False
        foreground_pid = get_foreground_window_pid()
        return foreground_pid is not None and foreground_pid == self._pid

    def ensure_frontmost(self) -> bool:
        """Ensure the Kindle process is frontmost, activating it if needed.

        Same bounded-retry strategy as mac's WindowController.ensure_frontmost:
        up to `_ENSURE_FRONTMOST_MAX_ATTEMPTS` attempts, each checking
        is_frontmost() first so an already-frontmost window costs zero
        activate() calls.

        Returns:
            True if Kindle is frontmost (immediately or after recovery);
            False if still not frontmost after exhausting all retries.
        """
        for _ in range(_ENSURE_FRONTMOST_MAX_ATTEMPTS):
            if self.is_frontmost():
                return True
            self.activate()
            self._sleep(_ENSURE_FRONTMOST_RETRY_INTERVAL_SECONDS)
        return False

    def get_window_frame(self) -> tuple[int, int, int, int] | None:
        """Get the Kindle window's screen frame (x, y, w, h), or None on failure."""
        hwnd = self._resolve_hwnd()
        if hwnd is None:
            return None
        return get_extended_frame(hwnd)

    def get_window_title(self) -> str | None:
        """Get the Kindle window's title, cleaned of the app-name suffix, or None on failure."""
        hwnd = self._resolve_hwnd()
        if hwnd is None:
            return None
        raw = get_window_text(hwnd)
        if raw is None:
            return None
        return clean_window_title(raw, suffixes=self.title_suffixes)

    def park_cursor(self, region: ScreenRegion) -> None:
        """Move the mouse cursor clear of the reading area.

        Args:
            region: Calibration screen region, used as the park-point
                fallback when the window frame cannot be determined.
        """
        window_frame = self.get_window_frame()
        x, y = derive_park_point(region, window_frame)
        set_cursor_pos(x, y)

    def turn_page(
        self,
        method: TurnMethod,
        direction: TurnDirection,
        mode: PageMode,
        click_point: tuple[int, int] | None,
    ) -> None:
        """Turn a page in the Kindle window via key press or click.

        Args:
            method: KEY (send an arrow key's (vk, scan) via SendInput) or
                CLICK (click a screen point via SendInput).
            direction: NEXT or PREV. Only used for KEY.
            mode: Page binding mode (HORIZONTAL or VERTICAL). Only used for
                KEY, since the physical key for a given direction flips
                depending on binding direction.
            click_point: Screen point (physical px, virtual-screen coords)
                to click. Required (non-None) when method is CLICK.

        Raises:
            ValueError: If method is CLICK and click_point is None.
        """
        if method == TurnMethod.KEY:
            vk, scan = key_codes_for(direction, mode)
            send_key(vk, scan)
            return

        if click_point is None:
            raise ValueError("click_point is required when method is CLICK")

        x, y = click_point
        send_click(x, y)
