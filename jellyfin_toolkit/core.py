from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Iterable

AUDIO_EXTENSIONS = {'.mp3', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wav', '.wma', '.aiff', '.alac', '.ape', '.wv'}
LYRIC_EXTENSIONS = {'.lrc', '.txt'}
IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}
STATE_DB = '.jellyfin_toolkit.sqlite3'


def sanitize_filename(value: Any, fallback: str = 'Unknown') -> str:
    text = str(value or '').strip()
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '-', text)
    text = re.sub(r'\s+', ' ', text)
    text = re.sub(r'-{2,}', '-', text).strip(' .-')
    return text or fallback


def first_tag(tags: Any, *keys: str) -> Any:
    if not tags:
        return None
    for key in keys:
        try:
            value = tags.get(key)
        except AttributeError:
            value = None
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            value = value[0] if value else None
        if value not in (None, ''):
            return str(value)
    return None


def parse_number(value: Any) -> int | None:
    if isinstance(value, (tuple, list)):
        value = value[0] if value else None
    match = re.match(r'^\s*(\d+)', str(value or ''))
    return int(match.group(1)) if match and int(match.group(1)) > 0 else None


def extract_metadata(path: Path) -> dict[str, Any]:
    """Read common tags through Mutagen, with conservative filename fallbacks."""
    try:
        import mutagen
    except ImportError as exc:
        raise RuntimeError('Mutagen is required. Install dependencies with: pip install -r requirements.txt') from exc

    meta: dict[str, Any] = {k: None for k in ('title', 'artist', 'albumartist', 'album', 'track', 'disc', 'year', 'mb_release_id', 'genre', 'tracktotal', 'disctotal', 'musicbrainz_recordingid', 'musicbrainz_releasegroupid', 'musicbrainz_artistid', 'musicbrainz_albumartistid')}
    meta['duration_ms'] = None
    meta['error'] = None
    try:
        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            meta['error'] = 'Unsupported or unreadable audio format'
            return meta
        tags = audio.tags or {}
        meta['title'] = first_tag(tags, 'title', '\xa9nam', 'TIT2')
        meta['artist'] = first_tag(tags, 'artist', '\xa9ART', 'TPE1')
        meta['albumartist'] = first_tag(tags, 'albumartist', 'album artist', 'aART', 'TPE2')
        meta['album'] = first_tag(tags, 'album', '\xa9alb', 'TALB')
        meta['track'] = parse_number(first_tag(tags, 'tracknumber', 'trkn', 'TRCK'))
        meta['disc'] = parse_number(first_tag(tags, 'discnumber', 'disk', 'TPOS'))
        meta['year'] = first_tag(tags, 'date', 'year', '\xa9day', 'TDRC', 'TYER')
        meta['mb_release_id'] = first_tag(tags, 'musicbrainz_albumid', 'MusicBrainz Album Id')
        # Some formats expose raw tags only in the non-easy object.
        if not meta['mb_release_id'] and getattr(audio, 'tags', None):
            meta['mb_release_id'] = first_tag(audio.tags, 'musicbrainz_albumid', 'MusicBrainz Album Id')
        meta['musicbrainz_recordingid'] = first_tag(audio.tags, 'musicbrainz_recordingid', 'MusicBrainz Recording Id')
        meta['musicbrainz_releasegroupid'] = first_tag(audio.tags, 'musicbrainz_releasegroupid', 'MusicBrainz Release Group Id')
        meta['musicbrainz_artistid'] = first_tag(audio.tags, 'musicbrainz_artistid', 'MusicBrainz Artist Id')
        meta['musicbrainz_albumartistid'] = first_tag(audio.tags, 'musicbrainz_albumartistid', 'MusicBrainz Album Artist Id')
        meta['genre'] = first_tag(tags, 'genre', 'TCON')
        meta['tracktotal'] = parse_number(first_tag(tags, 'tracktotal'))
        meta['disctotal'] = parse_number(first_tag(tags, 'disctotal'))
        if getattr(audio, 'info', None) and getattr(audio.info, 'length', None):
            meta['duration_ms'] = int(audio.info.length * 1000)
    except Exception as exc:
        meta['error'] = str(exc)
        return meta

    if not meta['title']:
        meta['title'] = re.sub(r'^(?:\d+[\s._-]+)+', '', path.stem).strip() or path.stem
    if not meta['artist']:
        meta['artist'] = 'Unknown Artist'
    if not meta['albumartist']:
        meta['albumartist'] = meta['artist']
    if not meta['album']:
        meta['album'] = f"{meta['title']} - Single"
        meta['album_fallback'] = True
    else:
        meta['album_fallback'] = False
    return meta


