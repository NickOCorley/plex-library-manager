"""Small filesystem helpers that work the same on Linux mounts and Windows UNC paths."""
from __future__ import annotations

import errno
import os
from typing import List, Optional

from .planner import Entry


def lp(path: str) -> str:
    """Long-path-safe form on Windows (\\\\?\\ prefix); unchanged elsewhere."""
    if os.name != 'nt':
        return path
    path = os.path.abspath(path)
    if path.startswith('\\\\?\\'):
        return path
    if path.startswith('\\\\'):
        return '\\\\?\\UNC\\' + path[2:]
    return '\\\\?\\' + path


def join(base: str, rel: str) -> str:
    return os.path.join(base, *rel.split('/'))


def exists(path: str) -> bool:
    return os.path.lexists(lp(path))


def inventory(base: str) -> List[Entry]:
    """Every file under base, as '/'-separated relative paths with size and mtime."""
    out: List[Entry] = []
    root = lp(base)
    for dirpath, _dirs, files in os.walk(root):
        rel_dir = os.path.relpath(dirpath, root)
        for f in files:
            full = os.path.join(dirpath, f)
            try:
                st = os.stat(full)
            except OSError:
                continue
            rel = f if rel_dir == '.' else os.path.join(rel_dir, f)
            out.append(Entry(rel.replace(os.sep, '/'), st.st_size, st.st_mtime))
    return out


def move(src: str, dst: str) -> None:
    """Rename within one filesystem. Never copies: moving between disks (e.g. from a NAS share to the server's
    own disk) raises instead, so a small OS drive can never fill up with copies of media files."""
    os.makedirs(os.path.dirname(lp(dst)), exist_ok=True)
    try:
        os.rename(lp(src), lp(dst))
    except OSError as e:
        if e.errno == errno.EXDEV:
            try:
                os.rmdir(os.path.dirname(lp(dst)))     # don't leave an empty folder behind
            except OSError:
                pass
            raise OSError(errno.EXDEV, 'refusing to copy between disks; the target must be on the same '
                                       'share/disk as the source', dst) from e
        raise


def same_device(a: str, b: str) -> Optional[bool]:
    """True/False when both paths (or their nearest existing parents) can be checked, else None."""
    def dev(p: str) -> Optional[int]:
        p = os.path.abspath(p)
        while True:
            try:
                return os.stat(lp(p)).st_dev
            except OSError:
                parent = os.path.dirname(p)
                if parent == p:
                    return None
                p = parent
    da, db = dev(a), dev(b)
    return None if da is None or db is None else da == db


def same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(lp(a), lp(b))
    except OSError:
        return False


def unique_path(path: str) -> str:
    if not exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 1
    while exists(f'{stem} ({n}){ext}'):
        n += 1
    return f'{stem} ({n}){ext}'


def remove_empty_dirs(dirs, stop_at: str) -> List[str]:
    """Remove each directory (deepest first) if empty, never going above stop_at."""
    removed = []
    stop = os.path.normcase(os.path.abspath(stop_at))
    for d in sorted(set(dirs), key=len, reverse=True):
        d_abs = os.path.abspath(d)
        if not os.path.normcase(d_abs).startswith(stop + os.sep):
            continue
        try:
            if not os.listdir(lp(d_abs)):
                os.rmdir(lp(d_abs))
                removed.append(d_abs)
        except OSError:
            pass
    return removed


def ancestors(path: str, stop_at: str) -> List[str]:
    out = []
    stop = os.path.normcase(os.path.abspath(stop_at))
    d = os.path.dirname(os.path.abspath(path))
    while os.path.normcase(d).startswith(stop + os.sep):
        out.append(d)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return out
