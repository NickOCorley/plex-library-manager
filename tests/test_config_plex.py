import os

import pytest

from plexlm import config as C
from plexlm import plex
from plexlm.cli import main


def write(tmp_path, text):
    p = tmp_path / 'config.yaml'
    p.write_text(text, encoding='utf-8')
    return str(p)


def test_example_config_loads():
    cfg = C.load('config.example.yaml')
    assert cfg.mode == 'report' and not cfg.apply
    assert cfg.libraries is None                      # auto
    assert cfg.plex.token == 'auto' and cfg.updates.auto_install
    assert not cfg.subtitles.configured
    assert '_PlexCleanup' in cfg.plan_options().ignore


def test_missing_default_config_means_defaults(tmp_path):
    cfg = C.load(str(tmp_path / 'nope.yaml'), allow_missing=True)
    assert cfg.libraries is None and cfg.mode == 'report'
    with pytest.raises(C.ConfigError):
        C.load(str(tmp_path / 'nope.yaml'))


def test_cleanup_folder_sits_next_to_each_library(tmp_path):
    (tmp_path / 'media' / 'Movies').mkdir(parents=True)
    p = write(tmp_path, f'libraries: [{{type: movies, path: "{(tmp_path / "media" / "Movies").as_posix()}"}}]\n')
    cfg = C.load(p)
    lib = cfg.resolve_libraries()[0]
    assert os.path.normpath(cfg.quarantine_for(lib)) == os.path.normpath(str(tmp_path / 'media' / '_PlexCleanup'))


def test_auto_libraries_come_from_plex(tmp_path):
    p = write(tmp_path, 'plex: {token: abc, path_map: {"/data": "/srv/media"}}\n')
    cfg = C.load(p)
    libs = cfg.resolve_libraries(session=PlexSession(docker=True))
    assert [(l.name, l.type, l.path) for l in libs] == [
        ('Movies', 'movies', '/srv/media/movies'), ('TV Shows', 'tv', '/srv/media/tv')]


def test_auto_libraries_without_token_explain_what_to_do(tmp_path, monkeypatch):
    import plexlm.discovery as D
    monkeypatch.setattr(D, 'find_token', lambda *a, **k: None)
    cfg = C.load(write(tmp_path, 'mode: report\n'))
    with pytest.raises(C.ConfigError, match='token'):
        cfg.resolve_libraries()


def test_quarantine_inside_library_is_rejected(tmp_path):
    p = write(tmp_path, 'libraries: [{type: movies, path: /m/Movies}]\nquarantine_dir: /m/Movies/junk\n')
    with pytest.raises(C.ConfigError, match='outside'):
        C.load(p)


def test_typos_are_reported(tmp_path):
    p = write(tmp_path, 'libraries: [{type: movies, path: /m/Movies}]\nmod: apply\n')
    with pytest.raises(C.ConfigError, match='mod'):
        C.load(p)
    p = write(tmp_path, 'libraries: [{type: films, path: /m/Movies}]\n')
    with pytest.raises(C.ConfigError, match='movies'):
        C.load(p)


def test_overrides_file(tmp_path):
    p = tmp_path / 'o.yaml'
    p.write_text('movies:\n  a.mkv: "A (2000)"\ntv:\n  B: "B (2001)"\n', encoding='utf-8')
    assert C.load_overrides(str(p)) == ({'a.mkv': 'A (2000)'}, {'B': 'B (2001)'})
    assert C.load_overrides(str(tmp_path / 'missing.yaml')) == ({}, {})


class R:
    def __init__(self, data=None):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class PlexSession:
    def __init__(self, docker=False):
        self.urls = []
        self.docker = docker

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        if url.endswith('/library/sections') and self.docker:
            return R({'MediaContainer': {'Directory': [
                {'key': '1', 'type': 'movie', 'title': 'Movies', 'Location': [{'path': '/data/movies'}]},
                {'key': '2', 'type': 'show', 'title': 'TV Shows', 'Location': [{'path': '/data/tv'}]},
                {'key': '3', 'type': 'artist', 'title': 'Music', 'Location': [{'path': '/data/music'}]},
            ]}})
        if url.endswith('/library/sections'):
            return R({'MediaContainer': {'Directory': [
                {'key': '1', 'title': 'Movies', 'Location': [{'path': '/mnt/media/Movies'}]},
                {'key': '2', 'title': 'TV Shows', 'Location': [{'path': '/mnt/media/TVShows'}]},
                {'key': '3', 'title': 'Music', 'Location': [{'path': '/mnt/music'}]},
            ]}})
        return R()


def test_plex_refreshes_only_matching_sections():
    s = PlexSession()
    assert plex.refresh('http://plex:32400', 'tok', ['/mnt/media/Movies/'], session=s) == ['Movies']
    assert s.urls[-1] == 'http://plex:32400/library/sections/1/refresh'


def test_plex_refreshes_all_when_nothing_matches():
    s = PlexSession()
    assert plex.refresh('http://plex:32400', 'tok', ['/elsewhere'], session=s) == ['Movies', 'TV Shows', 'Music']


def test_cli_plan_writes_report_and_changes_nothing(tmp_path):
    lib = tmp_path / 'Movies'
    (lib / 'Elf.2003.1080p').mkdir(parents=True)
    f = lib / 'Elf.2003.1080p' / 'Elf.2003.1080p.mkv'
    f.write_bytes(b'x' * 100)
    import os, time
    old = time.time() - 86400
    os.utime(f, (old, old))
    cfg = write(tmp_path, f'libraries: [{{type: movies, path: "{lib.as_posix()}"}}]\n'
                          f'state_dir: "{(tmp_path / "state").as_posix()}"\n'
                          f'quarantine_dir: "{(tmp_path / "junk").as_posix()}"\n'
                          f'overrides_file: ""\nsample_max_mb: 0\n')
    assert main(['--config', cfg, 'plan']) == 0
    assert f.exists()
    reports = list((tmp_path / 'state' / 'reports').iterdir())
    assert len(reports) == 1 and 'Elf (2003)/Elf (2003).mkv' in reports[0].read_text(encoding='utf-8')
    assert main(['--config', cfg, 'run', '--apply', '--skip-subtitles']) == 0
    assert (lib / 'Elf (2003)' / 'Elf (2003).mkv').exists()
    logs = list((tmp_path / 'state' / 'changes').iterdir())
    assert main(['--config', cfg, 'undo', str(logs[0])]) == 0
    assert f.exists()
