"""Starter VDJ playlists for today (static lists; Phase 5 will replace this).

Usage: python build_lists.py OUT_DIR   (writes <OUT_DIR>/VDJ Manager/*.vdjfolder)
"""
import json, os, re, sqlite3, sys
from collections import Counter, defaultdict
from xml.sax.saxutils import escape
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import choose_tracks
from vdj_manager.analysis.analysis_cache import AnalysisCache, DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.analysis.energy_scale import prepare_energy
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.analysis.model_suite import ModelSuite
from vdj_manager.analysis.mik_data import normalize_key

OUT = os.path.join(sys.argv[1], "VDJ Manager")
CAP = 70
db = VDJDatabase(MYNVME_VDJ_DB); db.load()
cands, _ = choose_tracks(db.songs.values())
run = prepare_energy(cands, TagHistory(), AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH), ModelSuite().required_models())
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/tags.db"))
score = defaultdict(dict)
for p, tag, sc in con.execute("select file_path, tag, score from owned where vocab='dance'"):
    score[p][tag.lstrip("#")] = sc or 0.0
feat = {p: json.loads(r)["features"] for p, r in sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db")).execute(
    "select file_path, result_value from analysis_results where analysis_type='features:v2'")}

KIZ = re.compile(r"kiz|kizomba|tarrax|semba|ghetto ?zouk|urban ?kiz", re.I)
ZOUK = re.compile(r"zouk", re.I)
def style(song):
    text = f"{song.file_path} {song.tags.genre or ''} {song.tags.user2 or ''}" if song.tags else song.file_path
    if KIZ.search(text) or "#Tribal" in text: return "kiz"
    if ZOUK.search(text): return "zouk"
    return "other"

tracks = []
for song, local in cands:
    s = run.scores.get(local)
    if not s or local not in feat: continue
    key = normalize_key(song.tags.key if song.tags else None)
    tracks.append(dict(song=song, local=local, energy=s.spread, style=style(song), tags=score[song.file_path],
                       felt=feat[local].get("felt_tempo"), camelot=key["camelot"] if key else None))
print("styles:", Counter(t["style"] for t in tracks))

def camelot_dist(a, b):
    if not a or not b: return 3
    na, la, nb, lb = int(a[:-1]), a[-1], int(b[:-1]), b[-1]
    d = min((na - nb) % 12, (nb - na) % 12)
    return d + (la != lb)

def flow(items):
    """Energy ascending; within each energy level, greedy nearest Camelot step."""
    out = []
    for e in sorted({t["energy"] for t in items}):
        pool = [t for t in items if t["energy"] == e]
        cur = out[-1]["camelot"] if out else None
        while pool:
            nxt = min(pool, key=lambda t: camelot_dist(cur, t["camelot"]))
            pool.remove(nxt); out.append(nxt); cur = nxt["camelot"]
    return out

def has(t, *tags): return any(x in t["tags"] for x in tags)
def best(t, *tags): return max((t["tags"].get(x, 0) for x in tags), default=0)
zouk_tempo = lambda t: t["felt"] and 66 <= t["felt"] <= 102
LISTS = [
    ("VM 01 Zouk · Warm-up", lambda t: t["style"] == "zouk" and t["energy"] <= 4 and has(t, "chill", "groove"), ("chill", "groove")),
    ("VM 02 Zouk · Sensual & Romantic", lambda t: t["style"] == "zouk" and 3 <= t["energy"] <= 7 and has(t, "sensual", "romantic"), ("sensual", "romantic")),
    ("VM 03 Zouk · Build", lambda t: t["style"] == "zouk" and 5 <= t["energy"] <= 7 and has(t, "groove", "drive"), ("groove", "drive", "crowd-pleaser")),
    ("VM 04 Zouk · Peak", lambda t: t["style"] == "zouk" and t["energy"] >= 8 and has(t, "drive", "crowd-pleaser"), ("drive", "crowd-pleaser")),
    ("VM 05 Kizomba family · Sensual", lambda t: t["style"] == "kiz" and has(t, "sensual", "romantic"), ("sensual", "romantic")),
    ("VM 06 Fusion · Crowd-pleasers", lambda t: t["style"] == "other" and zouk_tempo(t) and 4 <= t["energy"] <= 8 and has(t, "crowd-pleaser"), ("crowd-pleaser",)),
    ("VM 07 Cool-down · Closing", lambda t: t["style"] in ("zouk", "kiz") and t["energy"] <= 3 and has(t, "dreamy", "melancholic", "chill"), ("dreamy", "melancholic", "chill")),
]
os.makedirs(OUT, exist_ok=True)
used = set()
for name, pick, rank in LISTS:
    chosen = sorted((t for t in tracks if pick(t)), key=lambda t: -best(t, *rank))
    chosen = [t for t in chosen if t["local"] not in used][:CAP]
    used.update(t["local"] for t in chosen)
    ordered = flow(chosen)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<VirtualFolder noDuplicates="no">']
    for i, t in enumerate(ordered):
        lines.append(f' <song path="{escape(t["local"], {chr(34): "&quot;", chr(39): "&apos;"})}" idx="{i}" />')
    lines.append("</VirtualFolder>")
    with open(os.path.join(OUT, name + ".vdjfolder"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"{name:36s} {len(ordered):3d} tracks  energy {Counter(t['energy'] for t in ordered).most_common(3)}")
    for t in ordered[:3]:
        print("     ", t["song"].display_name[:70], "| E", t["energy"], t["camelot"], t["felt"])
