"""Validate dance tags + energy against Last.fm tags and ReccoBeats features."""
import json, os, sqlite3, collections, sys
import numpy as np
S=os.path.dirname(__file__)
loc=lambda p: p.replace("D:/","/Volumes/MyNVMe/",1)
c=sqlite3.connect(os.path.expanduser('~/.vdj_manager/analysis.db'))
meta={p:json.loads(r) for p,r in c.execute("select file_path,result_value from analysis_results where analysis_type='metadata:v1'")}
t=sqlite3.connect(os.path.expanduser('~/.vdj_manager/tags.db'))
ours=collections.defaultdict(set)
for p,tag in t.execute("select file_path,tag from owned where vocab='dance'"): ours[loc(p)].add(tag.lstrip('#'))
energy={loc(x["db_path"]):x for x in json.load(open(f"{S}/energy_report.json"))}
def rank(a): return np.argsort(np.argsort(a))
def sp(a,b): return float(np.corrcoef(rank(np.array(a)),rank(np.array(b)))[0,1])
CONF={"file_isrc","file_mbid","acoustid","text"}
lf={}; rb={}
for p,d in meta.items():
    if (d.get("identity") or {}).get("method") not in CONF or p not in ours: continue
    s=d.get("sources") or {}
    l=(s.get("lastfm") or {}).get("data") or {}
    if l.get("tags"): lf[p]={k.lower():w for k,w in l["tags"] if w>=10}
    r=(s.get("reccobeats") or {}).get("data")
    if r: rb[p]=r
print(f"tracks with our tags: {len(ours)} | confirmed + Last.fm tags: {len(lf)} | + ReccoBeats: {len(rb)}")
# Last.fm agreement: P(our tag | lastfm tag) vs base rate
pairs={"female-vocal":["female vocalists","female vocalist","female vocals"],"acoustic":["acoustic"],"instrumental":["instrumental"],
       "melancholic":["sad","melancholic","melancholy"],"chill":["chill","chillout","relaxing","mellow"],"romantic":["romantic","love","love songs"],
       "dark":["dark"],"uplifting":["happy","uplifting","feel good"],"drive":["dance","party","energetic"],"sensual":["sexy","sensual"]}
print("\nLast.fm check (tracks carrying the Last.fm tag -> share with our tag, vs library base rate):")
for ours_tag,names in pairs.items():
    hit=[p for p,tg in lf.items() if any(n in tg for n in names)]
    if len(hit)<8: print(f"  #{ours_tag:13s} n={len(hit):3d} (too few)"); continue
    rate=sum(ours_tag in ours[p] for p in hit)/len(hit); base=sum(ours_tag in ours[p] for p in lf)/len(lf)
    print(f"  #{ours_tag:13s} n={len(hit):3d}  ours {rate:5.1%}  base {base:5.1%}  lift x{rate/base if base else 0:.1f}")
if rb:
    print("\nReccoBeats check (rank correlation, n=%d):"%len(rb))
    ps=[p for p in rb if p in energy]
    print("  energy  vs our model prediction: %.2f | vs MIK-scale: %.2f | vs spread: %.2f | vs current Grouping: %.2f"%(
        sp([rb[p]["energy"] for p in ps],[energy[p]["predicted"] for p in ps]),
        sp([rb[p]["energy"] for p in ps],[energy[p]["mik_scale"] for p in ps]),
        sp([rb[p]["energy"] for p in ps],[energy[p]["spread"] for p in ps]),
        sp([rb[p]["energy"] for p in ps if energy[p]["current"]],[energy[p]["current"] for p in ps if energy[p]["current"]])))
    for feat,tag in [("acousticness","acoustic"),("instrumentalness","instrumental"),("valence","uplifting"),("valence","melancholic"),("danceability","drive")]:
        a=[rb[p][feat] for p in rb]; yes=[rb[p][feat] for p in rb if tag in ours[p]]; no=[rb[p][feat] for p in rb if tag not in ours[p]]
        if len(yes)>=5: print(f"  {feat:16s} median with #{tag}: {np.median(yes):.2f}  without: {np.median(no):.2f}  (n={len(yes)})")
