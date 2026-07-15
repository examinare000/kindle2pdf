"""Platform dispatch: choose macOS or Windows implementations at runtime.

kindle2pdf's OS-coupled surface is small (screen capture, window control,
OCR) and every concrete implementation lives in its own module. This module
is the single place that decides, based on `sys.platform`, which concrete
class or function to use -- so `cli.py` and other callers depend only on
these factory functions, never on a platform-specific class directly.

Platform-specific imports (Quartz/AppKit-backed mac classes, ctypes-backed
Windows glue) are done *inside* each function body, never at module import
time. This keeps platform_factory.py itself importable on any OS, which
matters because its dispatch *logic* (which branch runs for which platform)
is exercised by unit tests that must run on any OS, not only the target
platform of a given branch.
"""

import ctypes
import importlib.util
import shutil
import sys

from kindle2pdf.models import PageMode, ScreenRegion
from kindle2pdf.ocr.base import OcrEngine

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, as defined by winuser.h
# ((DPI_AWARENESS_CONTEXT)-4). Passed to user32!SetProcessDpiAwarenessContext.
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

# PROCESS_PER_MONITOR_DPI_AWARE, from shcore's PROCESS_DPI_AWARENESS enum.
# Passed to shcore!SetProcessDpiAwareness as the fallback for Windows hosts
# without the Per-Monitor-V2 API (pre-Creators Update).
_PROCESS_PER_MONITOR_DPI_AWARE = 2


def default_ocr_engine_name() -> str:
    """Pick the default `--ocr` engine name for the running platform.

    Returns:
        "apple" on macOS, "windows" on Windows.

    Raises:
        RuntimeError: On any other platform (kindle2pdf only targets
            macOS/Kindle for Mac and Windows/Kindle for PC).
    """
    if sys.platform == "darwin":
        return "apple"
    if sys.platform == "win32":
        return "windows"
    raise RuntimeError(f"サポートされていないプラットフォームです: {sys.platform}")


def create_capturer():
    """Create the screen capturer implementation for the running platform.

    Returns:
        A ScreenCapturer (macOS, Quartz-backed) or WindowsScreenCapturer
        (win32, mss-backed) instance.

    Raises:
        RuntimeError: On any platform other than darwin/win32.
    """
    if sys.platform == "darwin":
        from kindle2pdf.screen_capturer import ScreenCapturer

        return ScreenCapturer()
    if sys.platform == "win32":
        from kindle2pdf.screen_capturer_win import WindowsScreenCapturer

        return WindowsScreenCapturer()
    raise RuntimeError(f"サポートされていないプラットフォームです: {sys.platform}")


def create_window_controller():
    """Create the window controller implementation for the running platform.

    Returns:
        A WindowController (macOS, AppleScript/AppKit-backed) or
        WindowsWindowController (win32, ctypes-backed) instance.

    Raises:
        RuntimeError: On any platform other than darwin/win32.
    """
    if sys.platform == "darwin":
        from kindle2pdf.window_controller import WindowController

        return WindowController()
    if sys.platform == "win32":
        from kindle2pdf.window_controller_win import WindowsWindowController

        return WindowsWindowController()
    raise RuntimeError(f"サポートされていないプラットフォームです: {sys.platform}")


def create_ocr_engine(name: str, mode: PageMode, quality: str = "speed") -> OcrEngine:
    """Create the OCR engine implementation for the given name and platform.

    Args:
        name: "apple", "windows", or "ndl" (the `--ocr` CLI choice).
        mode: Page orientation mode. For "windows" + VERTICAL, this
            preflights yomitoku's availability (see below) before returning,
            since WindowsOcrEngine itself dispatches winocr/yomitoku lazily
            per recognize() call rather than at construction time.
        quality: "speed" (default) or "accuracy", selecting yomitoku's
            VERTICAL text_recognizer model on Windows via
            `windows_ocr._VERTICAL_RECOGNIZER_MODELS` (see that mapping's
            comment for the benchmark: "speed" is ~8x faster with comparable
            overall accuracy). Ignored on macOS/"apple" -- Apple Vision/
            LiveText has no equivalent speed/accuracy knob to switch. Also
            ignored for "ndl" -- NDLOCR-Lite has no such knob either.

    Returns:
        An OcrEngine instance matching name.

    Raises:
        ValueError: If name does not match the running platform (e.g. "apple"
            on Windows), name is not a recognized engine name, name is
            "windows" + mode is VERTICAL but yomitoku is not installed (the
            `vertical-win` extra was not synced), (name == "windows") quality
            is not "speed"/"accuracy", or name is "ndl" and the `ndlocr-lite`
            external CLI is not found on PATH. Each message names the
            correct fix (a different `--ocr`/`--ocr-quality` value, or the
            extra/tool to install).
    """
    if name == "ndl":
        # Platform-neutral, unlike "apple"/"windows": NDLOCR-Lite is an
        # external CLI available on both macOS and Windows, so no
        # sys.platform branch is needed here. Its availability is checked
        # eagerly (like "windows" + VERTICAL's yomitoku preflight below)
        # rather than discovered minutes into a run when the first
        # recognize() call fails.
        from kindle2pdf.ocr.ndl import DEFAULT_NDLOCR_COMMAND, NdlOcrEngine

        if shutil.which(DEFAULT_NDLOCR_COMMAND) is None:
            raise ValueError(
                "NDLOCR-Lite が見つかりません。"
                "`uv tool install git+https://github.com/ndl-lab/ndlocr-lite` で導入してください。"
            )
        return NdlOcrEngine()

    if name == "apple":
        if sys.platform == "darwin":
            from kindle2pdf.ocr.apple_vision import AppleVisionEngine

            return AppleVisionEngine()
        raise ValueError(
            "「apple」OCRエンジンはmacOS専用です。Windowsでは --ocr windows を指定してください。"
        )

    if name == "windows":
        if sys.platform == "win32":
            from kindle2pdf.ocr.windows_ocr import _VERTICAL_RECOGNIZER_MODELS

            if quality not in _VERTICAL_RECOGNIZER_MODELS:
                raise ValueError(
                    f"不明な --ocr-quality です: {quality!r}"
                    "（speed / accuracy のいずれかを指定してください）。"
                )
            # Preflight yomitoku's availability before returning the engine
            # (rather than letting the first VERTICAL recognize() call
            # discover it missing), so a missing optional dependency fails
            # fast at CLI startup -- before Kindle's window is ever touched
            # -- instead of mid-run after several pages have already been
            # captured.
            if mode == PageMode.VERTICAL and importlib.util.find_spec("yomitoku") is None:
                raise ValueError(
                    "縦書きページのOCR（yomitoku）が未インストールです。"
                    "`uv sync --extra vertical-win` を実行してください。"
                )
            from kindle2pdf.ocr.windows_ocr import WindowsOcrEngine

            return WindowsOcrEngine(
                vertical_model_name=_VERTICAL_RECOGNIZER_MODELS[quality]
            )
        raise ValueError(
            "「windows」OCRエンジンはWindows専用です。macOSでは --ocr apple を指定してください。"
        )

    raise ValueError(
        f"不明なOCRエンジンです: {name!r}（apple / windows / ndl のいずれかを指定してください）。"
    )


