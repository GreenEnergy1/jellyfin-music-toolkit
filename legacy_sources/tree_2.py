#!/usr/bin/env python3
"""
Jellyfin Music Library Organizer (with Persistent State)
--------------------------------------------------------
A tool to scan audio tracks, extract embedded metadata, and organize them into
Jellyfin's official music library folder structure:
    Music/
      └── {Artist}/
           └── {Album}/
                ├── [Disc 01/]
                ├── 01 - Track Title.ext
                └── 01 - Track Title.lrc
"""

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Any

# Ensure UTF-8 output on Windows terminals
if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
        sys.stderr.reconfigure(encoding='utf-8', errors='backslashreplace')
    except Exception:
        pass

try:
    import mutagen
    from mutagen.easyid3 import EasyID3
    from mutagen.flac import FLAC
    from mutagen.mp4 import MP4
    from mutagen.id3 import ID3
except ImportError:
    print("Error: 'mutagen' library is required. Install it using: pip install mutagen", file=sys.stderr)
    sys.exit(1)

AUDIO_EXTENSIONS = {'.mp3', '.flac', '.m4a', '.aac', '.ogg', '.opus', '.wav', '.wma', '.aiff', '.alac'}
LYRIC_EXTENSIONS = {'.lrc', '.txt'}
STATE_FILE_NAME = ".jellyfin_organizer_state.json"


def sanitize_filename(name: str) -> str:
    """Sanitize string for cross-platform filesystem compatibility."""
    if not name:
        return "Unknown"
    name = re.sub(r'[/\\:*?"<>|]', '-', str(name))
    name = re.sub(r'\s+', ' ', name)
    name = re.sub(r'-+', '-', name)
    name = name.strip('. -')
    return name if name else "Unknown"


def parse_numeric(val: Any) -> Optional[int]:
    """Extract integer from tags like '03', '3/12', (3, 12), etc."""
    if val is None:
        return None
    if isinstance(val, (tuple, list)):
        val = val[0] if len(val) > 0 else None
    if val is None:
        return None
    val_str = str(val).strip()
    match = re.match(r'^(\d+)', val_str)
    if match:
        num = int(match.group(1))
        return num if num > 0 else None
    return None


