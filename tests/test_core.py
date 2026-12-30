from pathlib import Path
from jellyfin_toolkit.core import sanitize_filename, parse_number, Track, MusicOrganizer, ToolkitDB


def test_sanitize_filename():
    assert sanitize_filename('A/B: C?') == 'A-B- C'


def test_parse_number():
    assert parse_number('03/12') == 3
    assert parse_number((2, 9)) == 2
    assert parse_number(None) is None


def test_destination_and_cache(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    target = tmp_path / 'target'
    audio = source / 'track.mp3'; audio.write_bytes(b'not-real-audio')
    track = Track(str(audio), audio.stat().st_size, audio.stat().st_mtime,
                  {'title':'Song','artist':'Artist','albumartist':'Artist','album':'Record','track':1,'disc':1})
    organizer = MusicOrganizer(source,target)
    dest = organizer.destination_for(track)
    assert dest == target / 'Artist' / 'Record' / '01 - Song.mp3'
    db = ToolkitDB(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b'copied-audio')
    db.mark_processed(audio,audio,dest)
    assert db.is_cached(audio)
    dest.unlink()
    assert not db.is_cached(audio)  # a deleted copy must not be treated as complete
    db.close()


def test_plan_prevents_collisions_and_move_records_cache(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    target = tmp_path / 'target'
    a = source / 'a.mp3'; b = source / 'b.flac'
    a.write_bytes(b'audio-a'); b.write_bytes(b'audio-b')
    metadata = {'title':'Same Song','artist':'Artist','albumartist':'Artist','album':'Album','track':1,'disc':1}
    tracks = [Track(str(a), a.stat().st_size, a.stat().st_mtime, metadata),
              Track(str(b), b.stat().st_size, b.stat().st_mtime, metadata)]
    organizer = MusicOrganizer(source, target)
    plan = organizer.plan(tracks)
    assert plan[0]['destination'] != plan[1]['destination']
    db = ToolkitDB(target)
    stats = organizer.execute(plan, db, dry_run=False)
    assert stats['completed'] == 2
    assert not a.exists() and not b.exists()
    assert all(Path(item['destination']).exists() for item in plan)
    assert all(db.is_cached(Path(item['destination'])) for item in plan)
    db.close()
