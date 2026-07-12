"""Tests for screen_capturer_win: mss-based capture (no subprocess, no temp files).

Structure mirrors tests/test_screen_capturer.py (the macOS equivalent):
- `validate_region_in_bounds` and `bgra_bytes_to_rgb_image` are pure functions
  tested directly, with no Win32/mss calls involved.
- `virtual_screen_bounds` (ctypes.windll.user32.GetSystemMetrics) and
  `grab_region` (mss) are thin glue, monkeypatched here so no real Win32 API
  or screen capture ever runs in tests.
- `WindowsScreenCapturer.capture` has both glue functions monkeypatched
  wholesale, mirroring how ScreenCapturer.capture's test monkeypatches
  list_displays/capture_display_rect on macOS.
"""

import sys
import types

import pytest
from PIL import Image

from kindle2pdf import screen_capturer_win
from kindle2pdf.models import ScreenRegion
from kindle2pdf.screen_capturer_win import (
    WindowsScreenCapturer,
    bgra_bytes_to_rgb_image,
    clamp_region_to_bounds,
    validate_region_in_bounds,
)


class TestBgraBytesToRgbImage:
    """Tests for bgra_bytes_to_rgb_image: raw mss BGRA bytes -> PIL RGB Image.

    Unlike macOS's CGImage (which may pad rows), mss's ScreenShot.bgra is
    always tightly packed (verified against the installed mss==10.2.0 with a
    real 7x3 grab: len(shot.bgra) == width*height*4 exactly), so this
    function takes no bytes_per_row/stride parameter -- the near-duplication
    of the mac bgra_bytes_to_rgb_image is intentional (see module docstring).
    """

    def test_single_pixel_bgra_to_rgb(self):
        """A single BGRA pixel converts to the expected RGB tuple (channels reordered)."""
        # B=10, G=20, R=30, A=255 (opaque, so premultiplication is a no-op).
        raw = bytes([10, 20, 30, 255])

        image = bgra_bytes_to_rgb_image(raw, width=1, height=1)

        assert image.getpixel((0, 0)) == (30, 20, 10)

    def test_multi_pixel_tightly_packed(self):
        """A 2x2 image with no row padding decodes every pixel to the right (x, y)."""
        row0 = bytes([10, 20, 30, 255]) + bytes([255, 0, 255, 255])
        row1 = bytes([40, 50, 60, 255]) + bytes([70, 80, 90, 255])
        raw = row0 + row1

        image = bgra_bytes_to_rgb_image(raw, width=2, height=2)

        assert image.size == (2, 2)
        assert image.getpixel((0, 0)) == (30, 20, 10)
        assert image.getpixel((1, 1)) == (90, 80, 70)

    def test_returned_image_is_rgb_mode(self):
        """The alpha channel is dropped: the returned Image has no alpha band."""
        raw = bytes([10, 20, 30, 255])

        image = bgra_bytes_to_rgb_image(raw, width=1, height=1)

        assert image.mode == "RGB"


class TestValidateRegionInBounds:
    """Tests for validate_region_in_bounds: region + virtual-screen bounds -> None or ValueError.

    Mirrors mac's resolve_display containment check, but Windows has a single
    virtual screen (not a list of displays to search), and negative x/y are
    legal (a secondary monitor positioned left of or above the primary).
    """

    def test_region_inside_bounds_at_origin_is_valid(self):
        """A region fully inside a virtual screen starting at (0, 0) passes."""
        virtual_bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=100, y=50, width=800, height=600)

        # Must not raise.
        validate_region_in_bounds(region, virtual_bounds)

    def test_region_on_negative_origin_sub_display_is_valid(self):
        """A region on a monitor to the left of the primary (negative virtual
        screen origin) is legal and passes."""
        virtual_bounds = (-1280, 0, 3200, 1080)
        region = ScreenRegion(x=-1200, y=20, width=640, height=480)

        validate_region_in_bounds(region, virtual_bounds)

    def test_region_exactly_matching_bounds_is_valid(self):
        """A region whose edges exactly coincide with the virtual bounds is contained."""
        virtual_bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=0, y=0, width=1920, height=1080)

        validate_region_in_bounds(region, virtual_bounds)

    def test_region_extending_outside_bounds_raises_with_calibrate_guidance(self):
        """A region spanning outside the virtual screen raises a calibration-guidance error."""
        virtual_bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=1800, y=0, width=500, height=500)

        with pytest.raises(ValueError, match="calibrate"):
            validate_region_in_bounds(region, virtual_bounds)


