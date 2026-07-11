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
from kindle2pdf.page_detector import PageDetector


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

    def __init__(
        self,
        result: OcrResult | None = None,
        call_log: list[tuple[str, object]] | None = None,
    ) -> None:
        self._result = result if result is not None else OcrResult()
        self.calls: list[tuple[Image.Image, PageMode]] = []
        self._call_log = call_log

    def recognize(self, image: Image.Image, mode: PageMode) -> OcrResult:
        self.calls.append((image, mode))
        if self._call_log is not None:
            self._call_log.append(("ocr", mode))
        return self._result


class StaticOptimizer:
    """Returns fixed encoded bytes regardless of input."""

    def __init__(self, call_log: list[tuple[str, object]] | None = None) -> None:
        self._call_log = call_log

    def to_bytes(self, image: Image.Image, config: OptimizeConfig) -> tuple[bytes, str]:
        if self._call_log is not None:
            self._call_log.append(("optimize", None))
        return (b"fake-image-bytes", "PNG")


class SpyPdf:
    """Records add_page/finalize calls; page_count reflects the initial
    (resumed) count plus every add_page call so far, per the Fake contract
    the orchestrator relies on for its resume-integrity check.

    `output_path` mirrors the real PdfWriter's public attribute, which the
    orchestrator reads directly as the single source of truth for the
    output PDF path (rather than recomputing it from RunConfig)."""

    def __init__(
        self,
        initial_page_count: int = 0,
        output_path: str | None = None,
        call_log: list[tuple[str, object]] | None = None,
    ) -> None:
        self._page_count = initial_page_count
        self.output_path = (
            output_path if output_path is not None else "/tmp/kindle2pdf_test_output/test.pdf"
        )
        self.add_page_calls: list[tuple] = []
        self.finalize_calls: list[tuple] = []
        self.drop_last_page_calls: int = 0
        self._call_log = call_log

    def add_page(
        self, image_bytes, page_size_pt, ocr_result, ocr_image_px_size, mode
    ) -> None:
        self.add_page_calls.append(
            (image_bytes, page_size_pt, ocr_result, ocr_image_px_size, mode)
        )
        self._page_count += 1
        if self._call_log is not None:
            self._call_log.append(("add_page", mode))

    def page_count(self) -> int:
        return self._page_count

    def drop_last_page(self) -> None:
        # Deliberately not recorded to call_log: TestOrchestratorPageTurnLookaheadOrder's
        # per-page commit-chunk assertions run before drop_last_page() would ever fire
        # (it happens once, after the loop ends), so keeping it out avoids disturbing
        # that ordering test's fixed chunk-size slicing.
        self.drop_last_page_calls += 1
        self._page_count -= 1

    def finalize(self, title, author) -> None:
        self.finalize_calls.append((title, author))


class SpyWindow:
    """Records turn_page/activate/park_cursor calls. is_frontmost() and
    ensure_frontmost() default to always-True (Kindle never loses focus) so
    every pre-existing test -- none of which cares about the focus gate --
    keeps exercising its own behavior unchanged."""

    def __init__(self, call_log: list[tuple[str, object]] | None = None) -> None:
        self.turn_page_calls: list[tuple] = []
        self.activate_calls: int = 0
        self.park_cursor_calls: list[object] = []
        self._call_log = call_log

    def turn_page(self, method, direction, mode, click_point) -> None:
        self.turn_page_calls.append((method, direction, mode, click_point))
        if self._call_log is not None:
            self._call_log.append(("turn_page", mode))

    def is_frontmost(self) -> bool:
        return True

    def ensure_frontmost(self) -> bool:
        return True

    def activate(self) -> None:
        self.activate_calls += 1
        if self._call_log is not None:
            self._call_log.append(("activate", None))

    def park_cursor(self, region) -> None:
        self.park_cursor_calls.append(region)
        if self._call_log is not None:
            self._call_log.append(("park_cursor", None))


