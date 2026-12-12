"""Tests for 0.2.0: multi-part movies, extras by suffix, season art, daily/anime episodes, junk-only mode,
Plex names, crash-safe change log, disk-safety checks, cleanup purge, notifications and new commands."""
import datetime as dt
import errno
import json
import os
import time

import pytest

from plexlm import applier, cli, fs, notify, plex
from plexlm import config as C
from plexlm.planner import Entry, PlanOptions, plan_movies, plan_tv

from conftest import make_tree, snapshot

OLD = time.time() - 864000


def E(rel, size=1000):
    return Entry(rel, size, OLD)


O = PlanOptions(sample_max_bytes=50, min_age_seconds=0)


# ------------------------------------------------------------------ planner

def test_movie_split_into_parts_is_named_pt1_pt2():
    p = plan_movies('L', '/x', [E('Heat (1995)/Heat.1995.CD1.avi'), E('Heat (1995)/Heat.1995.CD2.avi'),
                                E('Heat (1995)/Heat.1995.CD1.srt', 60)], O)
    assert sorted(p.moves) == [('Heat (1995)/Heat.1995.CD1.avi', 'Heat (1995)/Heat (1995) - pt1.avi'),
                               ('Heat (1995)/Heat.1995.CD1.srt', 'Heat (1995)/Heat (1995) - pt1.srt'),
                               ('Heat (1995)/Heat.1995.CD2.avi', 'Heat (1995)/Heat (1995) - pt2.avi')]
    assert not any('SECOND COPY' in n for n in p.notes)
    # already tidy: nothing to do
    again = plan_movies('L', '/x', [E('Heat (1995)/Heat (1995) - pt1.avi'), E('Heat (1995)/Heat (1995) - pt2.avi')], O)
    assert again.moves == [] and again.junk == []


def test_titles_with_part_numbers_are_not_split_files():
    hp = 'Harry.Potter.BOXSET'
    p = plan_movies('L', '/x', [E(f'{hp}/Harry.Potter.and.the.Deathly.Hallows.Part.1.2010.2160p.mkv'),
                                E(f'{hp}/Harry.Potter.and.the.Deathly.Hallows.Part.2.2011.2160p.mkv')], O)
    assert sorted(d for _s, d in p.moves) == [
        'Harry Potter and the Deathly Hallows Part 1 (2010)/Harry Potter and the Deathly Hallows Part 1 (2010).mkv',
        'Harry Potter and the Deathly Hallows Part 2 (2011)/Harry Potter and the Deathly Hallows Part 2 (2011).mkv']


def test_plex_style_extra_suffixes():
    p = plan_movies('L', '/x', [E('Elf.2003.1080p/Elf.2003.1080p.mkv'), E('Elf.2003.1080p/Elf-trailer.mkv', 20),
                                E('Elf.2003.1080p/Elf-behindthescenes.mkv', 30)], O)
    assert sorted(p.moves) == [('Elf.2003.1080p/Elf-behindthescenes.mkv', 'Elf (2003)/Behind The Scenes/Elf-behindthescenes.mkv'),
                               ('Elf.2003.1080p/Elf-trailer.mkv', 'Elf (2003)/Trailers/Elf-trailer.mkv'),
                               ('Elf.2003.1080p/Elf.2003.1080p.mkv', 'Elf (2003)/Elf (2003).mkv')]


def test_tv_artwork_is_kept():
    p = plan_tv('L', '/x', [E('Bluey (2018)/Season 01/Bluey (2018) - S01E01.mkv'),
                            E('Bluey (2018)/season01-poster.jpg', 5), E('Bluey (2018)/poster.jpg', 5),
                            E('Bluey (2018)/Season 01/season01.jpg', 5), E('Bluey (2018)/www.torrent.jpg', 5)], O)
    assert p.moves == [] and p.junk == ['Bluey (2018)/www.torrent.jpg']


