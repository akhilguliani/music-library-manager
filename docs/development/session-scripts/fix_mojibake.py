"""Repair UTF-8-read-as-cp1252 mojibake in .vdjfolder attribute values (text-level, format preserved).

Usage: python fix_mojibake.py ROOT [--apply]
"""
import os, re, sys
from pathlib import Path
from lxml import etree
MARK = re.compile(r"[ÃÂâ][\x80-\xbf€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ¡-¿]|â€")
def repair(text):
    if not MARK.search(text): return text
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if len(MARK.findall(fixed)) < len(MARK.findall(text)): return fixed
    # mixed strings: repair each mojibake run separately
    def run(m):
        s = m.group(0)
        for enc in ("cp1252", "latin-1"):
            try: return s.encode(enc).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError): pass
        return s
    return re.sub(r"(?:[ÃÂâ][^\s\"<>]{1,2})+", run, text)
ATTR = re.compile(r'(\s(?:artist|title|remix|album|genre)=")([^"]*)(")')
root, apply = Path(sys.argv[1]), "--apply" in sys.argv
total = 0
for f in sorted(root.rglob("*.vdjfolder")):
    if f.name.startswith("._"): continue
    raw = f.read_text(encoding="utf-8")
    changes = []
    def sub(m):
        new = repair(m.group(2))
        if new != m.group(2): changes.append((m.group(2), new))
        return m.group(1) + new + m.group(3)
    out = ATTR.sub(sub, raw)
    if changes:
        total += len(changes)
        print(f"{f.relative_to(root)}: {len(changes)} fixes")
        for old, new in changes[:3]: print(f"    {old[:60]!r} -> {new[:60]!r}")
        assert len(out.splitlines()) == len(raw.splitlines())
        etree.fromstring(out.encode("utf-8"))  # still valid XML
        if apply:
            tmp = f.with_suffix(".vdjfolder.tmp"); tmp.write_text(out, encoding="utf-8", newline=""); os.replace(tmp, f)
print(f"{'applied' if apply else 'would apply'} {total} fixes")
