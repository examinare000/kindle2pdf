"""Tests for window_controller: Kindle activation, title retrieval, page turning.

This module wraps macOS OS-level boundaries (osascript / cliclick) that are
not exercised here (no real AppleScript or click is issued). Instead:
- `key_code_for` and `clean_window_title` are pure functions tested directly.
- `WindowController` methods have `subprocess.run` monkeypatched to verify
  the command built and how failures/None-results are handled, without
  touching the OS boundary.
"""

import subprocess

import pytest

from kindle2pdf.models import PageMode, ScreenRegion, TurnDirection, TurnMethod
from kindle2pdf.window_controller import (
    WindowController,
    clean_window_title,
    derive_park_point,
    key_code_for,
    parse_window_frame,
)


class TestKeyCodeFor:
    """Tests for key_code_for pure function.

    Physical key codes depend on both direction AND binding mode: in a
    right-bound (vertical Japanese) book, "next page" moves the reading
    position rightward, which is the LEFT arrow on screen -- the opposite
    of a left-bound (horizontal) book. Verified against the real Kindle app.
    """

    def test_horizontal_next_returns_right_arrow_code(self):
        """HORIZONTAL + NEXT maps to key code 124 (right arrow)."""
        assert key_code_for(TurnDirection.NEXT, PageMode.HORIZONTAL) == 124

    def test_horizontal_prev_returns_left_arrow_code(self):
        """HORIZONTAL + PREV maps to key code 123 (left arrow)."""
        assert key_code_for(TurnDirection.PREV, PageMode.HORIZONTAL) == 123

    def test_vertical_next_returns_left_arrow_code(self):
        """VERTICAL (right-bound) + NEXT maps to key code 123 (left arrow)."""
        assert key_code_for(TurnDirection.NEXT, PageMode.VERTICAL) == 123

    def test_vertical_prev_returns_right_arrow_code(self):
        """VERTICAL (right-bound) + PREV maps to key code 124 (right arrow)."""
        assert key_code_for(TurnDirection.PREV, PageMode.VERTICAL) == 124


class TestCleanWindowTitle:
    """Tests for clean_window_title pure function."""

    def test_strips_kindle_suffix(self):
        """A trailing ' - Kindle' suffix (with surrounding whitespace) is removed."""
        assert clean_window_title("吾輩は猫である - Kindle") == "吾輩は猫である"

    def test_strips_extra_whitespace(self):
        """Leading/trailing whitespace around the title is stripped."""
        assert clean_window_title("  吾輩は猫である - Kindle  ") == "吾輩は猫である"

    def test_title_without_suffix_is_unchanged(self):
        """A title with no app-name suffix is returned as-is (stripped)."""
        assert clean_window_title("吾輩は猫である") == "吾輩は猫である"

    def test_empty_string_returns_empty(self):
        """An empty string input returns an empty string."""
        assert clean_window_title("") == ""

    def test_none_returns_empty(self):
        """A None-equivalent input returns an empty string rather than raising."""
        assert clean_window_title(None) == ""

    def test_preserves_internal_separator_when_no_kindle_suffix(self):
        """A title with internal ' - ' but no Kindle suffix preserves all separators."""
        assert (
            clean_window_title("データ指向アプリケーション - 設計")
            == "データ指向アプリケーション - 設計"
        )

    def test_removes_only_trailing_kindle_suffix(self):
        """Only the trailing ' - Kindle' is removed; internal ' - ' separators are preserved."""
        assert (
            clean_window_title("吾輩は猫である - 上巻 - Kindle")
            == "吾輩は猫である - 上巻"
        )


class TestParseWindowFrame:
    """Tests for parse_window_frame pure function.

    Parses the osascript output strings from `get position of front window`
    and `get size of front window` (each formatted like "140, 100") into a
    single (x, y, w, h) tuple.
    """

    def test_parses_position_and_size_into_frame_tuple(self):
        """A valid position/size pair combines into (x, y, w, h)."""
        assert parse_window_frame("140, 100", "1205, 750") == (140, 100, 1205, 750)

    def test_parses_a_different_position_and_size_pair(self):
        """A second valid pair is parsed correctly (not a fluke of the first)."""
        assert parse_window_frame("0, 0", "800, 600") == (0, 0, 800, 600)

    def test_empty_position_returns_none(self):
        """An empty position string cannot be parsed, so returns None."""
        assert parse_window_frame("", "1205, 750") is None

    def test_empty_size_returns_none(self):
        """An empty size string cannot be parsed, so returns None."""
        assert parse_window_frame("140, 100", "") is None

    def test_garbage_input_returns_none(self):
        """Non-numeric garbage input cannot be parsed, so returns None."""
        assert parse_window_frame("not, a number", "also, garbage") is None


