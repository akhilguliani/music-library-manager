"""D:/ database paths resolve to the local file for playback, art and waveform."""

from unittest.mock import MagicMock, patch

import numpy as np

from vdj_manager.player.paths import media_path

LOCAL = "/Volumes/MyNVMe/m/a.mp3"


def _resolve(path):
    return LOCAL if path == "D:/m/a.mp3" else None


@patch("vdj_manager.analysis.track_filter.TrackResolver.local_path", side_effect=_resolve)
def test_media_path_falls_back_to_the_given_path(_):
    assert media_path("D:/m/a.mp3") == LOCAL
    assert media_path("/elsewhere.mp3") == "/elsewhere.mp3"


@patch("vdj_manager.analysis.track_filter.TrackResolver.local_path", side_effect=_resolve)
def test_album_art_reads_the_local_file(_):
    from vdj_manager.player.album_art import extract_album_art

    with patch("mutagen.File", return_value=None) as mutagen_file:
        extract_album_art("D:/m/a.mp3")
    mutagen_file.assert_called_once_with(LOCAL)


@patch("vdj_manager.analysis.track_filter.TrackResolver.local_path", side_effect=_resolve)
def test_waveform_worker_decodes_local_file_but_reports_db_path(_):
    from vdj_manager.ui.workers.player_workers import WaveformWorker

    cache = MagicMock()
    cache.get.return_value = None
    peaks = np.zeros(4)
    with (
        patch("vdj_manager.player.waveform.WaveformCache", return_value=cache),
        patch("vdj_manager.player.waveform.generate_waveform_peaks", return_value=peaks) as gen,
    ):
        worker = WaveformWorker("D:/m/a.mp3", 4)
        got = []
        worker.peaks_ready.connect(lambda path, p: got.append(path))
        worker.run()  # synchronously
    gen.assert_called_once_with(LOCAL, 4)
    cache.put.assert_called_once_with(LOCAL, peaks, 4)
    assert got == ["D:/m/a.mp3"]  # the panel matches it against the current track
