"""Tests for window_utils: pure helpers shared by mac/win window controllers.

clean_window_title and derive_park_point moved from tests/test_window_controller.py
when they were extracted into kindle2pdf.window_utils (window_controller.py
re-exports both; its own module-top AppKit/Quartz imports stay put, so this
module can be imported and tested on any OS, including this Windows machine).
"""

from kindle2pdf.models import ScreenRegion
from kindle2pdf.window_utils import clean_window_title, derive_park_point


class TestCleanWindowTitle:
    """Tests for clean_window_title pure function (default suffixes)."""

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


class TestCleanWindowTitleSuffixes:
    """Tests for the generalized `suffixes` parameter added for Windows support.

    Windows' Kindle for PC titles a book window differently from macOS (e.g.
    a "Kindle for PC" suffix rather than " - Kindle"), so the suffix set must
    be configurable per platform while keeping default (mac) behavior intact.
    """

    def test_first_matching_suffix_in_tuple_wins(self):
        """When multiple suffixes are given, the first one that matches is stripped."""
        assert (
            clean_window_title(
                "吾輩は猫である - Kindle for PC",
                suffixes=(" - Kindle for PC", " - Kindle"),
            )
            == "吾輩は猫である"
        )

    def test_second_suffix_matches_when_first_does_not(self):
        """A later suffix in the tuple still matches if the title ends with it."""
        assert (
            clean_window_title(
                "吾輩は猫である - Kindle",
                suffixes=(" - Kindle for PC", " - Kindle"),
            )
            == "吾輩は猫である"
        )

    def test_no_suffix_matches_passes_title_through_stripped(self):
        """When no configured suffix matches, the title passes through (stripped)."""
        assert (
            clean_window_title(
                "吾輩は猫である",
                suffixes=(" - Kindle for PC", " - Kindle"),
            )
            == "吾輩は猫である"
        )

    def test_empty_suffixes_tuple_passes_title_through(self):
        """An empty suffixes tuple never matches, so the title is only stripped."""
        assert (
            clean_window_title("  吾輩は猫である - Kindle  ", suffixes=())
            == "吾輩は猫である - Kindle"
        )

    def test_none_input_returns_empty_regardless_of_suffixes(self):
        """None short-circuits to "" before suffixes are even considered."""
        assert clean_window_title(None, suffixes=(" - Kindle for PC",)) == ""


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
