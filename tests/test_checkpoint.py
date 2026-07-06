"""Tests for Checkpoint persistence layer."""

import json
from pathlib import Path

from kindle2pdf.checkpoint import Checkpoint


class TestCheckpointNew:
    """Tests for Checkpoint with no existing file."""

    def test_new_checkpoint_has_zero_pages(self, tmp_path: Path) -> None:
        """New checkpoint starts with 0 pages done."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        assert checkpoint.pages_done() == 0

    def test_new_checkpoint_has_no_output_pdf(self, tmp_path: Path) -> None:
        """New checkpoint has no output PDF path."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        assert checkpoint.output_pdf() is None

    def test_new_checkpoint_has_no_last_page_sha(self, tmp_path: Path) -> None:
        """New checkpoint has no last page SHA."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        assert checkpoint.last_page_sha() is None


class TestCheckpointRecord:
    """Tests for Checkpoint.record() method."""

    def test_record_updates_pages_done(self, tmp_path: Path) -> None:
        """record() updates pages_done."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        assert checkpoint.pages_done() == 42

    def test_record_updates_output_pdf(self, tmp_path: Path) -> None:
        """record() updates output_pdf."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(10, "/path/to/output.pdf", "abc123")

        assert checkpoint.output_pdf() == "/path/to/output.pdf"

    def test_record_updates_last_page_sha(self, tmp_path: Path) -> None:
        """record() updates last_page_sha."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(10, "/path/to/output.pdf", "abc123")

        assert checkpoint.last_page_sha() == "abc123"

    def test_record_persists_to_file(self, tmp_path: Path) -> None:
        """record() persists state to JSON file."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        assert checkpoint_file.exists()
        with open(checkpoint_file, "r") as f:
            data = json.load(f)
        assert data["pages_done"] == 42
        assert data["output_pdf"] == "/path/to/output.pdf"
        assert data["last_page_sha"] == "abc123"

    def test_record_persists_to_json_structure(self, tmp_path: Path) -> None:
        """record() writes correct JSON structure."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(5, "/out.pdf", "xyz789")

        with open(checkpoint_file, "r") as f:
            data = json.load(f)

        assert set(data.keys()) == {"pages_done", "output_pdf", "last_page_sha"}


class TestCheckpointLoad:
    """Tests for loading persisted Checkpoint state."""

    def test_load_recovers_pages_done(self, tmp_path: Path) -> None:
        """Creating new Checkpoint with existing file recovers pages_done."""
        checkpoint_file = tmp_path / "checkpoint.json"
        first = Checkpoint(checkpoint_file)
        first.record(42, "/path/to/output.pdf", "abc123")

        second = Checkpoint(checkpoint_file)

        assert second.pages_done() == 42

    def test_load_recovers_output_pdf(self, tmp_path: Path) -> None:
        """Creating new Checkpoint with existing file recovers output_pdf."""
        checkpoint_file = tmp_path / "checkpoint.json"
        first = Checkpoint(checkpoint_file)
        first.record(42, "/path/to/output.pdf", "abc123")

        second = Checkpoint(checkpoint_file)

        assert second.output_pdf() == "/path/to/output.pdf"

    def test_load_recovers_last_page_sha(self, tmp_path: Path) -> None:
        """Creating new Checkpoint with existing file recovers last_page_sha."""
        checkpoint_file = tmp_path / "checkpoint.json"
        first = Checkpoint(checkpoint_file)
        first.record(42, "/path/to/output.pdf", "abc123")

        second = Checkpoint(checkpoint_file)

        assert second.last_page_sha() == "abc123"

    def test_load_all_fields_recovered(self, tmp_path: Path) -> None:
        """All checkpoint fields are recovered from file."""
        checkpoint_file = tmp_path / "checkpoint.json"
        first = Checkpoint(checkpoint_file)
        first.record(100, "/path/to/final.pdf", "sha256hash")

        second = Checkpoint(checkpoint_file)

        assert second.pages_done() == 100
        assert second.output_pdf() == "/path/to/final.pdf"
        assert second.last_page_sha() == "sha256hash"