class TestClampRegionToBounds:
    """Tests for clamp_region_to_bounds: intersect region with virtual-screen bounds.

    The DWM extended frame can extend ~1px beyond the virtual screen (window
    flush to a monitor edge). This function clamps the region to the on-screen
    portion rather than failing the whole capture, while still raising if the
    window is entirely outside the virtual screen.
    """

    def test_region_fully_inside_bounds_unchanged(self):
        """A region fully inside bounds is returned unchanged."""
        bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=100, y=50, width=800, height=600)

        result = clamp_region_to_bounds(region, bounds)

        assert result == region

    def test_region_with_left_overhang_clamped_to_bounds(self):
        """A region with x=-1 (1px left overhang) is clamped to x=0, width reduced by 1.

        This mirrors the real case: Kindle window's DWM extended frame sits 1px
        off-screen (region x=-1, width=1441 with bounds starting at 0), and we
        keep the 1440px on-screen instead of failing the entire capture.
        """
        bounds = (0, 0, 3440, 1440)
        region = ScreenRegion(x=-1, y=61, width=1441, height=984)

        result = clamp_region_to_bounds(region, bounds)

        assert result == ScreenRegion(x=0, y=61, width=1440, height=984)

    def test_region_with_right_overhang_clamped(self):
        """A region extending beyond the right edge is clamped."""
        bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=1600, y=0, width=500, height=500)

        result = clamp_region_to_bounds(region, bounds)

        assert result == ScreenRegion(x=1600, y=0, width=320, height=500)

    def test_region_with_bottom_overhang_clamped(self):
        """A region extending beyond the bottom edge is clamped."""
        bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=0, y=900, width=800, height=300)

        result = clamp_region_to_bounds(region, bounds)

        assert result == ScreenRegion(x=0, y=900, width=800, height=180)

    def test_region_entirely_outside_bounds_raises(self):
        """A region entirely outside bounds raises ValueError (window is off-screen)."""
        bounds = (0, 0, 1920, 1080)
        region = ScreenRegion(x=2000, y=2000, width=500, height=500)

        with pytest.raises(ValueError):
            clamp_region_to_bounds(region, bounds)

    def test_region_on_negative_bounds_clamped_correctly(self):
        """A region on a secondary monitor (negative bounds origin) is clamped."""
        bounds = (-1280, 0, 3200, 1080)
        region = ScreenRegion(x=-1200, y=20, width=640, height=480)

        result = clamp_region_to_bounds(region, bounds)

        # Region fully inside bounds, so returned unchanged
        assert result == region


class TestVirtualScreenBounds:
    """Tests for virtual_screen_bounds: thin glue over GetSystemMetrics."""

    def test_queries_the_four_virtual_screen_metrics(self, monkeypatch):
        """Queries SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77,
        SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79 and assembles the tuple.

        Monkeypatches the module-level `_get_system_metric` glue function
        (not `ctypes.windll.user32.GetSystemMetrics` directly): `ctypes.windll`
        does not exist on non-Windows platforms, so touching it from a test
        would break this test module's "runs on any OS" guarantee.
        """
        values = {76: -100, 77: -50, 78: 3440, 79: 1440}
        calls = []

        def fake_get_system_metric(index):
            calls.append(index)
            return values[index]

        monkeypatch.setattr(
            screen_capturer_win, "_get_system_metric", fake_get_system_metric
        )

        result = screen_capturer_win.virtual_screen_bounds()

        assert result == (-100, -50, 3440, 1440)
        assert calls == [76, 77, 78, 79]


