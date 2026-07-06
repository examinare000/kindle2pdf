"""Tests for Orchestrator, the streaming capture -> OCR -> PDF pipeline.

All collaborators are injected Fakes/Spies (no real OS, OCR, or filesystem
access) so the loop logic -- termination detection, duplicate discard, the
max_pages safety valve, resume integrity checking, and checkpoint recording
-- can be verified in isolation.
"""

import warnings

import pytest
from PIL import Image

from kindle2pdf.models import (
    OcrResult,
    OptimizeConfig,
    PageMode,
    RunConfig,
    ScreenRegion,
    TurnDirection,
    TurnMethod,
)
from kindle2pdf.orchestrator import Orchestrator


# ---- Fakes / Spies -----------------------------------------------------


class SequenceCapturer:
    """Replays a scripted list of frames, clamping to the last frame once
    the script is exhausted (mirrors a real Kindle window that stops
    changing once the last page has been reached)."""

    def __init__(self, frames: list[Image.Image]) -> None:
        self._frames = frames
        self._index = 0

    def capture(self, region: ScreenRegion) -> Image.Image:
        idx = min(self._index, len(self._frames) - 1)
        self._index += 1
        return self._frames[idx]


class InfiniteUniqueCapturer:
    """Yields an endless stream of distinct, stable pages (three+ identical
    frames per logical page) that never repeats -- used to exercise the
    max_pages safety valve, since natural termination never occurs.

    Each page uses 3 identical frames to ensure two-stage re-validation passes
    without timeout warnings.
    """

    def __init__(self) -> None:
        self._index = 0

    def capture(self, region: ScreenRegion) -> Image.Image:
        page_no = self._index // 3
        self._index += 1
        return Image.new("RGB", (4, 4), (page_no % 256, (page_no // 256) % 256, 7))


class ContentEqualityDetector:
    """Same-page/stability detection by exact pixel-content equality."""

    def is_same_page(self, a: Image.Image, b: Image.Image) -> bool:
        return a.tobytes() == b.tobytes()

    def is_stable(self, frames: list[Image.Image]) -> bool:
        if len(frames) < 2:
            return False
        return self.is_same_page(frames[-2], frames[-1])


class StaticOcr:
    """Returns a fixed OcrResult regardless of input."""

    def __init__(self, result: OcrResult | None = None) -> None:
        self._result = result if result is not None else OcrResult()
        self.calls: list[tuple[Image.Image, PageMode]] = []

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        self.calls.append((image, mode))
        return self._result


class StaticOptimizer:
    """Returns fixed encoded bytes regardless of input."""

    def to_bytes(self, image: Image.Image, config: OptimizeConfig) -> tuple[bytes, str]:
        return (b"fake-image-bytes", "PNG")


class SpyPdf:
    """Records add_page/finalize calls; page_count reflects the initial
    (resumed) count plus every add_page call so far, per the Fake contract
    the orchestrator relies on for its resume-integrity check.

    `output_path` mirrors the real PdfWriter's public attribute, which the
    orchestrator reads directly as the single source of truth for the
    output PDF path (rather than recomputing it from RunConfig)."""

    def __init__(
        self, initial_page_count: int = 0, output_path: str | None = None
    ) -> None:
        self._page_count = initial_page_count
        self.output_path = (
            output_path if output_path is not None else "/tmp/kindle2pdf_test_output/test.pdf"
        )
        self.add_page_calls: list[tuple] = []
        self.finalize_calls: list[tuple] = []

    def add_page(
        self, image_bytes, page_size_pt, ocr_result, ocr_image_px_size, mode
    ) -> None:
        self.add_page_calls.append(
            (image_bytes, page_size_pt, ocr_result, ocr_image_px_size, mode)
        )
        self._page_count += 1

    def page_count(self) -> int:
        return self._page_count

    def finalize(self, title, author) -> None:
        self.finalize_calls.append((title, author))


class SpyWindow:
    """Records turn_page calls."""

    def __init__(self) -> None:
        self.turn_page_calls: list[tuple] = []

    def turn_page(self, method, direction, mode, click_point) -> None:
        self.turn_page_calls.append((method, direction, mode, click_point))


class SpyCheckpoint:
    """Records record()/clear() calls; pages_done()/last_page_sha() reflect
    the initial (resumed) state until updated by record()."""

    def __init__(
        self, initial_pages_done: int = 0, initial_sha: str | None = None
    ) -> None:
        self._pages_done = initial_pages_done
        self._last_sha = initial_sha
        self.record_calls: list[tuple] = []
        self.clear_calls: int = 0

    def record(self, page_number, output_pdf, last_page_sha) -> None:
        self.record_calls.append((page_number, output_pdf, last_page_sha))
        self._pages_done = page_number
        self._last_sha = last_page_sha

    def pages_done(self) -> int:
        return self._pages_done

    def last_page_sha(self) -> str | None:
        return self._last_sha

    def clear(self) -> None:
        self.clear_calls += 1
        self._pages_done = 0
        self._last_sha = None


# ---- Helpers ------------------------------------------------------------


def _make_region() -> ScreenRegion:
    return ScreenRegion(x=0, y=0, width=150, height=225)


def _make_config(**overrides) -> RunConfig:
    defaults = dict(
        mode=PageMode.VERTICAL,
        turn_method=TurnMethod.KEY,
        turn_direction=TurnDirection.NEXT,
        click_point=None,
        title="テスト書籍",
        author="著者",
        output_dir="/tmp/kindle2pdf_test_output",
        max_pages=999,
        stop_after=2,
        diff_threshold=0.02,
        ocr="apple",
        optimize=OptimizeConfig(),
    )
    defaults.update(overrides)
    return RunConfig(**defaults)


def _solid(color: tuple[int, int, int]) -> Image.Image:
    return Image.new("RGB", (4, 4), color)


def _make_orchestrator(
    capturer,
    detector=None,
    ocr=None,
    optimizer=None,
    pdf=None,
    window=None,
    checkpoint=None,
    max_stabilize_polls=4,
):
    return Orchestrator(
        capturer=capturer,
        detector=detector if detector is not None else ContentEqualityDetector(),
        ocr=ocr if ocr is not None else StaticOcr(),
        optimizer=optimizer if optimizer is not None else StaticOptimizer(),
        pdf=pdf if pdf is not None else SpyPdf(),
        window=window if window is not None else SpyWindow(),
        checkpoint=checkpoint if checkpoint is not None else SpyCheckpoint(),
        region=_make_region(),
        sleep=lambda _: None,
        max_stabilize_polls=max_stabilize_polls,
    )


# ---- Tests ----------------------------------------------------------------


class TestOrchestratorTermination:
    """N unique pages followed by repeated frames must terminate cleanly."""

    def test_unique_pages_then_terminate(self) -> None:
        # With max_stabilize_polls=1, each _capture_settled tries one extra
        # poll. Stable pairs must have >=3 of the same frame to survive
        # re-validation (which adds one more capture).
        frames = [
            # Page 1: Red,Red,Red (initial, poll0, re-validation all pass)
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            # Page 2: Green,Green,Green
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            # Page 3: Blue,Blue,Blue
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        # Three unique pages should be added before termination.
        assert len(pdf.add_page_calls) == 3
        assert pdf.finalize_calls == [("テスト書籍", "著者")]


class TestOrchestratorMaxPagesSafetyValve:
    """Without natural termination, the loop must still stop at max_pages."""

    def test_stops_at_max_pages_without_natural_termination(self) -> None:
        capturer = InfiniteUniqueCapturer()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf)
        config = _make_config(max_pages=5, stop_after=2)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 5
        assert pdf.finalize_calls == [(config.title, config.author)]


class TestOrchestratorDuplicateDiscard:
    """Repeated identical frames below stop_after must not be added as pages."""

    def test_duplicate_frames_do_not_add_pages_until_stop_after(self) -> None:
        # First frame commits page 1; every following frame is identical, so
        # no further page should be committed while the streak is below
        # stop_after -- only the eventual break should end the run.
        frames = [_solid((10, 10, 10))] * 12
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf)
        config = _make_config(stop_after=5, max_pages=999)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 1


class TestOrchestratorZeroPagesGuard:
    """An empty result must raise instead of finalizing an empty PDF."""

    def test_raises_runtime_error_when_no_pages_are_added(self) -> None:
        # max_pages=0 means the main loop body never executes, so 0 pages
        # are added regardless of what the capturer would have returned.
        capturer = SequenceCapturer([_solid((1, 1, 1))] * 4)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf)
        config = _make_config(max_pages=0)

        with pytest.raises(RuntimeError):
            orchestrator.run(config)

        assert pdf.finalize_calls == []


class TestOrchestratorCheckpointClearOnFinalize:
    """The checkpoint must be cleared once finalize() succeeds, so that a
    second run over the same --output-dir/title doesn't inherit stale
    pages_done/last_page_sha from a completed book."""

    def test_clear_called_once_after_successful_finalize(self) -> None:
        frames = [
            _solid((5, 5, 5)),
            _solid((5, 5, 5)),
            _solid((5, 5, 5)),
        ]
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=1)

        orchestrator.run(config)

        assert pdf.finalize_calls != []
        assert checkpoint.clear_calls == 1

    def test_clear_not_called_when_zero_pages_guard_raises(self) -> None:
        capturer = SequenceCapturer([_solid((1, 1, 1))] * 4)
        checkpoint = SpyCheckpoint()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint
        )
        config = _make_config(max_pages=0)

        with pytest.raises(RuntimeError):
            orchestrator.run(config)

        assert checkpoint.clear_calls == 0