def test_daily_and_anime_episodes():
    p = plan_tv('L', '/x', [E('The Daily Show/The.Daily.Show.2024.03.15.1080p.WEB.mkv'),
                            E('The Daily Show/The.Daily.Show.2024.03.15.1080p.WEB.srt', 60),
                            E('[SubsPlease] One Piece - 1071 (1080p) [ABC123].mkv')],
                O, {'The Daily Show': 'The Daily Show (1996)'})
    assert sorted(p.moves) == [
        ('The Daily Show/The.Daily.Show.2024.03.15.1080p.WEB.mkv',
         'The Daily Show (1996)/Season 2024/The Daily Show (1996) - 2024-03-15.mkv'),
        ('The Daily Show/The.Daily.Show.2024.03.15.1080p.WEB.srt',
         'The Daily Show (1996)/Season 2024/The Daily Show (1996) - 2024-03-15.srt'),
        ('[SubsPlease] One Piece - 1071 (1080p) [ABC123].mkv', 'One Piece/Season 01/One Piece - S01E1071.mkv')]
    assert any('ABSOLUTE NUMBERING: One Piece' in n for n in p.notes)
    tidy = plan_tv('L', '/x', [E(d) for _s, d in p.moves], O)
    assert tidy.moves == [] and tidy.junk == []


def test_junk_only_mode_never_touches_videos():
    o = PlanOptions(sample_max_bytes=50, min_age_seconds=0, rename=False)
    p = plan_movies('L', '/x', [E('Elf.2003.1080p/Elf.2003.1080p.mkv'), E('Elf.2003.1080p/RARBG.txt', 1),
                                E('Elf.2003.1080p/Sample/elf-sample.mkv', 60), E('Elf.2003.720p.mkv', 500)], o)
    assert p.moves == []
    assert p.junk == ['Elf.2003.1080p/RARBG.txt', 'Elf.2003.1080p/Sample/elf-sample.mkv']
    tv = plan_tv('L', '/x', [E('Show/Show.S01E01.720p.mkv', 500), E('Show2/Show.S01E01.1080p.mkv', 900)], o)
    assert tv.junk == [] and tv.moves == []          # duplicate episode is left for Sonarr to decide


def test_plex_names_win_over_guessing():
    p = plan_movies('L', '/x', [E('Leon.1994.1080p/Leon.1994.1080p.mkv'), E('Face.Off.1997.mkv')], O,
                    plex_names={'Leon.1994.1080p/Leon.1994.1080p.mkv': 'Léon: The Professional (1994)',
                                'Face.Off.1997.mkv': 'Face/Off (1997)'})
    assert sorted(d for _s, d in p.moves) == ['Face-Off (1997)/Face-Off (1997).mkv',
                                              'Léon - The Professional (1994)/Léon - The Professional (1994).mkv']
    tv = plan_tv('L', '/x', [E('Paradise/Paradise.2025.S01E01.mkv'), E('Paradise.S02E01.mkv')], O,
                 plex_names={'Paradise/Paradise.2025.S01E01.mkv': 'Paradise (2025)'})
    assert sorted(d for _s, d in tv.moves) == ['Paradise (2025)/Season 01/Paradise (2025) - S01E01.mkv',
                                               'Paradise (2025)/Season 02/Paradise (2025) - S02E01.mkv']


# ------------------------------------------------------------------ applier

def _plan(tmp_path, files):
    lib = tmp_path / 'lib'
    make_tree(str(lib), files)
    return lib, plan_movies('Movies', str(lib), fs.inventory(str(lib)), O)


def test_cleanup_goes_to_a_dated_folder_and_can_be_purged(tmp_path):
    lib, p = _plan(tmp_path, {'Elf.2003/Elf.2003.mkv': 900, 'Elf.2003/RARBG.txt': 1})
    q = tmp_path / 'cleanup'
    res = applier.apply_plan(p, str(q), str(tmp_path / 'logs'), today='2026-01-01')
    assert res.errors == []
    assert (q / 'Movies' / '2026-01-01' / 'Elf.2003' / 'RARBG.txt').exists()
    assert applier.purge_cleanup(str(q), 'Movies', 30, today=dt.date(2026, 1, 20)) == []
    removed = applier.purge_cleanup(str(q), 'Movies', 30, today=dt.date(2026, 2, 5))
    assert len(removed) == 1 and not (q / 'Movies' / '2026-01-01').exists()


