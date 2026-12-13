"""Pre-Phase 4: element profiles + separability from the user's Elements tier lists."""
import glob, json, os, sqlite3, collections
import numpy as np
from lxml import etree
from vdj_manager.analysis.mik_data import path_key
from vdj_manager.analysis.dance_vocab import flatten
from vdj_manager.analysis.model_suite import decode_embedding
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import cross_val_predict, StratifiedKFold
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
R = "/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders"
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db"))
F = {path_key(p): json.loads(r) for p, r in con.execute("select file_path,result_value from analysis_results where analysis_type='features:v2'")}
tagdb = sqlite3.connect(os.path.expanduser("~/.vdj_manager/tags.db"))
loc = lambda p: p.replace("D:/", "/Volumes/MyNVMe/", 1)
tags = collections.defaultdict(set)
for p, t in tagdb.execute("select file_path, tag from owned where vocab='dance'"): tags[path_key(loc(p))].add(t.lstrip("#"))
energy = {}
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
db = VDJDatabase(MYNVME_VDJ_DB); db.load()
for s in db.songs.values(): energy[path_key(loc(s.file_path))] = s.energy
ELEM = ["Earth", "Water", "Fire", "Wind"]
rows = []  # (element, tier, key)
for e_i, e in enumerate(ELEM, 1):
    for f in sorted(glob.glob(f"{R}/{e_i} {e}.subfolders/[123] *.vdjfolder")):
        tier = os.path.basename(f).split(" - ")[0]
        for s in etree.parse(f).getroot().iter("song"):
            k = path_key(s.get("path"))
            if k in F and F[k].get("models"): rows.append((e, tier, k))
print("tier-list tracks with features:", len(rows), collections.Counter(r[0] for r in rows))
def med(vals): vals = [v for v in vals if v is not None]; return round(float(np.median(vals)), 2) if vals else None
print(f"\n{'Element':6s} {'energy':>6} {'felt':>5} {'valence':>7} {'arousal':>7} {'percus':>6} {'bright':>6} {'acoust':>6}  top tags")
for e in ELEM:
    ks = [k for el, _, k in rows if el == e]
    fl = [flatten(F[k]) for k in ks]
    tc = collections.Counter(t for k in ks for t in tags[k])
    print(f"{e:6s} {med([energy[k] for k in ks]):>6} {med([x.get('felt_tempo') for x in fl]):>5} {med([x.get('valence') for x in fl]):>7} "
          f"{med([x.get('arousal') for x in fl]):>7} {med([x.get('percussive_ratio_mean') for x in fl]):>6} {med([x.get('centroid_mean') for x in fl]):>6} "
          f"{med([x.get('mood_acoustic') for x in fl]):>6}  {', '.join(f'{t} {c/len(ks):.0%}' for t, c in tc.most_common(5))}")
# separability: element from embedding + named features
keys = sorted({k for r in rows for k in flatten(F[r[2]])})
X = np.array([[flatten(F[k]).get(n, np.nan) for n in keys] + list(decode_embedding(F[k]["models"]["embedding"])) for _, _, k in rows], float)
X = np.where(np.isnan(X), np.nanmedian(X, axis=0), X)
y = np.array([e for e, _, _ in rows])
for name, mask in [("all 12 tier lists", np.ones(len(rows), bool)),
                   ("strong lists only", np.array([t in ("1 Soil", "1 Still Water", "3 Wildfire", "1 Breath") for _, t, _ in rows]))]:
    Xm, ym = X[mask], y[mask]
    cv = StratifiedKFold(5, shuffle=True, random_state=0)
    pred = cross_val_predict(make_pipeline(StandardScaler(), LogisticRegression(C=0.05, max_iter=3000)), Xm, ym, cv=cv)
    acc = np.mean(pred == ym)
    cm = collections.Counter(zip(ym, pred))
    print(f"\n{name}: n={len(ym)} CV accuracy {acc:.0%} (chance {1/len(set(ym)):.0%})")
    print("   true\\pred " + " ".join(f"{e:>6}" for e in ELEM))
    for e in ELEM:
        if e in set(ym): print(f"   {e:9s} " + " ".join(f"{cm[(e, p)]:>6}" for p in ELEM))