def extract_metadata(file_path: Path) -> Dict[str, Any]:
    """Extract standard music metadata from audio file using Mutagen."""
    meta = {
        'artist': None,
        'albumartist': None,
        'album': None,
        'title': None,
        'track': None,
        'disc': None,
        'year': None,
        'error': None
    }

    if file_path.stat().st_size == 0:
        meta['error'] = 'Empty 0-byte file'
        return meta

    try:
        audio = mutagen.File(str(file_path))
        if audio is None:
            meta['error'] = 'Unsupported or unreadable audio format'
            return meta

        if isinstance(audio, mutagen.flac.FLAC) or hasattr(audio, 'tags') and isinstance(audio.tags, mutagen.flac.VCFLACDict):
            tags = audio.tags or {}
            meta['title'] = tags.get('title', [None])[0]
            meta['artist'] = tags.get('artist', [None])[0]
            meta['albumartist'] = tags.get('albumartist', [None])[0]
            meta['album'] = tags.get('album', [None])[0]
            meta['track'] = parse_numeric(tags.get('tracknumber', [None])[0])
            meta['disc'] = parse_numeric(tags.get('discnumber', [None])[0])
            meta['year'] = tags.get('date', [None])[0]

        elif isinstance(audio, mutagen.mp4.MP4):
            tags = audio.tags or {}
            meta['title'] = tags.get('\xa9nam', [None])[0]
            meta['artist'] = tags.get('\xa9ART', [None])[0]
            meta['albumartist'] = tags.get('aART', [None])[0]
            meta['album'] = tags.get('\xa9alb', [None])[0]
            trkn = tags.get('trkn', [(None, None)])[0]
            meta['track'] = parse_numeric(trkn[0] if isinstance(trkn, tuple) else trkn)
            disk = tags.get('disk', [(None, None)])[0]
            meta['disc'] = parse_numeric(disk[0] if isinstance(disk, tuple) else disk)
            meta['year'] = tags.get('\xa9day', [None])[0]

        else:
            try:
                ez = mutagen.File(str(file_path), easy=True)
                if ez and ez.tags:
                    meta['title'] = ez.tags.get('title', [None])[0]
                    meta['artist'] = ez.tags.get('artist', [None])[0]
                    meta['albumartist'] = ez.tags.get('albumartist', [None])[0]
                    meta['album'] = ez.tags.get('album', [None])[0]
                    meta['track'] = parse_numeric(ez.tags.get('tracknumber', [None])[0])
                    meta['disc'] = parse_numeric(ez.tags.get('discnumber', [None])[0])
                    meta['year'] = ez.tags.get('date', [None])[0]
            except Exception:
                pass

            if hasattr(audio, 'tags') and audio.tags:
                t = audio.tags
                if not meta['title']:
                    if 'TIT2' in t: meta['title'] = str(t['TIT2'])
                    elif 'TITLE' in t: meta['title'] = str(t['TITLE'][0] if isinstance(t['TITLE'], list) else t['TITLE'])
                if not meta['artist']:
                    if 'TPE1' in t: meta['artist'] = str(t['TPE1'])
                    elif 'ARTIST' in t: meta['artist'] = str(t['ARTIST'][0] if isinstance(t['ARTIST'], list) else t['ARTIST'])
                if not meta['albumartist']:
                    if 'TPE2' in t: meta['albumartist'] = str(t['TPE2'])
                    elif 'ALBUMARTIST' in t: meta['albumartist'] = str(t['ALBUMARTIST'][0] if isinstance(t['ALBUMARTIST'], list) else t['ALBUMARTIST'])
                if not meta['album']:
                    if 'TALB' in t: meta['album'] = str(t['TALB'])
                    elif 'ALBUM' in t: meta['album'] = str(t['ALBUM'][0] if isinstance(t['ALBUM'], list) else t['ALBUM'])
                if not meta['track']:
                    if 'TRCK' in t: meta['track'] = parse_numeric(t['TRCK'])
                    elif 'TRACKNUMBER' in t: meta['track'] = parse_numeric(t['TRACKNUMBER'])
                if not meta['disc']:
                    if 'TPOS' in t: meta['disc'] = parse_numeric(t['TPOS'])
                    elif 'DISCNUMBER' in t: meta['disc'] = parse_numeric(t['DISCNUMBER'])
                if not meta['year']:
                    if 'TDRC' in t: meta['year'] = str(t['TDRC'])
                    elif 'TYER' in t: meta['year'] = str(t['TYER'])
                    elif 'DATE' in t: meta['year'] = str(t['DATE'])

    except Exception as e:
        meta['error'] = str(e)

    if not meta['title']:
        clean_stem = re.sub(r'^(?:\d+[\s._-]+)+', '', file_path.stem).strip()
        meta['title'] = clean_stem if clean_stem else file_path.stem

    if not meta['artist']:
        meta['artist'] = "Unknown Artist"

    if not meta['album']:
        meta['album'] = f"{meta['title']} - Single"

    return meta


