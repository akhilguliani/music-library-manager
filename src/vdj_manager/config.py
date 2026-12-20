"""Configuration management for VDJ Manager."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Default paths
LOCAL_VDJ_DB = Path.home() / "Library/Application Support/VirtualDJ/database.xml"
MYNVME_VDJ_DB = Path("/Volumes/MyNVMe/VirtualDJ/database.xml")
BACKUP_DIR = Path.home() / ".vdj_manager/backups"
# Which database backups ``BackupManager.prune`` keeps, per database: the
# newest ``keep_recent``, the newest of each day for ``daily_days`` days, and
# the newest of each month before that. ``auto``: prune after every backup
# (``vdj-manager db prune-backups`` previews what would go).
BACKUP_RETENTION: dict = {"keep_recent": 10, "daily_days": 30, "auto": True}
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


# ---------------------------------------------------------------------------
# Dance mood vocabulary (Phase 3, `analyze dance-tags`)
# ---------------------------------------------------------------------------

# Bump when the vocabulary, mapping or scoring changes; recorded in the tag
# history with every run so old and new tags can be told apart.
DANCE_VOCAB_VERSION = "dance-v1"
# Energy 1-10 learned from MIK (Phase 2); bump when the model inputs change.
ENERGY_SCALE_VERSION = "energy-v2"  # v2: duplicates share a CV fold

# Tag history (separate from the analysis cache so clearing caches never
# loses it).
TAG_HISTORY_DB = Path.home() / ".vdj_manager/tags.db"
# User labels for fine-tuning (ground truth: never cleared with caches).
LABELS_DB = Path.home() / ".vdj_manager/labels.db"

# Pace: every scored track gets exactly one of these, from a single "drive"
# score. Shares are the fraction of the library below/above the cut points.
DANCE_PACE: dict = {
    "tags": ("chill", "groove", "drive"),
    "low_share": 0.25,
    "high_share": 0.25,
    "mtg": ["energetic", "upbeat", "party"],
    "signals": {
        "+mood_party": 1.0,
        "+arousal": 1.0,
        "+onset_density_mean": 0.5,
        "-mood_relaxed": 1.0,
    },
}

# Threshold-based tags: a tag is written when its score reaches the level
# that the top ``share`` of the library reaches (scaled by strictness).
# Score = weighted mean of library percentiles of the mapped MTG-Jamendo
# classes (as one input) and of each signal (+ higher is more, - lower is
# more). ``requires`` lists model outputs that must exist for the tag.
DANCE_VOCAB: dict[str, dict] = {
    "crowd-pleaser": {"share": 0.20, "signals": {"+approachability": 1.0}},
    "deep-cut": {"share": 0.20, "signals": {"-approachability": 1.0}},
    "sensual": {
        "share": 0.15,
        "mtg": ["sexy", "deep", "cool", "romantic"],
        "signals": {"+mood_relaxed": 0.5, "-mood_happy": 0.5, "-mood_aggressive": 0.5},
    },
    "romantic": {
        "share": 0.15,
        "mtg": ["love", "romantic", "ballad", "soft"],
        "signals": {"-mood_aggressive": 0.5},
    },
    "melancholic": {
        "share": 0.12,
        "mtg": ["sad", "melancholic", "emotional", "drama"],
        "signals": {"+mood_sad": 1.0, "-valence": 1.0},
    },
    "uplifting": {
        "share": 0.15,
        "mtg": ["happy", "positive", "uplifting", "hopeful", "inspiring", "motivational"],
        "signals": {"+mood_happy": 1.0, "+valence": 1.0},
    },
    "playful": {
        "share": 0.12,
        "mtg": ["fun", "funny", "summer", "party", "upbeat"],
        "signals": {"+mood_party": 0.5, "+mood_happy": 0.5},
    },
    "dark": {
        "share": 0.10,
        "mtg": ["dark", "heavy"],
        "signals": {"+mood_aggressive": 1.0, "-valence": 0.5, "-centroid_mean": 0.5},
    },
    "dreamy": {
        "share": 0.10,
        "mtg": ["dream", "space", "meditative", "soundscape", "calm", "nature"],
        "signals": {
            "+mood_relaxed": 0.5,
            "-onset_density_mean": 0.5,
            "-percussive_ratio_mean": 0.5,
        },
    },
    "epic": {
        "share": 0.08,
        "mtg": ["epic", "dramatic", "action", "adventure", "powerful"],
        "signals": {"+loudness_range": 1.0, "+arousal": 0.5},
    },
    "acoustic": {"share": 0.12, "signals": {"+mood_acoustic": 1.0}},
    "percussive": {
        "share": 0.12,
        "signals": {
            "+percussive_ratio_mean": 1.0,
            "+low_ratio_mean": 0.5,
            "+onset_density_mean": 0.5,
        },
    },
    # Vocals (experimental: the gender head misreads high male voices).
    "instrumental": {
        "share": 0.06,
        "signals": {"-voice_instrumental": 1.0},
        "requires": ["voice_instrumental"],
    },
    "female-vocal": {
        "share": 0.06,
        "signals": {"+gender": 1.0, "+voice_instrumental": 1.0},
        "requires": ["voice_instrumental", "gender"],
    },
}

# ---------------------------------------------------------------------------
# Elements (Phase 4, `analyze elements`)
# ---------------------------------------------------------------------------

ELEMENTS_VERSION = "elements-v3"  # v3: duplicates share a CV fold
# The user's hand-built Elements folder: its tier lists seed the classifier.
# Seeds are snapshotted to ELEMENT_SEEDS_FILE on first use, so rebuilding the
# folder from our own output never feeds back into training (--reseed re-reads).
ELEMENT_SEED_FOLDER = Path("/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders")
ELEMENT_SEEDS_FILE = Path.home() / ".vdj_manager/element_seeds.json"

# Per element: three tiers (low -> high energy within the element) and one or
# more axes in the dance-vocabulary format (mtg classes + signed signals); the
# axis score is the best of its specs, so Wind counts as airy OR light.
ELEMENTS: dict[str, dict] = {
    "earth": {  # rhythm / grounding
        "tiers": ("soil", "roots", "quake"),
        "axes": [
            {
                "mtg": ["groovy", "deep", "cool", "sexy"],
                "signals": {
                    "+percussive_ratio_mean": 1.0,
                    "+low_ratio_mean": 1.0,
                    "+danceability": 1.0,
                    "-centroid_mean": 0.5,
                    "-mood_acoustic": 0.5,
                },
            }
        ],
    },
    "water": {  # vocal emotion / intimacy
        "tiers": ("still-water", "river", "storm-tide"),
        "axes": [
            {
                "mtg": ["love", "romantic", "emotional", "sad", "melancholic", "ballad", "soft"],
                "signals": {
                    "+voice_instrumental": 1.0,
                    "+mood_sad": 0.5,
                    "-arousal": 0.5,
                    "-percussive_ratio_mean": 0.5,
                },
            }
        ],
    },
    "fire": {  # heat / peak
        "tiers": ("embers", "flame", "wildfire"),
        "axes": [
            {
                "mtg": ["energetic", "party", "powerful", "fast", "upbeat", "action"],
                "signals": {
                    "+arousal": 1.0,
                    "+mood_party": 1.0,
                    "+onset_density_mean": 0.5,
                    "+loudness_integrated": 0.5,
                    "-mood_relaxed": 1.0,
                },
            }
        ],
    },
    "wind": {  # space AND lightness
        "tiers": ("breath", "breeze", "gale"),
        "axes": [
            {
                "mtg": ["space", "soundscape", "dream", "meditative", "nature", "travel", "calm"],
                "signals": {
                    "-percussive_ratio_mean": 1.0,
                    "-onset_density_mean": 0.5,
                    "-voice_instrumental": 1.0,
                    "+mood_acoustic": 0.5,
                    "+mood_relaxed": 0.5,
                },
            },
            {
                "mtg": ["inspiring", "hopeful", "uplifting", "happy", "positive"],
                "signals": {
                    "+valence": 1.0,
                    "+mood_happy": 1.0,
                    "+centroid_mean": 0.5,
                    "-low_ratio_mean": 0.5,
                    "-mood_aggressive": 0.5,
                },
            },
        ],
    },
}
ELEMENT_RULES: dict = {
    # Seed lists: list-name prefixes inside "<n> <Element>.subfolders/". The
    # "4 Named ..." / "5 Named ..." lists were picked by title words: left out.
    "seed_lists": ("1 ", "2 ", "3 "),
    # Weight of the hand-written axes against the classifier trained on the
    # seeds (axes alone match the strong lists 54%, the classifier 74%; the
    # axes keep the stated definitions in play where the seeds are thin).
    "axes_weight": 0.25,
    # Share of the library left without an element (weakest best score).
    "none_share": 0.15,
    # Share of the library too unlike every seed to trust (no element).
    "unfamiliar_share": 0.12,
    # Share of tracks whose runner-up is close enough to be tagged too.
    "second_share": 0.20,
}

# ---------------------------------------------------------------------------
# VirtualDJ folder export (Phase 5, `export folders`)
# ---------------------------------------------------------------------------

# Style (Phase 6): one exclusive tag per track, from the user's own labels
# (title cues, Genre field, folder names, hand tags) plus a classifier on
# features:v2 for tracks without a clear label. Bump STYLE_VERSION when the
# rules change.
STYLE_VERSION = "style-v2"  # v2: duplicates share a CV fold
STYLES = ("zouk", "kizomba", "fusion")  # fusion = zoukable fusion & other
STYLE_RULES: dict = {
    # Title / file name cues: strong (decide the tag). Checked in order.
    "title": [
        (r"\bkizomba\b|\bkiz\b|tarraxinha|tarraxo|\bsemba\b|ghetto ?zouk|urban ?kiz", "kizomba"),
        (r"\bzouk\b", "zouk"),
    ],
    # Genre field: substring -> style. Strong when matched here.
    "genre_strong": [
        ("zouk/kizomba", None),  # ambiguous (mostly Classic Zouk): no label
        ("kizomba/zouk", None),
        ("kizomba", "kizomba"),
        ("semba", "kizomba"),
        ("tarraxinha", "kizomba"),
        ("urban kiz", "kizomba"),
        ("ghetto zouk", "kizomba"),
        ("zoukable", "fusion"),
        ("zouk", "zouk"),
    ],
    # Genre values that carry no style information.
    "genre_ignore": ["other", "unknown", "genre", "(0)", "african music", "misc"],
    "genre_ignore_patterns": [r"www\.", r"\.com\b", r"\.pk\b", r"\.info\b"],
    # Any other non-empty Genre is a weak "fusion" label (training only).
    # Folder names: weak labels (training only). Checked in order.
    "path": [
        (r"kizomba|urban ?kiz|tarraxa|tarraxo|ghetto|semba|\bkiz\b", "kizomba"),
        (r"zoukable|zouk\(able\)", "fusion"),
        (r"\bzouk\b", "zouk"),
    ],
    # Hand tags (any case): strong.
    "hand_tags": {"#kiz": "kizomba"},
}

# Personal hashtags (Phase 7): models trained on the User 2 tags you write by
# hand (e.g. #ClearBeat, #Tribal). Tags with at least ``min_positives`` hand
# examples are learned; a tag is written only when its cross-validated AUC is
# at least ``min_auc``. A track gets the tag when it scores at least as high
# as the weakest ``recall`` share of your own examples (capped at
# ``max_share`` of the library and ``max_per_example`` tracks per example). ``exclude``: tags another tool already uses.
HASHTAGS_VERSION = "hashtags-v2"  # v2: repeated grouped CV gate, cap on final scores
HASHTAG_RULES: dict = {
    "min_positives": 10,
    "min_auc": 0.8,
    "cv_repeats": 5,  # fold assignments the AUC is averaged over
    "recall": 0.5,
    "max_share": 0.03,
    # A tag reaches at most this many tracks per track you tagged (an 11-track
    # tag passing the AUC gate would otherwise spread to 3% = 450 tracks).
    "max_per_example": 5,
    "exclude": ["#kiz"],
}

VDJ_FOLDERS_ROOT = "VDJ Manager Tags"
# Curated filter folders: (name, tags that must all be in User 2).
VDJ_FOLDER_COMBOS: list[tuple[str, tuple[str, ...]]] = [
    ("Sensual Earth", ("earth", "sensual")),
    ("Percussive Earth", ("earth", "percussive")),
    ("Romantic Water", ("water", "romantic")),
    ("Melancholic Water", ("water", "melancholic")),
    ("Female Vocal Water", ("water", "female-vocal")),
    ("Crowd Pleaser Fire", ("fire", "crowd-pleaser")),
    ("Dark Fire", ("fire", "dark")),
    ("Dreamy Wind", ("wind", "dreamy")),
    ("Uplifting Wind", ("wind", "uplifting")),
    ("Instrumental Wind", ("wind", "instrumental")),
    ("Deep Cut Groove", ("groove", "deep-cut")),
    ("Sensual Chill", ("chill", "sensual")),
]

# Split lists (export/split_lists.py): `vdj-manager export split-lists`.
# Each entry selects tracks and divides them into static lists under its own
# root folder.
#   select    which tracks: "genre" / "folder" (regex on the lower-case,
#             accent-free value), "hashtags" (any), "text" (regex on artist,
#             title and file name), minus "not_folders" and "not_text"
#   lists     "hashtags" (any of them) or "genre" (regex; first list wins),
#             with "title" (regex) used where the Genre field says nothing;
#             also "text", "tempo" ([low, high] felt BPM), "all" (the whole
#             selection) and "not_genre" (regex; keeps a track out of the list)
#   every     True = a track joins every list it fits (hashtag splits)
#   rest      name of the list for tracks that fit none (None = no such list)
SPLIT_LISTS: list[dict] = [
    {
        "root": "R&B by Mood",
        "select": {
            "genre": r"r\s*&\s*b|\brnb\b|soul",
            "folder": r"r&b|rnb",
            "hashtags": ["#rnb"],
            "not_folders": ["D:/deezer/Afro-Soul Mix (Apple)"],  # has its own list
        },
        "every": True,
        "rest": "No clear mood",
        "lists": [
            {"name": "Sensual", "hashtags": ["#sensual"]},
            {"name": "Romantic", "hashtags": ["#romantic"]},
            {"name": "Melancholic", "hashtags": ["#melancholic"]},
            {"name": "Uplifting", "hashtags": ["#uplifting"]},
            {"name": "Playful", "hashtags": ["#playful"]},
            {"name": "Dark", "hashtags": ["#dark"]},
            {"name": "Dreamy", "hashtags": ["#dreamy"]},
        ],
    },
    {
        "root": "Zouk by Genre",
        "select": {"hashtags": ["#zouk"]},
        "rest": "Other & unknown",
        "lists": [
            {
                "name": "Zouk Remixes",
                "genre": r"remix|bootleg|edit|zoukable|rmx|cover",
                "title": r"remix|bootleg|\bedit\b|rmx|zouk version|zouk cover|zoukable",
            },
            {"name": "Zouk Originals", "genre": r"zouk|lambada"},
            {
                "name": "Kizomba & African",
                "genre": r"kizomba|cabo|afric|afro|tarraxa|ghetto|semba|kuduro|coupe",
            },
            {"name": "R&B & Soul", "genre": r"r\s*&\s*b|rnb|soul|funk"},
            {"name": "Hip-Hop", "genre": r"hip.?hop|rap|trap"},
            {
                "name": "Latin & Brazilian",
                "genre": r"latin|reggaeton|bachata|salsa|brazil|brasil|mpb|sertanejo|samba"
                r"|bossa|forr|pagode|axe|tropical",
            },
            {
                "name": "Electronic",
                "genre": r"electr|house|dance|edm|techno|dubstep|chill|ambient|downtempo"
                r"|lounge|trance|bass|garage|drum|trip.?hop|breakbeat|disco",
            },
            {"name": "Pop", "genre": r"pop"},
            {
                "name": "Rock & Alternative",
                "genre": r"rock|alternativ|indie|metal|punk|folk|country|singer",
            },
            {
                "name": "World & Other styles",
                "genre": r"world|mundo|monde|ethnic|international|reggae|dancehall|jazz|blues"
                r"|classical|soundtrack|film|oriental|arab|asian|bollywood|indian|punjabi"
                r"|instrumental|new age|traditional|gospel|christian|experimental",
            },
        ],
    },
    {
        # Seasonal: found by name, since no tag or Genre marks them. Bare
        # "santa", "snow", "noel" and "holiday" match too many other songs.
        "root": "Christmas & Nutcracker",
        "select": {
            "text": r"christmas|xmas|nutcrack|sugar ?plum|waltz of the flowers|jingle bell"
            r"|silent night|winter wonderland|rudolph|santa song|so na natal|karacsony"
            r"|auld lang syne|new year|let it snow|feliz navidad|drummer boy",
            "folder": r"christmas crystals",
            # DJ Alexy's pack is in the library twice and as WAV + MP3, with
            # tags too different for the copy check: keep one of each.
            "not_text": r"mp3 version",
            "not_folders": [
                "D:/All December 2022/Series IV",
                "D:/All December 2022/Series XIIII/Besame - Chill, Love & Zouk XIIII (Volume 56)/MP3s",
            ],
        },
        "every": True,
        "rest": None,
        "lists": [
            {"name": "All Christmas", "all": True},
            {"name": "Nutcracker", "text": r"nutcrack|sugar ?plum|waltz of the flowers"},
            {
                # Zouk or kizomba by tag or Genre, or anything else with a
                # zouk-speed beat; ballet recordings are left out.
                "name": "Zouk social",
                "hashtags": ["#zouk", "#kizomba"],
                "genre": r"zouk",
                "tempo": [60, 98],
                "not_genre": r"classical|kids",
            },
        ],
    },
]

# Curated artist playlists (`export artist-lists`): static, ordered lists under
# their own root folder. A track joins the FIRST list it matches, so order
# matters. Per list:
#   artists   names matched as whole names in the artist credit (accents and
#             case ignored; "P-Square" also finds "P Square" and "PSquare");
#             an untagged file is matched on its file name
#   in_title  also look in the title (remixes that name the original artist)
#   genres    exact Genre values
#   folders   database folders (as stored, e.g. "D:/deezer/Afro Hits")
ARTIST_LISTS_ROOT = "French & Afro"
ARTIST_LISTS: list[dict] = [
    {
        "name": "French Afro Love",
        "in_title": True,
        "artists": [
            "Tayc",
            "Dadju",
            "Aya Nakamura",
            "Joé Dwèt Filé",
            "Ya Levis",
            "Franglish",
            "Singuila",
            "Tiakola",
            "Imen Es",
            "Nej",
            "Monsieur Nov",
            "Noah Lunsi",
            "Says'z",
            "Ronisia",
            "Keblack",
            "Vegedream",
            "Abou Debeing",
            "Hiro",
            "Lynda",
            # French urban pop that sits next to it in a set
            "GIMS",
            "Soolking",
            "Lartiste",
            "Marwa Loud",
        ],
    },
    {
        "name": "French RnB & Pop",
        "artists": [
            "Zaho",
            "Kendji",
            "Vitaa",
            "Amel Bent",
            "Slimane",
            "Indila",
            "Kenza Farah",
            "Shy'm",
            "TAL",
            "M. Pokora",
            "Jenifer",
            "Vianney",
            "Matt Houston",
            "Willy William",
        ],
    },
    {
        "name": "French-Caribbean Zouk & Kizomba",
        "artists": [
            "Kaysha",
            "Nelson Freitas",
            "Ali Angel",
            "Nice Life",
            "Jennifer Dias",
            "Mika Mendes",
            "Puto X",
            "Lynnsha",
            "Jean-Michel Rotin",
            "Elle Valenci",
            "Elizio",
            "Barth",
            "Jamice",
            "Vanda May",
            "Paulo Mac",
            "Princess Lover",
            "Alfida",
            "Johnny Ramos",
            "Slaï",
            "Saaphy",
            "Fanny J",
            "Kassav",
            "Aycee Jordan",
            "Perle Lama",
            "Chelsy Shantel",
            "DJ Dreeks",
            "Kataleya",
            "Elji Beatzkilla",
            "Atim",
            "Medhy Custos",
            "V-ro",
            "Nichols",
            "Denis Graça",
            "Les Déesses",
            "Stony",
            "Zouk Look",
            "Marysa",
            "Anselmo Ralph",
            "Liljooe",
            "Anarita",
            "sAndy Kiz",
            "Jocelyne Labylle",
            "Axel Tony",
            "Zouk Machine",
            "Tó Semedo",
            "Gilou",
            "Calema",
            "DJ Kawest",
            "Celma Ribas",
            "Djodje",
            "Oliver N'Goma",
            "Priscillia",
            "Stéphanie Thazar",
            "Leila Chicot",
            "Milca",
            "Neïman",
            "Matias Damásio",
            "Phyllisia Ross",
            "Kaoma",
            "Victor O",
            "Kénédy",
            "Mik L",
            "Luky Gomes",
            "C4 Pedro",
            "Soha",
            "Marvin",
            "Warren",
            "Yoan",
            "Thayna",
            "Talina",
            "Ludy",
            "Kim",
            "Njie",
            "Eddy Kenzo",
            "G'Amado",
            "Loony Johnson",
            "Mark G",
            "William Araujo",
            "Badoxa",
            "Neyma",
            "Kenny T",
            "T-Vice",
            "Carimi",
            "Harmonik",
            "Kai",
            "Enposib",
        ],
    },
    {
        # Afro R&B / alte / soul (Tay Iwar, Gyakie, Moelogo, Nonso Amadi): a
        # mellower groove than Afrobeats, so it comes first and wins. Defined
        # by the folder for now; shared artists (Tems, Wizkid) stay Afrobeats
        # elsewhere in the library.
        "name": "Afro Soul",
        "folders": ["D:/deezer/Afro-Soul Mix (Apple)"],
    },
    {
        "name": "Afrobeats",
        "genres": ["Afrobeats", "Afrobeat", "Afro", "Afro Dancehall"],
        "folders": [
            "D:/deezer/Afro Hits",
            "D:/deezer/Feel Good Afro",
            "D:/deezer/Afro Love",
        ],
        "artists": [
            "CKay",
            "Burna Boy",
            "Rema",
            "Wizkid",
            "Davido",
            "Asake",
            "Omah Lay",
            "Ruger",
            "Tems",
            "Ayra Starr",
            "Fireboy DML",
            "Joeboy",
            "Kizz Daniel",
            "Tekno",
            "Mr Eazi",
            "Yemi Alade",
            "Lojay",
            "Pheelz",
            "Oxlade",
            "Victony",
            "BNXN",
            "Tiwa Savage",
            "Adekunle Gold",
            "Simi",
            "Patoranking",
            "Runtown",
            "Maleek Berry",
            "Wande Coal",
            "Olamide",
            "P-Square",
            "Flavour",
            "Libianca",
            "Young Jonn",
            "KHAID",
            "LADIPOE",
            "NSG",
            "King Promise",
            "Darkoo",
            "FOLA",
            "Kcee",
            "D'banj",
            "Timaya",
            "Seyi Shay",
            "Ric Hassani",
            "Moliy",
            "Shallipopi",
            "Crayon",
            "Bella Shmurda",
            "Zinoleesky",
            "Magixx",
            "Johnny Drille",
        ],
    },
]

# Ordered play paths (static lists under "Play Paths"): energy levels rise;
# inside a level, cost of the next track = bpm per felt-BPM apart + key per
# Camelot step + bpm_drop per BPM slower.
PLAY_PATH_WEIGHTS = {"bpm": 0.25, "key": 1.0, "bpm_drop": 0.1}

# MTG-Jamendo classes deliberately left out of every mapping above (non-dance
# themes): advertising, background, commercial, corporate, documentary, film,
# movie, trailer, christmas, holiday, children, game, sport, travel, retro,
# fast, slow (felt tempo covers these), groovy and melodic (too weak to
# separate tracks).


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

# VirtualDJ's per-track level (Scan/@Volume), see normalize/vdj_level.py.
VDJ_LEVEL = {
    # Integrated LUFS of a track whose level is 1.0; used only when the
    # database has too few scanned + measured tracks to derive it.
    "reference_lufs": -11.5,
    "min_reference_tracks": 200,
    # VirtualDJ's own analysis is within about 1 dB of LUFS for most tracks;
    # only levels further off than this are corrected.
    "tolerance_db": 2.0,
    # A correction needs a second, independent loudness reading within this
    # many dB of ffmpeg's (Mixed In Key's LUFS, else the sampled loudness of
    # features:v2). ffmpeg read two files 8-9 dB too loud on 2026-12-16.
    "agree_db": 2.0,
    # features:v2 loudness minus full-file LUFS: median over 15,450 tracks (sd 0.75).
    "sampled_offset_db": 0.6,
    # When the readings disagree, the whole file is decoded again without
    # ffmpeg and measured in stereo; within this of ffmpeg settles it.
    "recheck_agree_db": 0.5,
}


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
