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
# from window_controller.py's mac _KEY_CODES table by analogy, and confirmed
# against a real right-bound vertical book under the Microsoft Store "Amazon
# Kindle: Reading App" (2026-07-12 real-hardware verification): Left=next,
# Right=prev, matching this VERTICAL mapping exactly.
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

# Windows has no built-in tool for reading off a window's pixel coordinates,
# which made calibrate's manual "x,y,width,height" entry a real usability
# barrier. These two bands let auto scan-region derivation exclude the
# title bar and page-number footer from the DWM extended frame without a
# saved calibration. Measured on the Microsoft Store "Amazon Kindle: Reading
# App" v1.0.18632 at 96 DPI (100% scaling), 2026-07-12 real-hardware
# verification: the app draws a WinUI custom title bar *inside* its client
# area (unlike a classic Win32 caption bar), so GetClientRect's top edge
# coincides with the DWM extended frame's top edge and cannot be used to
# exclude it -- only a measured offset can. The background band behind the
# title bar/menu (RGB 247,249,250) fills y=0..47 and switches to white (page
# content) exactly at y=48, giving a 48 DIP title-bar height. Likewise the
# "ページ N/M P%" footer text floats roughly 28-40px above the frame's
# bottom edge (drawn over white background, not a filled band); the body
# copy ends well above that with margin to spare, so excluding 48 DIP from
# the bottom removes the footer without ever clipping body text.
_TITLE_BAR_DIP = 48
_FOOTER_DIP = 48

_SW_RESTORE = 9
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_SCANCODE = 0x0008

_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1


def _ensure_window_foreground(
    hwnd: int,
    *,
    restore_if_iconic: Callable[[int], None],
    get_foreground_window: Callable[[], int | None],
    get_foreground_thread_id: Callable[[int], int],
    get_current_thread_id: Callable[[], int],
    attach_thread_input: Callable[[int, int, bool], bool],
    bring_window_to_top: Callable[[int], None],
    set_foreground_window: Callable[[int], None],
) -> None:
    """Pure orchestration for breaking Windows 11's foreground-lock restriction.

    Coordinates attaching/detaching from the foreground thread's input queue via
    AttachThreadInput to allow SetForegroundWindow to take effect. The finally
    block ensures detach is always called if attach succeeded, protecting against
    exceptions raised by bring_to_top or set_foreground_window.

    Windows 11 enforces a "foreground lock": SetForegroundWindow silently fails
    unless the calling thread generated the most recent input event. On Windows 11,
    the ALT-key-tap workaround (synthesizing a fake input event) no longer breaks
    this lock against a fully separate foreground app. Instead, we temporarily
    attach this thread's input queue to the foreground thread's queue via
    AttachThreadInput; while attached, SetForegroundWindow is honored.

    Verified working 3/3 against the Microsoft Store Kindle app 1.0.18632
    (process still named Kindle.exe, a normal Win32 top-level window, not UWP).

    Args:
        hwnd: Target window handle to bring to foreground.
        restore_if_iconic: Callable to restore window if minimized.
        get_foreground_window: Callable returning current foreground hwnd or None.
        get_foreground_thread_id: Callable(hwnd) -> thread_id of that window.
        get_current_thread_id: Callable returning current thread ID.
        attach_thread_input: Callable(our_tid, fg_tid, flag) -> bool. Attaches
            (flag=True) or detaches (flag=False). Returns True if successful.
        bring_window_to_top: Callable(hwnd) to call BringWindowToTop.
        set_foreground_window: Callable(hwnd) to call SetForegroundWindow.
    """
    restore_if_iconic(hwnd)

    fg_hwnd = get_foreground_window()
    if fg_hwnd is None:
        set_foreground_window(hwnd)
        return

    fg_tid = get_foreground_thread_id(fg_hwnd)
    our_tid = get_current_thread_id()

    # Only attach if threads are different and attach succeeds.
    attached = (fg_tid != our_tid) and attach_thread_input(our_tid, fg_tid, True)
    try:
        bring_window_to_top(hwnd)
        set_foreground_window(hwnd)
    finally:
        if attached:
            attach_thread_input(our_tid, fg_tid, False)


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