class ScriptedFocusWindow:
    """Fake window whose is_frontmost() replays a scripted sequence of
    booleans (one entry consumed per call, clamped to the last entry once
    exhausted) so a focus-loss/recovery timeline can be driven
    deterministically. ensure_frontmost()'s result is fixed for the whole
    Fake's lifetime (mirrors a real ensure_frontmost() that either succeeds
    quickly or doesn't, independent of how many times it's called)."""

    def __init__(
        self,
        is_frontmost_script: list[bool],
        ensure_frontmost_result: bool = False,
    ) -> None:
        self._script = is_frontmost_script
        self._index = 0
        self._ensure_frontmost_result = ensure_frontmost_result
        self.turn_page_calls: list[tuple] = []
        self.activate_calls: int = 0
        self.ensure_frontmost_calls: int = 0
        self.park_cursor_calls: list[object] = []

    def is_frontmost(self) -> bool:
        idx = min(self._index, len(self._script) - 1)
        self._index += 1
        return self._script[idx]

    def ensure_frontmost(self) -> bool:
        self.ensure_frontmost_calls += 1
        return self._ensure_frontmost_result

    def activate(self) -> None:
        self.activate_calls += 1

    def park_cursor(self, region) -> None:
        self.park_cursor_calls.append(region)

    def turn_page(self, method, direction, mode, click_point) -> None:
        self.turn_page_calls.append((method, direction, mode, click_point))


class SpyCheckpoint:
    """Records record()/clear()/mark_in_flight() calls; pages_done()/
    last_page_sha()/in_flight_sha() reflect the initial (resumed) state
    until updated."""

    def __init__(
        self,
        initial_pages_done: int = 0,
        initial_sha: str | None = None,
        initial_in_flight_sha: str | None = None,
        call_log: list[tuple[str, object]] | None = None,
    ) -> None:
        self._pages_done = initial_pages_done
        self._last_sha = initial_sha
        self._in_flight_sha = initial_in_flight_sha
        self.record_calls: list[tuple] = []
        self.clear_calls: int = 0
        self.mark_in_flight_calls: list[str] = []
        self._call_log = call_log

    def record(self, page_number, output_pdf, last_page_sha) -> None:
        self.record_calls.append((page_number, output_pdf, last_page_sha))
        self._pages_done = page_number
        self._last_sha = last_page_sha
        self._in_flight_sha = None
        if self._call_log is not None:
            self._call_log.append(("record", last_page_sha))

    def pages_done(self) -> int:
        return self._pages_done

    def last_page_sha(self) -> str | None:
        return self._last_sha

    def in_flight_sha(self) -> str | None:
        return self._in_flight_sha

    def mark_in_flight(self, sha: str) -> None:
        self.mark_in_flight_calls.append(sha)
        self._in_flight_sha = sha
        if self._call_log is not None:
            self._call_log.append(("mark_in_flight", sha))

    def clear(self) -> None:
        self.clear_calls += 1
        self._pages_done = 0
        self._last_sha = None
        self._in_flight_sha = None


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


class TestOrchestratorDropLastPageOnNaturalEndOfBook:
    """The book's final page (colophon/奥付) must be dropped exactly once,
    but only when the run reached genuine end-of-book -- never on a
    max_pages cutoff, never when config.drop_last_page is False, and never
    when doing so would empty the PDF (page_count <= 1)."""

    def test_natural_termination_drops_last_page_once(self) -> None:
        # Three unique pages (3 identical frames each for two-stage
        # re-validation), then the natural-termination repeat of the third.
        frames = [
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 3
        assert pdf.drop_last_page_calls == 1

    def test_max_pages_cutoff_does_not_drop_last_page(self) -> None:
        # InfiniteUniqueCapturer never naturally terminates, so hitting
        # max_pages means end-of-book (and thus the colophon) was never
        # reached -- the last captured page must be kept.
        capturer = InfiniteUniqueCapturer()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf)
        config = _make_config(max_pages=5, stop_after=2)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 5
        assert pdf.drop_last_page_calls == 0

    def test_drop_last_page_false_keeps_colophon_even_on_natural_end(self) -> None:
        frames = [
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
        ]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(stop_after=2, max_pages=999, drop_last_page=False)

        orchestrator.run(config)

        assert pdf.drop_last_page_calls == 0

    def test_single_page_natural_end_does_not_drop_to_avoid_empty_pdf(self) -> None:
        # Every frame is identical: page 1 commits, then the streak of
        # repeats naturally terminates the run with only 1 page total --
        # dropping it would leave an empty PDF, so the guard must skip it.
        frames = [_solid((5, 5, 5))] * 6
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(capturer, pdf=pdf, max_stabilize_polls=1)
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 1
        assert pdf.drop_last_page_calls == 0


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


