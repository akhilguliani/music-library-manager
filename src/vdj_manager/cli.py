"""Command-line interface for VDJ Manager."""

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

import click
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from .config import LOCAL_VDJ_DB, MYNVME_VDJ_DB, VDJ_LEVEL, config
from .core.backup import BackupManager
from .core.database import VDJDatabase
from .files.duplicates import DuplicateDetector
from .files.path_remapper import PathRemapper
from .files.scanner import DirectoryScanner
from .files.validator import FileValidator

console = Console()


def get_database(db_path: Path | None = None) -> VDJDatabase:
    """Load the VDJ database."""
    path = db_path or config.primary_db
    db = VDJDatabase(path)
    db.load()
    return db


def format_size(size_bytes: int | float) -> str:
    """Format byte size as human-readable string."""
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"


@click.group()
@click.version_option(version="0.1.0")
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    envvar="VDJ_VERBOSE",
    help="Enable debug logging to console and log file.",
)
def cli(verbose: bool):
    """VirtualDJ Library Manager - organize, analyze, and normalize your DJ music library."""
    from .config import setup_logging

    setup_logging(verbose=verbose)


# ============================================================================
# Database Commands
# ============================================================================


@cli.group()
def db():
    """Database operations."""
    pass


@db.command("status")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option("--mynvme", "db_choice", flag_value="mynvme", help="Use MyNVMe database")
@click.option("--both", "db_choice", flag_value="both", default=True, help="Show both databases")
@click.option("--check-files", is_flag=True, help="Check if files exist (slower)")
def db_status(db_choice: str, check_files: bool):
    """Show library statistics."""
    databases = []

    if db_choice in ("local", "both"):
        if LOCAL_VDJ_DB.exists():
            databases.append(("Local", LOCAL_VDJ_DB))
        else:
            console.print(f"[yellow]Local database not found: {LOCAL_VDJ_DB}[/yellow]")

    if db_choice in ("mynvme", "both"):
        if MYNVME_VDJ_DB.exists():
            databases.append(("MyNVMe", MYNVME_VDJ_DB))
        else:
            console.print(f"[yellow]MyNVMe database not found: {MYNVME_VDJ_DB}[/yellow]")

    if not databases:
        console.print("[red]No databases found![/red]")
        return

    for name, path in databases:
        console.print(f"\n[bold cyan]Database: {name}[/bold cyan]")
        console.print(f"Path: {path}")
        console.print(f"Size: {format_size(path.stat().st_size)}")

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            transient=True,
        ) as progress:
            progress.add_task("Loading database...", total=None)
            db = VDJDatabase(path)
            db.load()

            progress.add_task("Calculating statistics...", total=None)
            stats = db.get_stats(check_existence=check_files)

        table = Table(show_header=True, header_style="bold")
        table.add_column("Metric", style="cyan")
        table.add_column("Count", justify="right")

        table.add_row("Total entries", str(stats.total_songs))
        table.add_row("", "")
        table.add_row("[bold]By Location[/bold]", "")
        table.add_row("  Local Mac files", str(stats.local_files))
        table.add_row("    └─ /Users/", str(stats.mac_home_paths))
        table.add_row("    └─ /Volumes/MyNVMe", str(stats.mynvme_paths))
        table.add_row("  Windows paths", str(stats.windows_paths))
        table.add_row("    └─ C:/", str(stats.windows_c_paths))
        table.add_row("    └─ D:/", str(stats.windows_d_paths))
        table.add_row("    └─ E:/", str(stats.windows_e_paths))
        table.add_row("  Netsearch (streaming)", str(stats.netsearch))
        table.add_row("", "")
        table.add_row("[bold]By Type[/bold]", "")
        table.add_row("  Audio files", str(stats.audio_files))
        table.add_row("  Non-audio files", str(stats.non_audio_files))
        table.add_row("", "")
        table.add_row("[bold]Metadata[/bold]", "")
        table.add_row("  With energy tags", str(stats.with_energy))
        table.add_row("  With cue points", str(stats.with_cue_points))

        if check_files:
            table.add_row("", "")
            table.add_row("[bold]File Status[/bold]", "")
            table.add_row("  Missing files", str(stats.missing_files))

        console.print(table)


@db.command("prune-backups")
@click.option("--apply", "apply_", is_flag=True, help="Delete the listed backups")
def db_prune_backups(apply_: bool):
    """Delete old database backups (preview by default).

    Per database, keeps the newest backups, the newest of each day for the
    last weeks and the newest of each month before that
    (config.BACKUP_RETENTION). Folder backups are not touched.
    """
    backup_mgr = BackupManager()
    remove = backup_mgr.plan_prune()
    kept = len(backup_mgr.list_backups()) - len(remove)
    if not remove:
        console.print(f"Nothing to prune ({kept} backups kept)")
        return
    size = sum(p.stat().st_size for p in remove)
    for path in remove:
        console.print(f"  [dim]{path.name}[/dim]")
    if not apply_:
        console.print(
            f"Would delete {len(remove)} backups ({format_size(size)}), keep {kept}"
            " - run with --apply to delete"
        )
        return
    backup_mgr.prune()
    console.print(
        f"[green]✓[/green] Deleted {len(remove)} backups ({format_size(size)}), kept {kept}"
    )


@db.command("backup")
@click.option("--local", "db_choice", flag_value="local", help="Backup local database")
@click.option("--mynvme", "db_choice", flag_value="mynvme", help="Backup MyNVMe database")
@click.option("--both", "db_choice", flag_value="both", default=True, help="Backup both databases")
@click.option("--label", "-l", help="Optional label for the backup")
def db_backup(db_choice: str, label: str | None):
    """Create a backup of the database."""
    backup_mgr = BackupManager()

    databases = []
    if db_choice in ("local", "both") and LOCAL_VDJ_DB.exists():
        databases.append(("Local", LOCAL_VDJ_DB))
    if db_choice in ("mynvme", "both") and MYNVME_VDJ_DB.exists():
        databases.append(("MyNVMe", MYNVME_VDJ_DB))

    if not databases:
        console.print("[red]No databases found to backup![/red]")
        return

    for name, path in databases:
        backup_path = backup_mgr.create_backup(path, label=label)
        console.print(f"[green]✓[/green] Backed up {name} database to:")
        console.print(f"  {backup_path}")

    # Show backup stats
    total_backups = len(backup_mgr.list_backups())
    total_size = backup_mgr.total_backup_size
    console.print(f"\n[dim]Total backups: {total_backups} ({format_size(total_size)})[/dim]")


@db.command("validate")
@click.option("--local", "db_choice", flag_value="local", help="Validate local database")
@click.option("--mynvme", "db_choice", flag_value="mynvme", help="Validate MyNVMe database")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
def db_validate(db_choice: str, verbose: bool):
    """Check file existence and validate entries."""
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    console.print(f"[cyan]Validating database: {path}[/cyan]\n")

    db = get_database(path)
    validator = FileValidator()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Validating files...", total=len(db.songs))

        report = validator.generate_report(list(db.songs.values()))
        progress.update(task, completed=len(db.songs))

    # Summary table
    table = Table(title="Validation Report", show_header=True)
    table.add_column("Category", style="cyan")
    table.add_column("Count", justify="right")
    table.add_column("Status", justify="center")

    table.add_row("Total entries", str(report["total"]), "")
    table.add_row("Audio files (valid)", str(report["audio_valid"]), "[green]✓[/green]")
    table.add_row(
        "Audio files (missing)",
        str(report["audio_missing"]),
        "[red]✗[/red]" if report["audio_missing"] > 0 else "[green]✓[/green]",
    )
    if report["audio_offline"]:
        table.add_row(
            f"Audio files (drive not connected: {', '.join(report['offline_volumes'])})",
            str(report["audio_offline"]),
            "[yellow]![/yellow]",
        )
    table.add_row(
        "Non-audio entries",
        str(report["non_audio"]),
        "[yellow]![/yellow]" if report["non_audio"] > 0 else "[green]✓[/green]",
    )
    table.add_row(
        "Windows paths",
        str(report["windows_paths"]),
        "[yellow]![/yellow]" if report["windows_paths"] > 0 else "[green]✓[/green]",
    )
    table.add_row("Netsearch entries", str(report["netsearch"]), "[dim]-[/dim]")

    console.print(table)

    # Extensions breakdown
    if verbose and report["extensions"]:
        console.print("\n[bold]Extensions:[/bold]")
        ext_table = Table(show_header=False)
        ext_table.add_column("Extension")
        ext_table.add_column("Count", justify="right")
        for ext, count in list(report["extensions"].items())[:15]:
            ext_table.add_row(ext, str(count))
        console.print(ext_table)

    # Windows drives breakdown
    if report["windows_drives"]:
        console.print("\n[bold]Windows Drives:[/bold]")
        for drive, count in report["windows_drives"].items():
            console.print(f"  {drive}:/ - {count} entries")

    # Show missing files
    if verbose and report["missing_files"]:
        console.print(f"\n[bold red]Missing files ({len(report['missing_files'])}):[/bold red]")
        for path in report["missing_files"][:20]:
            console.print(f"  [dim]{path}[/dim]")
        if len(report["missing_files"]) > 20:
            console.print(f"  [dim]... and {len(report['missing_files']) - 20} more[/dim]")

    # Show non-audio files
    if verbose and report["non_audio_files"]:
        console.print(
            f"\n[bold yellow]Non-audio files ({len(report['non_audio_files'])}):[/bold yellow]"
        )
        for path in report["non_audio_files"][:20]:
            console.print(f"  [dim]{path}[/dim]")
        if len(report["non_audio_files"]) > 20:
            console.print(f"  [dim]... and {len(report['non_audio_files']) - 20} more[/dim]")


@db.command("clean")
@click.option("--non-audio", is_flag=True, help="Remove non-audio entries (zip, mp4, etc.)")
@click.option("--missing", is_flag=True, help="Remove entries with missing files")
@click.option("--dry-run", is_flag=True, help="Show what would be removed without removing")
@click.option("--local", "db_choice", flag_value="local", help="Clean local database")
@click.option("--mynvme", "db_choice", flag_value="mynvme", help="Clean MyNVMe database")
def db_clean(non_audio: bool, missing: bool, dry_run: bool, db_choice: str):
    """Remove invalid entries from the database."""
    if not non_audio and not missing:
        console.print("[yellow]Specify --non-audio and/or --missing to clean[/yellow]")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    # Create backup first
    if not dry_run:
        backup_mgr = BackupManager()
        backup_path = backup_mgr.create_backup(path, label="pre_clean")
        console.print(f"[green]✓[/green] Created backup: {backup_path}")

    db = get_database(path)
    validator = FileValidator()
    to_remove = []

    if non_audio:
        non_audio_songs = validator.find_non_audio_entries(db.iter_songs())
        to_remove.extend(non_audio_songs)
        console.print(f"Found {len(non_audio_songs)} non-audio entries")

    if missing:
        missing_songs, offline = validator.split_missing(db.iter_songs())
        if offline:
            console.print(f"[yellow]{validator.offline_note(len(offline))}[/yellow]")
        # Avoid duplicates
        existing_paths = {s.file_path for s in to_remove}
        for song in missing_songs:
            if song.file_path not in existing_paths:
                to_remove.append(song)
        console.print(f"Found {len(missing_songs)} entries with missing files")

    if not to_remove:
        console.print("[green]Nothing to clean![/green]")
        return

    console.print(f"\n[bold]Will remove {len(to_remove)} entries[/bold]")

    if dry_run:
        console.print("\n[yellow]Dry run - no changes made[/yellow]")
        for song in to_remove[:20]:
            console.print(f"  [dim]{song.file_path}[/dim]")
        if len(to_remove) > 20:
            console.print(f"  [dim]... and {len(to_remove) - 20} more[/dim]")
        return

    # Confirm
    if not click.confirm(f"Remove {len(to_remove)} entries?"):
        console.print("[yellow]Cancelled[/yellow]")
        return

    # Remove entries
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Removing entries...", total=len(to_remove))

        removed = 0
        for song in to_remove:
            if db.remove_song(song.file_path):
                removed += 1
            progress.advance(task)

    db.save()
    console.print(f"[green]✓[/green] Removed {removed} entries")


# ============================================================================
# Files Commands
# ============================================================================


@cli.group()
def files():
    """File management operations."""
    pass