def derive_scan_region(
    frame: tuple[int, int, int, int],
    dpi: int,
    top_dip: int = _TITLE_BAR_DIP,
    bottom_dip: int = _FOOTER_DIP,
) -> ScreenRegion:
    """Derive a scan region from a window's frame by excluding the top and
    bottom bands (title bar and page-number footer), scaled from DIP to the
    window's actual DPI.

    Args:
        frame: Window's visible frame (x, y, w, h) in physical px, as
            returned by get_extended_frame.
        dpi: Window's DPI, as returned by get_window_dpi. 96 is the DIP
            baseline (100% scaling); higher values scale both bands up.
        top_dip: Height of the top band to exclude, in DIP. Defaults to
            _TITLE_BAR_DIP.
        bottom_dip: Height of the bottom band to exclude, in DIP. Defaults
            to _FOOTER_DIP.

    Returns:
        A ScreenRegion covering the frame with the scaled top/bottom bands
        removed; x and width are left unchanged (only the top/bottom bars
        are excluded, per this feature's scope).

    Raises:
        ValueError: If the resulting height is not positive -- the frame is
            too small for the excluded bands to fit (e.g. the window is
            still minimized/tiny, or the reader view is not yet shown).
    """
    x, y, w, h = frame
    top = round(top_dip * dpi / 96)
    bottom = round(bottom_dip * dpi / 96)
    new_height = h - top - bottom
    if new_height <= 0:
        raise ValueError(
            "ウィンドウが小さすぎるか、リーダー表示になっていません"
            f"（フレーム高さ={h}px、上下除外分={top + bottom}px）。"
            "Kindleで書籍を開いた状態でウィンドウを最大化してから実行してください。"
        )
    return ScreenRegion(x=x, y=y + top, width=w, height=new_height)


def get_window_dpi(hwnd: int) -> int:
    """Get a window's DPI via GetDpiForWindow, or 96 (the DIP baseline) on failure.

    Thin glue over `user32!GetDpiForWindow` (Windows 10 1607+), isolated so
    tests can monkeypatch it without touching the real Win32 API. Falls back
    to 96 -- meaning "no scaling" to derive_scan_region's DIP-to-px math --
    if the API is unavailable (AttributeError, e.g. an older Windows without
    this export) or reports a falsy value (0).
    """
    try:
        dpi = ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd))
    except AttributeError:
        return 96
    return dpi if dpi else 96


def is_window_valid(hwnd: int) -> bool:
    """Check whether hwnd still refers to an existing window.

    Thin glue over `IsWindow`, isolated so tests can monkeypatch it without
    touching the real Win32 API. Used to invalidate a cached hwnd that may
    have gone stale (e.g. Kindle was closed and relaunched).
    """
    return bool(ctypes.windll.user32.IsWindow(ctypes.c_void_p(hwnd)))


def bring_to_foreground(hwnd: int) -> None:
    """Restore (if minimized) and bring a window to the foreground.

    Thin glue over the AttachThreadInput-based orchestration for breaking
    Windows 11's foreground-lock restriction, isolated so tests can
    monkeypatch it without touching the real Win32 API.

    Windows enforces a "foreground lock": SetForegroundWindow silently fails
    (returns FALSE, no error raised) unless the calling thread has generated
    the most recent input event. On Windows 11, synthesizing input events
    (e.g., ALT key taps) no longer breaks this lock against a fully separate
    foreground application. Instead, we temporarily attach this thread's
    input queue to the foreground thread's queue via AttachThreadInput; while
    attached, SetForegroundWindow is honored.

    This technique was verified working 3/3 against the Microsoft Store Kindle
    app version 1.0.18632 (process named Kindle.exe, a standard Win32 top-level
    window, not a UWP/ApplicationFrameHost wrapper).
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    def _restore_if_iconic(h: int) -> None:
        if user32.IsIconic(ctypes.c_void_p(h)):
            user32.ShowWindow(ctypes.c_void_p(h), _SW_RESTORE)

    def _get_foreground_window() -> int | None:
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        fg = user32.GetForegroundWindow()
        return fg if fg else None

    def _get_foreground_thread_id(h: int) -> int:
        """Get the thread ID of a window via GetWindowThreadProcessId.

        GetWindowThreadProcessId returns the thread ID; the process ID is
        written to the optional out-parameter (which we pass as None).
        """
        return user32.GetWindowThreadProcessId(ctypes.c_void_p(h), None)

    def _get_current_thread_id() -> int:
        return kernel32.GetCurrentThreadId()

    def _attach_thread_input(our_tid: int, fg_tid: int, attach: bool) -> bool:
        result = user32.AttachThreadInput(our_tid, fg_tid, attach)
        return bool(result)

    def _bring_window_to_top(h: int) -> None:
        user32.BringWindowToTop(ctypes.c_void_p(h))

    def _set_foreground_window(h: int) -> None:
        user32.SetForegroundWindow(ctypes.c_void_p(h))

    _ensure_window_foreground(
        hwnd,
        restore_if_iconic=_restore_if_iconic,
        get_foreground_window=_get_foreground_window,
        get_foreground_thread_id=_get_foreground_thread_id,
        get_current_thread_id=_get_current_thread_id,
        attach_thread_input=_attach_thread_input,
        bring_window_to_top=_bring_window_to_top,
        set_foreground_window=_set_foreground_window,
    )


def send_key(vk: int, scan: int) -> None:
    """Synthesize a key press (down then up) via SendInput, by scan code.

    Thin glue over `SendInput`, isolated so tests can monkeypatch it without
    touching the real Win32 API. Sends via KEYEVENTF_SCANCODE (hardware scan
    code) rather than the virtual key.

    Real-hardware testing against the Microsoft Store "Amazon Kindle:
    Reading App" found that BOTH scan-code and virtual-key arrow input are
    honored once the reader's content pane has keyboard focus -- so
    scancode-vs-VK is not actually the deciding factor for whether a
    synthesized key reaches the app. The real prerequisite is establishing
    keyboard focus on the content pane in the first place: immediately after
    opening a book, before any click lands inside the content, arrow keys
    (either representation) are silently ignored; one click into the
    content pane establishes focus, and it then stays sticky across
    foreground switches. Scan-code injection is kept here regardless, since
    it is at least as compatible as VK injection and this module has no
    reason to prefer VK.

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


