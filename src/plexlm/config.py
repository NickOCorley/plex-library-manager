"""Configuration loading (YAML) with defaults and validation, plus helpers that save settings/overrides."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml

from .planner import CLEANUP_DIR, DEFAULT_IGNORE, DEFAULT_KEEP, PlanOptions

DEFAULT_CONFIG = '/etc/plexlm/config.yaml'
HEADER = """# Plex Library Manager settings (written by plexlm; safe to edit by hand).
# Every option, explained: /usr/share/doc/plex-library-manager/config.example.yaml
"""


class ConfigError(Exception):
    pass


def system_language(env: Optional[Dict[str, str]] = None,
                    files: Tuple[str, ...] = ('/etc/default/locale', '/etc/locale.conf')) -> str:
    """The server's language as an OpenSubtitles code: de_DE.UTF-8 -> de, pt_BR -> pt-BR. Falls back to en."""
    env = os.environ if env is None else env
    value = next((env.get(k) for k in ('LC_ALL', 'LC_MESSAGES', 'LANG') if env.get(k)), '')
    if not value:
        for path in files:
            try:
                with open(path, encoding='utf-8') as fh:
                    m = re.search(r'^\s*(?:LANG|LC_ALL)\s*=\s*"?([^"\s]+)', fh.read(), re.M)
            except OSError:
                continue
            if m:
                value = m.group(1)
                break
    m = re.match(r'^([a-z]{2,3})(?:_([A-Z]{2}))?', value)
    if not m or value in ('C', 'POSIX'):
        return 'en'
    lang, region = m.group(1), m.group(2)
    if lang == 'pt' and region == 'BR':
        return 'pt-BR'
    if lang == 'zh':
        return 'zh-TW' if region in ('TW', 'HK') else 'zh-CN'
    return lang


def _default_keep_langs() -> List[str]:
    lang = system_language().split('-')[0]
    return sorted({lang, 'en'})


@dataclass
class Library:
    name: str
    type: str
    path: str
    plex_key: Optional[str] = None


@dataclass
class OpenSubtitlesConfig:
    api_key: str = ''
    username: str = ''
    password: str = ''


@dataclass
class SubtitlesConfig:
    enabled: bool = True
    languages: List[str] = field(default_factory=lambda: [system_language()])
    hearing_impaired: str = 'avoid'          # avoid | prefer | any
    skip_if_embedded: bool = True
    max_downloads_per_run: int = 20
    retry_days: int = 7
    opensubtitles: OpenSubtitlesConfig = field(default_factory=OpenSubtitlesConfig)

    @property
    def configured(self) -> bool:
        o = self.opensubtitles
        return bool(o.api_key and o.username and o.password)


@dataclass
class PlexConfig:
    url: str = 'http://127.0.0.1:32400'
    token: str = 'auto'                       # auto = read from the local server's Preferences.xml
    refresh_after_changes: bool = True
    path_map: Dict[str, str] = field(default_factory=dict)   # Plex path -> local path (Docker setups)

    _resolved: Optional[str] = field(default=None, repr=False, compare=False)

    def effective_token(self) -> str:
        if self._resolved is None:
            tok = self.token.strip()
            if tok.lower() in ('', 'auto'):
                from .discovery import find_token
                tok = find_token() or ''
            self._resolved = tok
        return self._resolved


@dataclass
class UpdatesConfig:
    auto_install: bool = True                 # install new releases from GitHub automatically
    repo: str = 'NickOCorley/plex-library-manager'


@dataclass
class NotifyConfig:
    urls: List[str] = field(default_factory=list)   # Discord webhook, ntfy topic, smtp://..., any JSON webhook
    when: str = 'changes'                            # changes | always | errors


