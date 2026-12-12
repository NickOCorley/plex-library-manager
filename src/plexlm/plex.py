"""Ask Plex to rescan the libraries whose folders changed.

Plex's own "scan automatically" relies on file-change notifications, which do not work over SMB/CIFS
mounts, so an explicit refresh after a run is what makes changes show up.
"""
from __future__ import annotations

import logging
import posixpath
from typing import Dict, Iterable, List, Optional, Tuple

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


def _get(s, url: str, token: str, path: str, params: Optional[dict] = None) -> dict:
    r = s.get(f'{url.rstrip("/")}{path}', headers={'X-Plex-Token': token, 'Accept': 'application/json'},
              params=params, timeout=60)
    r.raise_for_status()
    return r.json().get('MediaContainer', {}) or {}


def is_matched(item: dict) -> bool:
    """Plex marks items it could not identify with a local:// guid (or the 'none' agent)."""
    guid = str(item.get('guid') or '')
    return bool(guid) and not guid.startswith('local://') and 'agents.none' not in guid


def _files(item: dict) -> List[str]:
    return [p.get('file') for m in item.get('Media', []) or [] for p in m.get('Part', []) or [] if p.get('file')]


def _name(item: dict) -> Optional[str]:
    title, year = (item.get('title') or '').strip(), item.get('year')
    if not title:
        return None
    return f'{title} ({year})' if year else title


def matched_names(url: str, token: str, section_key: str, kind: str,
                  session: Optional[requests.Session] = None) -> Tuple[Dict[str, str], List[str]]:
    """-> ({file path as Plex sees it: 'Title (Year)'}, [paths of items Plex could not match]).

    Movies map each video file to its movie; TV maps each episode file to its show. Unmatched TV shows are
    reported once, by the folder of their first episode.
    """
    s = session or requests.Session()
    names: Dict[str, str] = {}
    unmatched: List[str] = []
    if kind == 'movies':
        for m in _get(s, url, token, f'/library/sections/{section_key}/all', {'type': 1, 'includeGuids': 1}
                      ).get('Metadata', []) or []:
            files = _files(m)
            if is_matched(m) and _name(m):
                names.update({f: _name(m) for f in files})
            elif files:
                unmatched.append(files[0])
        return names, unmatched

    shows = {}
    for sh in _get(s, url, token, f'/library/sections/{section_key}/all', {'type': 2, 'includeGuids': 1}
                   ).get('Metadata', []) or []:
        shows[str(sh.get('ratingKey'))] = (is_matched(sh), _name(sh))
    reported = set()
    for ep in _get(s, url, token, f'/library/sections/{section_key}/all', {'type': 4}).get('Metadata', []) or []:
        show_key = str(ep.get('grandparentRatingKey'))
        matched, name = shows.get(show_key, (False, None))
        for f in _files(ep):
            if matched and name:
                names[f] = name
            elif show_key not in reported:
                reported.add(show_key)
                unmatched.append(posixpath.dirname(f.replace('\\', '/')))
    return names, unmatched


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