class TestDeriveParkPoint:
    """Tests for derive_park_point pure function.

    The cursor is parked at the window's (or, absent a window frame, the
    calibration region's) top-right outside corner, verified on the real
    Kindle app to keep the pointer clear of the reading area without losing
    key delivery focus.
    """

    def test_derives_from_window_frame_when_present(self):
        """With a window frame, parks outside its top-right corner."""
        region = ScreenRegion(x=100, y=100, width=800, height=600)
        window_frame = (140, 100, 1205, 750)

        assert derive_park_point(region, window_frame) == (140 + 1205 + 60, 100 - 60)

    def test_derives_from_region_when_window_frame_is_none(self):
        """Without a window frame, falls back to the calibration region."""
        region = ScreenRegion(x=100, y=100, width=800, height=600)

        assert derive_park_point(region, None) == (100 + 800 + 60, 100 - 60)

    def test_allows_negative_park_point_without_clamping(self):
        """A window/region flush with the screen top yields a negative y;
        derive_park_point does not clamp it (the OS clamps on mouse-move)."""
        region = ScreenRegion(x=0, y=0, width=800, height=600)
        window_frame = (0, 0, 800, 600)

        assert derive_park_point(region, window_frame) == (0 + 800 + 60, 0 - 60)


class TestWindowControllerActivate:
    """Tests for WindowController.activate using a mocked subprocess.run."""

    def test_activate_invokes_osascript_with_first_candidate_app_name(
        self, monkeypatch
    ):
        """activate() tries the first app_names candidate ("Amazon Kindle" by default)."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.activate()

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command == [
            "osascript",
            "-e",
            'tell application "Amazon Kindle" to activate',
        ]

    def test_activate_falls_back_to_second_candidate_on_failure(self, monkeypatch):
        """When the first candidate fails, activate() retries with the next candidate."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            if command == [
                "osascript",
                "-e",
                'tell application "Amazon Kindle" to activate',
            ]:
                raise subprocess.CalledProcessError(returncode=1, cmd=command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.activate()

        assert calls == [
            ["osascript", "-e", 'tell application "Amazon Kindle" to activate'],
            ["osascript", "-e", 'tell application "Kindle" to activate'],
        ]

    def test_activate_raises_when_all_candidates_fail(self, monkeypatch):
        """When every app_names candidate fails, the last CalledProcessError is raised."""
        calls = []

        def _failing_run(command, check=False):
            calls.append(command)
            raise subprocess.CalledProcessError(returncode=1, cmd=command)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _failing_run
        )
        controller = WindowController()

        with pytest.raises(subprocess.CalledProcessError):
            controller.activate()

        assert len(calls) == 2

    def test_activate_uses_configured_app_names(self, monkeypatch):
        """activate() reflects a custom app_names tuple in the AppleScript."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController(app_names=("MyKindleApp",))

        controller.activate()

        assert calls == [
            ["osascript", "-e", 'tell application "MyKindleApp" to activate']
        ]

    def test_activate_raises_when_app_names_is_empty(self, monkeypatch):
        """activate() raises ValueError when app_names is empty, without calling subprocess."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController(app_names=())

        with pytest.raises(ValueError, match="app_names must not be empty"):
            controller.activate()

        assert calls == []


class TestWindowControllerIsFrontmost:
    """Tests for WindowController.is_frontmost using a mocked frontmost_app_name.

    Backed by AppKit's NSWorkspace instead of the much slower (627-796ms,
    measured against the real Kindle app) `System Events... whose
    frontmost is true` osascript query.
    """

    def test_returns_true_when_frontmost_matches_process_name(self, monkeypatch):
        """The configured process_name matching frontmost_app_name() is frontmost."""
        monkeypatch.setattr(
            "kindle2pdf.window_controller.frontmost_app_name", lambda: "Kindle"
        )
        controller = WindowController()

        assert controller.is_frontmost() is True

    def test_returns_false_when_frontmost_does_not_match(self, monkeypatch):
        """A different frontmost app name means Kindle is not frontmost."""
        monkeypatch.setattr(
            "kindle2pdf.window_controller.frontmost_app_name", lambda: "Finder"
        )
        controller = WindowController()

        assert controller.is_frontmost() is False

    def test_returns_false_when_frontmost_app_name_is_none(self, monkeypatch):
        """An undetectable frontmost app (None) is treated as not frontmost."""
        monkeypatch.setattr(
            "kindle2pdf.window_controller.frontmost_app_name", lambda: None
        )
        controller = WindowController()

        assert controller.is_frontmost() is False


