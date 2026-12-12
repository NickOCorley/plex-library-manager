import os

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


def test_relative_paths_and_section_lookup():
    sections = [{'key': '1', 'type': 'movie', 'Location': [{'path': '/data/movies'}]},
                {'key': '2', 'type': 'show', 'Location': [{'path': '/data/tv'}]}]
    pm = {'/data': '/srv'}
    assert discovery.section_key_for('/srv/movies', 'movies', sections, pm) == '1'
    assert discovery.section_key_for('/srv/tv', 'tv', sections, pm) == '2'
    assert discovery.section_key_for('/srv/tv', 'movies', sections, pm) is None
    rel = discovery.to_relative({'/data/movies/Elf (2003)/Elf.mkv': 'Elf (2003)', '/elsewhere/x.mkv': 'X'},
                                '/srv/movies', pm)
    assert rel == {'Elf (2003)/Elf.mkv': 'Elf (2003)'}


def test_detect_media_apps(tmp_path):
    for pid, cmd in (('101', b'/usr/lib/sonarr/bin/Sonarr\0-nobrowser'), ('102', b'/usr/bin/qbittorrent-nox\0'),
                     ('103', b'/usr/sbin/sshd\0'), ('self', b'ignored')):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / 'cmdline').write_bytes(cmd)
    assert discovery.detect_media_apps(str(tmp_path), docker=False) == ['Sonarr', 'qBittorrent']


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

    def get(self, url, headers=None, timeout=None, params=None):
        return R({'MediaContainer': {'Directory': [
            {'key': '1', 'type': 'movie', 'title': 'Movies', 'Location': [{'path': self.m}]},
            {'key': '2', 'type': 'show', 'title': 'TV', 'Location': [{'path': self.t}, {'path': self.t + '2'}]},
        ]}})


def test_libraries_from_plex_multiple_folders():
    libs = discovery.libraries_from_plex('http://x', 'tok', session=Plex('/m', '/t'))
    assert libs == [{'name': 'Movies', 'type': 'movies', 'path': '/m', 'plex_key': '1'},
                    {'name': 'TV (1)', 'type': 'tv', 'path': '/t', 'plex_key': '2'},
                    {'name': 'TV (2)', 'type': 'tv', 'path': '/t2', 'plex_key': '2'}]


def _wizard(path, answers, session, detect=lambda: []):
    it = iter(answers)
    out = []
    return Wizard(str(path), ask=lambda q: next(it), say=out.append, session=session, detect=detect), out


def test_wizard_writes_a_working_config(tmp_path, monkeypatch):
    for d in ('Movies', 'TV', 'TV2'):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(discovery, 'find_token', lambda *a, **k: 'TOKEN')
    path = tmp_path / 'etc' / 'config.yaml'
    w, out = _wizard(path, ['',                             # preview mode: yes (default)
                            'APIKEY', 'me', 'pw', 'en,es',
                            'https://ntfy.sh/my-plex',      # notifications
                            'n'],                           # auto updates: no
                     Plex(str(tmp_path / 'Movies'), str(tmp_path / 'TV')))
    assert w.run() == 0
    raw = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw['libraries'] == 'auto' and raw['mode'] == 'report' and raw['rename'] is True
    assert raw['plex']['token'] == 'auto'                 # token is read from Plex at run time, not copied
    assert raw['subtitles']['opensubtitles'] == {'api_key': 'APIKEY', 'username': 'me', 'password': 'pw'}
    assert raw['subtitles']['languages'] == ['en', 'es']
    assert raw['notify']['urls'] == ['https://ntfy.sh/my-plex']
    assert raw['updates']['auto_install'] is False
    cfg = C.load(str(path))
    assert cfg.subtitles.configured and cfg.notify.urls == ['https://ntfy.sh/my-plex']
    assert any('Movies' in line for line in out)

    # running it again keeps the answers as defaults
    w2, _ = _wizard(path, [''] * 10, Plex(str(tmp_path / 'Movies'), str(tmp_path / 'TV')))
    assert w2.run() == 0
    raw2 = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw2['subtitles']['opensubtitles']['api_key'] == 'APIKEY' and raw2['updates']['auto_install'] is False
    assert raw2['notify']['urls'] == ['https://ntfy.sh/my-plex']


def test_wizard_offers_junk_only_when_sonarr_is_running(tmp_path, monkeypatch):
    (tmp_path / 'Movies').mkdir()
    (tmp_path / 'TV').mkdir()
    (tmp_path / 'TV2').mkdir()
    monkeypatch.setattr(discovery, 'find_token', lambda *a, **k: 'TOKEN')
    path = tmp_path / 'config.yaml'
    w, out = _wizard(path, ['',            # rename? default is no when Sonarr/Radarr are found
                            'TV (2)',      # leave this library alone
                            '', '', '', ''],
                     Plex(str(tmp_path / 'Movies'), str(tmp_path / 'TV')), detect=lambda: ['Radarr', 'Sonarr'])
    assert w.run() == 0
    raw = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw['rename'] is False and raw['skip_libraries'] == ['TV (2)']
    assert any('Sonarr' in line for line in out)


def test_wizard_asks_for_docker_paths(tmp_path, monkeypatch):
    (tmp_path / 'host-movies').mkdir()
    monkeypatch.setattr(discovery, 'find_token', lambda *a, **k: 'TOKEN')
    path = tmp_path / 'config.yaml'
    w, _ = _wizard(path, [str(tmp_path / 'host-movies'), '', '',   # map /data/movies, skip /data/tv and /data/tv2
                          '', '', '', ''],                         # preview, no subtitles, no notify, auto updates
                   Plex('/data/movies', '/data/tv'))
    w.run()
    raw = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert raw['plex']['path_map'] == {'/data/movies': str(tmp_path / 'host-movies')}


def test_system_language(tmp_path):
    assert C.system_language({'LANG': 'de_DE.UTF-8'}) == 'de'
    assert C.system_language({'LANG': 'pt_BR.UTF-8'}) == 'pt-BR'
    assert C.system_language({'LC_ALL': 'zh_TW.UTF-8', 'LANG': 'en_US'}) == 'zh-TW'
    assert C.system_language({'LANG': 'C'}, files=()) == 'en'
    f = tmp_path / 'locale'
    f.write_text('LANG="fr_FR.UTF-8"\n')
    assert C.system_language({}, files=(str(f),)) == 'fr'
    assert C.system_language({}, files=()) == 'en'
