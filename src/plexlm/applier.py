"""Carry out a Plan, writing a change log that `undo` can reverse exactly."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import List

from . import fs
from .planner import Plan

log = logging.getLogger(__name__)


@dataclass
class ApplyResult:
    log_path: str
    moved: int = 0
    cleaned: int = 0
    errors: List[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.moved or self.cleaned)


def _slug(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('_') or 'library'


def _fix_case(base: str, rel_dir: str, ops: list) -> None:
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
            ops.append(['move', src, tmp])
            fs.move(tmp, dst)
            ops.append(['move', tmp, dst])
        parent = os.path.join(parent, part)


def apply_plan(plan: Plan, quarantine_root: str, log_dir: str) -> ApplyResult:
    base = plan.base
    qbase = os.path.join(quarantine_root, _slug(plan.library))
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S')
    os.makedirs(log_dir, exist_ok=True)
    result = ApplyResult(os.path.join(log_dir, f'{stamp}_{_slug(plan.library)}.json'))
    ops: list = []
    started = dt.datetime.now().isoformat(timespec='seconds')
    try:
        for rel in plan.junk:
            src = fs.join(base, rel)
            if not fs.exists(src):
                continue
            dst = fs.unique_path(fs.join(qbase, rel))
            try:
                fs.move(src, dst)
                ops.append(['move', src, dst])
                result.cleaned += 1
            except OSError as e:
                result.errors.append(f'cleanup {rel}: {e}')

        new_dirs = set()
        for s, d in plan.moves:
            src, dst = fs.join(base, s), fs.join(base, d)
            try:
                if not fs.exists(src):
                    raise OSError('source no longer exists')
                if fs.exists(dst):
                    if not fs.same_file(src, dst):
                        raise OSError('target already exists')
                    tmp = dst + '.plexlm-tmp'          # case-only rename
                    fs.move(src, tmp)
                    ops.append(['move', src, tmp])
                    src = tmp
                fs.move(src, dst)
                ops.append(['move', src, dst])
                result.moved += 1
                new_dirs.add(d.rsplit('/', 1)[0] if '/' in d else '')
            except OSError as e:
                result.errors.append(f'{s} -> {d}: {e}')

        emptied = [a for op in ops for a in fs.ancestors(op[1], base)]
        fs.remove_empty_dirs(emptied, base)
        for rel_dir in sorted(x for x in new_dirs if x):
            _fix_case(base, rel_dir, ops)
    finally:
        with open(result.log_path, 'w', encoding='utf-8') as fh:
            json.dump({'library': plan.library, 'base': base, 'quarantine': qbase, 'started': started,
                       'finished': dt.datetime.now().isoformat(timespec='seconds'), 'ops': ops,
                       'errors': result.errors}, fh, indent=1, ensure_ascii=False)
    for e in result.errors:
        log.warning('%s: %s', plan.library, e)
    return result


def undo(log_path: str) -> ApplyResult:
    with open(log_path, encoding='utf-8') as fh:
        data = json.load(fh)
    base = data['base']
    undo_log = os.path.splitext(log_path)[0] + '.undo.json'
    result = ApplyResult(undo_log)
    done = []
    for kind, src, dst in reversed(data['ops']):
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
    emptied = [a for _k, _s, d in data['ops'] for a in fs.ancestors(d, base)]
    fs.remove_empty_dirs(emptied, base)
    q = data.get('quarantine')
    if q:
        fs.remove_empty_dirs([a for _k, _s, d in data['ops'] for a in fs.ancestors(d, q)], q)
    with open(undo_log, 'w', encoding='utf-8') as fh:
        json.dump({'undid': log_path, 'ops': done, 'errors': result.errors}, fh, indent=1, ensure_ascii=False)
    return result
