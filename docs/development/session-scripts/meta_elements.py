"""Full metadata (all sources) for the tracks in the Elements folder, time-capped."""
import glob, os, time, json, collections
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from lxml import etree
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import select_tracks
from vdj_manager.analysis.mik_data import path_key
from vdj_manager.analysis.analysis_cache import AnalysisCache, DEFAULT_ANALYSIS_CACHE_PATH
from vdj_manager.metadata.resolver import MetadataClients, resolve_and_cache, fill_reccobeats
DEADLINE = time.time() + 12 * 60
paths = set()
for f in glob.glob("/Volumes/MyNVMe/VirtualDJ/Folders/Elements.subfolders/**/*.vdjfolder", recursive=True):
    paths |= {path_key(s.get("path")) for s in etree.parse(f).getroot().iter("song")}
db = VDJDatabase(MYNVME_VDJ_DB); db.load()
todo = [(s, l) for s, l, r in select_tracks(db.songs.values()) if l and path_key(l) in paths]
print("elements tracks:", len(paths), "matched in DB:", len(todo), flush=True)
clients = MetadataClients.from_config({"lastfm", "deezer", "reccobeats"})
print("sources:", sorted(k for k, v in vars(clients).items() if v), flush=True)
cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
done = collections.Counter(); t0 = time.time()
def work(song, local):
    if time.time() > DEADLINE: return "skipped (time cap)"
    try:
        e = resolve_and_cache(song, local, cache, clients, skip=frozenset({"reccobeats"}))
        return (e.get("identity") or {}).get("method")
    except Exception as ex:
        return f"error"
with ThreadPoolExecutor(4) as pool:
    futs = [pool.submit(work, s, l) for s, l in todo]
    for i, f in enumerate(futs, 1):
        done[f.result()] += 1
        if i % 50 == 0: print(f"{i}/{len(todo)} {time.time()-t0:.0f}s {dict(done)}", flush=True)
print("identity:", dict(done), f"{time.time()-t0:.0f}s", flush=True)
n = fill_reccobeats(cache, [l for _, l in todo], clients.reccobeats) if clients.reccobeats else 0
print("reccobeats updated:", n, flush=True)
