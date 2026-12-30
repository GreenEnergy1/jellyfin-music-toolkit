"""MusicBrainz-backed metadata identification and conservative tag completion."""
from __future__ import annotations

import difflib
import re
import time
import json
import sqlite3
import os
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Any

import requests

API = 'https://musicbrainz.org/ws/2'
USER_AGENT = f"JellyfinMusicToolkit/0.2.0 ({os.environ.get('JFT_CONTACT', 'local music-library manager')})"


def _norm(value: Any) -> str:
    value = str(value or '').casefold()
    value = re.sub(r'[^\w]+', ' ', value, flags=re.UNICODE)
    return ' '.join(value.split())


def _credit(credits: list[dict[str, Any]] | None) -> str | None:
    if not credits:
        return None
    parts: list[str] = []
    for item in credits:
        parts.append(str(item.get('name') or item.get('artist', {}).get('name') or ''))
        parts.append(str(item.get('joinphrase') or ''))
    value = ''.join(parts).strip()
    return value or None


def _artist_ids(credits: list[dict[str, Any]] | None) -> str | None:
    return ';'.join(x.get('artist', {}).get('id', '') for x in credits or [] if x.get('artist', {}).get('id')) or None


def _sort_credit(credits: list[dict[str, Any]] | None) -> str | None:
    if not credits:
        return None
    parts: list[str] = []
    for item in credits:
        artist = item.get('artist') or {}
        parts.append(str(artist.get('sort-name') or item.get('name') or artist.get('name') or ''))
        parts.append(str(item.get('joinphrase') or ''))
    value = ''.join(parts).strip()
    return value or None


@dataclass
class MatchResult:
    matched: bool
    criteria_matched: int
    criteria: list[str]
    score: float
    metadata: dict[str, Any] | None = None
    reason: str = ''


class MusicBrainzClient:
    """Public MusicBrainz client respecting the one-request-per-second limit."""
    def __init__(self, timeout: int = 20, min_interval: float = 1.05, session: requests.Session | None = None, cache_ttl_days: int = 180):
        self.timeout = timeout
        self.min_interval = min_interval
        self.session = session or requests.Session()
        self.session.headers.update({'User-Agent': USER_AGENT, 'Accept': 'application/json'})
        self._last_request = 0.0
        self._search_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self._release_cache: dict[str, dict[str, Any]] = {}
        from .core import default_state_dir
        self.cache_path = default_state_dir() / 'musicbrainz-cache.sqlite3'
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_ttl = timedelta(days=cache_ttl_days)
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS responses (cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, fetched_at TEXT NOT NULL)')

    def _cached(self, key: str) -> dict[str, Any] | None:
        with sqlite3.connect(self.cache_path) as conn:
            row = conn.execute('SELECT payload, fetched_at FROM responses WHERE cache_key=?', (key,)).fetchone()
        if not row:
            return None
        try:
            fetched = datetime.fromisoformat(row[1])
            if datetime.now(timezone.utc) - fetched > self.cache_ttl:
                return None
            return json.loads(row[0])
        except (ValueError, TypeError, json.JSONDecodeError):
            return None

    def _store(self, key: str, payload: dict[str, Any]) -> None:
        with sqlite3.connect(self.cache_path) as conn:
            conn.execute('INSERT OR REPLACE INTO responses(cache_key,payload,fetched_at) VALUES(?,?,?)',
                         (key, json.dumps(payload, ensure_ascii=False), datetime.now(timezone.utc).isoformat()))

    def get(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        last_error = None
        for attempt in range(3):
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                response = self.session.get(f'{API}/{resource}', params={**params, 'fmt': 'json'}, timeout=self.timeout)
                self._last_request = time.monotonic()
                if response.status_code in (429, 503, 502, 504):
                    last_error = RuntimeError(f'MusicBrainz returned HTTP {response.status_code}')
                    if attempt < 2:
                        time.sleep(2.0 * (attempt + 1))
                        continue
                    raise last_error
                response.raise_for_status()
                return response.json()
            except requests.RequestException as exc:
                self._last_request = time.monotonic()
                last_error = exc
                if attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f'MusicBrainz request failed: {last_error}')

    def search_recordings(self, title: str, artist: str | None = None) -> list[dict[str, Any]]:
        key = (_norm(title), _norm(artist))
        if key in self._search_cache:
            return self._search_cache[key]
        cache_key = 'search:' + '|'.join(key)
        cached = self._cached(cache_key)
        if cached is not None:
            self._search_cache[key] = cached.get('recordings', [])
            return self._search_cache[key]
        # Search syntax is parameterized by requests; quote values for Lucene.
        q_title = str(title).replace('\\', ' ').replace('"', ' ')
        query = f'recording:"{q_title}"'
        if artist:
            q_artist = str(artist).replace('\\', ' ').replace('"', ' ')
            query += f' AND artist:"{q_artist}"'
        data = self.get('recording', {'query': query, 'limit': 15})
        self._store(cache_key, data)
        self._search_cache[key] = data.get('recordings', [])
        return self._search_cache[key]

    def lookup_release(self, release_id: str) -> dict[str, Any]:
        if release_id not in self._release_cache:
            cache_key = 'release:' + release_id
            cached = self._cached(cache_key)
            if cached is not None:
                self._release_cache[release_id] = cached
            else:
                data = self.get(f'release/{release_id}', {
                    'inc': 'recordings+artists+labels+release-groups+artist-credits+media+genres+isrcs+recording-rels+release-rels+release-group-rels+work-rels'
                })
                self._store(cache_key, data)
                self._release_cache[release_id] = data
        return self._release_cache[release_id]