@dataclass
class Config:
    libraries: Optional[List[Library]] = None  # None = ask Plex ("libraries: auto")
    mode: str = 'report'
    rename: bool = True                        # False = only clear junk (for Sonarr/Radarr or seeding setups)
    skip_libraries: List[str] = field(default_factory=list)
    use_plex_names: bool = True
    state_dir: str = '/var/lib/plexlm'
    quarantine_dir: str = ''
    cleanup_retention_days: int = 0            # 0 = keep cleaned-out files until you delete them
    overrides_file: str = '/etc/plexlm/overrides.yaml'
    min_age_minutes: float = 60
    sample_max_mb: float = 50
    keep_subtitle_languages: List[str] = field(default_factory=_default_keep_langs)
    ignore: List[str] = field(default_factory=lambda: list(DEFAULT_IGNORE))
    keep_files: List[str] = field(default_factory=lambda: list(DEFAULT_KEEP))
    subtitles: SubtitlesConfig = field(default_factory=SubtitlesConfig)
    plex: PlexConfig = field(default_factory=PlexConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    source: str = ''

    def resolve_libraries(self, session=None) -> List[Library]:
        """The configured libraries, or every movie/TV folder of the local Plex server, minus skip_libraries."""
        if self.libraries is not None:
            libs = list(self.libraries)
        else:
            token = self.plex.effective_token()
            if not token:
                raise ConfigError('libraries: auto needs the Plex token. Run plexlm on the Plex server as root or '
                                  'the plex user, or set plex.token (and plex.url) in the config')
            from .discovery import libraries_from_plex
            try:
                found = libraries_from_plex(self.plex.url, token, self.plex.path_map, session)
            except Exception as e:
                raise ConfigError(f'could not read libraries from Plex at {self.plex.url}: {e}')
            libs = [Library(**d) for d in found]
            if not libs:
                raise ConfigError('Plex has no Movie or TV Show libraries yet')
        skip = {s.lower() for s in self.skip_libraries}
        libs = [lib for lib in libs if lib.name.lower() not in skip and lib.path.lower() not in skip]
        self._check_cleanup_locations(libs)
        return libs

    def _check_cleanup_locations(self, libs: List[Library]) -> None:
        for lib in libs:
            q = self.quarantine_for(lib)
            for other in libs:
                inside_own = other is lib and not self.quarantine_dir     # auto: hidden with .plexignore
                if not inside_own and _inside(q, other.path):
                    raise ConfigError(f'cleanup folder {q} is inside library {other.name}; '
                                      f'set quarantine_dir to a folder outside your libraries')

    def quarantine_for(self, lib: Library) -> str:
        """Where junk from this library goes.

        quarantine_dir if set; otherwise a _PlexCleanup folder next to the library when that is on the same
        disk/share (moves stay instant), otherwise inside the library itself, hidden from Plex by .plexignore
        (typical when each library is its own network mount).
        """
        if self.quarantine_dir:
            return self.quarantine_dir
        path = lib.path.rstrip('/\\')
        parent = os.path.dirname(path)
        try:
            same_disk = os.stat(parent).st_dev == os.stat(path).st_dev
        except OSError:
            same_disk = None                      # library not visible here (e.g. tests, unmounted)
        if parent and parent not in ('/', '') and same_disk is not False and (
                same_disk is None or os.access(parent, os.W_OK)):
            return os.path.join(parent, CLEANUP_DIR)
        return os.path.join(path, CLEANUP_DIR)

    @property
    def apply(self) -> bool:
        return self.mode == 'apply'

    @property
    def log_dir(self) -> str:
        return os.path.join(self.state_dir, 'changes')

    @property
    def report_dir(self) -> str:
        return os.path.join(self.state_dir, 'reports')

    def plan_options(self) -> PlanOptions:
        extra = (os.path.basename(self.quarantine_dir.rstrip('/\\')),) if self.quarantine_dir else ()
        return PlanOptions(
            keep_sub_langs=frozenset([*self.keep_subtitle_languages, *(l.split('-')[0] for l in
                                                                       self.subtitles.languages), 'und']),
            sample_max_bytes=int(self.sample_max_mb * 2 ** 20),
            min_age_seconds=float(self.min_age_minutes) * 60,
            ignore=tuple(self.ignore) + extra + (CLEANUP_DIR, '.plexignore'),
            keep_patterns=tuple(self.keep_files),
            rename=self.rename,
        )


def _section(raw: dict, key: str, cls):
    data = raw.get(key) or {}
    if not isinstance(data, dict):
        raise ConfigError(f'"{key}" must be a mapping')
    known = set(cls.__dataclass_fields__)
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f'unknown setting(s) under "{key}": {", ".join(sorted(unknown))}')
    return data


def _inside(child: str, parent: str) -> bool:
    c = os.path.normcase(os.path.abspath(child))
    p = os.path.normcase(os.path.abspath(parent))
    return c == p or c.startswith(p.rstrip('/\\') + os.sep)


def read_raw(path: str) -> dict:
    try:
        with open(path, encoding='utf-8') as fh:
            raw = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError('config file must be a YAML mapping')
    return raw


