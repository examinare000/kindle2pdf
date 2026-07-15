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
    derive_scan_region,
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


class TestDeriveScanRegion:
    """Tests for derive_scan_region pure function: excludes the title-bar and
    footer bands (DIP, scaled by DPI) from a window's visible frame.

    Values mirror the real-hardware measurement (Microsoft Store "Amazon
    Kindle: Reading App" v1.0.18632, 2026-07-12, see module docstring/
    _TITLE_BAR_DIP/_FOOTER_DIP): 48 DIP top + 48 DIP bottom at 96 DPI.
    """

    def test_dpi_96_excludes_48px_top_and_bottom(self):
        region = derive_scan_region((100, 200, 800, 1000), dpi=96)

        assert region == ScreenRegion(x=100, y=248, width=800, height=904)

    def test_dpi_96_width_is_unchanged(self):
        region = derive_scan_region((10, 20, 500, 700), dpi=96)

        assert region.width == 500

    def test_dpi_144_scales_offsets_to_72px(self):
        """144 DPI (150% scaling) scales both bands proportionally: 48 * 144/96 = 72."""
        region = derive_scan_region((0, 0, 800, 1000), dpi=144)

        assert region == ScreenRegion(x=0, y=72, width=800, height=856)

    def test_height_at_or_below_excluded_bands_raises_value_error(self):
        """A frame no taller than the combined top+bottom exclusion (e.g. the
        window is too small, or the reader view is not yet shown) cannot
        yield a positive-height region."""
        with pytest.raises(ValueError):
            derive_scan_region((0, 0, 800, 96), dpi=96)

    def test_custom_top_bottom_dip_overrides_defaults(self):
        region = derive_scan_region((0, 0, 800, 1000), dpi=96, top_dip=10, bottom_dip=20)

        assert region == ScreenRegion(x=0, y=10, width=800, height=970)


def _make_controller(
    monkeypatch, *, windows, image_paths=None, is_valid=True, frames=None
):
    """Build a WindowsWindowController with enumerate_top_level_windows,
    get_process_image_path, is_window_valid, and get_extended_frame
    monkeypatched to scripted values.

    Args:
        windows: list of (hwnd, pid) tuples returned by
            enumerate_top_level_windows().
        image_paths: dict of {pid: image_path} used by get_process_image_path.
        is_valid: bool or (hwnd -> bool) callable used by is_window_valid.
            Defaults to always-True so a resolved hwnd stays cached across
            calls, matching the common case; tests exercising cache
            invalidation override this explicitly. Without this default,
            any test that resolves the Kindle window more than once (e.g.
            ensure_frontmost's retry loop, which now calls is_frontmost()
            -- and therefore _resolve_hwnd() -- on every attempt) would fall
            through to the real, unmocked is_window_valid on the second
            call, and `ctypes.windll` does not exist on non-Windows
            platforms.
        frames: dict of {hwnd: frame} or a (hwnd -> frame) callable, used by
            get_extended_frame -- consulted by _resolve_hwnd() itself now
            (largest-area selection among Kindle-owned matches), not just by
            get_window_frame()/get_scan_region(). Defaults to a fixed
            non-zero frame for every hwnd: callers with a single matching
            Kindle window (the overwhelming majority of these tests) don't
            need to care about frame size, since with only one candidate its
            area never affects the max()-selection outcome. Without this
            default, _resolve_hwnd would fall through to the real, unmocked
            get_extended_frame -- same hazard as is_valid's default above,
            just for a different glue function.
    """
    import kindle2pdf.window_controller_win as wcw

    image_paths = image_paths or {}
    is_valid_fn = is_valid if callable(is_valid) else (lambda hwnd: is_valid)
    if frames is None:

        def frames_fn(hwnd):
            return (0, 0, 800, 600)

    elif callable(frames):
        frames_fn = frames
    else:

        def frames_fn(hwnd):
            return frames.get(hwnd)
    monkeypatch.setattr(wcw, "enumerate_top_level_windows", lambda: windows)
    monkeypatch.setattr(
        wcw, "get_process_image_path", lambda pid: image_paths.get(pid)
    )
    monkeypatch.setattr(wcw, "is_window_valid", is_valid_fn)
    monkeypatch.setattr(wcw, "get_extended_frame", frames_fn)
    return WindowsWindowController()


