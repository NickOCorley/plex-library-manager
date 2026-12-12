"""Human-readable report of a plan."""
from __future__ import annotations

import datetime as dt
import os
from collections import defaultdict
from typing import Iterable, Optional

from .planner import Plan


def render(plan: Plan, applied: Optional[bool] = None) -> str:
    verb = {True: 'APPLIED', False: 'PREVIEW (nothing changed)', None: 'PLAN'}[applied]
    lines = [
        f'{plan.library} ({plan.kind}) - {plan.base}',
        f'{verb}: {len(plan.moves)} renames/moves, {len(plan.junk)} junk files '
        f'({plan.junk_bytes / 2 ** 30:.2f} GB) to the cleanup folder',
        '',
    ]
    if plan.skipped:
        lines.append('==== SKIPPED (still downloading or changed in the last hour) ====')
        lines += sorted(plan.skipped, key=str.lower)
        lines.append('')
    lines.append('==== NEEDS A LOOK ====')
    lines += plan.notes or ['(nothing)']
    folders = defaultdict(list)
    for s, d in plan.moves:
        folders[d.split('/')[0]].append((s, d))
    lines += ['', '==== FOLDERS TOUCHED ====']
    lines += sorted(folders, key=str.lower)
    lines += ['', '==== EVERY MOVE (old -> new) ====']
    for f in sorted(folders, key=str.lower):
        for s, d in sorted(folders[f], key=lambda x: x[1].lower()):
            lines += [s, f'    -> {d}']
    lines += ['', '==== TO THE CLEANUP FOLDER (not deleted) ====']
    for j in plan.junk:
        lines.append(f'{plan.sizes.get(j, 0) / 2 ** 20:10.1f} MB  {j}')
    return '\n'.join(lines) + '\n'


def write(plan: Plan, report_dir: str, applied: Optional[bool], keep: int = 60) -> str:
    os.makedirs(report_dir, exist_ok=True)
    stamp = dt.datetime.now().strftime('%Y%m%d_%H%M%S')
    slug = ''.join(c if c.isalnum() else '_' for c in plan.library)
    path = os.path.join(report_dir, f'{stamp}_{slug}.txt')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(render(plan, applied))
    _prune(report_dir, keep)
    return path


def _prune(folder: str, keep: int) -> None:
    files = sorted((f for f in os.listdir(folder) if f.endswith('.txt')), reverse=True)
    for old in files[keep:]:
        try:
            os.remove(os.path.join(folder, old))
        except OSError:
            pass


def summary_lines(plans: Iterable[Plan]) -> str:
    return '\n'.join(f'  {p.library}: {len(p.moves)} moves, {len(p.junk)} junk, {len(p.notes)} notes, '
                     f'{len(p.skipped)} skipped' for p in plans)
