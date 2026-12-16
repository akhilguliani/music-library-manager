"""Tests for analysis/mik_data.py (MIK tags, collection, key normalisation)."""

import sqlite3
import struct
import wave
from pathlib import Path

import pytest

from vdj_manager.analysis.analysis_cache import AnalysisCache
from vdj_manager.analysis.mik_data import (
    MIK_TAGS_ANALYSIS_TYPE,
    bookmark_path,
    combine,
    load_collections,
    load_mik_records,
    normalize_key,
    path_key,
    read_collection,
    read_mik_tags,
)


class TestNormalizeKey:
    @pytest.mark.parametrize(
        "raw,camelot,standard,mode",
        [
            ("8A", "8A", "Am", "minor"),
            ("08a", "8A", "Am", "minor"),
            ("11B", "11B", "A", "major"),
            ("Am", "8A", "Am", "minor"),
            ("Bbm", "3A", "A#m", "minor"),
            ("F#", "2B", "F#", "major"),
            ("A minor", "8A", "Am", "minor"),
            ("Eb major", "5B", "D#", "major"),
        ],
    )
    def test_formats(self, raw, camelot, standard, mode):
        assert normalize_key(raw) == {"camelot": camelot, "standard": standard, "mode": mode}

    @pytest.mark.parametrize("raw", [None, "", "13A", "H", "Cb"])
    def test_invalid(self, raw):
        assert normalize_key(raw) is None


def _silent_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * 800)


class TestReadMikTags:
    def test_mp3_frames(self, tmp_path):
        from mutagen.id3 import GEOB, ID3, TBPM, TKEY, TXXX

        f = tmp_path / "a.mp3"
        f.write_bytes(b"")
        tags = ID3()
        tags.add(TXXX(encoding=3, desc="EnergyLevel", text="6"))
        tags.add(TKEY(encoding=3, text="10A"))
        tags.add(TBPM(encoding=3, text="92"))
        tags.add(GEOB(encoding=0, mime="application/json", desc="CuePoints", data=b"{}"))
        tags.save(f)
        assert read_mik_tags(str(f)) == {"energy": 6, "key": "10A", "bpm": 92.0}

    def test_wav_with_geob_frames(self, tmp_path):
        # Regression: the old reader crashed on WAV files carrying MIK GEOB frames.
        from mutagen.id3 import GEOB, TKEY, TXXX
        from mutagen.wave import WAVE

        f = tmp_path / "a.wav"
        _silent_wav(f)
        audio = WAVE(f)
        audio.add_tags()
        audio.tags.add(TXXX(encoding=3, desc="EnergyLevel", text="7"))
        audio.tags.add(TKEY(encoding=3, text="Bm"))
        audio.tags.add(GEOB(encoding=0, mime="application/json", desc="Energy", data=b"[]"))
        audio.save()
        assert read_mik_tags(str(f)) == {"energy": 7, "key": "Bm"}

    def test_flac_vorbis_comments(self, tmp_path):
        import numpy as np
        import soundfile as sf
        from mutagen.flac import FLAC

        f = tmp_path / "a.flac"
        sf.write(f, np.zeros(800, dtype="float32"), 8000, format="FLAC")
        audio = FLAC(f)
        audio["ENERGYLEVEL"] = "5"
        audio["INITIALKEY"] = "8A"
        audio["BPM"] = "90"
        audio.save()
        assert read_mik_tags(str(f)) == {"energy": 5, "key": "8A", "bpm": 90.0}

    def test_alternative_tag_names(self, tmp_path):
        from mutagen.id3 import ID3, TXXX

        f = tmp_path / "a.mp3"
        f.write_bytes(b"")
        tags = ID3()
        tags.add(TXXX(encoding=3, desc="MIK_ENERGY", text="6.0"))
        tags.add(TXXX(encoding=3, desc="MIK_KEY", text="4A"))
        tags.save(f)
        assert read_mik_tags(str(f)) == {"energy": 6, "key": "4A"}

    def test_legacy_reader_wraps_new_reader_for_wav(self, tmp_path):
        from mutagen.id3 import GEOB, TXXX
        from mutagen.wave import WAVE

        from vdj_manager.analysis.audio_features import MixedInKeyReader

        f = tmp_path / "a.wav"
        _silent_wav(f)
        audio = WAVE(f)
        audio.add_tags()
        audio.tags.add(TXXX(encoding=3, desc="EnergyLevel", text="7"))
        audio.tags.add(GEOB(encoding=0, mime="application/json", desc="Key", data=b"{}"))
        audio.save()
        result = MixedInKeyReader().read_tags(str(f))
        assert result["energy"] == 7 and result["key"] is None

    def test_untagged_file(self, tmp_path):
        f = tmp_path / "a.wav"
        _silent_wav(f)
        assert read_mik_tags(str(f)) == {}


