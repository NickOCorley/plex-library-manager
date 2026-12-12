"""Carry out a Plan, writing a change log that `undo` can reverse exactly.

The log is written one line per file operation as it happens (JSON Lines), so even a run that is killed
halfway (reboot, power cut, `systemctl stop`) can be undone up to the last move it made.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from typing import Iterator, List, Optional, Tuple

from . import fs
from .planner import CLEANUP_DIR, Plan

log = logging.getLogger(__name__)
PLEXIGNORE_LINE = f'{CLEANUP_DIR}/*'
MAX_FAILURES_IN_A_ROW = 25
MIN_FREE_BYTES = 200 * 2 ** 20          # never start changing files with less free space than this for logs


def preflight(base: str, quarantine_root: str, state_dir: str) -> Optional[str]:
    """Problems that must stop a library's run before anything is touched, or None."""
    try:
        free = shutil.disk_usage(state_dir if os.path.isdir(state_dir) else os.path.dirname(state_dir)).free
        if free < MIN_FREE_BYTES:
            return (f'the server disk holding {state_dir} has only {free // 2 ** 20} MB free; not changing '
                    f'anything until there is at least {MIN_FREE_BYTES // 2 ** 20} MB')
    except OSError:
        pass
    probe = os.path.join(base, '.plexlm-write-test')
    try:
        with open(fs.lp(probe), 'w'):
            pass
        os.remove(fs.lp(probe))
    except OSError as e:
        return (f'cannot write to {base} ({e.strerror or e}); check the share permissions and the mount options '
                f'(uid/gid of the service user)')
    if fs.same_device(base, quarantine_root) is False:
        return (f'the cleanup folder {quarantine_root} is on a different disk than {base}; set quarantine_dir '
                f'to a folder on the same share (junk is never copied between disks)')
    return None
DATED = re.compile(r'^\d{4}-\d{2}-\d{2}$')


@dataclass
class ApplyResult:
    log_path: str
    moved: int = 0
    cleaned: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.moved or self.cleaned)


@dataclass
class ChangeLog:
    library: str
    base: str
    quarantine: Optional[str]
    started: str
    ops: List[Tuple[str, str, str]]
    errors: List[str]
    finished: Optional[str]

    @property
    def interrupted(self) -> bool:
        return self.finished is None


