"""Kindle window control via AppleScript (osascript) and cliclick.

Wraps OS-level boundaries: application activation, frontmost window title
retrieval, and page turning (key press or click) are all delegated to
external tools invoked via subprocess. Command/keycode construction and
title cleanup are pure functions so they can be unit tested without
touching the OS boundary; the WindowController methods are the thin,
untested-in-isolation glue around subprocess.run.
"""

import subprocess

from kindle2pdf.models import TurnDirection, TurnMethod

_KEY_CODES = {
    TurnDirection.NEXT: 124,  # right arrow
    TurnDirection.PREV: 123,  # left arrow
}


def key_code_for(direction: TurnDirection) -> int:
    """Map a page turn direction to its macOS virtual key code.

    Args:
        direction: NEXT or PREV.

    Returns:
        124 (right arrow) for NEXT, 123 (left arrow) for PREV.
    """
    return _KEY_CODES[direction]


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


class WindowController:
    """Controls the Kindle app window: activation, title, and page turns."""

    def __init__(self, app_name: str = "Kindle") -> None:
        """Initialize WindowController.

        Args:
            app_name: Name of the application to control, as known to
                macOS (used in AppleScript `tell application` clauses).
        """
        self.app_name = app_name

    def activate(self) -> None:
        """Bring the Kindle application to the foreground.

        Raises:
            subprocess.CalledProcessError: If osascript exits non-zero.
        """
        subprocess.run(
            ["osascript", "-e", f'tell application "{self.app_name}" to activate'],
            check=True,
        )

    def get_window_title(self) -> str | None:
        """Get the frontmost Kindle window's title, cleaned of the app suffix.

        Retrieval failures (osascript error, no window, empty title) are
        treated as expected/recoverable conditions, not exceptions, since
        callers are expected to fall back to a default title.

        Returns:
            The cleaned window title, or None if it could not be retrieved.
        """
        script = (
            f'tell application "System Events" to tell process "{self.app_name}" '
            "to get title of front window"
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

        return clean_window_title(raw)

    def turn_page(
        self,
        method: TurnMethod,
        direction: TurnDirection,
        click_point: tuple[int, int] | None,
    ) -> None:
        """Turn a page in the Kindle window via key press or click.

        Args:
            method: KEY (send an arrow key code via System Events) or
                CLICK (click a screen point via cliclick).
            direction: NEXT or PREV. Only used for KEY.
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
                    f'tell application "System Events" to key code {key_code_for(direction)}',
                ],
                check=True,
            )
            return

        if click_point is None:
            raise ValueError("click_point is required when method is CLICK")

        x, y = click_point
        subprocess.run(["cliclick", f"c:{x},{y}"], check=True)
