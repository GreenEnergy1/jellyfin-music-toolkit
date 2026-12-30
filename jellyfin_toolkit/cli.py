from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import LibraryScanner, MusicOrganizer, ToolkitDB, LyricsManager, LibraryAnalyzer, default_state_dir
from .metadata import MusicBrainzEnricher
from .pipeline import OrganiseService


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _progress(stage: str, current: int, total: int, item: dict):
    if total:
        label = item.get('name') or item.get('source') or item.get('path') or item.get('action') or ''
        print(f'[{stage.upper():10}] {current:>5}/{total:<5} {label}', file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='jft', description='Jellyfin Music Toolkit — fast, safe music-library maintenance')
    sub = parser.add_subparsers(dest='command', required=True)

    scan = sub.add_parser('scan', help='Scan and summarize a music folder')
    scan.add_argument('source', type=Path)

    org = sub.add_parser('organise', aliases=['organize'], help='Enrich metadata, fetch lyrics/artwork and organize the entire library')
    org.add_argument('source', type=Path)
    org.add_argument('-t', '--target', type=Path, help='Destination library (defaults to source; in-place organization)')
    org.add_argument('--copy', action='store_true', help='Copy files instead of moving them')
    org.add_argument('--apply', action='store_true', help='Write tags, lyrics, artwork and file changes (default: preview only)')
    org.add_argument('--no-metadata', action='store_true', help='Skip MusicBrainz metadata matching and tag completion')
    org.add_argument('--no-lyrics', action='store_true', help='Skip LRCLIB lyrics lookup')
    org.add_argument('--no-artwork', action='store_true', help='Skip Cover Art Archive artwork retrieval')
    org.add_argument('--no-disc-folders', action='store_true', help='Do not create Disc 02, Disc 03, etc. folders')

    # Retain focused commands for users who want to run only one operation.
    legacy_org = sub.add_parser('organize-only', help='Only preview/apply folder organization; no metadata or lyrics')
    legacy_org.add_argument('source', type=Path)
    legacy_org.add_argument('-t', '--target', type=Path)
    legacy_org.add_argument('--copy', action='store_true')
    legacy_org.add_argument('--apply', action='store_true')
    legacy_org.add_argument('--no-disc-folders', action='store_true')

    lyr = sub.add_parser('lyrics', help='Find and download missing lyrics')
    lyr.add_argument('source', type=Path)
    lyr.add_argument('--apply', action='store_true')

    meta = sub.add_parser('metadata', help='Identify tracks with MusicBrainz and fill missing tags')
    meta.add_argument('source', type=Path)
    meta.add_argument('--apply', action='store_true')

    val = sub.add_parser('validate', help='Report metadata and artwork issues')
    val.add_argument('source', type=Path)
    dup = sub.add_parser('duplicates', help='Find byte-identical audio files')
    dup.add_argument('source', type=Path)
    art = sub.add_parser('artwork', help='Audit/download album covers using MusicBrainz release IDs')
    art.add_argument('source', type=Path)
    art.add_argument('--apply', action='store_true')
    hist = sub.add_parser('history', help='Show recent operations')
    hist.add_argument('database_root', type=Path, nargs='?', default=default_state_dir())

    args = parser.parse_args(argv)
    if args.command == 'history':
        db = ToolkitDB(args.database_root)
        try:
            for row in db.history():
                print(' | '.join(str(x or '') for x in row))
        finally:
            db.close()
        return 0

    if not args.source.expanduser().is_dir():
        parser.error(f'Source directory does not exist: {args.source}')

    if args.command in ('organise', 'organize'):
        print('Jellyfin Music Toolkit — full library workflow', file=sys.stderr)
        print('Mode: APPLY (changes will be written)' if args.apply else 'Mode: PREVIEW (no files or tags will be changed)', file=sys.stderr)
        service = OrganiseService()
        result = service.run(
            args.source, args.target, apply=args.apply, copy=args.copy,
            metadata=not args.no_metadata, lyrics=not args.no_lyrics,
            artwork=not args.no_artwork, multi_disc=not args.no_disc_folders,
            progress=_progress,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False, default=_json_default))
        return 1 if result['summary']['organization_errors'] else 0

    scanner = LibraryScanner()
    tracks = scanner.scan(args.source)
    print(f'Scanned {len(tracks)} audio tracks.', file=sys.stderr)
    if args.command == 'scan':
        errors = sum(bool(t.metadata.get('error')) for t in tracks)
        print(f'Readable: {len(tracks)-errors} | Unreadable/empty: {errors}')
        return 0
    if args.command == 'organize-only':
        organizer = MusicOrganizer(args.source, args.target, args.copy, not args.no_disc_folders)
        plan = organizer.plan(tracks)
        db = ToolkitDB(default_state_dir())
        try:
            stats = organizer.execute(plan, db, dry_run=not args.apply, progress=lambda i, n, item: _progress('organize', i, n, item))
        finally:
            db.close()
        print(json.dumps(stats, indent=2))
        return 0
    if args.command == 'lyrics':
        stats = LyricsManager().download_missing(tracks, dry_run=not args.apply)
        print(json.dumps(stats, indent=2))
        return 0
    if args.command == 'metadata':
        stats = MusicBrainzEnricher().enrich_tracks(tracks, dry_run=not args.apply)
        print(json.dumps(stats, indent=2, ensure_ascii=False))
        return 0
    analyzer = LibraryAnalyzer()
    if args.command == 'validate':
        report = analyzer.validate(tracks)
        report['missing_artwork_albums'] = analyzer.artwork_report(tracks)
        print(json.dumps(report, indent=2))
        return 0
    if args.command == 'duplicates':
        print(json.dumps(analyzer.duplicates(tracks), indent=2))
        return 0
    if args.command == 'artwork':
        print(json.dumps(analyzer.download_missing_artwork(tracks, dry_run=not args.apply), indent=2))
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
