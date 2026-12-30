# Jellyfin Music Toolkit

**Jellyfin Music Toolkit (JFT)** is a cross-platform, CLI-first music-library enrichment and organization tool for Windows, macOS and Linux. It has no desktop GUI and does not need to run as administrator/root.

The primary command is `jft organise`: one workflow that identifies tracks, fills missing tags from MusicBrainz when the match is sufficiently supported, fetches missing lyrics from LRCLIB, organizes the library and retrieves available album artwork.

## What `jft organise` does

The workflow runs in this order:

1. Recursively scan the source library and read existing audio tags with Mutagen.
2. Search MusicBrainz using the track title and artist where available.
3. Require at least **two independent matching signals**, including a title match. The second signal can be artist, album or audio duration. A conflicting known artist is rejected; equally strong competing recordings are marked ambiguous rather than guessed.
4. Select a release consistent with a known album title. If the album is only a filename-derived fallback, the best supported official release can be used.
5. Fill missing tags from the MusicBrainz recording/release data, including artist and album artist, album, release and original dates, genre, track/disc positions and totals, MusicBrainz identifiers, ISRC, barcode, label/catalogue information, country, release status/type, language/script and available contributor credits (composer, lyricist, producer, engineer, performer, conductor, etc.). Existing non-empty tags are preserved.
6. Look up missing lyrics through LRCLIB, preferring synchronized `.lrc` and falling back to plain `.txt`.
7. Organize files into `Artist / Album / Disc XX` and keep matching lyric sidecars beside their tracks.
8. Retrieve front-cover artwork from Cover Art Archive when a MusicBrainz release ID is available.
9. Record operation history in a per-user SQLite database outside the music library.

### Metadata matching is deliberately conservative

The two-signal rule is a minimum confidence gate, not a guarantee that every MusicBrainz entry is correct. If the result is ambiguous or the known album conflicts with available releases, JFT will leave the metadata alone and report the track. Existing user tags are not overwritten merely because MusicBrainz has a different value.

“ALL metadata” means all useful metadata that MusicBrainz actually provides and the audio container can store. MusicBrainz is community-maintained and does not contain every field for every recording. It cannot reliably supply missing BPM, musical key, recording/mastering details, lyrics, or artwork for every track. JFT will not invent those values. Tag support also varies between MP3, FLAC, MP4/M4A, Ogg/Opus, WMA and other containers; unsupported fields are reported rather than silently claimed as written.

MusicBrainz requires clients to identify themselves with a meaningful User-Agent and limits clients to no more than one request per second. JFT throttles its MusicBrainz requests accordingly. A large first-time library enrichment can therefore take time; search and release responses are cached in a small SQLite database for 180 days so later runs avoid repeat lookups. Set `JFT_CONTACT` to an email address or contact URL if you want it included in the MusicBrainz User-Agent.

## Install

Python 3.10 or newer is required.

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate

python -m pip install -r requirements.txt
python -m pip install -e .
```

This installs the `jft` command. No PySide6 or desktop GUI dependencies are included.

## Main command

Always preview first:

```bash
jft organise "/path/to/Music"
```

Apply the complete workflow:

```bash
jft organise "/path/to/Music" --apply
```

Copy into a separate Jellyfin library and preserve the source:

```bash
jft organise "/path/to/Incoming Music" --target "/path/to/Jellyfin/Music" --copy --apply
```

Skip an individual stage when needed:

```bash
jft organise "/path/to/Music" --apply --no-metadata
jft organise "/path/to/Music" --apply --no-lyrics
jft organise "/path/to/Music" --apply --no-artwork
```

`organise` is the primary spelling; `organize` is accepted as an alias. The command does **not** require `sudo`. Use a normal user account that has read/write access to the music folders.

## Other commands

```bash
jft scan "/path/to/Music"
jft metadata "/path/to/Music"                 # metadata-only preview
jft metadata "/path/to/Music" --apply          # write missing tags
jft lyrics "/path/to/Music" --apply
jft organize-only "/path/to/Music" --apply     # folder organization only
jft validate "/path/to/Music"
jft duplicates "/path/to/Music"
jft artwork "/path/to/Music" --apply
jft history
```

## Safety

- All write operations are preview-only unless `--apply` is supplied.
- Prefer `--copy` for the first real run and keep a backup.
- Existing non-empty tags are preserved; JFT fills missing or explicit placeholder values.
- Name collisions receive a suffix rather than overwriting another track.
- Ambiguous MusicBrainz matches are skipped for manual review.
- The SQLite state and operation history live in the operating system's user-data directory, not inside the Jellyfin music folder.
- JFT manages local files only; it does not connect to or modify a Jellyfin server. Jellyfin can scan the resulting library afterward.

## Cross-platform and future server

The core and service layer are independent of terminal output. The CLI calls the same high-level `OrganiseService` that a future FastAPI server can call. A later server interface can expose job progress and library operations without duplicating the metadata, lyrics or organization logic.

## Development

```bash
python -m compileall -q jellyfin_toolkit tests
python -m pytest -q
```

The original supplied scripts remain preserved in `legacy_sources/` for reference.
