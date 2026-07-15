"""Screen capture on Windows via mss (no subprocess, no temp files).

Mirrors screen_capturer.py's (macOS) structure closely and deliberately:
the two modules solve the same problem (validate a calibrated region against
the current display layout, then decode raw BGRA pixel bytes into a PIL
Image) with almost-identical pure functions. This near-duplication is
intentional rather than shared, since the two platforms' raw inputs differ
in a way that would make a shared abstraction leaky: macOS enumerates
multiple CGDisplay-space displays and CGImage rows may be padded, while
Windows works against one virtual-screen bounding box and mss's ScreenShot
bytes are always tightly packed (verified against the installed mss==10.2.0
with a real grab: len(shot.bgra) == width*height*4 exactly, no stride
parameter needed).

`import ctypes` is safe at module top on any OS; `ctypes.windll` is only
referenced inside function bodies (never at import time), so this module
stays importable on macOS too. `import mss` is deferred into grab_region()
for the same reason (mss is a win32-only dependency, see pyproject.toml).

No permission preflight is needed here, unlike macOS's Screen Recording TCC
gate: Windows has no per-app screen-capture consent prompt for a normal
desktop session, so WindowsScreenCapturer.capture() has no analogue to
ScreenCapturer's check_screen_capture_access() step.
"""

import ctypes

from PIL import Image

from kindle2pdf.models import ScreenRegion

# GetSystemMetrics indices for the virtual screen's bounding box (spans all
# monitors). X/Y may be negative when a secondary monitor is positioned left
# of or above the primary.
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79

# Module-level mss.MSS() instance, created lazily on first grab_region()
# call. Constructing an MSS instance negotiates a capture backend (on
# Windows, GDI device contexts) -- comparatively expensive versus a single
# grab() call -- so it is created once and reused across every page-turn
# capture in a run, rather than per-call.
_mss_instance = None


def bgra_bytes_to_rgb_image(raw: bytes, width: int, height: int) -> Image.Image:
    """Convert raw, tightly-packed BGRA pixel bytes (as produced by mss) into a PIL RGB Image.

    Args:
        raw: Raw pixel bytes, 32 bits/pixel, BGRA byte order, tightly packed
            (stride == width * 4; mss never pads rows, unlike CoreGraphics).
        width: Image width in pixels.
        height: Image height in pixels.

    Returns:
        A fully-decoded PIL Image in "RGB" mode (alpha dropped; screen
        captures are opaque so premultiplication is a no-op at alpha=255).
    """
    rgba_image = Image.frombuffer(
        "RGBA", (width, height), raw, "raw", "BGRA", width * 4, 1
    )
    return rgba_image.convert("RGB")


def validate_region_in_bounds(
    region: ScreenRegion, virtual_bounds: tuple[int, int, int, int]
) -> None:
    """Validate that `region` is fully contained by the virtual screen bounds.

    Args:
        region: Capture area in physical px, virtual-screen coordinates
            (top-left origin of the *virtual* screen, which may itself sit
            at a negative x/y relative to the primary monitor).
        virtual_bounds: (x, y, width, height) of the virtual screen, as
            returned by virtual_screen_bounds().

    Raises:
        ValueError: If `region` is not fully contained by `virtual_bounds`.
            This indicates stale calibration (e.g. a monitor was
            reconfigured, unplugged, or resolution/scaling changed since
            `kindle2pdf calibrate` was last run).
    """
    vx, vy, vwidth, vheight = virtual_bounds
    if (
        region.x >= vx
        and region.y >= vy
        and region.x + region.width <= vx + vwidth
        and region.y + region.height <= vy + vheight
    ):
        return

    raise ValueError(
        f"Region {region} is not fully contained by the virtual screen bounds "
        f"{virtual_bounds}. Displays may have been reconfigured since "
        "calibration; run `kindle2pdf calibrate` again."
    )


