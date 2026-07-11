"""Tests for window_controller_win: Kindle activation, title, page turning on Windows.

Mirrors tests/test_window_controller.py's structure (the macOS equivalent):
- `key_codes_for` and `matches_kindle_process` are pure functions tested by
  value, with no ctypes/Win32 calls involved.
- `WindowsWindowController` methods have every glue function (enumerate_top_
  level_windows, get_process_image_path, bring_to_foreground,
  get_foreground_window_pid, get_extended_frame, get_window_text,
  set_cursor_pos, send_key, send_click, is_window_valid) monkeypatched, so no
  real Win32 API call (no real focus-stealing, mouse move, or key press)
  ever happens while running this suite -- important since this suite runs
  on a real, currently-in-use Windows desktop.
"""

import pytest

from kindle2pdf.models import PageMode, ScreenRegion, TurnDirection, TurnMethod
from kindle2pdf.window_controller_win import (
    WindowsWindowController,
    key_codes_for,
    matches_kindle_process,
)


class TestKeyCodesFor:
    """Tests for key_codes_for pure function: (vk, scan) per direction/mode.

    Physical key codes depend on both direction AND binding mode, mirroring
    mac's key_code_for: in a right-bound (vertical Japanese) book, "next
    page" moves the reading position rightward, which is the LEFT arrow on
    screen -- the opposite of a left-bound (horizontal) book. This mapping
    is carried over from the mac implementation by analogy and is a target
    for real-hardware verification (実機検証対象): Kindle for PC's arrow-key
    handling for vertical books has not yet been confirmed against a real
    right-bound book.
    """

    def test_horizontal_next_returns_right_arrow(self):
        assert key_codes_for(TurnDirection.NEXT, PageMode.HORIZONTAL) == (0x27, 0x4D)

    def test_horizontal_prev_returns_left_arrow(self):
        assert key_codes_for(TurnDirection.PREV, PageMode.HORIZONTAL) == (0x25, 0x4B)

    def test_vertical_next_returns_left_arrow(self):
        """VERTICAL (right-bound) + NEXT maps to the LEFT arrow, the flip of HORIZONTAL NEXT."""
        assert key_codes_for(TurnDirection.NEXT, PageMode.VERTICAL) == (0x25, 0x4B)

    def test_vertical_prev_returns_right_arrow(self):
        assert key_codes_for(TurnDirection.PREV, PageMode.VERTICAL) == (0x27, 0x4D)

    @pytest.mark.parametrize(
        ("direction", "mode", "mac_is_right_arrow"),
        [
            # Values mirror window_controller.py's mac _KEY_CODES table
            # (124=right arrow, 123=left arrow) -- window_controller.py
            # cannot be imported on this Windows machine (it top-level
            # imports AppKit), so the mac table is reproduced here by value
            # rather than imported, to assert the two OS-native key tables
            # encode the same logical binding-direction story.
            (TurnDirection.NEXT, PageMode.HORIZONTAL, True),  # mac: 124 (right)
            (TurnDirection.PREV, PageMode.HORIZONTAL, False),  # mac: 123 (left)
            (TurnDirection.NEXT, PageMode.VERTICAL, False),  # mac: 123 (left)
            (TurnDirection.PREV, PageMode.VERTICAL, True),  # mac: 124 (right)
        ],
    )
    def test_parity_with_mac_key_code_for(self, direction, mode, mac_is_right_arrow):
        """The Windows (vk, scan) choice of "left" vs "right" arrow must agree
        with mac's key_code_for for the same (direction, mode) pair -- both
        implementations encode the same logical binding-direction table,
        just in different OS-native key representations."""
        win_vk, _win_scan = key_codes_for(direction, mode)

        win_is_right_arrow = win_vk == 0x27

        assert mac_is_right_arrow == win_is_right_arrow


