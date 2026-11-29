"""ReccoBeats check + signal: tempo-verified subset, validation, energy-model test."""
import json, math, os, sqlite3, collections
import numpy as np
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import choose_tracks
from vdj_manager.analysis.analysis_cache import AnalysisCache, DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.analysis import energy_scale as es
from vdj_manager.analysis.model_suite import ModelSuite
CONF={"file_isrc","file_mbid","acoustid","text"}
TOL=0.04
def octave_match(a, b):
    if not a or not b: return None
    r = a / b
    return any(abs(r * m - 1) <= TOL for m in (0.5, 2/3, 1.0, 1.5, 2.0))
con=sqlite3.connect(os.path.expanduser('~/.vdj_manager/analysis.db'))
meta={p:json.loads(r) for p,r in con.execute("select file_path,result_value from analysis_results where analysis_type='metadata:v1'")}
feat={p:json.loads(r)["features"] for p,r in con.execute("select file_path,result_value from analysis_results where analysis_type='features:v2'")}
rb={}; stats=collections.Counter()
for p,d in meta.items():
    if (d.get("identity") or {}).get("method") not in CONF: continue
    x=((d.get("sources") or {}).get("reccobeats") or {}).get("data")
    if not x or p not in feat: continue
    f=feat[p]; ours=f.get("tempo_vdj") or f.get("tempo_librosa")
    ok=octave_match(x.get("tempo"), ours)
    stats["tempo agrees" if ok else ("tempo disagrees" if ok is False else "no tempo")]+=1
    if ok: rb[p]=x
print(f"ReccoBeats tracks: {sum(stats.values())} -> {dict(stats)}")
by_method=collections.Counter((meta[p]["identity"]["method"], p in rb) for p in meta if ((meta[p].get("sources") or {}).get("reccobeats") or {}).get("data") and p in feat and meta[p]["identity"].get("method") in CONF)
print("verified share by identity method:", {m: f"{by_method[(m,True)]}/{by_method[(m,True)]+by_method[(m,False)]}" for m in CONF if by_method[(m,True)]+by_method[(m,False)]})
json.dump(sorted(rb), open(os.path.join(os.path.dirname(__file__),"rb_verified.json"),"w"))

# --- energy: validation + signal test -------------------------------------
db=VDJDatabase(MYNVME_VDJ_DB); db.load()
cands,_=choose_tracks(db.songs.values())
current={l:s.energy for s,l in cands}
inputs=es.load_inputs(AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),[l for _,l in cands])
models=ModelSuite().required_models()
base=es.fit_energy(inputs,"features:v2",models)
sc=base.score(inputs)
def rk(a): return np.argsort(np.argsort(a))
def sp(a,b): return float(np.corrcoef(rk(np.array(a,float)),rk(np.array(b,float)))[0,1])
ps=[p for p in rb if p in sc]
y=[rb[p]["energy"] for p in ps]
print(f"\nEnergy vs ReccoBeats energy (tempo-verified, n={len(ps)}):")
print(f"  model {sp(y,[sc[p].predicted for p in ps]):.3f} | spread {sp(y,[sc[p].spread for p in ps]):.3f} | MIK scale {sp(y,[sc[p].mik_scale for p in ps]):.3f}", end="")
pc=[p for p in ps if current.get(p)]; print(f" | current Grouping {sp([rb[p]['energy'] for p in pc],[current[p] for p in pc]):.3f} (n={len(pc)})")
mik_ps=[p for p in ps if inputs[p].mik is not None]
print(f"  MIK energy itself {sp([rb[p]['energy'] for p in mik_ps],[inputs[p].mik for p in mik_ps]):.3f} (n={len(mik_ps)})")

# Signal test: add ReccoBeats energy/danceability/loudness/valence as features (+ has_rb flag).
for p,inp in inputs.items():
    x=rb.get(p)
    inp.features=dict(inp.features)
    if x:
        for k in ("energy","danceability","loudness","valence","acousticness"):
            inp.features[f"rb:{k}"]=float(x[k])
        inp.features["rb:has"]=1.0
    else:
        inp.features["rb:has"]=0.0
withrb=es.fit_energy(inputs,"features:v2",models)
sc2=withrb.score(inputs)
print(f"\nSignal test (CV on MIK targets): base spearman {base.cv['spearman']} within1 {base.cv['within1']} -> with ReccoBeats {withrb.cv['spearman']} within1 {withrb.cv['within1']}")
# CV restricted to rb tracks: refit-free proxy = in-sample agreement with MIK on rb subset
sub=[p for p in mik_ps]
print(f"  on verified MIK tracks: model-vs-MIK spearman base {sp([inputs[p].mik for p in sub],[sc[p].predicted for p in sub]):.3f} -> with RB {sp([inputs[p].mik for p in sub],[sc2[p].predicted for p in sub]):.3f}")
changed=sum(sc[p].spread!=sc2[p].spread for p in sc)
print(f"  spread levels that would change with the signal: {changed} of {len(sc)}")
