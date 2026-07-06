"""Kindle window control via AppleScript (osascript) and cliclick.

Wraps OS-level boundaries: application activation, frontmost window title
retrieval, and page turning (key press or click) are all delegated to
external tools invoked via subprocess. Command/keycode construction and
title cleanup are pure functions so they can be unit tested without
touching the OS boundary; the WindowController methods are the thin,
untested-in-isolation glue around subprocess.run.
"""

import subprocess
from collections.abc import Sequence

from kindle2pdf.models import PageMode, TurnDirection, TurnMethod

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


class WindowController:
    """Controls the Kindle app window: activation, title, and page turns."""

    def __init__(
        self,
        app_names: Sequence[str] = ("Amazon Kindle", "Kindle"),
        process_name: str = "Kindle",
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
        """
        self.app_names = app_names
        self.process_name = process_name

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

    def get_window_title(self) -> str | None:
        """Get the frontmost Kindle window's title, cleaned of the app suffix.

        Retrieval failures (osascript error, no window, empty title) are
        treated as expected/recoverable conditions, not exceptions, since
        callers are expected to fall back to a default title.

        Returns:
            The cleaned window title, or None if it could not be retrieved.
        """
        script = (
            f'tell application "System Events" to tell process "{self.process_name}" '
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
