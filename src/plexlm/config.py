"""Configuration loading (YAML) with defaults and validation."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import yaml

from .planner import DEFAULT_IGNORE, DEFAULT_KEEP, PlanOptions

DEFAULT_CONFIG = '/etc/plexlm/config.yaml'


class ConfigError(Exception):
    pass


@dataclass
class Library:
    name: str
    type: str
    path: str


@dataclass
class OpenSubtitlesConfig:
    api_key: str = ''
    username: str = ''
    password: str = ''


@dataclass
class SubtitlesConfig:
    enabled: bool = True
    languages: List[str] = field(default_factory=lambda: ['en'])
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
class Config:
    libraries: Optional[List[Library]] = None  # None = ask Plex ("libraries: auto")
    mode: str = 'report'
    state_dir: str = '/var/lib/plexlm'
    quarantine_dir: str = ''
    overrides_file: str = '/etc/plexlm/overrides.yaml'
    min_age_minutes: float = 60
    sample_max_mb: float = 50
    keep_subtitle_languages: List[str] = field(default_factory=lambda: ['en'])
    ignore: List[str] = field(default_factory=lambda: list(DEFAULT_IGNORE))
    keep_files: List[str] = field(default_factory=lambda: list(DEFAULT_KEEP))
    subtitles: SubtitlesConfig = field(default_factory=SubtitlesConfig)
    plex: PlexConfig = field(default_factory=PlexConfig)
    updates: UpdatesConfig = field(default_factory=UpdatesConfig)
    source: str = ''

    def resolve_libraries(self, session=None) -> List[Library]:
        """The configured libraries, or every movie/TV folder of the local Plex server."""
        if self.libraries is not None:
            libs = self.libraries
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
        for lib in libs:
            for other in libs:
                if _inside(self.quarantine_for(lib), other.path):
                    raise ConfigError(f'cleanup folder {self.quarantine_for(lib)} is inside library {other.name}; '
                                      f'set quarantine_dir to a folder outside your libraries')
        return libs

    def quarantine_for(self, lib: Library) -> str:
        """Junk goes next to the library (same disk, so moves are instant): /media/Movies -> /media/_PlexCleanup."""
        if self.quarantine_dir:
            return self.quarantine_dir
        parent = os.path.dirname(lib.path.rstrip('/\\'))
        if parent and parent not in ('/', '') and (os.access(parent, os.W_OK) or not os.path.exists(parent)):
            return os.path.join(parent, '_PlexCleanup')
        return os.path.join(self.state_dir, 'cleanup')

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
        return PlanOptions(
            keep_sub_langs=frozenset([*self.keep_subtitle_languages, 'und']),
            sample_max_bytes=int(self.sample_max_mb * 2 ** 20),
            min_age_seconds=float(self.min_age_minutes) * 60,
            ignore=tuple(self.ignore) + ((os.path.basename(self.quarantine_dir.rstrip('/\\')),)
                                         if self.quarantine_dir else ()),
            keep_patterns=tuple(self.keep_files),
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


def load(path: str, allow_missing: bool = False) -> Config:
    """allow_missing: no config file means all defaults (libraries and token come from Plex)."""
    try:
        with open(path, encoding='utf-8') as fh:
            raw = yaml.safe_load(fh) or {}
    except FileNotFoundError:
        if not allow_missing:
            raise ConfigError(f'config file not found: {path}')
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError('config file must be a YAML mapping')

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

    top = {k: v for k, v in raw.items() if k not in ('libraries', 'subtitles', 'plex', 'updates')}
    unknown = set(top) - set(Config.__dataclass_fields__) | ({'source'} & set(top))
    if unknown:
        raise ConfigError(f'unknown setting(s): {", ".join(sorted(unknown))}')
    cfg = Config(libraries=libs, subtitles=subs, plex=plex, updates=updates, source=path, **top)

    if cfg.mode not in ('report', 'apply'):
        raise ConfigError('mode must be "report" or "apply"')
    cfg.quarantine_dir = os.path.expanduser(cfg.quarantine_dir or '')
    cfg.state_dir = os.path.expanduser(cfg.state_dir)
    if libs is not None:
        for lib in libs:
            for other in libs:
                if _inside(cfg.quarantine_for(lib), other.path):
                    raise ConfigError(f'quarantine_dir must be outside the "{other.name}" library, '
                                      f'or Plex will scan it')
    return cfg


def load_overrides(path: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """-> (movie overrides, tv show names). A missing file means no overrides."""
    if not path or not os.path.exists(path):
        return {}, {}
    with open(path, encoding='utf-8') as fh:
        raw = yaml.safe_load(fh) or {}
    movies = {str(k): str(v) for k, v in (raw.get('movies') or {}).items()}
    tv = {str(k): str(v) for k, v in (raw.get('tv') or {}).items()}
    return movies, tv