def test_cleanup_inside_the_library_is_hidden_from_plex(tmp_path):
    lib, p = _plan(tmp_path, {'Elf.2003/Elf.2003.mkv': 900, 'Elf.2003/RARBG.txt': 1})
    res = applier.apply_plan(p, str(lib / '_PlexCleanup'), str(tmp_path / 'logs'))
    assert res.errors == []
    assert '_PlexCleanup/*' in (lib / '.plexignore').read_text()
    again = plan_movies('Movies', str(lib), fs.inventory(str(lib)), O)
    assert again.moves == [] and again.junk == []          # its own cleanup folder is not junk
    applier.ensure_plexignore(str(lib), str(lib / '_PlexCleanup'))
    assert (lib / '.plexignore').read_text().count('_PlexCleanup/*') == 1


def test_interrupted_run_can_still_be_undone(tmp_path):
    lib, p = _plan(tmp_path, {'Elf.2003/Elf.2003.mkv': 900, 'Heat.1995.mkv': 800, 'Elf.2003/RARBG.txt': 1})
    before = snapshot(lib)
    res = applier.apply_plan(p, str(tmp_path / 'q'), str(tmp_path / 'logs'))
    # simulate a crash: drop the closing line, as if the process died mid-run
    lines = open(res.log_path, encoding='utf-8').read().splitlines()
    open(res.log_path, 'w', encoding='utf-8').write('\n'.join(lines[:-1]) + '\n{"truncat')
    log = applier.read_log(res.log_path)
    assert log.interrupted and len(log.ops) == 3
    assert applier.undo(res.log_path).errors == []
    assert snapshot(lib) == before


def test_old_json_change_logs_still_undo(tmp_path):
    lib, p = _plan(tmp_path, {'Heat.1995.mkv': 800})
    before = snapshot(lib)
    res = applier.apply_plan(p, str(tmp_path / 'q'), str(tmp_path / 'logs'))
    log = applier.read_log(res.log_path)
    old = str(tmp_path / 'logs' / 'old.json')
    json.dump({'library': 'Movies', 'base': log.base, 'ops': [list(o) for o in log.ops]}, open(old, 'w'))
    assert applier.undo(old).errors == [] and snapshot(lib) == before


def test_never_copies_between_disks(tmp_path, monkeypatch):
    lib, p = _plan(tmp_path, {'Elf.2003/Elf.2003.mkv': 900, 'Elf.2003/RARBG.txt': 1})
    monkeypatch.setattr(fs, 'same_device', lambda a, b: False)
    res = applier.apply_plan(p, str(tmp_path / 'other-disk'), str(tmp_path / 'logs'))
    assert res.cleaned == 0 and any('different disk' in e for e in res.errors)
    assert (lib / 'Elf.2003' / 'RARBG.txt').exists()
    assert not (tmp_path / 'other-disk').exists()


def test_move_refuses_cross_device(tmp_path, monkeypatch):
    src = tmp_path / 'a.txt'
    src.write_text('x')

    def boom(a, b):
        raise OSError(errno.EXDEV, 'Invalid cross-device link')
    monkeypatch.setattr(os, 'rename', boom)
    with pytest.raises(OSError, match='refusing to copy'):
        fs.move(str(src), str(tmp_path / 'sub' / 'a.txt'))
    assert src.exists() and not (tmp_path / 'sub').exists()


def test_stops_after_repeated_failures(tmp_path, monkeypatch):
    files = {f'Movie.{y}.mkv': 900 for y in range(1950, 1990)}
    lib, p = _plan(tmp_path, files)

    def denied(src, dst):
        raise PermissionError(13, 'Permission denied')
    monkeypatch.setattr(fs, 'move', denied)
    res = applier.apply_plan(p, str(tmp_path / 'q'), str(tmp_path / 'logs'))
    assert len(res.errors) == applier.MAX_FAILURES_IN_A_ROW + 1
    assert 'stopped after' in res.errors[-1]


