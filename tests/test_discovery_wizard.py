import yaml

from plexlm import config as C
from plexlm import discovery
from plexlm.wizard import Wizard


def test_token_from_preferences(tmp_path):
    prefs = tmp_path / 'Preferences.xml'
    prefs.write_text('<?xml version="1.0"?><Preferences MachineIdentifier="x" PlexOnlineToken="SECRET"/>')
    assert discovery.find_token([str(tmp_path / 'missing.xml'), str(prefs)]) == 'SECRET'
    assert discovery.find_token([str(tmp_path / 'missing.xml')]) is None


def test_path_map():
    m = {'/data': '/srv/media', '/data/tv': '/mnt/tv'}
    assert discovery.map_path('/data/movies', m) == '/srv/media/movies'
    assert discovery.map_path('/data/tv/x', m) == '/mnt/tv/x'          # longest prefix wins
    assert discovery.map_path('/database', m) == '/database'
    assert discovery.map_path('/other', m) == '/other'


class R:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class Plex:
    def __init__(self, movies_path, tv_path):
        self.m, self.t = movies_path, tv_path

    def get(self, url, headers=None, timeout=None):
        return R({'MediaContainer': {'Directory': [
            {'key': '1', 'type': 'movie', 'title': 'Movies', 'Location': [{'path': self.m}]},
            {'key': '2', 'type': 'show', 'title': 'TV', 'Location': [{'path': self.t}, {'path': self.t + '2'}]},
        ]}})


def test_libraries_from_plex_multiple_folders():
    libs = discovery.libraries_from_plex('http://x', 'tok', session=Plex('/m', '/t'))
    assert libs == [{'name': 'Movies', 'type': 'movies', 'path': '/m'},
                    {'name': 'TV (1)', 'type': 'tv', 'path': '/t'},
                    {'name': 'TV (2)', 'type': 'tv', 'path': '/t2'}]


def test_wizard_writes_a_working_config(tmp_path, monkeypatch):
    (tmp_path / 'Movies').mkdir()
    (tmp_path / 'TV').mkdir()
    (tmp_path / 'TV2').mkdir()
    monkeypatch.setattr(discovery, 'find_token', lambda *a, **k: 'TOKEN')
    answers = iter(['',              # preview mode: yes (default)
                    'APIKEY', 'me', 'pw', 'en,es',
                    'n'])            # auto updates: no
    out = []
    path = tmp_path / 'etc' / 'config.yaml'
    w = Wizard(str(path), ask=lambda q: next(answers), say=out.append,
               session=Plex(str(tmp_path / 'Movies'), str(tmp_path / 'TV')))
    assert w.run() == 0
    raw = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw['libraries'] == 'auto' and raw['mode'] == 'report'
    assert raw['plex']['token'] == 'auto'                 # token is read from Plex at run time, not copied
    assert raw['subtitles']['opensubtitles'] == {'api_key': 'APIKEY', 'username': 'me', 'password': 'pw'}
    assert raw['subtitles']['languages'] == ['en', 'es']
    assert raw['updates']['auto_install'] is False
    cfg = C.load(str(path))
    assert cfg.subtitles.configured
    assert any('Movies' in line for line in out)

    # running it again keeps the answers as defaults
    answers2 = iter([''] * 10)
    w2 = Wizard(str(path), ask=lambda q: next(answers2), say=out.append,
                session=Plex(str(tmp_path / 'Movies'), str(tmp_path / 'TV')))
    assert w2.run() == 0
    raw2 = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw2['subtitles']['opensubtitles']['api_key'] == 'APIKEY' and raw2['updates']['auto_install'] is False


def test_wizard_asks_for_docker_paths(tmp_path, monkeypatch):
    (tmp_path / 'host-movies').mkdir()
    monkeypatch.setattr(discovery, 'find_token', lambda *a, **k: 'TOKEN')
    answers = iter([str(tmp_path / 'host-movies'), '', '',  # map /data/movies, skip /data/tv and /data/tv2
                    '', '', ''])                           # preview mode, no subtitles, auto updates
    path = tmp_path / 'config.yaml'
    Wizard(str(path), ask=lambda q: next(answers), say=lambda s: None,
           session=Plex('/data/movies', '/data/tv')).run()
    raw = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw['plex']['path_map'] == {'/data/movies': str(tmp_path / 'host-movies')}