@files.command("scan")
@click.argument("directory", type=click.Path(exists=True, file_okay=False))
@click.option("--recursive/--no-recursive", default=True, help="Scan subdirectories")
def files_scan(directory: str, recursive: bool):
    """Preview new files in a directory."""
    dir_path = Path(directory)
    scanner = DirectoryScanner()

    console.print(f"[cyan]Scanning: {dir_path}[/cyan]")

    counts = scanner.count_files(dir_path, recursive=recursive)

    console.print(f"\nFound [bold]{counts['total']}[/bold] audio files")

    if counts["by_extension"]:
        table = Table(title="By Extension", show_header=True)
        table.add_column("Extension")
        table.add_column("Count", justify="right")

        for ext, count in counts["by_extension"].items():
            table.add_row(ext, str(count))

        console.print(table)


@files.command("import")
@click.argument("directory", type=click.Path(exists=True, file_okay=False))
@click.option("--recursive/--no-recursive", default=True, help="Scan subdirectories")
@click.option("--dry-run", is_flag=True, help="Show what would be imported")
@click.option("--local", "db_choice", flag_value="local", help="Import to local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Import to MyNVMe database"
)
def files_import(directory: str, recursive: bool, dry_run: bool, db_choice: str):
    """Add new files to the database."""
    dir_path = Path(directory)
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    scanner = DirectoryScanner()

    existing_paths = set(db.songs.keys())
    new_files = scanner.find_new_files(dir_path, existing_paths, recursive=recursive)

    if not new_files:
        console.print("[green]No new files to import[/green]")
        return

    console.print(f"Found [bold]{len(new_files)}[/bold] new files to import")

    if dry_run:
        console.print("\n[yellow]Dry run - no changes made[/yellow]")
        for f in new_files[:20]:
            console.print(f"  [dim]{f['file_path']}[/dim]")
        if len(new_files) > 20:
            console.print(f"  [dim]... and {len(new_files) - 20} more[/dim]")
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_import")

    # Import files
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Importing files...", total=len(new_files))

        for file_info in new_files:
            db.add_song(file_info["file_path"], file_info["file_size"])
            progress.advance(task)

    db.save()
    console.print(f"[green]✓[/green] Imported {len(new_files)} files")


@files.command("remove")
@click.option("--missing", is_flag=True, help="Remove entries with missing files")
@click.option("--dry-run", is_flag=True, help="Show what would be removed")
@click.option("--local", "db_choice", flag_value="local", help="Remove from local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Remove from MyNVMe database"
)
def files_remove(missing: bool, dry_run: bool, db_choice: str):
    """Remove entries from the database."""
    if not missing:
        console.print("[yellow]Specify --missing to remove entries[/yellow]")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    validator = FileValidator()

    to_remove, offline = validator.split_missing(db.iter_songs())
    if offline:
        console.print(f"[yellow]{validator.offline_note(len(offline))}[/yellow]")

    if not to_remove:
        console.print("[green]No entries to remove[/green]")
        return

    console.print(f"Found [bold]{len(to_remove)}[/bold] entries with missing files")

    if dry_run:
        console.print("\n[yellow]Dry run - no changes made[/yellow]")
        for song in to_remove[:20]:
            console.print(f"  [dim]{song.file_path}[/dim]")
        if len(to_remove) > 20:
            console.print(f"  [dim]... and {len(to_remove) - 20} more[/dim]")
        return

    if not click.confirm(f"Remove {len(to_remove)} entries?"):
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_remove")

    # Remove entries
    removed = 0
    for song in to_remove:
        if db.remove_song(song.file_path):
            removed += 1

    db.save()
    console.print(f"[green]✓[/green] Removed {removed} entries")


@files.command("remap")
@click.argument("windows_prefix", required=False)
@click.argument("mac_prefix", required=False)
@click.option("--detect", is_flag=True, help="Detect Windows paths and show mappings")
@click.option("--interactive", is_flag=True, help="Interactive mapping mode")
@click.option("--apply", is_flag=True, help="Apply path remappings")
@click.option("--dry-run", is_flag=True, help="Show what would be remapped")
@click.option("--local", "db_choice", flag_value="local", help="Remap in local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Remap in MyNVMe database"
)
def files_remap(
    windows_prefix: str | None,
    mac_prefix: str | None,
    detect: bool,
    interactive: bool,
    apply: bool,
    dry_run: bool,
    db_choice: str,
):
    """Remap Windows paths to macOS paths."""
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    remapper = PathRemapper()

    if detect:
        analysis = remapper.detect_mappable_paths(db.iter_songs())

        console.print("\n[bold]Windows Path Analysis[/bold]")
        console.print(f"Total Windows paths: {analysis['total_windows_paths']}")
        console.print(f"Mappable: {analysis['mappable']}")
        console.print(f"Unmappable: {analysis['unmappable']}")

        table = Table(title="Detected Prefixes", show_header=True)
        table.add_column("Windows Prefix")
        table.add_column("Count", justify="right")
        table.add_column("Has Mapping")
        table.add_column("Sample Exists")

        for prefix, info in sorted(analysis["by_prefix"].items()):
            has_mapping = "[green]Yes[/green]" if info["has_mapping"] else "[red]No[/red]"
            exists = "[green]Yes[/green]" if info["sample_exists"] else "[red]No[/red]"
            table.add_row(prefix, str(info["count"]), has_mapping, exists)

        console.print(table)
        return

    if interactive:
        # Interactive mapping mode
        prefixes = remapper.detect_windows_prefixes(db.iter_songs())

        for prefix, examples in sorted(prefixes.items()):
            console.print(f"\n[cyan]Prefix: {prefix}[/cyan] ({len(examples)} files)")
            console.print(f"Example: {examples[0]}")

            suggested = remapper.suggest_mapping(examples[0])
            console.print(f"Suggested: {suggested}")

            mac_path = click.prompt("macOS path (or 'skip')", default=suggested)

            if mac_path.lower() != "skip":
                remapper.add_mapping(prefix, mac_path)
                console.print(f"[green]✓[/green] Added mapping: {prefix} -> {mac_path}")

        apply = click.confirm("Apply these mappings?")

    if windows_prefix and mac_prefix:
        remapper.add_mapping(windows_prefix, mac_prefix)
        console.print(f"[green]✓[/green] Added mapping: {windows_prefix} -> {mac_prefix}")
        apply = not dry_run

    if apply:
        if not dry_run:
            backup_mgr = BackupManager()
            backup_mgr.create_backup(path, label="pre_remap")

        from .analysis.labels import LabelStore
        from .analysis.tag_history import TagHistory

        tag_history = TagHistory()  # tool-owned tags follow renamed paths
        labels = LabelStore()  # and so do the user's labels
        remapped = 0
        failed = 0

        # Convert to list first to avoid modifying dict during iteration
        songs_list = list(db.songs.values())
        for old_path, new_path, exists in remapper.remap_songs(iter(songs_list)):  # type: ignore[assignment]
            if dry_run:
                status = "[green]exists[/green]" if exists else "[red]missing[/red]"
                console.print(f"  {old_path}")
                console.print(f"    -> {new_path} ({status})")
            else:
                if db.remap_path(old_path, new_path):
                    remapped += 1
                    tag_history.remap_path(old_path, new_path)
                    labels.remap_path(old_path, new_path)
                else:
                    failed += 1

            if remapped + failed >= 10 and dry_run:
                remaining = len(songs_list) - 10
                if remaining > 0:
                    console.print(f"  ... and {remaining} more")
                break

        if not dry_run:
            db.save()
            console.print(f"[green]✓[/green] Remapped {remapped} paths ({failed} failed)")


@files.command("replaced")
@click.option("--apply", "apply_changes", is_flag=True, help="Write (default: preview)")
@click.option("--show", default=15, show_default=True, help="Pairs to list in the preview")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def files_replaced(apply_changes: bool, show: int, db_choice: str):
    """Move a track's data to the file that replaced it (e.g. mp3 -> flac).

    When a file is swapped for another format, VirtualDJ adds the new file
    as a new track and the old entry keeps the hashtags, energy and play
    history. This pairs each entry whose file is gone with the one entry in
    the same folder that has the same name (track number and extension
    aside) and the same length, moves the data over, renames the track in
    the tag history and the labels, and removes the old entry. Entries on a
    drive that is not connected are never treated as gone. Previews by
    default; --apply refuses while VirtualDJ runs and backs up first.
    """
    from collections import Counter
    from pathlib import PureWindowsPath

    from .analysis.labels import LabelStore
    from .analysis.tag_history import TagHistory
    from .analysis.track_filter import TrackResolver
    from .files.replaced import carry_over, find_replacements
    from .files.validator import FileValidator

    db = _open_db(db_choice)
    if db is None:
        return
    resolver, validator = TrackResolver(), FileValidator()
    songs = [
        s
        for s in db.songs.values()
        if not validator.is_offline(resolver.candidate_path(s.file_path))
    ]
    if validator.offline_volumes:
        console.print(f"[yellow]Not connected, left out: {validator.offline_volumes}[/yellow]")
    pairs, unresolved = find_replacements(songs, resolver.local_path)
    console.print(f"Replaced files: {len(pairs)} (unclear, left alone: {len(unresolved)})")
    for pair in pairs[:show]:
        console.print(f"  {pair.old.file_path}\n    -> {PureWindowsPath(pair.new.file_path).name}")
    for song in unresolved[:show]:
        console.print(f"  [yellow]unclear: {song.file_path}[/yellow]")
    if not apply_changes:
        console.print("[yellow]Preview only - run with --apply to write[/yellow]")
        return
    if not pairs:
        return
    _prepare_write_or_exit(db, "pre_replaced")
    history, labels = TagHistory(), LabelStore()
    moved: Counter[str] = Counter()
    for pair in pairs:
        moved.update(carry_over(db, pair))
        history.remap_path(pair.old.file_path, pair.new.file_path)
        labels.remap_path(pair.old.file_path, pair.new.file_path)
        db.remove_song(pair.old.file_path)
    db.save()
    carried = ", ".join(f"{name} {count}" for name, count in moved.most_common())
    console.print(f"[green]✓[/green] Updated {len(pairs)} tracks (carried over: {carried})")


@files.command("duplicates")
@click.option("--by-hash", is_flag=True, help="Find exact duplicates by file hash (slow)")
@click.option("--local", "db_choice", flag_value="local", help="Check local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Check MyNVMe database"
)
def files_duplicates(by_hash: bool, db_choice: str):
    """Find duplicate entries."""
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    detector = DuplicateDetector()

    console.print("[cyan]Searching for duplicates...[/cyan]")

    songs_list = list(db.songs.values())
    results = detector.find_all_duplicates(songs_list, include_hash=by_hash)

    console.print("\n[bold]Duplicate Analysis[/bold]")
    console.print(f"By artist+title: {results['summary']['metadata_groups']} groups")
    console.print(f"By filename: {results['summary']['filename_groups']} groups")

    if by_hash:
        console.print(f"Exact duplicates: {results['summary']['exact_duplicates']} files")

    # Show metadata duplicates
    if results["by_metadata"]:
        console.print("\n[bold]By Artist + Title:[/bold]")
        for key, songs in list(results["by_metadata"].items())[:10]:
            artist, title = key.split("|")
            console.print(f"  {artist} - {title}")
            for song in songs:
                console.print(f"    [dim]{song.file_path}[/dim]")


# ============================================================================
# Analysis Commands
# ============================================================================


@cli.group()
def analyze():
    """Audio analysis operations."""
    pass


def _open_db(db_choice: str) -> VDJDatabase | None:
    """Load the chosen database, or print an error and return None."""
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return None
    return get_database(path)


def _choose_and_report(db: VDJDatabase, sample: int | None, seed: int, limit: int | None):
    """Shared track selection for analyze commands; prints the skip summary."""
    from .analysis.track_filter import choose_tracks, narrow_tracks

    candidates, skipped = choose_tracks(db.songs.values())
    console.print(f"Eligible: [bold]{len(candidates)}[/bold] tracks")
    for reason, count in skipped.most_common():
        console.print(f"  [dim]skipped {count:>5}  {reason}[/dim]")
    return narrow_tracks(candidates, sample, seed, limit), skipped


def _progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    )