def test_preflight(tmp_path, monkeypatch):
    lib = tmp_path / 'lib'
    lib.mkdir()
    assert applier.preflight(str(lib), str(tmp_path / 'q'), str(tmp_path)) is None
    monkeypatch.setattr(applier.shutil, 'disk_usage', lambda p: type('U', (), {'free': 10 * 2 ** 20})())
    assert 'MB free' in applier.preflight(str(lib), str(tmp_path / 'q'), str(tmp_path))


# ------------------------------------------------------------------ plex matches

class R:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return {'MediaContainer': self.data}


class PlexAPI:
    def get(self, url, headers=None, params=None, timeout=None):
        t = (params or {}).get('type')
        if t == 1:
            return R({'Metadata': [
                {'title': 'Léon: The Professional', 'year': 1994, 'guid': 'plex://movie/5d77',
                 'Media': [{'Part': [{'file': '/data/movies/Leon/Leon.mkv'}]}]},
                {'title': 'Leon2', 'guid': 'local://55', 'Media': [{'Part': [{'file': '/data/movies/x/x.mkv'}]}]}]})
        if t == 2:
            return R({'Metadata': [{'ratingKey': 7, 'title': 'Paradise', 'year': 2025, 'guid': 'plex://show/1'},
                                   {'ratingKey': 8, 'title': 'Mystery', 'guid': 'local://9'}]})
        if t == 4:
            return R({'Metadata': [
                {'grandparentRatingKey': 7, 'Media': [{'Part': [{'file': '/data/tv/Paradise/S01E01.mkv'}]}]},
                {'grandparentRatingKey': 8, 'Media': [{'Part': [{'file': '/data/tv/Mystery/a.mkv'}]}]},
                {'grandparentRatingKey': 8, 'Media': [{'Part': [{'file': '/data/tv/Mystery/b.mkv'}]}]}]})
        raise AssertionError(params)


def test_matched_names_movies_and_tv():
    names, unmatched = plex.matched_names('http://p', 't', '1', 'movies', session=PlexAPI())
    assert names == {'/data/movies/Leon/Leon.mkv': 'Léon: The Professional (1994)'}
    assert unmatched == ['/data/movies/x/x.mkv']
    names, unmatched = plex.matched_names('http://p', 't', '2', 'tv', session=PlexAPI())
    assert names == {'/data/tv/Paradise/S01E01.mkv': 'Paradise (2025)'}
    assert unmatched == ['/data/tv/Mystery']


# ------------------------------------------------------------------ notifications

def test_notification_kinds():
    assert notify.kind_of('https://discord.com/api/webhooks/1/abc') == 'discord'
    assert notify.kind_of('https://ntfy.sh/my-plex') == 'ntfy'
    assert notify.kind_of('ntfy://ntfy.example.com/plex') == 'ntfy'
    assert notify.kind_of('smtp://u:p@mail.example.com:587/?to=a@b.c') == 'email'
    assert notify.kind_of('https://example.com/hook') == 'webhook'
    assert notify.kind_of('hello') == 'unknown'


class Post:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def post(self, url, json=None, data=None, headers=None, timeout=None):
        self.calls.append((url, json, data, headers))
        s = self

        class Resp:
            def raise_for_status(self):
                if s.fail:
                    raise RuntimeError('500')
        return Resp()


def test_send_formats_per_service():
    s = Post()
    errs = notify.send(['https://discord.com/api/webhooks/1/abc', 'ntfy://ntfy.example.com/plex',
                        'https://example.com/hook'], 'Title', 'Body', session=s)
    assert errs == []
    assert s.calls[0][1] == {'content': '**Title**\nBody'}
    assert s.calls[1][0] == 'https://ntfy.example.com/plex' and s.calls[1][2] == b'Body'
    assert s.calls[1][3]['Title'] == 'Title'
    assert s.calls[2][1] == {'title': 'Title', 'message': 'Body'}
    errs = notify.send(['https://discord.com/api/webhooks/1/secret', 'nonsense'], 'T', 'B', session=Post(fail=True))
    assert len(errs) == 2 and 'secret' not in errs[0]


