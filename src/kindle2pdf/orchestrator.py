"""Streaming pipeline orchestrator for kindle2pdf.

Drives the capture -> stabilize -> detect -> OCR -> optimize -> PDF append
-> checkpoint record -> turn-page loop one page at a time. All external
boundaries (screen capture, page diffing, OCR, image encoding, PDF writing,
window control, checkpoint persistence) are injected so the loop itself is
pure and independently testable (see tests/test_orchestrator.py).
"""

import hashlib
import math
import time
import warnings
from typing import Callable, Optional

from PIL import Image

from kindle2pdf.models import RunConfig, ScreenRegion

# Short constant wait between stabilization polls while waiting for the
# Kindle page-turn animation to settle. Overridden with a no-op in tests via
# the injected `sleep` callable.
_STABILIZE_POLL_INTERVAL_SECONDS = 0.3

# Wait between passive focus-recovery polls (see _recover_focus). Kept
# coarser than the stabilization poll interval since regaining focus is a
# user-timescale action, not an animation to catch mid-frame.
_FOCUS_POLL_INTERVAL_SECONDS = 2.0


class Orchestrator:
    """Drives the capture -> detect -> OCR -> optimize -> PDF streaming loop."""

    def __init__(
        self,
        capturer,
        detector,
        ocr,
        optimizer,
        pdf,
        window,
        checkpoint,
        region: ScreenRegion,
        sleep: Optional[Callable[[float], None]] = None,
        max_stabilize_polls: int = 4,
    ) -> None:
        """Wire up all pipeline dependencies.

        Args:
            capturer: Provides `capture(region) -> PIL.Image`.
            detector: Provides `is_same_page(a, b) -> bool` and
                `is_stable(frames) -> bool`.
            ocr: Provides `recognize(image, mode) -> OcrResult`.
            optimizer: Provides `to_bytes(image, optimize_config) -> (bytes, str)`.
            pdf: Provides `add_page(image_bytes, page_size_pt, ocr_result,
                ocr_image_px_size, mode)`, `page_count()`, `finalize(title, author)`.
            window: Provides `turn_page(method, direction, mode, click_point)`.
            checkpoint: Provides `record(page_number, output_pdf,
                last_page_sha)`, `pages_done()`, `last_page_sha()`.
            region: Screen region (pt) to capture on every poll.
            sleep: Wait function used between stabilization polls. Defaults
                to `time.sleep`; tests inject a no-op to run instantly.
            max_stabilize_polls: Max extra captures taken while waiting for
                the page-turn animation to settle before giving up and using
                the last captured frame.
        """
        self._capturer = capturer
        self._detector = detector
        self._ocr = ocr
        self._optimizer = optimizer
        self._pdf = pdf
        self._window = window
        self._checkpoint = checkpoint
        self._region = region
        self._sleep = sleep if sleep is not None else time.sleep
        self._max_stabilize_polls = max_stabilize_polls

    def run(self, config: RunConfig) -> None:
        """Run the streaming capture loop until termination or max_pages.

        Args:
            config: Run configuration (turn method/direction, thresholds,
                title/author, output location, safety limits).

        Raises:
            RuntimeError: If the run ends with zero pages in the PDF, which
                would otherwise finalize an empty/invalid document.
        """
        # An in_flight marker surviving from a previous run means that run
        # may have crashed between issuing turn_page() and finishing the
        # OCR/add_page/record() commit for that page (Track B lookahead).
        # Warn rather than abort -- the existing resume-dedup checks below
        # already make either recovery outcome (page recovered vs. discarded
        # as a duplicate) safe once the user confirms by rewinding one page.
        if self._checkpoint.in_flight_sha() is not None:
            warnings.warn(
                "Checkpoint has an in-flight marker from a previous run: it "
                "may have been interrupted after issuing a page turn but "
                "before finishing that page's OCR/save, which could leave "
                "one page missing. Turn the Kindle window back one page "
                "before re-running, then verify the resulting PDF has no "
                "missing or duplicated pages.",
                stacklevel=2,
            )

        # Single source of truth for the output path: the injected PdfWriter
        # already owns it (cli.py builds it once). Recomputing it from
        # RunConfig here would risk silent drift from the real file if the
        # naming rule changes.
        output_pdf = str(self._pdf.output_path)
        pages_done_at_start = self._resolve_pages_done_at_start()
        page_size_pt = (self._region.width, self._region.height)

        local_pages = 0
        prev_settled: Optional[Image.Image] = None
        same_streak = 0
        prev_sha = self._checkpoint.last_page_sha()
        # Only a run that reaches the natural end of the book (the
        # same_streak >= stop_after break below) has actually captured the
        # colophon as its last page. A max_pages cutoff means the book was
        # only partially scanned, so its last page is ordinary content, not
        # a colophon -- it must never be dropped.
        reached_end_of_book = False

        # Initial overlay defense: park the cursor away from the capture
        # region before the first capture, in case a stray cursor/tooltip
        # overlay is sitting in frame from a previous window interaction.
        self._window.park_cursor(self._region)

        while pages_done_at_start + local_pages < config.max_pages:
            settled = self._capture_settled()

            if not self._window.is_frontmost():
                # The settled frame above may reflect a page turn that
                # silently failed while Kindle wasn't frontmost (the bug
                # this gate exists to fix: a focus-loss induced empty turn
                # must never be compared/committed, or it gets mistaken for
                # the end of the book). Discard it unconditionally and
                # recover before capturing again.
                self._recover_focus(config)
                continue

            # On resume, prevent double-appending the last page from the
            # interrupted run if it's still displayed (turn hasn't progressed yet).
            if (
                prev_settled is None
                and prev_sha is not None
                and self._sha_of(settled) == prev_sha
            ):
                # This is the already-committed last page from a prior run,
                # still on screen. Discard and turn to proceed. If this is
                # also the true end of the book, turn_page() below is a
                # no-op and the identical frame will be captured again next
                # iteration -- prev_settled must be primed with it now so
                # that repeat is caught by the ordinary same-page/
                # end-of-book detection below, instead of falling through
                # both checks (prev_sha now cleared, prev_settled still
                # None) and being wrongly re-added as a "new" page.
                prev_sha = None  # One-time check: don't repeat on next iteration
                prev_settled = settled
                self._window.turn_page(
                    config.turn_method,
                    config.turn_direction,
                    config.mode,
                    config.click_point,
                )
                continue

            if prev_settled is not None and self._detector.is_same_page(
                prev_settled, settled
            ):
                # No visible change since the last committed page: either a
                # duplicate frame (animation not yet reflecting the turn) or
                # the end of the book. Discard -- do not add a page.
                same_streak += 1
                if same_streak >= config.stop_after:
                    reached_end_of_book = True
                    break
                if same_streak == 1:
                    # One-shot recovery for the residual case where Kindle
                    # was frontmost (the gate above passed) but the
                    # physical key press still didn't register -- e.g. an
                    # overlay stole the keystroke. Only tried once per
                    # streak; if it keeps failing, stop_after still governs
                    # termination as before.
                    self._window.activate()
                    self._window.park_cursor(self._region)
                self._window.turn_page(
                    config.turn_method,
                    config.turn_direction,
                    config.mode,
                    config.click_point,
                )
                continue

            # New page content. Compute the SHA and mark it in-flight, then
            # issue turn_page() immediately -- before OCR/encode/add_page --
            # so the Kindle page-turn animation runs concurrently with that
            # work instead of strictly after it (Track B lookahead).
            same_streak = 0
            sha = self._sha_of(settled)
            self._checkpoint.mark_in_flight(sha)
            self._window.turn_page(
                config.turn_method,
                config.turn_direction,
                config.mode,
                config.click_point,
            )

            ocr_result = self._ocr.recognize(settled, config.mode)
            image_bytes, _fmt = self._optimizer.to_bytes(settled, config.optimize)
            self._pdf.add_page(
                image_bytes,
                page_size_pt,
                ocr_result,
                ocr_image_px_size=settled.size,
                mode=config.mode,
            )
            local_pages += 1

            self._checkpoint.record(pages_done_at_start + local_pages, output_pdf, sha)

            prev_settled = settled

        if self._pdf.page_count() == 0:
            raise RuntimeError(
                "No pages were captured; refusing to finalize an empty PDF."
            )

        # Drop the book's colophon (奥付) -- but only when this run itself
        # reached natural end-of-book (a max_pages cutoff never got there,
        # so its last page is ordinary content) and only when the caller
        # opted in via config.drop_last_page. The page_count() > 1 guard
        # avoids ever emptying the PDF when the entire scan yielded a single
        # page. finalize()'s clean save (see PdfWriter.finalize) is what
        # actually persists the removal to disk.
        if (
            reached_end_of_book
            and config.drop_last_page
            and self._pdf.page_count() > 1
        ):
            self._pdf.drop_last_page()

        self._pdf.finalize(config.title, config.author)
        # The book is complete: clear the checkpoint so a later run over the
        # same output dir/title does not inherit this run's pages_done /
        # last_page_sha (which would trip the resume-integrity warning and
        # skew the cumulative max_pages baseline).
        self._checkpoint.clear()

    def _recover_focus(self, config: RunConfig) -> None:
        """Handle Kindle losing frontmost focus mid-scan.

        Tries automatic reactivation first (covers accidental, momentary
        focus steals with no user impact). If that fails, warns once and
        falls back to passive polling -- checking `is_frontmost()` only,
        never calling `activate()` during the poll -- so a user
        intentionally switching to another app isn't fought for focus.
        Only once focus is confirmed back does this method reactivate and
        park the cursor before returning control to the caller, which
        re-captures from scratch.

        Args:
            config: The active run's configuration, for
                `focus_timeout_seconds`.

        Raises:
            RuntimeError: If focus does not return within
                `config.focus_timeout_seconds` (measured in poll counts,
                not wall-clock time, so it's deterministic under an
                injected no-op `sleep`).
        """
        if self._window.ensure_frontmost():
            self._window.park_cursor(self._region)
            return

        warnings.warn(
            "Kindle is not frontmost; scan paused. Bring Kindle to the "
            "front to resume automatically (aborting after "
            f"{config.focus_timeout_seconds:.0f}s if it does not).",
            stacklevel=2,
        )

        max_polls = math.ceil(
            config.focus_timeout_seconds / _FOCUS_POLL_INTERVAL_SECONDS
        )
        for _ in range(max_polls):
            self._sleep(_FOCUS_POLL_INTERVAL_SECONDS)
            if self._window.is_frontmost():
                self._window.activate()
                self._window.park_cursor(self._region)
                return

        raise RuntimeError(
            "Kindle did not return to the front within "
            f"{config.focus_timeout_seconds:.0f} seconds; aborting. The "
            "checkpoint is preserved; rerun to resume."
        )

    def _resolve_pages_done_at_start(self) -> int:
        """Validate resume state consistency and pick a safe starting count.

        If checkpoint.pages_done() and pdf.page_count() disagree (e.g. a
        crash left one persisted but not the other), warn and adopt the
        smaller of the two so that resuming never skips or duplicates pages.

        Returns:
            The number of pages to treat as already done before this run.
        """
        pages_done = self._checkpoint.pages_done()
        pdf_pages = self._pdf.page_count()

        if pages_done != pdf_pages:
            warnings.warn(
                f"Checkpoint pages_done ({pages_done}) and PDF page_count "
                f"({pdf_pages}) disagree; resuming from the smaller value "
                "to avoid data loss or duplicate pages.",
                stacklevel=2,
            )
            return min(pages_done, pdf_pages)

        return pages_done

    def _capture_settled(self) -> Image.Image:
        """Capture frames until the page-turn animation stabilizes.

        Polls until `detector.is_stable` returns True, then performs a
        two-stage re-validation with one additional capture to guard against
        detecting animation mid-sequence. If stability cannot be confirmed
        within `max_stabilize_polls`, a timeout warning is issued before
        returning the final frame.

        Returns:
            The last captured frame: either the last of the stable sequence,
            or, if stability is never reached, the final frame captured
            before timeout.
        """
        frames = [self._capturer.capture(self._region)]
        stable_detected = False

        for poll_count in range(self._max_stabilize_polls):
            self._sleep(_STABILIZE_POLL_INTERVAL_SECONDS)
            frames.append(self._capturer.capture(self._region))

            if self._detector.is_stable(frames):
                stable_detected = True
                # Two-stage re-validation: confirm stability with one more capture.
                self._sleep(_STABILIZE_POLL_INTERVAL_SECONDS)
                frames.append(self._capturer.capture(self._region))

                # Re-check after the additional capture.
                if self._detector.is_stable(frames):
                    # Stability confirmed; return the final frame of the stable pair.
                    return frames[-1]

                # Re-validation failed; restart the stabilization search.
                stable_detected = False

        # Exhausted all polls without confirming stability.
        if not stable_detected:
            warnings.warn(
                f"Page-turn animation did not stabilize within "
                f"{self._max_stabilize_polls} polls; returning the final captured "
                "frame. This may lead to a blurred/mid-animation capture.",
                stacklevel=2,
            )

        return frames[-1]

    @staticmethod
    def _sha_of(image: Image.Image) -> str:
        """Compute a SHA-256 hex digest of an image's raw pixel bytes."""
        return hashlib.sha256(image.tobytes()).hexdigest()
