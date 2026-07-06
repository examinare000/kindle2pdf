"""Image-based page detection for Kindle screenshots.

Provides pure logic for determining if two frames represent the same page
and detecting stable animation states through pixel difference analysis.
"""

from PIL import Image, ImageChops, ImageStat


class PageDetector:
    """Detects page equality and animation stability via image comparison.

    Uses 64x64 grayscale downsampling and mean absolute difference
    to compare frames with a configurable threshold.
    """

    def __init__(self, threshold: float = 0.02) -> None:
        """Initialize PageDetector.

        Args:
            threshold: Ratio (0.0-1.0) below which images are considered identical.
                      Defaults to 0.02 (2% difference).
        """
        self.threshold = threshold

    def difference_ratio(self, a: Image.Image, b: Image.Image) -> float:
        """Compute normalized difference ratio between two images.

        Both images are downscaled to 64x64 and converted to grayscale ("L" mode).
        Difference is computed as mean absolute difference / 255.0.

        Args:
            a: First PIL Image (any mode/size).
            b: Second PIL Image (any mode/size).

        Returns:
            Difference ratio in range [0.0, 1.0].
            0.0 = identical, 1.0 = maximum difference.
        """
        # Downscale to 64x64 and convert to grayscale
        img_a_resized = a.resize((64, 64), Image.Resampling.LANCZOS).convert("L")
        img_b_resized = b.resize((64, 64), Image.Resampling.LANCZOS).convert("L")

        # Compute absolute difference
        diff = ImageChops.difference(img_a_resized, img_b_resized)

        # Get mean of difference
        stat = ImageStat.Stat(diff)
        mean_diff = stat.mean[0]  # Grayscale has single channel

        # Normalize to [0.0, 1.0]
        ratio = mean_diff / 255.0
        return ratio

    def is_same_page(self, a: Image.Image, b: Image.Image) -> bool:
        """Check if two frames represent the same page.

        Args:
            a: First PIL Image.
            b: Second PIL Image.

        Returns:
            True if difference_ratio is below threshold, False otherwise.
        """
        return self.difference_ratio(a, b) < self.threshold

    def is_stable(self, frames: list[Image.Image]) -> bool:
        """Check if animation has stabilized (last 2 frames identical).

        Stability is detected when the most recent two frames are the same page.
        This indicates that the animation has completed and the page is fully
        rendered.

        Args:
            frames: List of PIL Images representing frame sequence.
                   Order: oldest → newest.

        Returns:
            True if frames has 2+ elements and last 2 are identical page,
            False otherwise.
        """
        if len(frames) < 2:
            return False

        # Check if last two frames (most recent) are the same page
        return self.is_same_page(frames[-2], frames[-1])