class TestCheckpointClear:
    """Tests for Checkpoint.clear() method."""

    def test_clear_resets_pages_done(self, tmp_path: Path) -> None:
        """clear() resets pages_done to 0."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        checkpoint.clear()

        assert checkpoint.pages_done() == 0

    def test_clear_resets_output_pdf(self, tmp_path: Path) -> None:
        """clear() resets output_pdf to None."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        checkpoint.clear()

        assert checkpoint.output_pdf() is None

    def test_clear_resets_last_page_sha(self, tmp_path: Path) -> None:
        """clear() resets last_page_sha to None."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        checkpoint.clear()

        assert checkpoint.last_page_sha() is None

    def test_clear_deletes_file(self, tmp_path: Path) -> None:
        """clear() deletes the checkpoint file."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.record(42, "/path/to/output.pdf", "abc123")

        assert checkpoint_file.exists()

        checkpoint.clear()

        assert not checkpoint_file.exists()

    def test_clear_safe_when_file_not_exists(self, tmp_path: Path) -> None:
        """clear() is safe to call when file doesn't exist."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        # Should not raise
        checkpoint.clear()

        assert not checkpoint_file.exists()


class TestCheckpointInFlight:
    """Tests for the in_flight marker used to detect a crash between
    turn_page() and the following OCR/PDF-append/record() (Track B page-turn
    lookahead): mark_in_flight() persists a marker before turn_page() fires,
    and record()/clear() erase it once the page is safely committed."""

    def test_new_checkpoint_has_no_in_flight_sha(self, tmp_path: Path) -> None:
        """New checkpoint starts with no in_flight marker."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        assert checkpoint.in_flight_sha() is None

    def test_mark_in_flight_readable_from_new_instance(self, tmp_path: Path) -> None:
        """mark_in_flight() persists so a separate Checkpoint instance over
        the same file (e.g. after a crash and restart) can read it back."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.mark_in_flight("deadbeef")

        second = Checkpoint(checkpoint_file)
        assert second.in_flight_sha() == "deadbeef"

    def test_mark_in_flight_preserves_existing_state(self, tmp_path: Path) -> None:
        """mark_in_flight() must not clobber pages_done/output_pdf/last_page_sha
        already recorded -- it adds a marker on top of the current state."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.record(3, "/path/to/output.pdf", "abc123")

        checkpoint.mark_in_flight("deadbeef")

        second = Checkpoint(checkpoint_file)
        assert second.pages_done() == 3
        assert second.output_pdf() == "/path/to/output.pdf"
        assert second.last_page_sha() == "abc123"
        assert second.in_flight_sha() == "deadbeef"

    def test_record_clears_in_flight(self, tmp_path: Path) -> None:
        """record() (the successful commit) must erase the in_flight marker,
        both in memory and on disk."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.mark_in_flight("deadbeef")

        checkpoint.record(1, "/path/to/output.pdf", "abc123")

        assert checkpoint.in_flight_sha() is None
        second = Checkpoint(checkpoint_file)
        assert second.in_flight_sha() is None

    def test_clear_clears_in_flight(self, tmp_path: Path) -> None:
        """clear() (book completion) must erase the in_flight marker too."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)
        checkpoint.mark_in_flight("deadbeef")

        checkpoint.clear()

        assert checkpoint.in_flight_sha() is None

    def test_load_legacy_json_without_in_flight_key_returns_none(
        self, tmp_path: Path
    ) -> None:
        """Checkpoint files written before this feature existed have no
        in_flight_sha key; loading them must not raise and must read as
        'no marker present' rather than crash on a missing key."""
        checkpoint_file = tmp_path / "checkpoint.json"
        legacy_data = {
            "pages_done": 7,
            "output_pdf": "/path/to/output.pdf",
            "last_page_sha": "legacy_sha",
        }
        with open(checkpoint_file, "w") as f:
            json.dump(legacy_data, f)

        checkpoint = Checkpoint(checkpoint_file)

        assert checkpoint.in_flight_sha() is None
        assert checkpoint.pages_done() == 7


class TestCheckpointAtomicity:
    """Tests for atomic write safety."""

    def test_atomic_write_no_temp_files_left(self, tmp_path: Path) -> None:
        """record() doesn't leave temporary files on success."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        checkpoint.record(10, "/path/to/output.pdf", "abc123")

        # Check no .tmp files are left
        tmp_files = list(tmp_path.glob("*.tmp"))
        assert len(tmp_files) == 0

    def test_atomic_write_overwrites_existing(self, tmp_path: Path) -> None:
        """record() safely overwrites existing checkpoint file."""
        checkpoint_file = tmp_path / "checkpoint.json"
        checkpoint = Checkpoint(checkpoint_file)

        # First record
        checkpoint.record(10, "/path/to/first.pdf", "hash1")
        assert checkpoint_file.exists()

        # Second record (overwrite)
        checkpoint.record(20, "/path/to/second.pdf", "hash2")
        assert checkpoint_file.exists()

        # Verify second record was persisted
        with open(checkpoint_file, "r") as f:
            data = json.load(f)
        assert data["pages_done"] == 20
        assert data["output_pdf"] == "/path/to/second.pdf"
        assert data["last_page_sha"] == "hash2"