class JellyfinMusicOrganizer:
    def __init__(
        self,
        source_dir: Path,
        target_dir: Optional[Path] = None,
        copy_mode: bool = False,
        dry_run: bool = False,
        multi_disc_subfolders: bool = True,
        isolate_unreadable: bool = True,
        clean_empty_dirs: bool = True,
        force: bool = False,
        verbose: bool = False
    ):
        self.source_dir = source_dir.resolve()
        self.target_dir = (target_dir or source_dir).resolve()
        self.copy_mode = copy_mode
        self.dry_run = dry_run
        self.multi_disc_subfolders = multi_disc_subfolders
        self.isolate_unreadable = isolate_unreadable
        self.clean_empty_dirs = clean_empty_dirs
        self.force = force
        self.verbose = verbose

        self.state_file = self.target_dir / STATE_FILE_NAME
        self.state = self._load_state()

        self.stats = {
            'scanned_audio': 0,
            'cached_audio': 0,
            'organized_audio': 0,
            'organized_lyrics': 0,
            'unreadable_files': 0,
            'skipped_files': 0,
            'errors': []
        }

    def _load_state(self) -> Dict[str, Dict[str, Any]]:
        """Load state database from disk."""
        if self.force or not self.state_file.exists():
            return {}
        try:
            with open(self.state_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_state(self):
        """Save state database to disk."""
        if self.dry_run:
            return
        try:
            with open(self.state_file, 'w', encoding='utf-8') as f:
                json.dump(self.state, f, indent=2)
        except Exception as e:
            print(f"[WARN] Could not write state file: {e}", file=sys.stderr)

    def is_cached(self, file_path: Path) -> bool:
        """Check if file has already been processed and remains unchanged."""
        key = str(file_path.resolve())
        if key not in self.state:
            return False
        
        try:
            stat = file_path.stat()
            cached_info = self.state[key]
            return (cached_info.get('mtime') == stat.st_mtime and 
                    cached_info.get('size') == stat.st_size)
        except OSError:
            return False

    def mark_cached(self, file_path: Path, dest_path: Path):
        """Record successful processing of a file."""
        try:
            stat = file_path.stat()
            # Key by destination path if moving, original path if copying
            key_path = dest_path.resolve() if not self.copy_mode else file_path.resolve()
            key_stat = dest_path.stat() if (not self.copy_mode and dest_path.exists()) else stat

            self.state[str(key_path)] = {
                'mtime': key_stat.st_mtime,
                'size': key_stat.st_size
            }
        except OSError:
            pass

    def scan_files(self) -> Tuple[List[Path], Dict[Tuple[Path, str], Path]]:
        """Find all audio files and map sidecar lyric files scoped to their directory."""
        audio_files = []
        lyric_files = {}

        for root, dirs, files in os.walk(self.source_dir):
            dirs[:] = [d for d in dirs if d not in ('_unreadable', '_empty_files') and not d.startswith('.')]

            root_path = Path(root)
            for file_name in files:
                p = root_path / file_name
                ext = p.suffix.lower()
                if ext in AUDIO_EXTENSIONS:
                    audio_files.append(p)
                elif ext in LYRIC_EXTENSIONS:
                    lyric_files[(root_path, p.stem.lower())] = p

        return sorted(audio_files), lyric_files

    def calculate_destination(self, audio_path: Path, meta: Dict[str, Any]) -> Path:
        """Calculate the target Jellyfin path for an audio track."""
        folder_artist = meta.get('albumartist') or meta.get('artist') or "Unknown Artist"
        
        if not meta.get('albumartist') and folder_artist:
            folder_artist = re.split(r'[/\\;]', folder_artist)[0].strip()

        safe_artist = sanitize_filename(folder_artist)
        safe_album = sanitize_filename(meta.get('album', 'Unknown Album'))
        safe_title = sanitize_filename(meta.get('title', audio_path.stem))

        track_num = meta.get('track')
        disc_num = meta.get('disc')

        if track_num is not None:
            filename = f"{track_num:02d} - {safe_title}{audio_path.suffix.lower()}"
        else:
            filename = f"{safe_title}{audio_path.suffix.lower()}"

        if self.multi_disc_subfolders and disc_num and disc_num > 1:
            dest = self.target_dir / safe_artist / safe_album / f"Disc {disc_num:02d}" / filename
        else:
            dest = self.target_dir / safe_artist / safe_album / filename

        return dest

    def get_unique_path(self, target_path: Path, source_path: Path) -> Path:
        """Avoid collisions by appending counter if different file already exists at target."""
        if not target_path.exists() or target_path.samefile(source_path):
            return target_path

        stem = target_path.stem
        suffix = target_path.suffix
        parent = target_path.parent
        counter = 1

        while True:
            new_path = parent / f"{stem} ({counter}){suffix}"
            if not new_path.exists() or new_path.samefile(source_path):
                return new_path
            counter += 1

    def run(self):
        """Execute the library organization."""
        mode_str = "DRY-RUN PREVIEW" if self.dry_run else ("COPYING" if self.copy_mode else "MOVING")
        print(f"=== Jellyfin Music Library Organizer [{mode_str}] ===")
        print(f"Source Directory: {self.source_dir}")
        print(f"Target Directory: {self.target_dir}\n")

        audio_files, lyric_files = self.scan_files()
        self.stats['scanned_audio'] = len(audio_files)

        print(f"Found {len(audio_files)} audio tracks and {len(lyric_files)} sidecar lyric files.\n")

        for audio_path in audio_files:
            # Check cache state before performing heavy parsing or operations
            if self.is_cached(audio_path):
                self.stats['cached_audio'] += 1
                if self.verbose:
                    print(f"[SKIP/CACHED] {audio_path.name}")
                continue

            meta = extract_metadata(audio_path)

            if meta.get('error'):
                self.stats['unreadable_files'] += 1
                if self.isolate_unreadable:
                    unreadable_dir = self.target_dir / "_unreadable"
                    dest_unreadable = self.get_unique_path(unreadable_dir / audio_path.name, audio_path)
                    print(f"[UNREADABLE/EMPTY] {audio_path.name} -> {dest_unreadable.relative_to(self.target_dir)} ({meta['error']})")
                    if not self.dry_run:
                        dest_unreadable.parent.mkdir(parents=True, exist_ok=True)
                        if self.copy_mode:
                            shutil.copy2(str(audio_path), str(dest_unreadable))
                        else:
                            shutil.move(str(audio_path), str(dest_unreadable))
                else:
                    print(f"[SKIPPED] {audio_path.name} ({meta['error']})")
                    self.stats['skipped_files'] += 1
                continue

            dest_audio = self.calculate_destination(audio_path, meta)
            dest_audio = self.get_unique_path(dest_audio, audio_path)

            lrc_source = lyric_files.get((audio_path.parent, audio_path.stem.lower()))
            dest_lrc = None
            if lrc_source and lrc_source.exists():
                dest_lrc = dest_audio.with_suffix(lrc_source.suffix.lower())

            try:
                rel_dest = dest_audio.relative_to(self.target_dir)
            except ValueError:
                rel_dest = dest_audio

            lrc_info = f" (+ Lyrics: {dest_lrc.name})" if dest_lrc else ""
            print(f"[OK] {audio_path.name}\n  -> {rel_dest}{lrc_info}")

            if not self.dry_run:
                try:
                    dest_audio.parent.mkdir(parents=True, exist_ok=True)
                    if not (audio_path.exists() and dest_audio.exists() and audio_path.samefile(dest_audio)):
                        if self.copy_mode:
                            shutil.copy2(str(audio_path), str(dest_audio))
                        else:
                            shutil.move(str(audio_path), str(dest_audio))
                    
                    self.mark_cached(audio_path, dest_audio)
                    self.stats['organized_audio'] += 1

                    if lrc_source and dest_lrc:
                        if not (lrc_source.exists() and dest_lrc.exists() and lrc_source.samefile(dest_lrc)):
                            if self.copy_mode:
                                shutil.copy2(str(lrc_source), str(dest_lrc))
                            else:
                                shutil.move(str(lrc_source), str(dest_lrc))
                        self.stats['organized_lyrics'] += 1

                except Exception as e:
                    print(f"  [ERROR] Failed processing {audio_path.name}: {e}", file=sys.stderr)
                    self.stats['errors'].append((audio_path.name, str(e)))
            else:
                self.stats['organized_audio'] += 1
                if dest_lrc:
                    self.stats['organized_lyrics'] += 1

        self._save_state()

        if self.clean_empty_dirs and not self.copy_mode and not self.dry_run:
            self._cleanup_empty_directories(self.source_dir)

        print("\n=== SUMMARY ===")
        print(f"Total audio tracks scanned : {self.stats['scanned_audio']}")
        print(f"Already organized (Cached) : {self.stats['cached_audio']}")
        print(f"Tracks organized this run  : {self.stats['organized_audio']}")
        print(f"Lyric files paired (.lrc)  : {self.stats['organized_lyrics']}")
        print(f"Unreadable / Empty files   : {self.stats['unreadable_files']}")
        if self.stats['errors']:
            print(f"Errors encountered         : {len(self.stats['errors'])}")
        print("Done!")

    def _cleanup_empty_directories(self, path: Path):
        """Recursively delete empty directories."""
        for root, dirs, files in os.walk(path, topdown=False):
            p = Path(root)
            if p == self.source_dir or p == self.target_dir or p.name == '.stfolder':
                continue
            try:
                if not any(p.iterdir()):
                    p.rmdir()
                    if self.verbose:
                        print(f"[CLEANUP] Removed empty folder: {p.relative_to(self.source_dir)}")
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser(
        description="Organize audio tracks into a Jellyfin-compliant folder hierarchy with state caching."
    )
    parser.add_argument("source", nargs="?", default=".", help="Source directory (default: current directory).")
    parser.add_argument("-t", "--target", help="Target directory (default: same as source / in-place).")
    parser.add_argument("-n", "--dry-run", action="store_true", help="Preview actions without modifying disk.")
    parser.add_argument("-c", "--copy", action="store_true", help="Copy files instead of moving them.")
    parser.add_argument("-f", "--force", action="store_true", help="Bypass state cache and re-process all files.")
    parser.add_argument("--no-disc-folders", action="store_true", help="Do not create 'Disc XX' subfolders.")
    parser.add_argument("--keep-empty-dirs", action="store_true", help="Do not remove leftover empty directories.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print verbose output (shows cached skips).")

    args = parser.parse_args()

    source_path = Path(args.source)
    if not source_path.exists() or not source_path.is_dir():
        print(f"Error: Source directory does not exist: {source_path}", file=sys.stderr)
        sys.exit(1)

    target_path = Path(args.target) if args.target else source_path

    organizer = JellyfinMusicOrganizer(
        source_dir=source_path,
        target_dir=target_path,
        copy_mode=args.copy,
        dry_run=args.dry_run,
        multi_disc_subfolders=not args.no_disc_folders,
        isolate_unreadable=True,
        clean_empty_dirs=not args.keep_empty_dirs,
        force=args.force,
        verbose=args.verbose
    )

    organizer.run()


if __name__ == '__main__':
    main()