class TestResolveHwndCaching:
    """Tests for _resolve_hwnd()'s cache-reuse vs re-enumeration branches,
    exercised through get_window_frame() (any public method that resolves
    the Kindle window goes through the same _resolve_hwnd() cache)."""

    def test_valid_cached_hwnd_is_reused_without_re_enumeration(self, monkeypatch):
        """Two consecutive calls with a still-valid cached hwnd must only
        enumerate windows once -- the whole point of caching the hwnd."""
        import kindle2pdf.window_controller_win as wcw

        enumerate_calls = []

        def _enumerate():
            enumerate_calls.append(1)
            return [(111, 100)]

        monkeypatch.setattr(wcw, "enumerate_top_level_windows", _enumerate)
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        monkeypatch.setattr(wcw, "is_window_valid", lambda hwnd: True)
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (0, 0, 100, 100))
        controller = WindowsWindowController()

        controller.get_window_frame()
        controller.get_window_frame()

        assert len(enumerate_calls) == 1

    def test_invalid_cached_hwnd_triggers_re_enumeration(self, monkeypatch):
        """When is_window_valid reports the cached hwnd as stale (e.g.
        Kindle was closed and relaunched with a new hwnd), the second call
        must re-enumerate rather than trust the cache."""
        import kindle2pdf.window_controller_win as wcw

        enumerate_calls = []
        windows_sequence = iter([[(111, 100)], [(222, 200)]])

        def _enumerate():
            enumerate_calls.append(1)
            return next(windows_sequence)

        monkeypatch.setattr(wcw, "enumerate_top_level_windows", _enumerate)
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        # The cached hwnd is never valid here, forcing re-enumeration on
        # every call where a cache exists (the first call has no cache yet,
        # so is_window_valid is not even consulted for it).
        monkeypatch.setattr(wcw, "is_window_valid", lambda hwnd: False)
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (hwnd, hwnd, 1, 1))
        controller = WindowsWindowController()

        controller.get_window_frame()
        controller.get_window_frame()

        assert len(enumerate_calls) == 2


