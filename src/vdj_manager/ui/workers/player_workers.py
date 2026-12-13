"""Background workers for the player panel."""

from PySide6.QtCore import QThread, Signal


class WaveformWorker(QThread):
    """Generate waveform peaks in a background thread.

    Signals:
        peaks_ready(str, object): (file_path, numpy peak array)
        error(str, str): (file_path, error message)
    """

    peaks_ready = Signal(str, object)
    error = Signal(str, str)

    def __init__(self, file_path: str, width: int = 800, parent=None):
        super().__init__(parent)
        self._file_path = file_path
        self._width = width

    def run(self) -> None:
        try:
            from vdj_manager.player.paths import media_path
            from vdj_manager.player.waveform import WaveformCache, generate_waveform_peaks

            local = media_path(self._file_path)  # cache + decode the real file
            cache = WaveformCache()
            cached = cache.get(local, self._width)
            if cached is not None:
                self.peaks_ready.emit(self._file_path, cached)
                return

            peaks = generate_waveform_peaks(local, self._width)
            cache.put(local, peaks, self._width)
            self.peaks_ready.emit(self._file_path, peaks)
        except Exception as e:
            self.error.emit(self._file_path, str(e))
