"""Image-based page detection for Kindle screenshots.

Provides pure logic for determining if two frames represent the same page
and detecting stable animation states through pixel difference analysis.
"""

from PIL import Image, ImageChops

# Grayscale downsampling target before diffing. Whole-image mean-of-diff
# dilutes a real but localized text change on margin-heavy pages below the
# default threshold (see difference_ratio docstring); 128x128 keeps enough
# detail for the tile grid below to still isolate that change.
_DOWNSCALE_SIZE = 128

# Tile grid the diff image is reduced to before taking the max. Each tile
# covers a (_DOWNSCALE_SIZE / _TILE_GRID)x(...) block of the downscaled
# image; _DOWNSCALE_SIZE must stay a multiple of _TILE_GRID so BOX-filter
# resizing averages exact, non-overlapping blocks (128/16 = 8x8 px/tile).
_TILE_GRID = 16


class PageDetector:
    """Detects page equality and animation stability via image comparison.

    Uses 128x128 grayscale downsampling followed by a max-of-tile-means
    difference metric (see difference_ratio) to compare frames with a
    configurable threshold.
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

        Both images are downscaled to 128x128 and converted to grayscale
        ("L" mode). The pixel-wise absolute difference is then reduced to a
        _TILE_GRID x _TILE_GRID grid of tile-average differences (via a BOX
        filter, so each tile is an exact block mean), and the ratio is the
        *maximum* tile average / 255.0.

        Taking the max (instead of the whole-image mean) matters for
        margin-heavy book pages: a single line of text changing between two
        otherwise-blank pages is a real page turn, but its contribution to
        a whole-image mean gets diluted by the surrounding margin and can
        fall below a typical threshold. The worst (most different) tile is
        not diluted this way, so it still exceeds the threshold.

        Args:
            a: First PIL Image (any mode/size).
            b: Second PIL Image (any mode/size).

        Returns:
            Difference ratio in range [0.0, 1.0].
            0.0 = identical, 1.0 = maximum difference.
        """
        # Downscale to a fixed size and convert to grayscale.
        img_a_resized = a.resize(
            (_DOWNSCALE_SIZE, _DOWNSCALE_SIZE), Image.Resampling.LANCZOS
        ).convert("L")
        img_b_resized = b.resize(
            (_DOWNSCALE_SIZE, _DOWNSCALE_SIZE), Image.Resampling.LANCZOS
        ).convert("L")

        # Compute absolute difference.
        diff = ImageChops.difference(img_a_resized, img_b_resized)

        # Reduce to a tile grid of average differences (BOX = exact block
        # mean since _DOWNSCALE_SIZE is a multiple of _TILE_GRID), then take
        # the worst tile.
        tiles = diff.resize((_TILE_GRID, _TILE_GRID), Image.Resampling.BOX)
        max_tile_diff = max(tiles.get_flattened_data())

        # Normalize to [0.0, 1.0]
        ratio = max_tile_diff / 255.0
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
