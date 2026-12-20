"""Tests for normalization processor."""

from vdj_manager.normalize.processor import NormalizationProcessor, NormalizationResult


class TestNormalizationResult:
    def test_successful_result(self):
        """Test creating a successful result."""
        result = NormalizationResult(
            file_path="/path/track.mp3", success=True, current_lufs=-10.5, gain_db=-3.5
        )

        assert result.success
        assert result.current_lufs == -10.5
        assert result.gain_db == -3.5
        assert result.error is None

    def test_failed_result(self):
        """Test creating a failed result."""
        result = NormalizationResult(
            file_path="/path/track.mp3", success=False, error="File not found"
        )

        assert not result.success
        assert result.error == "File not found"
        assert result.current_lufs is None


class TestNormalizationProcessor:
    def test_init_default_workers(self):
        """Test processor initialization with default workers."""
        processor = NormalizationProcessor()

        assert processor.target_lufs == -14.0
        assert processor.max_workers >= 1

    def test_init_custom_settings(self):
        """Test processor with custom settings."""
        processor = NormalizationProcessor(target_lufs=-16.0, max_workers=4)

        assert processor.target_lufs == -16.0
        assert processor.max_workers == 4
