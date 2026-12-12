"""Interactive first-time setup: finds Plex, shows the libraries it will look after, asks a few questions."""
from __future__ import annotations

import getpass
import os
from typing import Callable, Optional

import yaml

from . import config as C
from . import discovery

HEADER = """# Plex Library Manager settings (written by `plexlm setup`; safe to edit by hand).
# Full list of options: /usr/share/doc/plex-library-manager/config.example.yaml
"""


class Wizard:
    def __init__(self, path: str, ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
                 session=None):
        self.path, self._ask, self.say, self.session = path, ask, say, session

    def ask(self, question: str, default: str = '') -> str:
        suffix = f' [{default}]' if default else ''
        try:
            answer = self._ask(f'{question}{suffix}: ').strip()
        except EOFError:
            answer = ''
        return answer or default

    def secret(self, question: str, default: str = '') -> str:
        if self._ask is not input:
            return self.ask(question, default)
        try:
            answer = getpass.getpass(f'{question}{" [keep current]" if default else ""}: ').strip()
        except EOFError:
            answer = ''
        return answer or default

    def yes(self, question: str, default: bool = True) -> bool:
        a = self.ask(f'{question} ({"Y/n" if default else "y/N"})').lower()
        return default if not a else a.startswith('y')

    def run(self) -> int:
        existing = {}
        if os.path.exists(self.path):
            with open(self.path, encoding='utf-8') as fh:
                existing = yaml.safe_load(fh) or {}
            self.say(f'Updating existing settings in {self.path} (press Enter to keep a value).')
        plex_raw = dict(existing.get('plex') or {})
        subs_raw = dict(existing.get('subtitles') or {})
        os_raw = dict(subs_raw.get('opensubtitles') or {})

        # ---- Plex
        url = plex_raw.get('url', 'http://127.0.0.1:32400')
        token = plex_raw.get('token', 'auto')
        found = discovery.find_token() if str(token).lower() in ('', 'auto') else token
        if found:
            self.say('Found the Plex server on this machine.')
        else:
            self.say('Could not read the Plex token from this machine (is Plex installed here, or in Docker?).')
            url = self.ask('Plex address', url)
            found = self.ask('Plex token (see https://support.plex.tv/articles/204059436)')
            token = found
        path_map = dict(plex_raw.get('path_map') or {})
        libs = []
        try:
            libs = discovery.libraries_from_plex(url, found, path_map, self.session) if found else []
        except Exception as e:
            self.say(f'Could not talk to Plex at {url}: {e}')
        if libs:
            self.say('\nLibraries that will be looked after:')
            missing = []
            for lib in libs:
                ok = os.path.isdir(lib['path'])
                self.say(f'  {"ok" if ok else "!!"}  {lib["name"]:<20} {lib["type"]:<6} {lib["path"]}')
                if not ok:
                    missing.append(lib['path'])
            if missing:
                self.say('\nSome folders Plex uses are not visible here. If Plex runs in Docker, tell me where '
                         'its folders are on this machine.')
                for p in missing:
                    local = self.ask(f'Local folder for Plex path {p} (Enter to skip)')
                    if local:
                        path_map[p] = local
        else:
            self.say('No Movie or TV libraries found. Add them in Plex, then run `sudo plexlm setup` again.')

        # ---- behaviour
        self.say('')
        current_mode = existing.get('mode', 'report')
        preview = self.yes('Start in preview mode? Nightly runs will only write a report of what they would '
                           'change, until you switch to apply (recommended for the first few days)',
                           current_mode != 'apply')
        mode = 'report' if preview else 'apply'

        # ---- subtitles
        self.say('\nSubtitles come from OpenSubtitles.com (free account; same login as opensubtitles.org).')
        self.say('Create an API key at https://www.opensubtitles.com/en/consumers - or press Enter to skip.')
        api_key = self.ask('OpenSubtitles API key', os_raw.get('api_key', ''))
        username = password = ''
        langs = subs_raw.get('languages', ['en'])
        if api_key:
            username = self.ask('OpenSubtitles username', os_raw.get('username', ''))
            password = self.secret('OpenSubtitles password', os_raw.get('password', ''))
            langs = [x.strip() for x in self.ask('Subtitle languages (comma separated)',
                                                  ','.join(langs)).split(',') if x.strip()]

        auto_update = self.yes('Install updates automatically?',
                               bool((existing.get('updates') or {}).get('auto_install', True)))

        cfg = {k: v for k, v in existing.items() if k not in ('mode', 'plex', 'subtitles', 'updates')}
        cfg.setdefault('libraries', 'auto')
        cfg['mode'] = mode
        cfg['plex'] = {**plex_raw, 'url': url, 'token': 'auto' if found and token in ('', 'auto') else token}
        if path_map:
            cfg['plex']['path_map'] = path_map
        cfg['subtitles'] = {**subs_raw, 'enabled': bool(api_key), 'languages': langs,
                            'opensubtitles': {'api_key': api_key, 'username': username, 'password': password}}
        cfg['updates'] = {**(existing.get('updates') or {}), 'auto_install': auto_update}
        self.write(cfg)
        try:
            C.load(self.path)
        except C.ConfigError as e:
            self.say(f'Warning: the saved settings have a problem: {e}')
            return 1
        self.say(f'\nSaved {self.path}.')
        return 0

    def write(self, cfg: dict) -> None:
        folder = os.path.dirname(self.path) or '.'
        os.makedirs(folder, exist_ok=True)
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(HEADER)
            yaml.safe_dump(cfg, fh, sort_keys=False, allow_unicode=True)
        os.chmod(tmp, 0o640)                   # contains passwords: root + the service group only
        if hasattr(os, 'chown') and hasattr(os, 'geteuid') and os.geteuid() == 0:
            try:
                os.chown(tmp, 0, os.stat(folder).st_gid)
            except OSError:
                pass
        os.replace(tmp, self.path)


def run(path: str, session=None, ask: Optional[Callable[[str], str]] = None) -> int:
    return Wizard(path, ask=ask or input, session=session).run()