class TestOrchestratorPageTurnLookaheadOrder:
    """Track B: turn_page() must be issued right after mark_in_flight(), and
    before OCR/add_page/record(), so the Kindle turn animation overlaps with
    OCR + PDF-append work instead of happening strictly after it."""

    def test_commit_order_is_mark_in_flight_turn_page_ocr_add_page_record(
        self,
    ) -> None:
        # Three unique pages (3 identical frames each for two-stage
        # re-validation), same shape as TestOrchestratorTermination.
        frames = [
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((255, 0, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 255, 0)),
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
            _solid((0, 0, 255)),
        ]
        capturer = SequenceCapturer(frames)
        call_log: list[tuple[str, object]] = []
        window = SpyWindow(call_log=call_log)
        ocr = StaticOcr(call_log=call_log)
        # Deliberately not wired into call_log: optimize() isn't part of the
        # ordering contract under test (mark_in_flight->turn_page->ocr->
        # add_page->record) and would otherwise land between ocr and
        # add_page in every chunk.
        optimizer = StaticOptimizer()
        pdf = SpyPdf(call_log=call_log)
        checkpoint = SpyCheckpoint(call_log=call_log)
        orchestrator = _make_orchestrator(
            capturer,
            ocr=ocr,
            optimizer=optimizer,
            pdf=pdf,
            window=window,
            checkpoint=checkpoint,
            max_stabilize_polls=1,
        )
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        assert len(pdf.add_page_calls) == 3
        assert len(checkpoint.mark_in_flight_calls) == 3

        # Every mark_in_flight must be immediately followed by turn_page,
        # then ocr, then add_page, then record -- for the SAME page (the
        # sha passed to mark_in_flight must match the sha passed to the
        # following record()). Extra bare turn_page calls from the
        # same-page discard branch (unrelated to any commit) may follow
        # after the last commit and are not part of this assertion.
        commit_chunks = []
        i = 0
        while i < len(call_log):
            name, arg = call_log[i]
            if name == "mark_in_flight":
                chunk = call_log[i : i + 5]
                commit_chunks.append(chunk)
                i += 5
            else:
                i += 1

        assert len(commit_chunks) == 3
        for chunk in commit_chunks:
            names = [event[0] for event in chunk]
            assert names == ["mark_in_flight", "turn_page", "ocr", "add_page", "record"]
            mark_sha = chunk[0][1]
            record_sha = chunk[4][1]
            assert mark_sha == record_sha


