"""Kindle window control via AppleScript (osascript), cliclick, and AppKit/Quartz.

Wraps OS-level boundaries: application activation, frontmost window title
retrieval, and page turning (key press or click) are delegated to external
tools invoked via subprocess. Frontmost-app detection and cursor parking use
AppKit/Quartz (pyobjc) directly instead: `System Events... whose frontmost
is true` measured 約 500-600ms against the real Kindle app versus 約 0.01ms for
NSWorkspace, and AppleScript cursor control does not actually move the
pointer the way a synthesized CGEvent does. Command/keycode construction,
title cleanup, and window-frame parsing are pure functions so they can be
unit tested without touching any OS boundary; the WindowController methods
and the module-level `frontmost_app_name`/`post_mouse_move` functions are the
thin, untested-in-isolation glue around subprocess.run / AppKit / Quartz.
"""

import subprocess
import time
from collections.abc import Callable, Sequence

from AppKit import NSWorkspace
from Quartz import (
    CGEventCreateMouseEvent,
    CGEventPost,
    kCGEventMouseMoved,
    kCGHIDEventTap,
    kCGMouseButtonLeft,
)

from kindle2pdf.models import PageMode, ScreenRegion, TurnDirection, TurnMethod

# Wait between ensure_frontmost() retry attempts, and the number of attempts
# before giving up. Verified against the real Kindle app: an activate() call
# reliably restores key delivery after focus loss, so no `set frontmost`
# AppleScript fallback is needed.
_ENSURE_FRONTMOST_RETRY_INTERVAL_SECONDS = 0.5
_ENSURE_FRONTMOST_MAX_ATTEMPTS = 3

# Physical key codes depend on binding direction, not just logical direction:
# in a right-bound (vertical Japanese) book, advancing to the next page moves
# the reading position rightward, which the Kindle app maps to the LEFT
# arrow key -- the opposite of a left-bound (horizontal) book. Verified
# against the real Kindle app (see feature spec PoC).
_KEY_CODES = {
    PageMode.HORIZONTAL: {
        TurnDirection.NEXT: 124,  # right arrow
        TurnDirection.PREV: 123,  # left arrow
    },
    PageMode.VERTICAL: {
        TurnDirection.NEXT: 123,  # left arrow (right-bound: next = leftward)
        TurnDirection.PREV: 124,  # right arrow
    },
}


def key_code_for(direction: TurnDirection, mode: PageMode) -> int:
    """Map a page turn direction to its macOS virtual key code.

    The mapping is mode-dependent: which physical arrow key advances the
    page depends on the book's binding direction (see module docstring).

    Args:
        direction: NEXT or PREV.
        mode: HORIZONTAL (left-bound) or VERTICAL (right-bound).

    Returns:
        The macOS virtual key code for the given direction and mode.
    """
    return _KEY_CODES[mode][direction]


def clean_window_title(raw: str | None) -> str:
    """Strip the trailing app-name suffix (e.g. " - Kindle") from a window title.

    Only removes the suffix if the title actually ends with " - Kindle";
    does not remove internal " - " separators that are part of the book's
    actual title (e.g., subtitles).

    Args:
        raw: Raw window title as reported by the OS, or None/empty.

    Returns:
        The book title with the " - Kindle" suffix removed (if present) and
        surrounding whitespace stripped. Empty string if raw is None or
        empty/blank.
    """
    if not raw:
        return ""

    stripped = raw.strip()
    if not stripped:
        return ""

    # Only remove " - Kindle" if the title actually ends with it.
    # Preserves internal " - " separators that are part of the book title.
    kindle_suffix = " - Kindle"
    if stripped.endswith(kindle_suffix):
        return stripped[: -len(kindle_suffix)].strip()

    return stripped


def parse_window_frame(
    position_raw: str, size_raw: str
) -> tuple[int, int, int, int] | None:
    """Parse osascript position/size output into an (x, y, w, h) frame tuple.

    `get position of front window` and `get size of front window` each
    return a comma-separated pair like "140, 100"; this combines the two
    into the single frame tuple the rest of the module works with.

    Args:
        position_raw: Raw "x, y" string from `get position of front window`.
        size_raw: Raw "w, h" string from `get size of front window`.

    Returns:
        (x, y, w, h) as ints, or None if either string could not be parsed
        into exactly two integers.
    """
    position = _parse_int_pair(position_raw)
    size = _parse_int_pair(size_raw)
    if position is None or size is None:
        return None

    x, y = position
    w, h = size
    return (x, y, w, h)


