"""Shared fixtures for kindle2pdf tests."""

import pytest
from PIL import Image, ImageDraw


@pytest.fixture
def solid_image():
    """Factory fixture to create solid-color PIL images."""
    def _create(color: tuple[int, int, int] | str, size: tuple[int, int] = (64, 64)) -> Image.Image:
        """Create a PIL Image with a solid color.

        Args:
            color: RGB tuple (r, g, b) where each is 0-255, or color name string like 'white', 'black'
            size: (width, height) tuple

        Returns:
            PIL Image in RGB mode
        """
        return Image.new("RGB", size, color)

    return _create


@pytest.fixture
def text_page_image():
    """Factory fixture to create margin-heavy pseudo book page images.

    Simulates a Kindle page as a solid background with a handful of thin
    horizontal bars standing in for text lines (drawn with ImageDraw, so
    content is deterministic and font-independent) plus an optional small
    rectangle standing in for a page-number block near the bottom edge.
    """
    def _create(
        size: tuple[int, int] = (600, 800),
        bg: tuple[int, int, int] | str = (255, 255, 255),
        bar_color: tuple[int, int, int] | str = (0, 0, 0),
        bars: list[int] | None = None,
        bar_x: int = 100,
        bar_width: int = 400,
        bar_height: int = 20,
        page_number_block: tuple[int, int, int, int] | None = None,
    ) -> Image.Image:
        """Create a margin-heavy page image with a few text-line bars.

        Args:
            size: (width, height) of the page.
            bg: Background (margin) color.
            bar_color: Color used for text-line bars and the page-number block.
            bars: Y-coordinates for each text-line bar's top edge. Empty/None
                means no text lines (all margin).
            bar_x: Left edge shared by every bar.
            bar_width: Width shared by every bar.
            bar_height: Height shared by every bar.
            page_number_block: Optional (x, y, width, height) rectangle drawn
                near the page edge to simulate a page-number stamp.

        Returns:
            PIL Image in RGB mode.
        """
        img = Image.new("RGB", size, bg)
        draw = ImageDraw.Draw(img)
        for y in bars or []:
            draw.rectangle([bar_x, y, bar_x + bar_width, y + bar_height], fill=bar_color)
        if page_number_block is not None:
            px, py, pw, ph = page_number_block
            draw.rectangle([px, py, px + pw, py + ph], fill=bar_color)
        return img

    return _create


@pytest.fixture
def perturb_pixels():
    """Factory fixture that applies a tiny, deterministic per-pixel offset.

    Used to simulate capture-to-capture sensor/compression noise (a few
    pixels nudged by a small delta) without introducing randomness into the
    test suite -- the perturbed coordinates are fixed, not sampled.
    """
    def _create(
        image: Image.Image,
        positions: list[tuple[int, int]],
        delta: int = 2,
    ) -> Image.Image:
        """Return a copy of `image` with each of `positions` shifted by `delta`.

        Args:
            image: Source image (not mutated).
            positions: (x, y) pixel coordinates to perturb.
            delta: Amount added to each RGB channel (clamped to 255).

        Returns:
            A new PIL Image, same mode/size, with the given pixels nudged.
        """
        perturbed = image.copy()
        for x, y in positions:
            r, g, b = perturbed.getpixel((x, y))
            perturbed.putpixel(
                (x, y), (min(255, r + delta), min(255, g + delta), min(255, b + delta))
            )
        return perturbed

    return _create


@pytest.fixture
def perturb_region_uniform():
    """Factory fixture that applies a uniform value shift to a rectangular region.

    Used to simulate spatial clustering of small noise (e.g., a block of
    pixels with slight color drift) or localized content change within a
    specific area of the image.
    """
    def _create(
        image: Image.Image,
        region: tuple[int, int, int, int],
        delta: int = 2,
    ) -> Image.Image:
        """Return a copy with a rectangular region shifted by `delta`.

        Args:
            image: Source image (not mutated).
            region: (x_start, y_start, x_end, y_end) boundary of region.
            delta: Amount added to each RGB channel (clamped to 0-255).

        Returns:
            A new PIL Image with the region's pixels nudged uniformly.
        """
        perturbed = image.copy()
        x_start, y_start, x_end, y_end = region
        for y in range(y_start, y_end):
            for x in range(x_start, x_end):
                r, g, b = perturbed.getpixel((x, y))
                perturbed.putpixel(
                    (x, y),
                    (min(255, r + delta), min(255, g + delta), min(255, b + delta)),
                )
        return perturbed

    return _create
