import os

from plexlm.config import Library, SubtitlesConfig
from plexlm.opensubtitles import QuotaExceeded
from plexlm.subtitles import existing_sub_langs, fetch_missing, find_targets

from conftest import make_tree


class FakeClient:
    def __init__(self, results=None, quota_after=None):
        self.results = results if results is not None else [
            {'attributes': {'language': 'en', 'moviehash_match': True, 'files': [{'file_id': 7}]}}]
        self.searches, self.downloads = [], 0
        self.quota_after = quota_after

    def search(self, **params):
        self.searches.append(params)
        return self.results

    def download(self, file_id):
        if self.quota_after is not None and self.downloads >= self.quota_after:
            raise QuotaExceeded('limit')
        self.downloads += 1
        return b'subtitle'


def library(tmp_path):
    make_tree(str(tmp_path / 'Movies'), {
        'Elf (2003)/Elf (2003).mkv': 2000,
        'Dune (2021)/Dune (2021).mkv': 2000,
        'Dune (2021)/Dune (2021).en.srt': 10,
        'Arrival (2016)/Arrival (2016).mkv': 2000,
        'Arrival (2016)/Arrival (2016).en.forced.srt': 10,     # forced-only does not count
        'Arrival (2016)/Featurettes/Making Of.mkv': 2000,       # extras never get subtitles
    })
    make_tree(str(tmp_path / 'TV'), {
        'Bluey (2018)/Season 01/Bluey (2018) - S01E01.mkv': 2000,
        'Bluey (2018)/Season 01/Featurettes/Clip.mkv': 2000,
    })
    return Library('Movies', 'movies', str(tmp_path / 'Movies')), Library('TV', 'tv', str(tmp_path / 'TV'))


def test_find_targets(tmp_path):
    movies, tv = library(tmp_path)
    m = list(find_targets(movies, ('.*',)))
    assert [(t.title, t.year) for t in m] == [('Arrival', '2016'), ('Dune', '2021'), ('Elf', '2003')]
    t = list(find_targets(tv, ('.*',)))
    assert [(x.title, x.year, x.season, x.episode) for x in t] == [('Bluey', '2018', 1, 1)]


def test_existing_langs(tmp_path):
    movies, _ = library(tmp_path)
    assert existing_sub_langs(os.path.join(movies.path, 'Dune (2021)', 'Dune (2021).mkv')) == {'en'}
    assert existing_sub_langs(os.path.join(movies.path, 'Arrival (2016)', 'Arrival (2016).mkv')) == set()


def test_downloads_only_missing_and_remembers_not_found(tmp_path):
    movies, tv = library(tmp_path)
    cfg = SubtitlesConfig(skip_if_embedded=False)
    targets = list(find_targets(movies, ('.*',))) + list(find_targets(tv, ('.*',)))
    client = FakeClient()
    state = {}
    s = fetch_missing(targets, cfg, lambda: client, state, dry_run=False)
    assert sorted(os.path.basename(p) for p in s.downloaded) == [
        'Arrival (2016).en.srt', 'Bluey (2018) - S01E01.en.srt', 'Elf (2003).en.srt']
    assert s.already_have == 1
    ep_search = [p for p in client.searches if p.get('type') == 'episode'][0]
    assert ep_search['season_number'] == 1 and ep_search['episode_number'] == 1 and ep_search['query'] == 'Bluey'
    # second run finds everything present: no searches at all
    client2 = FakeClient()
    s2 = fetch_missing(targets, cfg, lambda: client2, state, dry_run=False)
    assert client2.searches == [] and s2.already_have == 4

    # nothing found -> not searched again until retry_days pass
    make_tree(str(tmp_path / 'Movies'), {'Obscure (1950)/Obscure (1950).mkv': 2000})
    targets = list(find_targets(movies, ('.*',)))
    empty = FakeClient(results=[])
    fetch_missing(targets, cfg, lambda: empty, state, dry_run=False, now=1_000_000)
    assert len(empty.searches) == 1
    again = FakeClient(results=[])
    s3 = fetch_missing(targets, cfg, lambda: again, state, dry_run=False, now=1_000_000 + 86400)
    assert again.searches == [] and s3.waiting_retry == 1
    later = FakeClient(results=[])
    fetch_missing(targets, cfg, lambda: later, state, dry_run=False, now=1_000_000 + 8 * 86400)
    assert len(later.searches) == 1


def test_dry_run_never_calls_the_api(tmp_path):
    movies, _ = library(tmp_path)
    called = []
    s = fetch_missing(list(find_targets(movies, ('.*',))), SubtitlesConfig(skip_if_embedded=False),
                      lambda: called.append(1), {}, dry_run=True)
    assert called == [] and s.would_search == 2


def test_limits_and_quota(tmp_path):
    movies, tv = library(tmp_path)
    targets = list(find_targets(movies, ('.*',))) + list(find_targets(tv, ('.*',)))
    s = fetch_missing(targets, SubtitlesConfig(skip_if_embedded=False, max_downloads_per_run=1),
                      lambda: FakeClient(), {}, dry_run=False)
    assert len(s.downloaded) == 1
    s = fetch_missing(targets, SubtitlesConfig(skip_if_embedded=False), lambda: FakeClient(quota_after=1),
                      {}, dry_run=False)
    assert s.quota_hit and len(s.downloaded) >= 1


def test_embedded_subtitles_skip_download(tmp_path):
    movies, _ = library(tmp_path)
    client = FakeClient()
    s = fetch_missing(list(find_targets(movies, ('.*',))), SubtitlesConfig(), lambda: client, {}, dry_run=False,
                      probe=lambda path: {'en'} if 'Elf' in path else set())
    assert [os.path.basename(p) for p in s.downloaded] == ['Arrival (2016).en.srt']
    assert s.embedded == 1
