"""Command line: plexlm run | plan | status | subtitles | undo | history | rename | mode | check | setup |
self-update."""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import logging
import logging.handlers
import os
import re
import shutil
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from . import __version__, applier, discovery, fs, notify, plex, report
from . import config as C
from .opensubtitles import Client, OpenSubtitlesError
from .planner import plan_library
from .subtitles import SubtitleSummary, fetch_missing, find_targets

log = logging.getLogger('plexlm')


# ------------------------------------------------------------------ run summary

@dataclass
class LibraryResult:
    name: str
    path: str
    error: Optional[str] = None
    moves: int = 0
    junk: int = 0
    junk_bytes: int = 0
    notes: int = 0
    skipped: int = 0
    new_items: int = 0
    unmatched: int = 0
    moved: int = 0
    cleaned: int = 0
    apply_errors: int = 0
    purged: int = 0
    report: Optional[str] = None
    undo_log: Optional[str] = None


@dataclass
class RunSummary:
    mode: str
    started: str
    libraries: List[LibraryResult] = field(default_factory=list)
    subtitles_downloaded: int = 0
    subtitles_not_found: int = 0
    subtitles_would_search: int = 0
    subtitles_quota_hit: bool = False
    errors: List[str] = field(default_factory=list)
    finished: Optional[str] = None

    @property
    def problems(self) -> bool:
        return bool(self.errors or any(l.error or l.apply_errors for l in self.libraries))

    @property
    def changed(self) -> bool:
        return bool(self.subtitles_downloaded or any(l.moved or l.cleaned for l in self.libraries))

    @property
    def news(self) -> bool:
        return any(l.new_items for l in self.libraries)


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
            pass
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
    for k in ('subtitles', 'probe', 'opensubtitles', 'last_plan'):
        data.setdefault(k, {})
    return data


def _save_state(cfg: C.Config, state: dict) -> None:
    path = _state_path(cfg)
    tmp = path + '.tmp'
    os.makedirs(cfg.state_dir, exist_ok=True)
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def _library_problem(lib: C.Library) -> Optional[str]:
    """Refuse to work on a library folder that is missing or empty (e.g. the share is not mounted)."""
    if not os.path.isdir(fs.lp(lib.path)):
        return f'folder {lib.path} not found (is the drive/share mounted?)'
    try:
        if not os.listdir(fs.lp(lib.path)):
            return f'folder {lib.path} is empty (is the drive/share mounted?)'
    except OSError as e:
        return f'cannot read {lib.path}: {e}'
    return None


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


def _plex_sections(cfg: C.Config) -> List[dict]:
    token = cfg.plex.effective_token()
    if not token:
        return []
    try:
        return plex.sections(cfg.plex.url, token)
    except Exception as e:
        log.warning('could not reach Plex at %s: %s', cfg.plex.url, e)
        return []


def _plex_names(cfg: C.Config, lib: C.Library, sections: List[dict]):
    """-> ({rel path: 'Title (Year)'}, [unmatched rel paths]) from Plex, or empty when unavailable."""
    if not sections:
        return {}, []
    key = lib.plex_key or discovery.section_key_for(lib.path, lib.type, sections, cfg.plex.path_map)
    if not key:
        return {}, []
    try:
        names, unmatched = plex.matched_names(cfg.plex.url, cfg.plex.effective_token(), key, lib.type)
    except Exception as e:
        log.warning('%s: could not read matches from Plex: %s', lib.name, e)
        return {}, []
    rel_names = discovery.to_relative(names, lib.path, cfg.plex.path_map) if cfg.use_plex_names else {}
    rel_unmatched = sorted(discovery.to_relative({u: '' for u in unmatched}, lib.path, cfg.plex.path_map))
    return rel_names, rel_unmatched


# ------------------------------------------------------------------ steps