def _parse_int_pair(raw: str) -> tuple[int, int] | None:
    """Parse a "a, b" string into a two-int tuple, or None if malformed."""
    parts = raw.split(",")
    if len(parts) != 2:
        return None

    try:
        return int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return None


def derive_park_point(
    region: ScreenRegion, window_frame: tuple[int, int, int, int] | None
) -> tuple[float, float]:
    """Derive where to park the mouse cursor, clear of the reading area.

    Parks just outside the top-right corner of the window (or, when the
    window frame is unavailable, the calibration region) -- verified on the
    real Kindle app to keep the pointer off the page without stealing key
    delivery focus. The offset may push the point off-screen (e.g. negative
    y for a window flush with the screen top); this is left unclamped since
    the OS clamps mouse-move coordinates to the screen bounds itself.

    Args:
        region: Calibration screen region, used as the fallback when
            window_frame is None.
        window_frame: (x, y, w, h) of the frontmost window, or None if it
            could not be determined.

    Returns:
        (x, y) screen point to move the cursor to.
    """
    if window_frame is not None:
        x, y, w, _h = window_frame
    else:
        x, y, w = region.x, region.y, region.width

    return (x + w + 60, y - 60)


def frontmost_app_name() -> str | None:
    """Get the localized name of the frontmost application.

    Thin glue over AppKit's `NSWorkspace`, isolated so tests can monkeypatch
    it without touching real AppKit APIs. Used instead of the `System
    Events... whose frontmost is true` osascript query, which measured
    約 500-600ms against the real Kindle app versus 約 0.01ms for this in-process
    call.

    Returns:
        The frontmost application's localized name, or None if it could not
        be determined (e.g. no frontmost application).
    """
    frontmost = NSWorkspace.sharedWorkspace().frontmostApplication()
    if frontmost is None:
        return None
    return frontmost.localizedName()


def post_mouse_move(x: float, y: float) -> None:
    """Move the mouse cursor to (x, y) via a synthesized CGEvent.

    Thin glue over Quartz's CGEventCreateMouseEvent/CGEventPost, isolated so
    tests can monkeypatch it without touching real Quartz APIs. Used instead
    of AppleScript's `System Events` cursor control, which does not actually
    move the pointer; a CGEventPost-synthesized mouse-moved event does
    (verified against the real Kindle app).

    Args:
        x: Target screen x coordinate (pt, global).
        y: Target screen y coordinate (pt, global).
    """
    event = CGEventCreateMouseEvent(
        None, kCGEventMouseMoved, (x, y), kCGMouseButtonLeft
    )
    CGEventPost(kCGHIDEventTap, event)