def _slug(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('_') or 'library'


class _Writer:
    """Appends one JSON line per operation and syncs it to disk straight away."""

    def __init__(self, path: str, header: dict):
        self.fh = open(path, 'a', encoding='utf-8')
        self._write(header)

    def _write(self, obj) -> None:
        self.fh.write(json.dumps(obj, ensure_ascii=False) + '\n')
        self.fh.flush()
        try:
            os.fsync(self.fh.fileno())
        except OSError:
            pass

    def op(self, ops: list, src: str, dst: str) -> None:
        ops.append(['move', src, dst])
        self._write(['move', src, dst])

    def close(self, footer: dict) -> None:
        self._write(footer)
        self.fh.close()


def ensure_plexignore(base: str, quarantine_root: str) -> bool:
    """When the cleanup folder lives inside the library, tell Plex to skip it. Returns True if written."""
    try:
        rel = os.path.relpath(os.path.abspath(quarantine_root), os.path.abspath(base))
    except ValueError:
        return False
    if rel.startswith('..') or os.path.isabs(rel):
        return False
    pattern = rel.replace(os.sep, '/').rstrip('/') + '/*'
    path = os.path.join(base, '.plexignore')
    try:
        with open(fs.lp(path), encoding='utf-8') as fh:
            if pattern in (line.strip() for line in fh):
                return False
    except OSError:
        pass
    with open(fs.lp(path), 'a', encoding='utf-8') as fh:
        fh.write(f'# added by Plex Library Manager: its cleanup folder is not media\n{pattern}\n')
    return True


def apply_plan(plan: Plan, quarantine_root: str, log_dir: str, today: Optional[str] = None) -> ApplyResult:
    base = plan.base
    day = today or dt.date.today().isoformat()
    qbase = os.path.join(quarantine_root, _slug(plan.library), day)
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S')
    os.makedirs(log_dir, exist_ok=True)
    result = ApplyResult(os.path.join(log_dir, f'{stamp}_{_slug(plan.library)}.jsonl'))
    ops: list = []
    junk = list(plan.junk)
    if junk and fs.same_device(base, quarantine_root) is False:
        result.errors.append(f'cleanup skipped: {quarantine_root} is on a different disk than {base}; junk is '
                             f'only ever moved within the same share, never copied')
        junk = []
    if junk:
        ensure_plexignore(base, quarantine_root)
    w = _Writer(result.log_path, {'library': plan.library, 'base': base, 'quarantine': qbase,
                                  'started': dt.datetime.now().isoformat(timespec='seconds')})
    streak = 0                                     # failures in a row

    def failed(msg: str) -> bool:
        """Record a failure; True when it's time to give up (the share is clearly not writable)."""
        nonlocal streak
        result.errors.append(msg)
        streak += 1
        if streak >= MAX_FAILURES_IN_A_ROW:
            result.errors.append(f'stopped after {streak} failures in a row; nothing else was attempted '
                                 f'(is the share writable for this user?)')
            return True
        return False

    try:
        stopped = False
        for rel in junk:
            src = fs.join(base, rel)
            if not fs.exists(src):
                continue
            dst = fs.unique_path(fs.join(qbase, rel))
            try:
                fs.move(src, dst)
                w.op(ops, src, dst)
                result.cleaned += 1
                streak = 0
            except OSError as e:
                if failed(f'cleanup {rel}: {e}'):
                    stopped = True
                    break

        new_dirs = set()
        for s, d in ([] if stopped else plan.moves):
            src, dst = fs.join(base, s), fs.join(base, d)
            try:
                if not fs.exists(src):
                    raise OSError('source no longer exists')
                if fs.exists(dst):
                    if not fs.same_file(src, dst):
                        raise OSError('target already exists')
                    tmp = dst + '.plexlm-tmp'          # case-only rename
                    fs.move(src, tmp)
                    w.op(ops, src, tmp)
                    src = tmp
                fs.move(src, dst)
                w.op(ops, src, dst)
                result.moved += 1
                streak = 0
                new_dirs.add(d.rsplit('/', 1)[0] if '/' in d else '')
            except OSError as e:
                if failed(f'{s} -> {d}: {e}'):
                    break

        emptied = [a for op in ops for a in fs.ancestors(op[1], base)]
        fs.remove_empty_dirs(emptied, base)
        for rel_dir in sorted(x for x in new_dirs if x):
            _fix_case(base, rel_dir, w, ops)
    finally:
        w.close({'finished': dt.datetime.now().isoformat(timespec='seconds'), 'errors': result.errors})
    for e in result.errors:
        log.warning('%s: %s', plan.library, e)
    return result


def _fix_case(base: str, rel_dir: str, w: _Writer, ops: list) -> None:
    """On case-insensitive shares a folder may keep its old capitalisation; rename it to the wanted one."""
    parent = base
    for part in rel_dir.split('/'):
        try:
            names = os.listdir(fs.lp(parent))
        except OSError:
            return
        if part not in names:
            actual = next((n for n in names if n.lower() == part.lower()), None)
            if actual is None:
                return
            src, dst = os.path.join(parent, actual), os.path.join(parent, part)
            tmp = src + '.plexlm-case'
            fs.move(src, tmp)
            w.op(ops, src, tmp)
            fs.move(tmp, dst)
            w.op(ops, tmp, dst)
        parent = os.path.join(parent, part)


def read_log(path: str) -> ChangeLog:
    """Reads both the line-by-line log (.jsonl) and the single-document log of version 0.1 (.json)."""
    with open(path, encoding='utf-8') as fh:
        text = fh.read()
    if path.endswith('.json'):
        d = json.loads(text)
        return ChangeLog(d.get('library', ''), d['base'], d.get('quarantine'), d.get('started', ''),
                         [tuple(o) for o in d.get('ops', [])], d.get('errors', []), d.get('finished'))
    header, ops, footer = {}, [], {}
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:          # a line cut short by a crash
            continue
        if isinstance(obj, list):
            ops.append(tuple(obj))
        elif 'base' in obj:
            header = obj
        elif 'finished' in obj:
            footer = obj
    return ChangeLog(header.get('library', ''), header['base'], header.get('quarantine'), header.get('started', ''),
                     ops, footer.get('errors', []), footer.get('finished'))


def undo(log_path: str) -> ApplyResult:
    data = read_log(log_path)
    base = data.base
    undo_log = re.sub(r'\.jsonl?$', '', log_path) + '.undo.json'
    result = ApplyResult(undo_log)
    done = []
    for kind, src, dst in reversed(data.ops):
        if kind != 'move':
            continue
        try:
            if not fs.exists(dst):
                raise OSError('file is no longer where the change log says')
            if fs.exists(src) and not fs.same_file(src, dst):
                raise OSError('original location is occupied')
            fs.move(dst, src)
            done.append(['move', dst, src])
            result.moved += 1
        except OSError as e:
            result.errors.append(f'{dst} -> {src}: {e}')
    fs.remove_empty_dirs([a for _k, _s, d in data.ops for a in fs.ancestors(d, base)], base)
    q = data.quarantine
    if q:
        top = os.path.dirname(os.path.dirname(q)) if DATED.match(os.path.basename(q)) else q
        fs.remove_empty_dirs([a for _k, _s, d in data.ops for a in fs.ancestors(d, top)], top)
    with open(undo_log, 'w', encoding='utf-8') as fh:
        json.dump({'undid': log_path, 'ops': done, 'errors': result.errors}, fh, indent=1, ensure_ascii=False)
    return result


def change_logs(log_dir: str) -> Iterator[str]:
    """Change log files, newest first (undo records excluded)."""
    if not os.path.isdir(log_dir):
        return iter(())
    names = [f for f in os.listdir(log_dir)
             if (f.endswith('.jsonl') or f.endswith('.json')) and not f.endswith('.undo.json')]
    return iter(sorted(names, reverse=True))


def purge_cleanup(quarantine_root: str, library: str, days: int, today: Optional[dt.date] = None) -> List[str]:
    """Permanently delete dated cleanup folders older than `days`. Returns the folders removed."""
    if days <= 0:
        return []
    folder = os.path.join(quarantine_root, _slug(library))
    today = today or dt.date.today()
    removed = []
    try:
        names = os.listdir(fs.lp(folder))
    except OSError:
        return removed
    for name in names:
        if not DATED.match(name):
            continue
        try:
            age = (today - dt.date.fromisoformat(name)).days
        except ValueError:
            continue
        if age > days:
            shutil.rmtree(fs.lp(os.path.join(folder, name)), ignore_errors=True)
            removed.append(os.path.join(folder, name))
    return removed


def folder_size(path: str) -> Tuple[int, int]:
    """(files, bytes) under path."""
    files = total = 0
    for dirpath, _dirs, names in os.walk(fs.lp(path)):
        for n in names:
            try:
                total += os.stat(os.path.join(dirpath, n)).st_size
                files += 1
            except OSError:
                pass
    return files, total
