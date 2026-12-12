import struct

import pytest

from plexlm.opensubtitles import Client, OpenSubtitlesError, QuotaExceeded, compute_hash, pick_best


class Resp:
    def __init__(self, status=200, data=None, content=b'', headers=None):
        self.status_code, self._data, self.content = status, data, content
        self.headers = headers or {}
        self.text = str(data)

    def json(self):
        if self._data is None:
            raise ValueError('no json')
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append((method, url, params, json, headers))
        return self.responses.pop(0)

    def get(self, url, headers=None, timeout=None):
        self.calls.append(('GET', url, None, None, headers))
        return self.responses.pop(0)


def make_client(responses, **kw):
    s = FakeSession(responses)
    c = Client('KEY', 'user', 'pw', session=s, sleep=lambda _x: None, min_interval=0, **kw)
    return c, s


def test_hash_of_zero_file_is_its_size(tmp_path):
    p = tmp_path / 'z.bin'
    p.write_bytes(b'\0' * 131072)
    assert compute_hash(str(p)) == '0000000000020000'


def test_hash_matches_reference(tmp_path):
    data = bytes((i * 7) % 256 for i in range(300000))
    p = tmp_path / 'v.bin'
    p.write_bytes(data)
    h = len(data)
    for chunk in (data[:65536], data[-65536:]):
        for i in range(0, 65536, 8):
            h = (h + struct.unpack('<Q', chunk[i:i + 8])[0]) % 2 ** 64
    assert compute_hash(str(p)) == f'{h:016x}'


def test_small_files_have_no_hash(tmp_path):
    p = tmp_path / 's.bin'
    p.write_bytes(b'x' * 1000)
    assert compute_hash(str(p)) is None


def test_search_sends_sorted_lowercase_params_and_key():
    c, s = make_client([Resp(data={'data': [{'id': 1}]})])
    assert c.search(query='Elf', languages='en', year='2003', moviehash=None) == [{'id': 1}]
    method, url, params, _body, headers = s.calls[0]
    assert url.endswith('/subtitles')
    assert list(params) == ['languages', 'query', 'year'] and params['query'] == 'elf'
    assert headers['Api-Key'] == 'KEY' and 'plex-library-manager' in headers['User-Agent']


def test_download_logs_in_uses_vip_host_and_fetches_file():
    cache = {}
    c, s = make_client([
        Resp(data={'token': 'T', 'base_url': 'vip-api.opensubtitles.com'}),
        Resp(data={'link': 'https://dl/x.srt', 'remaining': 4}),
        Resp(content=b'1\n00:00:01,000 --> 00:00:02,000\nHi\n'),
    ], cache=cache)
    assert c.download(123).startswith(b'1\n')
    assert s.calls[1][1] == 'https://vip-api.opensubtitles.com/api/v1/download'
    assert s.calls[1][4]['Authorization'] == 'Bearer T'
    assert c.remaining == 4 and cache['token']['token'] == 'T'


def test_cached_token_is_reused():
    cache = {'token': {'token': 'OLD', 'base': 'https://api.opensubtitles.com/api/v1', 'at': 1000.0}}
    c, s = make_client([], cache=cache, clock=lambda: 2000.0)
    c.login()
    assert c.token == 'OLD' and s.calls == []


def test_quota_exceeded():
    c, _s = make_client([Resp(data={'token': 'T'}), Resp(406, data={'message': 'You have downloaded your allowed 20 subtitles'})])
    with pytest.raises(QuotaExceeded):
        c.download(1)


def test_rate_limit_is_retried():
    waits = []
    s = FakeSession([Resp(429, data={}, headers={'Retry-After': '3'}), Resp(data={'data': []})])
    c = Client('KEY', session=s, sleep=waits.append, min_interval=0)
    assert c.search(query='x') == []
    assert 3.0 in waits


def test_errors_are_reported():
    c, _s = make_client([Resp(400, data={'message': 'bad request'})])
    with pytest.raises(OpenSubtitlesError, match='bad request'):
        c.search(query='x')


def sub(file_id, lang='en', **attrs):
    a = {'language': lang, 'files': [{'file_id': file_id}], 'download_count': 0}
    a.update(attrs)
    return {'attributes': a}


def test_pick_best_prefers_hash_match_then_quality():
    results = [
        sub(1, download_count=9000),
        sub(2, moviehash_match=True, download_count=10),
        sub(3, moviehash_match=True, ai_translated=True),
        sub(4, lang='es', moviehash_match=True),
    ]
    assert pick_best(results, language='en', kind='movies', year='2003')[0] == 2


def test_pick_best_checks_episode_numbers_without_hash():
    results = [
        sub(1, feature_details={'season_number': 1, 'episode_number': 3}, download_count=999),
        sub(2, feature_details={'season_number': 1, 'episode_number': 2}),
    ]
    assert pick_best(results, language='en', kind='tv', season=1, episode=2)[0] == 2
    assert pick_best(results[:1], language='en', kind='tv', season=1, episode=2) is None


def test_pick_best_hearing_impaired_preference():
    results = [sub(1, hearing_impaired=True, download_count=50), sub(2, download_count=5)]
    assert pick_best(results, language='en', kind='movies', hearing_impaired='avoid')[0] == 2
    assert pick_best(results, language='en', kind='movies', hearing_impaired='prefer')[0] == 1
