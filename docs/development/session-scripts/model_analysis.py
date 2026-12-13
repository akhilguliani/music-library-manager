"""Model analysis (2026-12-10): how good is each classifier, and where would labels help?

Sections: label inventory; elements (CV confusion, per-list agreement, learning
curve, uncertainty); dance tags vs Last.fm / ReccoBeats / hand tags (AUC);
Essentia heads vs external signals; style separability from the Genre field
(Phase 6 preview). Writes model_analysis.json next to this script.

Run from the repo root: python docs/development/session-scripts/model_analysis.py
"""

import collections
import json
import os
import re
import sqlite3
import sys

import numpy as np

from vdj_manager.analysis.dance_vocab import DANCE, Calibration, Scorer, flatten
from vdj_manager.analysis.elements import ELEMENT_NAMES, ElementModel
from vdj_manager.analysis.energy_scale import TrackInput, _ridge, ridge_oof, standardised_design
from vdj_manager.analysis.mik_data import path_key
from vdj_manager.analysis.model_suite import decode_embedding
from vdj_manager.analysis.track_filter import choose_tracks
from vdj_manager.config import ELEMENT_SEEDS_FILE, MYNVME_VDJ_DB
from vdj_manager.core.database import VDJDatabase

OUT = {}
HERE = os.path.dirname(os.path.abspath(__file__))


def say(*a):
    print(*a)
    sys.stdout.flush()


def auc(scores, labels):
    """Mann-Whitney AUC (0.5 = chance, 1 = perfect ranking)."""
    s, y = np.asarray(scores, float), np.asarray(labels, bool)
    if y.sum() == 0 or (~y).sum() == 0:
        return None
    r = np.argsort(np.argsort(s)) + 1.0
    return float((r[y].sum() - y.sum() * (y.sum() + 1) / 2) / (y.sum() * (~y).sum()))