def load(path: str, allow_missing: bool = False) -> Config:
    """allow_missing: no config file means all defaults (libraries and token come from Plex)."""
    if not os.path.exists(path) and not allow_missing:
        raise ConfigError(f'config file not found: {path}')
    raw = read_raw(path)

    raw_libs = raw.get('libraries', 'auto')
    libs: Optional[List[Library]] = None
    if not (raw_libs is None or (isinstance(raw_libs, str) and raw_libs.strip().lower() == 'auto')):
        if not isinstance(raw_libs, list) or not raw_libs:
            raise ConfigError('libraries must be "auto" or a list of {name, type, path}')
        libs = []
        for i, lib in enumerate(raw_libs):
            try:
                libs.append(Library(name=str(lib.get('name') or os.path.basename(str(lib['path']).rstrip('/\\'))),
                                    type=str(lib['type']).lower(), path=os.path.expanduser(str(lib['path']))))
            except (KeyError, AttributeError):
                raise ConfigError(f'library #{i + 1} needs at least "type" and "path"')
        for lib in libs:
            if lib.type not in ('movies', 'tv'):
                raise ConfigError(f'library "{lib.name}": type must be "movies" or "tv", not "{lib.type}"')
        if len({lib.name for lib in libs}) != len(libs):
            raise ConfigError('library names must be unique')

    sub_raw = _section(raw, 'subtitles', SubtitlesConfig)
    os_raw = sub_raw.pop('opensubtitles', None) or {}
    subs = SubtitlesConfig(**sub_raw, opensubtitles=OpenSubtitlesConfig(**{k: str(v or '') for k, v in os_raw.items()}))
    if subs.hearing_impaired not in ('avoid', 'prefer', 'any'):
        raise ConfigError('subtitles.hearing_impaired must be avoid, prefer or any')
    plex_raw = _section(raw, 'plex', PlexConfig)
    plex_raw.pop('_resolved', None)
    plex_raw['token'] = str(plex_raw.get('token') or 'auto')
    plex_raw['path_map'] = {str(k): str(v) for k, v in (plex_raw.get('path_map') or {}).items()}
    plex = PlexConfig(**plex_raw)
    updates = UpdatesConfig(**_section(raw, 'updates', UpdatesConfig))
    notify_raw = _section(raw, 'notify', NotifyConfig)
    urls = notify_raw.get('urls') or []
    notify_raw['urls'] = [urls] if isinstance(urls, str) else [str(u) for u in urls]
    notify = NotifyConfig(**notify_raw)
    if notify.when not in ('changes', 'always', 'errors'):
        raise ConfigError('notify.when must be changes, always or errors')

    nested = ('libraries', 'subtitles', 'plex', 'updates', 'notify')
    top = {k: v for k, v in raw.items() if k not in nested}
    unknown = set(top) - set(Config.__dataclass_fields__) | ({'source'} & set(top))
    if unknown:
        raise ConfigError(f'unknown setting(s): {", ".join(sorted(unknown))}')
    if isinstance(top.get('skip_libraries'), str):
        top['skip_libraries'] = [top['skip_libraries']]
    cfg = Config(libraries=libs, subtitles=subs, plex=plex, updates=updates, notify=notify, source=path, **top)

    if cfg.mode not in ('report', 'apply'):
        raise ConfigError('mode must be "report" or "apply"')
    cfg.quarantine_dir = os.path.expanduser(cfg.quarantine_dir or '')
    cfg.state_dir = os.path.expanduser(cfg.state_dir)
    if libs is not None:
        cfg._check_cleanup_locations(libs)
    return cfg


def save_raw(path: str, raw: dict) -> None:
    """Write settings (readable by root and the service group only: it can hold passwords)."""
    folder = os.path.dirname(path) or '.'
    os.makedirs(folder, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(HEADER)
        yaml.safe_dump(raw, fh, sort_keys=False, allow_unicode=True)
    os.chmod(tmp, 0o640)
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        try:
            os.chown(tmp, 0, os.stat(folder).st_gid)
        except OSError:
            pass
    os.replace(tmp, path)


def load_overrides(path: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """-> (movie overrides, tv show names). A missing file means no overrides."""
    if not path or not os.path.exists(path):
        return {}, {}
    with open(path, encoding='utf-8') as fh:
        raw = yaml.safe_load(fh) or {}
    movies = {str(k): str(v) for k, v in (raw.get('movies') or {}).items()}
    tv = {str(k): str(v) for k, v in (raw.get('tv') or {}).items()}
    return movies, tv


def add_override(path: str, kind: str, current: str, wanted: str) -> None:
    """Add or replace one override (kind 'movies' or 'tv'), keeping the rest of the file."""
    try:
        with open(path, encoding='utf-8') as fh:
            raw = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        raw = {}
    section = dict(raw.get(kind) or {})
    section[current] = wanted
    raw[kind] = section
    folder = os.path.dirname(path) or '.'
    os.makedirs(folder, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write('# Name overrides: current folder/file name -> wanted name. Add more with `sudo plexlm rename`.\n')
        yaml.safe_dump({'movies': raw.get('movies') or {}, 'tv': raw.get('tv') or {}}, fh, sort_keys=False,
                       allow_unicode=True, width=1000)
    os.chmod(tmp, 0o640)
    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        try:
            os.chown(tmp, 0, os.stat(folder).st_gid)
        except OSError:
            pass
    os.replace(tmp, path)
