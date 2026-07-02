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

    def record(
        self, page_number: int, output_pdf: str, last_page_sha: str
    ) -> None:
        """Record checkpoint state and persist to file.

        Updates internal state and performs atomic write to JSON file.
        On error, temporary files are cleaned up to prevent corruption.

        Args:
            page_number: Number of pages processed (updates pages_done).
            output_pdf: Path to output PDF file.
            last_page_sha: SHA hash of last page image.
        """
        # Update internal state
        self._pages_done = page_number
        self._output_pdf = output_pdf
        self._last_page_sha = last_page_sha

        # Build JSON structure
        data = {
            "pages_done": self._pages_done,
            "output_pdf": self._output_pdf,
            "last_page_sha": self._last_page_sha,
        }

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

    def clear(self) -> None:
        """Clear checkpoint state and delete checkpoint file.

        Resets internal state to initial values and removes the checkpoint file
        if it exists. Safe to call when file doesn't exist.
        """
        # Reset internal state
        self._pages_done = 0
        self._output_pdf = None
        self._last_page_sha = None

        # Delete file if it exists
        if self.path.exists():
            self.path.unlink()