def make_bookmark(path: str) -> bytes:
    """Minimal macOS bookmark with a path-component array (TOC key 0x1004)."""
    header = 48
    body = bytearray()
    body += struct.pack("<I", 0)  # TOC offset placeholder (relative to header)
    item_offsets = []
    for part in path.strip("/").split("/"):
        data = part.encode()
        item_offsets.append(len(body))
        body += struct.pack("<II", len(data), 0x0101) + data
        body += b"\0" * (-len(body) % 4)
    array_off = len(body)
    body += struct.pack("<II", 4 * len(item_offsets), 0x0601)
    body += b"".join(struct.pack("<I", o) for o in item_offsets)
    toc_off = len(body)
    body += struct.pack("<IIIII", 0, 0xFFFFFFFE, 1, 0, 1) + struct.pack(
        "<III", 0x1004, array_off, 0
    )
    struct.pack_into("<I", body, 0, toc_off)
    head = b"book" + struct.pack("<III", header + len(body), 0x10040000, header) + b"\0" * 32
    return head + bytes(body)


class TestBookmark:
    def test_roundtrip(self):
        path = "/Volumes/MyNVMe/Main/DJ Kakah/08 - Get Lucky.mp3"
        assert bookmark_path(make_bookmark(path)) == path

    def test_garbage(self):
        assert bookmark_path(b"nope") is None
        assert bookmark_path(b"book" + b"\xff" * 20) is None


def _collection(path: Path, songs: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE ZSONG (Z_PK INTEGER, ZBOOKMARKDATA BLOB, ZKEY TEXT, ZENERGY REAL, ZTEMPO REAL)"
    )
    conn.execute(
        "CREATE TABLE ZENERGYSEGMENT (ZSONG INTEGER, ZSTARTTIME REAL, ZLENGTH REAL, ZENERGY REAL)"
    )
    for pk, track, key, energy, tempo, segs in songs:
        conn.execute(
            "INSERT INTO ZSONG VALUES (?, ?, ?, ?, ?)",
            (pk, make_bookmark(track), key, energy, tempo),
        )
        for start, length, e in segs:
            conn.execute("INSERT INTO ZENERGYSEGMENT VALUES (?, ?, ?, ?)", (pk, start, length, e))
    conn.commit()
    conn.close()


