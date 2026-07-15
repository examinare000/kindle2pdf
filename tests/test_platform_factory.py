"""Tests for platform_factory: darwin/win32 dispatch for capture, window
control, OCR engine selection, and DPI-awareness bootstrap.

platform_factory.py imports platform-specific modules only inside function
bodies (never at module top), so this module is importable on any OS and
its dispatch *logic* can be exercised here via `monkeypatch.setattr(sys,
"platform", ...)`, without requiring the real macOS (Quartz/AppKit) or
Windows (ctypes.windll) APIs to be present. Where a branch would need a
real platform-only module import (e.g. window_controller.py's top-level
AppKit import), a fake module is injected into sys.modules instead, mirroring
the ocrmac-faking technique used in tests/test_apple_vision.py.
"""

import sys
import types

import pytest

from kindle2pdf import platform_factory
from kindle2pdf.models import PageMode, ScreenRegion


class TestDefaultOcrEngineName:
    """default_ocr_engine_name() picks the engine matching the OS."""

    def test_darwin_returns_apple(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")
        assert platform_factory.default_ocr_engine_name() == "apple"

    def test_win32_returns_windows(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        assert platform_factory.default_ocr_engine_name() == "windows"

    def test_unsupported_platform_raises_runtime_error(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "linux")
        with pytest.raises(RuntimeError):
            platform_factory.default_ocr_engine_name()


class TestCreateCapturer:
    """create_capturer() dispatches to the platform's ScreenCapturer."""

    def test_darwin_returns_screen_capturer_instance(self, monkeypatch):
        """A fake kindle2pdf.screen_capturer module (no real Quartz needed)
        verifies create_capturer() imports and instantiates the right class."""
        created = []

        class FakeScreenCapturer:
            def __init__(self):
                created.append(self)

        fake_module = types.ModuleType("kindle2pdf.screen_capturer")
        fake_module.ScreenCapturer = FakeScreenCapturer
        monkeypatch.setitem(sys.modules, "kindle2pdf.screen_capturer", fake_module)
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        capturer = platform_factory.create_capturer()

        assert isinstance(capturer, FakeScreenCapturer)
        assert created == [capturer]

    def test_win32_returns_windows_screen_capturer_instance(self, monkeypatch):
        """WindowsScreenCapturer's constructor touches no Win32-only API (mss
        is imported lazily inside grab_region()), so this exercises the real
        import/instantiation, not a fake."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        from kindle2pdf.screen_capturer_win import WindowsScreenCapturer

        capturer = platform_factory.create_capturer()

        assert isinstance(capturer, WindowsScreenCapturer)

    def test_unsupported_platform_raises_runtime_error(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "linux")
        with pytest.raises(RuntimeError):
            platform_factory.create_capturer()


class TestCreateWindowController:
    """create_window_controller() dispatches to the platform's WindowController."""

    def test_darwin_returns_window_controller_instance(self, monkeypatch):
        """A fake kindle2pdf.window_controller module (no real AppKit needed)
        verifies create_window_controller() imports and instantiates the right class."""
        created = []

        class FakeWindowController:
            def __init__(self):
                created.append(self)

        fake_module = types.ModuleType("kindle2pdf.window_controller")
        fake_module.WindowController = FakeWindowController
        monkeypatch.setitem(sys.modules, "kindle2pdf.window_controller", fake_module)
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        controller = platform_factory.create_window_controller()

        assert isinstance(controller, FakeWindowController)
        assert created == [controller]

    def test_win32_returns_windows_window_controller_instance(self, monkeypatch):
        """WindowsWindowController's constructor touches no Win32-only API
        (ctypes.windll is only referenced inside method bodies), so this
        exercises the real import/instantiation, not a fake."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        from kindle2pdf.window_controller_win import WindowsWindowController

        controller = platform_factory.create_window_controller()

        assert isinstance(controller, WindowsWindowController)

    def test_unsupported_platform_raises_runtime_error(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "linux")
        with pytest.raises(RuntimeError):
            platform_factory.create_window_controller()


class TestCreateOcrEngine:
    """create_ocr_engine(name, mode) dispatches by (name, platform) pair."""

    def test_apple_on_darwin_returns_apple_vision_engine(self, monkeypatch):
        """AppleVisionEngine's constructor touches no macOS-only API (ocrmac
        is imported lazily inside recognize()), so this exercises the real
        import/instantiation, not a fake."""
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        from kindle2pdf.ocr.apple_vision import AppleVisionEngine

        engine = platform_factory.create_ocr_engine("apple", PageMode.HORIZONTAL)

        assert isinstance(engine, AppleVisionEngine)

    def test_apple_on_win32_raises_value_error_with_guidance(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        with pytest.raises(ValueError, match="windows"):
            platform_factory.create_ocr_engine("apple", PageMode.HORIZONTAL)

    def test_windows_on_darwin_raises_value_error_with_guidance(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        with pytest.raises(ValueError, match="apple"):
            platform_factory.create_ocr_engine("windows", PageMode.HORIZONTAL)

    def test_windows_horizontal_on_win32_returns_windows_ocr_engine(self, monkeypatch):
        """HORIZONTAL never needs yomitoku, so no preflight/import happens;
        WindowsOcrEngine's constructor touches no Win32/winocr-only API, so
        this exercises the real import/instantiation, not a fake."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        from kindle2pdf.ocr.windows_ocr import WindowsOcrEngine

        engine = platform_factory.create_ocr_engine("windows", PageMode.HORIZONTAL)

        assert isinstance(engine, WindowsOcrEngine)

    def test_windows_vertical_on_win32_preflights_yomitoku_availability(self, monkeypatch):
        """VERTICAL requires yomitoku; when it is unavailable, create_ocr_engine
        must fail fast (before Kindle is ever driven) with a ValueError
        naming the vertical-win extra, rather than deferring the failure
        until the first VERTICAL page is actually recognized."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory.importlib.util, "find_spec", lambda name: None
        )

        with pytest.raises(ValueError, match="vertical-win"):
            platform_factory.create_ocr_engine("windows", PageMode.VERTICAL)

    def test_windows_vertical_on_win32_returns_engine_when_yomitoku_available(
        self, monkeypatch
    ):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory.importlib.util, "find_spec", lambda name: object()
        )

        from kindle2pdf.ocr.windows_ocr import WindowsOcrEngine

        engine = platform_factory.create_ocr_engine("windows", PageMode.VERTICAL)

        assert isinstance(engine, WindowsOcrEngine)

    def test_unknown_name_raises_value_error(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        with pytest.raises(ValueError):
            platform_factory.create_ocr_engine("bogus", PageMode.HORIZONTAL)


class TestCreateOcrEngineNdl:
    """"ndl" (NDLOCR-Lite) is platform-neutral -- unlike "apple"/"windows", it
    dispatches to the same NdlOcrEngine regardless of sys.platform, since it
    is an external CLI available on both macOS and Windows. Availability is
    preflighted here the same way "windows"+VERTICAL preflights yomitoku, so
    a missing `ndlocr-lite` executable fails fast before Kindle's window is
    ever touched, rather than surfacing mid-run from NdlOcrEngine.recognize()."""

    @pytest.mark.parametrize("platform_name", ["darwin", "win32"])
    def test_missing_executable_raises_value_error_with_install_instructions(
        self, monkeypatch, platform_name
    ):
        monkeypatch.setattr(platform_factory.sys, "platform", platform_name)
        monkeypatch.setattr(platform_factory.shutil, "which", lambda name: None)

        with pytest.raises(ValueError, match="NDLOCR-Lite"):
            platform_factory.create_ocr_engine("ndl", PageMode.HORIZONTAL)

    @pytest.mark.parametrize("platform_name", ["darwin", "win32"])
    def test_available_executable_returns_ndl_ocr_engine(self, monkeypatch, platform_name):
        """NdlOcrEngine's constructor touches no platform-only API, so this
        exercises the real import/instantiation, not a fake."""
        monkeypatch.setattr(platform_factory.sys, "platform", platform_name)
        monkeypatch.setattr(
            platform_factory.shutil, "which", lambda name: "/usr/local/bin/ndlocr-lite"
        )

        from kindle2pdf.ocr.ndl import NdlOcrEngine

        engine = platform_factory.create_ocr_engine("ndl", PageMode.HORIZONTAL)

        assert isinstance(engine, NdlOcrEngine)

    def test_quality_is_ignored_without_error(self, monkeypatch):
        """NDLOCR-Lite has no speed/accuracy knob (unlike yomitoku on
        Windows), so quality must never gate the ndl branch, even when the
        value is not a recognized "speed"/"accuracy" choice."""
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")
        monkeypatch.setattr(
            platform_factory.shutil, "which", lambda name: "/usr/local/bin/ndlocr-lite"
        )

        from kindle2pdf.ocr.ndl import NdlOcrEngine

        engine = platform_factory.create_ocr_engine(
            "ndl", PageMode.HORIZONTAL, quality="bogus"
        )

        assert isinstance(engine, NdlOcrEngine)


class TestCreateOcrEngineQuality:
    """create_ocr_engine's `quality` kwarg controls yomitoku's vertical
    text_recognizer model on Windows (see windows_ocr._VERTICAL_RECOGNIZER_MODELS
    for the speed/accuracy benchmark). Apple Vision has no equivalent knob,
    so darwin ignores it entirely."""

    def test_windows_default_quality_is_speed_parseq_small(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        engine = platform_factory.create_ocr_engine("windows", PageMode.VERTICAL)

        assert engine.vertical_model_name == "parseq-small"

    def test_windows_quality_speed_maps_to_parseq_small(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        engine = platform_factory.create_ocr_engine(
            "windows", PageMode.VERTICAL, quality="speed"
        )

        assert engine.vertical_model_name == "parseq-small"

    def test_windows_quality_accuracy_maps_to_parseq_large(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        engine = platform_factory.create_ocr_engine(
            "windows", PageMode.VERTICAL, quality="accuracy"
        )

        assert engine.vertical_model_name == "parseq-large-v4_1"

    def test_windows_invalid_quality_raises_value_error(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")

        with pytest.raises(ValueError, match="quality"):
            platform_factory.create_ocr_engine(
                "windows", PageMode.VERTICAL, quality="bogus"
            )

    def test_darwin_ignores_quality_without_error(self, monkeypatch):
        """Apple Vision has no accuracy/speed knob equivalent to yomitoku's
        recognizer models, so an (even invalid) quality value must not raise
        on darwin -- it is simply not applicable there."""
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")

        from kindle2pdf.ocr.apple_vision import AppleVisionEngine

        engine = platform_factory.create_ocr_engine(
            "apple", PageMode.HORIZONTAL, quality="bogus"
        )

        assert isinstance(engine, AppleVisionEngine)


class TestAutoScanRegion:
    """auto_scan_region(window) dispatches by sys.platform: win32 derives
    the region live from the window (calibrate optional there); any other
    platform still requires a saved calibration (calibrate mandatory).

    On win32, the derived region is clamped to the virtual screen bounds
    (the DWM extended frame may overhang by ~1px, and mss can only capture
    on-screen pixels)."""

    def test_win32_returns_clamped_window_scan_region(self, monkeypatch):
        """window.get_scan_region() result is clamped to virtual bounds
        (DWM overhang: region x=-1 becomes x=0, width reduced by 1)."""
        from kindle2pdf import screen_capturer_win as scw

        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        # Simulate real case: region with 1px left overhang
        region_from_window = ScreenRegion(x=-1, y=61, width=1441, height=984)
        fake_window = type("FakeWindow", (), {"get_scan_region": lambda self: region_from_window})()
        # Virtual screen starts at x=0
        monkeypatch.setattr(scw, "virtual_screen_bounds", lambda: (0, 0, 3440, 1440))

        result = platform_factory.auto_scan_region(fake_window)

        # Should be clamped to x=0, width=1440
        assert result == ScreenRegion(x=0, y=61, width=1440, height=984)

    def test_win32_fully_contained_region_unchanged(self, monkeypatch):
        """A region fully contained by bounds is returned unchanged."""
        from kindle2pdf import screen_capturer_win as scw

        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        region = ScreenRegion(x=100, y=100, width=1000, height=600)
        fake_window = type("FakeWindow", (), {"get_scan_region": lambda self: region})()
        monkeypatch.setattr(scw, "virtual_screen_bounds", lambda: (0, 0, 1920, 1080))

        result = platform_factory.auto_scan_region(fake_window)

        assert result == region

    def test_win32_none_scan_region_raises_runtime_error_naming_kindle(self, monkeypatch):
        """window.get_scan_region() returning None means the Kindle window
        itself could not be resolved (not merely "no calibration saved")."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        fake_window = type("FakeWindow", (), {"get_scan_region": lambda self: None})()

        with pytest.raises(RuntimeError, match="見つかりません"):
            platform_factory.auto_scan_region(fake_window)

    def test_darwin_raises_runtime_error_requiring_calibrate(self, monkeypatch):
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")
        fake_window = type("FakeWindow", (), {})()

        with pytest.raises(RuntimeError, match="calibrate"):
            platform_factory.auto_scan_region(fake_window)


class TestBootstrapPlatform:
    """bootstrap_platform() sets Per-Monitor-V2 DPI awareness on win32 only."""

    def test_darwin_is_a_no_op(self, monkeypatch):
        """No ctypes glue is invoked at all when not on win32."""
        calls = []
        monkeypatch.setattr(platform_factory.sys, "platform", "darwin")
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness_context",
            lambda value: calls.append(("context", value)) or True,
        )
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness",
            lambda value: calls.append(("shcore", value)),
        )

        platform_factory.bootstrap_platform()

        assert calls == []

    def test_win32_calls_per_monitor_v2_context_first(self, monkeypatch):
        """The Per-Monitor-V2 DPI_AWARENESS_CONTEXT path is tried first, and
        a successful call skips the shcore fallback."""
        calls = []
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness_context",
            lambda value: calls.append(("context", value)) or True,
        )
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness",
            lambda value: calls.append(("shcore", value)),
        )

        platform_factory.bootstrap_platform()

        assert calls == [("context", platform_factory._DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)]

    def test_win32_falls_back_to_shcore_when_context_call_returns_false(self, monkeypatch):
        """A falsy return (older Windows without the V2 API) falls back to
        the shcore.SetProcessDpiAwareness path."""
        calls = []
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory, "_set_process_dpi_awareness_context", lambda value: False
        )
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness",
            lambda value: calls.append(("shcore", value)),
        )

        platform_factory.bootstrap_platform()

        assert calls == [("shcore", platform_factory._PROCESS_PER_MONITOR_DPI_AWARE)]

    def test_win32_swallows_context_call_os_error_and_falls_back(self, monkeypatch):
        """An OSError from the context call (e.g. access-denied because DPI
        awareness was already set elsewhere in-process) is swallowed, and the
        shcore fallback is still attempted."""
        calls = []

        def _raising_context(value):
            raise OSError("access denied")

        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory, "_set_process_dpi_awareness_context", _raising_context
        )
        monkeypatch.setattr(
            platform_factory,
            "_set_process_dpi_awareness",
            lambda value: calls.append(("shcore", value)),
        )

        platform_factory.bootstrap_platform()

        assert calls == [("shcore", platform_factory._PROCESS_PER_MONITOR_DPI_AWARE)]

    def test_win32_swallows_shcore_os_error_too(self, monkeypatch):
        """An OSError from the shcore fallback is also swallowed -- DPI
        awareness is best-effort, never fatal to the CLI."""
        monkeypatch.setattr(platform_factory.sys, "platform", "win32")
        monkeypatch.setattr(
            platform_factory, "_set_process_dpi_awareness_context", lambda value: False
        )

        def _raising_shcore(value):
            raise OSError("access denied")

        monkeypatch.setattr(
            platform_factory, "_set_process_dpi_awareness", _raising_shcore
        )

        # Must not raise.
        platform_factory.bootstrap_platform()