class TestMatchesKindleProcess:
    """Tests for matches_kindle_process pure function."""

    def test_matches_exact_basename_case_insensitive(self):
        assert matches_kindle_process(
            r"C:\Program Files (x86)\Amazon\Kindle\Kindle.exe", ("kindle.exe",)
        )

    def test_matches_uppercase_exe_name_configured(self):
        assert matches_kindle_process(
            r"C:\Program Files (x86)\Amazon\Kindle\kindle.exe", ("KINDLE.EXE",)
        )

    def test_ignores_directory_components(self):
        """Only the basename is compared; the directory path is irrelevant."""
        assert matches_kindle_process(
            r"C:\Some\Other\Kindle.exe\kindle.exe", ("kindle.exe",)
        )

    def test_non_matching_exe_returns_false(self):
        assert not matches_kindle_process(
            r"C:\Windows\explorer.exe", ("kindle.exe",)
        )

    def test_none_image_path_returns_false(self):
        """image_path is None when the process's image path could not be
        queried (e.g. access denied, or the process has already exited)."""
        assert not matches_kindle_process(None, ("kindle.exe",))

    def test_empty_image_path_returns_false(self):
        assert not matches_kindle_process("", ("kindle.exe",))

    def test_matches_any_of_multiple_exe_names(self):
        assert matches_kindle_process(r"C:\Apps\OtherKindle.exe", ("kindle.exe", "otherkindle.exe"))


def _make_controller(monkeypatch, *, windows, image_paths=None):
    """Build a WindowsWindowController with enumerate_top_level_windows and
    get_process_image_path monkeypatched to a scripted window list.

    Args:
        windows: list of (hwnd, pid) tuples returned by
            enumerate_top_level_windows().
        image_paths: dict of {pid: image_path} used by get_process_image_path.
    """
    import kindle2pdf.window_controller_win as wcw

    image_paths = image_paths or {}
    monkeypatch.setattr(wcw, "enumerate_top_level_windows", lambda: windows)
    monkeypatch.setattr(
        wcw, "get_process_image_path", lambda pid: image_paths.get(pid)
    )
    return WindowsWindowController()


class TestWindowsWindowControllerActivate:
    """Tests for WindowsWindowController.activate, with window resolution and
    bring_to_foreground monkeypatched."""

    def test_activate_finds_and_brings_kindle_window_to_foreground(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100), (222, 200)],
            image_paths={100: r"C:\Windows\explorer.exe", 200: r"C:\Amazon\Kindle\kindle.exe"},
        )
        calls = []
        monkeypatch.setattr(wcw, "bring_to_foreground", lambda hwnd: calls.append(hwnd))

        controller.activate()

        assert calls == [222]

    def test_activate_raises_when_no_window_found(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Windows\explorer.exe"},
        )
        calls = []
        monkeypatch.setattr(wcw, "bring_to_foreground", lambda hwnd: calls.append(hwnd))

        with pytest.raises(RuntimeError):
            controller.activate()

        assert calls == []

    def test_activate_uses_configured_exe_names(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        image_paths = {100: r"C:\Apps\MyKindleFork.exe"}
        monkeypatch.setattr(
            wcw, "enumerate_top_level_windows", lambda: [(111, 100)]
        )
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: image_paths.get(pid)
        )
        calls = []
        monkeypatch.setattr(wcw, "bring_to_foreground", lambda hwnd: calls.append(hwnd))
        controller = WindowsWindowController(exe_names=("mykindlefork.exe",))

        controller.activate()

        assert calls == [111]


class TestWindowsWindowControllerIsFrontmost:
    """Tests for WindowsWindowController.is_frontmost, using a monkeypatched
    get_foreground_window_pid."""

    def test_returns_true_when_foreground_pid_matches_resolved_kindle_pid(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 100)

        assert controller.is_frontmost() is True

    def test_returns_false_when_foreground_pid_does_not_match(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 999)

        assert controller.is_frontmost() is False

    def test_returns_false_when_kindle_window_is_unresolvable(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 100)

        assert controller.is_frontmost() is False


class TestWindowsWindowControllerEnsureFrontmost:
    """Tests for WindowsWindowController.ensure_frontmost: same 3-attempt/
    0.5s retry loop as mac's WindowController.ensure_frontmost."""

    def _make_controller_with_scripted_frontmost(self, monkeypatch, frontmost_sequence):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        sleep_calls = []
        controller._sleep = sleep_calls.append

        activate_calls = []
        monkeypatch.setattr(controller, "activate", lambda: activate_calls.append(1))

        results = iter(frontmost_sequence)
        monkeypatch.setattr(
            wcw, "get_foreground_window_pid", lambda: 100 if next(results) else 999
        )

        return controller, activate_calls, sleep_calls

    def test_already_frontmost_returns_true_without_activating(self, monkeypatch):
        controller, activate_calls, sleep_calls = self._make_controller_with_scripted_frontmost(
            monkeypatch, [True]
        )

        assert controller.ensure_frontmost() is True
        assert activate_calls == []
        assert sleep_calls == []

    def test_recovers_after_one_activate(self, monkeypatch):
        controller, activate_calls, sleep_calls = self._make_controller_with_scripted_frontmost(
            monkeypatch, [False, True]
        )

        assert controller.ensure_frontmost() is True
        assert activate_calls == [1]
        assert sleep_calls == [0.5]

    def test_returns_false_after_exhausting_all_retries(self, monkeypatch):
        controller, activate_calls, sleep_calls = self._make_controller_with_scripted_frontmost(
            monkeypatch, [False, False, False]
        )

        assert controller.ensure_frontmost() is False
        assert activate_calls == [1, 1, 1]
        assert sleep_calls == [0.5, 0.5, 0.5]


