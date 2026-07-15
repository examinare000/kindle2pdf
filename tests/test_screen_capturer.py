"""Tests for screen_capturer: native Quartz capture (no subprocess, no temp files).

Structure mirrors screen_capturer.py:
- `resolve_display` and `bgra_bytes_to_rgb_image` are pure functions tested
  directly, with no Quartz calls involved.
- `ScreenCapturer.capture` has its three glue functions (`list_displays`,
  `capture_display_rect`, `check_screen_capture_access`) monkeypatched, so no
  real screen recording happens in tests.
"""

import sys

import pytest

if sys.platform != "darwin":
    pytest.skip("macOS 専用モジュール（Quartz/AppKit）のテスト", allow_module_level=True)

from PIL import Image

from kindle2pdf.models import ScreenRegion
from kindle2pdf.screen_capturer import (
    ScreenCapturer,
    bgra_bytes_to_rgb_image,
    resolve_display,
)


class TestResolveDisplay:
    """Tests for resolve_display: region + display bounds -> (display_id, local rect)."""

    def test_region_inside_primary_display_at_origin(self):
        """A region on the primary display (origin at 0,0) resolves 1:1 in local coords."""
        displays = [(1, (0, 0, 1920, 1080))]
        region = ScreenRegion(x=100, y=50, width=800, height=600)

        display_id, local_rect = resolve_display(region, displays)

        assert display_id == 1
        assert local_rect == ScreenRegion(x=100, y=50, width=800, height=600)

    def test_region_inside_negative_origin_sub_display(self):
        """A region on a sub-display to the left of the primary (negative global x)
        resolves to display-local coordinates by subtracting the display's origin."""
        displays = [(1, (0, 0, 1920, 1080)), (2, (-1280, 0, 1280, 800))]
        region = ScreenRegion(x=-1200, y=20, width=640, height=480)

        display_id, local_rect = resolve_display(region, displays)

        assert display_id == 2
        assert local_rect == ScreenRegion(x=80, y=20, width=640, height=480)

    def test_region_not_contained_by_any_display_raises(self):
        """A region spanning outside every known display raises a calibration-guidance error."""
        displays = [(1, (0, 0, 1920, 1080))]
        region = ScreenRegion(x=1800, y=0, width=500, height=500)

        with pytest.raises(ValueError, match="calibrate"):
            resolve_display(region, displays)

    def test_region_exactly_matching_display_bounds(self):
        """A region whose edges exactly coincide with the display's bounds is contained."""
        displays = [(1, (0, 0, 1920, 1080))]
        region = ScreenRegion(x=0, y=0, width=1920, height=1080)

        display_id, local_rect = resolve_display(region, displays)

        assert display_id == 1
        assert local_rect == ScreenRegion(x=0, y=0, width=1920, height=1080)

    def test_first_containing_display_wins_when_displays_overlap(self):
        """When multiple displays could contain the region, the first match in
        the input order is selected."""
        displays = [(1, (0, 0, 1920, 1080)), (2, (0, 0, 3840, 2160))]
        region = ScreenRegion(x=10, y=10, width=100, height=100)

        display_id, _local_rect = resolve_display(region, displays)

        assert display_id == 1


class TestBgraBytesToRgbImage:
    """Tests for bgra_bytes_to_rgb_image: raw CGImage bytes -> PIL RGB Image."""

    def test_single_pixel_bgra_to_rgb(self):
        """A single BGRA pixel converts to the expected RGB tuple (channels reordered)."""
        # B=10, G=20, R=30, A=255 (opaque, so premultiplication is a no-op).
        raw = bytes([10, 20, 30, 255])

        image = bgra_bytes_to_rgb_image(raw, width=1, height=1, bytes_per_row=4)

        assert image.getpixel((0, 0)) == (30, 20, 10)

    def test_row_padding_is_respected(self):
        """When bytes_per_row exceeds width*4 (row padding), pixels still land
        at the correct (x, y) rather than being read as a shifted stream."""
        # 2x2 image, but each row is padded with 4 extra bytes of garbage.
        row0 = bytes([10, 20, 30, 255]) + bytes([255, 0, 255, 0]) + b"\x00\x00\x00\x00"
        row1 = bytes([40, 50, 60, 255]) + bytes([70, 80, 90, 255]) + b"\x00\x00\x00\x00"
        raw = row0 + row1

        image = bgra_bytes_to_rgb_image(raw, width=2, height=2, bytes_per_row=12)

        assert image.size == (2, 2)
        assert image.getpixel((0, 0)) == (30, 20, 10)
        assert image.getpixel((1, 1)) == (90, 80, 70)

    def test_returned_image_is_rgb_mode(self):
        """The alpha channel is dropped: the returned Image has no alpha band."""
        raw = bytes([10, 20, 30, 255])

        image = bgra_bytes_to_rgb_image(raw, width=1, height=1, bytes_per_row=4)

        assert image.mode == "RGB"