class TestOrchestratorResumeIntegrityCheck:
    """Mismatched checkpoint/pdf state on resume must warn and use the
    smaller (safer) value as the starting point."""

    def test_warns_and_uses_smaller_value_on_mismatch(self) -> None:
        frames = [
            _solid((1, 0, 0)),
            _solid((1, 0, 0)),
            _solid((0, 1, 0)),
            _solid((0, 1, 0)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf(initial_page_count=3)
        checkpoint = SpyCheckpoint(initial_pages_done=5)
        orchestrator = _make_orchestrator(capturer, pdf=pdf, checkpoint=checkpoint)
        config = _make_config(max_pages=4, stop_after=2)

        with pytest.warns(UserWarning):
            orchestrator.run(config)

        # pages_done_at_start = min(5, 3) = 3; with max_pages=4 only one
        # more page fits before the safety valve trips.
        assert len(pdf.add_page_calls) == 1
        assert checkpoint.record_calls[0][0] == 4


class TestOrchestratorCheckpointRecording:
    """Every committed page must record a correct cumulative page number,
    output path, and image SHA to the checkpoint."""

    def test_checkpoint_record_receives_cumulative_page_number_and_sha(self) -> None:
        # Same frame >=3 times to pass two-stage re-validation.
        frames = [
            # Page 1: (9,9,9)
            _solid((9, 9, 9)),
            _solid((9, 9, 9)),
            _solid((9, 9, 9)),
            # Page 2: (8,8,8)
            _solid((8, 8, 8)),
            _solid((8, 8, 8)),
            _solid((8, 8, 8)),
            # Termination: (8,8,8) repeated
            _solid((8, 8, 8)),
        ]
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint()
        # output_pdf recorded to the checkpoint must come from pdf.output_path
        # (the single source of truth), not be recomputed from RunConfig.
        pdf = SpyPdf(output_path="/tmp/kindle2pdf_test_output/本.pdf")
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(
            title="本",
            output_dir="/tmp/kindle2pdf_test_output",
            stop_after=2,
            max_pages=999,
        )

        orchestrator.run(config)

        assert len(checkpoint.record_calls) == 2
        page1, page2 = checkpoint.record_calls
        assert page1[0] == 1
        assert page1[1] == "/tmp/kindle2pdf_test_output/本.pdf"
        assert isinstance(page1[2], str) and len(page1[2]) == 64  # sha256 hex digest
        assert page2[0] == 2
        assert page2[1] == "/tmp/kindle2pdf_test_output/本.pdf"

    def test_checkpoint_output_pdf_uses_pdf_output_path_not_recomputed(self) -> None:
        """Even if config.title/output_dir differ from pdf.output_path, the
        checkpoint must record pdf.output_path -- the single source of truth
        shared with cli.py/PdfWriter -- avoiding triple computation drift."""
        frames = [_solid((3, 3, 3))] * 3
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint()
        pdf = SpyPdf(output_path="/elsewhere/actual-output.pdf")
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        # Deliberately mismatched title/output_dir vs pdf.output_path.
        config = _make_config(
            title="別の書名", output_dir="/not/used", stop_after=2, max_pages=1
        )

        orchestrator.run(config)

        assert len(checkpoint.record_calls) == 1
        assert checkpoint.record_calls[0][1] == "/elsewhere/actual-output.pdf"


class TestOrchestratorCumulativeMaxPagesOnResume:
    """On resume (pages_done_at_start > 0), max_pages must be enforced
    against the cumulative total, not the local page count."""

    def test_stops_using_cumulative_count_when_resuming(self) -> None:
        capturer = InfiniteUniqueCapturer()
        pdf = SpyPdf(initial_page_count=7)
        checkpoint = SpyCheckpoint(initial_pages_done=7)
        orchestrator = _make_orchestrator(capturer, pdf=pdf, checkpoint=checkpoint)
        config = _make_config(max_pages=10, stop_after=2)

        orchestrator.run(config)

        # Three more pages (7+3=10 total) before hitting max_pages.
        assert len(pdf.add_page_calls) == 3
        assert pdf.finalize_calls == [(config.title, config.author)]


class TestOrchestratorResumeDuplicatePrevention:
    """On resume, if the last checkpoint page is still displayed (turn
    incomplete), it must not be added again."""

    def test_skips_last_checkpoint_page_if_still_displayed(self) -> None:
        # Frame sequence: two identical frames (the resumed last page),
        # then two different frames (next logical page).
        frames = [
            _solid((77, 77, 77)),
            _solid((77, 77, 77)),
            _solid((88, 88, 88)),
            _solid((88, 88, 88)),
        ]
        capturer = SequenceCapturer(frames)

        # Compute SHA of the first frame (the resumed last page).
        first_frame_sha = Orchestrator._sha_of(frames[0])

        # Resume state: checkpoint says we've done 1 page, its SHA was
        # first_frame_sha (still on screen).
        checkpoint = SpyCheckpoint(initial_pages_done=1, initial_sha=first_frame_sha)
        pdf = SpyPdf(initial_page_count=1)
        orchestrator = _make_orchestrator(capturer, pdf=pdf, checkpoint=checkpoint)
        config = _make_config(max_pages=999, stop_after=2)

        orchestrator.run(config)

        # Expected: first frame skipped (no add_page), second frame (88,88,88)
        # added once, then repeated frames trigger stop_after.
        assert len(pdf.add_page_calls) == 1
        assert pdf.finalize_calls == [(config.title, config.author)]


class TestOrchestratorTwoStageRevalidation:
    """After detecting stability, re-check with one more capture to guard
    against mid-animation false positives. If re-check fails, continue
    polling; if it succeeds, return the stable sequence without warning."""

    def test_two_stage_revalidation_confirms_and_returns_stable_frame(self) -> None:
        # Frames arranged so that:
        # - Initial + poll0 capture: 10, 10 (stable)
        # - Re-validation capture: 10 (still stable)
        # Result: _capture_settled returns without timeout warning.
        frames = [
            _solid((10, 10, 10)),
            _solid((10, 10, 10)),
            _solid((10, 10, 10)),
            # Subsequent pages
            _solid((20, 20, 20)),
            _solid((20, 20, 20)),
            _solid((20, 20, 20)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(max_pages=999, stop_after=2)

        # Ensure no timeout warnings are raised (two-stage re-validation succeeds).
        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            orchestrator.run(config)

        # Two pages should be added before termination.
        assert len(pdf.add_page_calls) == 2


class TestOrchestratorModePropagationToWindow:
    """config.mode must reach every turn_page call site: the resume
    duplicate-skip path, the same-page discard path, and the post-commit
    path -- since window_controller.turn_page needs mode to pick the
    correct physical key for the book's binding direction."""

    def test_mode_passed_on_new_page_commit_path(self) -> None:
        frames = [
            _solid((1, 2, 3)),
            _solid((1, 2, 3)),
            _solid((1, 2, 3)),
            _solid((4, 5, 6)),
            _solid((4, 5, 6)),
            _solid((4, 5, 6)),
        ]
        capturer = SequenceCapturer(frames)
        window = SpyWindow()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, window=window, pdf=pdf, max_stabilize_polls=1
        )
        config = _make_config(mode=PageMode.VERTICAL, stop_after=2, max_pages=999)

        orchestrator.run(config)

        assert len(window.turn_page_calls) >= 1
        assert all(call[2] == PageMode.VERTICAL for call in window.turn_page_calls)

    def test_mode_passed_on_same_page_discard_path(self) -> None:
        frames = [_solid((9, 9, 9))] * 6
        capturer = SequenceCapturer(frames)
        window = SpyWindow()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, window=window, pdf=pdf)
        config = _make_config(mode=PageMode.VERTICAL, stop_after=5, max_pages=999)

        orchestrator.run(config)

        assert len(window.turn_page_calls) >= 1
        assert all(call[2] == PageMode.VERTICAL for call in window.turn_page_calls)

    def test_mode_passed_on_resume_duplicate_skip_path(self) -> None:
        frames = [
            _solid((77, 77, 77)),
            _solid((77, 77, 77)),
            _solid((88, 88, 88)),
            _solid((88, 88, 88)),
        ]
        capturer = SequenceCapturer(frames)
        first_frame_sha = Orchestrator._sha_of(frames[0])
        checkpoint = SpyCheckpoint(initial_pages_done=1, initial_sha=first_frame_sha)
        pdf = SpyPdf(initial_page_count=1)
        window = SpyWindow()
        orchestrator = _make_orchestrator(
            capturer, window=window, pdf=pdf, checkpoint=checkpoint
        )
        config = _make_config(mode=PageMode.VERTICAL, max_pages=999, stop_after=2)

        orchestrator.run(config)

        assert len(window.turn_page_calls) >= 1
        assert all(call[2] == PageMode.VERTICAL for call in window.turn_page_calls)


class TestOrchestratorModePropagationToPdf:
    """config.mode must reach every add_page call, since PdfWriter needs it
    to lay out vertical Japanese columns differently from horizontal text."""

    def test_mode_passed_to_add_page(self) -> None:
        frames = [
            _solid((1, 2, 3)),
            _solid((1, 2, 3)),
            _solid((1, 2, 3)),
            _solid((4, 5, 6)),
            _solid((4, 5, 6)),
            _solid((4, 5, 6)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(mode=PageMode.VERTICAL, stop_after=2, max_pages=999)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 2
        assert all(call[4] == PageMode.VERTICAL for call in pdf.add_page_calls)


class TestOrchestratorCaptureSettledTimeout:
    """When stabilization is not achieved within max_stabilize_polls,
    a timeout warning must be issued before returning the final frame."""

    def test_warns_on_timeout_when_never_stable(self) -> None:
        # All frames are distinct, so stabilization is never reached.
        # Each _capture_settled consumes (1 + max_stabilize_polls) frames.
        frames = [
            _solid((10, 10, 10)),
            _solid((11, 11, 11)),
            _solid((12, 12, 12)),
            _solid((13, 13, 13)),
            _solid((14, 14, 14)),
            _solid((15, 15, 15)),
            _solid((16, 16, 16)),
            _solid((17, 17, 17)),
        ]

        class NeverStableDetector:
            """Always returns False for is_stable."""

            def is_same_page(self, a, b):
                return a.tobytes() == b.tobytes()

            def is_stable(self, frames):
                return False

        capturer = SequenceCapturer(frames)
        detector = NeverStableDetector()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, detector=detector, pdf=pdf, max_stabilize_polls=2
        )
        config = _make_config(max_pages=3, stop_after=999)

        # Expect a timeout warning (issued at least once per _capture_settled call).
        with pytest.warns(
            UserWarning, match="Page-turn animation did not stabilize.*2 polls"
        ):
            orchestrator.run(config)

        # Each distinct frame is a new page; with max_pages=3, expect 3 pages.
        assert len(pdf.add_page_calls) == 3