class TestCollection:
    def test_read_collection_with_segments(self, tmp_path):
        db = tmp_path / "Collection11.mikdb"
        _collection(db, [(1, "/V/a.mp3", "11A", 5.0, 89.98, [(30, 20, 6), (0, 30, 4)])])
        out = read_collection(db)
        assert out[path_key("/V/a.mp3")] == {
            "key": "11A",
            "energy": 5,
            "tempo": 89.98,
            "segments": [[0.0, 30.0, 4.0], [30.0, 20.0, 6.0]],
        }

    def test_loudness_comes_from_mik_11_only(self, tmp_path):
        """ZVOLUMELUFS exists in Collection11 only; 0.0 means not measured."""
        from vdj_manager.analysis.mik_data import mik_lufs

        _collection(tmp_path / "Collection10.mikdb", [(1, "/V/old.mp3", "1A", 3.0, 80, [])])
        db = tmp_path / "Collection11.mikdb"
        _collection(db, [(1, "/V/a.mp3", "8A", 6.0, 81, []), (2, "/V/b.mp3", "8A", 6.0, 81, [])])
        conn = sqlite3.connect(db)
        conn.execute("ALTER TABLE ZSONG ADD COLUMN ZVOLUMELUFS REAL")
        conn.execute("UPDATE ZSONG SET ZVOLUMELUFS = CASE Z_PK WHEN 1 THEN -11.806 ELSE 0.0 END")
        conn.commit()
        conn.close()
        merged = load_collections(tmp_path)
        assert merged[path_key("/V/a.mp3")]["lufs"] == -11.81
        assert "lufs" not in merged[path_key("/V/b.mp3")]
        assert mik_lufs(["/V/a.mp3", "/V/b.mp3", "/V/old.mp3", "/V/x.mp3"], merged) == {
            "/V/a.mp3": -11.81
        }

    def test_newer_collection_wins(self, tmp_path):
        _collection(
            tmp_path / "Collection10.mikdb",
            [(1, "/V/a.mp3", "1A", 3.0, 80, []), (2, "/V/b.mp3", "2A", 4.0, 90, [])],
        )
        _collection(tmp_path / "Collection11.mikdb", [(1, "/V/a.mp3", "8A", 6.0, 81, [])])
        merged = load_collections(tmp_path)
        assert merged[path_key("/V/a.mp3")]["energy"] == 6
        assert merged[path_key("/V/b.mp3")]["energy"] == 4

    def test_missing_collection(self, tmp_path):
        assert read_collection(tmp_path / "none.mikdb") == {}


class TestCombine:
    def test_tags_win(self):
        rec = combine(
            {"energy": 6, "key": "Am"},
            {"energy": 5, "key": "9A", "tempo": 90.0, "segments": [[0, 30, 4]]},
        )
        assert rec == {
            "energy": 6,
            "energy_from": "tags",
            "key": {"camelot": "8A", "standard": "Am", "mode": "minor"},
            "bpm": 90.0,
            "segments": [[0, 30, 4]],
        }

    def test_collection_only(self):
        rec = combine({}, {"energy": 5, "key": "11A", "segments": []})
        assert rec["energy"] == 5 and rec["energy_from"] == "collection"

    def test_nothing(self):
        assert combine({}, None) is None
        assert combine({"bpm": 90.0}, {}) is None


def test_path_key_normalises_unicode():
    import unicodedata

    nfd = unicodedata.normalize("NFD", "/V/Zouk Clássicos/a.mp3")
    assert path_key(nfd) == path_key("/V/Zouk Clássicos/a.mp3")


def test_load_mik_records_merges_live_collection(tmp_path):
    files = []
    for name in ("a", "b", "c"):
        f = tmp_path / f"{name}.mp3"
        f.write_bytes(b"x")
        files.append(str(f))
    cache = AnalysisCache(tmp_path / "c.db")
    cache.put_batch(
        [
            (files[0], MIK_TAGS_ANALYSIS_TYPE, '{"energy": 6, "key": "Am"}'),
            (files[1], MIK_TAGS_ANALYSIS_TYPE, "{}"),
            (files[2], MIK_TAGS_ANALYSIS_TYPE, "{not json"),
        ]
    )
    collection = {path_key(files[1]): {"energy": 4, "key": "2B", "segments": [[0, 10, 4]]}}
    records = load_mik_records(cache, files, collection)
    assert records[files[0]]["energy"] == 6
    # b had no tags; MIK analysed it later without writing tags: picked up live.
    assert records[files[1]]["energy_from"] == "collection"
    assert files[2] not in records  # corrupt row treated as not read
