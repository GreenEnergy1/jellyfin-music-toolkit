import os
import sys
import re
import requests
from pathlib import Path
from mutagen import File

# Supported audio extensions
AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav"}
LRCLIB_API = "https://lrclib.net/api/get"

def clean_artist_name(artist: str) -> str:
    """Take the first primary artist if multi-artist tags exist."""
    if not artist:
        return ""
    # Use raw string (rf"...") to prevent Python escape sequence warnings
    artists = re.split(rf"[/;,]|\bfeat\.?\b|\bft\.?\b", artist, flags=re.IGNORECASE)
    return artists[0].strip()

def extract_metadata(file_path: Path):
    """Extract title and primary artist from audio tags using mutagen."""
    try:
        audio = File(file_path, easy=True)
        if not audio:
            return None, None
        
        title = audio.get("title", [None])[0]
        artist = audio.get("artist", [None])[0]
        
        return title, clean_artist_name(artist) if artist else None
    except Exception as e:
        print(f"[!] Error reading tags from {file_path.name}: {e}")
        return None, None

def fetch_lyrics(title: str, artist: str):
    """Query the LrcLib API for synced or plain lyrics."""
    params = {
        "track_name": title,
        "artist_name": artist,
    }
    
    try:
        response = requests.get(LRCLIB_API, params=params, timeout=10)
        if response.status_code == 200:
            data = response.json()
            # Prefer synced lyrics (.lrc), fall back to plain text (.txt)
            if data.get("syncedLyrics"):
                return data["syncedLyrics"], ".lrc"
            elif data.get("plainLyrics"):
                return data["plainLyrics"], ".txt"
        elif response.status_code == 404:
            return None, None
    except requests.RequestException as e:
        print(f"[!] Network error while searching for '{title}': {e}")
        
    return None, None

def process_music_directory(target_dir: str):
    """Recursively scan directory and download missing lyrics."""
    # Resolve Path directly (expands user tildes correctly if provided)
    target_path = Path(target_dir).expanduser().resolve()
    
    if not target_path.exists() or not target_path.is_dir():
        print(f"[X] Directory does not exist: {target_path}")
        return

    print(f"[*] Starting scan in: {target_path}\n")
    
    success_count = 0
    skipped_count = 0
    missing_count = 0

    for root, _, files in os.walk(target_path):
        for file in files:
            file_path = Path(root) / file
            
            if file_path.suffix.lower() not in AUDIO_EXTENSIONS:
                continue

            lrc_file = file_path.with_suffix(".lrc")
            txt_file = file_path.with_suffix(".txt")

            # Skip if a sidecar file already exists
            if lrc_file.exists() or txt_file.exists():
                skipped_count += 1
                continue

            title, artist = extract_metadata(file_path)
            
            if not title or not artist:
                print(f"[SKIP] Missing tags: {file_path.name}")
                missing_count += 1
                continue

            print(f"[SEARCH] '{title}' by '{artist}'...")
            lyrics, ext = fetch_lyrics(title, artist)

            if lyrics:
                output_file = file_path.with_suffix(ext)
                with open(output_file, "w", encoding="utf-8") as f:
                    f.write(lyrics)
                print(f"  [✓] Saved -> {output_file.name}")
                success_count += 1
            else:
                print(f"  [X] No lyrics found on LrcLib.")
                missing_count += 1

    print("\n" + "=" * 40)
    print(f"Done! Downloaded: {success_count} | Skipped (Existing): {skipped_count} | Not Found/Missing Tags: {missing_count}")
    print("=" * 40)

if __name__ == "__main__":
    # Default to current directory (.) if no path argument is given
    target = sys.argv[1] if len(sys.argv) > 1 else "."
    process_music_directory(target)