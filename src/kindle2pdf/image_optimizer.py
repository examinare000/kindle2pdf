"""Image optimizer for raster layer processing."""

import io
from PIL import Image

from kindle2pdf.models import OptimizeConfig


class ImageOptimizer:
    """Optimizes raster image layers for PDF embedding.

    Handles display-layer raster optimization only: scaling, grayscale
    conversion, and JPEG compression. Does not modify text layer
    coordinates or bounding boxes.
    """

    def to_bytes(
        self,
        img: Image.Image,
        config: OptimizeConfig,
    ) -> tuple[bytes, str]:
        """Encode image to bytes with optional optimization.

        Args:
            img: PIL Image object to encode
            config: Optimization configuration

        Returns:
            Tuple of (encoded bytes, format string). Format is "PNG" or "JPEG".

        Raises:
            ValueError: If jpeg_quality is out of valid range (1-100) when
                       optimization is enabled.
        """
        if not config.enabled:
            # Disabled: return lossless PNG at original size
            return self._encode_png_lossless(img)

        # Enabled: apply transformations and encode as JPEG
        # Validate jpeg_quality first
        if config.jpeg_quality < 1 or config.jpeg_quality > 100:
            raise ValueError(
                f"jpeg_quality must be in range [1, 100], got {config.jpeg_quality}"
            )

        # Apply transformations
        optimized = img

        # Scale if max_width is specified and image exceeds it
        if config.max_width is not None and optimized.width > config.max_width:
            optimized = self._scale_to_max_width(optimized, config.max_width)

        # Convert to grayscale if requested
        if config.grayscale:
            optimized = optimized.convert("L")

        # Encode as JPEG
        return self._encode_jpeg(optimized, config.jpeg_quality)

    def _encode_png_lossless(self, img: Image.Image) -> tuple[bytes, str]:
        """Encode image as lossless PNG at original size.

        Args:
            img: PIL Image to encode

        Returns:
            Tuple of (PNG bytes, "PNG")
        """
        output = io.BytesIO()
        img.save(output, format="PNG")
        return output.getvalue(), "PNG"

    def _scale_to_max_width(
        self,
        img: Image.Image,
        max_width: int,
    ) -> Image.Image:
        """Scale image to max width while maintaining aspect ratio.

        Does not upscale if image is smaller than max_width.

        Args:
            img: PIL Image to scale
            max_width: Maximum width in pixels

        Returns:
            Scaled PIL Image (or original if smaller than max_width)
        """
        if img.width <= max_width:
            return img

        # Calculate new height maintaining aspect ratio
        new_height = int(img.height * (max_width / img.width))
        return img.resize((max_width, new_height), Image.Resampling.LANCZOS)

    def _encode_jpeg(
        self,
        img: Image.Image,
        quality: int,
    ) -> tuple[bytes, str]:
        """Encode image as JPEG with specified quality.

        Converts to RGB if necessary (JPEG doesn't support other modes).

        Args:
            img: PIL Image to encode
            quality: JPEG quality (1-100)

        Returns:
            Tuple of (JPEG bytes, "JPEG")
        """
        # Ensure image is in a JPEG-compatible mode
        if img.mode not in ("RGB", "L"):
            if img.mode == "RGBA":
                # Convert RGBA to RGB by adding white background
                # Alpha channel is guaranteed to exist in RGBA mode
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.split()[3])
                img = background
            else:
                img = img.convert("RGB")

        output = io.BytesIO()
        img.save(output, format="JPEG", quality=quality)
        return output.getvalue(), "JPEG"
