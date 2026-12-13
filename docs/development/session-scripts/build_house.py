"""House folder: all house tracks, split into subfolders by type. Usage: build_house.py OUT_DIR"""
import json, os, re, sqlite3, sys, collections
from xml.sax.saxutils import escape
from vdj_manager.core.database import VDJDatabase
from vdj_manager.config import MYNVME_VDJ_DB
from vdj_manager.analysis.track_filter import choose_tracks
from vdj_manager.analysis.mik_data import normalize_key
OUT = os.path.join(sys.argv[1], "House.subfolders")
db = VDJDatabase(MYNVME_VDJ_DB); db.load(); cands, _ = choose_tracks(db.songs.values())
con = sqlite3.connect(os.path.expanduser("~/.vdj_manager/analysis.db"))
F = {p: json.loads(r) for p, r in con.execute("select file_path,result_value from analysis_results where analysis_type='features:v2'")}
ZK = re.compile(r"zouk|kiz|kizomba|tarrax|semba|ghetto ?zouk", re.I)
H = re.compile(r"house|amapiano|garage|afro ?tech", re.I)
TYPES = ["01 Afro House", "02 Amapiano", "03 Deep House", "04 Tech House", "05 Progressive & Melodic House",
         "06 Electro & EDM House", "07 Tropical House", "08 UK Garage & Bass", "09 House (classic & vocal)"]
def classify(song, local):
    genre = (song.tags.genre or "") if song.tags else ""
    text = f"{genre} {local}"
    e = F.get(local) or {}; g = (e.get("models") or {}).get("genre") or {}; f = e.get("features") or {}
    bpm = f.get("tempo_vdj") or f.get("tempo_librosa") or 0
    houseish = {k.split("---")[1]: v for k, v in g.items() if re.search("House|Garage", k) and not k.startswith("Rock")}
    top = max(g, key=g.get) if g else ""
    by_folder = bool(re.search(r"/[^/]*(house|amapiano)[^/]*/", local, re.I)) and not ZK.search(text)
    explicit = bool(H.search(genre)) or by_folder
    audio = ("House" in top or "Garage" in top) and g.get(top, 0) >= 0.35 and (108 <= bpm <= 135 or 54 <= bpm <= 67.5) and not ZK.search(text)
    if not (explicit or audio) or ZK.search(os.path.basename(local)): return None
    t = text.lower()
    if "amapiano" in t: return "02 Amapiano"
    if re.search(r"afro ?house|afro ?tech", t) or (g.get("Funk / Soul---Afrobeat", 0) >= 0.1 and houseish): return "01 Afro House"
    if "deep house" in t: return "03 Deep House"
    if "tech house" in t: return "04 Tech House"
    if re.search(r"progressive|melodic", t): return "05 Progressive & Melodic House"
    if re.search(r"garage|bass", genre.lower()): return "08 UK Garage & Bass"
    if not houseish: return "09 House (classic & vocal)"
    best = max(houseish, key=houseish.get)
    return {"Deep House": "03 Deep House", "Tech House": "04 Tech House", "Progressive House": "05 Progressive & Melodic House",
            "Electro House": "06 Electro & EDM House", "Euro House": "06 Electro & EDM House", "Tropical House": "07 Tropical House",
            "UK Garage": "08 UK Garage & Bass", "Speed Garage": "08 UK Garage & Bass", "Garage House": "08 UK Garage & Bass",
            "Tribal House": "01 Afro House"}.get(best, "09 House (classic & vocal)")
lists = collections.defaultdict(list)
for song, local in cands:
    t = classify(song, local)
    if t:
        f = (F.get(local) or {}).get("features") or {}
        bpm = f.get("tempo_vdj") or f.get("tempo_librosa") or 0
        if bpm and bpm < 80: bpm *= 2
        key = normalize_key(song.tags.key if song.tags else None)
        lists[t].append((round(bpm), key["camelot"] if key else "99Z", song.energy or 0, local, song.display_name))
os.makedirs(OUT, exist_ok=True)
total = 0
for t in TYPES:
    items = sorted(lists.get(t, []), key=lambda x: (x[0], int(x[1][:-1]), x[1][-1], x[2]))
    if not items: continue
    total += len(items)
    body = "\n".join(f' <song path="{escape(x[3], {chr(34): "&quot;", chr(39): "&apos;"})}" idx="{i}" />' for i, x in enumerate(items))
    open(os.path.join(OUT, t + ".vdjfolder"), "w", encoding="utf-8", newline="\n").write(
        '<?xml version="1.0" encoding="UTF-8"?>\n<VirtualFolder noDuplicates="no">\n' + body + "\n</VirtualFolder>\n")
    bpms = [x[0] for x in items if x[0]]
    print(f"{t:34s} {len(items):4d}  BPM {min(bpms) if bpms else '-'}-{max(bpms) if bpms else '-'}  e.g. " + " | ".join(x[4][:32] for x in items[:: max(1, len(items)//3)][:3]))
print("total", total)