class TestWindowControllerEnsureFrontmost:
    """Tests for WindowController.ensure_frontmost.

    Verified against the real Kindle app: an activate() call reliably
    restores key delivery after focus loss, so no `set frontmost`
    AppleScript fallback is needed -- just retry activate() a bounded
    number of times, polling is_frontmost() in between.
    """

    def _make_controller(self, monkeypatch, frontmost_sequence):
        """Build a controller whose is_frontmost() results are scripted,
        with activate() and sleep() calls recorded for assertions."""
        activate_calls = []
        sleep_calls = []
        results = iter(frontmost_sequence)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.frontmost_app_name",
            lambda: "Kindle" if next(results) else "SomeOtherApp",
        )
        controller = WindowController(sleep=sleep_calls.append)
        monkeypatch.setattr(controller, "activate", lambda: activate_calls.append(1))

        return controller, activate_calls, sleep_calls

    def test_already_frontmost_returns_true_without_activating(self, monkeypatch):
        """When already frontmost, returns True immediately -- no activate/sleep."""
        controller, activate_calls, sleep_calls = self._make_controller(
            monkeypatch, [True]
        )

        assert controller.ensure_frontmost() is True
        assert activate_calls == []
        assert sleep_calls == []

    def test_recovers_after_one_activate(self, monkeypatch):
        """Not frontmost initially, but recovers after a single activate() + sleep."""
        controller, activate_calls, sleep_calls = self._make_controller(
            monkeypatch, [False, True]
        )

        assert controller.ensure_frontmost() is True
        assert activate_calls == [1]
        assert sleep_calls == [0.5]

    def test_returns_false_after_exhausting_all_retries(self, monkeypatch):
        """Still not frontmost after 3 attempts: gives up and returns False."""
        controller, activate_calls, sleep_calls = self._make_controller(
            monkeypatch, [False, False, False]
        )

        assert controller.ensure_frontmost() is False
        assert activate_calls == [1, 1, 1]
        assert sleep_calls == [0.5, 0.5, 0.5]


class TestWindowControllerGetWindowTitle:
    """Tests for WindowController.get_window_title using a mocked subprocess.run."""

    def test_returns_cleaned_title_on_success(self, monkeypatch):
        """A successful osascript call returns the raw title cleaned via clean_window_title."""

        def _fake_run(command, check=False, capture_output=False, text=False):
            return subprocess.CompletedProcess(
                command, 0, stdout="吾輩は猫である - Kindle\n"
            )

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController()

        title = controller.get_window_title()

        assert title == "吾輩は猫である"

    def test_returns_none_when_osascript_fails(self, monkeypatch):
        """A non-zero osascript exit is treated as failure and returns None, not an exception."""

        def _failing_run(command, check=False, capture_output=False, text=False):
            raise subprocess.CalledProcessError(returncode=1, cmd=command)

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _failing_run)
        controller = WindowController()

        assert controller.get_window_title() is None

    def test_returns_none_when_output_is_empty(self, monkeypatch):
        """An empty stdout (e.g. no window found) returns None rather than an empty string."""

        def _fake_run(command, check=False, capture_output=False, text=False):
            return subprocess.CompletedProcess(command, 0, stdout="")

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController()

        assert controller.get_window_title() is None

    def test_script_targets_default_process_name(self, monkeypatch):
        """The AppleScript queries process "Kindle" (the process name) by default,
        independent of the activation app_names."""
        calls = []

        def _fake_run(command, check=False, capture_output=False, text=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="Title - Kindle\n")

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController()

        controller.get_window_title()

        assert len(calls) == 1
        script = calls[0][2]
        assert 'process "Kindle"' in script

    def test_script_targets_configured_process_name(self, monkeypatch):
        """A custom process_name is reflected in the AppleScript's `tell process` clause."""
        calls = []

        def _fake_run(command, check=False, capture_output=False, text=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, stdout="Title\n")

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController(process_name="MyProcess")

        controller.get_window_title()

        assert len(calls) == 1
        script = calls[0][2]
        assert 'process "MyProcess"' in script


class TestWindowControllerGetWindowFrame:
    """Tests for WindowController.get_window_frame using a mocked subprocess.run."""

    def test_returns_parsed_frame_on_success(self, monkeypatch):
        """position/size queries that both succeed parse into a frame tuple."""

        def _fake_run(command, check=False, capture_output=False, text=False):
            script = command[2]
            if "position of front window" in script:
                return subprocess.CompletedProcess(command, 0, stdout="140, 100\n")
            if "size of front window" in script:
                return subprocess.CompletedProcess(command, 0, stdout="1205, 750\n")
            raise AssertionError(f"unexpected script: {script}")

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController()

        assert controller.get_window_frame() == (140, 100, 1205, 750)

    def test_returns_none_when_osascript_fails(self, monkeypatch):
        """A non-zero osascript exit is treated as failure and returns None."""

        def _failing_run(command, check=False, capture_output=False, text=False):
            raise subprocess.CalledProcessError(returncode=1, cmd=command)

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _failing_run)
        controller = WindowController()

        assert controller.get_window_frame() is None

    def test_returns_none_when_output_is_unparsable(self, monkeypatch):
        """Output that parse_window_frame cannot parse returns None, not a raise."""

        def _fake_run(command, check=False, capture_output=False, text=False):
            return subprocess.CompletedProcess(command, 0, stdout="garbage\n")

        monkeypatch.setattr("kindle2pdf.window_controller.subprocess.run", _fake_run)
        controller = WindowController()

        assert controller.get_window_frame() is None