def _tidy(cfg: C.Config, libs: List[C.Library], apply: bool, summary: RunSummary, state: dict) -> List[C.Library]:
    movies_ov, tv_ov = C.load_overrides(cfg.overrides_file)
    opts = cfg.plan_options()
    sections = _plex_sections(cfg)
    changed = []
    for lib in libs:
        res = LibraryResult(lib.name, lib.path)
        summary.libraries.append(res)
        problem = _library_problem(lib)
        if problem:
            res.error = problem
            log.error('%s: %s', lib.name, problem)
            continue
        names, unmatched = _plex_names(cfg, lib, sections)
        entries = fs.inventory(lib.path)
        plan = plan_library(lib.type, lib.name, lib.path, entries, opts,
                            movies_ov if lib.type == 'movies' else tv_ov, names)
        plan.notes += [f'PLEX COULD NOT MATCH (add an override or fix it in Plex): {u}' for u in unmatched]
        res.unmatched = len(unmatched)

        previous = set(state['last_plan'].get(lib.name, []))
        current = plan.items()
        new = [i for i in current if i not in previous]
        state['last_plan'][lib.name] = current if not apply else []
        res.moves, res.junk, res.junk_bytes = len(plan.moves), len(plan.junk), plan.junk_bytes
        res.notes, res.skipped, res.new_items = len(plan.notes), len(plan.skipped), len(new)

        blocker = applier.preflight(lib.path, cfg.quarantine_for(lib), cfg.state_dir) \
            if apply and not plan.empty else None
        if plan.empty and not plan.notes:
            log.info('%s: nothing to change', lib.name)
        else:
            try:
                res.report = report.write(plan, cfg.report_dir, applied=apply and not plan.empty and not blocker,
                                          new_items=None if apply else new, junk_only=not cfg.rename)
            except OSError as e:
                log.error('%s: could not write the report: %s', lib.name, e)
            log.info('%s: %d renames/moves, %d junk files (%.2f GB), %d notes, %d skipped, %d new - report: %s',
                     lib.name, res.moves, res.junk, res.junk_bytes / 2 ** 30, res.notes, res.skipped, len(new),
                     res.report)
        if blocker:
            res.error = blocker
            log.error('%s: not making changes: %s', lib.name, blocker)
            continue
        if apply and not plan.empty:
            r = applier.apply_plan(plan, cfg.quarantine_for(lib), cfg.log_dir)
            res.moved, res.cleaned, res.apply_errors = r.moved, r.cleaned, len(r.errors)
            res.undo_log = os.path.basename(r.log_path)
            log.info('%s: moved %d, cleaned %d, %d errors - undo with: sudo plexlm undo %s',
                     lib.name, r.moved, r.cleaned, len(r.errors), res.undo_log)
            if r.changed:
                changed.append(lib)
        if apply and cfg.cleanup_retention_days > 0:
            gone = applier.purge_cleanup(cfg.quarantine_for(lib), lib.name, cfg.cleanup_retention_days)
            res.purged = len(gone)
            if gone:
                log.info('%s: deleted %d cleanup folder(s) older than %d days', lib.name, len(gone),
                         cfg.cleanup_retention_days)
    return changed


def _subtitles(cfg: C.Config, libs: List[C.Library], apply: bool, summary: RunSummary,
               state: dict) -> List[C.Library]:
    sc = cfg.subtitles
    if not sc.enabled:
        return []
    if not sc.configured:
        log.info('subtitles: skipped (run `sudo plexlm setup` to add an OpenSubtitles account)')
        return []

    def factory():
        o = sc.opensubtitles
        client = Client(o.api_key, o.username, o.password, cache=state['opensubtitles'])
        client.login()
        return client

    changed = []
    try:
        for lib in libs:
            if _library_problem(lib):
                continue
            targets = list(find_targets(lib, cfg.plan_options().ignore))
            s: SubtitleSummary = fetch_missing(targets, sc, factory, state['subtitles'], dry_run=not apply,
                                               probe_cache=state['probe'])
            summary.subtitles_downloaded += len(s.downloaded)
            summary.subtitles_not_found += s.not_found
            summary.subtitles_would_search += s.would_search
            summary.subtitles_quota_hit = summary.subtitles_quota_hit or s.quota_hit
            if apply:
                log.info('%s subtitles: %d downloaded, %d not found, %d already had subs, %d built-in, '
                         '%d waiting to retry, %d errors%s', lib.name, len(s.downloaded), s.not_found,
                         s.already_have, s.embedded, s.waiting_retry, len(s.errors),
                         ' (daily download limit reached)' if s.quota_hit else '')
            else:
                log.info('%s subtitles (preview): would search for %d missing subtitles', lib.name, s.would_search)
            for e in s.errors[:20]:
                log.warning('subtitles: %s', e)
            if s.downloaded:
                changed.append(lib)
            if s.quota_hit:
                break
    except OpenSubtitlesError as e:
        summary.errors.append(f'subtitles: {e}')
        log.error('subtitles: %s', e)
    return changed