@analyze.command("features")
@click.option("--sample", type=int, help="Analyze N tracks spread across top-level folders")
@click.option("--seed", type=int, default=0, show_default=True, help="Random seed for --sample")
@click.option("--limit", type=int, help="Analyze at most N tracks (in database order)")
@click.option("--models/--no-models", default=True, help="Also run the Essentia model suite")
@click.option("--force", is_flag=True, help="Recompute even if cached")
@click.option(
    "--workers",
    type=int,
    default=None,
    help="Parallel worker processes (default: 4; TensorFlow already uses all cores)",
)
@click.option(
    "--report",
    "report_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-track results (features, models, timing) to this JSON file",
)
@click.option(
    "--cooldown-every",
    type=int,
    default=0,
    show_default=True,
    help="Pause after every N tracks so the machine and drive can cool (0 = off)",
)
@click.option(
    "--cooldown-seconds",
    type=float,
    default=180.0,
    show_default=True,
    help="Length of each cool-down pause",
)
@click.option(
    "--thermal-guard/--no-thermal-guard",
    default=True,
    help="Pause while macOS reports thermal pressure (pmset -g therm)",
)
@click.option("--dry-run", is_flag=True, help="Show what would be analyzed")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_features(
    sample: int | None,
    seed: int,
    limit: int | None,
    models: bool,
    force: bool,
    workers: int | None,
    report_path: Path | None,
    cooldown_every: int,
    cooldown_seconds: float,
    thermal_guard: bool,
    dry_run: bool,
    db_choice: str,
):
    """Compute and cache the shared audio feature vector (features:v2).

    Results go to the analysis cache only; database.xml is never modified.
    Re-running resumes where it left off (cached tracks are skipped).

    For long runs, --cooldown-every/--cooldown-seconds add scheduled pauses,
    the thermal guard waits out macOS thermal pressure, and the run waits
    (instead of failing tracks) if the music volume is unmounted.
    """
    import functools
    import json
    import time
    from collections import Counter

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.batch_runner import RunGuards, run_tracks, tensorflow_workers
    from .analysis.feature_store import analyze_features_single, find_uncached
    from .analysis.run_guards import CooldownScheduler
    from .analysis.track_filter import top_level_folder
    from .files.validator import volume_root

    db = _open_db(db_choice)
    if db is None:
        return
    candidates, skipped = _choose_and_report(db, sample, seed, limit)
    if not candidates:
        console.print("[green]No tracks to analyze[/green]")
        return

    with_models = models
    if models:
        from .analysis.model_suite import ModelSuite

        suite = ModelSuite()
        if suite.is_available:
            # Download once here so worker processes don't race on the files.
            from .analysis.model_downloader import ensure_models

            console.print("[cyan]Checking model files...[/cyan]")
            ensure_models(suite.required_models())
        else:
            with_models = False
            console.print(
                "[yellow]essentia-tensorflow not installed: computing signal features only[/yellow]"
            )

    by_local = {local: song for song, local in candidates}
    todo = list(by_local)
    if not force:
        todo = find_uncached(AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH), todo, with_models)
    cached = len(by_local) - len(todo)
    console.print(
        f"Analyzing [bold]{len(todo)}[/bold] tracks ({cached} already cached, "
        f"models={'on' if with_models else 'off'})"
    )
    if dry_run:
        console.print("[yellow]Dry run - no analysis performed[/yellow]")
        return

    max_workers = workers or tensorflow_workers()
    job = functools.partial(
        analyze_features_single,
        cache_db_path=str(DEFAULT_ANALYSIS_CACHE_PATH),
        with_models=with_models,
        force=force,
    )
    # Mixed In Key's BPM stands in where VirtualDJ has not scanned a track.
    mik_bpm = _mik_bpms([(by_local[local], local) for local in todo])
    results: list[dict] = []
    started = time.perf_counter()

    with _progress() as progress:
        task = progress.add_task("Extracting features...", total=len(todo))

        def log(msg: str) -> None:
            progress.console.print(f"[yellow]{time.strftime('%H:%M:%S')} {msg}[/yellow]")

        def on_result(res: dict) -> None:
            song = by_local[res["file_path"]]
            row = res if report_path else {k: v for k, v in res.items() if k != "entry"}
            row["db_path"] = song.file_path
            row["folder"] = top_level_folder(song.file_path)
            results.append(row)
            progress.advance(task)

        run_tracks(
            job,
            [(local, (local, by_local[local].actual_bpm or mik_bpm.get(local))) for local in todo],
            workers=max_workers,
            on_result=on_result,
            log=log,
            guards=RunGuards(
                volume=volume_root(todo[0]) if todo else None,
                cooldown=CooldownScheduler(cooldown_every, cooldown_seconds, log),
                thermal=thermal_guard,
            ),
        )

    elapsed = time.perf_counter() - started
    counts = Counter(r["status"] for r in results)
    computed = [r for r in results if r["status"] == "ok"]
    console.print(
        f"[green]✓[/green] {counts['ok']} computed, {cached + counts['cached']} cached, "
        f"{counts['error']} failed in {elapsed:.0f}s with {max_workers} workers"
    )
    if computed:
        per_track = sum(sum(r["timing"].values()) for r in computed) / len(computed)
        console.print(
            f"  mean {per_track:.2f}s CPU per computed track, "
            f"{elapsed / len(results):.2f}s wall per track overall"
        )
    for r in results:
        if r["status"] == "error":
            console.print(f"  [red]failed:[/red] {r['db_path']}: {r.get('error')}")

    if report_path:
        report_path.write_text(
            json.dumps(
                {
                    "elapsed_s": elapsed,
                    "workers": max_workers,
                    "skipped": dict(skipped),
                    "results": results,
                },
                indent=1,
            )
        )
        console.print(f"Report written to {report_path}")


@analyze.command("metadata")
@click.option("--sample", type=int, help="Look up N tracks spread across top-level folders")
@click.option("--seed", type=int, default=0, show_default=True, help="Random seed for --sample")
@click.option("--limit", type=int, help="Look up at most N tracks")
@click.option(
    "--sources",
    default="musicbrainz,deezer,reccobeats,acoustid,lastfm,sonovault",
    show_default=True,
    help="Comma-separated sources to use (keyed sources are skipped without a key)",
)
@click.option("--force", is_flag=True, help="Ignore cached identities and source records")
@click.option("--workers", type=int, default=4, show_default=True, help="Concurrent lookups")
@click.option(
    "--report",
    "report_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-track identity and enrichment to this JSON file",
)
@click.option("--dry-run", is_flag=True, help="Show eligible tracks and configured sources only")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_metadata(
    sample: int | None,
    seed: int,
    limit: int | None,
    sources: str,
    force: bool,
    workers: int,
    report_path: Path | None,
    dry_run: bool,
    db_choice: str,
):
    """Resolve track identity and fetch open metadata (metadata:v1 cache).

    Identity: file ISRC/MBID tags, then AcoustID fingerprint, then fuzzy
    text search with a duration check. Enrichment: ReccoBeats audio
    features, MusicBrainz genres/tags, Last.fm tags, Sonovault (opt-in).
    Results go to the analysis cache only; database.xml and audio files are
    never modified. Re-running only fetches missing, failed or stale data.
    """
    import json
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .config import API_KEY_SOURCES
    from .core.models import Song
    from .metadata.resolver import (
        METADATA_ANALYSIS_TYPE,
        MetadataClients,
        fill_reccobeats,
        resolve_and_cache,
    )

    db = _open_db(db_choice)
    if db is None:
        return

    wanted = {s.strip() for s in sources.split(",") if s.strip()}
    clients = MetadataClients.from_config(wanted)
    active = sorted(name for name, client in vars(clients).items() if client is not None)
    console.print(f"Sources: [bold]{', '.join(active) or 'none'}[/bold]")
    for name, (env_var, key_file) in API_KEY_SOURCES.items():
        if name in wanted and name not in active:
            console.print(f"  [dim]{name} skipped: no API key ({env_var} or {key_file})[/dim]")

    candidates, _ = _choose_and_report(db, sample, seed, limit)
    console.print(f"Looking up [bold]{len(candidates)}[/bold] tracks")
    if not candidates:
        return
    if dry_run:
        console.print("[yellow]Dry run - no lookups performed[/yellow]")
        return

    cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
    # ReccoBeats is fetched afterwards in batches of 40 ISRCs.
    skip = frozenset({"reccobeats"}) if clients.reccobeats else frozenset()
    results: list[dict] = []

    def work(song: Song, local: str) -> dict:
        try:
            entry = resolve_and_cache(song, local, cache, clients, force=force, skip=skip)
        except Exception as e:  # one bad track must not stop the run
            logger.warning("metadata lookup failed for %s: %r", local, e, exc_info=True)
            error = f"{type(e).__name__}: {e}"
            entry = {"identity": {"method": "error", "error": error}, "sources": {}}
        return {"db_path": song.file_path, "file_path": local, **entry}

    with _progress() as progress:
        task = progress.add_task("Looking up metadata...", total=len(candidates))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(work, song, local) for song, local in candidates]
            for future in as_completed(futures):
                results.append(future.result())
                progress.advance(task)

    if clients.reccobeats:
        console.print("[cyan]Fetching ReccoBeats audio features (40 per request)...[/cyan]")
        updated = fill_reccobeats(cache, [local for _, local in candidates], clients.reccobeats)
        console.print(f"  ReccoBeats checked for {updated} tracks")

    methods = Counter(r["identity"].get("method", "none") for r in results)
    table = Table(title="Identity")
    table.add_column("Method")
    table.add_column("Tracks", justify="right")
    for method, count in methods.most_common():
        table.add_row(method, str(count))
    console.print(table)

    # Re-read entries (one query) so totals include the batched ReccoBeats data.
    stored = cache.get_batch([r["file_path"] for r in results], METADATA_ANALYSIS_TYPE)
    for r in results:
        if r["file_path"] in stored:
            failed = r["identity"] if r["identity"].get("method") == "error" else None
            r.update(json.loads(stored[r["file_path"]]))
            if failed:  # the cache still holds the older entry; keep the error visible
                r["cached_identity"], r["identity"] = r["identity"], failed
    errors = Counter(
        r["identity"].get("error", "")[:100]
        for r in results
        if r["identity"].get("method") == "error"
    )
    if errors:
        console.print(f"[yellow]{sum(errors.values())} lookups failed (re-run to retry):[/yellow]")
        for reason, count in errors.most_common(5):
            console.print(f"  {count:5d}  {reason}")
    statuses = Counter(
        f"{name}:{rec.get('status')}" for r in results for name, rec in r["sources"].items()
    )
    for key, count in sorted(statuses.items()):
        console.print(f"  {key:24s} {count}")
    if report_path:
        report_path.write_text(json.dumps({"results": results}, indent=1))
        console.print(f"Report written to {report_path}")


def _model_tag_options(what: str, examples: int):
    """Options shared by the label-trained tag commands (elements, style)."""
    options = [
        click.option(
            "--apply", "apply_changes", is_flag=True, help=f"Write {what} to database.xml"
        ),
        click.option("--untagged", is_flag=True, help=f"Only tracks without {what} yet"),
        click.option("--recalibrate", is_flag=True, help="Refit the model"),
        click.option("--sample", type=int, help="Only consider N tracks spread across folders"),
        click.option("--seed", type=int, default=0, show_default=True),
        click.option("--limit", type=int, help="Only consider the first N tracks"),
        click.option(
            "--examples",
            type=int,
            default=examples,
            show_default=True,
            help="Random examples per tag",
        ),
        click.option(
            "--report",
            "report_path",
            type=click.Path(dir_okay=False, path_type=Path),
            help="Write per-track before/after tags and scores to this JSON file",
        ),
        click.option("--local", "db_choice", flag_value="local", help="Use local database"),
        click.option(
            "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
        ),
    ]

    def decorate(f):
        for option in reversed(options):
            f = option(f)
        return f

    return decorate


def _model_tag_scope(db_choice, sample, seed, limit, untagged, has_tag, load_answers, what):
    """``(db, candidates, scope, answers)`` for a label-trained tag command,
    or None when the database can't be opened. ``has_tag(scope)`` -> the
    database paths that already carry the command's tag (for --untagged);
    ``load_answers(LabelStore)`` -> the Labeling answers it trains on."""
    from .analysis.labels import LabelStore
    from .analysis.track_filter import narrow_tracks

    db = _open_db(db_choice)
    if db is None:
        return None
    candidates, _ = _choose_and_report(db, None, 0, None)
    scope = narrow_tracks(candidates, sample, seed, limit)
    if untagged:
        tagged = has_tag(scope)
        scope = [(song, local) for song, local in scope if song.file_path not in tagged]
    answers = load_answers(LabelStore())
    count = sum(len(v) if isinstance(v, dict) else 1 for v in answers.values())
    if count:
        console.print(f"Using {count} {what} labels from the Labeling tab")
    return db, candidates, scope, answers


