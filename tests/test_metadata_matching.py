"""Tests for metadata/matching.py (query building and fuzzy scoring)."""

import pytest

from vdj_manager.core.models import Infos, Song, Tags
from vdj_manager.metadata.matching import (
    TrackQuery,
    normalize,
    query_from_song,
    score_candidate,
    similarity,
    valid_isrc,
)


class TestNormalize:
    def test_accents_case_punctuation(self):
        assert normalize("Beyoncé & JAY-Z!") == "beyonce and jay z"

    def test_similarity_token_order(self):
        assert similarity("Mark Morrison The Mack", "The Mack Mark Morrison") == pytest.approx(1.0)

    def test_similarity_unrelated(self):
        assert similarity("Faded", "Knights of Cydonia") < 0.4

    def test_similarity_empty(self):
        assert similarity("", "x") == 0.0


class TestIsrc:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("USIR20400274", "USIR20400274"),
            ("us-ir2-04-00274", "USIR20400274"),
            ("GB-AHT-05-00600", "GBAHT0500600"),
        ],
    )
    def test_valid(self, raw, expected):
        assert valid_isrc(raw) == expected

    @pytest.mark.parametrize("raw", ["WWW.DJMAZA.COM", "", None, "USIR2040027", "1234567890AB"])
    def test_invalid(self, raw):
        assert valid_isrc(raw) is None


class TestQueryFromSong:
    def test_uses_tags(self):
        song = Song(
            FilePath="D:/x.mp3",
            tags=Tags(Author="Khalid", Title="Location"),
            infos=Infos(SongLength=219.0),
        )
        q = query_from_song(song)
        assert (q.artist, q.title, q.duration, q.is_remix) == ("Khalid", "Location", 219.0, False)

    def test_falls_back_to_filename(self):
        song = Song(FilePath="D:/Music/07 - Mark Morrison - Return of the Mack [www.DJLUV.in].mp3")
        q = query_from_song(song)
        assert q.artist == "Mark Morrison"
        assert q.title == "Return of the Mack"

    def test_detects_remix_in_title_or_remix_field(self):
        assert query_from_song(
            Song(FilePath="x", tags=Tags(Author="A", Title="Song - Zouk Remix"))
        ).is_remix
        assert query_from_song(
            Song(FilePath="x", tags=Tags(Author="A", Title="S", Remix="DJ X Edit"))
        ).is_remix

    def test_reads_isrc_from_file(self, tmp_path):
        from mutagen.id3 import ID3, TSRC

        f = tmp_path / "a.mp3"
        f.write_bytes(b"")
        tags = ID3()
        tags.add(TSRC(encoding=3, text="us-ir2-04-00274"))
        tags.save(f)
        q = query_from_song(Song(FilePath=str(f), tags=Tags(Author="A", Title="T")), str(f))
        assert q.isrc == "USIR20400274"

    def test_junk_isrc_ignored(self, tmp_path):
        from mutagen.id3 import ID3, TSRC

        f = tmp_path / "a.mp3"
        f.write_bytes(b"")
        tags = ID3()
        tags.add(TSRC(encoding=3, text="WWW.DJMAZA.COM"))
        tags.save(f)
        assert query_from_song(Song(FilePath=str(f)), str(f)).isrc is None


class TestSearchVariants:
    def test_plain_track_single_variant(self):
        q = TrackQuery("Khalid", "Location")
        assert q.search_variants() == [("Khalid", "Location", True)]

    def test_strips_version_suffix(self):
        assert TrackQuery("DJ Alexy", "Cash Me Outside - Zouk Remix (DJ Alexy)").search_title == (
            "Cash Me Outside"
        )

    def test_dj_artist_adds_title_only_variant(self):
        q = TrackQuery("DJ Alexy", "Cash Me Outside - Zouk Remix", is_remix=True)
        assert q.search_variants()[-1] == ("", "Cash Me Outside", False)

    def test_embedded_original_artist(self):
        q = TrackQuery("DJ Alexy", "The Mack - Nevada - Zouk Remix", is_remix=True)
        assert ("The Mack", "Nevada", True) in q.search_variants()

    def test_swapped_artist_and_title(self):
        q = TrackQuery("Doin' Time", "Lana Del Rey - A Zouk With Drops", is_remix=True)
        assert ("Lana Del Rey", "Doin' Time", True) in q.search_variants()


class TestScoreCandidate:
    def test_exact_match(self):
        q = TrackQuery("Khalid", "Location", duration=219.0)
        assert score_candidate(q, "Khalid", "Location", 220.0) == pytest.approx(1.0)

    def test_duration_mismatch_rejects(self):
        q = TrackQuery("Khalid", "Location", duration=219.0)
        assert score_candidate(q, "Khalid", "Location", 400.0) < 0.3

    def test_remix_duration_is_lenient(self):
        q = TrackQuery("Artist", "Song", duration=300.0, is_remix=True)
        assert score_candidate(q, "Artist", "Song", 200.0) >= 0.75

    def test_title_only_stays_below_accept(self):
        q = TrackQuery("DJ Alexy", "Faded", duration=200.0, is_remix=True)
        assert score_candidate(q, "Alan Walker", "Faded", 212.0, query_artist="") < 0.85

    def test_unknown_duration_discounted(self):
        q = TrackQuery("Khalid", "Location")
        assert score_candidate(q, "Khalid", "Location", None) == pytest.approx(0.9)
