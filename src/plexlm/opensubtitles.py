"""Minimal client for the OpenSubtitles REST API (api.opensubtitles.com, the successor of the .org API).

Same account as opensubtitles.org. You need an API key ("consumer") from
https://www.opensubtitles.com/en/consumers and your username/password for downloads.
"""
from __future__ import annotations

import logging
import os
import struct
import time
from typing import Any, Callable, Dict, List, MutableMapping, Optional, Tuple

import requests

from . import __version__

log = logging.getLogger(__name__)

API_BASE = 'https://api.opensubtitles.com/api/v1'
USER_AGENT = f'plex-library-manager v{__version__}'
TOKEN_MAX_AGE = 20 * 3600          # tokens last 24h; refresh a little early


class OpenSubtitlesError(Exception):
    pass


class QuotaExceeded(OpenSubtitlesError):
    """Daily download allowance used up."""


def compute_hash(path: str) -> Optional[str]:
    """OpenSubtitles 'moviehash': file size + 64-bit sums of the first and last 64 KiB."""
    size = os.path.getsize(path)
    if size < 131072:
        return None
    h = size
    with open(path, 'rb') as fh:
        head = fh.read(65536)
        fh.seek(size - 65536)
        tail = fh.read(65536)
    for chunk in (head, tail):
        for (q,) in struct.iter_unpack('<Q', chunk):
            h = (h + q) & 0xFFFFFFFFFFFFFFFF
    return f'{h:016x}'


class Client:
    def __init__(self, api_key: str, username: str = '', password: str = '', *,
                 session: Optional[requests.Session] = None, cache: Optional[MutableMapping[str, Any]] = None,
                 min_interval: float = 0.3, max_retries: int = 4,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time):
        if not api_key:
            raise OpenSubtitlesError('an OpenSubtitles API key is required')
        self.api_key, self.username, self.password = api_key, username, password
        self.session = session or requests.Session()
        self.cache = cache if cache is not None else {}
        self.min_interval, self.max_retries = min_interval, max_retries
        self.sleep, self.clock = sleep, clock
        self.base = API_BASE
        self.token: Optional[str] = None
        self.remaining: Optional[int] = None
        self._last = 0.0

    # -------------------------------------------------------------- plumbing
    def _headers(self, auth: bool) -> Dict[str, str]:
        h = {'Api-Key': self.api_key, 'User-Agent': USER_AGENT, 'Accept': 'application/json'}
        if auth and self.token:
            h['Authorization'] = f'Bearer {self.token}'
        return h

    def _throttle(self) -> None:
        wait = self.min_interval - (self.clock() - self._last)
        if wait > 0:
            self.sleep(wait)
        self._last = self.clock()

    def _call(self, method: str, path: str, *, params: Optional[dict] = None, body: Optional[dict] = None,
              auth: bool = False) -> dict:
        relogged = False
        for attempt in range(self.max_retries + 1):
            self._throttle()
            r = self.session.request(method, self.base + path, params=params, json=body,
                                     headers=self._headers(auth), timeout=30)
            code = r.status_code
            if code == 429 or code >= 500:
                try:
                    wait = float(r.headers.get('Retry-After') or 0)
                except ValueError:
                    wait = 0
                self.sleep(min(max(wait, 2 ** attempt), 60))
                continue
            if code == 401 and auth and not relogged:
                relogged = True
                self.login(force=True)
                continue
            if code == 406 and path == '/download':
                raise QuotaExceeded(_message(r) or 'daily download limit reached')
            if code >= 400:
                raise OpenSubtitlesError(f'{method} {path}: HTTP {code} {_message(r)}'.strip())
            return r.json()
        raise OpenSubtitlesError(f'{method} {path}: gave up after {self.max_retries + 1} attempts')

    # -------------------------------------------------------------- API
    def login(self, force: bool = False) -> None:
        cached = self.cache.get('token')
        if not force and cached and self.clock() - cached.get('at', 0) < TOKEN_MAX_AGE:
            self.token, self.base = cached['token'], cached.get('base', API_BASE)
            return
        if not (self.username and self.password):
            raise OpenSubtitlesError('OpenSubtitles username and password are required to download')
        self.base, self.token = API_BASE, None
        data = self._call('POST', '/login', body={'username': self.username, 'password': self.password})
        self.token = data['token']
        host = (data.get('base_url') or '').strip().rstrip('/')
        if host:
            self.base = (host if host.startswith('http') else f'https://{host}') + '/api/v1'
        self.cache['token'] = {'token': self.token, 'base': self.base, 'at': self.clock()}

    def search(self, **params: Any) -> List[dict]:
        # The API asks for lower-case, alphabetically sorted parameters (avoids redirects).
        clean = {k.lower(): str(v).lower() for k, v in sorted(params.items()) if v not in (None, '')}
        return self._call('GET', '/subtitles', params=clean).get('data', [])

    def download(self, file_id: int) -> bytes:
        if not self.token:
            self.login()
        data = self._call('POST', '/download', body={'file_id': int(file_id)}, auth=True)
        self.remaining = data.get('remaining')
        link = data.get('link')
        if not link:
            raise OpenSubtitlesError(f'download gave no link: {data.get("message", "")}')
        r = self.session.get(link, headers={'User-Agent': USER_AGENT}, timeout=60)
        if r.status_code >= 400:
            raise OpenSubtitlesError(f'fetching subtitle file failed: HTTP {r.status_code}')
        return r.content


def _message(r: requests.Response) -> str:
    try:
        data = r.json()
    except ValueError:
        return (r.text or '')[:200]
    if isinstance(data, dict):
        return str(data.get('message') or data.get('errors') or '')[:200]
    return ''


def pick_best(results: List[dict], *, language: str, kind: str, year: Optional[str] = None,
              season: Optional[int] = None, episode: Optional[int] = None,
              hearing_impaired: str = 'avoid') -> Optional[Tuple[int, dict]]:
    """Choose the most trustworthy subtitle: exact file-hash matches first, then human-made,
    trusted uploaders and download count. Returns (file_id, attributes) or None."""
    scored = []
    for item in results:
        a = item.get('attributes') or {}
        if str(a.get('language', '')).lower() != language.lower():
            continue
        if a.get('machine_translated') or a.get('ai_translated') or a.get('foreign_parts_only'):
            continue
        files = a.get('files') or []
        if not files or not files[0].get('file_id'):
            continue
        hash_match = bool(a.get('moviehash_match'))
        if not hash_match:
            fd = a.get('feature_details') or {}
            if kind == 'tv':
                if fd.get('season_number') != season or fd.get('episode_number') != episode:
                    continue
            elif year and fd.get('year'):
                try:
                    if abs(int(fd['year']) - int(year)) > 1:
                        continue
                except (TypeError, ValueError):
                    pass
        hi = bool(a.get('hearing_impaired'))
        hi_score = {'avoid': 0 if hi else 1, 'prefer': 1 if hi else 0}.get(hearing_impaired, 0)
        score = (hash_match, hi_score, bool(a.get('from_trusted')), int(a.get('download_count') or 0))
        scored.append((score, int(files[0]['file_id']), a))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    _score, file_id, attrs = scored[0]
    return file_id, attrs