def _send_key_input(scan: int, flags: int) -> None:
    """Build and dispatch a single scan-code-only KEYBDINPUT via SendInput."""
    _dispatch_keybd_input(wVk=0, wScan=scan, flags=flags)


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
                wins). Confirmed on real hardware (both the legacy Kindle
                for PC 2.7.1 and the Microsoft Store "Amazon Kindle:
                Reading App" v1.0.18632): Kindle for PC 2.7.1's
                library-view title is the account name, not a book title
                (e.g. "<氏名>さんの Kindle for PC"); the Store app's title is
                always the literal fixed string "Kindle" -- in both the
                library view AND the reader view, with no account name or
                book title ever included. None of these suffixes match
                either format, so the raw title passes through unchanged
                in every case -- this is harmless (get_window_title() just
                returns something unusable as a filename), but it does mean
                callers should pass --title explicitly on Windows for a
                meaningful output filename, rather than relying on the
                window title fallback the way macOS callers can.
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

        Among the Kindle-owned matches, the one with the largest frame area
        (width*height) is selected, not simply the first one enumerated.
        Real-hardware live verification (2026-07-12) found that the
        Microsoft Store "Amazon Kindle: Reading App" process owns several
        top-level windows at once: the actual reader window, a phantom
        window (no title, 0x0 frame), and transient "Tooltip" popups that
        appear on cursor hover (as small as 40x27). Enumeration order is not
        guaranteed to put the reader window first -- a live capture returned
        the Tooltip window before the reader -- so first-match selection
        could resolve to a tiny popup instead of the reader, and
        get_scan_region()/derive_scan_region would then raise ValueError on
        the undersized frame. The reader window is reliably the largest of
        the process's top-level windows, so largest-area selection is robust
        regardless of how many transient/phantom windows happen to exist at
        enumeration time.
        """
        if self._hwnd is not None and is_window_valid(self._hwnd):
            return self._hwnd

        matches = [
            (hwnd, pid)
            for hwnd, pid in enumerate_top_level_windows()
            if matches_kindle_process(get_process_image_path(pid), self.exe_names)
        ]
        if not matches:
            self._hwnd = None
            self._pid = None
            return None

        def _frame_area(hwnd_pid: tuple[int, int]) -> int:
            hwnd, _pid = hwnd_pid
            frame = get_extended_frame(hwnd)
            if frame is None:
                return 0
            _x, _y, w, h = frame
            return w * h

        # max() keeps the first element on ties, so if every candidate's
        # frame is None/zero-area (frame momentarily undeterminable), this
        # still falls back to the first enumerated match rather than
        # silently discarding all candidates.
        best_hwnd, best_pid = max(matches, key=_frame_area)
        self._hwnd = best_hwnd
        self._pid = best_pid
        return best_hwnd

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

    def get_scan_region(self) -> ScreenRegion | None:
        """Derive the scan region to capture, without a saved calibration.

        Excludes the title bar and page-number footer (see _TITLE_BAR_DIP/
        _FOOTER_DIP) from the window's current DWM frame, scaled to its
        current DPI -- the calibrate-free path `platform_factory.
        auto_scan_region` uses on Windows.

        Returns:
            The derived ScreenRegion, or None if the Kindle window cannot be
            resolved or its frame cannot be determined.
        """
        hwnd = self._resolve_hwnd()
        if hwnd is None:
            return None
        frame = get_extended_frame(hwnd)
        if frame is None:
            return None
        dpi = get_window_dpi(hwnd)
        return derive_scan_region(frame, dpi)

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