class TestOrchestratorInFlightStartupWarning:
    """Track B: an in_flight marker left over from a prior run means that
    run may have crashed between issuing turn_page() and finishing the
    OCR/add_page/record() commit for that page. run() must warn (not abort)
    so the user can verify/recover, per the two safety scenarios below."""

    def test_warns_when_in_flight_marker_present_at_startup(self) -> None:
        frames = [_solid((5, 5, 5))] * 3
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint(initial_in_flight_sha="deadbeef")
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=1)

        with pytest.warns(UserWarning, match="in-flight marker"):
            orchestrator.run(config)

        # The run must still complete normally -- this is a warning, not an
        # abort condition.
        assert pdf.finalize_calls != []

    def test_no_warning_when_no_in_flight_marker(self) -> None:
        frames = [_solid((5, 5, 5))] * 3
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint(initial_in_flight_sha=None)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=1)

        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            orchestrator.run(config)

        assert pdf.finalize_calls != []

    def test_scenario_turn_after_crash_rewind_recovers_missing_page(self) -> None:
        """Crash happened AFTER turn_page() fired for the in-flight page (so
        the Kindle already advanced past it without committing it). The user
        rewinds one page, landing back on the uncommitted page. Since its
        SHA differs from checkpoint.last_page_sha() (which still reflects
        the page committed *before* the crashed one), the existing
        resume-dedup check does not fire, and the page is committed as new
        -- recovering it exactly once."""
        candidate = _solid((50, 50, 50))
        next_page = _solid((60, 60, 60))
        sha_candidate = Orchestrator._sha_of(candidate)
        frames = [candidate, candidate, candidate, next_page, next_page, next_page]
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint(
            initial_pages_done=5,
            initial_sha="prev-committed-page-sha",
            initial_in_flight_sha=sha_candidate,
        )
        pdf = SpyPdf(initial_page_count=5)
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=999)

        with pytest.warns(UserWarning, match="in-flight marker"):
            orchestrator.run(config)

        # Both the recovered candidate page and the following page are
        # committed -- no page lost, none duplicated.
        assert len(pdf.add_page_calls) == 2
        assert checkpoint.record_calls[0][0] == 6
        assert checkpoint.record_calls[1][0] == 7

    def test_scenario_turn_before_crash_rewind_prevents_duplicate(self) -> None:
        """Crash happened BEFORE turn_page() fired for the in-flight page
        (mark_in_flight() persisted, but the physical page turn never
        executed), so the Kindle is still showing the already-committed
        previous page. The user rewinds one page and lands back on that
        same already-committed page. Its SHA matches
        checkpoint.last_page_sha(), so the existing resume-dedup check
        discards it (no duplicate), and only the next new page is committed."""
        committed_page = _solid((30, 30, 30))
        candidate = _solid((40, 40, 40))
        sha_committed = Orchestrator._sha_of(committed_page)
        frames = [
            committed_page,
            committed_page,
            committed_page,
            candidate,
            candidate,
            candidate,
        ]
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint(
            initial_pages_done=5,
            initial_sha=sha_committed,
            initial_in_flight_sha="candidate-marker-sha",
        )
        pdf = SpyPdf(initial_page_count=5)
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=999)

        with pytest.warns(UserWarning, match="in-flight marker"):
            orchestrator.run(config)

        # The already-committed page is discarded (not re-added); only the
        # genuinely new candidate page is committed once.
        assert len(pdf.add_page_calls) == 1
        assert checkpoint.record_calls[0][0] == 6

    def test_scenario_turn_after_crash_no_rewind_avoids_duplicate(self) -> None:
        """Regression test: Crash happened AFTER turn_page() (page N+1 is displayed,
        N was not committed), and the user does NOT rewind—just restarts immediately.

        In this case, the page count will be short (N is lost), but crucially
        duplicates must not occur. Verify that:
        1. turn_page() was called at least once more (we're still advancing)
        2. The lost page is genuinely lost (we don't see a duplicate of N+1)
        """
        uncommitted = _solid((50, 50, 50))
        next_page = _solid((60, 60, 60))
        further = _solid((70, 70, 70))
        sha_uncommitted = Orchestrator._sha_of(uncommitted)
        # Frames: next_page (N+1, will be re-added as a new page), further (N+2, new).
        frames = [next_page, next_page, next_page, further, further, further]
        capturer = SequenceCapturer(frames)
        checkpoint = SpyCheckpoint(
            initial_pages_done=5,
            initial_sha="prev-committed-page-sha",  # N-1
            initial_in_flight_sha=sha_uncommitted,  # N (never recorded, only marked)
        )
        pdf = SpyPdf(initial_page_count=5)
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=999)

        with pytest.warns(UserWarning, match="in-flight marker"):
            orchestrator.run(config)

        # Only 2 pages added (N+1 and N+2, but not N). No duplicates.
        assert len(pdf.add_page_calls) == 2
        # Both pages recorded: N+1 (page 6) and N+2 (page 7).
        assert checkpoint.record_calls[0][0] == 6
        assert checkpoint.record_calls[1][0] == 7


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

    def test_resume_at_true_end_of_book_does_not_readd_colophon(self) -> None:
        """Regression: if the crash happened right at the genuine end of the
        book (the last committed page, the colophon, is still on screen and
        turn_page() is a no-op because there is nowhere further to turn),
        the one-shot resume-dedup skip must not let the *next* identical
        frame slip through as a "new" page. Before the fix, the dedup branch
        cleared prev_sha but never set prev_settled, so the following
        identical frame matched neither the (now-cleared) resume check nor
        the (still-None) same-page check, and was wrongly re-added via
        add_page(). The fix threads the resumed frame into prev_settled so
        subsequent repeats are caught by the ordinary same-page/end-of-book
        detection instead -- which also means the genuine colophon on disk
        (page 3) is what gets dropped by the natural-end-of-book cleanup,
        not a wrongly-appended duplicate."""
        colophon = _solid((99, 99, 99))
        capturer = SequenceCapturer([colophon] * 8)
        checkpoint = SpyCheckpoint(
            initial_pages_done=3, initial_sha=Orchestrator._sha_of(colophon)
        )
        pdf = SpyPdf(initial_page_count=3)
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        # The colophon must never be re-added as a "new" page.
        assert pdf.add_page_calls == []
        # Natural end-of-book was reached, so the genuine on-disk colophon
        # (page 3) is dropped, leaving 2 pages.
        assert pdf.drop_last_page_calls == 1
        assert pdf.page_count() == 2
        assert pdf.finalize_calls != []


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


