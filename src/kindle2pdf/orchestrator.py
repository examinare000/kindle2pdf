"""Streaming pipeline orchestrator for kindle2pdf.

Drives the capture -> stabilize -> detect -> OCR -> optimize -> PDF append
-> checkpoint record -> turn-page loop one page at a time. All external
boundaries (screen capture, page diffing, OCR, image encoding, PDF writing,
window control, checkpoint persistence) are injected so the loop itself is
pure and independently testable (see tests/test_orchestrator.py).
"""

import hashlib
import time
import warnings
from typing import Callable, Optional

from PIL import Image

from kindle2pdf.models import RunConfig, ScreenRegion

# Short constant wait between stabilization polls while waiting for the
# Kindle page-turn animation to settle. Overridden with a no-op in tests via
# the injected `sleep` callable.
_STABILIZE_POLL_INTERVAL_SECONDS = 0.3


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

        while pages_done_at_start + local_pages < config.max_pages:
            settled = self._capture_settled()

            # On resume, prevent double-appending the last page from the
            # interrupted run if it's still displayed (turn hasn't progressed yet).
            if (
                prev_settled is None
                and prev_sha is not None
                and self._sha_of(settled) == prev_sha
            ):
                # This is the already-committed last page from a prior run,
                # still on screen. Discard and turn to proceed.
                prev_sha = None  # One-time check: don't repeat on next iteration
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
                    break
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

        self._pdf.finalize(config.title, config.author)
        # The book is complete: clear the checkpoint so a later run over the
        # same output dir/title does not inherit this run's pages_done /
        # last_page_sha (which would trip the resume-integrity warning and
        # skew the cumulative max_pages baseline).
        self._checkpoint.clear()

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
