"""Checkpoint: Persistence for streaming processing recovery."""

import json
import os
import tempfile
from pathlib import Path


class Checkpoint:
    """Manages checkpoint state for resumable streaming processing.

    Tracks pages processed, output PDF path, and last page SHA for recovery
    from interruptions during large document processing.
    """

    def __init__(self, path: Path) -> None:
        """Initialize Checkpoint with a file path.

        If the checkpoint file exists, load state from it.
        Otherwise, initialize with default values.

        Args:
            path: File path where checkpoint will be persisted.
        """
        self.path = Path(path)
        self._pages_done = 0
        self._output_pdf: str | None = None
        self._last_page_sha: str | None = None
        self._in_flight_sha: str | None = None

        # Load existing checkpoint if file exists
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        """Load checkpoint state from JSON file.

        Raises:
            json.JSONDecodeError: If file is corrupted (propagated, not suppressed).
        """
        with open(self.path, "r") as f:
            data = json.load(f)

        self._pages_done = data["pages_done"]
        self._output_pdf = data["output_pdf"]
        self._last_page_sha = data["last_page_sha"]
        # Legacy checkpoint files (written before the in_flight marker was
        # introduced) lack this key entirely; treat that as "no marker".
        self._in_flight_sha = data.get("in_flight_sha")

    def pages_done(self) -> int:
        """Get number of pages processed.

        Returns:
            Number of pages completed in the stream.
        """
        return self._pages_done

    def output_pdf(self) -> str | None:
        """Get output PDF file path.

        Returns:
            Path to the output PDF file, or None if not set.
        """
        return self._output_pdf

    def last_page_sha(self) -> str | None:
        """Get SHA hash of the last processed page image.

        Returns:
            SHA hash string, or None if not set.
        """
        return self._last_page_sha

    def in_flight_sha(self) -> str | None:
        """Get the SHA of the page currently mid-commit (turn_page issued but
        not yet followed by a successful record()), or None if none pending.

        Used on startup to detect a crash that happened after turn_page() was
        issued but before OCR/PDF-append/record() completed -- see
        mark_in_flight().

        Returns:
            SHA hash string of the in-flight page, or None if not set.
        """
        return self._in_flight_sha

    def record(
        self, page_number: int, output_pdf: str, last_page_sha: str
    ) -> None:
        """Record checkpoint state and persist to file.

        Updates internal state and performs atomic write to JSON file. This
        marks the page as safely committed, so any in_flight marker set by a
        preceding mark_in_flight() call is cleared.
        On error, temporary files are cleaned up to prevent corruption.

        Args:
            page_number: Number of pages processed (updates pages_done).
            output_pdf: Path to output PDF file.
            last_page_sha: SHA hash of last page image.
        """
        self._pages_done = page_number
        self._output_pdf = output_pdf
        self._last_page_sha = last_page_sha
        self._in_flight_sha = None
        self._persist()

    def mark_in_flight(self, sha: str) -> None:
        """Persist a marker that a page-turn has been issued for `sha` ahead
        of OCR/PDF-append/record() completing (Track B lookahead: turn_page()
        fires immediately after capture so the Kindle turn animation overlaps
        with OCR/encode work). If the process crashes before record() runs,
        the next startup can detect this via in_flight_sha() and warn.

        Args:
            sha: SHA hash of the page image whose commit is now in flight.
        """
        self._in_flight_sha = sha
        self._persist()

    def clear(self) -> None:
        """Clear checkpoint state and delete checkpoint file.

        Resets internal state (including any in_flight marker) to initial
        values and removes the checkpoint file if it exists. Safe to call
        when file doesn't exist.
        """
        # Reset internal state
        self._pages_done = 0
        self._output_pdf = None
        self._last_page_sha = None
        self._in_flight_sha = None

        # Delete file if it exists
        if self.path.exists():
            self.path.unlink()

    def _persist(self) -> None:
        """Atomically write current in-memory state to the checkpoint file.

        Uses a temp-file-then-os.replace pattern so a crash mid-write never
        leaves a corrupted checkpoint file. in_flight_sha is omitted from the
        JSON when unset, keeping the on-disk shape unchanged (and the
        existing 3-key JSON structure test valid) for the common case where
        no page-turn is currently in flight.
        """
        data = {
            "pages_done": self._pages_done,
            "output_pdf": self._output_pdf,
            "last_page_sha": self._last_page_sha,
        }
        if self._in_flight_sha is not None:
            data["in_flight_sha"] = self._in_flight_sha

        # Atomic write: temp file then replace
        # Use same directory as target to ensure os.replace is atomic
        self.path.parent.mkdir(parents=True, exist_ok=True)

        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.path.parent,
                delete=False,
                suffix=".tmp",
            ) as tmp_file:
                tmp_path = tmp_file.name
                json.dump(data, tmp_file)

            # Atomic replace
            os.replace(tmp_path, self.path)
        except Exception:
            # Clean up temp file if write or replace fails
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise
