"""Screen capture via direct Quartz calls (no subprocess, no temp files).

Replaces the earlier `screencapture` subprocess boundary with a direct
`CGDisplayCreateImageForRect` call: the OS-level boundary is now the Quartz
(pyobjc) API rather than a spawned process. Two pure functions carry the
logic that can be unit tested without touching Quartz:
- `resolve_display` maps a global-coordinate region onto the display that
  contains it, in that display's local coordinate space.
- `bgra_bytes_to_rgb_image` converts a CGImage's raw pixel bytes into a PIL
  Image.

Three thin glue functions wrap the actual Quartz/CoreGraphics calls so tests
can monkeypatch them without invoking the real screen-capture APIs:
`list_displays`, `capture_display_rect`, `check_screen_capture_access`.
"""

from PIL import Image
from Quartz import (
    CGDisplayBounds,
    CGDisplayCreateImageForRect,
    CGGetActiveDisplayList,
    CGImageGetBitmapInfo,
    CGImageGetBitsPerPixel,
    CGImageGetBytesPerRow,
    CGImageGetDataProvider,
    CGImageGetHeight,
    CGImageGetWidth,
    CGDataProviderCopyData,
    CGPreflightScreenCaptureAccess,
    CGRectMake,
    kCGBitmapByteOrder32Little,
    kCGImageAlphaPremultipliedFirst,
)

from kindle2pdf.models import ScreenRegion

# The only bitmap layout this module knows how to decode: 32bpp, little-endian
# byte order, alpha-first-premultiplied. In practice this is what
# CGDisplayCreateImageForRect always produces for on-screen content, but it is
# not part of any documented contract, so capture_display_rect() verifies it
# rather than assuming it and silently producing a color-shifted image.
_EXPECTED_BITS_PER_PIXEL = 32
_EXPECTED_BITMAP_INFO = kCGBitmapByteOrder32Little | kCGImageAlphaPremultipliedFirst

_MAX_DISPLAYS = 32


def resolve_display(
    region: ScreenRegion, displays: list[tuple[int, tuple[int, int, int, int]]]
) -> tuple[int, ScreenRegion]:
    """Resolve which display contains `region` and its display-local rect.

    Args:
        region: Capture area in points (pt), global coordinates (top-left
            origin). May have negative x/y for sub-displays positioned left
            of or above the primary display.
        displays: List of (display_id, (x, y, width, height)) tuples, where
            each bounds tuple is that display's global bounds in pt.

    Returns:
        (display_id, local_rect) for the first display in `displays` whose
        global bounds fully contain `region`. `local_rect` is `region`
        translated into that display's local coordinate space (its own
        top-left origin).

    Raises:
        ValueError: If no display in `displays` fully contains `region`.
            This indicates stale calibration (e.g. a display was
            reconfigured since `kindle2pdf calibrate` was last run).
    """
    for display_id, (dx, dy, dwidth, dheight) in displays:
        if (
            region.x >= dx
            and region.y >= dy
            and region.x + region.width <= dx + dwidth
            and region.y + region.height <= dy + dheight
        ):
            local_rect = ScreenRegion(
                x=region.x - dx,
                y=region.y - dy,
                width=region.width,
                height=region.height,
            )
            return display_id, local_rect

    raise ValueError(
        f"Region {region} is not fully contained by any known display "
        f"({displays}). Displays may have been reconfigured since "
        "calibration; run `kindle2pdf calibrate` again."
    )


def bgra_bytes_to_rgb_image(
    raw: bytes, width: int, height: int, bytes_per_row: int
) -> Image.Image:
    """Convert raw BGRA pixel bytes (as produced by CGImage) into a PIL RGB Image.

    Args:
        raw: Raw pixel bytes, 32 bits/pixel, BGRA byte order (little-endian
            ARGB word, i.e. B,G,R,A per pixel), possibly premultiplied alpha.
        width: Image width in pixels.
        height: Image height in pixels.
        bytes_per_row: Stride of `raw` in bytes. May exceed `width * 4` when
            CoreGraphics pads rows for alignment.

    Returns:
        A fully-decoded PIL Image in "RGB" mode (alpha dropped; screen
        captures are opaque so premultiplication is a no-op at alpha=255).
    """
    rgba_image = Image.frombuffer(
        "RGBA", (width, height), raw, "raw", "BGRA", bytes_per_row, 1
    )
    return rgba_image.convert("RGB")