def _refresh_plex(cfg: C.Config, paths: List[str]) -> None:
    token = cfg.plex.effective_token()
    if not paths or not token or not cfg.plex.refresh_after_changes:
        return
    try:
        inverse = {v: k for k, v in cfg.plex.path_map.items()}
        titles = plex.refresh(cfg.plex.url, token, [discovery.map_path(p, inverse) for p in paths])
        log.info('asked Plex to rescan: %s', ', '.join(titles))
    except Exception as e:  # never fail the run because Plex is down
        log.warning('could not ask Plex to rescan: %s', e)


def summary_text(s: RunSummary) -> str:
    preview = s.mode != 'apply'
    lines = []
    for l in s.libraries:
        if l.error:
            lines.append(f'{l.name}: PROBLEM - {l.error}')
            continue
        if preview:
            text = f'{l.name} (preview): would rename/move {l.moves}, clean {l.junk} ({l.junk_bytes / 2 ** 30:.1f} GB)'
            if l.new_items:
                text += f'; {l.new_items} new since the last report'
        else:
            text = f'{l.name}: renamed/moved {l.moved}, cleaned {l.cleaned} ({l.junk_bytes / 2 ** 30:.1f} GB)'
            if l.apply_errors:
                text += f', {l.apply_errors} errors'
        if l.notes:
            text += f'; {l.notes} need a look'
        if l.unmatched:
            text += f'; Plex could not match {l.unmatched}'
        lines.append(text)
    if s.subtitles_downloaded or s.subtitles_not_found:
        lines.append(f'Subtitles: {s.subtitles_downloaded} downloaded, {s.subtitles_not_found} not found'
                     + (' (daily limit reached)' if s.subtitles_quota_hit else ''))
    elif preview and s.subtitles_would_search:
        lines.append(f'Subtitles (preview): {s.subtitles_would_search} missing')
    lines += [f'Error: {e}' for e in s.errors]
    lines.append('Details: sudo plexlm status')
    return '\n'.join(lines)


def _notify(cfg: C.Config, s: RunSummary) -> None:
    n = cfg.notify
    if not n.urls:
        return
    if n.when == 'errors' and not s.problems:
        return
    if n.when == 'changes' and not (s.problems or s.changed or s.news):
        return
    title = 'Plex Library Manager: ' + ('problem' if s.problems else 'run finished' if s.mode == 'apply'
                                         else 'preview ready')
    for e in notify.send(n.urls, title, summary_text(s), problem=s.problems):
        log.warning('notification failed: %s', e)


# ------------------------------------------------------------------ commands

def cmd_run(cfg: C.Config, args) -> int:
    apply = cfg.apply if args.apply is None else args.apply
    summary = RunSummary('apply' if apply else 'report', dt.datetime.now().isoformat(timespec='seconds'))
    log.info('plexlm %s - mode: %s%s', __version__, 'apply' if apply else 'preview only (nothing will be changed)',
             '' if cfg.rename else ', junk only (rename: false)')
    with _lock(cfg.state_dir):
        state = _load_state(cfg)
        try:
            libs = _libraries(cfg, args.library)
            changed: List[C.Library] = []
            if not args.skip_tidy:
                changed += _tidy(cfg, libs, apply, summary, state)
            if not args.skip_subtitles:
                changed += [l for l in _subtitles(cfg, libs, apply, summary, state) if l not in changed]
            if apply:
                _refresh_plex(cfg, [lib.path for lib in changed])
        except SystemExit as e:
            summary.errors.append(str(e.code))
            raise
        finally:
            summary.finished = dt.datetime.now().isoformat(timespec='seconds')
            if not args.skip_tidy:
                state['last_run'] = asdict(summary)
            _save_state(cfg, state)
            _notify(cfg, summary)
    return 1 if summary.problems else 0