@dataclass
class Track:
    path: str
    size: int
    mtime: float
    metadata: dict[str, Any]


def default_state_dir() -> Path:
    """Return an OS-appropriate application data directory, outside music libraries."""
    try:
        from platformdirs import user_data_path
        return Path(user_data_path('JellyfinMusicToolkit', 'JellyfinMusicToolkit'))
    except ImportError:
        if os.name == 'nt':
            base = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local'))
        elif sys_platform() == 'darwin':
            base = Path.home() / 'Library' / 'Application Support'
        else:
            base = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share'))
        return base / 'JellyfinMusicToolkit'

def sys_platform() -> str:
    import sys
    return sys.platform


class ToolkitDB:
    def __init__(self, root: Path | None = None):
        root = root or default_state_dir()
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / STATE_DB
        self.conn = sqlite3.connect(self.path)
        self.conn.execute('''CREATE TABLE IF NOT EXISTS processed (
            path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime REAL NOT NULL,
            destination TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        self.conn.execute('''CREATE TABLE IF NOT EXISTS operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, action TEXT NOT NULL,
            source TEXT, destination TEXT, status TEXT NOT NULL,
            details TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
        self.conn.commit()

    def is_cached(self, path: Path) -> bool:
        try:
            st = path.stat()
            row = self.conn.execute('SELECT size, mtime, destination FROM processed WHERE path=?', (str(path.resolve()),)).fetchone()
            return bool(row and row[0] == st.st_size and row[1] == st.st_mtime and row[2] and Path(row[2]).exists())
        except OSError:
            return False

    def mark_processed(self, original: Path, current: Path, destination: Path) -> None:
        # Record the path that exists after the operation (fixes the old post-move stat bug).
        st = current.stat()
        self.conn.execute('''INSERT OR REPLACE INTO processed(path,size,mtime,destination,updated_at)
            VALUES(?,?,?,?,CURRENT_TIMESTAMP)''', (str(current.resolve()), st.st_size, st.st_mtime, str(destination.resolve())))
        self.conn.commit()

    def log(self, action: str, source: Path | None, destination: Path | None, status: str, details: str = '') -> None:
        self.conn.execute('INSERT INTO operations(action,source,destination,status,details) VALUES(?,?,?,?,?)',
                          (action, str(source) if source else None, str(destination) if destination else None, status, details))
        self.conn.commit()

    def history(self, limit: int = 100) -> list[tuple]:
        return self.conn.execute('SELECT id,action,source,destination,status,details,created_at FROM operations ORDER BY id DESC LIMIT ?', (limit,)).fetchall()

    def close(self) -> None:
        self.conn.close()


class LibraryScanner:
    def scan(self, root: Path, exclude: Iterable[Path] = ()) -> list[Track]:
        root = root.expanduser().resolve()
        excluded = [p.expanduser().resolve() for p in exclude]
        tracks: list[Track] = []
        for current, dirs, files in os.walk(root):
            current_path = Path(current).resolve()
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in {'_unreadable', '_empty_files'}
                       and not any((current_path / d).resolve() == x or x in (current_path / d).resolve().parents for x in excluded)]
            for name in files:
                path = current_path / name
                if path.suffix.lower() not in AUDIO_EXTENSIONS:
                    continue
                try:
                    st = path.stat()
                    metadata = extract_metadata(path) if st.st_size else {'error': 'Empty 0-byte file'}
                    tracks.append(Track(str(path), st.st_size, st.st_mtime, metadata))
                except OSError as exc:
                    tracks.append(Track(str(path), 0, 0, {'error': str(exc)}))
        return sorted(tracks, key=lambda t: t.path.casefold())


