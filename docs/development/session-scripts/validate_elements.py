"""Validate the user's Elements VDJ folders against files, database and our analysis."""
import json, os, re, sqlite3, sys
from collections import Counter, defaultdict
from pathlib import Path
from lxml import etree
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import select_tracks
from vdj_manager.analysis.analysis_cache import AnalysisCache, DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.analysis.energy_scale import prepare_energy
from vdj_manager.analysis.tag_history import TagHistory
from vdj_manager.analysis.model_suite import ModelSuite
from vdj_manager.analysis.mik_data import path_key

ROOT = Path("/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders")
db = VDJDatabase(MYNVME_VDJ_DB); db.load()
by_local, skip = {}, {}
for song, local, reason in select_tracks(db.songs.values()):
    if local:
        by_local[path_key(local)] = song
        if reason: skip[path_key(local)] = reason
cands = [(s, l) for s, l, r in select_tracks(db.songs.values()) if l and not r]
run = prepare_energy(cands, TagHistory(), AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH), ModelSuite().required_models())
energy = {path_key(l): s for l, s in run.scores.items()}
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/tags.db"))
tags = defaultdict(set)
for p, t in con.execute("select file_path, tag from owned where vocab='dance'"):
    tags[p].add(t.lstrip("#"))
feat = {path_key(p): json.loads(r)["features"] for p, r in sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db")).execute(
    "select file_path, result_value from analysis_results where analysis_type='features:v2'")}

# (energy range that fits, tags that fit) from each list's own description
INTENT = {
    "Soil": ((1, 5), {"chill", "groove"}), "Roots": ((3, 7), {"groove", "percussive"}),
    "Quake": ((6, 10), {"percussive", "drive", "dark"}),
    "Still Water": ((1, 4), {"chill", "romantic", "dreamy", "acoustic"}), "River": ((3, 7), {"groove", "dreamy", "romantic"}),
    "Storm Tide": ((5, 10), {"epic", "melancholic", "uplifting", "dark"}),
    "Embers": ((2, 6), {"sensual", "romantic"}), "Flame": ((4, 8), {"sensual", "romantic", "drive"}),
    "Wildfire": ((7, 10), {"drive", "crowd-pleaser"}),
    "Breath": ((1, 4), {"dreamy", "chill", "acoustic", "instrumental"}), "Breeze": ((3, 7), {"uplifting", "playful"}),
    "Gale": ((6, 10), {"uplifting", "epic", "drive"}),
}
def intent(name):
    for k, v in INTENT.items():
        if name.split(" ", 1)[1].startswith(k): return v
    return None

lists = sorted(ROOT.rglob("*.vdjfolder"))
lists = [p for p in lists if not p.name.startswith("._")]
membership = defaultdict(list)
report = {}
print(f"{'List':44s} {'n':>4} {'miss':>4} {'noDB':>4} {'skip':>4} {'dup':>3} {'E med':>5} {'fit E':>6} {'fit tag':>7}")
for p in lists:
    rel = str(p.relative_to(ROOT)).replace(".subfolders", "").replace(".vdjfolder", "")
    songs = [s.get("path") for s in etree.parse(str(p)).getroot().iter("song")]
    keys = [path_key(s) for s in songs]
    for k in set(keys): membership[k].append(rel)
    missing = [s for s in songs if not os.path.exists(s)]
    nodb = [s for s, k in zip(songs, keys) if k not in by_local and os.path.exists(s)]
    skipped = [(s, skip[k]) for s, k in zip(songs, keys) if k in skip]
    dups = len(keys) - len(set(keys))
    es = [energy[k].spread for k in keys if k in energy]
    it = intent(p.stem)
    fitE = fitT = None; off = []
    if it and es:
        (lo, hi), want = it
        scored = [(s, k) for s, k in zip(songs, keys) if k in energy]
        fitE = sum(lo <= energy[k].spread <= hi for _, k in scored) / len(scored)
        db_paths = {k: by_local[k].file_path for _, k in scored}
        fitT = sum(bool(tags[db_paths[k]] & want) for _, k in scored) / len(scored)
        off = [(os.path.basename(s), energy[k].spread, sorted(tags[db_paths[k]])) for s, k in scored
               if not (lo - 1 <= energy[k].spread <= hi + 1) and not (tags[db_paths[k]] & want)]
    med = sorted(es)[len(es) // 2] if es else None
    print(f"{rel[:44]:44s} {len(songs):4d} {len(missing):4d} {len(nodb):4d} {len(skipped):4d} {dups:3d} {str(med):>5} "
          f"{(f'{fitE:.0%}' if fitE is not None else '-'):>6} {(f'{fitT:.0%}' if fitT is not None else '-'):>7}")
    report[rel] = dict(n=len(songs), missing=missing, not_in_db=nodb, skipped=skipped, duplicates=dups,
                       energy_hist=dict(Counter(es)), fit_energy=fitE, fit_tags=fitT, outliers=off)
multi = Counter(len({m.split('/')[0] for m in v if '/' in m}) for v in membership.values())
print("\ntracks in N different elements' tier lists:", dict(multi))
json.dump(report, open(os.path.join(os.path.dirname(__file__), "elements_validation.json"), "w"), indent=1, ensure_ascii=False)
for rel, r in report.items():
    if r["missing"] or r["not_in_db"] or r["outliers"]:
        print(f"\n== {rel}")
        for s in r["missing"][:5]: print("   MISSING FILE:", s)
        for s in r["not_in_db"][:5]: print("   NOT IN DB:", s)
        for name, e, t in r["outliers"][:6]: print(f"   doesn't fit: E{e} {t} {name[:70]}")
        if len(r["outliers"]) > 6: print(f"   ... {len(r['outliers'])} outliers total")
