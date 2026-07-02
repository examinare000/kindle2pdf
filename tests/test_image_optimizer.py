"""Tests for ImageOptimizer."""

import io
import pytest
from PIL import Image

from kindle2pdf.image_optimizer import ImageOptimizer
from kindle2pdf.models import OptimizeConfig


class TestImageOptimizerDisabled:
    """Tests for ImageOptimizer with optimization disabled."""

    def test_disabled_returns_png_format(self, solid_image) -> None:
        """When enabled=False, always return PNG format."""
        img = solid_image((255, 0, 0), (100, 100))
        config = OptimizeConfig(enabled=False)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)

        assert fmt == "PNG"
        assert isinstance(data, bytes)
        assert len(data) > 0

    def test_disabled_preserves_size(self, solid_image) -> None:
        """When enabled=False, original size is preserved."""
        original_size = (120, 80)
        img = solid_image((100, 150, 200), original_size)
        config = OptimizeConfig(enabled=False)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)

        # Decode and verify size
        decoded = Image.open(io.BytesIO(data))
        assert decoded.size == original_size

    def test_disabled_is_lossless(self, solid_image) -> None:
        """When enabled=False, PNG encoding is lossless (no compression artifacts)."""
        # Create an image with specific pixel values
        img = solid_image((75, 150, 225), (50, 50))
        config = OptimizeConfig(enabled=False)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # Verify pixel values are preserved
        assert decoded.mode == "RGB"
        pixel = decoded.getpixel((0, 0))
        assert pixel == (75, 150, 225)


class TestImageOptimizerEnabledWithMaxWidth:
    """Tests for ImageOptimizer with max_width scaling."""

    def test_enabled_scales_down_when_exceeds_max_width(self, solid_image) -> None:
        """When max_width is set and width exceeds it, image is scaled down."""
        original = (300, 200)
        img = solid_image((255, 0, 0), original)
        config = OptimizeConfig(enabled=True, max_width=150)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        assert decoded.size[0] == 150  # Width should be max_width
        assert decoded.size[0] <= original[0]

    def test_enabled_maintains_aspect_ratio(self, solid_image) -> None:
        """When scaling, aspect ratio is maintained."""
        original_w, original_h = 400, 200
        img = solid_image((0, 255, 0), (original_w, original_h))
        config = OptimizeConfig(enabled=True, max_width=100)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # Width should be 100
        assert decoded.size[0] == 100
        # Height should be proportionally scaled: 200 * (100/400) = 50
        assert decoded.size[1] == 50

    def test_enabled_does_not_upscale(self, solid_image) -> None:
        """When width <= max_width, image is not upscaled."""
        original = (80, 60)
        img = solid_image((0, 0, 255), original)
        config = OptimizeConfig(enabled=True, max_width=200)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # Size should remain unchanged
        assert decoded.size == original

    def test_enabled_no_max_width_does_not_upscale(self, solid_image) -> None:
        """When max_width is None and enabled=True, size is not changed."""
        original = (100, 100)
        img = solid_image((128, 128, 128), original)
        config = OptimizeConfig(enabled=True, max_width=None)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        assert decoded.size == original

    def test_enabled_handles_non_divisible_scaling(self, solid_image) -> None:
        """Aspect ratio calculation uses int() truncation for non-divisible heights."""
        # 300x200 → max_width=100: height should be int(200 * 100/300) = int(66.67) = 66
        original_w, original_h = 300, 200
        img = solid_image((200, 100, 50), (original_w, original_h))
        config = OptimizeConfig(enabled=True, max_width=100)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        assert decoded.size[0] == 100
        # Height is int(200 * 100/300) = 66
        expected_height = int(original_h * (100 / original_w))
        assert decoded.size[1] == expected_height

    def test_enabled_handles_non_divisible_scaling_small_max_width(self, solid_image) -> None:
        """Aspect ratio calculation with small max_width (high reduction ratio)."""
        # 101x50 → max_width=50: height should be int(50 * 50/101) = int(24.75) = 24
        original_w, original_h = 101, 50
        img = solid_image((100, 150, 200), (original_w, original_h))
        config = OptimizeConfig(enabled=True, max_width=50)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        assert decoded.size[0] == 50
        expected_height = int(original_h * (50 / original_w))
        assert decoded.size[1] == expected_height


