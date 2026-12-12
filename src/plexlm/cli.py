"""Command line: plexlm run | plan | subtitles | undo | history | check | setup | self-update."""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import logging.handlers
import os
import shutil
import sys
from typing import List, Optional

from . import __version__, applier, fs, plex, report
from . import config as C
from .opensubtitles import Client, OpenSubtitlesError
from .planner import plan_library
from .subtitles import fetch_missing, find_targets

log = logging.getLogger('plexlm')


# ------------------------------------------------------------------ plumbing

def _setup_logging(cfg: Optional[C.Config], verbose: bool) -> None:
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter('%(levelname)s %(message)s'))
    root.handlers = [console]
    if cfg:
        try:
            os.makedirs(os.path.join(cfg.state_dir, 'logs'), exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(os.path.join(cfg.state_dir, 'logs', 'plexlm.log'),
                                                      maxBytes=5 * 2 ** 20, backupCount=5, encoding='utf-8')
            fh.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s', '%Y-%m-%d %H:%M:%S'))
            root.addHandler(fh)
        except OSError:
            pass                    # e.g. a normal user running `plexlm --help`-like commands
    logging.getLogger('urllib3').setLevel(logging.WARNING)


@contextlib.contextmanager
def _lock(state_dir: str):
    os.makedirs(state_dir, exist_ok=True)
    fh = open(os.path.join(state_dir, 'plexlm.lock'), 'w')
    try:
        try:
            import fcntl
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit('another plexlm run is already in progress')
        except ImportError:        # Windows: no locking
            pass
        yield
    finally:
        fh.close()


def _state_path(cfg: C.Config) -> str:
    return os.path.join(cfg.state_dir, 'state.json')


def _load_state(cfg: C.Config) -> dict:
    try:
        with open(_state_path(cfg), encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    for k in ('subtitles', 'probe', 'opensubtitles'):
        data.setdefault(k, {})
    return data


def _save_state(cfg: C.Config, state: dict) -> None:
    path = _state_path(cfg)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def _library_ok(lib: C.Library) -> bool:
    """Refuse to work on a library folder that is missing or empty (e.g. the share is not mounted)."""
    if not os.path.isdir(fs.lp(lib.path)):
        log.error('%s: folder %s not found (is the drive/share mounted?)', lib.name, lib.path)
        return False
    try:
        if not os.listdir(fs.lp(lib.path)):
            log.error('%s: folder %s is empty (is the drive/share mounted?)', lib.name, lib.path)
            return False
    except OSError as e:
        log.error('%s: cannot read %s: %s', lib.name, lib.path, e)
        return False
    return True


def _libraries(cfg: C.Config, names: Optional[List[str]] = None) -> List[C.Library]:
    try:
        libs = cfg.resolve_libraries()
    except C.ConfigError as e:
        raise SystemExit(f'ERROR {e}')
    if not names:
        return libs
    wanted = {n.lower() for n in names}
    chosen = [lib for lib in libs if lib.name.lower() in wanted]
    if not chosen:
        raise SystemExit(f'no library named {", ".join(names)}; have: {", ".join(l.name for l in libs)}')
    return chosen


# ------------------------------------------------------------------ steps

def _tidy(cfg: C.Config, libs: List[C.Library], apply: bool) -> List[C.Library]:
    movies_ov, tv_ov = C.load_overrides(cfg.overrides_file)
    opts = cfg.plan_options()
    changed = []
    for lib in libs:
        if not _library_ok(lib):
            continue
        entries = fs.inventory(lib.path)
        plan = plan_library(lib.type, lib.name, lib.path, entries, opts,
                            movies_ov if lib.type == 'movies' else tv_ov)
        path = report.write(plan, cfg.report_dir, applied=apply and not plan.empty)
        log.info('%s: %d renames/moves, %d junk files (%.2f GB), %d notes, %d skipped - report: %s',
                 lib.name, len(plan.moves), len(plan.junk), plan.junk_bytes / 2 ** 30, len(plan.notes),
                 len(plan.skipped), path)
        if apply and not plan.empty:
            res = applier.apply_plan(plan, cfg.quarantine_for(lib), cfg.log_dir)
            log.info('%s: moved %d, cleaned %d, %d errors - undo with: plexlm undo %s',
                     lib.name, res.moved, res.cleaned, len(res.errors), os.path.basename(res.log_path))
            if res.changed:
                changed.append(lib)
    return changed


def _subtitles(cfg: C.Config, libs: List[C.Library], apply: bool) -> List[C.Library]:
    sc = cfg.subtitles
    if not sc.enabled:
        return []
    if not sc.configured:
        log.info('subtitles: skipped (run `sudo plexlm setup` to add an OpenSubtitles account)')
        return []
    state = _load_state(cfg)

    def factory():
        o = sc.opensubtitles
        client = Client(o.api_key, o.username, o.password, cache=state['opensubtitles'])
        client.login()
        return client

    changed = []
    try:
        for lib in libs:
            if not _library_ok(lib):
                continue
            targets = list(find_targets(lib, cfg.plan_options().ignore))
            summary = fetch_missing(targets, sc, factory, state['subtitles'], dry_run=not apply,
                                    probe_cache=state['probe'])
            if apply:
                log.info('%s subtitles: %d downloaded, %d not found, %d already had subs, %d built-in, '
                         '%d waiting to retry, %d errors%s', lib.name, len(summary.downloaded), summary.not_found,
                         summary.already_have, summary.embedded, summary.waiting_retry, len(summary.errors),
                         ' (daily download limit reached)' if summary.quota_hit else '')
            else:
                log.info('%s subtitles (preview): would search for %d missing subtitles', lib.name,
                         summary.would_search)
            for e in summary.errors[:20]:
                log.warning('subtitles: %s', e)
            if summary.downloaded:
                changed.append(lib)
            if summary.quota_hit:
                break
    except OpenSubtitlesError as e:
        log.error('subtitles: %s', e)
    finally:
        _save_state(cfg, state)
    return changed


def _refresh_plex(cfg: C.Config, paths: List[str]) -> None:
    token = cfg.plex.effective_token()
    if not paths or not token or not cfg.plex.refresh_after_changes:
        return
    try:
        titles = plex.refresh(cfg.plex.url, token, [_plex_path(cfg, p) for p in paths])
        log.info('asked Plex to rescan: %s', ', '.join(titles))
    except Exception as e:  # never fail the run because Plex is down
        log.warning('could not ask Plex to rescan: %s', e)


def _plex_path(cfg: C.Config, local: str) -> str:
    """Inverse of plex.path_map: local folder -> the path Plex knows it by."""
    inverse = {v: k for k, v in cfg.plex.path_map.items()}
    from .discovery import map_path
    return map_path(local, inverse)


# ------------------------------------------------------------------ commands

def cmd_run(cfg: C.Config, args) -> int:
    apply = cfg.apply if args.apply is None else args.apply
    log.info('plexlm %s - mode: %s', __version__, 'apply' if apply else 'preview only (nothing will be changed)')
    libs = _libraries(cfg, args.library)
    with _lock(cfg.state_dir):
        changed: List[C.Library] = []
        if not args.skip_tidy:
            changed += _tidy(cfg, libs, apply)
        if not args.skip_subtitles:
            changed += [l for l in _subtitles(cfg, libs, apply) if l not in changed]
        if apply:
            _refresh_plex(cfg, [lib.path for lib in changed])
    return 0


def cmd_plan(cfg: C.Config, args) -> int:
    args.apply, args.skip_subtitles, args.skip_tidy = False, True, False
    return cmd_run(cfg, args)


def cmd_subtitles(cfg: C.Config, args) -> int:
    args.skip_tidy, args.skip_subtitles = True, False
    return cmd_run(cfg, args)


def cmd_undo(cfg: C.Config, args) -> int:
    path = args.log
    if not os.path.exists(path):
        path = os.path.join(cfg.log_dir, args.log)
    if not os.path.exists(path):
        raise SystemExit(f'no change log {args.log} (see: plexlm history)')
    with _lock(cfg.state_dir):
        res = applier.undo(path)
    log.info('undo: restored %d files, %d errors (details: %s)', res.moved, len(res.errors), res.log_path)
    for e in res.errors[:50]:
        log.warning('undo: %s', e)
    if res.moved:
        with open(path, encoding='utf-8') as fh:
            _refresh_plex(cfg, [json.load(fh)['base']])
    return 1 if res.errors else 0


def cmd_history(cfg: C.Config, args) -> int:
    if not os.path.isdir(cfg.log_dir):
        print('no changes have been made yet')
        return 0
    for f in sorted(os.listdir(cfg.log_dir), reverse=True)[:args.limit]:
        if not f.endswith('.json') or f.endswith('.undo.json'):
            continue
        with open(os.path.join(cfg.log_dir, f), encoding='utf-8') as fh:
            d = json.load(fh)
        undone = os.path.exists(os.path.join(cfg.log_dir, f[:-5] + '.undo.json'))
        print(f'{f}  {d.get("library")}: {len(d.get("ops", []))} file operations, {len(d.get("errors", []))} errors'
              f'{"  (undone)" if undone else ""}')
    return 0


def cmd_check(cfg: C.Config, args) -> int:
    ok = True

    def say(good: Optional[bool], msg: str) -> None:
        nonlocal ok
        if good is False:
            ok = False
        print(f'[{"ok" if good else ".." if good is None else "!!"}] {msg}')

    say(True, f'plexlm {__version__}, config {cfg.source if os.path.exists(cfg.source) else "(defaults)"}, '
              f'mode: {cfg.mode}')
    token = cfg.plex.effective_token()
    say(bool(token) or None, 'Plex token found' if token else 'no Plex token: libraries must be listed in the config '
        'and Plex will not be asked to rescan')
    try:
        libs = cfg.resolve_libraries()
    except C.ConfigError as e:
        say(False, str(e))
        libs = []
    for lib in libs:
        good = os.path.isdir(lib.path)
        n = len(os.listdir(lib.path)) if good else 0
        say(good and n > 0, f'{lib.name} ({lib.type}): {lib.path} - {n} items' if good
            else f'{lib.name}: {lib.path} not visible here (mount it, or set plex.path_map for Docker)')
        q = cfg.quarantine_for(lib)
        try:
            os.makedirs(q, exist_ok=True)
            probe = os.path.join(q, '.plexlm-write-test')
            open(probe, 'w').close()
            os.remove(probe)
            say(True, f'    cleanup folder {q} is writable')
            if good and os.stat(q).st_dev != os.stat(lib.path).st_dev:
                say(None, '    cleanup folder is on another disk: junk will be copied, not moved')
        except OSError as e:
            say(False, f'    cleanup folder {q}: {e}')
    try:
        os.makedirs(cfg.state_dir, exist_ok=True)
        say(True, f'state folder {cfg.state_dir} is writable')
    except OSError as e:
        say(False, f'state folder {cfg.state_dir}: {e}')
    movies_ov, tv_ov = C.load_overrides(cfg.overrides_file)
    say(True, f'overrides: {len(movies_ov)} movie, {len(tv_ov)} TV')
    say(True if shutil.which('ffprobe') else None,
        'ffprobe found' if shutil.which('ffprobe') else 'ffprobe not found: built-in subtitles cannot be detected')
    sc = cfg.subtitles
    if sc.enabled and sc.configured:
        try:
            state = _load_state(cfg)
            c = Client(sc.opensubtitles.api_key, sc.opensubtitles.username, sc.opensubtitles.password,
                       cache=state['opensubtitles'])
            c.login(force=True)
            _save_state(cfg, state)
            say(True, f'OpenSubtitles login works ({c.base})')
        except (OpenSubtitlesError, OSError) as e:
            say(False, f'OpenSubtitles: {e}')
    else:
        say(None, 'subtitles not set up (sudo plexlm setup)')
    say(None, f'automatic updates: {"on" if cfg.updates.auto_install else "off"} ({cfg.updates.repo})')
    return 0 if ok else 1


def cmd_setup(cfg_path: str, args) -> int:
    from . import wizard
    if hasattr(os, 'geteuid') and os.geteuid() != 0 and not os.access(os.path.dirname(cfg_path) or '.', os.W_OK):
        raise SystemExit('setup writes to /etc/plexlm: run it with sudo')
    return wizard.run(cfg_path)


def cmd_self_update(cfg: C.Config, args) -> int:
    from .updater import UpdateError, self_update
    if args.auto and not cfg.updates.auto_install:
        log.info('automatic updates are off (updates.auto_install: false)')
        return 0
    try:
        log.info('self-update: %s', self_update(cfg.updates.repo, install=not args.check))
        return 0
    except UpdateError as e:
        log.warning('self-update: %s', e)
        return 1
    except Exception as e:        # network trouble etc.: try again next time
        log.warning('self-update: could not check for updates: %s', e)
        return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog='plexlm', description='Keep a Plex library tidy and fill in missing subtitles.')
    p.add_argument('-c', '--config', default=os.environ.get('PLEXLM_CONFIG', C.DEFAULT_CONFIG))
    p.add_argument('-v', '--verbose', action='store_true')
    p.add_argument('--version', action='version', version=f'plexlm {__version__}')
    sub = p.add_subparsers(dest='command', required=True)

    def lib_arg(sp):
        sp.add_argument('-l', '--library', action='append', help='only this library (by name); repeatable')

    r = sub.add_parser('run', help='tidy libraries, fetch subtitles, refresh Plex (what the nightly timer runs)')
    lib_arg(r)
    g = r.add_mutually_exclusive_group()
    g.add_argument('--apply', dest='apply', action='store_const', const=True, default=None,
                   help='make changes even if the config says mode: report')
    g.add_argument('--dry-run', dest='apply', action='store_const', const=False, help='only write reports')
    r.add_argument('--skip-subtitles', action='store_true')
    r.add_argument('--skip-tidy', action='store_true')
    r.set_defaults(func=cmd_run)

    pl = sub.add_parser('plan', help='write a report of what would change, change nothing')
    lib_arg(pl)
    pl.set_defaults(func=cmd_plan)

    s = sub.add_parser('subtitles', help='only fetch missing subtitles')
    lib_arg(s)
    g = s.add_mutually_exclusive_group()
    g.add_argument('--apply', dest='apply', action='store_const', const=True, default=None)
    g.add_argument('--dry-run', dest='apply', action='store_const', const=False)
    s.set_defaults(func=cmd_subtitles)

    u = sub.add_parser('undo', help='reverse a previous run using its change log')
    u.add_argument('log', help='change log file name (see: plexlm history)')
    u.set_defaults(func=cmd_undo)

    h = sub.add_parser('history', help='list past runs that changed files')
    h.add_argument('-n', '--limit', type=int, default=30)
    h.set_defaults(func=cmd_history)

    sub.add_parser('check', help='check Plex, folders, OpenSubtitles').set_defaults(func=cmd_check)
    sub.add_parser('setup', help='interactive setup (Plex, subtitles, updates)').set_defaults(func=cmd_setup)

    su = sub.add_parser('self-update', help='install the newest release from GitHub')
    su.add_argument('--check', action='store_true', help='only report whether an update exists')
    su.add_argument('--auto', action='store_true', help=argparse.SUPPRESS)   # used by the update timer
    su.set_defaults(func=cmd_self_update)
    return p


def _become_service_user(state_dir: str) -> None:
    """`sudo plexlm plan` etc. run as the user that owns the state folder (the nightly run's user), so files
    are created with the same owner and the same media permissions apply."""
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        return
    try:
        st = os.stat(state_dir)
    except OSError:
        return
    if st.st_uid == 0:
        return
    import pwd
    try:
        name = pwd.getpwuid(st.st_uid).pw_name
        os.setgid(st.st_gid)
        os.initgroups(name, st.st_gid)
        os.setuid(st.st_uid)
    except (KeyError, OSError) as e:
        log.warning('could not switch to the service user: %s', e)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.func is cmd_setup:
        _setup_logging(None, args.verbose)
        return cmd_setup(args.config, args)
    try:
        cfg = C.load(args.config, allow_missing=(args.config == C.DEFAULT_CONFIG))
    except C.ConfigError as e:
        _setup_logging(None, args.verbose)
        log.error('config: %s', e)
        return 2
    if args.func is not cmd_self_update:          # installing packages needs root; everything else does not
        _become_service_user(cfg.state_dir)
    _setup_logging(cfg, args.verbose)
    return args.func(cfg, args)


if __name__ == '__main__':
    sys.exit(main())