def cmd_plan(cfg: C.Config, args) -> int:
    args.apply, args.skip_subtitles, args.skip_tidy = False, True, False
    return cmd_run(cfg, args)


def cmd_subtitles(cfg: C.Config, args) -> int:
    args.skip_tidy, args.skip_subtitles = True, False
    return cmd_run(cfg, args)


def _find_log(cfg: C.Config, name: str) -> str:
    for candidate in (name, os.path.join(cfg.log_dir, name)):
        if os.path.exists(candidate):
            return candidate
    raise SystemExit(f'no change log {name} (see: sudo plexlm history)')


def cmd_undo(cfg: C.Config, args) -> int:
    path = _find_log(cfg, args.log)
    with _lock(cfg.state_dir):
        res = applier.undo(path)
    log.info('undo: restored %d files, %d errors (details: %s)', res.moved, len(res.errors), res.log_path)
    for e in res.errors[:50]:
        log.warning('undo: %s', e)
    if res.moved:
        _refresh_plex(cfg, [applier.read_log(path).base])
    return 1 if res.errors else 0


def cmd_history(cfg: C.Config, args) -> int:
    names = list(applier.change_logs(cfg.log_dir))[:args.limit]
    if not names:
        print('no changes have been made yet')
        return 0
    for f in names:
        try:
            d = applier.read_log(os.path.join(cfg.log_dir, f))
        except (OSError, ValueError, KeyError):
            continue
        stem = f.rsplit('.', 1)[0]
        undone = os.path.exists(os.path.join(cfg.log_dir, stem + '.undo.json'))
        flags = ('  (interrupted)' if d.interrupted else '') + ('  (undone)' if undone else '')
        print(f'{f}  {d.library}: {len(d.ops)} file operations, {len(d.errors)} errors{flags}')
    return 0