def _tagged_paths(has_tag):
    """``has_tag(song)`` predicate -> ``_model_tag_scope``'s scope form."""
    return lambda scope: {song.file_path for song, _ in scope if has_tag(song)}


def _sample_tables(rng, groups: dict[str, list], examples: int, columns: dict) -> None:
    """``examples`` random plans per group, one table each; ``columns``
    = name -> (plan -> text)."""
    for title, plans in groups.items() if examples > 0 else ():
        picks = rng.sample(plans, min(examples, len(plans)))
        table = Table(title=f"{title}: {len(picks)} random tracks")
        for name in columns:
            table.add_column(name, max_width=58 if name == "Track" else 28)
        for p in picks:
            table.add_row(*(fn(p) for fn in columns.values()))
        console.print(table)


def _folder(plan) -> str:
    return plan.song.file_path.replace("\\", "/").rsplit("/", 2)[-2]


def _finish_vocab_run(db, db_choice: str, run, history, report_path, apply_changes, what: str):
    """Shared tail of tag-vocabulary commands: JSON report, then preview
    notice or apply (backup, history, User2 write, save)."""
    import json

    from .analysis.vocab_tagging import apply_run

    if report_path:
        report_path.write_text(
            json.dumps(
                [
                    {
                        "db_path": p.song.file_path,
                        "before": p.plan.before,
                        "after": p.plan.after,
                        "tags": p.tags.tags,
                        "scores": p.tags.scores,
                        **({"notes": p.tags.notes} if p.tags.notes else {}),
                    }
                    for p in run.plans
                ],
                indent=1,
            )
        )
        console.print(f"Report written to {report_path}")

    if not apply_changes:
        console.print("[yellow]Preview only - run with --apply to write tags[/yellow]")
        return
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    try:
        run_id = apply_run(db, path, run, history)
    except RuntimeError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e
    console.print(f"[green]✓[/green] Wrote {what} to {len(run.changed)} tracks (run #{run_id})")


@analyze.command("dance-tags")
@click.option("--apply", "apply_changes", is_flag=True, help="Write tags to database.xml")
@click.option(
    "--recalibrate",
    is_flag=True,
    help="Rebuild the library calibration from all cached feature vectors",
)
@click.option(
    "--strictness",
    type=float,
    default=1.0,
    show_default=True,
    help="Above 1 = fewer tags, below 1 = more tags (scales every tag's share)",
)
@click.option("--sample", type=int, help="Only consider N tracks spread across folders")
@click.option("--seed", type=int, default=0, show_default=True)
@click.option("--limit", type=int, help="Only consider the first N tracks")
@click.option("--show", type=int, default=30, show_default=True, help="Preview rows to print")
@click.option(
    "--report",
    "report_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-track before/after tags and scores to this JSON file",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_dance_tags(
    apply_changes: bool,
    recalibrate: bool,
    strictness: float,
    sample: int | None,
    seed: int,
    limit: int | None,
    show: int,
    report_path: Path | None,
    db_choice: str,
):
    """Tag tracks with the dance mood vocabulary (threshold-based).

    Scores come from the features:v2 cache (run `analyze features` first).
    Previews by default; --apply backs up and writes Tags/@User2. Hand tags
    are never removed: the tool only replaces tags its history says it
    wrote, plus the legacy MTG-Jamendo / heuristic mood tags. Every applied
    change is recorded in ~/.vdj_manager/tags.db.
    """
    import random
    from collections import Counter

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.dance_vocab import DANCE
    from .analysis.model_suite import ModelSuite
    from .analysis.mood_backend import MOOD_TOOL_HASHTAGS
    from .analysis.tag_history import TagHistory
    from .analysis.track_filter import narrow_tracks
    from .analysis.vocab_tagging import prepare_run

    db = _open_db(db_choice)
    if db is None:
        return
    # Calibration (when needed) uses every eligible track; --sample/--limit
    # only narrow which tracks are previewed or written.
    candidates, _ = _choose_and_report(db, None, 0, None)
    scope = narrow_tracks(candidates, sample, seed, limit)
    history = TagHistory()
    run = prepare_run(
        candidates,
        scope,
        DANCE,
        history,
        AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),
        ModelSuite().required_models(),
        strictness=strictness,
        recalibrate=recalibrate,
        legacy=MOOD_TOOL_HASHTAGS,
    )
    if run.newly_calibrated:
        console.print(
            f"[cyan]Calibrated on {run.calibration.n_tracks} tracks "
            f"(calibration #{run.calibration_id})[/cyan]"
        )
    if run.calibration.n_tracks < 0.8 * len(candidates):
        console.print(
            f"[yellow]Calibration covers {run.calibration.n_tracks} of {len(candidates)} tracks; "
            "after the full features run, use --recalibrate.[/yellow]"
        )
    if not run.plans:
        console.print(
            "[yellow]No feature vectors in scope: run `vdj-manager analyze features` first.[/yellow]"
        )
        return

    plans = run.plans
    changed = run.changed
    tag_counts = Counter(t for p in plans for t in p.tags.tags)
    per_track = Counter(len(p.tags.tags) for p in plans)
    console.print(f"\n[bold]Dance tags[/bold] ({DANCE.version}, strictness {strictness})")
    for tag, count in tag_counts.most_common():
        console.print(f"  #{tag:15s} {count:6d}  {count / len(plans):6.1%}")
    console.print(f"  tags per track: {dict(sorted(per_track.items()))}")
    console.print(f"  {len(changed)} of {len(plans)} tracks would change")

    table = Table(title=f"Preview ({min(show, len(changed))} random changed tracks)")
    table.add_column("Track", max_width=40)
    table.add_column("Before", max_width=36)
    table.add_column("After")
    for p in random.Random(seed).sample(changed, min(show, len(changed))):
        table.add_row(p.song.display_name, p.plan.before or "-", p.plan.after)
    console.print(table)

    _finish_vocab_run(db, db_choice, run, history, report_path, apply_changes, "dance tags")


@analyze.command("elements")
@_model_tag_options("element tags", examples=15)
@click.option(
    "--reseed",
    is_flag=True,
    help="Re-read the seed lists from the Elements folder (implies --recalibrate)",
)
def analyze_elements(
    apply_changes: bool,
    untagged: bool,
    recalibrate: bool,
    reseed: bool,
    sample: int | None,
    seed: int,
    limit: int | None,
    examples: int,
    report_path: Path | None,
    db_choice: str,
):
    """Tag tracks with an element (Earth/Water/Fire/Wind) and a tier.

    A classifier trained on the hand-built Elements tier lists (snapshotted
    to ~/.vdj_manager/element_seeds.json) plus the stated element axes.
    Writes #<element> #<tier> and, when close, a secondary #<element> to
    Tags/@User2; the weakest tracks get no element. Previews by default.
    """
    import random
    from collections import Counter

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.elements import (
        ELEMENT_NAMES,
        ElementModel,
        has_element_tag,
        load_seeds,
        prepare_elements,
        training_labels,
    )
    from .analysis.model_suite import ModelSuite
    from .analysis.tag_history import TagHistory
    from .config import ELEMENTS

    found = _model_tag_scope(
        db_choice,
        sample,
        seed,
        limit,
        untagged,
        _tagged_paths(has_element_tag),
        lambda store: store.answers_by_source("elements"),
        "elements",
    )
    if found is None:
        return
    db, candidates, scope, answers = found
    try:
        seeds = load_seeds(reseed=reseed)
    except (OSError, ValueError) as e:
        console.print(f"[red]Cannot read element seeds: {e}[/red]")
        raise SystemExit(1) from e
    history = TagHistory()
    try:
        run = prepare_elements(
            candidates,
            scope,
            history,
            AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),
            ModelSuite().required_models(),
            training_labels(seeds, answers, candidates),
            recalibrate=recalibrate or reseed,
        )
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e
    model = run.calibration
    assert isinstance(model, ElementModel)
    if run.newly_calibrated:
        console.print(
            f"[cyan]Fitted on {model.n_train} seed tracks, calibrated on {model.n_tracks} "
            f"(model #{run.calibration_id})[/cyan]"
        )
    recall = "  ".join(f"{e} {v:.0%}" for e, v in model.cv["recall"].items())
    console.print(
        f"Seed-list agreement ({model.cv.get('folds', 5)}-fold CV): {model.cv['accuracy']:.0%}  ({recall}); "
        f"axes weight {model.axes_weight}"
    )
    if not run.plans:
        console.print("[yellow]No feature vectors in scope (run `analyze features`).[/yellow]")
        return

    plans = run.plans
    table = Table(title=f"Elements ({run.vocab.version})")
    table.add_column("Element")
    table.add_column("Tracks", justify="right")
    n_tiers = len(ELEMENTS[ELEMENT_NAMES[0]]["tiers"])
    for i in range(n_tiers):
        table.add_column(f"Tier {i + 1}", justify="right")
    table.add_column("+ secondary", justify="right")
    by_element: dict[str, list] = {element: [] for element in ELEMENT_NAMES}
    for p in plans:
        if p.tags.tags:
            by_element[p.tags.tags[0]].append(p)
    for element, mine in by_element.items():
        tiers = Counter(p.tags.tags[1] for p in mine)
        table.add_row(
            element,
            str(len(mine)),
            *(f"{t} {tiers[t]}" for t in ELEMENTS[element]["tiers"]),
            str(sum(len(p.tags.tags) == 3 for p in mine)),
        )
    table.add_row("no element", str(sum(not p.tags.tags for p in plans)), *[""] * (n_tiers + 1))
    console.print(table)
    console.print(f"  {len(run.changed)} of {len(plans)} tracks would change")

    rng = random.Random(seed)
    for element, mine in by_element.items() if examples > 0 else ():
        picks = rng.sample(mine, min(examples, len(mine)))
        sample_table = Table(title=f"{element.title()}: {len(picks)} random tracks")
        sample_table.add_column("Track", max_width=58)
        sample_table.add_column("Tier")
        sample_table.add_column("E", justify="right")
        sample_table.add_column("Also")
        for p in sorted(picks, key=lambda p: p.tags.scores.get("tier_value", 0.0)):
            sample_table.add_row(
                p.song.display_name,
                p.tags.tags[1],
                str(p.song.energy or "-"),
                p.tags.tags[2] if len(p.tags.tags) == 3 else "",
            )
        console.print(sample_table)

    _finish_vocab_run(db, db_choice, run, history, report_path, apply_changes, "element tags")


@analyze.command("style")
@_model_tag_options("style tags", examples=10)
def analyze_style(
    apply_changes: bool,
    untagged: bool,
    recalibrate: bool,
    sample: int | None,
    seed: int,
    limit: int | None,
    examples: int,
    report_path: Path | None,
    db_choice: str,
):
    """Tag tracks with a style: #zouk, #kizomba or #fusion.

    Clear labels you already wrote decide (title cues like "Zouk Remix",
    Genre Zouk/Kizomba/Zoukable, #Kiz, Labeling answers); a classifier
    trained on those plus Genre and folder names tags every other track.
    Previews by default.
    """
    import random
    from collections import Counter

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.model_suite import ModelSuite
    from .analysis.style import StyleModel, has_style_tag, prepare_style
    from .analysis.tag_history import TagHistory
    from .config import STYLES

    found = _model_tag_scope(
        db_choice,
        sample,
        seed,
        limit,
        untagged,
        _tagged_paths(has_style_tag),
        lambda store: store.answers_by_source("style"),
        "style",
    )
    if found is None:
        return
    db, candidates, scope, answers = found
    history = TagHistory()
    try:
        run = prepare_style(
            candidates,
            scope,
            history,
            AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),
            ModelSuite().required_models(),
            answers,
            recalibrate=recalibrate,
        )
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e
    model = run.calibration
    assert isinstance(model, StyleModel)
    if run.newly_calibrated:
        console.print(
            f"[cyan]Fitted on {model.n_train} labeled tracks of {model.n_tracks} "
            f"(model #{run.calibration_id})[/cyan]"
        )
    cv = model.cv
    recall = "  ".join(f"{s} {v:.0%}" for s, v in cv["recall"].items())
    console.print(
        f"Label agreement ({cv['folds']}-fold CV): {cv['accuracy']:.0%} "
        f"(clear labels {cv['strong_accuracy']:.0%}); recall {recall}"
    )
    if not run.plans:
        console.print("[yellow]No feature vectors in scope (run `analyze features`).[/yellow]")
        return

    plans = run.plans
    table = Table(title=f"Style ({run.vocab.version})")
    for column in ("Style", "Tracks", "From your labels", "From the model", "Model disagrees"):
        table.add_column(column, justify="left" if column == "Style" else "right")
    for style in STYLES:
        mine = [p for p in plans if p.tags.tags[0] == style]
        from_model = sum(p.tags.notes["source"] == "model" for p in mine)
        disagree = sum(p.tags.notes["model"] != style for p in mine)
        table.add_row(
            style, str(len(mine)), str(len(mine) - from_model), str(from_model), str(disagree)
        )
    console.print(table)
    sources = Counter(p.tags.notes["source"] for p in plans)
    console.print("  label sources: " + ", ".join(f"{k} {v}" for k, v in sources.most_common()))
    console.print(f"  {len(run.changed)} of {len(plans)} tracks would change")

    model_tagged = {
        f"{style.title()} (model)": [
            p for p in plans if p.tags.tags[0] == style and p.tags.notes["source"] == "model"
        ]
        for style in STYLES
    }
    _sample_tables(
        random.Random(seed),
        model_tagged,
        examples,
        {
            "Track": lambda p: p.song.display_name,
            "Genre": lambda p: (p.song.tags.genre or "") if p.song.tags else "",
            "Folder": _folder,
        },
    )
    _finish_vocab_run(db, db_choice, run, history, report_path, apply_changes, "style tags")


