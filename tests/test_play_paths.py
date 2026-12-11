"""Ordered play paths (export/play_paths.py)."""

from vdj_manager.core.models import Infos, Scan, Song, Tags
from vdj_manager.export.play_paths import PathTrack, order_path
from vdj_manager.export.vdj_folders import render_list


def _t(name, energy=5, bpm=80.0, camelot=(8, 0)):
    return PathTrack(f"/m/{name}.mp3", name, "", 200.0, bpm, camelot, energy)


def test_from_song_folds_tempo_and_reads_camelot():
    song = Song(
        FilePath="D:/x/a.mp3",
        tags=Tags(Title="A", Author="B", Key="Am", Grouping="7"),
        infos=Infos(SongLength=241.3),
        scan=Scan(Bpm=0.4),  # 150 BPM -> felt 75
    )
    t = PathTrack.from_song(song, "/Volumes/MyNVMe/x/a.mp3")
    assert (t.bpm, t.camelot, t.energy, t.length) == (75.0, (8, 0), 7, 241.3)
    assert t.path == "/Volumes/MyNVMe/x/a.mp3"
    bare = PathTrack.from_song(Song(FilePath="D:/b.mp3"), "/b.mp3")
    assert (bare.bpm, bare.camelot, bare.energy) == (None, None, None)


def test_energy_rises_and_neighbours_stay_close():
    tracks = [
        _t("peak", 9, 95),
        _t("warm-far-key", 3, 72, (2, 1)),
        _t("start", 3, 70),
        _t("warm-near", 3, 71, (9, 0)),
        _t("mid", 6, 80),
        _t("unknown", None, None, None),
    ]
    names = [t.title for t in order_path(tracks)]
    assert names[0] == "start"  # slowest of the calmest level
    assert names.index("warm-near") < names.index("warm-far-key")  # compatible key first
    assert names.index("mid") < names.index("peak")
    assert names.index("unknown") < names.index("mid")  # unknown energy counts as 5
    assert sorted(names) == sorted(t.title for t in tracks)


def test_order_path_small_inputs():
    assert order_path([]) == []
    one = [_t("a")]
    assert order_path(one) == one


def test_render_list_matches_virtualdj_format():
    text = render_list([PathTrack("/m/It's.mp3", 'Say "hi"', "A&B", 200.04, 80.0, None, 5)])
    assert text == (
        '<?xml version="1.0" encoding="UTF-8"?>\r\n<VirtualFolder>\r\n'
        '\t<song path="/m/It&apos;s.mp3" songlength="200.0" artist="A&amp;B" '
        'title="Say &quot;hi&quot;" idx="0" />\r\n</VirtualFolder>\r\n'
    )