def _next_timer() -> Optional[str]:
    if not shutil.which('systemctl'):
        return None
    try:
        out = subprocess.run(['systemctl', 'list-timers', 'plexlm.timer', '--no-pager', '--no-legend'],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out.split('  ')[0].strip() if out else 'timer not active (sudo systemctl enable --now plexlm.timer)'


def cmd_status(cfg: C.Config, args) -> int:
    state = _load_state(cfg)
    print(f'Plex Library Manager {__version__}')
    print(f'  mode:        {"apply (makes changes)" if cfg.apply else "preview (reports only)"}'
          f'{"" if cfg.rename else ", junk only (rename: false)"}')
    nxt = _next_timer()
    if nxt:
        print(f'  next run:    {nxt}')
    last = state.get('last_run')
    if not last:
        print('  last run:    none yet (sudo systemctl start plexlm)')
    else:
        print(f'  last run:    {last.get("started")} ({"apply" if last.get("mode") == "apply" else "preview"})')
        for l in last.get('libraries', []):
            if l.get('error'):
                print(f'    {l["name"]}: PROBLEM - {l["error"]}')
                continue
            if last.get('mode') == 'apply':
                line = f'    {l["name"]}: renamed/moved {l.get("moved", 0)}, cleaned {l.get("cleaned", 0)}'
            else:
                line = (f'    {l["name"]}: {l.get("moves", 0)} renames and {l.get("junk", 0)} junk files waiting'
                        f' ({l.get("new_items", 0)} new)')
            extras = [f'{l["notes"]} need a look' if l.get('notes') else '',
                      f'Plex could not match {l["unmatched"]}' if l.get('unmatched') else '']
            print(line + ''.join(f'; {x}' for x in extras if x))
            if l.get('report'):
                print(f'      report: {l["report"]}')
        subs = (f'{last.get("subtitles_downloaded", 0)} downloaded, {last.get("subtitles_not_found", 0)} not found'
                if last.get('mode') == 'apply' else f'{last.get("subtitles_would_search", 0)} missing')
        print(f'  subtitles:   {subs}' + (' (daily limit reached)' if last.get('subtitles_quota_hit') else ''))
        for e in last.get('errors', []):
            print(f'  error:       {e}')
    try:
        libs = cfg.resolve_libraries()
    except C.ConfigError:
        libs = []
    for lib in libs:
        q = os.path.join(cfg.quarantine_for(lib), applier._slug(lib.name))
        if os.path.isdir(q):
            files, size = applier.folder_size(q)
            purge = (f', auto-deleted after {cfg.cleanup_retention_days} days' if cfg.cleanup_retention_days
                     else ', kept until you delete it')
            print(f'  cleanup:     {lib.name}: {files} files, {size / 2 ** 30:.2f} GB in {q}{purge}')
    if not args.offline:
        try:
            from .updater import is_newer, latest_release
            rel = latest_release(cfg.updates.repo)
            print(f'  version:     {__version__} installed, {rel.version} latest'
                  + (' - update available (sudo plexlm self-update)' if is_newer(rel.version) else ' - up to date'))
        except Exception as e:
            print(f'  version:     {__version__} installed (could not check GitHub: {e})')
    return 0


def _needs_root(path: str) -> None:
    folder = os.path.dirname(path) or '.'
    target = path if os.path.exists(path) else folder
    if hasattr(os, 'geteuid') and os.geteuid() != 0 and not os.access(target, os.W_OK):
        raise SystemExit(f'changing {path} needs root: run it with sudo')


def cmd_rename(cfg: C.Config, args) -> int:
    current = args.current.rstrip('/\\')
    kind = 'movies' if args.movie else 'tv' if args.tv else None
    try:
        libs = cfg.resolve_libraries()
    except C.ConfigError:
        libs = []
    if os.path.isabs(current):
        lib = next((l for l in libs if C._inside(current, l.path)), None)
        if lib:
            kind = kind or lib.type
        current = os.path.basename(current)
    if not kind:
        hits = {l.type for l in libs if os.path.exists(os.path.join(l.path, current))}
        if len(hits) != 1:
            raise SystemExit(f'cannot tell whether "{current}" is a movie or a TV show: add --movie or --tv')
        kind = hits.pop()
    wanted = args.wanted.strip()
    if not re.search(r'\((?:19|20)\d{2}\)', wanted):
        log.warning('"%s" has no (year); Plex matches far more reliably with one, e.g. "Title (1999)"', wanted)
    _needs_root(cfg.overrides_file)
    C.add_override(cfg.overrides_file, kind, current, wanted)
    print(f'Saved: {kind} "{current}" -> "{wanted}" in {cfg.overrides_file}')
    print('It is used from the next run. Preview it now with: sudo plexlm plan')
    return 0


def cmd_mode(cfg: C.Config, args) -> int:
    if not args.mode:
        print('apply' if cfg.apply else 'preview')
        return 0
    path = cfg.source or C.DEFAULT_CONFIG
    _needs_root(path)
    raw = C.read_raw(path)
    raw['mode'] = 'apply' if args.mode == 'apply' else 'report'
    C.save_raw(path, raw)
    print(f'Mode is now {args.mode}.' + (' The next run will make changes (undo with sudo plexlm undo).'
                                         if args.mode == 'apply' else ' Runs will only write reports.'))
    return 0


def cmd_check(cfg: C.Config, args) -> int:
    ok = True

    def say(good: Optional[bool], msg: str) -> None:
        nonlocal ok
        if good is False:
            ok = False
        print(f'[{"ok" if good else ".." if good is None else "!!"}] {msg}')

    say(True, f'plexlm {__version__}, config {cfg.source if os.path.exists(cfg.source) else "(defaults)"}, '
              f'mode: {cfg.mode}{"" if cfg.rename else ", junk only (rename: false)"}')
    token = cfg.plex.effective_token()
    say(bool(token) or None, 'Plex token found' if token else 'no Plex token: libraries must be listed in the config '
        'and Plex will not be asked to rescan')
    try:
        libs = cfg.resolve_libraries()
    except C.ConfigError as e:
        say(False, str(e))
        libs = []
    if cfg.skip_libraries:
        say(None, f'left alone: {", ".join(cfg.skip_libraries)}')
    for lib in libs:
        good = os.path.isdir(lib.path)
        n = len(os.listdir(lib.path)) if good else 0
        say(good and n > 0, f'{lib.name} ({lib.type}): {lib.path} - {n} items' if good
            else f'{lib.name}: {lib.path} not visible here (mount it, or set plex.path_map for Docker)')
        if good:
            probe = os.path.join(lib.path, '.plexlm-write-test')
            try:
                open(probe, 'w').close()
                os.remove(probe)
                say(True, '    library folder is writable')
            except OSError as e:
                say(False, f'    cannot write to the library folder: {e}')
        q = cfg.quarantine_for(lib)
        inside = C._inside(q, lib.path)
        try:
            os.makedirs(q, exist_ok=True)
            probe = os.path.join(q, '.plexlm-write-test')
            open(probe, 'w').close()
            os.remove(probe)
            say(True, f'    cleanup folder {q} is writable' + (' (inside the library, hidden from Plex by '
                                                                '.plexignore)' if inside else ''))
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
            say(True, f'OpenSubtitles login works ({c.base}), languages: {", ".join(sc.languages)}')
        except (OpenSubtitlesError, OSError) as e:
            say(False, f'OpenSubtitles: {e}')
    else:
        say(None, 'subtitles not set up (sudo plexlm setup)')
    if cfg.notify.urls:
        if args.notify_test:
            errs = notify.send(cfg.notify.urls, 'Plex Library Manager test', 'Notifications work.')
            say(not errs, 'test notification sent' if not errs else f'notification failed: {"; ".join(errs)}')
        else:
            say(None, f'notifications: {len(cfg.notify.urls)} destination(s), when: {cfg.notify.when} '
                      f'(send a test with: sudo plexlm check --notify-test)')
    else:
        say(None, 'notifications: off (sudo plexlm setup to add one)')
    apps = discovery.detect_media_apps(docker=False)
    if apps and cfg.rename:
        say(None, f'found {", ".join(apps)}: if they manage or seed these files, set "rename: false" '
                  f'(sudo plexlm setup)')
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


ROOT_COMMANDS = ('setup', 'self-update', 'rename', 'mode')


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

    st = sub.add_parser('status', help='last and next run, waiting changes, cleanup folder, version')
    st.add_argument('--offline', action='store_true', help='do not check GitHub for a newer version')
    st.set_defaults(func=cmd_status)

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

    rn = sub.add_parser('rename', help='set the name for a folder/file the automatic naming gets wrong')
    rn.add_argument('current', help='current folder or file name (as in the report), or its full path')
    rn.add_argument('wanted', help='wanted name, e.g. "The Night Of (2016)"')
    kind = rn.add_mutually_exclusive_group()
    kind.add_argument('--movie', action='store_true')
    kind.add_argument('--tv', action='store_true')
    rn.set_defaults(func=cmd_rename)

    md = sub.add_parser('mode', help='show or switch the mode: preview (reports only) or apply')
    md.add_argument('mode', nargs='?', choices=['preview', 'apply'])
    md.set_defaults(func=cmd_mode)

    c = sub.add_parser('check', help='check Plex, folders, OpenSubtitles, notifications')
    c.add_argument('--notify-test', action='store_true', help='send a test notification')
    c.set_defaults(func=cmd_check)

    sub.add_parser('setup', help='interactive setup (Plex, subtitles, notifications, updates)').set_defaults(
        func=cmd_setup)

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


def _on_sigterm(signum, frame):
    # systemctl stop / shutdown: unwind normally so the change log is closed and state is saved
    raise SystemExit(128 + signum)


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, _on_sigterm)
    if args.func is cmd_setup:
        _setup_logging(None, args.verbose)
        return cmd_setup(args.config, args)
    try:
        cfg = C.load(args.config, allow_missing=(args.config == C.DEFAULT_CONFIG))
    except C.ConfigError as e:
        _setup_logging(None, args.verbose)
        log.error('config: %s', e)
        return 2
    if args.command not in ROOT_COMMANDS:
        _become_service_user(cfg.state_dir)
    _setup_logging(cfg, args.verbose)
    return args.func(cfg, args)


if __name__ == '__main__':
    sys.exit(main())
