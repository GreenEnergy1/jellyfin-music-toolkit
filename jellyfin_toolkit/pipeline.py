"""High-level all-in-one library organization workflow."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .core import LibraryAnalyzer, LibraryScanner, LyricsManager, MusicOrganizer, ToolkitDB, default_state_dir
from .metadata import MusicBrainzEnricher


class OrganiseService:
    """Run metadata enrichment, lyrics, file organization and artwork as one job."""
    def __init__(self, scanner=None, enricher=None, lyrics=None, analyzer=None):
        self.scanner = scanner or LibraryScanner()
        self.enricher = enricher or MusicBrainzEnricher()
        self.lyrics = lyrics or LyricsManager()
        self.analyzer = analyzer or LibraryAnalyzer()

    def run(
        self,
        source: Path,
        target: Path | None = None,
        *,
        apply: bool = False,
        copy: bool = False,
        metadata: bool = True,
        lyrics: bool = True,
        artwork: bool = True,
        multi_disc: bool = True,
        progress: Callable[[str, int, int, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        source = source.expanduser().resolve()
        target = (target or source).expanduser().resolve()
        if not source.is_dir():
            raise ValueError(f'Source directory does not exist: {source}')

        def report(stage: str, current: int, total: int, item: dict[str, Any]):
            if progress:
                progress(stage, current, total, item)

        tracks = self.scanner.scan(source, exclude=[target] if source != target else [])
        result: dict[str, Any] = {
            'source': str(source), 'target': str(target), 'mode': 'apply' if apply else 'preview',
            'scanned': len(tracks), 'metadata': None, 'lyrics': None,
            'organization': None, 'artwork': None,
        }

        # Resolve tags first so both lyric search and destination naming use enriched values.
        if metadata:
            result['metadata'] = self.enricher.enrich_tracks(
                tracks, dry_run=not apply,
                progress=lambda i, n, item: report('metadata', i, n, item),
            )

        if lyrics:
            result['lyrics'] = self.lyrics.download_missing(
                tracks, dry_run=not apply,
                progress=lambda i, n, name: report('lyrics', i, n, {'name': name}),
            )

        organizer = MusicOrganizer(source, target, copy=copy, multi_disc=multi_disc)
        plan = organizer.plan(tracks)
        for i, item in enumerate(plan, 1):
            report('organize', i, len(plan), {
                'action': item['action'], 'source': str(item['source']),
                'destination': str(item['destination']) if item['destination'] else None,
                'reason': item['reason'],
            })
        db = ToolkitDB(default_state_dir())
        try:
            result['organization'] = organizer.execute(plan, db, dry_run=not apply)
        finally:
            db.close()

        if artwork:
            # After a real move/copy, inspect the destination library so covers land
            # beside the organized album rather than in the old source folders.
            artwork_tracks = self.scanner.scan(target) if apply else tracks
            result['artwork'] = self.analyzer.download_missing_artwork(artwork_tracks, dry_run=not apply)

        result['summary'] = {
            'tracks_scanned': len(tracks),
            'metadata_matched': (result['metadata'] or {}).get('matched', 0),
            'lyrics_found': (result['lyrics'] or {}).get('found', 0),
            'files_organized': (result['organization'] or {}).get('completed', 0),
            'organization_errors': (result['organization'] or {}).get('errors', 0),
            'artwork_downloaded': (result['artwork'] or {}).get('downloaded', 0),
        }
        return result