def spearman(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    return float(np.corrcoef(np.argsort(np.argsort(a)), np.argsort(np.argsort(b)))[0, 1])


# ---------------------------------------------------------------------------
say("loading database, features, metadata ...")
db = VDJDatabase(MYNVME_VDJ_DB)
db.load()
cands, _ = choose_tracks(db.songs.values())
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db"))
raw = {
    path_key(p): json.loads(r)
    for p, r in con.execute(
        "select file_path,result_value from analysis_results where analysis_type='features:v2'"
    )
}
meta = {
    path_key(p): json.loads(r)
    for p, r in con.execute(
        "select file_path,result_value from analysis_results where analysis_type='metadata:v1'"
    )
}
T = []  # one dict per eligible track with model outputs
for song, local in cands:
    e = raw.get(path_key(local))
    if not e or not (e.get("models") or {}).get("embedding"):
        continue
    tg = song.tags
    T.append(
        dict(
            key=path_key(local),
            db=song.file_path,
            name=song.display_name,
            user2=((tg.user2 or "") if tg else ""),
            words={w.lower() for w in ((tg.user2 or "") if tg else "").split()},
            genre=((tg.genre or "") if tg else "").lower(),
            energy=song.energy,
            flat=flatten(e),
            emb=decode_embedding(e["models"]["embedding"]),
            discogs=e["models"].get("genre") or {},
        )
    )
idx = {t["key"]: i for i, t in enumerate(T)}
say(f"  {len(T)} tracks with model outputs")

CONF = {"file_isrc", "file_mbid", "acoustid", "text"}
lastfm, rb = {}, {}
for i, t in enumerate(T):
    d = meta.get(t["key"])
    if not d or (d.get("identity") or {}).get("method") not in CONF:
        continue
    src = d.get("sources") or {}
    tags = ((src.get("lastfm") or {}).get("data") or {}).get("tags") or []
    if tags:
        lastfm[i] = {k.lower() for k, w in tags if w >= 10}
    r = (src.get("reccobeats") or {}).get("data")
    if r and r.get("tempo"):
        ours = t["flat"].get("tempo_vdj") or t["flat"].get("tempo_librosa")
        if ours:
            ratio = r["tempo"] / ours
            folded = min(abs(ratio - k) / k for k in (0.5, 1.0, 2.0))
            if folded <= 0.04:  # tempo-verified: same recording, likely same version
                rb[i] = r

# ---------------------------------------------------------------------------
say("\n=== 1. Label inventory ===")
HAND = collections.Counter(
    w for t in T for w in t["user2"].split() if w.startswith("#") and not w.islower()
)
hand_lower = collections.Counter(w.lower() for t in T for w in t["user2"].split())
genre_words = collections.Counter()
for t in T:
    for w in re.split(r"[;,/]| - ", t["genre"]):
        if w.strip():
            genre_words[w.strip()] += 1
seeds = json.loads(ELEMENT_SEEDS_FILE.read_text())["seeds"]
inv = {
    "tracks": len(T),
    "with_genre_field": sum(bool(t["genre"]) for t in T),
    "genre_top": genre_words.most_common(25),
    "genre_zouk": sum("zouk" in t["genre"] for t in T),
    "genre_kizomba_family": sum(
        any(w in t["genre"] for w in ("kizomba", "kiz", "semba", "tarraxinha", "ghetto zouk"))
        for t in T
    ),
    "element_seeds": {e: len(v) for e, v in seeds.items()},
    "lastfm_tagged_confirmed": len(lastfm),
    "reccobeats_tempo_verified": len(rb),
    "hand_tags_mixed_case": HAND.most_common(20),
}
OUT["inventory"] = inv
for k, v in inv.items():
    say(f"  {k}: {v}")

# ---------------------------------------------------------------------------
say("\n=== 2. Elements ===")
hist = sqlite3.connect(os.path.expanduser("~/.vdj_manager/tags.db"))
model = ElementModel.from_dict(
    json.loads(
        hist.execute(
            "select data from calibrations where vocab_version='elements-v2' order by id desc"
        ).fetchone()[0]
    )
)
lists = {}  # seed key -> (element, list name)
import glob  # noqa: E402

from lxml import etree  # noqa: E402

for i, el in enumerate(["Earth", "Water", "Fire", "Wind"], 1):
    for f in glob.glob(
        f"/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders/{i} {el}.subfolders/[123] *.vdjfolder"
    ):
        name = os.path.basename(f)[:-10]
        for s in etree.parse(f).getroot().iter("song"):
            lists[path_key(s.get("path"))] = (el.lower(), name)
seed_rows = [(idx[k], ELEMENT_NAMES.index(e)) for e, ks in seeds.items() for k in ks if k in idx]
inputs = [TrackInput(T[i]["flat"], T[i]["emb"], None, None) for i, _ in seed_rows]
labels = np.array([y for _, y in seed_rows])
keys, emb_dim, z, center, scale = standardised_design(inputs)
gram = z.T @ z
y1 = np.eye(4)[labels]


def cv_acc(sub, alpha=model.alpha, seed=0):
    zz, yy = z[sub], y1[sub]
    oof = ridge_oof(zz, yy, zz.T @ zz, [alpha], 5, seed)[0]
    return oof.argmax(1)


pred = cv_acc(np.arange(len(labels)))
conf = np.zeros((4, 4), int)
for t_, p_ in zip(labels, pred):
    conf[t_, p_] += 1
say("  CV confusion (rows = your list, cols = model):", list(ELEMENT_NAMES))
for e, row in zip(ELEMENT_NAMES, conf):
    say(f"    {e:6s} {row.tolist()}")
per_list = collections.defaultdict(list)
for (i, y), p in zip(seed_rows, pred):
    per_list[lists.get(T[i]["key"], ("?", "?"))[1]].append(int(p == y))
say("  agreement per list (CV):")
for name, v in sorted(per_list.items()):
    say(f"    {name:34s} {np.mean(v):5.0%}  (n={len(v)})")
# Learning curve: does accuracy still rise with more labels?
curve = {}
rng = np.random.default_rng(1)
for frac in (0.25, 0.5, 0.75, 1.0):
    accs = []
    for rep in range(5):
        sub = np.concatenate(
            [
                rng.permutation(np.where(labels == c)[0])[: int(frac * (labels == c).sum())]
                for c in range(4)
            ]
        )
        accs.append(np.mean(cv_acc(sub, seed=rep) == labels[sub]))
    curve[frac] = (round(float(np.mean(accs)), 3), round(float(np.std(accs)), 3))
say("  learning curve (fraction of seeds -> CV accuracy):", curve)
# Library uncertainty
lib_inputs = [TrackInput(t["flat"], t["emb"], None, None) for t in T]
S = model.scores(lib_inputs)
fam = model.familiarity(lib_inputs)
srt = np.sort(S, 1)
margin = srt[:, -1] - srt[:, -2]
assigned = (srt[:, -1] >= model.none_cut) & (fam >= model.unfamiliar_cut)
close = assigned & (margin <= np.quantile(margin[assigned], 0.25))
say(
    f"  library: assigned {assigned.sum()}, no element {(~assigned).sum()} "
    f"(weak {int((srt[:, -1] < model.none_cut).sum())}, unfamiliar {int((fam < model.unfamiliar_cut).sum())}); "
    f"closest quarter of assigned margin <= {np.quantile(margin[assigned], 0.25):.2f}"
)
pairs = collections.Counter(
    tuple(sorted((ELEMENT_NAMES[a], ELEMENT_NAMES[b])))
    for a, b in np.argsort(-S, 1)[close][:, :2]
)
say("  most confused pairs among close calls:", pairs.most_common(6))
disagree = [
    (T[i]["name"], lists.get(T[i]["key"], ("?", "?"))[1], ELEMENT_NAMES[p])
    for (i, y), p in zip(seed_rows, pred)
    if p != y
]
OUT["elements"] = dict(
    cv_accuracy=float(np.mean(pred == labels)),
    confusion=conf.tolist(),
    per_list={k: [float(np.mean(v)), len(v)] for k, v in per_list.items()},
    learning_curve=curve,
    assigned=int(assigned.sum()),
    close_pairs=pairs.most_common(6),
    seed_disagreements=len(disagree),
)
json.dump(disagree, open(os.path.join(HERE, "element_seed_disagreements.json"), "w"), indent=0)

# ---------------------------------------------------------------------------
say("\n=== 3. Dance tags vs external labels ===")
cal_row = hist.execute(
    "select data from calibrations where vocab_version='dance-v1' order by id desc"
).fetchone()
scorer = Scorer(DANCE, Calibration.from_dict(json.loads(cal_row[0])))
dance_scores = [scorer.raw_scores(t["flat"]) for t in T]
LF = {
    "female-vocal": ["female vocalists", "female vocalist", "female vocals"],
    "acoustic": ["acoustic"],
    "instrumental": ["instrumental"],
    "melancholic": ["sad", "melancholic", "melancholy"],
    "romantic": ["romantic", "love", "love songs"],
    "dark": ["dark"],
    "uplifting": ["happy", "uplifting", "feel good"],
    "sensual": ["sexy", "sensual"],
    "dreamy": ["dreamy", "ambient", "chillout", "atmospheric"],
    "epic": ["epic"],
    "playful": ["fun", "party"],
}
dance_res = {}
for tag, names in LF.items():
    ii = list(lastfm)
    lab = [any(n in lastfm[i] for n in names) for i in ii]
    a = auc([dance_scores[i][1].get(tag, 0.5) for i in ii], lab)
    dance_res[tag] = {"lastfm_auc": a, "lastfm_pos": int(sum(lab))}
RB = {
    "acoustic": ("acousticness", 1),
    "instrumental": ("instrumentalness", 1),
    "uplifting": ("valence", 1),
    "melancholic": ("valence", -1),
    "playful": ("valence", 1),
    "dark": ("valence", -1),
    "percussive": ("danceability", 1),
}
for tag, (feat, sign) in RB.items():
    ii = list(rb)
    dance_res.setdefault(tag, {})["reccobeats_spearman"] = round(
        sign * spearman([dance_scores[i][1].get(tag, 0.5) for i in ii], [rb[i][feat] for i in ii]), 3
    )
ii = list(rb)
dance_res["pace(drive)"] = {
    "reccobeats_energy_spearman": round(spearman([dance_scores[i][0] for i in ii], [rb[i]["energy"] for i in ii]), 3)
}
HANDMAP = {"#mellow": ("chill", -1), "#highenergy": ("drive", 1), "#tribal": ("percussive", 1), "#emotional": ("melancholic", 1)}
for hand, (tag, sign) in HANDMAP.items():
    lab = [hand in t["words"] for t in T]
    if tag in ("chill", "drive"):
        sc = [sign * d[0] for d in dance_scores]
    else:
        sc = [d[1].get(tag, 0.5) for d in dance_scores]
    dance_res.setdefault(f"{hand}->{tag}", {})["hand_auc"] = auc(sc, lab)
    dance_res[f"{hand}->{tag}"]["n"] = int(sum(lab))
for k, v in dance_res.items():
    say(f"  {k:22s} {v}")
OUT["dance"] = dance_res

# ---------------------------------------------------------------------------
say("\n=== 4. Essentia heads vs external signals ===")
heads = {}
li = list(lastfm)
for head, names in [("gender", ["female vocalists", "female vocalist"]), ("voice_instrumental", ["instrumental"])]:
    lab = [any(n in lastfm[i] for n in names) for i in li]
    sc = [T[i]["flat"].get(head, 0.5) for i in li]
    heads[f"{head} vs Last.fm {names[0]}"] = auc([s if head == "gender" else -s for s in sc], lab)
male = [("male vocalists" in lastfm[i]) for i in li]
heads["gender vs Last.fm male vocalists (lower = more male)"] = auc([-T[i]["flat"].get("gender", 0.5) for i in li], male)
for head, feat in [
    ("voice_instrumental", "instrumentalness"),
    ("mood_happy", "valence"),
    ("valence", "valence"),
    ("arousal", "energy"),
    ("danceability", "danceability"),
    ("mood_acoustic", "acousticness"),
]:
    sign = -1 if head == "voice_instrumental" else 1
    heads[f"{head} vs RB {feat}"] = round(sign * spearman([T[i]["flat"].get(head, 0) for i in rb], [rb[i][feat] for i in rb]), 3)
for k, v in heads.items():
    say(f"  {k:48s} {v if v is None else round(v, 3)}")
OUT["heads"] = heads

# ---------------------------------------------------------------------------
say("\n=== 5. Style separability (Genre field as labels; Phase 6 preview) ===")
STYLE = {
    "zouk": lambda g: "zouk" in g and "ghetto" not in g,
    "kizomba family": lambda g: any(w in g for w in ("kizomba", "semba", "tarraxinha", "urban kiz", "ghetto zouk", "kiz")),
    "house": lambda g: "house" in g,
    "bollywood/desi": lambda g: any(w in g for w in ("bollywood", "bhangra", "punjabi", "desi", "hindi", "indian")),
    "reggaeton/latin": lambda g: any(w in g for w in ("reggaeton", "latin", "bachata", "salsa")),
}
labeled = [i for i, t in enumerate(T) if t["genre"]]
style_res = {}
emb = np.stack([T[i]["emb"] for i in labeled]).astype(np.float64)
emb = (emb - emb.mean(0)) / (emb.std(0) + 1e-9)
g_emb = emb.T @ emb
for name, fn in STYLE.items():
    y = np.array([fn(T[i]["genre"]) for i in labeled], float)
    if y.sum() < 30:
        continue
    oof = ridge_oof(emb, y, g_emb, [100.0, 1000.0, 10000.0], 5, 0)
    best = max(range(3), key=lambda a: auc(oof[a], y))
    res = {"positives": int(y.sum()), "embedding_cv_auc": round(auc(oof[best], y), 3)}
    if name == "zouk":
        res["discogs_zouk_head_auc"] = round(
            auc([T[i]["discogs"].get("Folk, World, & Country---Zouk", 0.0) for i in labeled], y), 3
        )
    style_res[name] = res
    say(f"  {name:16s} {res}")
OUT["style"] = style_res

json.dump(OUT, open(os.path.join(HERE, "model_analysis.json"), "w"), indent=1, default=str)
say("\nwritten model_analysis.json and element_seed_disagreements.json")