class TestResolveHwndLargestArea:
    """Tests for _resolve_hwnd()'s largest-area selection among multiple
    Kindle-owned top-level windows.

    Real-hardware finding (2026-07-12): the Microsoft Store "Amazon Kindle:
    Reading App" process owns several top-level windows simultaneously -- the
    real reader window, a phantom with no title and a 0x0 frame, and
    transient "Tooltip" popups that appear on cursor hover. Live enumeration
    returned [(tooltip_hwnd, "Tooltip", 40x27), (main_hwnd, "Kindle",
    1441x1080), (phantom_hwnd, None, 0x0)] in that order, so first-match
    selection could return the tiny Tooltip window instead of the reader,
    which then makes derive_scan_region raise ValueError.
    """

    def test_picks_largest_frame_over_first_enumerated_match(self, monkeypatch):
        """Reproduces the live finding: enumeration order puts the Tooltip
        popup (40x27) before the actual reader window (1441x1080) and a 0x0
        phantom. Largest-area selection must return the reader hwnd, not
        whichever Kindle-owned window happened to enumerate first."""
        import kindle2pdf.window_controller_win as wcw

        windows = [(2035188, 100), (134036, 100), (199560, 100)]
        frames = {
            2035188: (10, 30, 40, 27),  # Tooltip popup
            134036: (-1, 13, 1441, 1080),  # real reader window
            199560: (0, 0, 0, 0),  # phantom
        }
        monkeypatch.setattr(wcw, "enumerate_top_level_windows", lambda: windows)
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: frames[hwnd])
        controller = WindowsWindowController()

        assert controller._resolve_hwnd() == 134036

    def test_falls_back_to_first_match_when_all_frames_are_zero_or_none(self, monkeypatch):
        """If get_extended_frame can't determine any matching window's frame
        (e.g. momentarily unavailable), selection must not regress to None --
        it must fall back to the first enumerated Kindle-owned match."""
        import kindle2pdf.window_controller_win as wcw

        windows = [(111, 100), (222, 100)]
        monkeypatch.setattr(wcw, "enumerate_top_level_windows", lambda: windows)
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: None)
        controller = WindowsWindowController()

        assert controller._resolve_hwnd() == 111

    def test_returns_none_when_no_kindle_owned_window_matches(self, monkeypatch):
        """Unchanged behavior: no Kindle-owned window among the enumerated
        windows still resolves to None."""
        import kindle2pdf.window_controller_win as wcw

        monkeypatch.setattr(wcw, "enumerate_top_level_windows", lambda: [(111, 100)])
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Windows\explorer.exe"
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (0, 0, 800, 600))
        controller = WindowsWindowController()

        assert controller._resolve_hwnd() is None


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

    def test_valid_cache_is_reused_without_re_enumeration(self, monkeypatch):
        """Happy path: the cached hwnd/pid stays valid across repeated
        is_frontmost() calls, so no re-enumeration happens (revalidation
        must stay cheap in the common case)."""
        import kindle2pdf.window_controller_win as wcw

        enumerate_calls = []

        def _enumerate():
            enumerate_calls.append(1)
            return [(111, 100)]

        monkeypatch.setattr(wcw, "enumerate_top_level_windows", _enumerate)
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        monkeypatch.setattr(wcw, "is_window_valid", lambda hwnd: True)
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 100)
        controller = WindowsWindowController()

        assert controller.is_frontmost() is True
        assert controller.is_frontmost() is True

        assert len(enumerate_calls) == 1

    def test_stale_cache_is_replaced_by_new_kindle_window(self, monkeypatch):
        """If Kindle is closed and relaunched (new hwnd/pid) while the
        orchestrator is passively polling is_frontmost() (which never calls
        activate(), by design), the stale cached pid must not be compared
        against forever -- the new window's pid must be detected once its
        hwnd is re-resolved."""
        import kindle2pdf.window_controller_win as wcw

        windows_sequence = iter([[(111, 100)], [(222, 200)]])
        monkeypatch.setattr(
            wcw, "enumerate_top_level_windows", lambda: next(windows_sequence)
        )
        monkeypatch.setattr(
            wcw, "get_process_image_path", lambda pid: r"C:\Amazon\Kindle\kindle.exe"
        )
        # hwnd=111 (resolved on the first call) is now stale; hwnd=222 (from
        # the re-enumeration) is valid.
        monkeypatch.setattr(wcw, "is_window_valid", lambda hwnd: hwnd == 222)
        controller = WindowsWindowController()

        # First call resolves hwnd=111/pid=100; it is not foreground.
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 999)
        assert controller.is_frontmost() is False

        # Second call: cached hwnd=111 is now invalid -> re-enumerate ->
        # resolves hwnd=222/pid=200, which is foreground.
        monkeypatch.setattr(wcw, "get_foreground_window_pid", lambda: 200)
        assert controller.is_frontmost() is True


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


class TestWindowsWindowControllerGetScanRegion:
    """Tests for WindowsWindowController.get_scan_region: composes
    get_extended_frame + get_window_dpi via derive_scan_region."""

    def test_returns_region_derived_from_frame_and_dpi(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: (10, 20, 800, 600))
        monkeypatch.setattr(wcw, "get_window_dpi", lambda hwnd: 96)

        assert controller.get_scan_region() == ScreenRegion(x=10, y=68, width=800, height=504)

    def test_returns_none_when_window_unresolvable(self, monkeypatch):
        controller = _make_controller(monkeypatch, windows=[], image_paths={})

        assert controller.get_scan_region() is None

    def test_returns_none_when_get_extended_frame_fails(self, monkeypatch):
        import kindle2pdf.window_controller_win as wcw

        controller = _make_controller(
            monkeypatch,
            windows=[(111, 100)],
            image_paths={100: r"C:\Amazon\Kindle\kindle.exe"},
        )
        monkeypatch.setattr(wcw, "get_extended_frame", lambda hwnd: None)

        assert controller.get_scan_region() is None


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