@analyze.command("hashtags")
@_model_tag_options("personal tags", examples=8)
@click.option(
    "--tag",
    "only",
    multiple=True,
    help="Only learn this hand tag (repeatable, e.g. --tag Tribal); default: every tag "
    "with enough examples",
)
def analyze_hashtags(
    apply_changes: bool,
    untagged: bool,
    recalibrate: bool,
    sample: int | None,
    seed: int,
    limit: int | None,
    examples: int,
    report_path: Path | None,
    db_choice: str,
    only: tuple[str, ...],
):
    """Learn your own User 2 hashtags (#ClearBeat, #Tribal, ...) and suggest them.

    Trained on the tracks you tagged by hand plus yes/no answers from the
    Labeling tab's hashtag queues. A tag is written only when the model
    separates your tracks well (cross-validated AUC), to at most the top
    few percent of the library. Your hand tags are never removed. Previews
    by default.
    """
    import random

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.hashtags import FAMILY, HashtagModel, hashtag_answers, prepare_hashtags
    from .analysis.model_suite import ModelSuite
    from .analysis.tag_history import TagHistory
    from .config import HASHTAG_RULES

    history = TagHistory()

    def owned_here(scope):
        owned = history.owned_tags(FAMILY, [song.file_path for song, _ in scope])
        return {path for path, tags in owned.items() if tags}

    found = _model_tag_scope(
        db_choice, sample, seed, limit, untagged, owned_here, hashtag_answers, "hashtag"
    )
    if found is None:
        return
    db, candidates, scope, answers = found
    try:
        run, labels = prepare_hashtags(
            candidates,
            scope,
            history,
            AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),
            ModelSuite().required_models(),
            answers,
            only=list(only) or None,
            recalibrate=recalibrate,
        )
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e
    model = run.calibration
    assert isinstance(model, HashtagModel)
    if run.newly_calibrated:
        console.print(
            f"[cyan]Fitted on {model.n_tracks} tracks (model #{run.calibration_id})[/cyan]"
        )
    plans = run.plans
    added: dict[str, list] = {tag: [] for tag in model.tags}
    for p in plans:
        for tag in p.plan.added:
            added.setdefault(tag, []).append(p)
    table = Table(title=f"Personal tags ({run.vocab.version})")
    for column in ("Tag", "Your tracks", "AUC", "Recall", "Written", "Model adds"):
        table.add_column(column, justify="left" if column in ("Tag", "Written") else "right")
    for tag in model.tags:
        st = model.cv["tags"][tag]
        written = tag in model.written
        table.add_row(
            tag,
            str(st["positives"]),
            f"{st['auc']:.2f}",
            f"{st['recall']:.0%}",
            "yes" if written else f"[dim]no (AUC < {HASHTAG_RULES['min_auc']})[/dim]",
            str(len(added[tag])) if written else "-",
        )
    console.print(table)
    few = sorted(t for t, n in labels.counts.items() if 0 < n < HASHTAG_RULES["min_positives"])
    if few:
        console.print(
            f"  [dim]fewer than {HASHTAG_RULES['min_positives']} examples: {' '.join(few)}[/dim]"
        )
    console.print(
        '  [dim]Grow a tag with the Labeling tab\'s "#tag: suggestions" queue; '
        "answers retrain the model.[/dim]"
    )
    console.print(f"  {len(run.changed)} of {len(plans)} tracks would change")
    _sample_tables(
        random.Random(seed),
        {f"{tag} (model)": added[tag] for tag in model.written},
        examples,
        {"Track": lambda p: p.song.display_name, "Folder": _folder},
    )
    _finish_vocab_run(db, db_choice, run, history, report_path, apply_changes, "personal tags")


@analyze.command("energy-scale")
@click.option("--apply", "apply_changes", is_flag=True, help="Write energy to Tags/@Grouping")
@click.option(
    "--scale",
    type=click.Choice(["spread", "mik"]),
    default="spread",
    show_default=True,
    help="spread = 10% of the library per level; mik = Mixed In Key's own scale",
)
@click.option(
    "--overwrite",
    is_flag=True,
    help="Also replace existing Grouping energy values (default: fill empty only)",
)
@click.option("--recalibrate", is_flag=True, help="Refit the model on all cached tracks")
@click.option("--show", type=int, default=20, show_default=True, help="Largest changes to list")
@click.option(
    "--report",
    "report_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Write per-track current/new energy and scores to this JSON file",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_energy_scale(
    apply_changes: bool,
    scale: str,
    overwrite: bool,
    recalibrate: bool,
    show: int,
    report_path: Path | None,
    db_choice: str,
):
    """Energy 1-10 learned from Mixed In Key (compare, then optionally write).

    Fits a model from the features:v2 cache to MIK energy (run `analyze
    features` and `analyze mik` first), so tracks without MIK get a value.
    Previews by default: model accuracy, current vs new histograms and the
    largest changes. --apply backs up and writes Grouping: empty values are
    filled; existing energy is replaced only with --overwrite; non-energy
    Grouping text is never touched. Changes are recorded in tags.db.
    """
    import json
    from collections import Counter

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.energy_scale import apply_energy, plan_energy, prepare_energy
    from .analysis.model_suite import ModelSuite
    from .analysis.tag_history import TagHistory

    db = _open_db(db_choice)
    if db is None:
        return
    candidates, _ = _choose_and_report(db, None, 0, None)
    history = TagHistory()
    models = ModelSuite().required_models()
    try:
        run = prepare_energy(
            candidates,
            history,
            AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH),
            models,
            recalibrate=recalibrate,
        )
    except ValueError as e:
        console.print(f"[yellow]{e}: run `analyze features` and `analyze mik` first.[/yellow]")
        return
    cv = run.model.cv
    verb = "Fitted" if run.newly_fitted else "Using stored"
    console.print(
        f"[cyan]{verb} model #{run.model_id} on {run.model.n_train} MIK tracks:[/cyan] "
        f"rank corr {cv.get('spearman')}, within ±1 {cv.get('within1', 0):.0%}, "
        f"exact {cv.get('exact', 0):.0%} (cross-validated)"
    )
    scores = run.scores
    from_model = sum(s.source == "model" for s in scores.values())
    console.print(f"  {len(scores)} tracks scored ({from_model} without MIK, from audio only)")

    current = Counter(song.energy for song, local in candidates if local in scores)
    spread = Counter(s.spread for s in scores.values())
    mik = Counter(s.mik_scale for s in scores.values())
    hist = Table(title="Energy levels: current Grouping vs new")
    for col in ("Level", "Current", "Spread", "MIK scale"):
        hist.add_column(col, justify="right")
    for level in range(1, 11):
        hist.add_row(str(level), str(current[level]), str(spread[level]), str(mik[level]))
    hist.add_row("none", str(current[None]), "0", "0")
    console.print(hist)

    changes, stats = plan_energy(candidates, scores, scale, overwrite)
    console.print(
        f"\n[bold]{scale}[/bold] scale, {'overwrite' if overwrite else 'fill empty only'}:"
    )
    for outcome, count in stats.most_common():
        console.print(f"  {outcome:45s} {count:6d}")

    # Largest disagreements with the current value (whether or not written).
    compared, _ = plan_energy(candidates, scores, scale, overwrite=True)
    biggest = sorted(
        (c for c in compared if c.current is not None),
        key=lambda c: abs(c.new - c.current),  # type: ignore[operator]
        reverse=True,
    )[:show]
    if biggest:
        table = Table(title=f"{len(biggest)} largest differences from current Grouping")
        table.add_column("Track", max_width=48)
        for col in ("Current", "New", "MIK", "Audio"):
            table.add_column(col, justify="right")
        for c in biggest:
            mik_value = str(c.score.mik_scale) if c.score.source == "mik" else "-"
            table.add_row(
                c.song.display_name,
                str(c.current),
                str(c.new),
                mik_value,
                f"{c.score.predicted:.1f}",
            )
        console.print(table)

    if report_path:
        report_path.write_text(
            json.dumps(
                [
                    {
                        "db_path": song.file_path,
                        "current": song.energy,
                        **vars(scores[local]),
                    }
                    for song, local in candidates
                    if local in scores
                ],
                indent=1,
            )
        )
        console.print(f"Report written to {report_path}")

    if not apply_changes:
        console.print("[yellow]Preview only - run with --apply to write Grouping[/yellow]")
        return
    if not changes:
        console.print("Nothing to write.")
        return
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    try:
        run_id = apply_energy(db, path, run, changes, scale, history, models)
    except RuntimeError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e
    console.print(f"[green]✓[/green] Wrote {scale} energy to {len(changes)} tracks (run #{run_id})")


@analyze.command("tag-history")
@click.option("--track", "track_path", help="Show every tag change for this database path")
@click.option("--limit", type=int, default=20, show_default=True, help="Runs to list")
def analyze_tag_history(track_path: str | None, limit: int):
    """Show tagging runs, or the tag history of one track."""
    import json

    from .analysis.tag_history import TagHistory

    history = TagHistory()
    if track_path:
        table = Table(title=f"Tag history: {track_path}")
        for col in ("Run", "When", "Vocab", "Action", "Tag", "Score", "Reason"):
            table.add_column(col)
        for e in history.track_history(track_path):
            score = "" if e["score"] is None else f"{e['score']:.2f}"
            table.add_row(
                str(e["run_id"]),
                e["started_at"],
                e["vocab_version"],
                e["action"],
                e["tag"],
                score,
                e["reason"] or "",
            )
        console.print(table)
        return
    table = Table(title="Tagging runs")
    for col in ("Run", "Started", "Vocab", "Features", "Models", "Calib", "Strict", "Database"):
        table.add_column(col)
    for r in history.runs(limit):
        table.add_row(
            str(r["id"]),
            r["started_at"],
            r["vocab_version"],
            r["features_version"],
            str(len(json.loads(r["models"]))),
            str(r["calibration_id"]),
            f"{r['strictness']:.2f}",
            r["db_path"] or "",
        )
    console.print(table)