class TestGrabRegion:
    """Tests for grab_region: thin glue over a lazily-imported, module-cached mss.MSS().

    A fake `mss` module is injected into sys.modules (mirroring the
    ocrmac-faking technique in tests/test_apple_vision.py) so these tests
    never touch the real display or the real mss package.
    """

    class _FakeScreenShot:
        def __init__(self, size, bgra):
            self.size = size
            self.bgra = bgra

    class _FakeScreenShotError(Exception):
        pass

    def _install_fake_mss(self, monkeypatch, *, grab_result=None, grab_raises=None):
        """Install a fake `mss` module and reset the module-level instance cache.

        Returns the list of monitor dicts passed to each grab() call, and the
        list of MSS() construction calls (to verify caching).
        """
        constructed = []
        grabbed_monitors = []

        class FakeMSS:
            def __init__(self):
                constructed.append(self)

            def grab(self, monitor):
                grabbed_monitors.append(monitor)
                if grab_raises is not None:
                    raise grab_raises
                return grab_result

        fake_module = types.ModuleType("mss")
        fake_module.MSS = FakeMSS
        fake_module.ScreenShotError = self._FakeScreenShotError
        monkeypatch.setitem(sys.modules, "mss", fake_module)
        # The module-level cache persists across tests (real module state),
        # so it must be reset here to avoid a previous test's instance
        # leaking into this one.
        monkeypatch.setattr(screen_capturer_win, "_mss_instance", None)

        return constructed, grabbed_monitors

    def test_happy_path_returns_bgra_bytes_width_height(self, monkeypatch):
        shot = self._FakeScreenShot(size=(800, 600), bgra=b"\x00" * (800 * 600 * 4))
        constructed, grabbed_monitors = self._install_fake_mss(
            monkeypatch, grab_result=shot
        )
        region = ScreenRegion(x=10, y=20, width=800, height=600)

        raw, width, height = screen_capturer_win.grab_region(region)

        assert raw == shot.bgra
        assert (width, height) == (800, 600)
        assert grabbed_monitors == [
            {"left": 10, "top": 20, "width": 800, "height": 600}
        ]
        assert len(constructed) == 1

    def test_mss_instance_is_cached_across_calls(self, monkeypatch):
        """mss.MSS() is only constructed once, even across multiple grab_region calls."""
        shot = self._FakeScreenShot(size=(10, 10), bgra=b"\x00" * (10 * 10 * 4))
        constructed, _grabbed = self._install_fake_mss(monkeypatch, grab_result=shot)
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        screen_capturer_win.grab_region(region)
        screen_capturer_win.grab_region(region)

        assert len(constructed) == 1

    def test_size_mismatch_raises_runtime_error(self, monkeypatch):
        """mss returning a different size than requested indicates a capture
        problem (e.g. DPI mismatch) and must not silently produce a
        misaligned image."""
        shot = self._FakeScreenShot(size=(799, 600), bgra=b"\x00" * (799 * 600 * 4))
        self._install_fake_mss(monkeypatch, grab_result=shot)
        region = ScreenRegion(x=0, y=0, width=800, height=600)

        with pytest.raises(RuntimeError):
            screen_capturer_win.grab_region(region)

    def test_mss_screenshot_error_becomes_runtime_error(self, monkeypatch):
        """A ScreenShotError from mss.grab() propagates as a RuntimeError,
        matching the error-handling style used elsewhere in this module."""
        self._install_fake_mss(
            monkeypatch, grab_raises=self._FakeScreenShotError("boom")
        )
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        with pytest.raises(RuntimeError):
            screen_capturer_win.grab_region(region)


class TestWindowsScreenCapturerCapture:
    """Tests for WindowsScreenCapturer.capture, with virtual_screen_bounds and
    grab_region monkeypatched wholesale (mirroring mac's ScreenCapturer.capture
    tests, which monkeypatch list_displays/capture_display_rect wholesale)."""

    def test_capture_returns_pil_image_via_glue_pipeline(self, monkeypatch):
        monkeypatch.setattr(
            screen_capturer_win, "virtual_screen_bounds", lambda: (0, 0, 1920, 1080)
        )
        raw = bytes([10, 20, 30, 255]) * (2 * 2)
        monkeypatch.setattr(
            screen_capturer_win, "grab_region", lambda region: (raw, 2, 2)
        )
        capturer = WindowsScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=2, height=2)

        image = capturer.capture(region)

        assert isinstance(image, Image.Image)
        assert image.size == (2, 2)
        assert image.mode == "RGB"

    def test_capture_raises_before_grabbing_when_region_out_of_bounds(self, monkeypatch):
        """An out-of-bounds region fails validation before grab_region is ever called."""
        monkeypatch.setattr(
            screen_capturer_win, "virtual_screen_bounds", lambda: (0, 0, 1920, 1080)
        )
        grab_calls = []
        monkeypatch.setattr(
            screen_capturer_win,
            "grab_region",
            lambda region: grab_calls.append(region) or (b"", 0, 0),
        )
        capturer = WindowsScreenCapturer()
        region = ScreenRegion(x=1800, y=0, width=500, height=500)

        with pytest.raises(ValueError, match="calibrate"):
            capturer.capture(region)

        assert grab_calls == []

    def test_capture_propagates_runtime_error_from_grab_region(self, monkeypatch):
        """A RuntimeError from grab_region (mss capture failure) propagates,
        rather than being silently swallowed into a garbled image."""
        monkeypatch.setattr(
            screen_capturer_win, "virtual_screen_bounds", lambda: (0, 0, 1920, 1080)
        )

        def _failing_grab(region):
            raise RuntimeError("mss capture failed")

        monkeypatch.setattr(screen_capturer_win, "grab_region", _failing_grab)
        capturer = WindowsScreenCapturer()
        region = ScreenRegion(x=0, y=0, width=10, height=10)

        with pytest.raises(RuntimeError):
            capturer.capture(region)
