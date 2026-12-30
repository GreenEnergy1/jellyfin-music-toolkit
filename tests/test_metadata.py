from jellyfin_toolkit.core import Track
from jellyfin_toolkit.metadata import MusicBrainzEnricher


class FakeClient:
    def __init__(self, recordings, release):
        self.recordings = recordings
        self.release = release

    def search_recordings(self, title, artist=None):
        return self.recordings

    def lookup_release(self, release_id):
        return self.release


def candidate(recording_id='recording-1'):
    return {
        'id': recording_id,
        'title': 'Test Song',
        'length': 180000,
        'artist-credit': [{'name': 'Test Artist', 'artist': {'id': 'artist-1', 'name': 'Test Artist'}}],
        'releases': [{'id': 'release-1', 'title': 'Test Album', 'status': 'Official', 'date': '2020-01-01'}],
    }


def release():
    return {
        'id': 'release-1', 'title': 'Test Album', 'date': '2020-01-01', 'country': 'GB',
        'status': 'Official', 'barcode': '1234567890123',
        'artist-credit': [{'name': 'Test Artist', 'artist': {'id': 'artist-1', 'name': 'Test Artist'}}],
        'release-group': {'id': 'group-1', 'first-release-date': '2019-12-01', 'primary-type': 'Album'},
        'media': [{'position': 1, 'format': 'Digital Media', 'tracks': [
            {'id': 'track-1', 'number': '1', 'position': 1,
             'recording': {'id': 'recording-1', 'title': 'Test Song'}}
        ]}],
        'label-info': [{'label': {'name': 'Example Records'}, 'catalog-number': 'EX-001'}],
        'genres': [{'name': 'indie rock'}],
    }


def test_musicbrainz_enrichment_requires_two_signals_and_fills_release_fields(tmp_path):
    path = tmp_path / 'song.mp3'
    track = Track(str(path), 100, 1.0, {
        'title': 'Test Song', 'artist': 'Test Artist', 'albumartist': 'Test Artist',
        'album': 'Test Album', 'track': None, 'disc': None, 'duration_ms': 180000,
    })
    enricher = MusicBrainzEnricher(client=FakeClient([candidate()], release()))
    result = enricher.enrich_one(track, dry_run=True)

    assert result['status'] == 'matched'
    assert set(result['criteria']) >= {'title', 'artist'}
    assert track.metadata['album'] == 'Test Album'
    assert track.metadata['track'] == 1
    assert track.metadata['disc'] == 1
    assert track.metadata['mb_release_id'] == 'release-1'
    assert track.metadata['genre'] == ['indie rock']


def test_musicbrainz_enrichment_skips_equally_strong_ambiguous_recordings(tmp_path):
    path = tmp_path / 'song.mp3'
    track = Track(str(path), 100, 1.0, {
        'title': 'Test Song', 'artist': 'Test Artist', 'albumartist': 'Test Artist',
        'album': 'Test Album', 'duration_ms': 180000,
    })
    enricher = MusicBrainzEnricher(client=FakeClient([candidate('recording-1'), candidate('recording-2')], release()))
    result = enricher.enrich_one(track, dry_run=True)
    assert result['status'] == 'ambiguous'