@analyze.command("mik")
@click.option("--sample", type=int, help="Read N tracks spread across top-level folders")
@click.option("--seed", type=int, default=0, show_default=True)
@click.option("--limit", type=int, help="Read at most N tracks")
@click.option("--force", is_flag=True, help="Re-read even if cached")
@click.option(
    "--workers",
    type=int,
    default=4,
    show_default=True,
    help="Parallel tag readers (drive-friendly)",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_mik(
    sample: int | None,
    seed: int,
    limit: int | None,
    force: bool,
    workers: int,
    db_choice: str,
):
    """Cache Mixed In Key energy, key and energy segments.

    Reads MIK's file tags (cached per file) and merges MIK's own collection
    database (read-only, fresh every run). Feeds energy calibration;
    database.xml and audio files are never modified (use `analyze
    import-mik` to copy MIK values into the database).
    """
    import json
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.mik_data import (
        MIK_TAGS_ANALYSIS_TYPE,
        load_collections,
        load_mik_records,
        path_key,
        read_mik_tags,
    )

    db = _open_db(db_choice)
    if db is None:
        return
    candidates, _ = _choose_and_report(db, sample, seed, limit)
    cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
    paths = [local for _, local in candidates]
    # One query: asking the cache inside the loop re-checked every file per track.
    cached = set() if force else set(cache.get_batch(paths, MIK_TAGS_ANALYSIS_TYPE))
    todo = [p for p in paths if p not in cached]
    console.print(
        f"Reading MIK tags for [bold]{len(todo)}[/bold] tracks ({len(paths) - len(todo)} cached)"
    )

    pending: list[tuple[str, str, str]] = []
    with _progress() as progress, ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        task = progress.add_task("Reading MIK tags...", total=len(todo))
        for path, tags in zip(todo, pool.map(read_mik_tags, todo)):
            pending.append((path, MIK_TAGS_ANALYSIS_TYPE, json.dumps(tags, separators=(",", ":"))))
            if len(pending) >= 500:  # flush so an interrupted run keeps progress
                cache.put_batch(pending)
                pending.clear()
            progress.advance(task)
    cache.put_batch(pending)

    collection = load_collections()
    matched = sum(1 for p in paths if path_key(p) in collection)
    console.print(f"  MIK collection: {len(collection)} entries, {matched} match eligible tracks")
    records = load_mik_records(cache, paths, collection)
    found = [r for r in records.values() if r]
    with_energy = [r for r in found if r["energy"] is not None]
    console.print(
        f"[green]✓[/green] MIK data for {len(found)} of {len(paths)} tracks "
        f"({len(with_energy)} with energy, {sum(1 for r in found if r['segments'])} with energy segments)"
    )
    console.print(f"  energy: {dict(sorted(Counter(r['energy'] for r in with_energy).items()))}")
    console.print(f"  mode: {dict(Counter((r['key'] or {}).get('mode') for r in found))}")


@analyze.command("energy")
@click.option("--untagged", is_flag=True, help="Only tracks without energy")
@click.option("--dry-run", is_flag=True, help="Show what would be analyzed")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_energy(untagged: bool, dry_run: bool, db_choice: str):
    """Analyze tracks for energy levels."""
    # Import here to avoid slow import on CLI startup
    try:
        from .analysis.energy import EnergyAnalyzer
    except ImportError as e:
        console.print(f"[red]Missing dependency: {e}[/red]")
        console.print("Install with: pip install librosa")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    analyzer = EnergyAnalyzer()

    # Find tracks to analyze
    to_analyze = []
    for song in db.songs.values():
        if song.is_windows_path or song.is_netsearch:
            continue
        if not Path(song.file_path).exists():
            continue
        if untagged and song.energy is not None:
            continue
        to_analyze.append(song)

    if not to_analyze:
        console.print("[green]No tracks to analyze[/green]")
        return

    console.print(f"Found [bold]{len(to_analyze)}[/bold] tracks to analyze")

    if dry_run:
        console.print("[yellow]Dry run - no analysis performed[/yellow]")
        return

    # Create backup
    if not dry_run:
        backup_mgr = BackupManager()
        backup_mgr.create_backup(path, label="pre_energy")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Analyzing energy...", total=len(to_analyze))

        analyzed = 0
        for song in to_analyze:
            try:
                energy = analyzer.analyze(song.file_path)
                if energy is not None:
                    db.update_song_tags(song.file_path, Grouping=str(energy))
                    analyzed += 1
            except Exception as e:
                console.print(f"[red]Error analyzing {song.file_path}: {e}[/red]")
            progress.advance(task)

    db.save()
    console.print(f"[green]✓[/green] Analyzed {analyzed} tracks")


@analyze.command("mood")
@click.option("--untagged", is_flag=True, help="Only tracks without mood tags")
@click.option(
    "--update-unknown",
    is_flag=True,
    help="Re-analyze tracks with #unknown mood using online lookup",
)
@click.option(
    "--online/--no-online", default=True, help="Enable online mood lookup (Last.fm/MusicBrainz)"
)
@click.option("--lastfm-key", help="Last.fm API key (overrides env var)")
@click.option(
    "--model",
    type=click.Choice(["mtg-jamendo", "heuristic"]),
    default="mtg-jamendo",
    help="Mood analysis model",
)
@click.option(
    "--threshold", type=float, default=0.1, help="Min confidence for mood tags (0.01-0.50)"
)
@click.option("--max-tags", type=int, default=5, help="Max mood tags per track (1-10)")
@click.option("--dry-run", is_flag=True, help="Show what would be analyzed")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_mood(
    untagged: bool,
    update_unknown: bool,
    online: bool,
    lastfm_key: str | None,
    model: str,
    threshold: float,
    max_tags: int,
    dry_run: bool,
    db_choice: str,
):
    """Tag tracks with mood/emotion (multi-label).

    Uses online databases (Last.fm, MusicBrainz) when available, with
    fallback to local analysis. Supports MTG-Jamendo (56-class CNN) or
    heuristic backend. Assigns multiple mood tags per track based on
    confidence threshold.
    """
    from .analysis.mood_backend import MOOD_TOOL_HASHTAGS, MoodModel, get_backend
    from .config import get_lastfm_api_key

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)

    # Resolve API key
    api_key = lastfm_key or get_lastfm_api_key()
    if online and api_key:
        console.print("[cyan]Online mood lookup enabled (Last.fm + MusicBrainz)[/cyan]")
    elif online:
        console.print(
            "[yellow]Online lookup enabled but no Last.fm API key set (MusicBrainz only)[/yellow]"
        )
        console.print("[dim]Set LASTFM_API_KEY env var or use --lastfm-key for Last.fm[/dim]")

    # Check local backend availability
    mood_model = MoodModel(model)
    backend = get_backend(mood_model)
    local_available = backend.is_available
    console.print(f"[cyan]Model: {model} (threshold={threshold}, max_tags={max_tags})[/cyan]")

    if not online and not local_available:
        console.print(f"[red]Neither online lookup nor {model} backend is available.[/red]")
        console.print(
            "Install with: pip install 'vdj-manager[mood]' or pip install 'vdj-manager[online]'"
        )
        return

    # Known mood hashtags for cleanup during re-analysis
    known_mood_hashtags = MOOD_TOOL_HASHTAGS
    console.print(
        "[dim]Note: `vdj-manager analyze dance-tags` supersedes this command "
        "(dance vocabulary, calibrated thresholds, tag history).[/dim]"
    )

    # Find tracks to analyze
    to_analyze = []
    for song in db.songs.values():
        if song.is_netsearch:
            continue
        file_exists = not song.is_windows_path and Path(song.file_path).exists()
        # Need either a local file (for local analysis) or online mode with metadata
        has_metadata = song.tags and (song.tags.author or song.tags.title)
        if not file_exists and not (online and has_metadata):
            continue
        if update_unknown:
            # Only include tracks with #unknown mood
            user2 = (song.tags.user2 or "") if song.tags else ""
            if "#unknown" not in user2.split():
                continue
        elif untagged and song.tags and song.tags.user2:
            # Skip tracks that already have mood hashtags
            if any(w.startswith("#") for w in (song.tags.user2 or "").split()):
                continue
        to_analyze.append(song)

    if not to_analyze:
        console.print("[green]No tracks to analyze[/green]")
        return

    console.print(f"Found [bold]{len(to_analyze)}[/bold] tracks to analyze")
    if update_unknown:
        console.print("[cyan]Re-analyzing #unknown tracks (clearing cached results)[/cyan]")

    if dry_run:
        console.print("[yellow]Dry run - no analysis performed[/yellow]")
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_mood")

    # Invalidate cache for update-unknown tracks
    if update_unknown:
        from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache

        cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
        for song in to_analyze:
            cache.invalidate(song.file_path)

    analyzed = 0
    failed = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Analyzing mood...", total=len(to_analyze))

        for song in to_analyze:
            try:
                artist = (song.tags.author or "") if song.tags else ""
                title = (song.tags.title or "") if song.tags else ""
                mood_tags = []
                source = "none"

                # Try online first
                if online and artist and title:
                    from .analysis.online_mood import lookup_online_mood

                    mood, source = lookup_online_mood(artist, title, api_key)
                    if mood:
                        mood_tags = [mood]

                # Fall back to local backend (only if file exists locally)
                file_exists = not song.is_windows_path and Path(song.file_path).exists()
                if not mood_tags and local_available and file_exists:
                    local_tags = backend.get_mood_tags(song.file_path, threshold, max_tags)
                    if local_tags:
                        mood_tags = local_tags

                if mood_tags:
                    existing = (song.tags.user2 or "") if song and song.tags else ""
                    # Strip all known mood hashtags, then add new ones
                    words = [w for w in existing.split() if w not in known_mood_hashtags]
                    for tag in mood_tags:
                        hashtag = f"#{tag}"
                        if hashtag not in words:
                            words.append(hashtag)
                    new_user2 = " ".join(words)
                    db.update_song_tags(song.file_path, User2=new_user2)
                    analyzed += 1
                else:
                    failed += 1
            except Exception as e:
                console.print(f"[red]Error: {song.file_path}: {e}[/red]")
                failed += 1
            progress.advance(task)

    db.save()
    console.print(f"[green]✓[/green] Analyzed {analyzed} tracks ({failed} failed)")


@analyze.command("genre")
@click.option("--all", "analyze_all", is_flag=True, help="Detect genre for all tracks")
@click.option("--untagged", is_flag=True, help="Only tracks without genre tags")
@click.option(
    "--online/--no-online", default=True, help="Enable online genre lookup (Last.fm/MusicBrainz)"
)
@click.option("--lastfm-key", help="Last.fm API key (overrides env var)")
@click.option("--dry-run", is_flag=True, help="Show what would be analyzed")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_genre(
    analyze_all: bool,
    untagged: bool,
    online: bool,
    lastfm_key: str | None,
    dry_run: bool,
    db_choice: str,
):
    """Detect and tag track genres.

    Two-pass detection: reads embedded file tags first, then falls back
    to online lookup via Last.fm and MusicBrainz when enabled.
    Results are stored in the Genre tag.
    """
    from .analysis.online_genre import lookup_online_genre, normalize_genre
    from .config import get_lastfm_api_key
    from .files.id3_editor import FileTagEditor

    # --all overrides --untagged
    if analyze_all:
        untagged = False

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)

    # Resolve API key
    api_key = lastfm_key or get_lastfm_api_key()
    if online and api_key:
        console.print("[cyan]Online genre lookup enabled (Last.fm + MusicBrainz)[/cyan]")
    elif online:
        console.print(
            "[yellow]Online lookup enabled but no Last.fm API key set (MusicBrainz only)[/yellow]"
        )
        console.print("[dim]Set LASTFM_API_KEY env var or use --lastfm-key for Last.fm[/dim]")

    # Find tracks
    to_analyze = []
    for song in db.songs.values():
        if song.is_netsearch:
            continue
        file_exists = not song.is_windows_path and Path(song.file_path).exists()
        has_metadata = song.tags and (song.tags.author or song.tags.title)
        if not file_exists and not (online and has_metadata):
            continue
        if untagged and song.tags and song.tags.genre:
            continue
        to_analyze.append(song)

    if not to_analyze:
        console.print("[green]No tracks to analyze[/green]")
        return

    console.print(f"Found [bold]{len(to_analyze)}[/bold] tracks to analyze")

    if dry_run:
        console.print("[yellow]Dry run - no detection performed[/yellow]")
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_genre")

    detected = 0
    failed = 0
    editor = FileTagEditor()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Detecting genre...", total=len(to_analyze))

        for song in to_analyze:
            try:
                genre = None

                # Pass 1: Read from embedded file tags
                file_exists = not song.is_windows_path and Path(song.file_path).exists()
                if file_exists:
                    try:
                        file_tags = editor.read_tags(song.file_path)
                        raw_genre = file_tags.get("genre")
                        if raw_genre and raw_genre.strip():
                            genre = normalize_genre(raw_genre)
                    except Exception:
                        logger.debug("Failed to read file tags for %s", song.file_path)

                # Pass 2: Online lookup
                if not genre and online:
                    artist = (song.tags.author or "") if song.tags else ""
                    title = (song.tags.title or "") if song.tags else ""
                    if artist and title:
                        online_genre, _source = lookup_online_genre(artist, title, api_key)
                        if online_genre:
                            genre = online_genre

                if genre:
                    db.update_song_tags(song.file_path, Genre=genre)
                    detected += 1
                else:
                    failed += 1
            except Exception as e:
                console.print(f"[red]Error: {song.file_path}: {e}[/red]")
                failed += 1
            progress.advance(task)

    db.save()
    console.print(f"[green]✓[/green] Detected genre for {detected} tracks ({failed} failed)")