class TestEnsureWindowForegroundOrchestration:
    """Tests for _ensure_window_foreground pure orchestration function.

    The function coordinates the attach/detach logic for breaking Windows 11's
    foreground-lock restriction on SetForegroundWindow. Tests verify:
    - The finally-block guarantee: detach always happens if attach succeeded.
    - Thread ID comparison: attach is skipped if fg thread == current thread.
    - Graceful handling of missing foreground window.
    """

    def test_skips_attach_when_same_thread(self):
        """If foreground thread == current thread, no attach/detach needed."""
        from kindle2pdf.window_controller_win import _ensure_window_foreground

        calls = []

        def _restore(hwnd):
            calls.append(("restore", hwnd))

        def _get_fg():
            calls.append(("get_fg",))
            return 111

        def _get_fg_tid(hwnd):
            calls.append(("get_fg_tid", hwnd))
            return 42

        def _get_our_tid():
            calls.append(("get_our_tid",))
            return 42

        def _attach(our_tid, fg_tid, flag):
            calls.append(("attach", our_tid, fg_tid, flag))
            return True

        def _bring_to_top(hwnd):
            calls.append(("bring_to_top", hwnd))

        def _set_fg(hwnd):
            calls.append(("set_fg", hwnd))

        _ensure_window_foreground(
            222,
            restore_if_iconic=_restore,
            get_foreground_window=_get_fg,
            get_foreground_thread_id=_get_fg_tid,
            get_current_thread_id=_get_our_tid,
            attach_thread_input=_attach,
            bring_window_to_top=_bring_to_top,
            set_foreground_window=_set_fg,
        )

        # No attach/detach should occur
        assert ("attach", 42, 42, True) not in calls
        assert ("attach", 42, 42, False) not in calls
        # But bring_to_top and set_fg should
        assert ("bring_to_top", 222) in calls
        assert ("set_fg", 222) in calls

    def test_attaches_and_detaches_when_different_thread(self):
        """If foreground thread != current thread, attach then detach."""
        from kindle2pdf.window_controller_win import _ensure_window_foreground

        calls = []

        def _restore(hwnd):
            calls.append(("restore", hwnd))

        def _get_fg():
            calls.append(("get_fg",))
            return 111

        def _get_fg_tid(hwnd):
            calls.append(("get_fg_tid", hwnd))
            return 100

        def _get_our_tid():
            calls.append(("get_our_tid",))
            return 200

        def _attach(our_tid, fg_tid, flag):
            calls.append(("attach", our_tid, fg_tid, flag))
            return True

        def _bring_to_top(hwnd):
            calls.append(("bring_to_top", hwnd))

        def _set_fg(hwnd):
            calls.append(("set_fg", hwnd))

        _ensure_window_foreground(
            222,
            restore_if_iconic=_restore,
            get_foreground_window=_get_fg,
            get_foreground_thread_id=_get_fg_tid,
            get_current_thread_id=_get_our_tid,
            attach_thread_input=_attach,
            bring_window_to_top=_bring_to_top,
            set_foreground_window=_set_fg,
        )

        # Attach should be called with our_tid=200, fg_tid=100, flag=True
        assert ("attach", 200, 100, True) in calls
        # Detach should be called after set_fg
        assert ("attach", 200, 100, False) in calls

    def test_detach_happens_after_set_foreground_window(self):
        """Detach (flag=False) must come after set_foreground_window."""
        from kindle2pdf.window_controller_win import _ensure_window_foreground

        call_order = []

        def _restore(hwnd):
            pass

        def _get_fg():
            return 111

        def _get_fg_tid(hwnd):
            return 100

        def _get_our_tid():
            return 200

        def _attach(our_tid, fg_tid, flag):
            call_order.append(("attach", flag))
            return True

        def _bring_to_top(hwnd):
            call_order.append(("bring_to_top",))

        def _set_fg(hwnd):
            call_order.append(("set_fg",))

        _ensure_window_foreground(
            222,
            restore_if_iconic=_restore,
            get_foreground_window=_get_fg,
            get_foreground_thread_id=_get_fg_tid,
            get_current_thread_id=_get_our_tid,
            attach_thread_input=_attach,
            bring_window_to_top=_bring_to_top,
            set_foreground_window=_set_fg,
        )

        # Order should be: attach(True), bring_to_top, set_fg, attach(False)
        assert call_order == [
            ("attach", True),
            ("bring_to_top",),
            ("set_fg",),
            ("attach", False),
        ]

    def test_detach_happens_even_if_set_foreground_window_raises(self):
        """Detach must happen in finally, even if set_foreground_window raises."""
        from kindle2pdf.window_controller_win import _ensure_window_foreground

        calls = []

        def _restore(hwnd):
            pass

        def _get_fg():
            return 111

        def _get_fg_tid(hwnd):
            return 100

        def _get_our_tid():
            return 200

        def _attach(our_tid, fg_tid, flag):
            calls.append(("attach", flag))
            return True

        def _bring_to_top(hwnd):
            calls.append(("bring_to_top",))

        def _set_fg(hwnd):
            calls.append(("set_fg",))
            raise RuntimeError("SetForegroundWindow failed")

        with pytest.raises(RuntimeError):
            _ensure_window_foreground(
                222,
                restore_if_iconic=_restore,
                get_foreground_window=_get_fg,
                get_foreground_thread_id=_get_fg_tid,
                get_current_thread_id=_get_our_tid,
                attach_thread_input=_attach,
                bring_window_to_top=_bring_to_top,
                set_foreground_window=_set_fg,
            )

        # Detach (flag=False) must still have been called
        assert ("attach", False) in calls

    def test_no_foreground_window_skips_attach(self):
        """If get_foreground_window returns None, set foreground and return."""
        from kindle2pdf.window_controller_win import _ensure_window_foreground

        calls = []

        def _restore(hwnd):
            calls.append(("restore", hwnd))

        def _get_fg():
            calls.append(("get_fg",))
            return None

        def _get_fg_tid(hwnd):
            calls.append(("get_fg_tid", hwnd))
            raise AssertionError("Should not be called")

        def _get_our_tid():
            calls.append(("get_our_tid",))
            raise AssertionError("Should not be called")

        def _attach(our_tid, fg_tid, flag):
            calls.append(("attach", our_tid, fg_tid, flag))
            raise AssertionError("Should not be called")

        def _bring_to_top(hwnd):
            calls.append(("bring_to_top", hwnd))
            raise AssertionError("Should not be called")

        def _set_fg(hwnd):
            calls.append(("set_fg", hwnd))

        _ensure_window_foreground(
            222,
            restore_if_iconic=_restore,
            get_foreground_window=_get_fg,
            get_foreground_thread_id=_get_fg_tid,
            get_current_thread_id=_get_our_tid,
            attach_thread_input=_attach,
            bring_window_to_top=_bring_to_top,
            set_foreground_window=_set_fg,
        )

        # Only restore and set_fg should be called
        assert ("restore", 222) in calls
        assert ("get_fg",) in calls
        assert ("set_fg", 222) in calls
        # No threading or bringing to top
        assert not any(c[0] == "get_fg_tid" for c in calls)
        assert not any(c[0] == "attach" for c in calls)
        assert not any(c[0] == "bring_to_top" for c in calls)
