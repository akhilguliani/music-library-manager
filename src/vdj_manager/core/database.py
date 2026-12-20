"""VirtualDJ database XML parser and writer using lxml."""

import dataclasses
import functools
import os
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from lxml import etree

from ..config import AUDIO_EXTENSIONS
from .models import DatabaseStats, Infos, Link, Playlist, Poi, PoiType, Scan, Song, Tags


def _mutates(method):
    """Mark the database dirty when a mutator changed something."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        result = method(self, *args, **kwargs)
        if result is not False:
            self._generation += 1
        return result

    return wrapper


class VDJDatabase:
    """Parser and writer for VirtualDJ database.xml files."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._tree: etree._ElementTree | None = None
        self._root: etree._Element | None = None
        self._songs: dict[str, Song] = {}
        self._playlists: list[Playlist] = []
        self._filepath_to_elem: dict[str, etree._Element] = {}
        # Mutation counter, and its value at the last save to db_path
        self._generation = 0
        self._saved_generation = 0

    @property
    def dirty(self) -> bool:
        """True while the in-memory database has changes not yet in db_path."""
        return self._generation != self._saved_generation

    @property
    def is_loaded(self) -> bool:
        """Check if database is loaded."""
        return self._root is not None

    def load(self) -> None:
        """Load and parse the database XML file."""
        if not self.db_path.exists():
            raise FileNotFoundError(f"Database not found: {self.db_path}")

        parser = etree.XMLParser(
            remove_blank_text=False,
            strip_cdata=False,
            resolve_entities=False,
            no_network=True,
        )
        self._tree = etree.parse(str(self.db_path), parser)
        self._root = self._tree.getroot()

        # Parse all songs and build element index
        self._songs.clear()
        self._filepath_to_elem.clear()
        for song_elem in self._root.iter("Song"):
            song = self._parse_song(song_elem)
            if song:
                self._songs[song.file_path] = song
                self._filepath_to_elem[song.file_path] = song_elem

        # Parse playlists
        self._playlists.clear()
        for mylist in self._root.iter("MyList"):
            playlist = self._parse_playlist(mylist)
            if playlist:
                self._playlists.append(playlist)

    def _parse_song(self, elem: etree._Element) -> Song | None:
        """Parse a Song element into a Song model."""
        file_path = elem.get("FilePath")
        if not file_path:
            return None

        file_size = elem.get("FileSize")

        # Parse Tags
        tags = None
        tags_elem = elem.find("Tags")
        if tags_elem is not None:
            tags = Tags(
                Author=tags_elem.get("Author"),
                Title=tags_elem.get("Title"),
                Genre=tags_elem.get("Genre"),
                Album=tags_elem.get("Album"),
                TrackNumber=self._safe_int(tags_elem.get("TrackNumber")),
                Year=self._safe_int(tags_elem.get("Year")),
                Composer=tags_elem.get("Composer"),
                Grouping=tags_elem.get("Grouping"),
                Remix=tags_elem.get("Remix"),
                Label=tags_elem.get("Label"),
                Comment=tags_elem.get("Comment"),
                User2=tags_elem.get("User2"),
                Bpm=self._safe_float(tags_elem.get("Bpm")),
                Key=tags_elem.get("Key"),
                Color=tags_elem.get("Color"),
                Rating=self._safe_int(tags_elem.get("Rating")),
                Flag=self._safe_int(tags_elem.get("Flag")),
            )

        # Parse Infos
        infos = None
        infos_elem = elem.find("Infos")
        if infos_elem is not None:
            infos = Infos(
                SongLength=self._safe_float(infos_elem.get("SongLength")),
                FirstSeen=self._safe_int(infos_elem.get("FirstSeen")),
                LastPlay=self._safe_int(infos_elem.get("LastPlay")),
                PlayCount=self._safe_int(infos_elem.get("PlayCount")),
                Bitrate=self._safe_int(infos_elem.get("Bitrate")),
                Cover=infos_elem.get("Cover"),
                Gain=self._safe_float(infos_elem.get("Gain")),
            )

        # Parse Scan
        scan = None
        scan_elem = elem.find("Scan")
        if scan_elem is not None:
            scan = Scan(
                Bpm=self._safe_float(scan_elem.get("Bpm")),
                Key=scan_elem.get("Key"),
                Volume=self._safe_float(scan_elem.get("Volume")),
                Flag=self._safe_int(scan_elem.get("Flag")),
            )

        # Parse Poi (cue points, beatgrid, loops)
        pois = []
        for poi_elem in elem.iter("Poi"):
            poi_type_str = poi_elem.get("Type")
            if poi_type_str:
                try:
                    poi_type = PoiType(poi_type_str)
                    poi = Poi(
                        Type=poi_type,
                        Pos=self._safe_float(poi_elem.get("Pos")) or 0.0,
                        Name=poi_elem.get("Name"),
                        Num=self._safe_int(poi_elem.get("Num")),
                        Size=self._safe_float(poi_elem.get("Size")),
                        Point=self._safe_float(poi_elem.get("Point")),
                        Bpm=self._safe_float(poi_elem.get("Bpm")),
                    )
                    pois.append(poi)
                except ValueError:
                    pass  # Unknown POI type

        # Parse Links
        links = []
        for link_elem in elem.iter("Link"):
            source = link_elem.get("Source")
            if source:
                links.append(Link(Source=source))

        return Song(
            FilePath=file_path,
            FileSize=self._safe_int(file_size),
            tags=tags,
            infos=infos,
            scan=scan,
            pois=pois,
            links=links,
        )

    def _parse_playlist(self, elem: etree._Element) -> Playlist | None:
        """Parse a MyList element into a Playlist model."""
        name = elem.get("Name")
        if not name:
            return None

        file_paths = []
        for song_elem in elem.iter("Song"):
            file_path = song_elem.get("FilePath")
            if file_path:
                file_paths.append(file_path)

        return Playlist(Name=name, file_paths=file_paths)

    @staticmethod
    def _safe_int(value: str | None) -> int | None:
        """Safely convert string to int."""
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    @staticmethod
    def _safe_float(value: str | None) -> float | None:
        """Safely convert string to float."""
        if value is None:
            return None
        try:
            return float(value)
        except ValueError:
            return None

    @property
    def songs(self) -> dict[str, Song]:
        """Return all songs keyed by file path."""
        return self._songs

    @property
    def playlists(self) -> list[Playlist]:
        """Return all playlists."""
        return self._playlists

    def get_song(self, file_path: str) -> Song | None:
        """Get a song by file path."""
        return self._songs.get(file_path)

    def iter_songs(self) -> Iterator[Song]:
        """Iterate over all songs."""
        yield from self._songs.values()

    def get_stats(self, check_existence: bool = False) -> DatabaseStats:
        """Calculate database statistics."""
        stats = DatabaseStats(total_songs=len(self._songs))

        for song in self._songs.values():
            # Check path type
            if song.is_netsearch:
                stats.netsearch += 1
            elif song.is_windows_path:
                stats.windows_paths += 1
                drive = song.file_path[0].upper()
                if drive == "C":
                    stats.windows_c_paths += 1
                elif drive == "D":
                    stats.windows_d_paths += 1
                elif drive == "E":
                    stats.windows_e_paths += 1
            else:
                stats.local_files += 1
                if song.file_path.startswith("/Users/"):
                    stats.mac_home_paths += 1
                elif song.file_path.startswith("/Volumes/MyNVMe"):
                    stats.mynvme_paths += 1

            # Check file type
            ext = song.extension
            if ext in AUDIO_EXTENSIONS:
                stats.audio_files += 1
            else:
                if not song.is_netsearch:
                    stats.non_audio_files += 1

            # Check metadata
            if song.energy is not None:
                stats.with_energy += 1
            if song.cue_points:
                stats.with_cue_points += 1

            # Check file existence (expensive)
            if check_existence and not song.is_windows_path and not song.is_netsearch:
                if not Path(song.file_path).exists():
                    stats.missing_files += 1

        return stats

    @_mutates
    def update_song_tags(self, file_path: str, **kwargs) -> bool:
        """Update tags for a song in the XML tree."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(file_path)
        if song_elem is None:
            return False

        tags_elem = song_elem.find("Tags")
        if tags_elem is None:
            tags_elem = etree.SubElement(song_elem, "Tags")

        for key, value in kwargs.items():
            if value is not None:
                tags_elem.set(key, str(value))
            elif key in tags_elem.attrib:
                del tags_elem.attrib[key]

        # Update in-memory model
        if file_path in self._songs:
            song = self._songs[file_path]
            if song.tags is None:
                song.tags = Tags()
            # Map XML attribute names to Pydantic field names
            alias_map = {
                "tracknumber": "track_number",
            }
            for key, value in kwargs.items():
                attr_name = alias_map.get(key.lower(), key.lower())
                if hasattr(song.tags, attr_name):
                    setattr(song.tags, attr_name, value)

        return True

    @_mutates
    def update_song_scan(self, file_path: str, **kwargs) -> bool:
        """Update scan data for a song in the XML tree."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(file_path)
        if song_elem is None:
            return False

        scan_elem = song_elem.find("Scan")
        if scan_elem is None:
            scan_elem = etree.SubElement(song_elem, "Scan")

        for key, value in kwargs.items():
            if value is not None:
                scan_elem.set(key, str(value))

        return True

    @_mutates
    def update_song_infos(self, file_path: str, **kwargs) -> bool:
        """Update infos for a song in the XML tree.

        Accepts keyword arguments matching Infos element attributes:
        PlayCount, LastPlay, SongLength, Bitrate, etc.
        """
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(file_path)
        if song_elem is None:
            return False

        infos_elem = song_elem.find("Infos")
        if infos_elem is None:
            infos_elem = etree.SubElement(song_elem, "Infos")

        for key, value in kwargs.items():
            if value is not None:
                infos_elem.set(key, str(value))
            elif key in infos_elem.attrib:
                del infos_elem.attrib[key]

        # Update in-memory model
        if file_path in self._songs:
            song = self._songs[file_path]
            if song.infos is None:
                song.infos = Infos()
            # Map XML attribute names to Pydantic field names
            alias_map = {
                "playcount": "play_count",
                "lastplay": "last_played",
                "songlength": "song_length",
                "firstseen": "first_seen",
            }
            for key, value in kwargs.items():
                attr_name = alias_map.get(key.lower(), key.lower())
                if hasattr(song.infos, attr_name):
                    setattr(song.infos, attr_name, value)

        return True

    @_mutates
    def update_song_pois(self, file_path: str, cue_pois: list[dict]) -> bool:
        """Replace all cue-type POIs for a song.

        Non-cue POIs (beatgrid, loop, remix, automix) are preserved.
        Max 8 cue points enforced (VDJ limitation).

        Args:
            file_path: Song file path.
            cue_pois: List of dicts with keys: pos (float), name (str|None), num (int|None).

        Returns:
            True if song found and updated, False otherwise.
        """
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(file_path)
        if song_elem is None:
            return False

        # Remove existing cue-type Poi elements from XML
        for poi_elem in list(song_elem.findall("Poi")):
            if poi_elem.get("Type") == "cue":
                song_elem.remove(poi_elem)

        # Add new cue Poi elements (max 8)
        for cue in cue_pois[:8]:
            poi_elem = etree.SubElement(song_elem, "Poi")
            poi_elem.set("Type", "cue")
            poi_elem.set("Pos", f"{cue['pos']:.6g}")
            if cue.get("name"):
                poi_elem.set("Name", cue["name"])
            if cue.get("num") is not None:
                poi_elem.set("Num", str(cue["num"]))

        # Update in-memory model
        if file_path in self._songs:
            song = self._songs[file_path]
            non_cue_pois = [p for p in song.pois if p.type != PoiType.CUE]
            new_cue_pois = [
                Poi(Type=PoiType.CUE, Pos=c["pos"], Name=c.get("name"), Num=c.get("num"))
                for c in cue_pois[:8]
            ]
            song.pois = non_cue_pois + new_cue_pois

        return True

    def raw_attributes(self, file_path: str, child: str) -> dict[str, str]:
        """The XML attributes of a song's ``child`` element (e.g. ``Infos``),
        including those the models do not carry; empty when there is none."""
        song_elem = self._filepath_to_elem.get(file_path)
        elem = song_elem.find(child) if song_elem is not None else None
        return {str(k): str(v) for k, v in elem.attrib.items()} if elem is not None else {}

    @_mutates
    def remap_path(self, old_path: str, new_path: str) -> bool:
        """Remap a file path in the database."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(old_path)
        if song_elem is None:
            return False

        song_elem.set("FilePath", new_path)

        # Update element index
        del self._filepath_to_elem[old_path]
        self._filepath_to_elem[new_path] = song_elem

        # Update in-memory model
        if old_path in self._songs:
            song = self._songs.pop(old_path)
            song.file_path = new_path
            self._songs[new_path] = song

        return True

    @_mutates
    def remove_song(self, file_path: str) -> bool:
        """Remove a song from the database."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = self._filepath_to_elem.get(file_path)
        if song_elem is None:
            return False

        parent = song_elem.getparent()
        if parent is not None:
            parent.remove(song_elem)
            self._songs.pop(file_path, None)
            self._filepath_to_elem.pop(file_path, None)
            return True
        return False

    @_mutates
    def add_song(self, file_path: str, file_size: int | None = None) -> etree._Element:
        """Add a new song to the database."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")

        song_elem = etree.SubElement(self._root, "Song")  # type: ignore[arg-type]
        song_elem.set("FilePath", file_path)
        if file_size is not None:
            song_elem.set("FileSize", str(file_size))

        # Add to in-memory model and element index
        song = Song(FilePath=file_path, FileSize=file_size)
        self._songs[file_path] = song
        self._filepath_to_elem[file_path] = song_elem

        return song_elem

    def save(
        self,
        output_path: Path | None = None,
        write: "Callable[[SaveSnapshot], None] | None" = None,
    ) -> None:
        """Save the database to file (``db_path`` unless ``output_path`` is given).

        Refuses to write ``db_path`` while VirtualDJ is running. The work is
        ``snapshot`` + ``write_snapshot`` + ``mark_saved``. ``write`` replaces
        the middle step (it must call ``write_snapshot`` and return when the
        file is written); the GUI uses it to write in a worker thread.
        """
        snapshot = self.snapshot(output_path)
        (write or write_snapshot)(snapshot)
        self.mark_saved(snapshot)

    def snapshot(self, output_path: Path | None = None) -> "SaveSnapshot":
        """Serialise the current state (the only step that reads the tree)."""
        if not self.is_loaded:
            raise RuntimeError("Database not loaded")
        xml: bytes = etree.tostring(  # type: ignore[assignment]
            self._tree,  # type: ignore[arg-type]
            encoding="UTF-8",
            xml_declaration=True,
            pretty_print=False,
        )
        return SaveSnapshot(
            xml=xml,
            songs=len(self._root.findall("Song")),  # type: ignore[union-attr]
            path=output_path or self.db_path,
            generation=self._generation if output_path is None else None,
        )

    def mark_saved(self, snapshot: "SaveSnapshot") -> None:
        """Record that ``snapshot`` is on disk; edits made since stay dirty."""
        if snapshot.generation is not None:
            self._saved_generation = max(self._saved_generation, snapshot.generation)

    @_mutates
    def merge_from(self, other: "VDJDatabase", prefer_other: bool = True) -> dict:
        """Merge songs from another database into this one.

        Args:
            other: Another VDJDatabase to merge from
            prefer_other: If True, prefer metadata from other database on conflicts

        Returns:
            Dict with merge statistics
        """
        if not self.is_loaded or not other.is_loaded:
            raise RuntimeError("Both databases must be loaded")

        stats = {"added": 0, "updated": 0, "skipped": 0}

        for file_path, other_song in other.songs.items():
            if file_path in self._songs:
                if prefer_other:
                    # Update existing song with richer metadata from other
                    existing = self._songs[file_path]
                    updated = False

                    # Update tags if other has more info
                    if other_song.tags:
                        if not existing.tags or (other_song.energy and not existing.energy):
                            self.update_song_tags(
                                file_path,
                                Grouping=other_song.tags.grouping,
                                Comment=other_song.tags.comment,
                            )
                            updated = True

                    # Update scan if other has BPM/key
                    if other_song.scan and other_song.scan.bpm:
                        if not existing.scan or not existing.scan.bpm:
                            self.update_song_scan(
                                file_path,
                                Bpm=other_song.scan.bpm,
                                Key=other_song.scan.key,
                            )
                            updated = True

                    if updated:
                        stats["updated"] += 1
                    else:
                        stats["skipped"] += 1
                else:
                    stats["skipped"] += 1
            else:
                # Add new song (copy XML element via index)
                song_elem = other._filepath_to_elem.get(file_path)
                if song_elem is not None:
                    new_elem = etree.fromstring(etree.tostring(song_elem))
                    self._root.append(new_elem)  # type: ignore[union-attr]
                    self._songs[file_path] = other_song
                    self._filepath_to_elem[file_path] = new_elem
                    stats["added"] += 1

        return stats


@dataclasses.dataclass(frozen=True)
class SaveSnapshot:
    """A serialised database, independent of the live tree (safe to write
    from another thread)."""

    xml: bytes
    songs: int
    path: Path
    generation: int | None  # None for exports, which don't make db_path clean


# One write at a time: the GUI's background save and a foreground save
# share the temp file, and must land in the order they were started.
_WRITE_LOCK = threading.Lock()


def write_snapshot(snapshot: SaveSnapshot) -> None:
    """Write a snapshot in VirtualDJ's own format, atomically.

    VDJ database format (verified from actual VDJ-created files):
    - Double quotes in XML declaration
    - UTF-8 encoding (uppercase)
    - CRLF line endings
    - Space before /> in self-closing tags
    - Apostrophes as &apos; entities in attribute values
    - Trailing CRLF after root element
    """
    with _WRITE_LOCK:
        _write_snapshot(snapshot)


def _write_snapshot(snapshot: SaveSnapshot) -> None:
    if snapshot.generation is not None:
        # Every writer of database.xml (CLI and GUI) passes through here.
        require_virtualdj_closed()

    # lxml produces single quotes and no space before />, so we post-process
    xml_str = snapshot.xml.decode("utf-8")

    # Fix XML declaration: single quotes → double quotes
    xml_str = xml_str.replace(
        "<?xml version='1.0' encoding='UTF-8'?>",
        '<?xml version="1.0" encoding="UTF-8"?>',
    )

    # Restore &apos; entities in attribute values.
    # lxml unescapes &apos; on parse and outputs raw ' (valid XML but
    # differs from VDJ's format). [^"<>] prevents matching across tags.
    def _escape_apos_in_attrs(match: re.Match) -> str:
        return match.group(0).replace("'", "&apos;")

    xml_str = re.sub(r'"[^"<>]*\'[^"<>]*"', _escape_apos_in_attrs, xml_str)

    # Restore entities in text content (between > and <).
    # lxml unescapes &quot; and &apos; in text content.
    def _fix_text_content(match: re.Match) -> str:
        text = match.group(1)
        if not text.strip():
            return match.group(0)
        text = text.replace("'", "&apos;")
        text = text.replace('"', "&quot;")
        return ">" + text + "<"

    xml_str = re.sub(r">([^<]+)<", _fix_text_content, xml_str)

    # Add space before /> in self-closing tags (VDJ format).
    # Target "/> (end of attribute value + tag close) which is safe because
    # lxml escapes internal " as &quot; — unescaped " always ends a value.
    xml_str = xml_str.replace('"/>', '" />')

    # Convert LF to CRLF
    xml_str = xml_str.replace("\r\n", "\n").replace("\n", "\r\n")

    # Ensure trailing CRLF
    if not xml_str.endswith("\r\n"):
        xml_str += "\r\n"

    # Atomic write: write to temp file, then rename.
    # os.replace() is atomic on POSIX when src/dst are on the same
    # filesystem, so the database is never left partially written.
    data = xml_str.encode("utf-8")
    _verify_output(data, snapshot.songs)
    tmp_path = snapshot.path.with_suffix(".xml.tmp")
    try:
        tmp_path.write_bytes(data)
        os.replace(str(tmp_path), str(snapshot.path))
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _verify_output(data: bytes, expected: int) -> None:
    """Refuse to replace the database with output that does not parse
    back to the same number of songs (the old file is left untouched)."""
    try:
        written = len(etree.fromstring(data).findall("Song"))
    except etree.XMLSyntaxError as e:
        raise RuntimeError(f"Refusing to save: output is not valid XML ({e})") from e
    if written != expected:
        raise RuntimeError(f"Refusing to save: {written} songs in output, expected {expected}")


class VirtualDJRunningError(RuntimeError):
    """Refused to write database.xml while VirtualDJ is open."""

    def __init__(self) -> None:
        super().__init__(
            "VirtualDJ is running: close it first (it overwrites database.xml on quit)"
        )


def virtualdj_running() -> bool:
    """True when VirtualDJ is open (it rewrites database.xml on quit, which
    would discard our changes). macOS/Linux via pgrep; False if unavailable."""
    import subprocess

    try:
        return (
            subprocess.run(
                ["pgrep", "-x", "VirtualDJ"], capture_output=True, check=False, timeout=5
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def require_virtualdj_closed() -> None:
    """Raise :class:`VirtualDJRunningError` while VirtualDJ is open."""
    if virtualdj_running():
        raise VirtualDJRunningError()


def prepare_write(db_path: Path, label: str) -> None:
    """Start of every database.xml write: refuse while VirtualDJ is open
    (it overwrites the file on quit), then back the database up."""
    from .backup import BackupManager

    require_virtualdj_closed()
    BackupManager().create_backup(db_path, label=label)
