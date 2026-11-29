"""Phase 4 prototype: element + tier for 1,000 random tracks, timed."""
import glob, json, os, random, sqlite3, time, collections
t0 = time.perf_counter()
import numpy as np
from lxml import etree
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline
from vdj_manager.analysis.mik_data import path_key
from vdj_manager.analysis.dance_vocab import flatten
from vdj_manager.analysis.model_suite import decode_embedding
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import choose_tracks
T = {}
db = VDJDatabase(MYNVME_VDJ_DB); db.load(); cands, _ = choose_tracks(db.songs.values()); T["load database"] = time.perf_counter() - t0
t = time.perf_counter()
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db"))
F = {path_key(p): json.loads(r) for p, r in con.execute("select file_path,result_value from analysis_results where analysis_type='features:v2'")}
T["load feature cache"] = time.perf_counter() - t
t = time.perf_counter()
R = "/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders"; ELEM = ["Earth", "Water", "Fire", "Wind"]
seed = {}
for i, e in enumerate(ELEM, 1):
    for f in glob.glob(f"{R}/{i} {e}.subfolders/[123] *.vdjfolder"):
        for s in etree.parse(f).getroot().iter("song"): seed[path_key(s.get("path"))] = e
seed = {k: e for k, e in seed.items() if k in F and F[k].get("models")}
keys = sorted({k for kk in seed for k in flatten(F[kk])})
def X(ks):
    m = np.array([[flatten(F[k]).get(n, np.nan) for n in keys] + list(decode_embedding(F[k]["models"]["embedding"])) for k in ks], float)
    return m
Xs = X(list(seed)); med = np.nanmedian(Xs, axis=0); Xs = np.where(np.isnan(Xs), med, Xs)
clf = make_pipeline(StandardScaler(), LogisticRegression(C=0.05, max_iter=3000)).fit(Xs, [seed[k] for k in seed])
T["train on your lists"] = time.perf_counter() - t
t = time.perf_counter()
pool = [(s, l) for s, l in cands if path_key(l) in F and F[path_key(l)].get("models") and path_key(l) not in seed]
sample = random.Random(1).sample(pool, 1000)
Xq = X([path_key(l) for _, l in sample]); Xq = np.where(np.isnan(Xq), med, Xq)
P = clf.predict_proba(Xq); classes = list(clf.classes_)
T["score 1,000 tracks"] = time.perf_counter() - t
TIERS = {"Earth": ["Soil", "Roots", "Quake"], "Water": ["Still Water", "River", "Storm Tide"],
         "Fire": ["Embers", "Flame", "Wildfire"], "Wind": ["Breath", "Breeze", "Gale"]}
def tier(e): return 0 if e <= 4 else (1 if e <= 7 else 2)
out = []; dist = collections.Counter(); second = 0; conf = []
for (song, local), p in zip(sample, P):
    order = np.argsort(-p); e1 = classes[order[0]]; c = p[order[0]]
    also = classes[order[1]] if p[order[1]] >= 0.6 * c else None
    second += also is not None; conf.append(c)
    en = song.energy or 5
    name = TIERS[e1][tier(en)]
    dist[(e1, name)] += 1
    out.append((e1, name, round(float(c), 2), also, en, song.display_name))
T["assign elements + tiers"] = time.perf_counter() - t - T["score 1,000 tracks"] + T["score 1,000 tracks"]
print("Timing:"); [print(f"  {k:24s} {v:6.2f}s") for k, v in T.items()]
print(f"  {'TOTAL':24s} {time.perf_counter() - t0:6.2f}s")
print("\nElement / tier distribution (1,000 tracks):")
for e in ELEM:
    tot = sum(v for (el, _), v in dist.items() if el == e)
    print(f"  {e:5s} {tot:4d}  " + "  ".join(f"{n} {dist[(e, n)]}" for n in TIERS[e]))
print(f"  confidence median {np.median(conf):.2f}; tracks with a strong second element: {second}")
rng = random.Random(3)
for e in ELEM:
    print(f"\n{e} examples:")
    for r in rng.sample([o for o in out if o[0] == e], 4): print(f"   [{r[1]}, E{r[4]}, p={r[2]}{', also '+r[3] if r[3] else ''}] {r[5][:70]}")
json.dump(out, open(os.path.join(os.path.dirname(__file__), "elements_proto.json"), "w"), ensure_ascii=False, indent=0)