class WindowController:
    """Controls the Kindle app window: activation, title, and page turns."""

    def __init__(
        self,
        app_names: Sequence[str] = ("Amazon Kindle", "Kindle"),
        process_name: str = "Kindle",
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """Initialize WindowController.

        Args:
            app_names: Candidate application names to try, in order, when
                activating the app (used in AppleScript `tell application`
                clauses). Multiple candidates are needed because the new
                Kindle for Mac app bundle is named "Amazon Kindle.app" while
                older installs are named "Kindle.app" — trying both lets
                activation succeed regardless of which is installed.
            process_name: Name of the running process, as known to System
                Events (used in AppleScript `tell process` clauses). Unlike
                the app bundle name, the process name has stayed "Kindle"
                across both app versions.
            sleep: Wait function used between ensure_frontmost() retry
                attempts. Defaults to `time.sleep`; tests inject a no-op (or
                a recording stub) to run instantly.
        """
        self.app_names = app_names
        self.process_name = process_name
        self._sleep = sleep if sleep is not None else time.sleep

    def activate(self) -> None:
        """Bring the Kindle application to the foreground.

        Tries each name in `app_names` in order until one succeeds, to work
        around the bundle-name difference between the new Kindle for Mac
        app ("Amazon Kindle.app") and the classic app ("Kindle.app").

        Raises:
            ValueError: If app_names is empty.
            subprocess.CalledProcessError: If every candidate in app_names
                fails (the error from the last candidate is raised).
        """
        error: subprocess.CalledProcessError | None = None
        for app_name in self.app_names:
            try:
                subprocess.run(
                    ["osascript", "-e", f'tell application "{app_name}" to activate'],
                    check=True,
                )
                return
            except subprocess.CalledProcessError as exc:
                error = exc
        if error is not None:
            raise error
        raise ValueError("app_names must not be empty")

    def is_frontmost(self) -> bool:
        """Check whether the Kindle process is currently frontmost.

        Returns:
            True if the frontmost application's name matches process_name;
            False if it does not match or could not be determined.
        """
        return frontmost_app_name() == self.process_name

    def ensure_frontmost(self) -> bool:
        """Ensure the Kindle process is frontmost, activating it if needed.

        Retries up to `_ENSURE_FRONTMOST_MAX_ATTEMPTS` times: each attempt
        checks is_frontmost() first (so an already-frontmost window costs
        zero activate() calls), and only calls activate() + waits
        `_ENSURE_FRONTMOST_RETRY_INTERVAL_SECONDS` on a mismatch before the
        next check. No `set frontmost` AppleScript fallback is needed --
        activate() alone reliably restores key delivery (verified against
        the real Kindle app).

        Returns:
            True if Kindle is frontmost (immediately or after recovery);
            False if it is still not frontmost after exhausting all retries.
        """
        for _ in range(_ENSURE_FRONTMOST_MAX_ATTEMPTS):
            if self.is_frontmost():
                return True
            self.activate()
            self._sleep(_ENSURE_FRONTMOST_RETRY_INTERVAL_SECONDS)
        return False

    def get_window_frame(self) -> tuple[int, int, int, int] | None:
        """Get the frontmost Kindle window's screen frame (x, y, w, h).

        Retrieval failures (osascript error, no window, unparsable output)
        are treated as expected/recoverable conditions, not exceptions, so
        callers can fall back to the calibration region (see
        derive_park_point).

        Returns:
            (x, y, w, h) of the front window, or None if it could not be
            retrieved.
        """
        position_raw = self._query_front_window_property("position")
        size_raw = self._query_front_window_property("size")
        if position_raw is None or size_raw is None:
            return None
        return parse_window_frame(position_raw, size_raw)

    def _query_front_window_property(self, prop: str) -> str | None:
        """Query a single property (e.g. "title", "position", "size") of the
        front window via System Events.

        Shared osascript/System Events boundary for get_window_title and
        get_window_frame; failures (osascript error, no window, empty
        output) are folded into None rather than raised, since every caller
        already treats a missing property as recoverable.
        """
        script = (
            f'tell application "System Events" to tell process "{self.process_name}" '
            f"to get {prop} of front window"
        )
        try:
            result = subprocess.run(
                ["osascript", "-e", script],
                check=True,
                capture_output=True,
                text=True,
            )
        except (subprocess.CalledProcessError, OSError):
            return None

        raw = result.stdout
        if not raw or not raw.strip():
            return None
        return raw.strip()

    def park_cursor(self, region: ScreenRegion) -> None:
        """Move the mouse cursor clear of the reading area.

        Keeps the pointer from resting over the page (which can otherwise
        trigger unwanted Kindle UI, e.g. hover controls) between page turns,
        without affecting which window has key delivery focus.

        Args:
            region: Calibration screen region, used as the park-point
                fallback when the window frame cannot be determined (see
                derive_park_point).
        """
        window_frame = self.get_window_frame()
        x, y = derive_park_point(region, window_frame)
        post_mouse_move(x, y)

    def get_window_title(self) -> str | None:
        """Get the frontmost Kindle window's title, cleaned of the app suffix.

        Retrieval failures (osascript error, no window, empty title) are
        treated as expected/recoverable conditions, not exceptions, since
        callers are expected to fall back to a default title.

        Returns:
            The cleaned window title, or None if it could not be retrieved.
        """
        raw = self._query_front_window_property("title")
        if raw is None:
            return None
        return clean_window_title(raw)

    def turn_page(
        self,
        method: TurnMethod,
        direction: TurnDirection,
        mode: PageMode,
        click_point: tuple[int, int] | None,
    ) -> None:
        """Turn a page in the Kindle window via key press or click.

        Args:
            method: KEY (send an arrow key code via System Events) or
                CLICK (click a screen point via cliclick).
            direction: NEXT or PREV. Only used for KEY.
            mode: Page binding mode (HORIZONTAL or VERTICAL). Only used for
                KEY, since the physical key for a given direction flips
                depending on binding direction; CLICK always clicks the same
                configured screen point regardless of mode.
            click_point: Screen point (pt, global coordinates) to click.
                Required (non-None) when method is CLICK.

        Raises:
            ValueError: If method is CLICK and click_point is None.
            subprocess.CalledProcessError: If the external tool exits non-zero.
        """
        if method == TurnMethod.KEY:
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    "tell application \"System Events\" to key code "
                    f"{key_code_for(direction, mode)}",
                ],
                check=True,
            )
            return

        if click_point is None:
            raise ValueError("click_point is required when method is CLICK")

        x, y = click_point
        subprocess.run(["cliclick", f"c:{x},{y}"], check=True)