@analyze.command("import-mik")
@click.option("--apply", "apply_changes", is_flag=True, help="Write keys to database.xml")
@click.option("--overwrite", is_flag=True, help="Also replace keys that differ from MIK's")
@click.option(
    "--folder",
    "folders",
    multiple=True,
    help="Only tracks under this database folder, e.g. D:/deezer/Afro Love (repeatable)",
)
@click.option("--dry-run", is_flag=True, hidden=True, help="Preview (the default)")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_import_mik(
    apply_changes: bool, overwrite: bool, folders: tuple[str, ...], dry_run: bool, db_choice: str
):
    """Copy Mixed In Key's key into the database Key field.

    Works from the data cached by `analyze mik` (file tags + MIK collection),
    so run that first. Fills empty Key fields only; --overwrite also replaces
    keys that differ. Energy is not touched (see `analyze energy-scale`).
    Previews by default; --apply refuses while VirtualDJ runs and backs up.
    """
    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.mik_data import load_mik_records, plan_keys
    from .analysis.track_filter import choose_tracks

    db = _open_db(db_choice)
    if db is None:
        return
    tracks = choose_tracks(db.songs.values())[0]
    if folders:
        wanted = tuple(f.replace("\\", "/").rstrip("/").lower() + "/" for f in folders)
        tracks = [
            (s, loc)
            for s, loc in tracks
            if s.file_path.replace("\\", "/").lower().startswith(wanted)
        ]
    cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
    records = load_mik_records(cache, [local for _, local in tracks])
    changes = plan_keys(tracks, records, overwrite)
    with_key = sum(1 for r in records.values() if r and r.get("key"))
    filled = sum(1 for _, current, _ in changes if not current)
    console.print(
        f"{len(tracks)} tracks, {with_key} with a Mixed In Key key: "
        f"fill empty {filled}, replace {len(changes) - filled}"
    )
    if len(records) < len(tracks):
        console.print(
            f"[yellow]{len(tracks) - len(records)} tracks have no cached MIK read: "
            "run `analyze mik` first[/yellow]"
        )
    if not apply_changes or dry_run:
        console.print("[yellow]Preview only - run with --apply to write keys[/yellow]")
        return
    if not changes:
        console.print("[green]✓[/green] Keys already up to date")
        return
    _prepare_write_or_exit(db, "pre_mik_keys")
    for db_path, _, key in changes:
        db.update_song_tags(db_path, Key=key)
    db.save()
    console.print(f"[green]✓[/green] Wrote Mixed In Key keys to {len(changes)} tracks")


# ============================================================================
# Tag Commands
# ============================================================================


@cli.group()
def tag():
    """Manual tag operations."""
    pass


@tag.command("set")
@click.argument("file_path")
@click.argument("tag_type", type=click.Choice(["energy", "mood", "key"]))
@click.argument("value")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def tag_set(file_path: str, tag_type: str, value: str, db_choice: str):
    """Set a tag value manually."""
    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)

    if file_path not in db.songs:
        console.print(f"[red]File not found in database: {file_path}[/red]")
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_tag")

    if tag_type == "energy":
        try:
            energy = int(value)
            if not 1 <= energy <= 10:
                raise ValueError()
            db.update_song_tags(file_path, Grouping=str(energy))
        except ValueError:
            console.print("[red]Energy must be 1-10[/red]")
            return
    elif tag_type == "mood":
        mood_hashtag = f"#{value}"
        song = db.get_song(file_path)
        existing = (song.tags.user2 or "") if song and song.tags else ""
        if mood_hashtag not in existing.split():
            new_user2 = f"{existing} {mood_hashtag}".strip()
        else:
            new_user2 = existing
        db.update_song_tags(file_path, User2=new_user2)
    elif tag_type == "key":
        db.update_song_tags(file_path, Key=value)

    db.save()
    console.print(f"[green]✓[/green] Set {tag_type}={value} for {Path(file_path).name}")


# ============================================================================
# Normalize Commands
# ============================================================================


@cli.group()
def normalize():
    """Audio normalization operations."""
    pass


def _measure_loudness(tracks: list, workers: int | None) -> dict[str, float]:
    """Integrated LUFS per local path: cached values first, the rest measured
    with ffmpeg and cached, so an interrupted run resumes where it stopped."""
    from .config import DEFAULT_LUFS_TARGET
    from .normalize.measurement_cache import DEFAULT_CACHE_PATH, MeasurementCache
    from .normalize.processor import NormalizationProcessor
    from .normalize.vdj_level import valid_lufs

    paths = [local for _, local in tracks]
    processor = NormalizationProcessor(target_lufs=DEFAULT_LUFS_TARGET, max_workers=workers)
    cached = MeasurementCache().get_batch(paths, processor.target_lufs)
    lufs = {p: c["integrated_lufs"] for p, c in cached.items() if valid_lufs(c["integrated_lufs"])}
    todo = [p for p in paths if p not in cached]
    console.print(
        f"Loudness: {len(cached)} tracks cached, measuring [bold]{len(todo)}[/bold] "
        f"with {processor.max_workers} workers"
    )
    if not todo:
        return lufs
    failed = 0
    with _progress() as progress:
        task = progress.add_task("Measuring loudness...", total=len(todo))

        def on_result(result) -> None:
            nonlocal failed
            progress.advance(task)
            if result.success and valid_lufs(result.current_lufs):
                lufs[result.file_path] = result.current_lufs
            else:
                failed += 1
                logger.warning("Loudness not measured for %s: %s", result.file_path, result.error)

        processor.measure_batch_parallel(
            todo, callback=on_result, cache_db_path=str(DEFAULT_CACHE_PATH)
        )
    if failed:
        console.print(f"[yellow]{failed} tracks could not be measured (see the log)[/yellow]")
    return lufs


def _loudness_tracks(db_choice: str, limit: int | None) -> tuple[Any, list]:
    """The database and its tracks that have a readable local file (skip rules applied)."""
    db = _open_db(db_choice)
    if db is None:
        return None, []
    return db, _choose_and_report(db, None, 0, limit)[0]


def _prepare_write_or_exit(db: VDJDatabase, label: str) -> None:
    """VirtualDJ guard + backup before a database write; exits while VirtualDJ runs."""
    from .core.database import VirtualDJRunningError, prepare_write

    try:
        prepare_write(db.db_path, label=label)
    except VirtualDJRunningError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e


@normalize.command("measure")
@click.option("--export", "export_csv", type=click.Path(), help="Export results to CSV")
@click.option(
    "--workers",
    "-w",
    type=int,
    default=None,
    help="Number of parallel workers (default: CPU count - 1)",
)
@click.option("--limit", "-n", type=int, default=None, help="Limit number of tracks to measure")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def normalize_measure(
    export_csv: str | None,
    workers: int | None,
    limit: int | None,
    db_choice: str,
):
    """Measure integrated loudness (LUFS) of every track.

    Results are cached, so a re-run only measures new or changed files.
    Database paths on D:/ are read from the local drive. Nothing is written
    to database.xml or to audio files.
    """
    import statistics

    from .normalize.vdj_level import level_db, reference_lufs, scan_level

    db, tracks = _loudness_tracks(db_choice, limit)
    if db is None:
        return
    lufs = _measure_loudness(tracks, workers)
    values = list(lufs.values())
    if not values:
        console.print("[yellow]No loudness measurements[/yellow]")
        return
    console.print("\n[bold]Loudness Summary[/bold]")
    console.print(f"Measured: {len(values)} tracks")
    console.print(f"Average: {statistics.mean(values):.1f} LUFS")
    console.print(f"Median: {statistics.median(values):.1f} LUFS")
    console.print(f"Range: {min(values):.1f} to {max(values):.1f} LUFS")
    reference, used = reference_lufs(tracks, lufs)
    console.print(f"VirtualDJ level 1.0 = {reference:.1f} LUFS (from {used} scanned tracks)")
    if export_csv:
        import csv

        with open(export_csv, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["file_path", "artist", "title", "lufs", "vdj_level_db"])
            for song, local in tracks:
                if local in lufs:
                    level = scan_level(song)
                    writer.writerow(
                        [
                            song.file_path,
                            (song.tags.author or "") if song.tags else "",
                            (song.tags.title or "") if song.tags else "",
                            lufs[local],
                            round(level_db(level), 2) if level else "",
                        ]
                    )
        console.print(f"[green]✓[/green] Exported to {export_csv}")


@normalize.command("apply")
@click.argument("target", type=float, default=-14.0)
@click.option("--apply", "apply_changes", is_flag=True, help="Write levels to database.xml")
@click.option(
    "--tolerance",
    type=float,
    default=VDJ_LEVEL["tolerance_db"],
    show_default=True,
    help="Correct VirtualDJ levels further than this many dB from the loudness",
)
@click.option("--show", type=int, default=15, help="Largest corrections to list")
@click.option("--destructive", is_flag=True, help="Rewrite audio files to TARGET LUFS instead")
@click.option("--dry-run", is_flag=True, hidden=True, help="Preview (the default)")
@click.option(
    "--workers",
    "-w",
    type=int,
    default=None,
    help="Number of parallel workers (default: CPU count - 1)",
)
@click.option("--limit", "-n", type=int, default=None, help="Limit number of tracks to process")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def normalize_apply(
    target: float,
    apply_changes: bool,
    tolerance: float,
    show: int,
    destructive: bool,
    dry_run: bool,
    workers: int | None,
    limit: int | None,
    db_choice: str,
):
    """Correct VirtualDJ's per-track level from measured loudness.

    VirtualDJ stores how loud each track is and its auto-gain evens tracks
    out. This fills in missing levels and corrects those that are more than
    --tolerance dB away from the measured LUFS. Tracks VirtualDJ has not
    scanned yet and tracks with a hand-set gain are left alone. Works for
    D:/ paths read from the local drive. Previews by default; --apply
    refuses while VirtualDJ runs and backs up first. Audio files are not
    touched unless --destructive is given (TARGET applies only there).
    """
    from .normalize.vdj_level import checked_plan, write_levels

    if destructive:
        _normalize_destructive(target, dry_run or not apply_changes, workers, limit, db_choice)
        return
    db, tracks = _loudness_tracks(db_choice, limit)
    if db is None:
        return
    lufs = _measure_loudness(tracks, workers)
    plan = checked_plan(
        tracks,
        lufs,
        tolerance,
        on_recheck=lambda n: console.print(f"Re-checking {n} tracks whose readings disagree..."),
    )
    fills = plan.fills
    console.print(
        f"VirtualDJ level 1.0 = {plan.reference:.1f} LUFS "
        f"(from {plan.reference_tracks} scanned tracks)"
    )
    console.print(f"  correct {len(plan.changes) - fills}, fill empty {fills}")
    for reason, count in plan.kept.most_common():
        console.print(f"  kept: {reason:30s} {count:6d}")
    table = Table(title=f"{show} largest corrections")
    for column in ("Track", "LUFS", "Plays now", "Level"):
        table.add_column(column)
    ranked = sorted(plan.changes, key=lambda c: abs(c.off_db or 0.0), reverse=True)
    for change in ranked[:show]:
        off = f"{change.off_db:+.1f} dB" if change.off_db is not None else "no level"
        table.add_row(
            change.song.display_name[:60],
            f"{change.lufs:.1f}",
            off,
            f"{change.current or 0:.3f} -> {change.new:.3f}",
        )
    if plan.changes and show:
        console.print(table)
    if plan.doubtful:
        console.print("Not corrected, the loudness readings disagree (damaged file?):")
        for change, other in plan.doubtful[: show or None]:
            console.print(
                f"  {change.song.display_name[:60]}: {change.lufs:.1f} LUFS measured, "
                f"{other:.1f} second reading"
            )
    if not apply_changes or dry_run:
        console.print("[yellow]Preview only - run with --apply to write levels[/yellow]")
        return
    if not plan.changes:
        console.print("[green]✓[/green] Levels already match the measured loudness")
        return
    _prepare_write_or_exit(db, "pre_levels")
    written = write_levels(db, plan)
    db.save()
    console.print(f"[green]✓[/green] Wrote levels for {written} tracks")