class TestOrchestratorInitialCursorPark:
    """The cursor must be parked away from the capture region once, before
    the loop starts, as a first line of defense against a stray overlay."""

    def test_park_cursor_called_once_at_run_start(self) -> None:
        frames = [_solid((5, 5, 5))] * 3
        capturer = SequenceCapturer(frames)
        window = SpyWindow()
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, window=window, pdf=pdf, max_stabilize_polls=1
        )
        config = _make_config(stop_after=2, max_pages=1)

        orchestrator.run(config)

        assert window.park_cursor_calls == [_make_region()]


class TestOrchestratorFocusGate:
    """A settled frame captured while Kindle is not frontmost must be
    discarded before it ever reaches comparison, OCR, or PDF/checkpoint
    mutation -- this is the actual bug fix: a focus-loss induced empty page
    turn must never be mistaken for the end of the book."""

    def test_gate_failure_skips_comparison_and_commit_entirely(self) -> None:
        # Note: ContentEqualityDetector.is_stable() also calls is_same_page()
        # internally as part of _capture_settled()'s stabilization check, so
        # counting raw is_same_page() calls would conflate that with the
        # run-loop's own duplicate-page comparison. Instead, assert directly
        # on the pipeline effects that comparison would trigger if it (or
        # anything past the gate) ran: none of them should fire.
        capturer = SequenceCapturer([_solid((1, 1, 1))] * 10)
        pdf = SpyPdf()
        checkpoint = SpyCheckpoint()
        window = ScriptedFocusWindow(
            is_frontmost_script=[False],
            ensure_frontmost_result=False,
        )
        orchestrator = _make_orchestrator(
            capturer,
            pdf=pdf,
            checkpoint=checkpoint,
            window=window,
            max_stabilize_polls=1,
        )
        # focus_timeout_seconds=4.0 -> ceil(4.0 / 2.0) = 2 polls before timeout.
        config = _make_config(focus_timeout_seconds=4.0, max_pages=999, stop_after=2)

        with pytest.warns(UserWarning, match="not frontmost"):
            with pytest.raises(RuntimeError, match="did not return"):
                orchestrator.run(config)

        assert checkpoint.mark_in_flight_calls == []
        assert window.turn_page_calls == []
        assert pdf.add_page_calls == []

    def test_ensure_frontmost_recovery_no_warning_and_resumes_capture(self) -> None:
        # Page 1 (1,2,3) is captured while unfocused and discarded; recovery
        # succeeds via ensure_frontmost() before page 2 (4,5,6) is ever
        # captured, so only page 2 is committed. stop_after=1 means the
        # very next duplicate of page 2 ends the run immediately, before
        # the same-page-discard recovery branch (a different feature) can
        # fire and confound this test's assertions.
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
        window = ScriptedFocusWindow(
            is_frontmost_script=[False, True, True],
            ensure_frontmost_result=True,
        )
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, window=window, max_stabilize_polls=1
        )
        config = _make_config(stop_after=1, max_pages=999)

        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            orchestrator.run(config)

        assert window.ensure_frontmost_calls == 1
        assert window.activate_calls == 0
        # One park_cursor() at run start, one more after ensure_frontmost()
        # recovery -- both for the same region.
        assert window.park_cursor_calls == [_make_region(), _make_region()]
        assert len(pdf.add_page_calls) == 1

    def test_passive_poll_recovers_after_multiple_polls_with_one_warning(self) -> None:
        # Page 1 (1,2,3) is discarded while unfocused; ensure_frontmost()
        # fails so recovery falls back to passive polling. The first poll
        # still reports unfocused, the second reports focus restored.
        # Page 2 (4,5,6) is captured and committed after recovery, and
        # stop_after=1 ends the run on its very next repeat -- again
        # sidestepping the unrelated same-page-discard recovery branch.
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
        checkpoint = SpyCheckpoint()
        window = ScriptedFocusWindow(
            is_frontmost_script=[False, False, True, True],
            ensure_frontmost_result=False,
        )
        orchestrator = _make_orchestrator(
            capturer, pdf=pdf, checkpoint=checkpoint, window=window, max_stabilize_polls=1
        )
        config = _make_config(stop_after=1, max_pages=999, focus_timeout_seconds=6.0)

        with pytest.warns(UserWarning, match="not frontmost") as record:
            orchestrator.run(config)

        focus_warnings = [w for w in record.list if "not frontmost" in str(w.message)]
        assert len(focus_warnings) == 1
        assert window.ensure_frontmost_calls == 1
        # No activate() during polling itself -- only after focus returns.
        assert window.activate_calls == 1
        # One park_cursor() at run start, one more after polling recovery.
        assert window.park_cursor_calls == [_make_region(), _make_region()]
        assert len(pdf.add_page_calls) == 1
        assert checkpoint.record_calls[0][0] == 1

    def test_timeout_raises_after_derived_poll_count_without_finalizing(self) -> None:
        capturer = SequenceCapturer([_solid((1, 1, 1))] * 10)
        pdf = SpyPdf()
        checkpoint = SpyCheckpoint()
        window = ScriptedFocusWindow(
            is_frontmost_script=[False],
            ensure_frontmost_result=False,
        )
        sleep_calls: list[float] = []
        orchestrator = Orchestrator(
            capturer=capturer,
            detector=ContentEqualityDetector(),
            ocr=StaticOcr(),
            optimizer=StaticOptimizer(),
            pdf=pdf,
            window=window,
            checkpoint=checkpoint,
            region=_make_region(),
            sleep=sleep_calls.append,
            max_stabilize_polls=1,
        )
        config = _make_config(focus_timeout_seconds=4.0, max_pages=999, stop_after=2)

        with pytest.warns(UserWarning, match="not frontmost"):
            with pytest.raises(RuntimeError, match="did not return"):
                orchestrator.run(config)

        # 2 sleeps for the single _capture_settled call (poll + two-stage
        # re-validation, since all frames are identical and stabilize
        # immediately) + ceil(4.0 / 2.0) = 2 focus polls = 4 total.
        assert len(sleep_calls) == 4
        assert pdf.finalize_calls == []
        assert checkpoint.clear_calls == 0

    def test_non_divisible_poll_count_ceiling_rounded_up(self) -> None:
        # focus_timeout_seconds=5.0 -> ceil(5.0 / 2.0) = 3 polls.
        # This verifies the non-divisible boundary case where the timeout
        # does not evenly divide by the poll interval.
        capturer = SequenceCapturer([_solid((1, 1, 1))] * 10)
        pdf = SpyPdf()
        checkpoint = SpyCheckpoint()
        window = ScriptedFocusWindow(
            is_frontmost_script=[False],
            ensure_frontmost_result=False,
        )
        sleep_calls: list[float] = []
        orchestrator = Orchestrator(
            capturer=capturer,
            detector=ContentEqualityDetector(),
            ocr=StaticOcr(),
            optimizer=StaticOptimizer(),
            pdf=pdf,
            window=window,
            checkpoint=checkpoint,
            region=_make_region(),
            sleep=sleep_calls.append,
            max_stabilize_polls=1,
        )
        config = _make_config(focus_timeout_seconds=5.0, max_pages=999, stop_after=2)

        with pytest.warns(UserWarning, match="not frontmost"):
            with pytest.raises(RuntimeError, match="did not return"):
                orchestrator.run(config)

        # 2 sleeps for the single _capture_settled call + ceil(5.0 / 2.0) = 3
        # focus polls = 5 total.
        assert len(sleep_calls) == 5
        assert pdf.finalize_calls == []
        assert checkpoint.clear_calls == 0


