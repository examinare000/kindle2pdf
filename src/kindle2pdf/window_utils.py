"""Pure window-title/geometry helpers shared by the mac and Windows window controllers.

Extracted from window_controller.py: clean_window_title and derive_park_point
have no dependency on AppleScript/osascript/AppKit, so they are shared as-is
by any WindowController implementation (mac's AppleScript-based one, and the
Windows ctypes-based one) that needs to clean a raw OS window title or
compute a cursor park point.
"""

from collections.abc import Sequence

from kindle2pdf.models import ScreenRegion


def clean_window_title(
    raw: str | None, suffixes: Sequence[str] = (" - Kindle",)
) -> str:
    """Strip the first matching trailing app-name suffix from a window title.

    Tries each suffix in `suffixes`, in order, and removes the first one the
    (stripped) title actually ends with; does not remove internal separators
    that are part of the book's actual title (e.g., subtitles). This is
    generalized (vs. a single hardcoded " - Kindle" suffix) so callers on
    different platforms can supply the suffix set their OS actually produces
    (e.g. Kindle for PC may title windows differently from Kindle for Mac)
    while the default preserves the original mac-only behavior unchanged.

    Args:
        raw: Raw window title as reported by the OS, or None/empty.
        suffixes: Candidate trailing suffixes to strip, tried in order; the
            first match wins. Defaults to the single mac suffix " - Kindle".

    Returns:
        The book title with the first matching suffix removed (if any) and
        surrounding whitespace stripped. Empty string if raw is None or
        empty/blank.
    """
    if not raw:
        return ""

    stripped = raw.strip()
    if not stripped:
        return ""

    # Only remove a suffix if the title actually ends with it, preserving
    # internal separators that are part of the book title.
    for suffix in suffixes:
        if stripped.endswith(suffix):
            return stripped[: -len(suffix)].strip()

    return stripped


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
