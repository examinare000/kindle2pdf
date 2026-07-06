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

from kindle2pdf.models import TurnDirection, TurnMethod
from kindle2pdf.window_controller import (
    WindowController,
    clean_window_title,
    key_code_for,
)


class TestKeyCodeFor:
    """Tests for key_code_for pure function."""

    def test_next_returns_right_arrow_code(self):
        """NEXT maps to key code 124 (right arrow)."""
        assert key_code_for(TurnDirection.NEXT) == 124

    def test_prev_returns_left_arrow_code(self):
        """PREV maps to key code 123 (left arrow)."""
        assert key_code_for(TurnDirection.PREV) == 123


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


class TestWindowControllerTurnPageKey:
    """Tests for WindowController.turn_page with TurnMethod.KEY."""

    def test_next_sends_right_arrow_key_code(self, monkeypatch):
        """KEY + NEXT sends key code 124 via System Events."""
        calls = []

        def _recording_run(command, check=False):
            calls.append((command, check))
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.NEXT, None)

        assert len(calls) == 1
        command, check = calls[0]
        assert check is True
        assert command == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 124',
        ]

    def test_prev_sends_left_arrow_key_code(self, monkeypatch):
        """KEY + PREV sends key code 123 via System Events."""
        calls = []

        def _recording_run(command, check=False):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)

        monkeypatch.setattr(
            "kindle2pdf.window_controller.subprocess.run", _recording_run
        )
        controller = WindowController()

        controller.turn_page(TurnMethod.KEY, TurnDirection.PREV, None)

        assert calls[0] == [
            "osascript",
            "-e",
            'tell application "System Events" to key code 123',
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

        controller.turn_page(TurnMethod.CLICK, TurnDirection.NEXT, (400, 600))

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
            controller.turn_page(TurnMethod.CLICK, TurnDirection.NEXT, None)

        assert calls == []
