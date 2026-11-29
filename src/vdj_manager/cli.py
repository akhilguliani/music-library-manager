"""Command-line interface for VDJ Manager."""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

import click
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from .config import LOCAL_VDJ_DB, MYNVME_VDJ_DB, config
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
        missing_songs = validator.find_missing_files(db.iter_songs())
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

    to_remove = validator.find_missing_files(db.iter_songs())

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


def _run_isolated(fn, args: tuple) -> dict:
    """Run ``fn(*args)`` in a single-use worker process.

    Returns the function's result, or an error result if the process dies
    (``args[0]`` is the track path).
    """
    from concurrent.futures import ProcessPoolExecutor
    from concurrent.futures.process import BrokenProcessPool

    try:
        with ProcessPoolExecutor(max_workers=1) as single:
            return single.submit(fn, *args).result()
    except BrokenProcessPool:
        return {
            "file_path": args[0],
            "status": "error",
            "timing": {},
            "error": "worker process crashed while decoding this file",
        }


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
    dry_run: bool,
    db_choice: str,
):
    """Compute and cache the shared audio feature vector (features:v2).

    Results go to the analysis cache only; database.xml is never modified.
    Re-running resumes where it left off (cached tracks are skipped).
    """
    import json
    import multiprocessing
    import os
    import sys
    import time
    from collections import Counter
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool

    from .analysis.analysis_cache import DEFAULT_ANALYSIS_CACHE_PATH
    from .analysis.feature_store import analyze_features_single
    from .analysis.track_filter import select_tracks, stratified_sample, top_level_folder
    from .core.models import Song

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return
    db = get_database(path)

    skipped: Counter[str] = Counter()
    candidates: list[tuple[Song, str]] = []
    for song, local, reason in select_tracks(db.songs.values()):
        if reason or local is None:
            reason = reason or "file missing"
            skipped["folder (excluded)" if reason.startswith("folder:") else reason] += 1
        else:
            candidates.append((song, local))

    console.print(f"Eligible: [bold]{len(candidates)}[/bold] tracks")
    for reason, count in skipped.most_common():
        console.print(f"  [dim]skipped {count:>5}  {reason}[/dim]")

    if sample:
        candidates = stratified_sample(
            candidates, key=lambda c: top_level_folder(c[0].file_path), n=sample, seed=seed
        )
    if limit:
        candidates = candidates[:limit]
    if not candidates:
        console.print("[green]No tracks to analyze[/green]")
        return
    console.print(
        f"Analyzing [bold]{len(candidates)}[/bold] tracks (models={'on' if models else 'off'})"
    )
    if dry_run:
        console.print("[yellow]Dry run - no analysis performed[/yellow]")
        return

    if models:
        from .analysis.model_suite import ModelSuite

        suite = ModelSuite()
        if suite.is_available:
            # Download once here so worker processes don't race on the files.
            from .analysis.model_downloader import ensure_models

            console.print("[cyan]Checking model files...[/cyan]")
            ensure_models(suite.required_models())
        else:
            console.print(
                "[yellow]essentia-tensorflow not installed: computing signal features only[/yellow]"
            )

    # TensorFlow inference already spreads across all cores, so beyond ~4
    # workers throughput stays flat while memory grows (~1-1.7 GB each).
    max_workers = workers or min(4, max(1, (os.cpu_count() or 4) - 2))
    by_local = {local: song for song, local in candidates}
    results: list[dict] = []
    counts: Counter[str] = Counter()
    started = time.perf_counter()
    batch_size = 25

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Extracting features...", total=len(candidates))

        def submit_args(song: Song, local: str) -> tuple:
            return (
                local,
                song.actual_bpm,
                str(DEFAULT_ANALYSIS_CACHE_PATH),
                models,
                force,
            )

        def record(res: dict) -> None:
            counts[res["status"]] += 1
            matched = by_local.get(res["file_path"])
            res["db_path"] = matched.file_path if matched else None
            res["folder"] = top_level_folder(res["db_path"] or res["file_path"])
            results.append(res)
            progress.advance(task)

        def new_pool() -> ProcessPoolExecutor:
            # Recycle workers periodically (Python 3.11+) to bound any native
            # memory growth (TensorFlow / decoders) over a full-library run.
            pool_kwargs: dict = {"mp_context": multiprocessing.get_context("spawn")}
            if sys.version_info >= (3, 11):
                pool_kwargs["max_tasks_per_child"] = 200
            return ProcessPoolExecutor(max_workers=max_workers, **pool_kwargs)

        executor = new_pool()
        try:
            for i in range(0, len(candidates), batch_size):
                batch = candidates[i : i + batch_size]
                futures = {
                    executor.submit(analyze_features_single, *submit_args(song, local)): local
                    for song, local in batch
                }
                pending = set(futures.values())
                try:
                    for future in as_completed(futures):
                        res = future.result()
                        pending.discard(futures[future])
                        record(res)
                except BrokenProcessPool:
                    # A native crash (e.g. an undecodable file) killed a
                    # worker. Retry the unfinished tracks one at a time in
                    # fresh processes so only the real culprit fails.
                    executor.shutdown(wait=False, cancel_futures=True)
                    for local in [loc for _, loc in batch if loc in pending]:
                        record(
                            _run_isolated(
                                analyze_features_single, submit_args(by_local[local], local)
                            )
                        )
                    executor = new_pool()
        finally:
            executor.shutdown()

    elapsed = time.perf_counter() - started
    computed = [r for r in results if r["status"] == "ok"]
    console.print(
        f"[green]✓[/green] {counts['ok']} computed, {counts['cached']} cached, "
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
    from .analysis.track_filter import select_tracks, stratified_sample, top_level_folder
    from .core.models import Song
    from .metadata.resolver import MetadataClients, resolve_and_cache

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB
    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return
    db = get_database(path)

    wanted = {s.strip() for s in sources.split(",") if s.strip()}
    clients = MetadataClients.from_config(wanted)
    active = sorted(name for name, client in vars(clients).items() if client is not None)
    console.print(f"Sources: [bold]{', '.join(active) or 'none'}[/bold]")
    for name, hint in (
        ("acoustid", "ACOUSTID_API_KEY or ~/.vdj_manager/acoustid_api_key"),
        ("lastfm", "LASTFM_API_KEY or ~/.vdj_manager/lastfm_api_key"),
        ("sonovault", "SONOVAULT_API_KEY or ~/.vdj_manager/sonovault_api_key"),
    ):
        if name in wanted and name not in active:
            console.print(f"  [dim]{name} skipped: no API key ({hint})[/dim]")

    candidates: list[tuple[Song, str]] = []
    skipped: Counter[str] = Counter()
    for song, local, reason in select_tracks(db.songs.values()):
        if reason or local is None:
            reason = reason or "file missing"
            skipped["folder (excluded)" if reason.startswith("folder:") else reason] += 1
        else:
            candidates.append((song, local))
    console.print(f"Eligible: [bold]{len(candidates)}[/bold] tracks")
    if sample:
        candidates = stratified_sample(
            candidates, key=lambda c: top_level_folder(c[0].file_path), n=sample, seed=seed
        )
    if limit:
        candidates = candidates[:limit]
    console.print(f"Looking up [bold]{len(candidates)}[/bold] tracks")
    if dry_run or not candidates:
        if dry_run:
            console.print("[yellow]Dry run - no lookups performed[/yellow]")
        return

    cache = AnalysisCache(db_path=DEFAULT_ANALYSIS_CACHE_PATH)
    methods: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    results: list[dict] = []

    def work(song: Song, local: str) -> dict:
        try:
            entry = resolve_and_cache(song, local, cache, clients, force=force)
        except Exception as e:  # one bad track must not stop the run
            entry = {"identity": {"method": "error", "error": str(e)}, "sources": {}}
        return {"db_path": song.file_path, "file_path": local, **entry}

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Looking up metadata...", total=len(candidates))
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = [pool.submit(work, song, local) for song, local in candidates]
            for future in as_completed(futures):
                res = future.result()
                methods[res["identity"].get("method", "none")] += 1
                for name, rec in res["sources"].items():
                    statuses[f"{name}:{rec.get('status')}"] += 1
                results.append(res)
                progress.advance(task)

    table = Table(title="Identity")
    table.add_column("Method")
    table.add_column("Tracks", justify="right")
    for method, count in methods.most_common():
        table.add_row(method, str(count))
    console.print(table)
    for key, count in sorted(statuses.items()):
        console.print(f"  {key:24s} {count}")
    if report_path:
        report_path.write_text(json.dumps({"results": results}, indent=1))
        console.print(f"Report written to {report_path}")


@analyze.command("energy")
@click.option("--all", "analyze_all", is_flag=True, help="Analyze all tracks")
@click.option("--untagged", is_flag=True, help="Only tracks without energy")
@click.option("--dry-run", is_flag=True, help="Show what would be analyzed")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_energy(analyze_all: bool, untagged: bool, dry_run: bool, db_choice: str):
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
@click.option("--all", "analyze_all", is_flag=True, help="Analyze all tracks")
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
    analyze_all: bool,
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
    from .analysis.mood_backend import MOOD_CLASSES_SET, MoodModel, get_backend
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
    known_mood_hashtags = {f"#{m}" for m in MOOD_CLASSES_SET} | {"#unknown"}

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
@click.option("--dry-run", is_flag=True, help="Show what would be imported")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def analyze_import_mik(dry_run: bool, db_choice: str):
    """Import existing Mixed In Key tags from audio files."""
    try:
        from .analysis.audio_features import MixedInKeyReader
    except ImportError as e:
        console.print(f"[red]Missing dependency: {e}[/red]")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    reader = MixedInKeyReader()

    # Find tracks to check
    to_check = []
    for song in db.songs.values():
        if song.is_windows_path or song.is_netsearch:
            continue
        if not Path(song.file_path).exists():
            continue
        to_check.append(song)

    console.print(f"Checking [bold]{len(to_check)}[/bold] tracks for MIK data")

    if dry_run:
        console.print("[yellow]Dry run - no changes made[/yellow]")

    found = 0
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
    ) as progress:
        task = progress.add_task("Reading MIK tags...", total=len(to_check))

        for song in to_check:
            try:
                mik_data = reader.read_tags(song.file_path)
                if mik_data.get("energy") or mik_data.get("key"):
                    found += 1
                    if not dry_run:
                        updates = {}
                        if mik_data.get("energy") and not song.energy:
                            updates["Grouping"] = str(mik_data["energy"])
                        if mik_data.get("key"):
                            updates["Key"] = mik_data["key"]
                        if updates:
                            db.update_song_tags(song.file_path, **updates)
            except Exception as e:
                logger.warning("Failed to read MIK tags from %s: %s", song.file_path, e)
            progress.advance(task)

    if not dry_run and found > 0:
        db.save()

    console.print(f"[green]✓[/green] Found MIK data in {found} tracks")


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