class MetadataTagWriter:
    """Fill absent tags only. Existing user-supplied values are never overwritten."""
    TAG_MAP = {
        'title': 'title', 'artist': 'artist', 'albumartist': 'albumartist', 'album': 'album',
        'artistsort': 'artistsort', 'albumartistsort': 'albumartistsort',
        'date': 'date', 'originaldate': 'originaldate', 'genre': 'genre',
        'tracknumber': 'tracknumber', 'tracktotal': 'tracktotal',
        'discnumber': 'discnumber', 'disctotal': 'disctotal',
        'musicbrainz_trackid': 'musicbrainz_trackid',
        'musicbrainz_recordingid': 'musicbrainz_recordingid',
        'musicbrainz_albumid': 'musicbrainz_albumid',
        'musicbrainz_releasegroupid': 'musicbrainz_releasegroupid',
        'musicbrainz_artistid': 'musicbrainz_artistid',
        'musicbrainz_albumartistid': 'musicbrainz_albumartistid',
        'isrc': 'isrc', 'barcode': 'barcode', 'catalognumber': 'catalognumber',
        'label': 'organization', 'language': 'language', 'script': 'script',
        'releasecountry': 'releasecountry', 'releasestatus': 'releasestatus',
        'releasetype': 'releasetype', 'media': 'media', 'comment': 'comment',
        'packaging': 'packaging', 'asin': 'asin', 'quality': 'quality',
        'composer': 'composer', 'lyricist': 'lyricist', 'conductor': 'conductor',
        'performer': 'performer', 'producer': 'producer', 'engineer': 'engineer',
        'remixer': 'remixer', 'arranger': 'arranger', 'mixer': 'mixer',
        'mastering': 'mastering', 'writer': 'writer', 'publisher': 'publisher',
    }

    def write_missing(self, path, metadata: dict[str, Any]) -> dict[str, Any]:
        import mutagen
        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            return {'written': [], 'unsupported': ['unreadable audio']}
        if audio.tags is None:
            audio.add_tags()
        written: list[str] = []
        unsupported: list[str] = []
        for source_key, tag_key in self.TAG_MAP.items():
            value = metadata.get(source_key)
            if value in (None, '', []):
                continue
            try:
                current = audio.get(tag_key)
                if current and any(str(x).strip() and str(x).strip().casefold() not in {'unknown', 'unknown artist', 'unknown album', 'none', 'n/a'} for x in current):
                    continue
                values = value if isinstance(value, list) else [value]
                audio[tag_key] = [str(x) for x in values if x not in (None, '')]
                written.append(source_key)
            except Exception:
                unsupported.append(source_key)
        if written:
            audio.save()
        return {'written': written, 'unsupported': unsupported}


