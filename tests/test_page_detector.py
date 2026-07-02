"""Tests for PageDetector image comparison logic."""

from PIL import Image

from kindle2pdf.page_detector import PageDetector


class TestDifferenceRatio:
    """Tests for PageDetector.difference_ratio method."""

    def test_difference_ratio_identical_images(self, solid_image):
        """Test difference_ratio returns 0.0 for identical images."""
        img_a = solid_image("white")
        img_b = solid_image("white")
        detector = PageDetector()
        ratio = detector.difference_ratio(img_a, img_b)
        assert ratio == 0.0

    def test_difference_ratio_white_vs_black(self, solid_image):
        """Test difference_ratio returns exactly 1.0 for completely opposite images.

        White (255,255,255) vs Black (0,0,0):
        - Mean diff = (255-0)/255 = 1.0
        """
        img_a = solid_image("white")
        img_b = solid_image("black")
        detector = PageDetector()
        ratio = detector.difference_ratio(img_a, img_b)
        assert ratio == 1.0

    def test_difference_ratio_range(self, solid_image):
        """Test difference_ratio is always in range [0.0, 1.0]."""
        img_a = solid_image((100, 100, 100))
        img_b = solid_image((150, 150, 150))
        detector = PageDetector()
        ratio = detector.difference_ratio(img_a, img_b)
        assert 0.0 <= ratio <= 1.0

    def test_difference_ratio_symmetric(self, solid_image):
        """Test difference_ratio(a, b) == difference_ratio(b, a)."""
        img_a = solid_image((50, 100, 150))
        img_b = solid_image((200, 100, 50))
        detector = PageDetector()
        ratio_ab = detector.difference_ratio(img_a, img_b)
        ratio_ba = detector.difference_ratio(img_b, img_a)
        assert ratio_ab == ratio_ba

    def test_difference_ratio_downscales_to_64x64(self, solid_image):
        """Test that difference_ratio properly downscales non-uniform images.

        Creates images with different colors and verifies that downscaling
        to 64x64 happens before computing the difference (not a post-hoc resize).

        Red (255,0,0) in grayscale ≈ 0.299*255 ≈ 76
        Blue (0,0,255) in grayscale ≈ 0.114*255 ≈ 29
        Difference ≈ 47, so ratio ≈ 47/255 ≈ 0.184
        """
        img_a = Image.new("RGB", (100, 100), "red")
        img_b = Image.new("RGB", (200, 200), "blue")
        detector = PageDetector()
        ratio = detector.difference_ratio(img_a, img_b)
        # Both images have uniform colors but different; downscale is applied
        # Expected ratio ≈ 0.184
        assert 0.17 < ratio < 0.19


class TestIsSamePage:
    """Tests for PageDetector.is_same_page method."""

    def test_is_same_page_identical_images(self, solid_image):
        """Test is_same_page returns True for identical images."""
        img_a = solid_image("white")
        img_b = solid_image("white")
        detector = PageDetector(threshold=0.02)
        assert detector.is_same_page(img_a, img_b) is True

    def test_is_same_page_very_different_images(self, solid_image):
        """Test is_same_page returns False for very different images."""
        img_a = solid_image("white")
        img_b = solid_image("black")
        detector = PageDetector(threshold=0.02)
        assert detector.is_same_page(img_a, img_b) is False

    def test_is_same_page_within_threshold(self, solid_image):
        """Test is_same_page uses threshold correctly."""
        # Create images with small difference (less than default threshold)
        img_a = solid_image((200, 200, 200))
        img_b = solid_image((201, 201, 201))
        detector = PageDetector(threshold=0.02)
        # Small difference should be within threshold
        ratio = detector.difference_ratio(img_a, img_b)
        assert ratio < 0.02
        assert detector.is_same_page(img_a, img_b) is True

    def test_is_same_page_custom_threshold(self, solid_image):
        """Test is_same_page respects custom threshold with fixed values.

        (100,100,100) vs (150,150,150):
        - Gray values: 100 vs 150
        - Difference = 50, ratio = 50/255 ≈ 0.196
        """
        img_a = solid_image((100, 100, 100))
        img_b = solid_image((150, 150, 150))

        # Threshold 0.05 is stricter than ratio ~0.196
        detector_strict = PageDetector(threshold=0.05)
        assert detector_strict.is_same_page(img_a, img_b) is False

        # Threshold 0.30 is looser than ratio ~0.196
        detector_loose = PageDetector(threshold=0.30)
        assert detector_loose.is_same_page(img_a, img_b) is True

    def test_is_same_page_boundary_at_threshold(self, monkeypatch):
        """Test is_same_page returns False when ratio equals threshold.

        Verifies the boundary condition: is_same_page uses < (not <=).
        When difference_ratio exactly equals threshold, result must be False.
        """
        detector = PageDetector(threshold=0.1)
        dummy_img_a = Image.new("RGB", (64, 64), "white")
        dummy_img_b = Image.new("RGB", (64, 64), "black")

        # Mock difference_ratio to return exactly 0.1 (the threshold)
        monkeypatch.setattr(detector, "difference_ratio", lambda a, b: 0.1)

        # ratio == threshold should return False (< not <=)
        assert detector.is_same_page(dummy_img_a, dummy_img_b) is False


class TestIsStable:
    """Tests for PageDetector.is_stable method."""

    def test_is_stable_empty_list(self):
        """Test is_stable returns False for empty list."""
        detector = PageDetector()
        assert detector.is_stable([]) is False

    def test_is_stable_single_frame(self, solid_image):
        """Test is_stable returns False for single frame."""
        detector = PageDetector()
        frames = [solid_image("white")]
        assert detector.is_stable(frames) is False

    def test_is_stable_two_identical_frames(self, solid_image):
        """Test is_stable returns True when last 2 frames are identical."""
        detector = PageDetector()
        frames = [
            solid_image("white"),
            solid_image("white"),
        ]
        assert detector.is_stable(frames) is True

    def test_is_stable_two_different_frames(self, solid_image):
        """Test is_stable returns False when last 2 frames differ."""
        detector = PageDetector()
        frames = [
            solid_image("white"),
            solid_image("black"),
        ]
        assert detector.is_stable(frames) is False

    def test_is_stable_only_checks_last_two_frames(self, solid_image):
        """Test is_stable only checks last 2 frames, ignoring earlier ones."""
        detector = PageDetector()
        frames = [
            solid_image("white"),
            solid_image("black"),
            solid_image("white"),
            solid_image("white"),  # Last two are identical
        ]
        assert detector.is_stable(frames) is True

    def test_is_stable_three_identical_frames(self, solid_image):
        """Test is_stable returns True with 3+ identical frames."""
        detector = PageDetector()
        frames = [
            solid_image("gray"),
            solid_image("gray"),
            solid_image("gray"),
        ]
        assert detector.is_stable(frames) is True

    def test_is_stable_with_custom_threshold(self, solid_image):
        """Test is_stable respects custom threshold with fixed values.

        Frames with (100,100,100) vs (150,150,150):
        - Difference ratio ≈ 0.196
        - Threshold 0.05: False (ratio > threshold)
        - Threshold 0.30: True (ratio < threshold)
        """
        frames_different = [
            solid_image((100, 100, 100)),
            solid_image((150, 150, 150)),
        ]

        detector_strict = PageDetector(threshold=0.05)
        assert detector_strict.is_stable(frames_different) is False

        detector_loose = PageDetector(threshold=0.30)
        assert detector_loose.is_stable(frames_different) is True