def clamp_region_to_bounds(
    region: ScreenRegion, bounds: tuple[int, int, int, int]
) -> ScreenRegion:
    """Clamp a region to the intersection with virtual-screen bounds.

    The DWM extended frame can extend ~1px beyond the virtual screen (a
    window positioned flush to a monitor's edge). When deriving the scan
    region from the live Kindle window, we keep the on-screen portion
    rather than failing the entire capture — mss can only capture pixels
    that are visible, so clamping to the valid on-screen rectangle is the
    only safe path.

    This is used *only* on the auto-derive path (platform_factory.auto_scan_region
    on win32); manual calibration still validates strictly via
    validate_region_in_bounds, preserving stale-calibration detection.

    Args:
        region: Capture area in physical px, virtual-screen coordinates.
        bounds: (x, y, width, height) of the virtual screen, as returned
            by virtual_screen_bounds().

    Returns:
        A new ScreenRegion clamped to the intersection of `region` and `bounds`.

    Raises:
        ValueError: If `region` is entirely outside `bounds` (e.g. the
            window is off-screen).
    """
    bx, by, bwidth, bheight = bounds
    right = bx + bwidth
    bottom = by + bheight

    # Compute the intersection
    left = max(region.x, bx)
    top = max(region.y, by)
    clamped_right = min(region.x + region.width, right)
    clamped_bottom = min(region.y + region.height, bottom)

    # Check if there is any intersection
    if clamped_right <= left or clamped_bottom <= top:
        raise ValueError(
            f"Region {region} is entirely outside the virtual screen bounds {bounds}. "
            "Kindleウィンドウが画面外にあります。"
        )

    return ScreenRegion(
        x=left, y=top, width=clamped_right - left, height=clamped_bottom - top
    )


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Get the virtual screen's bounding box (x, y, width, height), in physical px.

    Returns:
        (x, y, width, height) of the virtual screen (the union of all
        monitors). x/y may be negative.
    """
    x = _get_system_metric(_SM_XVIRTUALSCREEN)
    y = _get_system_metric(_SM_YVIRTUALSCREEN)
    width = _get_system_metric(_SM_CXVIRTUALSCREEN)
    height = _get_system_metric(_SM_CYVIRTUALSCREEN)
    return (x, y, width, height)


def _get_system_metric(index: int) -> int:
    """Thin glue over `GetSystemMetrics`.

    Isolated as its own module-level function (the same pattern
    platform_factory.py uses for its DPI-awareness ctypes calls) so tests
    can monkeypatch this plain module attribute directly, instead of
    reaching into `ctypes.windll.user32` -- which does not exist on
    non-Windows platforms and would break this module's "importable and
    testable on any OS" guarantee if touched from a test.
    """
    return ctypes.windll.user32.GetSystemMetrics(index)


def grab_region(region: ScreenRegion) -> tuple[bytes, int, int]:
    """Capture `region` (physical px, virtual-screen coordinates) via mss.

    Thin glue over `mss.MSS.grab`, isolated so tests can monkeypatch it (or
    inject a fake `mss` module) without touching the real display.

    Args:
        region: Capture area in physical px, virtual-screen coordinates.

    Returns:
        (raw_bgra_bytes, width, height) describing the captured pixels.

    Raises:
        RuntimeError: If mss raises a ScreenShotError, or if the returned
            image's size does not match the requested region (e.g. a DPI or
            display-reconfiguration mismatch), rather than silently
            producing a misaligned image.
    """
    import mss

    global _mss_instance
    if _mss_instance is None:
        _mss_instance = mss.MSS()

    monitor = {
        "left": region.x,
        "top": region.y,
        "width": region.width,
        "height": region.height,
    }
    try:
        shot = _mss_instance.grab(monitor)
    except mss.ScreenShotError as e:
        raise RuntimeError(
            f"mss によるキャプチャに失敗しました（region={region}）: {e}"
        ) from e

    width, height = shot.size
    if (width, height) != (region.width, region.height):
        raise RuntimeError(
            "mss が要求サイズと異なる画像を返しました: "
            f"requested={region.width}x{region.height}, got={width}x{height}"
        )

    return bytes(shot.bgra), width, height


class WindowsScreenCapturer:
    """Captures a screen region into a PIL Image via mss (Windows)."""

    def capture(self, region: ScreenRegion) -> Image.Image:
        """Capture a screen region and return it as an in-memory PIL Image.

        Args:
            region: Capture area in physical px, virtual-screen coordinates.
                Physical (not logical/scaled) px is required, which is why
                platform_factory.bootstrap_platform() sets Per-Monitor-V2 DPI
                awareness before any capture runs.

        Returns:
            PIL Image fully loaded into memory (no temp file is ever
            created).

        Raises:
            ValueError: If `region` is not contained by the virtual screen
                (stale calibration).
            RuntimeError: If the underlying mss capture fails.
        """
        validate_region_in_bounds(region, virtual_screen_bounds())
        raw, width, height = grab_region(region)
        return bgra_bytes_to_rgb_image(raw, width, height)
