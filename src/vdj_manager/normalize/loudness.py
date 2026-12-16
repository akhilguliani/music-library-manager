"""LUFS loudness measurement using ffmpeg."""

import json
import logging
import math
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def run_ffmpeg(args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run ffmpeg and capture its output as text. ffmpeg echoes the file's
    tag values, some of them binary (``WM/...`` PRIV frames), so undecodable
    bytes are replaced instead of failing the run."""
    return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)


class LoudnessMeasurer:
    """Measure audio loudness in LUFS using ffmpeg."""

    _verified_paths: set[str] = set()

    def __init__(self, ffmpeg_path: str = "ffmpeg"):
        """Initialize loudness measurer.

        Args:
            ffmpeg_path: Path to ffmpeg binary
        """
        self.ffmpeg_path = ffmpeg_path
        self._verify_ffmpeg()

    def _verify_ffmpeg(self) -> None:
        """Verify ffmpeg is available (cached per path)."""
        if self.ffmpeg_path in LoudnessMeasurer._verified_paths:
            return

        try:
            result = run_ffmpeg([self.ffmpeg_path, "-version"], timeout=5)
            if result.returncode != 0:
                raise RuntimeError("ffmpeg not functional")
        except FileNotFoundError:
            raise RuntimeError(f"ffmpeg not found at: {self.ffmpeg_path}")
        except subprocess.TimeoutExpired:
            raise RuntimeError("ffmpeg timed out")

        LoudnessMeasurer._verified_paths.add(self.ffmpeg_path)

    def measure(self, file_path: str) -> float | None:
        """Measure integrated loudness of an audio file.

        Args:
            file_path: Path to audio file

        Returns:
            Integrated loudness in LUFS, or None on error
        """
        if not Path(file_path).exists():
            return None

        try:
            # Use ffmpeg with loudnorm filter to measure loudness
            result = run_ffmpeg(
                [
                    self.ffmpeg_path,
                    "-i",
                    file_path,
                    "-af",
                    "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                    "-f",
                    "null",
                    "-",
                ],
                timeout=120,
            )

            # Parse loudnorm output from stderr
            stderr = result.stderr
            return self._parse_loudnorm_output(stderr)

        except subprocess.TimeoutExpired:
            logger.warning("ffmpeg timed out measuring %s", file_path)
            return None
        except Exception as e:
            logger.error("Failed to measure loudness for %s: %s", file_path, e)
            return None

    @staticmethod
    def _parse_ffmpeg_json(stderr: str) -> dict | None:
        """Parse JSON block from ffmpeg stderr output.

        Args:
            stderr: ffmpeg stderr output

        Returns:
            Parsed JSON dict, or None if no valid JSON found
        """
        # loudnorm prints its block last. Tag values echoed earlier can hold
        # braces of their own (``id3v2_priv.AverageLevel: {+``), so search
        # backwards for the last block that parses.
        start = stderr.rfind("{")
        while start != -1:
            end = stderr.find("}", start)
            if end != -1:
                try:
                    data = json.loads(stderr[start : end + 1])
                except (json.JSONDecodeError, ValueError):
                    data = None
                if isinstance(data, dict):
                    return data
            start = stderr.rfind("{", 0, start)
        return None

    def _parse_loudnorm_output(self, stderr: str) -> float | None:
        """Parse loudnorm JSON output from ffmpeg stderr.

        Args:
            stderr: ffmpeg stderr output

        Returns:
            Integrated loudness in LUFS
        """
        data = self._parse_ffmpeg_json(stderr)
        if data is None:
            return None

        input_i = data.get("input_i")
        if input_i is None:
            return None

        try:
            value = float(input_i)
        except (TypeError, ValueError):
            return None
        # "-inf" (silence) and positive readings are not loudness values.
        return value if math.isfinite(value) and value <= 0 else None

    def measure_detailed(self, file_path: str) -> dict | None:
        """Get detailed loudness measurements.

        Args:
            file_path: Path to audio file

        Returns:
            Dict with integrated, true peak, LRA values
        """
        if not Path(file_path).exists():
            return None

        try:
            result = run_ffmpeg(
                [
                    self.ffmpeg_path,
                    "-i",
                    file_path,
                    "-af",
                    "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
                    "-f",
                    "null",
                    "-",
                ],
                timeout=120,
            )

            data = self._parse_ffmpeg_json(result.stderr)
            if data is not None:
                return {
                    "integrated": float(data.get("input_i", 0)),
                    "true_peak": float(data.get("input_tp", 0)),
                    "lra": float(data.get("input_lra", 0)),
                    "threshold": float(data.get("input_thresh", 0)),
                }

        except Exception as e:
            logger.error("Failed to get detailed measurement for %s: %s", file_path, e)

        return None
