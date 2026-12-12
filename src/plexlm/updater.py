"""Self-update from GitHub Releases: download the newest .deb, verify its SHA-256, install it with apt."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Optional, Tuple

import requests

from . import __version__

log = logging.getLogger(__name__)
PACKAGE = 'plex-library-manager'
CACHE_DIR = '/var/cache/plexlm'


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    tag: str
    deb_url: str
    sums_url: Optional[str]
    page: str


def parse_version(v: str) -> Tuple[int, ...]:
    m = re.match(r'^v?(\d+(?:\.\d+)*)', v.strip())
    if not m:
        raise UpdateError(f'not a version number: {v!r}')
    return tuple(int(x) for x in m.group(1).split('.'))


def latest_release(repo: str, session: Optional[requests.Session] = None) -> Release:
    s = session or requests.Session()
    r = s.get(f'https://api.github.com/repos/{repo}/releases/latest',
              headers={'Accept': 'application/vnd.github+json', 'User-Agent': f'{PACKAGE}/{__version__}'},
              timeout=30)
    if r.status_code == 404:
        raise UpdateError(f'no published release found for {repo}')
    r.raise_for_status()
    data = r.json()
    tag = data.get('tag_name', '')
    assets = {a.get('name', ''): a.get('browser_download_url', '') for a in data.get('assets', [])}
    deb = next((u for n, u in assets.items() if n.startswith(PACKAGE + '_') and n.endswith('_all.deb')), None)
    if not deb:
        raise UpdateError(f'release {tag} has no {PACKAGE}_*_all.deb file')
    return Release(version='.'.join(map(str, parse_version(tag))), tag=tag, deb_url=deb,
                   sums_url=assets.get('SHA256SUMS'), page=data.get('html_url', ''))


def is_newer(candidate: str, current: str = __version__) -> bool:
    return parse_version(candidate) > parse_version(current)


def installed_from_package(runner: Callable = subprocess.run) -> bool:
    try:
        r = runner(['dpkg-query', '-W', '-f=${Status}', PACKAGE], capture_output=True, text=True)
    except OSError:
        return False
    return r.returncode == 0 and 'install ok installed' in (r.stdout or '')


def _download(s: requests.Session, url: str, dest: str) -> None:
    with s.get(url, stream=True, timeout=120, headers={'User-Agent': f'{PACKAGE}/{__version__}'}) as r:
        r.raise_for_status()
        tmp = dest + '.part'
        with open(tmp, 'wb') as fh:
            for chunk in r.iter_content(1 << 16):
                fh.write(chunk)
    os.replace(tmp, dest)


def download_verified(release: Release, session: Optional[requests.Session] = None,
                      cache_dir: str = CACHE_DIR) -> str:
    s = session or requests.Session()
    os.makedirs(cache_dir, exist_ok=True)
    name = release.deb_url.rsplit('/', 1)[-1]
    dest = os.path.join(cache_dir, name)
    _download(s, release.deb_url, dest)
    if not release.sums_url:
        raise UpdateError(f'release {release.tag} has no SHA256SUMS file; refusing to install an unverified package')
    r = s.get(release.sums_url, timeout=30, headers={'User-Agent': f'{PACKAGE}/{__version__}'})
    r.raise_for_status()
    expected = next((line.split()[0] for line in r.text.splitlines()
                     if line.strip().endswith(name) and len(line.split()) >= 2), None)
    if not expected:
        raise UpdateError(f'SHA256SUMS does not list {name}')
    h = hashlib.sha256()
    with open(dest, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b''):
            h.update(chunk)
    if h.hexdigest().lower() != expected.lower():
        os.remove(dest)
        raise UpdateError(f'checksum mismatch for {name}; download discarded')
    return dest


def install_deb(path: str, runner: Callable = subprocess.run) -> None:
    env = dict(os.environ, DEBIAN_FRONTEND='noninteractive')
    cmd = ['apt-get', 'install', '-y', '-q', '-o', 'DPkg::Lock::Timeout=900',
           '-o', 'Dpkg::Options::=--force-confold', path]
    r = runner(cmd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise UpdateError(f'apt-get install failed: {(r.stderr or r.stdout or "").strip()[-500:]}')


def self_update(repo: str, *, install: bool = True, session: Optional[requests.Session] = None,
                runner: Callable = subprocess.run, cache_dir: str = CACHE_DIR) -> str:
    """Returns a one-line status. Raises UpdateError on failure."""
    rel = latest_release(repo, session)
    if not is_newer(rel.version):
        return f'up to date (version {__version__})'
    if not install:
        return f'version {rel.version} is available (installed: {__version__}): {rel.page}'
    if hasattr(os, 'geteuid') and os.geteuid() != 0:
        raise UpdateError(f'version {rel.version} is available, but installing needs root: sudo plexlm self-update')
    if not installed_from_package(runner):
        raise UpdateError(f'version {rel.version} is available, but this copy was not installed from the .deb '
                          f'package; update it the way you installed it')
    path = download_verified(rel, session, cache_dir)
    install_deb(path, runner)
    for f in os.listdir(cache_dir):          # keep the cache small
        if f.endswith('.deb') and os.path.join(cache_dir, f) != path:
            try:
                os.remove(os.path.join(cache_dir, f))
            except OSError:
                pass
    return f'updated {__version__} -> {rel.version}'