class TestWindowControllerParkCursor:
    """Tests for WindowController.park_cursor.

    Verified against the real Kindle app: a CGEventPost-synthesized
    mouse-moved event (post_mouse_move) actually moves the cursor, unlike
    the System Events approach used elsewhere in this module.
    """

    def test_parks_cursor_at_point_derived_from_window_frame(self, monkeypatch):
        """The park point derived from get_window_frame() is passed to post_mouse_move."""
        calls = []
        monkeypatch.setattr(
            "kindle2pdf.window_controller.WindowController.get_window_frame",
            lambda self: (140, 100, 1205, 750),
        )
        monkeypatch.setattr(
            "kindle2pdf.window_controller.post_mouse_move",
            lambda x, y: calls.append((x, y)),
        )
        controller = WindowController()
        region = ScreenRegion(x=100, y=100, width=800, height=600)

        controller.park_cursor(region)

        assert calls == [(140 + 1205 + 60, 100 - 60)]

    def test_falls_back_to_region_when_window_frame_unavailable(self, monkeypatch):
        """When get_window_frame() returns None, derives the park point from region."""
        calls = []
        monkeypatch.setattr(
            "kindle2pdf.window_controller.WindowController.get_window_frame",
            lambda self: None,
        )
        monkeypatch.setattr(
            "kindle2pdf.window_controller.post_mouse_move",
            lambda x, y: calls.append((x, y)),
        )
        controller = WindowController()
        region = ScreenRegion(x=100, y=100, width=800, height=600)

        controller.park_cursor(region)

        assert calls == [(100 + 800 + 60, 100 - 60)]


class TestWindowControllerTurnPageKey:
    """Tests for WindowController.turn_page with TurnMethod.KEY."""

    def test_horizontal_next_sends_right_arrow_key_code(self, monkeypatch):
        """KEY + HORIZONTAL + NEXT sends key code 124 via System Events."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.NEXT, PageMode.HORIZONTAL, None)

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 124',
        ]

    def test_horizontal_prev_sends_left_arrow_key_code(self, monkeypatch):
        """KEY + HORIZONTAL + PREV sends key code 123 via System Events."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.PREV, PageMode.HORIZONTAL, None)

        assert calls[0] == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 123',
        ]

    def test_vertical_next_sends_left_arrow_key_code(self, monkeypatch):
        """KEY + VERTICAL (right-bound) + NEXT sends key code 123, the
        opposite physical key from HORIZONTAL NEXT (verified on real Kindle)."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.NEXT, PageMode.VERTICAL, None)

        assert calls[0] == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 123',
        ]

    def test_vertical_prev_sends_right_arrow_key_code(self, monkeypatch):
        """KEY + VERTICAL (right-bound) + PREV sends key code 124."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.PREV, PageMode.VERTICAL, None)

        assert calls[0] == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 124',
        ]


class TestWindowControllerTurnPageClick:
    """Tests for WindowController.turn_page with TurnMethod.CLICK."""

    def test_click_invokes_cliclick_with_point(self, monkeypatch):
        """CLICK sends the click_point to cliclick as 'c:x,y'."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(
            TurnMethod.CLICK, TurnDirection.NEXT, PageMode.HORIZONTAL, (400, 600)
        )

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command == ["cliclick", "c:400,600"]

    def test_click_vertical_mode_still_invokes_cliclick_with_point(self, monkeypatch):
        """CLICK is mode-independent: VERTICAL still just clicks click_point."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(
            TurnMethod.CLICK, TurnDirection.NEXT, PageMode.VERTICAL, (400, 600)
        )

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command == ["cliclick", "c:400,600"]

    def test_click_without_point_raises_value_error(self, monkeypatch):
        """CLICK with click_point=None raises ValueError before invoking subprocess."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        with pytest.raises(ValueError):
            controller.turn_page(
                TurnMethod.CLICK, TurnDirection.NEXT, PageMode.HORIZONTAL, None
            )

        assert calls == []