class TestScreenCapturerCapture:
    """Tests for ScreenCapturer.capture using monkeypatched glue functions."""

    @staticmethod
    def _install_happy_path(monkeypatch, *, displays=None, raw=None, size=(2, 2)):
        displays = displays if displays is not None else [(1, (0, 0, 1920, 1080))]
        width, height = size
        raw = raw if raw is not None else bytes([10, 20, 30, 255]) * (width * height)

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", lambda: True
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.list_displays", lambda: displays
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.capture_display_rect",
            lambda display_id, local_rect: (raw, width, height, width * 4),
        )

    def test_capture_returns_pil_image_via_glue_pipeline(self, monkeypatch):
        """A full happy-path capture resolves the display, captures the rect, and
        converts the raw bytes into a PIL Image of the expected size."""
        self._install_happy_path(monkeypatch, size=(2, 2))
        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=2, height=2)

        image = capturer.capture(region)

        assert isinstance(image, Image.Image)
        assert image.size == (2, 2)
        assert image.mode == "RGB"

    def test_capture_raises_when_access_denied(self, monkeypatch):
        """When screen recording access is denied, capture() raises a RuntimeError
        that guides the user to grant it in System Settings."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", lambda: False
        )
        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        with pytest.raises(RuntimeError, match="Screen Recording"):
            capturer.capture(region)

    def test_capture_raises_when_display_capture_fails(self, monkeypatch):
        """When the Quartz glue cannot produce a CGImage (capture_display_rect
        raises), capture() propagates a RuntimeError rather than a silent
        garbled image."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", lambda: True
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.list_displays",
            lambda: [(1, (0, 0, 1920, 1080))],
        )

        def _failing_capture(display_id, local_rect):
            raise RuntimeError("CGDisplayCreateImageForRect returned no image")

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.capture_display_rect", _failing_capture
        )
        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        with pytest.raises(RuntimeError):
            capturer.capture(region)

    def test_preflight_access_check_is_cached_across_calls(self, monkeypatch):
        """check_screen_capture_access() is only called once per ScreenCapturer
        instance, even across multiple capture() calls."""
        call_count = 0

        def _counting_check():
            nonlocal call_count
            call_count += 1
            return True

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", _counting_check
        )
        self._install_happy_path(monkeypatch, size=(1, 1))
        # Re-patch check after _install_happy_path overwrote it, to keep counting.
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", _counting_check
        )
        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=1, height=1)

        capturer.capture(region)
        capturer.capture(region)

        assert call_count == 1


class TestCaptureDisplayRectSafeGuards:
    """Tests for capture_display_rect safety-check branches via Quartz API monkeypatch.

    These tests directly monkeypatch the Quartz API entry points inside
    capture_display_rect to verify that both safety branches (None image return,
    unexpected bitmap layout) raise RuntimeError with appropriate messages."""

    def test_capture_display_rect_raises_when_cg_image_is_none(self, monkeypatch):
        """When CGDisplayCreateImageForRect returns None (rare error state),
        capture_display_rect must raise RuntimeError."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", lambda: True
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.list_displays",
            lambda: [(1, (0, 0, 1920, 1080))],
        )

        def _capture_returns_none(display_id, rect):
            # Monkeypatch CGDisplayCreateImageForRect to return None
            from kindle2pdf.screen_capturer import capture_display_rect as real_capture

            monkeypatch.setattr(
                "kindle2pdf.screen_capturer.CGDisplayCreateImageForRect",
                lambda *args: None,
            )
            # Call the real function which will get the None and raise
            return real_capture(display_id, rect)

        # Actually, we need to patch at the module level before calling capture()
        # Let's set up the test differently: patch CGDisplayCreateImageForRect directly
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGDisplayCreateImageForRect", lambda *args: None
        )

        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=100, height=100)

        with pytest.raises(RuntimeError, match="CGDisplayCreateImageForRect"):
            capturer.capture(region)

    def test_capture_display_rect_raises_on_unexpected_bitmap_layout(self, monkeypatch):
        """When CGImage's bitmap layout is not the expected 32bpp BGRA little-endian
        premultiplied-first, capture_display_rect must raise RuntimeError."""
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.check_screen_capture_access", lambda: True
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.list_displays",
            lambda: [(1, (0, 0, 1920, 1080))],
        )

        # Create a mock CGImage that reports unexpected bit depth
        class MockCGImage:
            pass

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGDisplayCreateImageForRect",
            lambda *args: MockCGImage(),
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGImageGetBitsPerPixel", lambda *args: 24  # Wrong!
        )

        capturer = ScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=100, height=100)

        with pytest.raises(RuntimeError, match="Unexpected CGImage bitmap layout"):
            capturer.capture(region)


class TestListDisplaysErrorHandling:
    """Tests for list_displays error code handling via Quartz API monkeypatch."""

    def test_list_displays_raises_on_cggetactivedisplaylist_error(self, monkeypatch):
        """When CGGetActiveDisplayList returns a non-zero error code,
        list_displays must raise RuntimeError with the error code."""
        from kindle2pdf.screen_capturer import list_displays

        def _failing_cg_get_active_display_list(max_displays, display_ids, count):
            # Return error code 1 (simulating a CGError)
            return 1, None, 0

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGGetActiveDisplayList",
            _failing_cg_get_active_display_list,
        )

        with pytest.raises(RuntimeError, match="CGGetActiveDisplayList failed"):
            list_displays()

    def test_list_displays_succeeds_on_error_code_zero(self, monkeypatch):
        """When CGGetActiveDisplayList returns error code 0 (success),
        list_displays must process the display list normally."""
        from kindle2pdf.screen_capturer import list_displays

        # Mock a successful call returning one display
        def _successful_cg_get_active_display_list(max_displays, display_ids, count):
            # Return error code 0, a display ID list, and count
            return 0, [123], 1

        class MockBounds:
            class Origin:
                x = 100.0
                y = 200.0

            class Size:
                width = 1920.0
                height = 1080.0

            origin = Origin()
            size = Size()

        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGGetActiveDisplayList",
            _successful_cg_get_active_display_list,
        )
        monkeypatch.setattr(
            "kindle2pdf.screen_capturer.CGDisplayBounds",
            lambda display_id: MockBounds(),
        )

        result = list_displays()

        assert len(result) == 1
        assert result[0][0] == 123
        assert result[0][1] == (100, 200, 1920, 1080)