class MusicOrganizer:
    def __init__(self, source: Path, target: Path | None = None, copy: bool = False,
                 multi_disc: bool = True, isolate_unreadable: bool = True):
        self.source = source.expanduser().resolve()
        self.target = (target or source).expanduser().resolve()
        self.copy = copy
        self.multi_disc = multi_disc
        self.isolate_unreadable = isolate_unreadable
        if not self.source.is_dir():
            raise ValueError(f'Source directory does not exist: {self.source}')
        if self.source == self.target or self.source in self.target.parents:
            # In-place is supported; nested output is supported but excluded from scans.
            pass

    def destination_for(self, track: Track) -> Path:
        p = Path(track.path)
        m = track.metadata
        artist = sanitize_filename(m.get('albumartist') or m.get('artist'), 'Unknown Artist')
        album = sanitize_filename(m.get('album'), 'Unknown Album')
        title = sanitize_filename(m.get('title'), p.stem)
        number = m.get('track')
        filename = f'{number:02d} - {title}' if number else title
        folder = self.target / artist / album
        disc = m.get('disc')
        if self.multi_disc and disc and disc > 1:
            folder /= f'Disc {disc:02d}'
        return folder / f'{filename}{p.suffix.lower()}'

    @staticmethod
    def unique_path(dest: Path, source: Path) -> Path:
        if not dest.exists() or (source.exists() and dest.resolve() == source.resolve()):
            return dest
        i = 1
        while True:
            candidate = dest.with_name(f'{dest.stem} ({i}){dest.suffix}')
            if not candidate.exists():
                return candidate
            i += 1

    def plan(self, tracks: list[Track]) -> list[dict[str, Any]]:
        plan = []
        reserved: set[Path] = set()
        for track in tracks:
            src = Path(track.path)
            if track.metadata.get('error'):
                if self.isolate_unreadable:
                    dest = self.unique_path(self.target / '_unreadable' / src.name, src)
                    base = dest; suffix_index = 1
                    while dest in reserved:
                        dest = base.with_name(f'{base.stem} ({suffix_index}){base.suffix}'); suffix_index += 1
                    reserved.add(dest)
                    plan.append({'action': 'isolate', 'source': src, 'destination': dest, 'reason': track.metadata['error']})
                else:
                    plan.append({'action': 'skip', 'source': src, 'destination': None, 'reason': track.metadata['error']})
                continue
            dest = self.unique_path(self.destination_for(track), src)
            base = dest; suffix_index = 1
            while dest in reserved:
                dest = base.with_name(f'{base.stem} ({suffix_index}){base.suffix}'); suffix_index += 1
            reserved.add(dest)
            plan.append({'action': 'copy' if self.copy else 'move', 'source': src, 'destination': dest, 'reason': ''})
        return plan

    def execute(self, plan: list[dict[str, Any]], db: ToolkitDB, dry_run: bool = True,
                progress: Callable[[int, int, dict[str, Any]], None] | None = None) -> dict[str, int]:
        stats = {'planned': len(plan), 'completed': 0, 'skipped': 0, 'cached': 0, 'errors': 0}
        for index, item in enumerate(plan, 1):
            src, dest, action = item['source'], item['destination'], item['action']
            if action == 'skip':
                stats['skipped'] += 1
            elif not dry_run and src.exists() and db.is_cached(src):
                stats['cached'] += 1
            elif dry_run:
                stats['completed'] += 1
            else:
                try:
                    assert dest is not None
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if src.resolve() == dest.resolve():
                        pass
                    elif action == 'copy':
                        shutil.copy2(src, dest)
                    else:
                        shutil.move(str(src), str(dest))
                    # Pair same-folder sidecar lyrics and preserve their extension.
                    for ext in LYRIC_EXTENSIONS:
                        lyric_src = src.with_suffix(ext)
                        if lyric_src.exists():
                            lyric_dest = dest.with_suffix(ext)
                            if not lyric_dest.exists():
                                if action == 'copy': shutil.copy2(lyric_src, lyric_dest)
                                else: shutil.move(str(lyric_src), str(lyric_dest))
                    current = dest if action != 'copy' else src
                    db.mark_processed(src, current, dest)
                    db.log(action, src, dest, 'success')
                    stats['completed'] += 1
                except Exception as exc:
                    db.log(action, src, dest, 'error', str(exc))
                    stats['errors'] += 1
            if progress:
                progress(index, len(plan), item)
        return stats