class MusicBrainzEnricher:
    """Identify tracks conservatively and fill missing tags from a matched release."""
    def __init__(self, client: MusicBrainzClient | None = None, writer: MetadataTagWriter | None = None):
        self.client = client or MusicBrainzClient()
        self.writer = writer or MetadataTagWriter()

    @staticmethod
    def _similar(a: Any, b: Any, threshold: float = 0.90) -> bool:
        left, right = _norm(a), _norm(b)
        if not left or not right:
            return False
        return left == right or difflib.SequenceMatcher(None, left, right).ratio() >= threshold

    def _candidate_score(self, candidate: dict[str, Any], current: dict[str, Any]) -> tuple[int, list[str], float]:
        criteria: list[str] = []
        title = candidate.get('title')
        artist = _credit(candidate.get('artist-credit'))
        if self._similar(title, current.get('title')):
            criteria.append('title')
        current_artist = current.get('artist') or current.get('albumartist')
        if self._similar(artist, current_artist):
            criteria.append('artist')
        duration = candidate.get('length')
        current_duration = current.get('duration_ms')
        if duration and current_duration:
            delta = abs(int(duration) - int(current_duration))
            if delta <= max(3000, int(current_duration * 0.03)):
                criteria.append('duration')
        releases = candidate.get('releases') or []
        current_album = current.get('album')
        if current_album and not current.get('album_fallback') and not str(current_album).startswith('Unknown'):
            if any(self._similar(r.get('title'), current_album) for r in releases):
                criteria.append('album')
        score = len(criteria) / 4.0
        return len(criteria), criteria, score

    def _release_choice(self, recording: dict[str, Any], current: dict[str, Any]) -> dict[str, Any] | None:
        releases = recording.get('releases') or []
        if not releases:
            return None
        album = current.get('album')
        exact = [r for r in releases if album and not current.get('album_fallback') and self._similar(r.get('title'), album)]
        if album and not current.get('album_fallback') and not str(album).startswith('Unknown') and not exact:
            return None
        pool = exact or releases
        # Prefer official releases, then dated releases, without inventing a preferred edition.
        pool = sorted(pool, key=lambda r: (r.get('status') != 'Official', not bool(r.get('date')), r.get('date') or '9999'))
        return pool[0]

    def _release_metadata(self, recording: dict[str, Any], release: dict[str, Any]) -> dict[str, Any]:
        rg = release.get('release-group') or {}
        release_credit = release.get('artist-credit') or recording.get('artist-credit') or []
        recording_credit = recording.get('artist-credit') or release_credit
        media = release.get('media') or []
        track_data = None
        disc_number = None
        for medium_index, medium in enumerate(media, 1):
            for track_index, track in enumerate(medium.get('tracks') or [], 1):
                rec = track.get('recording') or {}
                if rec.get('id') == recording.get('id') or self._similar(rec.get('title'), recording.get('title')):
                    track_data = track
                    disc_number = medium.get('position') or medium_index
                    break
            if track_data:
                break
        labels = release.get('label-info') or []
        label_names = [x.get('label', {}).get('name') for x in labels if x.get('label', {}).get('name')]
        catalog_numbers = [x.get('catalog-number') for x in labels if x.get('catalog-number')]
        genres = release.get('genres') or recording.get('genres') or rg.get('genres') or []
        genre_names = [g.get('name') for g in genres if g.get('name')]
        track = (track_data or {}).get('number')
        track_position = (track_data or {}).get('position')
        track_count = len((next((m.get('tracks', []) for m in media if track_data in (m.get('tracks') or [])), []))) if track_data else None
        total_discs = len(media) or None
        date = release.get('date')
        original_date = rg.get('first-release-date') or date
        artist_names = _credit(recording_credit)
        album_artist = _credit(release_credit)
        artist_sort = _sort_credit(recording_credit)
        album_artist_sort = _sort_credit(release_credit)
        rec_ids = _artist_ids(recording_credit)
        album_artist_ids = _artist_ids(release_credit)
        recording_detail = (track_data or {}).get('recording') or {}
        isrcs = recording.get('isrcs') or recording_detail.get('isrcs') or []
        relations = list(release.get('relations') or [])
        if track_data:
            relations.extend(((track_data.get('recording') or {}).get('relations') or []))
        contributors: dict[str, list[str]] = {}
        relation_map = {
            'composer': 'composer', 'lyricist': 'lyricist', 'conductor': 'conductor',
            'performer': 'performer', 'producer': 'producer', 'engineer': 'engineer',
            'remixer': 'remixer', 'arranger': 'arranger', 'mix': 'mixer',
            'mastering': 'mastering', 'writer': 'writer', 'publisher': 'publisher',
        }
        for relation in relations:
            target = relation.get('artist') or relation.get('work') or relation.get('label') or {}
            name = target.get('name')
            key = relation_map.get(str(relation.get('type') or '').casefold())
            if key and name:
                contributors.setdefault(key, []).append(name)
        return {
            'title': recording.get('title'), 'artist': artist_names, 'albumartist': album_artist,
            'artistsort': artist_sort, 'albumartistsort': album_artist_sort,
            'album': release.get('title'), 'date': date, 'originaldate': original_date,
            'year': (date or '')[:4] or None, 'genre': genre_names,
            'tracknumber': track or track_position, 'tracktotal': track_count,
            'discnumber': disc_number, 'disctotal': total_discs,
            'musicbrainz_trackid': (track_data or {}).get('id'),
            'musicbrainz_recordingid': recording.get('id'),
            'musicbrainz_albumid': release.get('id'),
            'musicbrainz_releasegroupid': rg.get('id'),
            'musicbrainz_artistid': rec_ids, 'musicbrainz_albumartistid': album_artist_ids,
            'isrc': isrcs, 'barcode': release.get('barcode'),
            'catalognumber': catalog_numbers, 'label': label_names,
            'language': release.get('text-representation', {}).get('language'),
            'script': release.get('text-representation', {}).get('script'),
            'releasecountry': release.get('country'), 'releasestatus': release.get('status'),
            'releasetype': (rg.get('primary-type') or '') + ((' / ' + ', '.join(rg.get('secondary-types', []))) if rg.get('secondary-types') else ''),
            'media': [m.get('format') for m in media if m.get('format')],
            'packaging': release.get('packaging'), 'asin': release.get('asin'),
            'quality': release.get('quality'),
            'comment': recording.get('disambiguation') or release.get('disambiguation'),
            **{key: list(dict.fromkeys(values)) for key, values in contributors.items()},
            'publisher': list(dict.fromkeys((contributors.get('publisher', []) + label_names))),
        }

    def enrich_one(self, track, dry_run: bool = True) -> dict[str, Any]:
        from pathlib import Path
        path = Path(track.path)
        current = track.metadata
        title = current.get('title') or path.stem
        artist = current.get('artist') or current.get('albumartist')
        if not artist or str(artist).startswith('Unknown'):
            artist = None
        try:
            candidates = self.client.search_recordings(title, artist)
            ranked = []
            for candidate in candidates:
                count, criteria, score = self._candidate_score(candidate, current)
                # Require title plus at least one independent corroborating signal.
                candidate_artist = _credit(candidate.get('artist-credit'))
                current_artist = current.get('artist') or current.get('albumartist')
                if current_artist and not str(current_artist).startswith('Unknown') and candidate_artist:
                    if difflib.SequenceMatcher(None, _norm(candidate_artist), _norm(current_artist)).ratio() < 0.80:
                        continue
                if count >= 2 and 'title' in criteria:
                    ranked.append((count, score, candidate, criteria))
            if not ranked:
                return {'status': 'unmatched', 'reason': 'No MusicBrainz result passed the two-criteria threshold (title plus another independent signal)', 'path': str(path)}
            ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
            if len(ranked) > 1 and ranked[0][0:2] == ranked[1][0:2] and ranked[0][2].get('id') != ranked[1][2].get('id'):
                # Do not guess between equally strong recordings.
                return {'status': 'ambiguous', 'reason': 'Multiple recordings have the same match strength', 'path': str(path)}
            _, _, recording, criteria = ranked[0]
            release_choice = self._release_choice(recording, current)
            if not release_choice:
                return {'status': 'matched_no_release', 'criteria': criteria, 'path': str(path)}
            release = self.client.lookup_release(release_choice['id'])
            enriched = self._release_metadata(recording, release)
            # Existing valid values always win; MusicBrainz fills blanks and fallback placeholders only.
            merged = dict(current)
            for key, value in enriched.items():
                old = merged.get(key)
                missing = old in (None, '', [], 'Unknown Artist', 'Unknown Album') or (isinstance(old, str) and old.startswith('Unknown')) or (key == 'album' and current.get('album_fallback'))
                if missing and value not in (None, '', []):
                    merged[key] = value
            write_result = {'written': [], 'unsupported': []}
            if not dry_run:
                write_result = self.writer.write_missing(path, enriched)
            # Keep the organizer's legacy field names synchronized with the enriched tags.
            if merged.get('tracknumber') and not merged.get('track'):
                try: merged['track'] = int(str(merged['tracknumber']).split('/')[0])
                except (TypeError, ValueError): pass
            if merged.get('discnumber') and not merged.get('disc'):
                try: merged['disc'] = int(str(merged['discnumber']).split('/')[0])
                except (TypeError, ValueError): pass
            if merged.get('album') and current.get('album_fallback'):
                merged['album_fallback'] = False
            if merged.get('musicbrainz_albumid') and not merged.get('mb_release_id'):
                merged['mb_release_id'] = merged['musicbrainz_albumid']
            track.metadata.update(merged)
            return {'status': 'matched', 'criteria': criteria, 'criteria_count': len(criteria),
                    'metadata': enriched, 'written': write_result['written'],
                    'unsupported': write_result['unsupported'], 'path': str(path)}
        except Exception as exc:
            return {'status': 'error', 'reason': str(exc), 'path': str(path)}

    def enrich_tracks(self, tracks, dry_run: bool = True, progress=None) -> dict[str, Any]:
        stats: dict[str, Any] = {'matched': 0, 'unmatched': 0, 'ambiguous': 0, 'errors': 0, 'tags_written': 0, 'results': []}
        for index, track in enumerate(tracks, 1):
            if track.metadata.get('error'):
                stats['unmatched'] += 1
                result = {'status': 'unmatched', 'reason': track.metadata['error'], 'path': track.path}
            else:
                result = self.enrich_one(track, dry_run=dry_run)
                status = result['status']
                if status == 'matched':
                    stats['matched'] += 1
                    stats['tags_written'] += len(result.get('written', []))
                elif status == 'ambiguous': stats['ambiguous'] += 1
                elif status == 'error': stats['errors'] += 1
                else: stats['unmatched'] += 1
            stats['results'].append(result)
            if progress: progress(index, len(tracks), result)
        return stats
