"""Shared fixtures for kindle2pdf tests."""

import pytest
from PIL import Image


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
