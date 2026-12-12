"""Find videos that lack subtitles in the wanted languages and fetch them from OpenSubtitles."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterator, List, Optional, Set

from . import fs
from . import naming as N
from .config import Library, SubtitlesConfig
from .opensubtitles import OpenSubtitlesError, QuotaExceeded, compute_hash, pick_best
from .planner import _matches

log = logging.getLogger(__name__)
YEAR_SUFFIX = re.compile(r'\s*\(((?:19|20)\d{2})\)\s*$')


@dataclass
class Target:
    path: str
    rel: str
    library: str
    kind: str
    title: str
    year: Optional[str]
    season: Optional[int] = None
    episode: Optional[int] = None


@dataclass
class SubtitleSummary:
    downloaded: List[str] = field(default_factory=list)
    not_found: int = 0
    already_have: int = 0
    embedded: int = 0
    waiting_retry: int = 0
    would_search: int = 0
    errors: List[str] = field(default_factory=list)
    quota_hit: bool = False


def find_targets(lib: Library, ignore) -> Iterator[Target]:
    """Videos in a tidy library: Movies/Title (Year)/file and TV/Show/Season NN/file."""
    try:
        tops = sorted(os.listdir(fs.lp(lib.path)), key=str.lower)
    except OSError as e:
        log.warning('cannot list %s: %s', lib.path, e)
        return
    for top in tops:
        top_path = os.path.join(lib.path, top)
        if _matches(top, ignore) or not os.path.isdir(fs.lp(top_path)):
            continue
        if lib.type == 'movies':
            title, year = N.parse_movie(top)
            for f in sorted(os.listdir(fs.lp(top_path))):
                p = os.path.join(top_path, f)
                if os.path.splitext(f)[1].lower() in N.VIDEO_EXT and not N.is_sample(f, []) and os.path.isfile(fs.lp(p)):
                    yield Target(p, f'{top}/{f}', lib.name, 'movies', title, year)
        else:
            m = YEAR_SUFFIX.search(top)
            show, year = YEAR_SUFFIX.sub('', top), (m.group(1) if m else None)
            for dirpath, dirs, files in os.walk(fs.lp(top_path)):
                dirs[:] = sorted(d for d in dirs if not N.is_extra_dir(d))
                for f in sorted(files):
                    if os.path.splitext(f)[1].lower() not in N.VIDEO_EXT or N.is_sample(f, []):
                        continue
                    ep = N.parse_episode(f)
                    if not ep:
                        continue
                    full = os.path.join(dirpath, f)
                    rel = os.path.relpath(full, fs.lp(lib.path)).replace(os.sep, '/')
                    yield Target(os.path.join(lib.path, *rel.split('/')), rel, lib.name, 'tv', show, year, ep[0], ep[1])


def existing_sub_langs(video_path: str) -> Set[str]:
    """Languages of full (non-forced) external subtitles sitting next to the video."""
    folder, fname = os.path.split(video_path)
    stem = os.path.splitext(fname)[0].lower()
    langs = set()
    try:
        names = os.listdir(fs.lp(folder))
    except OSError:
        return langs
    for n in names:
        low = n.lower()
        if not low.startswith(stem + '.') or os.path.splitext(low)[1] not in N.SUB_EXT:
            continue
        tokens = low[len(stem) + 1:].split('.')[:-1]
        if 'forced' in tokens:
            continue
        code = tokens[0] if tokens else ''
        langs.add(N.LANGS.get(code, code) if code and code not in ('sdh', 'hi', 'cc') else 'und')
    return langs


_ffprobe_warned = False


def embedded_sub_langs(video_path: str) -> Optional[Set[str]]:
    """Subtitle languages inside the video container (needs ffprobe). None if unknown."""
    global _ffprobe_warned
    exe = shutil.which('ffprobe')
    if not exe:
        if not _ffprobe_warned:
            log.info('ffprobe not found: cannot check for built-in subtitles (apt install ffmpeg)')
            _ffprobe_warned = True
        return None
    try:
        out = subprocess.run([exe, '-v', 'error', '-select_streams', 's', '-show_entries',
                              'stream=codec_name:stream_tags=language', '-of', 'json', video_path],
                             capture_output=True, text=True, timeout=60)
        streams = json.loads(out.stdout or '{}').get('streams', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    langs = set()
    for s in streams:
        code = str((s.get('tags') or {}).get('language', 'und')).lower()
        langs.add(N.LANGS.get(code, code))
    return langs


def _can_write(folder: str) -> bool:
    probe = os.path.join(folder, '.plexlm-write-test')
    try:
        with open(fs.lp(probe), 'w'):
            pass
        os.remove(fs.lp(probe))
        return True
    except OSError:
        return False


def _write_atomic(path: str, data: bytes) -> None:
    tmp = path + '.plexlm-part'
    with open(fs.lp(tmp), 'wb') as fh:
        fh.write(data)
    os.replace(fs.lp(tmp), fs.lp(path))


def fetch_missing(targets: List[Target], cfg: SubtitlesConfig, client_factory: Callable[[], object],
                  state: Dict[str, dict], *, dry_run: bool,
                  probe: Callable[[str], Optional[Set[str]]] = embedded_sub_langs,
                  probe_cache: Optional[Dict[str, list]] = None,
                  now: Optional[float] = None) -> SubtitleSummary:
    """state: persistent dict of past searches, so not-found titles are only retried every retry_days."""
    summary = SubtitleSummary()
    now = now or time.time()
    probe_cache = probe_cache if probe_cache is not None else {}
    client = None
    primary = cfg.languages[0] if cfg.languages else 'en'
    writable: Dict[str, bool] = {}

    for t in targets:
        have = existing_sub_langs(t.path)
        missing = [lang for lang in cfg.languages
                   if lang not in have and not (lang == primary and 'und' in have)]
        if not missing:
            summary.already_have += 1
            continue
        if cfg.skip_if_embedded:
            try:
                st = os.stat(fs.lp(t.path))
                pkey = f'{t.path}|{st.st_size}|{int(st.st_mtime)}'
            except OSError:
                pkey = t.path
            if pkey in probe_cache:
                emb = set(probe_cache[pkey]) if probe_cache[pkey] is not None else None
            else:
                emb = probe(t.path)
                probe_cache[pkey] = sorted(emb) if emb is not None else None
            if emb:
                before = len(missing)
                missing = [lang for lang in missing if lang.split('-')[0] not in emb]
                if not missing:
                    summary.embedded += 1
                    continue
                if len(missing) < before:
                    summary.embedded += 1

        for lang in missing:
            key = f'{t.library}|{t.rel}|{lang}'
            past = state.get(key)
            if past and past.get('status') == 'not_found' and now - past.get('at', 0) < cfg.retry_days * 86400:
                summary.waiting_retry += 1
                continue
            if dry_run:
                summary.would_search += 1
                continue
            if len(summary.downloaded) >= cfg.max_downloads_per_run or summary.quota_hit:
                return summary
            folder = os.path.dirname(t.path)
            if folder not in writable:
                writable[folder] = _can_write(folder)
            if not writable[folder]:
                # don't spend the daily download allowance on a subtitle that can't be saved
                summary.errors.append(f'{t.rel} [{lang}]: folder is not writable, skipped without downloading')
                continue
            if client is None:
                client = client_factory()
            params = {'languages': lang, 'query': t.title}
            try:
                params['moviehash'] = compute_hash(fs.lp(t.path))
            except OSError:
                pass
            if t.kind == 'tv':
                params.update(type='episode', season_number=t.season, episode_number=t.episode)
            else:
                params.update(type='movie', year=t.year)
            try:
                results = client.search(**params)
                best = pick_best(results, language=lang, kind=t.kind, year=t.year, season=t.season,
                                 episode=t.episode, hearing_impaired=cfg.hearing_impaired)
                if not best:
                    state[key] = {'status': 'not_found', 'at': now}
                    summary.not_found += 1
                    continue
                file_id, attrs = best
                data = client.download(file_id)
            except QuotaExceeded as e:
                log.warning('OpenSubtitles download limit reached: %s', e)
                summary.quota_hit = True
                return summary
            except OpenSubtitlesError as e:
                summary.errors.append(f'{t.rel} [{lang}]: {e}')
                continue
            stem = os.path.splitext(t.path)[0]
            out = f'{stem}.{lang}{".sdh" if attrs.get("hearing_impaired") else ""}.srt'
            try:
                _write_atomic(out, data)
            except OSError as e:
                summary.errors.append(f'{t.rel} [{lang}]: could not write subtitle: {e}')
                continue
            state[key] = {'status': 'downloaded', 'at': now, 'file_id': file_id}
            summary.downloaded.append(out)
            log.info('subtitle saved: %s', out)
    return summary