def _normalize_destructive(
    target: float, dry_run: bool, workers: int | None, limit: int | None, db_choice: str
) -> None:
    """Rewrite audio files to ``target`` LUFS (local-path tracks only; asks first)."""
    from .normalize.processor import NormalizationProcessor

    db = _open_db(db_choice)
    if db is None:
        return
    processor = NormalizationProcessor(target_lufs=target, max_workers=workers)
    console.print("[yellow]Warning: Destructive mode will modify audio files![/yellow]")
    # Deliberately narrower than choose_tracks: only files the database points
    # at directly, never D:/ tracks resolved to the music drive.
    to_process = [
        song
        for song in db.songs.values()
        if not (song.is_windows_path or song.is_netsearch) and Path(song.file_path).exists()
    ]
    if limit:
        to_process = to_process[:limit]
    console.print(f"Target: {target} LUFS, [bold]{len(to_process)}[/bold] tracks")
    if dry_run:
        console.print("[yellow]Preview only - add --apply to rewrite the files[/yellow]")
        return
    if not click.confirm("Continue?"):
        return
    BackupManager().create_backup(db.db_path, label="pre_normalize")
    results = processor.normalize_batch_parallel([s.file_path for s in to_process], backup=True)
    done = sum(1 for r in results if r.success)
    console.print(f"\n[green]✓[/green] Processed {done} tracks")
    if done < len(results):
        console.print(f"[yellow]![/yellow] Failed: {len(results) - done} tracks")


# ============================================================================
# Export Commands
# ============================================================================


@cli.group()
def export():
    """Export to other DJ software."""
    pass


@export.command("folders")
@click.option("--apply", "apply_changes", is_flag=True, help="Write the folders (default: preview)")
@click.option("--root", default=None, help="Root folder name (default: VDJ_FOLDERS_ROOT)")
@click.option(
    "--folders",
    "folders_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="VirtualDJ Folders directory (default: next to the chosen database)",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database's Folders")
@click.option("--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe Folders")
def export_folders(apply_changes: bool, root: str | None, folders_dir: Path | None, db_choice: str):
    """Write VirtualDJ filter folders that browse the library by our tags.

    Elements (with tiers), Feelings, Pace, curated Combos and Styles as
    live filters on User 2, plus ordered Play Paths (static lists that flow
    by felt BPM, Camelot key and rising energy), under one root folder the
    tool owns. Previews by
    default; --apply refuses while VirtualDJ runs and backs up Folders first.
    Folders you created are never overwritten.
    """
    from .analysis.elements import user2_words
    from .analysis.track_filter import choose_tracks
    from .config import STYLES, VDJ_FOLDERS_ROOT
    from .export.vdj_folders import build_tree, play_paths_tree

    root = root or VDJ_FOLDERS_ROOT
    folders_dir = _folders_dir(db_choice, folders_dir, apply_changes)
    db = _open_db(db_choice)
    songs = list(db.songs.values()) if db else []
    styled = [s for s in songs if any(f"#{st}" in user2_words(s) for st in STYLES)]
    tracks = choose_tracks(styled)[0]
    paths = play_paths_tree(tracks, _mik_bpms(tracks))
    tree = build_tree() + paths
    if db and not styled:
        console.print(
            "[yellow]No Play Paths yet: they need style tags (`analyze style --apply`).[/yellow]"
        )
    elif styled and not paths:
        console.print("[yellow]No Play Paths: no style-tagged track resolved locally.[/yellow]")
    user2 = [s.tags.user2 or "" for s in songs if s.tags]
    _export_tree(db_choice, folders_dir, root, tree, apply_changes, user2)


@export.command("artist-lists")
@click.option("--apply", "apply_changes", is_flag=True, help="Write the lists (default: preview)")
@click.option("--root", default=None, help="Root folder name (default: ARTIST_LISTS_ROOT)")
@click.option(
    "--folders",
    "folders_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="VirtualDJ Folders directory (default: next to the chosen database)",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database's Folders")
@click.option("--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe Folders")
def export_artist_lists(
    apply_changes: bool, root: str | None, folders_dir: Path | None, db_choice: str
):
    """Write curated artist playlists as ordered VirtualDJ lists.

    One static list per entry in config.ARTIST_LISTS (artists, Genre values,
    folders), under their own root folder. Copies of a song are reduced to
    the one played most and each list flows by energy, felt BPM and key.
    Re-run after adding tracks or editing the config. Previews by default;
    --apply refuses while VirtualDJ runs and backs up Folders first.
    """
    from .analysis.track_filter import choose_tracks
    from .config import ARTIST_LISTS_ROOT
    from .export.artist_lists import build_lists

    folders_dir = _folders_dir(db_choice, folders_dir, apply_changes)
    db = _open_db(db_choice)
    tracks = choose_tracks(db.songs.values())[0] if db else []
    tree = build_lists(tracks, bpms=_mik_bpms(tracks))
    _export_tree(db_choice, folders_dir, root or ARTIST_LISTS_ROOT, tree, apply_changes)


@export.command("split-lists")
@click.option("--apply", "apply_changes", is_flag=True, help="Write the lists (default: preview)")
@click.option("--only", default=None, help="Only the split with this root folder name")
@click.option(
    "--folders",
    "folders_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="VirtualDJ Folders directory (default: next to the chosen database)",
)
@click.option("--local", "db_choice", flag_value="local", help="Use local database's Folders")
@click.option("--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe Folders")
def export_split_lists(
    apply_changes: bool, only: str | None, folders_dir: Path | None, db_choice: str
):
    """Write groups of tracks divided into ordered VirtualDJ lists.

    One root folder per entry in config.SPLIT_LISTS: "R&B by Mood" (a track
    is in every mood list it is tagged with) and "Zouk by Genre" (grouped
    Genre field, the title where the Genre says nothing). Copies of a song
    are reduced to the one played most and each list flows by energy, felt
    BPM and key. Re-run after tagging new tracks. Previews by default;
    --apply refuses while VirtualDJ runs and backs up Folders first.
    """
    from .analysis.track_filter import choose_tracks
    from .config import SPLIT_LISTS
    from .export.split_lists import build_splits

    specs = [spec for spec in SPLIT_LISTS if only in (None, spec["root"])]
    if not specs:
        roots = ", ".join(spec["root"] for spec in SPLIT_LISTS)
        raise click.BadParameter(f"no split named {only!r} (have: {roots})", param_hint="--only")
    folders_dir = _folders_dir(db_choice, folders_dir, apply_changes)
    db = _open_db(db_choice)
    tracks = choose_tracks(db.songs.values())[0] if db else []
    trees = build_splits(tracks, specs, bpms=_mik_bpms(tracks))
    _export_trees(db_choice, folders_dir, trees, apply_changes)


def _mik_bpms(tracks: list) -> dict[str, float]:
    """Mixed In Key's BPM for the tracks VirtualDJ has not scanned (cached MIK data only)."""
    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH, AnalysisCache
    from .analysis.mik_data import mik_bpms

    unscanned = [local for song, local in tracks if not song.actual_bpm]
    return mik_bpms(AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH), unscanned)


def _folders_dir(db_choice: str, folders_dir: Path | None, apply_changes: bool) -> Path:
    """The VirtualDJ Folders directory to export into; exits if it cannot be written."""
    from .core.database import virtualdj_running

    db_path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    folders_dir = folders_dir or db_path.parent / "Folders"
    if not folders_dir.is_dir():
        console.print(f"[red]Folders directory not found: {folders_dir}[/red]")
        raise SystemExit(1)
    if apply_changes and virtualdj_running():
        console.print("[red]VirtualDJ is running: close it first (it rewrites its folders).[/red]")
        raise SystemExit(1)
    return folders_dir


def _export_tree(
    db_choice: str,
    folders_dir: Path,
    root: str,
    tree: list,
    apply_changes: bool,
    user2_values: list[str] | None = None,
) -> None:
    """Preview a folder tree under ``root``; with ``apply_changes`` back up and write it.

    ``user2_values`` (every track's User 2) gives the filter folders their counts.
    """
    _export_trees(db_choice, folders_dir, {root: tree}, apply_changes, user2_values)


def _export_trees(
    db_choice: str,
    folders_dir: Path,
    trees: dict[str, list],
    apply_changes: bool,
    user2_values: list[str] | None = None,
) -> None:
    """Preview ``{root: tree}``; with ``apply_changes`` back up Folders once,
    then write every root. All roots are planned before anything is written,
    so a root we do not own stops the command with nothing changed."""
    from .config import BACKUP_DIR
    from .export.vdj_folders import (
        FolderOwnershipError,
        apply_export,
        backup_folders,
        count_matches,
        plan_export,
    )

    try:
        plans = {root: plan_export(folders_dir, root, tree) for root, tree in trees.items()}
    except FolderOwnershipError as e:
        console.print(f"[red]{e}[/red]")
        raise SystemExit(1) from e

    def show(nodes, counts, prefix: str = "", depth: int = 0) -> None:
        for node in nodes:
            path = f"{prefix}{node.name}"
            if node.children:
                console.print(f"  {'  ' * depth}[bold]{node.name}[/bold]")
                show(node.children, counts, f"{path}/", depth + 1)
            else:
                console.print(f"  {'  ' * depth}{node.name:22s} {counts[path]:6d}")

    for root, plan in plans.items():
        console.print(f"[bold]{root}[/bold] in {folders_dir} (tracks per folder now)")
        show(trees[root], count_matches(trees[root], user2_values or []))
        console.print(
            f"  write {len(plan.write)}, unchanged {len(plan.unchanged)}, "
            f"remove {len(plan.remove)}, left alone (not ours) {len(plan.blocked)}"
        )
        for rel in plan.blocked:
            console.print(f"  [yellow]not ours, kept: {rel}[/yellow]")
    if not apply_changes:
        console.print("[yellow]Preview only - run with --apply to write folders[/yellow]")
        return
    changed = [plan for plan in plans.values() if plan.changed]
    if not changed:
        console.print("[green]✓[/green] Folders already up to date")
        return
    backup = backup_folders(folders_dir, BACKUP_DIR, db_choice)
    console.print(f"Backed up Folders to {backup}")
    for plan in changed:
        apply_export(plan)
    console.print(
        f"[green]✓[/green] Wrote {sum(len(p.write) for p in changed)} files, "
        f"removed {sum(len(p.remove) for p in changed)}"
    )


@export.command("serato")
@click.option("--playlist", help="Export specific playlist")
@click.option("--cues-only", is_flag=True, help="Only export cue points/beatgrid")
@click.option("--dry-run", is_flag=True, help="Preview what would be exported")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def export_serato(
    playlist: str | None,
    cues_only: bool,
    dry_run: bool,
    db_choice: str,
):
    """Export library to Serato format."""
    try:
        from .export.serato import SeratoExporter
    except ImportError as e:
        console.print(f"[red]Missing dependency: {e}[/red]")
        console.print("Install with: pip install 'vdj-manager[serato]'")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    exporter = SeratoExporter()

    if playlist:
        # Find playlist
        found = None
        for pl in db.playlists:
            if pl.name.lower() == playlist.lower():
                found = pl
                break

        if not found:
            console.print(f"[red]Playlist not found: {playlist}[/red]")
            console.print("Available playlists:")
            for pl in db.playlists:
                console.print(f"  - {pl.name}")
            return

        songs = [db.songs[fp] for fp in found.file_paths if fp in db.songs]
        console.print(f"Exporting playlist '{found.name}' ({len(songs)} tracks)")
    else:
        # Export all valid songs
        songs = [
            s
            for s in db.songs.values()
            if not s.is_windows_path and not s.is_netsearch and Path(s.file_path).exists()
        ]
        console.print(f"Exporting {len(songs)} tracks")

    if dry_run:
        console.print("[yellow]Dry run - no changes made[/yellow]")
        for song in songs[:10]:
            console.print(f"  {song.display_name}")
            if song.cue_points:
                console.print(f"    [dim]{len(song.cue_points)} cue points[/dim]")
        if len(songs) > 10:
            console.print(f"  ... and {len(songs) - 10} more")
        return

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Exporting to Serato...", total=len(songs))

        exported = 0
        for song in songs:
            try:
                exporter.export_song(song, cues_only=cues_only)
                exported += 1
            except Exception as e:
                console.print(f"[red]Error: {song.file_path}: {e}[/red]")
            progress.advance(task)

    if playlist:
        crate_path = exporter.create_crate(playlist, [s.file_path for s in songs])
        console.print(f"[green]✓[/green] Created crate: {crate_path}")

    console.print(f"[green]✓[/green] Exported {exported} tracks to Serato")


if __name__ == "__main__":
    cli()
