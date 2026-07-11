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

    def test_difference_ratio_downscales_to_128x128(self, solid_image):
        """Test that difference_ratio properly downscales non-uniform images.

        Creates images with different colors and verifies that downscaling
        to 128x128 happens before computing the difference (not a post-hoc resize).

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


class TestMarginHeavyPageDetection:
    """Regression coverage for the bug where a large-margin page's text
    change gets diluted by whole-image mean averaging, causing a real page
    turn to be misclassified as "same page" (see ADR/CLAUDE.md task brief).
    difference_ratio must instead reflect the worst (max) tile difference.
    """

    def test_margin_heavy_page_with_moved_text_line_is_not_same_page(
        self, text_page_image
    ):
        """Core bug repro: two ~98%-margin pages whose only content is a
        single text-line bar that is present on one page and absent on the
        other. Under the old whole-image-mean metric this text change was
        diluted below the default 0.02 threshold (ratio ~0.018), so the
        orchestrator mistook a real page turn for the end of the book. The
        tile-max metric must catch this and report "not same page".
        """
        page_with_line = text_page_image(bars=[700])
        page_without_line = text_page_image(bars=[])
        detector = PageDetector(threshold=0.02)

        assert detector.is_same_page(page_with_line, page_without_line) is False

    def test_identical_margin_heavy_pages_have_zero_difference(self, text_page_image):
        """Two renders of the exact same margin-heavy page must be judged
        identical (ratio == 0.0), same as any other identical-image case."""
        page_a = text_page_image(bars=[700])
        page_b = text_page_image(bars=[700])
        detector = PageDetector(threshold=0.02)

        assert detector.difference_ratio(page_a, page_b) == 0.0
        assert detector.is_same_page(page_a, page_b) is True

    def test_tiny_capture_noise_does_not_trigger_false_page_change(
        self, text_page_image, perturb_pixels
    ):
        """A handful of pixels nudged by +/-2 (simulating capture noise, not
        a real content change) must not push the tile-max ratio over the
        threshold -- the fix must not become over-sensitive."""
        page = text_page_image(bars=[700])
        noisy_page = perturb_pixels(
            page, positions=[(10, 10), (50, 50), (300, 400), (590, 790), (20, 780)]
        )
        detector = PageDetector(threshold=0.02)

        assert detector.is_same_page(page, noisy_page) is True

    def test_clustered_subtle_noise_within_tile_same_page(
        self, text_page_image, perturb_region_uniform
    ):
        """Spatially clustered low-amplitude noise (~±3) in a small region
        (40x50px block, roughly one tile equivalent) must not trigger a
        false page change. This validates the new tile-max metric is not
        over-sensitive to uniform drift in a single tile.

        The test creates two images: one with a text bar at y=700, and a
        variant where a 40x50 block at (280, 300) has all pixels shifted
        by +3 (simulating slight camera noise or color shift within that
        region). The max-tile metric should still see them as the same page.

        Measured ratio: 0.000000 (LANCZOS downscaling dilutes the low-amplitude
        noise to below detection threshold in all tiles).
        """
        page = text_page_image(bars=[700])
        # Perturb a 40x50px region with a uniform +3 delta (subtle, uniform shift)
        noisy_page = perturb_region_uniform(
            page, region=(280, 300, 320, 350), delta=3
        )
        detector = PageDetector(threshold=0.02)

        # Measure the actual ratio for documentation
        ratio = detector.difference_ratio(page, noisy_page)
        # Should remain below threshold (0.02)
        assert ratio < 0.02, (
            f"Clustered subtle noise unexpectedly triggered ratio={ratio:.6f} > 0.02. "
            "The tile-max metric may be over-sensitive to uniform drift."
        )

        assert detector.is_same_page(page, noisy_page) is True

    def test_clustered_visible_change_is_not_same_page(
        self, text_page_image, perturb_region_uniform
    ):
        """A spatially localized but high-amplitude change (±50 to a 40x50
        region) is a real content change and must be detected, confirming the
        tile-max metric's design intent: catch real local changes without
        over-reacting to global noise.

        This is NOT an over-sensitivity bug; it is the intended behavior. The
        tile-max metric deliberately isolates changes in a single tile so that
        margin-heavy pages with tiny text changes are not diluted below the
        threshold by surrounding white space."""
        # Use a gray background (150) so that ±50 variation produces a real change.
        # This ensures the clamping logic doesn't mask the test intent.
        page = text_page_image(bg=(150, 150, 150), bars=[700])
        # High-amplitude shift: +50 to every pixel in region (280, 300, 320, 350)
        changed_page = perturb_region_uniform(
            page, region=(280, 300, 320, 350), delta=50
        )
        detector = PageDetector(threshold=0.02)

        # Measure the actual ratio for documentation
        ratio = detector.difference_ratio(page, changed_page)
        # Must exceed threshold to be detected as a real change
        assert ratio >= 0.02, (
            f"High-amplitude localized change unexpectedly yielded ratio={ratio:.6f} < 0.02. "
            "The tile-max metric should have caught this."
        )

        assert detector.is_same_page(page, changed_page) is False

    def test_page_number_only_change_is_not_same_page(self, text_page_image):
        """A page-number block (~12x8px in a 600x800 page) that shifts
        between frames is real content change and must be detected, even
        though it occupies a tiny fraction of the whole image."""
        page_a = text_page_image(bars=[700], page_number_block=(560, 770, 12, 8))
        page_b = text_page_image(bars=[700], page_number_block=(565, 770, 12, 8))
        detector = PageDetector(threshold=0.02)

        assert detector.is_same_page(page_a, page_b) is False

    def test_dark_mode_moved_text_line_is_not_same_page(self, text_page_image):
        """Dark-mode symmetry: a black-background page with a white text
        bar that moves must be detected as a page change, same as the
        light-mode case above."""
        page_a = text_page_image(bg=(0, 0, 0), bar_color=(255, 255, 255), bars=[700])
        page_b = text_page_image(bg=(0, 0, 0), bar_color=(255, 255, 255), bars=[100])
        detector = PageDetector(threshold=0.02)

        assert detector.is_same_page(page_a, page_b) is False


class TestIsStableMarginHeavyPage:
    """is_stable must keep working correctly for margin-heavy pages: still
    detecting genuine mid-animation churn, and still converging once frames
    settle on the same large-margin page."""

    def test_animated_margin_heavy_frames_are_not_stable(self, text_page_image):
        """Two large-margin frames whose text-line bar is at very different
        positions (standing in for a mid page-turn-animation frame pair)
        must not be considered stable."""
        frame_a = text_page_image(bars=[50])
        frame_b = text_page_image(bars=[750])
        detector = PageDetector(threshold=0.02)

        assert detector.is_stable([frame_a, frame_b]) is False

    def test_repeated_identical_margin_heavy_frames_are_stable(self, text_page_image):
        """Two captures of the exact same large-margin page (the animation
        having settled) must be considered stable."""
        frame = text_page_image(bars=[700])
        detector = PageDetector(threshold=0.02)

        assert detector.is_stable([frame, text_page_image(bars=[700])]) is True