class LyricsManager:
    API = 'https://lrclib.net/api/get'
    def __init__(self, min_interval: float = 0.8, timeout: int = 15):
        self.min_interval = min_interval
        self.timeout = timeout
        self._last_request = 0.0

    def fetch(self, title: str, artist: str) -> tuple[str | None, str | None]:
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError('Requests is required. Install dependencies with: pip install -r requirements.txt') from exc
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0: time.sleep(wait)
        for attempt in range(3):
            try:
                response = requests.get(self.API, params={'track_name': title, 'artist_name': artist}, timeout=self.timeout,
                                        headers={'User-Agent': 'JellyfinMusicToolkit/0.1 (local library manager)'})
                self._last_request = time.monotonic()
                if response.status_code == 404: return None, None
                if response.status_code == 429 or response.status_code >= 500:
                    time.sleep(1.5 * (attempt + 1)); continue
                response.raise_for_status()
                data = response.json()
                if data.get('syncedLyrics'): return data['syncedLyrics'], '.lrc'
                if data.get('plainLyrics'): return data['plainLyrics'], '.txt'
                return None, None
            except Exception:
                if attempt == 2: raise
                time.sleep(1.0 * (attempt + 1))
        return None, None

    def download_missing(self, tracks: list[Track], dry_run: bool = True,
                         progress: Callable[[int, int, str], None] | None = None) -> dict[str, int]:
        stats = {'found': 0, 'missing': 0, 'skipped': 0, 'errors': 0}
        candidates = [t for t in tracks if not t.metadata.get('error')]
        for i, track in enumerate(candidates, 1):
            path = Path(track.path)
            if path.with_suffix('.lrc').exists() or path.with_suffix('.txt').exists():
                stats['skipped'] += 1
            else:
                try:
                    lyrics, ext = self.fetch(track.metadata.get('title') or path.stem, track.metadata.get('artist') or '')
                    if lyrics and ext:
                        stats['found'] += 1
                        if not dry_run:
                            path.with_suffix(ext).write_text(lyrics.rstrip() + '\n', encoding='utf-8')
                    else: stats['missing'] += 1
                except Exception:
                    stats['errors'] += 1
            if progress: progress(i, len(candidates), path.name)
        return stats


class LibraryAnalyzer:
    def validate(self, tracks: list[Track]) -> dict[str, Any]:
        issues = []
        for t in tracks:
            m = t.metadata
            if m.get('error'): issues.append({'path': t.path, 'issue': m['error']}); continue
            for key in ('title', 'artist', 'album'):
                if not m.get(key) or str(m[key]).startswith('Unknown'):
                    issues.append({'path': t.path, 'issue': f'Missing or fallback {key}'})
            if not m.get('track'): issues.append({'path': t.path, 'issue': 'Missing track number'})
        return {'tracks': len(tracks), 'issues': issues}

    def duplicates(self, tracks: list[Track], progress: Callable[[int, int], None] | None = None) -> list[list[str]]:
        by_hash: dict[str, list[str]] = {}
        valid = [t for t in tracks if not t.metadata.get('error')]
        for i, track in enumerate(valid, 1):
            digest = hashlib.sha256()
            try:
                with open(track.path, 'rb') as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b''): digest.update(chunk)
                by_hash.setdefault(digest.hexdigest(), []).append(track.path)
            except OSError:
                pass
            if progress: progress(i, len(valid))
        return [paths for paths in by_hash.values() if len(paths) > 1]

    def artwork_report(self, tracks: list[Track]) -> list[str]:
        missing = []
        seen = set()
        for t in tracks:
            p = Path(t.path)
            album_dir = p.parent
            if album_dir in seen: continue
            seen.add(album_dir)
            if not any((album_dir / f'cover{ext}').exists() or (album_dir / f'folder{ext}').exists() for ext in IMAGE_EXTENSIONS):
                if not any(x.suffix.lower() in IMAGE_EXTENSIONS for x in album_dir.iterdir() if x.is_file()):
                    missing.append(str(album_dir))
        return missing

    def download_missing_artwork(self, tracks: list[Track], dry_run: bool = True) -> dict[str, int]:
        """Fetch front covers from Cover Art Archive when a MusicBrainz release ID is tagged."""
        try:
            import requests
        except ImportError as exc:
            raise RuntimeError('Requests is required. Install dependencies with: pip install -r requirements.txt') from exc
        stats = {'found': 0, 'downloaded': 0, 'no_release_id': 0, 'not_available': 0, 'errors': 0}
        seen: set[Path] = set()
        for track in tracks:
            album_dir = Path(track.path).parent
            if album_dir in seen: continue
            seen.add(album_dir)
            if any(x.suffix.lower() in IMAGE_EXTENSIONS for x in album_dir.iterdir() if x.is_file()):
                continue
            release_id = track.metadata.get('mb_release_id') or track.metadata.get('musicbrainz_albumid')
            if not release_id:
                stats['no_release_id'] += 1
                continue
            stats['found'] += 1
            if dry_run: continue
            try:
                url = f'https://coverartarchive.org/release/{release_id}/front-500'
                response = requests.get(url, timeout=20, headers={'User-Agent': 'JellyfinMusicToolkit/0.1'})
                if response.status_code == 404:
                    stats['not_available'] += 1
                    continue
                response.raise_for_status()
                album_dir.mkdir(parents=True, exist_ok=True)
                (album_dir / 'cover.jpg').write_bytes(response.content)
                stats['downloaded'] += 1
            except Exception:
                stats['errors'] += 1
        return stats
