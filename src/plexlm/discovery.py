"""Find the local Plex server, its token and its library folders, so no paths need to be typed in."""
from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from typing import Dict, List, Mapping, Optional, Sequence

from . import plex

log = logging.getLogger(__name__)

# Where Plex Media Server keeps Preferences.xml (apt/deb install, snap, a few NAS/docker layouts).
PREFERENCE_FILES = (
    '/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml',
    '/var/snap/plexmediaserver/common/Library/Application Support/Plex Media Server/Preferences.xml',
    '/config/Library/Application Support/Plex Media Server/Preferences.xml',
    '/usr/local/plexdata/Plex Media Server/Preferences.xml',
    os.path.expanduser('~/Library/Application Support/Plex Media Server/Preferences.xml'),
)
SECTION_TYPES = {'movie': 'movies', 'show': 'tv'}


def find_token(files: Sequence[str] = PREFERENCE_FILES) -> Optional[str]:
    """Read PlexOnlineToken from the server's Preferences.xml (readable by root and the plex user)."""
    for path in files:
        try:
            root = ET.parse(path).getroot()
        except (OSError, ET.ParseError):
            continue
        token = root.attrib.get('PlexOnlineToken')
        if token:
            return token
    return None


def map_path(path: str, path_map: Mapping[str, str]) -> str:
    """Translate a path as Plex sees it (e.g. inside Docker) to the path on this machine."""
    norm = path.replace('\\', '/')
    for src, dst in sorted(path_map.items(), key=lambda kv: -len(kv[0])):
        s = src.replace('\\', '/').rstrip('/')
        if norm == s or norm.startswith(s + '/'):
            return dst.rstrip('/') + norm[len(s):]
    return path


def libraries_from_plex(url: str, token: str, path_map: Optional[Mapping[str, str]] = None,
                        session=None) -> List[Dict[str, str]]:
    """Every movie/TV folder Plex knows about, as [{name, type, path}]."""
    out = []
    for d in plex.sections(url, token, session):
        kind = SECTION_TYPES.get(d.get('type', ''))
        if not kind:
            continue
        locs = [l.get('path', '') for l in d.get('Location', []) or [] if l.get('path')]
        for i, loc in enumerate(locs):
            name = d.get('title', f'Library {d.get("key")}')
            if len(locs) > 1:
                name = f'{name} ({i + 1})'
            out.append({'name': name, 'type': kind, 'path': map_path(loc, path_map or {})})
    return out


def slug(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('_') or 'library'