@normalize.command("measure")
@click.option("--all", "measure_all", is_flag=True, help="Measure all tracks")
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
    measure_all: bool,
    export_csv: str | None,
    workers: int | None,
    limit: int | None,
    db_choice: str,
):
    """Measure current loudness levels using parallel processing."""
    try:
        from .normalize.processor import NormalizationProcessor
    except ImportError as e:
        console.print(f"[red]Error: {e}[/red]")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    db = get_database(path)
    processor = NormalizationProcessor(max_workers=workers)

    # Find tracks to measure
    to_measure = []
    for song in db.songs.values():
        if song.is_windows_path or song.is_netsearch:
            continue
        if not Path(song.file_path).exists():
            continue
        to_measure.append(song)

    if limit:
        to_measure = to_measure[:limit]

    console.print(
        f"Measuring [bold]{len(to_measure)}[/bold] tracks using [bold]{processor.max_workers}[/bold] workers"
    )

    file_paths = [s.file_path for s in to_measure]
    results_data = []

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TextColumn("[bold blue]{task.fields[status]}"),
    ) as progress:
        task = progress.add_task("Measuring loudness...", total=len(to_measure), status="")

        def on_result(result):
            progress.advance(task)
            if result.success:
                # Find song info
                song = db.songs.get(result.file_path)
                results_data.append(
                    {
                        "file_path": result.file_path,
                        "artist": song.tags.author if song and song.tags else "",
                        "title": song.tags.title if song and song.tags else "",
                        "lufs": result.current_lufs,
                        "gain_needed": result.gain_db,
                    }
                )
                progress.update(task, status=f"LUFS: {result.current_lufs:.1f}")

        processor.measure_batch_parallel(file_paths, callback=on_result)

    # Show summary
    if results_data:
        lufs_values = [r["lufs"] for r in results_data if r["lufs"] is not None]
        if lufs_values:
            import statistics

            console.print("\n[bold]Loudness Summary[/bold]")
            console.print(f"Measured: {len(lufs_values)} tracks")
            console.print(f"Average: {statistics.mean(lufs_values):.1f} LUFS")
            console.print(f"Median: {statistics.median(lufs_values):.1f} LUFS")
            console.print(f"Range: {min(lufs_values):.1f} to {max(lufs_values):.1f} LUFS")
            console.print("Target: -14.0 LUFS (streaming standard)")

            # Count tracks needing adjustment
            gains = [r["gain_needed"] for r in results_data if r["gain_needed"] is not None]
            need_adj = sum(1 for g in gains if abs(g) > 1.0)
            console.print(f"Tracks needing adjustment (>1dB): {need_adj}")

    if export_csv and results_data:
        import csv

        with open(export_csv, "w", newline="") as f:
            writer = csv.DictWriter(
                f, fieldnames=["file_path", "artist", "title", "lufs", "gain_needed"]
            )
            writer.writeheader()
            writer.writerows(results_data)
        console.print(f"[green]✓[/green] Exported to {export_csv}")