def test_when_to_notify(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, 'send', lambda urls, title, msg, **k: sent.append((title, msg)) or [])
    cfg = C.Config(notify=C.NotifyConfig(urls=['https://ntfy.sh/x']))
    quiet = cli.RunSummary('apply', 'now', [cli.LibraryResult('Movies', '/m')])
    cli._notify(cfg, quiet)
    assert sent == []                                   # nothing happened: stay quiet
    busy = cli.RunSummary('apply', 'now', [cli.LibraryResult('Movies', '/m', moved=3, cleaned=2)])
    cli._notify(cfg, busy)
    assert 'renamed/moved 3' in sent[-1][1]
    broken = cli.RunSummary('apply', 'now', [cli.LibraryResult('TV', '/t', error='folder /t not found')])
    cfg.notify.when = 'errors'
    cli._notify(cfg, broken)
    assert sent[-1][0].endswith('problem') and 'PROBLEM' in sent[-1][1]


# ------------------------------------------------------------------ commands

def _cfg(tmp_path, extra=''):
    lib = tmp_path / 'Movies'
    make_tree(str(lib), {'Elf.2003.1080p/Elf.2003.1080p.mkv': 100, 'Elf.2003.1080p/RARBG.txt': 1})
    p = tmp_path / 'config.yaml'
    p.write_text(f'libraries: [{{name: Movies, type: movies, path: "{lib.as_posix()}"}}]\n'
                 f'state_dir: "{(tmp_path / "state").as_posix()}"\n'
                 f'overrides_file: "{(tmp_path / "overrides.yaml").as_posix()}"\n'
                 f'sample_max_mb: 0\nplex: {{token: none-here}}\n' + extra, encoding='utf-8')
    return str(p), lib


def test_mode_command(tmp_path, capsys):
    p, _ = _cfg(tmp_path)
    assert cli.main(['--config', p, 'mode']) == 0 and capsys.readouterr().out.strip() == 'preview'
    assert cli.main(['--config', p, 'mode', 'apply']) == 0
    assert C.load(p).apply
    assert cli.main(['--config', p, 'mode', 'preview']) == 0
    assert not C.load(p).apply


def test_rename_command(tmp_path):
    p, lib = _cfg(tmp_path)
    assert cli.main(['--config', p, 'rename', 'Elf.2003.1080p', 'Elf (2003) {edition-Holiday}']) == 0
    movies, tv = C.load_overrides(str(tmp_path / 'overrides.yaml'))
    assert movies == {'Elf.2003.1080p': 'Elf (2003) {edition-Holiday}'} and tv == {}
    assert cli.main(['--config', p, 'rename', '--tv', 'Bluey', 'Bluey (2018)']) == 0
    assert C.load_overrides(str(tmp_path / 'overrides.yaml'))[1] == {'Bluey': 'Bluey (2018)'}


def test_preview_reports_what_is_new_and_status(tmp_path, capsys):
    p, lib = _cfg(tmp_path)
    assert cli.main(['--config', p, 'plan']) == 0
    assert cli.main(['--config', p, 'plan']) == 0
    reports = sorted((tmp_path / 'state' / 'reports').iterdir())
    assert 'NEW SINCE THE LAST REPORT (2)' in reports[0].read_text(encoding='utf-8') or len(reports) == 1
    assert 'NEW SINCE THE LAST REPORT (0)' in reports[-1].read_text(encoding='utf-8')
    capsys.readouterr()
    assert cli.main(['--config', p, 'status', '--offline']) == 0
    out = capsys.readouterr().out
    assert 'preview' in out and '1 renames and 1 junk files waiting' in out


def test_apply_run_stops_on_unwritable_library(tmp_path, monkeypatch):
    p, lib = _cfg(tmp_path, 'mode: apply\n')
    monkeypatch.setattr(applier, 'preflight', lambda *a: 'cannot write to the share')
    assert cli.main(['--config', p, 'run', '--skip-subtitles']) == 1
    assert (lib / 'Elf.2003.1080p' / 'RARBG.txt').exists()
    state = json.load(open(tmp_path / 'state' / 'state.json'))
    assert state['last_run']['libraries'][0]['error'] == 'cannot write to the share'
