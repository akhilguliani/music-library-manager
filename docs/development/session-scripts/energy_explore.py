"""Phase 2 exploration: how well do features predict MIK energy?"""
import json, sqlite3, os, numpy as np
from collections import Counter
from vdj_manager.analysis.analysis_cache import AnalysisCache, DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.analysis.feature_store import load_cached_batch
from vdj_manager.analysis.dance_vocab import flatten
from vdj_manager.analysis.mik_data import load_mik_records
from vdj_manager.analysis.model_suite import decode_embedding
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import choose_tracks
from scipy.stats import spearmanr
from sklearn.linear_model import RidgeCV
from sklearn.model_selection import cross_val_predict, KFold
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import make_pipeline

db=VDJDatabase(MYNVME_VDJ_DB); db.load()
cands,_=choose_tracks(db.songs.values())
paths=[l for _,l in cands]
groupings={l:s.energy for s,l in cands}
cache=AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
feats=load_cached_batch(cache, paths)
mik=load_mik_records(cache, paths)
keys=sorted({k for e in feats.values() for k in flatten(e)})
rows=[]; 
for p,e in feats.items():
    m=mik.get(p)
    if not m or m.get("energy") is None: continue
    f=flatten(e); seg=m["segments"]
    segmean=(sum(l*en for _,l,en in seg)/sum(l for _,l,_ in seg)) if seg and sum(l for _,l,_ in seg)>0 else None
    rows.append((p,[f.get(k,np.nan) for k in keys], decode_embedding(e["models"]["embedding"]), m["energy"], segmean, groupings.get(p)))
X=np.array([r[1] for r in rows],float); X=np.where(np.isnan(X), np.nanmedian(X,axis=0), X)
E=np.array([r[2] for r in rows],float); y=np.array([r[3] for r in rows],float)
print("tracks with MIK energy + features:", len(rows), "| features:", len(keys))
seg=[r[4] for r in rows]; print("with segments:", sum(s is not None for s in seg))
ys=np.array([s if s is not None else np.nan for s in seg]); ok=~np.isnan(ys)
print("segment-mean vs MIK energy spearman:", round(spearmanr(ys[ok],y[ok])[0],3))
g=[(r[5],r[3]) for r in rows if r[5] is not None]; print("Grouping present:", len(g), "| equals MIK:", sum(a==b for a,b in g))
cv=KFold(5,shuffle=True,random_state=0)
for name,M in [("handcrafted",X),("embedding",E),("both",np.hstack([X,E]))]:
    pred=cross_val_predict(make_pipeline(StandardScaler(),RidgeCV(alphas=np.logspace(-1,4,12))),M,y,cv=cv)
    print(f"{name:12s} spearman {spearmanr(pred,y)[0]:.3f}  MAE {np.mean(np.abs(pred-y)):.2f}  exact(rounded) {np.mean(np.round(pred)==y):.1%}  within1 {np.mean(np.abs(np.round(pred)-y)<=1):.1%}")
m=make_pipeline(StandardScaler(),RidgeCV(alphas=np.logspace(-1,4,12))).fit(X,y)
coef=m[-1].coef_; top=np.argsort(-np.abs(coef))[:15]
print("top handcrafted weights:", [(keys[i],round(coef[i],2)) for i in top])