def auto_scan_region(window) -> ScreenRegion:
    """Resolve the scan region to capture, without requiring a saved calibration.

    Windows has no built-in way for a user to read off window pixel
    coordinates, so `run` derives the region live from the Kindle window's
    current frame/DPI there instead of hard-requiring `calibrate` first.
    macOS has no equivalent frame source precise enough to safely automate
    this exclusion (and already has an easy way to calibrate visually), so
    calibrate stays mandatory there.

    On win32, the derived region is clamped to the virtual screen bounds
    (the DWM extended frame may extend ~1px beyond, and mss can only
    capture on-screen pixels).

    Args:
        window: The window controller returned by create_window_controller().
            Expected to expose get_scan_region() on win32 (duck-typed, like
            every other collaborator this factory module hands to cli.py --
            not type-checked here).

    Returns:
        The derived ScreenRegion, clamped to the virtual screen bounds on win32.

    Raises:
        RuntimeError: On win32, if no Kindle window could be resolved (distinct
            from "no calibration saved" -- the window itself is missing). On
            any other platform, unconditionally (calibrate is required there).
    """
    if sys.platform == "win32":
        from kindle2pdf import screen_capturer_win as _scw

        region = window.get_scan_region()
        if region is None:
            raise RuntimeError(
                "Kindleウィンドウが見つかりません。Kindleを起動し書籍を開いてから実行してください。"
            )
        # Clamp to virtual screen bounds: the DWM extended frame may overhang by ~1px,
        # and mss can only capture pixels that are on-screen.
        region = _scw.clamp_region_to_bounds(region, _scw.virtual_screen_bounds())
        return region
    raise RuntimeError("キャリブレーション未設定です。先に calibrate を実行してください。")


def bootstrap_platform() -> None:
    """One-time platform setup to run before any capture/window operation.

    On Windows, sets Per-Monitor-V2 DPI awareness so window rectangles,
    SetCursorPos, and screen capture all agree on the same physical-pixel
    coordinate space regardless of per-monitor scaling. No-op on macOS
    (Quartz APIs already report physical pixels).
    """
    if sys.platform != "win32":
        return
    _set_per_monitor_v2_dpi_awareness()


def _set_per_monitor_v2_dpi_awareness() -> None:
    """Best-effort DPI-awareness setup, preferring the Per-Monitor-V2 API.

    Tries `SetProcessDpiAwarenessContext` (Windows 10 1703+) first; if it is
    unavailable or declines (e.g. already set by another in-process caller --
    an access-denied OSError is the observed signal for that), falls back to
    the older `shcore.SetProcessDpiAwareness` (Windows 8.1+). Both calls are
    best-effort: a book capture should not fail merely because DPI awareness
    could not be (re)asserted.
    """
    try:
        if _set_process_dpi_awareness_context(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
            return
    except OSError:
        # E.g. E_ACCESSDENIED: DPI awareness was already set for this
        # process (by the OS manifest or an earlier call) -- fine, no-op.
        pass

    try:
        _set_process_dpi_awareness(_PROCESS_PER_MONITOR_DPI_AWARE)
    except OSError:
        pass


def _set_process_dpi_awareness_context(value: int) -> bool:
    """Thin glue over user32!SetProcessDpiAwarenessContext.

    Isolated as its own module-level function so tests can monkeypatch it
    without touching the real Win32 API (ctypes.windll only exists on
    Windows, so this function's body must never execute on other platforms).
    """
    return bool(ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(value)))


def _set_process_dpi_awareness(value: int) -> None:
    """Thin glue over shcore!SetProcessDpiAwareness.

    Isolated as its own module-level function so tests can monkeypatch it
    without touching the real Win32 API.
    """
    ctypes.windll.shcore.SetProcessDpiAwareness(value)