class TestImageOptimizerGrayscale:
    """Tests for ImageOptimizer with grayscale conversion."""

    def test_enabled_with_grayscale_converts_to_l_mode(self, solid_image) -> None:
        """When grayscale=True, output image mode is 'L'."""
        img = solid_image((200, 100, 50), (100, 100))
        config = OptimizeConfig(enabled=True, grayscale=True)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        assert decoded.mode == "L"

    def test_enabled_without_grayscale_preserves_rgb(self, solid_image) -> None:
        """When grayscale=False, output image mode is 'RGB'."""
        img = solid_image((200, 100, 50), (100, 100))
        config = OptimizeConfig(enabled=True, grayscale=False)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # With grayscale=False, JPEG output should be RGB (not L)
        assert decoded.mode == "RGB"


class TestImageOptimizerRgba:
    """Tests for ImageOptimizer with RGBA input."""

    def test_rgba_converted_to_rgb(self) -> None:
        """RGBA images are converted to RGB for JPEG output."""
        # Create RGBA image directly
        img = Image.new("RGBA", (50, 50), (10, 20, 30, 128))
        config = OptimizeConfig(enabled=True)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # Should be converted to RGB and encoded as JPEG
        assert decoded.mode == "RGB"
        assert fmt == "JPEG"


class TestImageOptimizerJpeg:
    """Tests for ImageOptimizer JPEG format."""

    def test_enabled_returns_jpeg_format(self, solid_image) -> None:
        """When enabled=True, JPEG format is returned."""
        img = solid_image((255, 128, 0), (100, 100))
        config = OptimizeConfig(enabled=True)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)

        assert fmt == "JPEG"

    def test_jpeg_quality_default(self, solid_image) -> None:
        """JPEG quality parameter is used (default 80)."""
        img = solid_image((100, 100, 100), (200, 200))
        config = OptimizeConfig(enabled=True, jpeg_quality=80)
        optimizer = ImageOptimizer()

        data, _ = optimizer.to_bytes(img, config)

        # Verify it's valid JPEG by opening
        decoded = Image.open(io.BytesIO(data))
        assert decoded.format in ("JPEG", None)  # PIL might not always report format

    def test_jpeg_quality_validation_lower_bound(self, solid_image) -> None:
        """JPEG quality < 1 raises ValueError."""
        img = solid_image((100, 100, 100), (100, 100))
        config = OptimizeConfig(enabled=True, jpeg_quality=0)
        optimizer = ImageOptimizer()

        with pytest.raises(ValueError):
            optimizer.to_bytes(img, config)

    def test_jpeg_quality_validation_upper_bound(self, solid_image) -> None:
        """JPEG quality > 100 raises ValueError."""
        img = solid_image((100, 100, 100), (100, 100))
        config = OptimizeConfig(enabled=True, jpeg_quality=101)
        optimizer = ImageOptimizer()

        with pytest.raises(ValueError):
            optimizer.to_bytes(img, config)

    def test_jpeg_quality_valid_boundaries(self, solid_image) -> None:
        """JPEG quality 1 and 100 are valid."""
        img = solid_image((100, 100, 100), (100, 100))
        optimizer = ImageOptimizer()

        # Test quality=1
        config_low = OptimizeConfig(enabled=True, jpeg_quality=1)
        data_low, fmt_low = optimizer.to_bytes(img, config_low)
        assert fmt_low == "JPEG"
        assert isinstance(data_low, bytes)

        # Test quality=100
        config_high = OptimizeConfig(enabled=True, jpeg_quality=100)
        data_high, fmt_high = optimizer.to_bytes(img, config_high)
        assert fmt_high == "JPEG"
        assert isinstance(data_high, bytes)


class TestImageOptimizerCombinations:
    """Tests for ImageOptimizer with combined options."""

    def test_enabled_max_width_and_grayscale(self, solid_image) -> None:
        """When max_width and grayscale are both set, both apply."""
        img = solid_image((255, 100, 50), (400, 200))
        config = OptimizeConfig(enabled=True, max_width=100, grayscale=True)
        optimizer = ImageOptimizer()

        data, fmt = optimizer.to_bytes(img, config)
        decoded = Image.open(io.BytesIO(data))

        # Both transformations should apply
        assert decoded.size[0] == 100
        assert decoded.mode == "L"
        assert fmt == "JPEG"

    def test_returns_bytes_and_string_tuple(self, solid_image) -> None:
        """Return value is always a tuple of (bytes, str)."""
        img = solid_image((100, 100, 100), (100, 100))
        config = OptimizeConfig(enabled=True)
        optimizer = ImageOptimizer()

        result = optimizer.to_bytes(img, config)

        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], bytes)
        assert isinstance(result[1], str)
