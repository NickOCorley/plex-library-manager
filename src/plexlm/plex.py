"""Ask Plex to rescan the libraries whose folders changed.

Plex's own "scan automatically" relies on file-change notifications, which do not work over SMB/CIFS
mounts, so an explicit refresh after a run is what makes changes show up.
"""
from __future__ import annotations

import logging
import posixpath
from typing import Iterable, List, Optional

import requests

log = logging.getLogger(__name__)


def _norm(p: str) -> str:
    return posixpath.normpath(p.replace('\\', '/')).rstrip('/').lower()


def _overlap(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return a == b or a.startswith(b + '/') or b.startswith(a + '/')


def sections(url: str, token: str, session: Optional[requests.Session] = None) -> List[dict]:
    s = session or requests.Session()
    r = s.get(f'{url.rstrip("/")}/library/sections', headers={'X-Plex-Token': token, 'Accept': 'application/json'},
              timeout=15)
    r.raise_for_status()
    return r.json().get('MediaContainer', {}).get('Directory', []) or []


def refresh(url: str, token: str, changed_paths: Iterable[str],
            session: Optional[requests.Session] = None) -> List[str]:
    """Refresh every Plex section whose folders overlap a changed path (all sections if none match)."""
    s = session or requests.Session()
    changed = list(changed_paths)
    dirs = sections(url, token, s)
    hits = [d for d in dirs
            if any(_overlap(loc.get('path', ''), c) for loc in d.get('Location', []) or [] for c in changed)]
    if not hits:
        log.info('no Plex library matched %s; refreshing all libraries', ', '.join(changed))
        hits = dirs
    for d in hits:
        r = s.get(f'{url.rstrip("/")}/library/sections/{d["key"]}/refresh', headers={'X-Plex-Token': token},
                  timeout=15)
        r.raise_for_status()
    return [d.get('title', str(d.get('key'))) for d in hits]
