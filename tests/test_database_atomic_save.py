"""Tests for atomic database save to prevent corruption."""

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from vdj_manager.core.database import VDJDatabase, _verify_output


@pytest.fixture
def db_with_song(tmp_path):
    """Create a minimal VDJ database with one song."""
    db_path = tmp_path / "database.xml"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\r\n'
        '<VirtualDJ_Database Version="2024">\r\n'
        '  <Song FilePath="/test/song.mp3">\r\n'
        '    <Tags Author="Artist" Title="Title" />\r\n'
        "  </Song>\r\n"
        "</VirtualDJ_Database>\r\n"
    )
    db_path.write_bytes(xml.encode("utf-8"))
    db = VDJDatabase(db_path)
    db.load()
    return db


class TestAtomicSave:
    """Tests for atomic save via temp file + os.replace."""

    def test_save_produces_valid_file(self, db_with_song):
        """Save should produce a valid, readable database file."""
        db_with_song.save()
        # Reload and verify
        db2 = VDJDatabase(db_with_song.db_path)
        db2.load()
        assert len(db2.songs) > 0

    def test_save_uses_atomic_replace(self, db_with_song):
        """Save should write to .tmp then os.replace to the target path."""
        with patch("vdj_manager.core.database.os.replace", wraps=os.replace) as mock_replace:
            db_with_song.save()
            mock_replace.assert_called_once()
            args = mock_replace.call_args[0]
            assert args[0].endswith(".xml.tmp")
            assert args[1] == str(db_with_song.db_path)

    def test_save_cleans_up_temp_on_failure(self, db_with_song, tmp_path):
        """If os.replace fails, temp file should be cleaned up."""
        tmp_file = db_with_song.db_path.with_suffix(".xml.tmp")

        with patch("vdj_manager.core.database.os.replace", side_effect=OSError("disk full")):
            with pytest.raises(OSError, match="disk full"):
                db_with_song.save()

        # Temp file should be cleaned up
        assert not tmp_file.exists()
        # Original file should still exist and be valid
        assert db_with_song.db_path.exists()

    def test_save_does_not_corrupt_on_write_failure(self, db_with_song):
        """Original database should remain intact if save fails mid-write."""
        # Read original content
        original_content = db_with_song.db_path.read_bytes()

        # Make write_bytes fail on the temp file
        with patch.object(Path, "write_bytes", side_effect=OSError("write failed")):
            with pytest.raises(IOError):
                db_with_song.save()

        # Original file should be unchanged
        assert db_with_song.db_path.read_bytes() == original_content

    def test_no_temp_file_left_after_successful_save(self, db_with_song):
        """After a successful save, no .xml.tmp file should remain."""
        db_with_song.save()
        tmp_file = db_with_song.db_path.with_suffix(".xml.tmp")
        assert not tmp_file.exists()


class TestSaveVerification:
    """The new file must parse back to the same songs before it replaces the old."""

    def test_unparseable_output_leaves_original_untouched(self, db_with_song):
        original = db_with_song.db_path.read_bytes()
        db_with_song.update_song_tags("/test/song.mp3", User2="#new")
        with patch("vdj_manager.core.database.etree.fromstring", side_effect=_syntax_error()):
            with pytest.raises(RuntimeError, match="not valid XML"):
                db_with_song.save()
        assert db_with_song.db_path.read_bytes() == original
        assert not db_with_song.db_path.with_suffix(".xml.tmp").exists()

    def test_song_count_mismatch_refused(self, db_with_song):
        with pytest.raises(RuntimeError, match="0 songs in output, expected 1"):
            _verify_output(b'<?xml version="1.0" encoding="UTF-8"?><VirtualDJ_Database />', 1)


def _syntax_error():
    from lxml import etree

    try:
        etree.fromstring(b"<broken")
    except etree.XMLSyntaxError as e:
        return e
    raise AssertionError("expected a syntax error")


class TestVirtualDJRunning:
    @pytest.fixture(autouse=True)
    def _virtualdj_closed(self):
        """Override the conftest stub: these tests exercise the real check."""

    def test_detects_process(self):
        from vdj_manager.core.database import virtualdj_running

        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            assert virtualdj_running()
            run.return_value.returncode = 1
            assert not virtualdj_running()

    def test_no_pgrep_means_not_running(self):
        from vdj_manager.core.database import virtualdj_running

        with patch("subprocess.run", side_effect=FileNotFoundError):
            assert not virtualdj_running()


class TestSaveRefusedWhileVirtualDJRuns:
    """VirtualDJ rewrites database.xml on quit: no save may land under it."""

    def test_save_refuses_and_leaves_file_untouched(self, db_with_song):
        from vdj_manager.core.database import VirtualDJRunningError

        before = db_with_song.db_path.read_bytes()
        db_with_song.update_song_tags("/test/song.mp3", Title="Changed")

        with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
            with pytest.raises(VirtualDJRunningError):
                db_with_song.save()
        assert db_with_song.db_path.read_bytes() == before

    def test_export_to_other_path_is_allowed(self, db_with_song, tmp_path):
        with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
            db_with_song.save(tmp_path / "copy.xml")
        assert (tmp_path / "copy.xml").exists()


class TestDirtyFlag:
    def test_mutation_marks_dirty_and_save_clears(self, db_with_song):
        assert not db_with_song.dirty
        assert not db_with_song.update_song_tags("/missing.mp3", Title="x")
        assert not db_with_song.dirty
        db_with_song.update_song_tags("/test/song.mp3", Title="Changed")
        assert db_with_song.dirty
        db_with_song.save()
        assert not db_with_song.dirty

    def test_failed_save_and_export_keep_dirty(self, db_with_song, tmp_path):
        db_with_song.remove_song("/test/song.mp3")
        db_with_song.save(tmp_path / "copy.xml")
        assert db_with_song.dirty
        with patch("vdj_manager.core.database.virtualdj_running", return_value=True):
            with pytest.raises(RuntimeError):
                db_with_song.save()
        assert db_with_song.dirty

    def test_edit_during_background_write_stays_dirty(self, db_with_song):
        """The GUI writes a snapshot in a worker: later edits must not be lost."""
        from vdj_manager.core.database import write_snapshot

        db_with_song.update_song_tags("/test/song.mp3", Title="First")
        snapshot = db_with_song.snapshot()
        db_with_song.update_song_tags("/test/song.mp3", Title="Second")  # while writing
        write_snapshot(snapshot)
        db_with_song.mark_saved(snapshot)

        assert db_with_song.dirty
        on_disk = VDJDatabase(db_with_song.db_path)
        on_disk.load()
        assert on_disk.get_song("/test/song.mp3").tags.title == "First"
        db_with_song.save()
        assert not db_with_song.dirty