@normalize.command("apply")
@click.argument("target", type=float, default=-14.0)
@click.option("--destructive", is_flag=True, help="Rewrite files (default: adjust VDJ volume)")
@click.option("--dry-run", is_flag=True, help="Show what would be done")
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
    destructive: bool,
    dry_run: bool,
    workers: int | None,
    limit: int | None,
    db_choice: str,
):
    """Apply loudness normalization using parallel processing."""
    try:
        from .normalize.processor import NormalizationProcessor
    except ImportError as e:
        console.print(f"[red]Error: {e}[/red]")
        return

    path = LOCAL_VDJ_DB if db_choice == "local" else MYNVME_VDJ_DB

    if not path.exists():
        console.print(f"[red]Database not found: {path}[/red]")
        return

    processor = NormalizationProcessor(target_lufs=target, max_workers=workers)

    mode = "destructive" if destructive else "non-destructive"
    console.print(f"[cyan]Normalization mode: {mode}[/cyan]")
    console.print(f"Target: {target} LUFS")
    console.print(f"Workers: {processor.max_workers}")

    if destructive:
        console.print("[yellow]Warning: Destructive mode will modify audio files![/yellow]")
        if not dry_run and not click.confirm("Continue?"):
            return

    db = get_database(path)

    # Find tracks
    to_process = []
    for song in db.songs.values():
        if song.is_windows_path or song.is_netsearch:
            continue
        if not Path(song.file_path).exists():
            continue
        to_process.append(song)

    if limit:
        to_process = to_process[:limit]

    console.print(f"Processing [bold]{len(to_process)}[/bold] tracks")

    if dry_run:
        console.print("[yellow]Dry run - no changes made[/yellow]")
        return

    # Create backup
    backup_mgr = BackupManager()
    backup_mgr.create_backup(path, label="pre_normalize")

    file_paths = [s.file_path for s in to_process]
    successful = 0
    failed = 0

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TextColumn("[bold blue]{task.fields[status]}"),
    ) as progress:
        task = progress.add_task("Normalizing...", total=len(to_process), status="")

        def on_result(result):
            nonlocal successful, failed
            progress.advance(task)
            if result.success:
                successful += 1
                if not destructive and result.gain_db is not None:
                    # Store gain in VDJ Volume field for non-destructive mode
                    volume = 10 ** (result.gain_db / 20)
                    db.update_song_scan(result.file_path, Volume=round(volume, 4))
                progress.update(task, status=f"OK: {result.gain_db:+.1f}dB")
            else:
                failed += 1
                progress.update(
                    task, status=f"FAIL: {result.error[:30] if result.error else 'Unknown'}"
                )

        if destructive:
            processor.normalize_batch_parallel(file_paths, backup=True, callback=on_result)
        else:
            processor.measure_batch_parallel(file_paths, callback=on_result)

    if not destructive:
        db.save()

    console.print(f"\n[green]✓[/green] Processed {successful} tracks")
    if failed > 0:
        console.print(f"[yellow]![/yellow] Failed: {failed} tracks")


# ============================================================================
# Export Commands
# ============================================================================


@cli.group()
def export():
    """Export to other DJ software."""
    pass


@export.command("serato")
@click.option("--all", "export_all", is_flag=True, help="Export entire library")
@click.option("--playlist", help="Export specific playlist")
@click.option("--cues-only", is_flag=True, help="Only export cue points/beatgrid")
@click.option("--dry-run", is_flag=True, help="Preview what would be exported")
@click.option("--local", "db_choice", flag_value="local", help="Use local database")
@click.option(
    "--mynvme", "db_choice", flag_value="mynvme", default=True, help="Use MyNVMe database"
)
def export_serato(
    export_all: bool,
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