class TestOrchestratorStaleFocusRecoveryOnDiscard:
    """A same-page discard while nominally frontmost may mean the physical
    key press silently failed (a residual case beyond the focus gate
    itself). Only the FIRST such discard in a streak gets a one-shot
    activate+park recovery before retrying turn_page; subsequent discards
    in the same streak do not repeat it, and true end-of-book still
    terminates at stop_after (FR-07 unchanged)."""

    def test_first_discard_recovers_before_turn_second_does_not(self) -> None:
        frames = [_solid((9, 9, 9))] * 12
        capturer = SequenceCapturer(frames)
        call_log: list[tuple[str, object]] = []
        window = SpyWindow(call_log=call_log)
        pdf = SpyPdf()
        orchestrator = _make_orchestrator(
            capturer, window=window, pdf=pdf, max_stabilize_polls=1
        )
        config = _make_config(stop_after=3, max_pages=999)

        orchestrator.run(config)

        # Only page 1 ever commits; the loop breaks once same_streak hits
        # stop_after=3 without adding any further page (true end-of-book).
        assert len(pdf.add_page_calls) == 1

        discard_events = [
            (name, arg)
            for name, arg in call_log
            if name in {"activate", "park_cursor", "turn_page"}
        ]
        assert discard_events == [
            ("park_cursor", None),  # run-start initial cursor park
            ("turn_page", config.mode),  # from the initial page-1 commit
            ("activate", None),  # same_streak == 1: one-shot recovery
            ("park_cursor", None),
            ("turn_page", config.mode),  # same_streak == 1 retry
            ("turn_page", config.mode),  # same_streak == 2: no recovery
        ]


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