def list_displays() -> list[tuple[int, tuple[int, int, int, int]]]:
    """List active displays as (display_id, global bounds in pt) tuples.

    Thin glue over `CGGetActiveDisplayList` + `CGDisplayBounds`, isolated so
    tests can monkeypatch it without touching real Quartz APIs.

    Raises:
        RuntimeError: If CGGetActiveDisplayList fails (returns a non-zero error code).
    """
    error_code, display_ids, count = CGGetActiveDisplayList(_MAX_DISPLAYS, None, None)
    if error_code != 0:
        raise RuntimeError(
            f"CGGetActiveDisplayList failed with error code {error_code}; "
            "unable to enumerate displays."
        )
    displays = []
    for display_id in display_ids[:count]:
        bounds = CGDisplayBounds(display_id)
        displays.append(
            (
                display_id,
                (
                    int(bounds.origin.x),
                    int(bounds.origin.y),
                    int(bounds.size.width),
                    int(bounds.size.height),
                ),
            )
        )
    return displays


def capture_display_rect(
    display_id: int, local_rect: ScreenRegion
) -> tuple[bytes, int, int, int]:
    """Capture `local_rect` of `display_id` and return raw BGRA pixel data.

    Thin glue over `CGDisplayCreateImageForRect`, isolated so tests can
    monkeypatch it without touching real Quartz APIs.

    Args:
        display_id: Target display, as returned by `list_displays`.
        local_rect: Capture area in that display's local coordinate space.

    Returns:
        (raw_bytes, width, height, bytes_per_row) describing the captured
        pixels.

    Raises:
        RuntimeError: If CGDisplayCreateImageForRect fails to produce an
            image, or if the image's bitmap layout is not the expected 32bpp
            BGRA little-endian premultiplied-first format (rather than
            silently returning a color-shifted image).
    """
    cg_rect = CGRectMake(
        local_rect.x, local_rect.y, local_rect.width, local_rect.height
    )
    cg_image = CGDisplayCreateImageForRect(display_id, cg_rect)
    if cg_image is None:
        raise RuntimeError(
            f"CGDisplayCreateImageForRect returned no image for display "
            f"{display_id}, rect {local_rect}"
        )

    bits_per_pixel = CGImageGetBitsPerPixel(cg_image)
    bitmap_info = CGImageGetBitmapInfo(cg_image)
    if (
        bits_per_pixel != _EXPECTED_BITS_PER_PIXEL
        or bitmap_info != _EXPECTED_BITMAP_INFO
    ):
        raise RuntimeError(
            f"Unexpected CGImage bitmap layout: bits_per_pixel={bits_per_pixel}, "
            f"bitmap_info={bitmap_info} (expected {_EXPECTED_BITS_PER_PIXEL} bpp, "
            f"bitmap_info={_EXPECTED_BITMAP_INFO}); refusing to decode to avoid a "
            "color-corrupted image"
        )

    width = CGImageGetWidth(cg_image)
    height = CGImageGetHeight(cg_image)
    bytes_per_row = CGImageGetBytesPerRow(cg_image)
    provider = CGImageGetDataProvider(cg_image)
    raw = bytes(CGDataProviderCopyData(provider))

    return raw, width, height, bytes_per_row


def check_screen_capture_access() -> bool:
    """Return whether this process currently holds Screen Recording permission.

    Thin glue over `CGPreflightScreenCaptureAccess`, isolated so tests can
    monkeypatch it without touching real Quartz APIs.
    """
    return bool(CGPreflightScreenCaptureAccess())


class ScreenCapturer:
    """Captures a screen region into a PIL Image via direct Quartz calls."""

    def __init__(self) -> None:
        """Initialize ScreenCapturer. Access is preflighted lazily on first capture()."""
        self._access_granted: bool | None = None

    def capture(self, region: ScreenRegion) -> Image.Image:
        """Capture a screen region and return it as an in-memory PIL Image.

        IMPORTANT: the returned image's pixel dimensions do not necessarily
        match `region`'s pt dimensions. On Retina displays, the display's
        backing store is sampled at its backing scale, so px size = pt size x
        backing_scale (e.g. a 2x scale factor doubles both dimensions).
        Downstream OCR and any px->pt conversion must use the returned
        image's actual `.size`, not the input region, as the pixel basis.

        Args:
            region: Capture area in points (pt), global coordinates.

        Returns:
            PIL Image fully loaded into memory (no temp file is ever
            created).

        Raises:
            RuntimeError: If Screen Recording access has not been granted,
                or if the underlying Quartz capture fails.
            ValueError: If `region` is not contained by any known display
                (stale calibration).
        """
        if self._access_granted is None:
            self._access_granted = check_screen_capture_access()
        if not self._access_granted:
            raise RuntimeError(
                "Screen Recording permission has not been granted to this "
                "terminal/process. Open System Settings -> Privacy & "
                "Security -> Screen Recording and enable access for the "
                "terminal application running kindle2pdf, then restart it."
            )

        display_id, local_rect = resolve_display(region, list_displays())
        raw, width, height, bytes_per_row = capture_display_rect(display_id, local_rect)
        return bgra_bytes_to_rgb_image(raw, width, height, bytes_per_row)