class TestWindowsWindowControllerGetWindowFrame:
    """Tests for WindowsWindowController.get_window_frame."""

    def test_returns_frame_from_get_extended_frame(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (10, 20, 800, 600))

        assert controller.get_window_frame() == (10, 20, 800, 600)

    def test_returns_none_when_window_unresolvable(self, monkeypatch):
        controller = _make_controller(monkeypatch, windows=[], image_paths={})

        assert controller.get_window_frame() is None

    def test_returns_none_when_get_extended_frame_fails(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: None)

        assert controller.get_window_frame() is None


class TestWindowsWindowControllerGetWindowTitle:
    """Tests for WindowsWindowController.get_window_title: cleaned via
    window_utils.clean_window_title with the configured title_suffixes."""

    def test_returns_cleaned_title_using_default_suffixes(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_window_text", lambda hwnd: "吾輩は猫である - Kindle for PC")

        assert controller.get_window_title() == "吾輩は猫である"

    def test_returns_none_when_window_unresolvable(self, monkeypatch):
        controller = _make_controller(monkeypatch, windows=[], image_paths={})

        assert controller.get_window_title() is None

    def test_returns_none_when_get_window_text_fails(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_window_text", lambda hwnd: None)

        assert controller.get_window_title() is None


class TestWindowsWindowControllerParkCursor:
    """Tests for WindowsWindowController.park_cursor."""

    def test_parks_cursor_at_point_derived_from_window_frame(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (140, 100, 1205, 750))
        calls = []
        monkeypatch.setattr(wcw, "set_cursor_pos", lambda x, y: calls.append((x, y)))
        region = ScreenRegion(x=100, y=100, width=800, height=600)

        controller.park_cursor(region)

        assert calls == [(140 + 1205 + 60, 100 - 60)]

    def test_falls_back_to_region_when_window_frame_unavailable(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        calls = []
        monkeypatch.setattr(wcw, "set_cursor_pos", lambda x, y: calls.append((x, y)))
        region = ScreenRegion(x=100, y=100, width=800, height=600)

        controller.park_cursor(region)

        assert calls == [(100 + 800 + 60, 100 - 60)]


class TestWindowsWindowControllerTurnPageKey:
    """Tests for WindowsWindowController.turn_page with TurnMethod.KEY."""

    def test_horizontal_next_sends_right_arrow_key_codes(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        calls = []
        monkeypatch.setattr(wcw, "send_key", lambda vk, scan: calls.append((vk, scan)))

        controller.turn_page(TurnMethod.KEY, TurnDirection.NEXT, PageMode.HORIZONTAL, None)

        assert calls == [(0x27, 0x4D)]

    def test_vertical_next_sends_left_arrow_key_codes(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        calls = []
        monkeypatch.setattr(wcw, "send_key", lambda vk, scan: calls.append((vk, scan)))

        controller.turn_page(TurnMethod.KEY, TurnDirection.NEXT, PageMode.VERTICAL, None)

        assert calls == [(0x25, 0x4B)]


class TestWindowsWindowControllerTurnPageClick:
    """Tests for WindowsWindowController.turn_page with TurnMethod.CLICK."""

    def test_click_invokes_send_click_with_point(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        calls = []
        monkeypatch.setattr(wcw, "send_click", lambda x, y: calls.append((x, y)))

        controller.turn_page(
            TurnMethod.CLICK, TurnDirection.NEXT, PageMode.HORIZONTAL, (400, 600)
        )

        assert calls == [(400, 600)]

    def test_click_without_point_raises_value_error(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(monkeypatch, windows=[], image_paths={})
        calls = []
        monkeypatch.setattr(wcw, "send_click", lambda x, y: calls.append((x, y)))

        with pytest.raises(ValueError):
            controller.turn_page(
                TurnMethod.CLICK, TurnDirection.NEXT, PageMode.HORIZONTAL, None
            )

        assert calls == []
