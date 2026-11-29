"""Configuration management for VDJ Manager."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Default paths
LOCAL_VDJ_DB = Path.home() / "Library/Application Support/VirtualDJ/database.xml"
MYNVME_VDJ_DB = Path("/Volumes/MyNVMe/VirtualDJ/database.xml")
BACKUP_DIR = Path.home() / ".vdj_manager/backups"
CHECKPOINT_DIR = Path.home() / ".vdj_manager/checkpoints"
LOG_DIR = Path.home() / ".vdj_manager/logs"
SERATO_LOCAL = Path.home() / "Music/_Serato_"
SERATO_MYNVME = Path("/Volumes/MyNVMe/_Serato_")

# Last.fm API key
LASTFM_API_KEY_ENV = "LASTFM_API_KEY"
LASTFM_API_KEY_FILE = Path.home() / ".vdj_manager/lastfm_api_key"


def _read_api_key(env_var: str, key_file: Path) -> str | None:
    """Return an API key from ``env_var`` or ``key_file`` (first wins)."""
    import os

    key = os.environ.get(env_var)
    if key:
        return key.strip()
    if key_file.exists():
        return key_file.read_text().strip() or None
    return None


# Where each service's API key is read from: (environment variable, file).
API_KEY_SOURCES: dict[str, tuple[str, Path]] = {
    "lastfm": (LASTFM_API_KEY_ENV, LASTFM_API_KEY_FILE),
    "acoustid": ("ACOUSTID_API_KEY", Path.home() / ".vdj_manager/acoustid_api_key"),
    "sonovault": ("SONOVAULT_API_KEY", Path.home() / ".vdj_manager/sonovault_api_key"),
}


def get_api_key(service: str) -> str | None:
    """Return the API key for ``service`` (see :data:`API_KEY_SOURCES`)."""
    return _read_api_key(*API_KEY_SOURCES[service])


def get_lastfm_api_key() -> str | None:
    """Last.fm key from LASTFM_API_KEY or ~/.vdj_manager/lastfm_api_key."""
    return get_api_key("lastfm")


def get_acoustid_api_key() -> str | None:
    """AcoustID application key (ACOUSTID_API_KEY or ~/.vdj_manager/acoustid_api_key)."""
    return get_api_key("acoustid")


def get_sonovault_api_key() -> str | None:
    """Sonovault key (SONOVAULT_API_KEY or ~/.vdj_manager/sonovault_api_key)."""
    return get_api_key("sonovault")


# Online metadata layer ("metadata:v1")
METADATA_CONFIG: dict = {
    # Text matches must reach this score (artist/title similarity x duration
    # agreement) before their ISRC/MBID is trusted for enrichment.
    "text_accept_score": 0.85,
    # Below accept but above this: stored as a "candidate" for review only.
    "text_review_score": 0.6,
    "acoustid_min_score": 0.85,
    # Re-fetch a source after this many days (errors are always retried).
    "refresh_days": 90,
    # Sonovault's free tier is 1,000 requests/month: off unless enabled.
    "use_sonovault": False,
}


# Audio file extensions
AUDIO_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".mp4",
    ".aac",
    ".flac",
    ".wav",
    ".aiff",
    ".aif",
    ".ogg",
    ".opus",
    ".wma",
    ".alac",
}

# Non-audio extensions to clean
NON_AUDIO_EXTENSIONS = {
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".mkv",
    ".avi",
    ".mov",
    ".wmv",
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".bmp",
    ".pdf",
    ".doc",
    ".docx",
    ".txt",
    ".exe",
    ".dmg",
    ".pkg",
    ".app",
    ".db",
    ".xml",
    ".json",
    ".nfo",
}

# Windows to macOS path mappings
DEFAULT_PATH_MAPPINGS = {
    # MyNVMe database mappings (D:/ = MyNVMe on Windows)
    "D:/Main/": "/Volumes/MyNVMe/Main/",
    "D:/NewMusic/": "/Volumes/MyNVMe/NewMusic/",
    "D:/deezer/": "/Volumes/MyNVMe/deezer/",
    "D:/All December 2022/": "/Volumes/MyNVMe/All December 2022/",
    "D:/Zoukables/": "/Volumes/MyNVMe/Zoukables/",
    # Local database mappings (E:/ also maps to MyNVMe)
    "E:/Main/": "/Volumes/MyNVMe/Main/",
    "E:/": "/Volumes/MyNVMe/",
}

# Extra prefixes used only to *read* audio for analysis (never applied to
# database paths by `files remap`): D: is the MyNVMe drive on Windows.
ANALYSIS_PATH_FALLBACKS = {"D:/": "/Volumes/MyNVMe/"}

# Energy analysis parameters
ENERGY_WEIGHTS = {
    "tempo": 0.35,
    "rms": 0.35,
    "spectral": 0.30,
}

# ---------------------------------------------------------------------------
# Track selection for analysis (shared by features, energy, mood, elements)
# ---------------------------------------------------------------------------

# Folder names (case-insensitive, any path component) never analyzed or tagged.
ANALYSIS_SKIP_FOLDERS = frozenset(
    {
        "mafie do-not-play music",
        "samples",
        "courses",
        "sets",
        "serato_rec",
        "vdjbackup",
    }
)
ANALYSIS_MIN_DURATION_S = 120.0  # skip tracks under 2 minutes
ANALYSIS_MAX_DURATION_S = 480.0  # skip tracks over 8 minutes

# ---------------------------------------------------------------------------
# Shared audio feature layer ("features:v2")
# ---------------------------------------------------------------------------

FEATURE_CONFIG: dict = {
    # Felt-tempo folding range [low, high). Must span at least one octave
    # (high >= 2 * low) so every tempo folds into it.
    "dance_tempo_range": (58.0, 116.0),
    # Analysis windows as fractions of track length (intro, middle, late).
    "segment_positions": (0.15, 0.5, 0.8),
    "segment_seconds": 30.0,
    "sample_rate": 22050,
    # Upper edge of the "low end" band for the low-frequency energy ratio.
    "low_freq_cutoff_hz": 150.0,
    # librosa and VirtualDJ tempos agree if within this relative tolerance
    # after octave correction.
    "tempo_agreement_tolerance": 0.04,
}

# Normalization targets
DEFAULT_LUFS_TARGET = -14.0  # Streaming standard


class Config:
    """Application configuration."""

    def __init__(
        self,
        local_db: Path | None = None,
        mynvme_db: Path | None = None,
        backup_dir: Path | None = None,
    ):
        self.local_db = local_db or LOCAL_VDJ_DB
        self.mynvme_db = mynvme_db or MYNVME_VDJ_DB
        self.backup_dir = backup_dir or BACKUP_DIR

    @property
    def primary_db(self) -> Path:
        """Return the primary (MyNVMe) database if available, else local."""
        if self.mynvme_db.exists():
            return self.mynvme_db
        return self.local_db

    def ensure_backup_dir(self) -> Path:
        """Create backup directory if it doesn't exist."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        return self.backup_dir


def setup_logging(verbose: bool = False) -> None:
    """Configure centralized logging with console and file handlers.

    Sets up the ``vdj_manager`` logger namespace with a rotating file
    handler (``~/.vdj_manager/logs/vdj_manager.log``) and a console
    handler. All child loggers (e.g. ``vdj_manager.analysis.energy``)
    inherit these handlers automatically.

    Args:
        verbose: If True, set console level to DEBUG; otherwise INFO.
                 The file handler always captures DEBUG.
    """
    level = logging.DEBUG if verbose else logging.INFO

    root = logging.getLogger("vdj_manager")
    root.setLevel(logging.DEBUG)

    # Avoid duplicate handlers on repeated calls
    if root.handlers:
        return

    log_format = "%(asctime)s %(name)s %(levelname)s %(message)s"
    date_format = "%Y-%m-%d %H:%M:%S"

    # Console handler
    console = logging.StreamHandler()
    console.setLevel(level)
    console.setFormatter(logging.Formatter(log_format, datefmt=date_format))
    root.addHandler(console)

    # Rotating file handler: 5 MB max, keep 3 backups
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        LOG_DIR / "vdj_manager.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(log_format, datefmt=date_format))
    root.addHandler(file_handler)


# Global config instance
config = Config()