class TestOrchestratorMarginHeavyPageRegression:
    """Regression coverage with the REAL PageDetector (not a Fake) for the
    bug where a large-margin page's text change was diluted by whole-image
    mean averaging, causing the orchestrator to treat a genuine page turn
    as the end of the book (same_streak reaching stop_after prematurely).
    """

    def test_margin_heavy_page_turn_does_not_terminate_early(self, text_page_image):
        # With max_stabilize_polls=1, each _capture_settled needs a stable
        # pair plus a re-validation capture, so every logical page is
        # replayed as 3 identical frames (same convention as
        # TestOrchestratorTermination.test_unique_pages_then_terminate).
        page_a = text_page_image(bars=[700])
        # page_b differs from page_a by only the one text-line bar (present
        # vs absent) -- the exact dilution scenario from
        # TestMarginHeavyPageDetection.
        # test_margin_heavy_page_with_moved_text_line_is_not_same_page in
        # test_page_detector.py.
        page_b = text_page_image(bars=[])
        frames = [page_a, page_a, page_a, page_b, page_b, page_b]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        detector = PageDetector(threshold=0.02)
        orchestrator = _make_orchestrator(
            capturer, detector=detector, pdf=pdf, max_stabilize_polls=1
        )
        # stop_after=2 with only page_a/page_b/page_b(repeat) in the script:
        # once page_b is committed, SequenceCapturer keeps replaying page_b,
        # so the run naturally terminates after both pages are captured.
        config = _make_config(stop_after=2, max_pages=999)

        orchestrator.run(config)

        # Both pages must be committed -- if the dilution bug were present,
        # is_same_page(page_a, page_b) would wrongly return True and the run
        # would stop after only 1 page (misreading page_b as end-of-book).
        assert len(pdf.add_page_calls) == 2
        assert pdf.finalize_calls == [("テスト書籍", "著者")]

    def test_margin_heavy_stabilization_converges_without_timeout_warning(
        self, text_page_image
    ):
        # Simulate a page-turn animation mid-flight (bar position swinging
        # wildly between captures) followed by 3 identical settled frames of
        # the final margin-heavy page, matching
        # TestOrchestratorTwoStageRevalidation's convention of asserting no
        # UserWarning is raised when stabilization genuinely converges.
        animating = [
            text_page_image(bars=[50]),
            text_page_image(bars=[750]),
            text_page_image(bars=[200]),
        ]
        settled_page = text_page_image(bars=[700])
        frames = animating + [settled_page, settled_page, settled_page]
        capturer = SequenceCapturer(frames)
        pdf = SpyPdf()
        detector = PageDetector(threshold=0.02)
        orchestrator = _make_orchestrator(
            capturer, detector=detector, pdf=pdf, max_stabilize_polls=4
        )
        config = _make_config(max_pages=1, stop_after=2)

        with warnings.catch_warnings():
            warnings.simplefilter("error", UserWarning)
            orchestrator.run(config)

        assert len(pdf.add_page_calls) == 1
