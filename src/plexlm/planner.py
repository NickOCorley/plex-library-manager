"""Work out what should change in a library. Pure functions over an inventory: nothing here touches disk.

A Plan is a list of moves (old relative path -> new relative path) plus a list of junk files that go to
the cleanup folder. Paths inside a plan always use '/' as separator.
"""
from __future__ import annotations

import fnmatch
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import naming as N

CLEANUP_DIR = '_PlexCleanup'
DEFAULT_IGNORE = ('.*', 'Rubbish', CLEANUP_DIR, '@eaDir', '#recycle', '$RECYCLE.BIN', 'lost+found',
                  'System Volume Information')
DEFAULT_KEEP = ('poster.*', 'fanart.*', 'folder.*', 'banner.*', 'backdrop.*', 'theme.mp3', 'logo.*', 'clearart.*',
                'season*.jpg', 'season*.jpeg', 'season*.png')

TIDY_MOVIE = re.compile(r'^.+ \((?:19|20)\d{2}\)(?: \{edition-[^}]+\})?$')
YEAR_SUFFIX = re.compile(r'\s*\(((?:19|20)\d{2})\)\s*$')

# Notes that still make sense when renaming is switched off (junk-only mode).
JUNK_ONLY_NOTES = ('NO VIDEO', 'PLEX COULD NOT MATCH')


@dataclass(frozen=True)
class Entry:
    rel: str        # '/'-separated path relative to the library root
    size: int
    mtime: float


@dataclass
class PlanOptions:
    keep_sub_langs: frozenset = frozenset({'en', 'und'})
    sample_max_bytes: int = 50 * 2 ** 20
    min_age_seconds: float = 3600.0
    ignore: Tuple[str, ...] = DEFAULT_IGNORE
    keep_patterns: Tuple[str, ...] = DEFAULT_KEEP
    rename: bool = True        # False: only clear junk, never move or remove a video (Sonarr/Radarr/seeding)
    now: Optional[float] = None


@dataclass
class Plan:
    library: str
    kind: str
    base: str
    moves: List[Tuple[str, str]] = field(default_factory=list)
    junk: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    sizes: Dict[str, int] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.moves and not self.junk

    @property
    def junk_bytes(self) -> int:
        return sum(self.sizes.get(j, 0) for j in self.junk)

    def items(self) -> List[str]:
        """Every planned change as one comparable string (used for 'new since the last report')."""
        return [f'{s} -> {d}' for s, d in self.moves] + [f'cleanup: {j}' for j in self.junk]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> 'Plan':
        d = dict(d)
        d['moves'] = [tuple(m) for m in d.get('moves', [])]
        return cls(**d)


# ------------------------------------------------------------------ shared helpers

def _parts(rel: str) -> List[str]:
    return rel.split('/')


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _stem(name: str) -> str:
    return os.path.splitext(name)[0]


def _matches(name: str, patterns: Iterable[str]) -> bool:
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, p.lower()) for p in patterns)


def _group(entries: Sequence[Entry], opts: PlanOptions, plan: Plan) -> Dict[str, List[Entry]]:
    """Group by top-level folder/file, dropping ignored names and anything still downloading."""
    now = opts.now if opts.now is not None else time.time()
    ignore = tuple(opts.ignore) + (CLEANUP_DIR, '.plexignore')
    groups: Dict[str, List[Entry]] = defaultdict(list)
    for e in entries:
        groups[_parts(e.rel)[0]].append(e)
    out = {}
    for top, files in groups.items():
        if _matches(top, ignore):
            continue
        if any(_ext(f.rel) in N.PARTIAL_EXT or now - f.mtime < opts.min_age_seconds for f in files):
            plan.skipped.append(top)
            continue
        out[top] = files
    return dict(sorted(out.items(), key=lambda kv: kv[0].lower()))


def _pick_subs(items: Sequence[Tuple[object, Entry]], ref_stems: Mapping[object, str], keep_langs: frozenset,
               junk: List[str]) -> Dict[tuple, Entry]:
    """items: (owner key, subtitle entry). Keeps the largest subtitle per owner/language/flags."""
    best: Dict[tuple, Entry] = {}
    for owner, e in items:
        fname = _parts(e.rel)[-1]
        lang, forced, sdh = N.parse_sub_lang(_stem(fname), ref_stems.get(owner))
        if lang not in keep_langs:
            junk.append(e.rel)
            continue
        key = (owner, lang, forced, sdh, _ext(fname))
        prev = best.get(key)
        if prev is None or e.size > prev.size:
            if prev is not None:
                junk.append(prev.rel)
            best[key] = e
        else:
            junk.append(e.rel)
    # an unlabelled .srt next to a properly labelled one is a duplicate
    labelled = {(k[0], k[4]) for k in best if k[1] != 'und' and not k[2]}
    for k in [k for k in best if k[1] == 'und' and k[4] == '.srt' and (k[0], k[4]) in labelled]:
        junk.append(best.pop(k).rel)
    return best


def _finalize(plan: Plan, entries: Sequence[Entry], opts: PlanOptions) -> Plan:
    """Unify folder spelling, resolve name clashes, drop no-op moves (and all moves in junk-only mode)."""
    if not opts.rename:
        # Junk-only: never move or remove a video another program manages; samples are still fair game.
        def removable(rel: str) -> bool:
            parts = _parts(rel)
            return _ext(rel) not in N.VIDEO_EXT or N.is_sample(parts[-1], parts[1:-1])
        plan.junk = sorted({j for j in plan.junk if removable(j)}, key=str.lower)
        plan.moves = []
        plan.notes = [n for n in plan.notes if n.startswith(JUNK_ONLY_NOTES)]
        return plan

    existing = {e.rel.lower() for e in entries}
    fcase: Dict[str, str] = {}
    norm: List[Tuple[str, str]] = []
    for s, d in plan.moves:
        top, _, rest = d.partition('/')
        top = fcase.setdefault(top.lower(), top)
        norm.append((s, f'{top}/{rest}' if rest else top))

    moving_away = {s.lower() for s, d in norm if s != d} | {j.lower() for j in plan.junk}
    taken: Dict[str, str] = {d.lower(): s for s, d in norm if s == d}
    out: List[Tuple[str, str]] = []
    for s, d in norm:
        if s == d:
            continue
        dl = d.lower()
        if dl != s.lower() and (dl in taken or (dl in existing and dl not in moving_away)):
            if _ext(d) in N.SUB_EXT:
                plan.notes.append(f'DUPLICATE SUBTITLE, sent to cleanup: {s}')
                plan.junk.append(s)
                continue
            stem, ext = os.path.splitext(d)
            n = 2
            while f'{stem} - v{n}{ext}'.lower() in taken or f'{stem} - v{n}{ext}'.lower() in existing:
                n += 1
            other = taken.get(dl, d)
            d = f'{stem} - v{n}{ext}'
            dl = d.lower()
            plan.notes.append(f'SECOND COPY, kept as another version: {s} -> {d} (already have {other})')
        taken[dl] = s
        out.append((s, d))
    plan.moves = out
    plan.junk = sorted(set(plan.junk), key=str.lower)
    return plan


# ------------------------------------------------------------------ movies

def _plex_movie_name(raw: str) -> Optional[Tuple[str, Optional[str]]]:
    m = YEAR_SUFFIX.search(raw)
    title = N.safe_title(YEAR_SUFFIX.sub('', raw))
    return (title, m.group(1) if m else None) if title else None


def plan_movies(library: str, base: str, entries: Sequence[Entry], opts: Optional[PlanOptions] = None,
                overrides: Optional[Mapping[str, str]] = None,
                plex_names: Optional[Mapping[str, str]] = None) -> Plan:
    """plex_names: video rel path -> 'Title (Year)' as matched by Plex (used before guessing from file names)."""
    opts = opts or PlanOptions()
    overrides = overrides or {}
    plex_names = plex_names or {}
    plan = Plan(library, 'movies', base, sizes={e.rel: e.size for e in entries})
    moves, junk, notes = plan.moves, plan.junk, plan.notes

    for top, files in _group(entries, opts, plan).items():
        is_file = len(files) == 1 and files[0].rel == top
        mains: List[Entry] = []
        extras: List[Tuple[Entry, str]] = []
        subs: List[Entry] = []
        keeps: List[Entry] = []
        other: List[str] = []
        for e in files:
            parts = _parts(e.rel)
            fname, dirs = parts[-1], parts[1:-1]
            ext = _ext(fname)
            in_extra = any(N.is_extra_dir(d) for d in dirs)
            if ext in N.VIDEO_EXT:
                suffix_cat = N.extra_suffix(_stem(fname))
                if in_extra:
                    extras.append((e, N.extra_category(dirs)))
                elif suffix_cat:
                    extras.append((e, suffix_cat))
                elif N.is_sample(fname, dirs) or e.size < opts.sample_max_bytes:
                    other.append(e.rel)
                else:
                    mains.append(e)
            elif ext in N.SUB_EXT and not in_extra:
                subs.append(e)
            elif not dirs and not is_file and _matches(fname, opts.keep_patterns):
                keeps.append(e)
            else:
                other.append(e.rel)

        if not mains:
            notes.append(f'NO VIDEO, whole folder goes to cleanup: {top}')
            junk.extend(e.rel for e in files)
            continue

        stems = {m.rel: _stem(_parts(m.rel)[-1]) for m in mains}
        versions = bool(not is_file and TIDY_MOVIE.match(top)
                        and all(stems[m.rel].lower().startswith(top.lower()) for m in mains))

        # Files that are parts of one movie (CD1/CD2...) form a single unit named "... - pt1", "... - pt2".
        part_of: Dict[str, int] = {}
        units: List[List[Entry]] = []
        by_rest: Dict[str, List[Tuple[Entry, int]]] = defaultdict(list)
        for m in mains:
            mp = None if versions else N.movie_part(stems[m.rel])
            if mp:
                by_rest[N._alnum(mp[0])].append((m, mp[1]))
            else:
                units.append([m])
        for group in by_rest.values():
            numbers = [n for _m, n in group]
            if len(group) > 1 and len(set(numbers)) == len(numbers):
                units.append([m for m, _n in sorted(group, key=lambda x: x[1])])
                part_of.update({m.rel: n for m, n in group})
            else:
                units.extend([m] for m, _n in group)
        collection = len(units) > 1 and not versions

        targets: Dict[str, Tuple[str, str]] = {}
        failed = False
        for unit in units:
            lead = unit[0]
            parts = _parts(lead.rel)
            fname, stem = parts[-1], stems[lead.rel]
            if lead.rel in part_of:
                stem = N.movie_part(stem)[0]
            if versions:                         # already tidy: keep file names as they are
                for m in unit:
                    targets[m.rel] = (top, stems[m.rel])
                continue
            ov = overrides.get(fname) or (None if collection else overrides.get(top))
            plex = next((_plex_movie_name(plex_names[m.rel]) for m in unit if m.rel in plex_names), None)
            if ov:
                folder, fbase = ov.split('|', 1) if '|' in ov else (ov, ov)
            else:
                if plex:
                    title, year = plex
                    used = stem
                else:
                    if collection:
                        srcs = []
                        if len(parts) >= 3 and sum(1 for o in mains if _parts(o.rel)[:-1] == parts[:-1]) == len(unit):
                            srcs.append(parts[-2])
                        srcs.append(stem)
                    else:
                        srcs = [stem] if is_file else [top, stem]
                    title, year, used = None, None, srcs[0]
                    for s in srcs:
                        t, y = N.parse_movie(s, strip_index=collection)
                        if t and y:
                            title, year, used = t, y, s
                            break
                    if not year:
                        title, _ = N.parse_movie(srcs[0], strip_index=collection)
                        if title:
                            notes.append(f'NO YEAR FOUND (add an override if Plex mis-matches): {lead.rel} -> {title}')
                if not title:
                    notes.append(f'COULD NOT WORK OUT A TITLE, left alone: {lead.rel}')
                    failed = True
                    break
                ed = N.edition_of(used) or (None if collection else N.edition_of(top)) or N.edition_of(fname)
                name = f'{title} ({year})' if year else title
                if ed:
                    name = f'{name} {{edition-{ed}}}'
                folder = fbase = name
            for m in unit:
                targets[m.rel] = (folder, f'{fbase} - pt{part_of[m.rel]}' if m.rel in part_of else fbase)
        if failed:
            continue

        def owner_of(e: Entry) -> Optional[str]:
            if len(mains) == 1:
                return mains[0].rel
            parts = _parts(e.rel)
            same_dir = [m for m in mains if _parts(m.rel)[:-1] == parts[:-1]]
            if len(same_dir) == 1 and not versions:
                return same_dir[0].rel
            sub = N._alnum(_stem(parts[-1]))

            def score(m: Entry) -> Tuple[int, int]:
                return len(os.path.commonprefix([N._alnum(stems[m.rel]), sub])), -len(stems[m.rel])
            best = max(mains, key=score)
            return best.rel if score(best)[0] >= 8 else None

        items = []
        for e in subs:
            o = owner_of(e)
            if o is None:
                junk.append(e.rel)
            else:
                items.append((o, e))
        for (o, lang, forced, sdh, ext), e in _pick_subs(items, stems, opts.keep_sub_langs, junk).items():
            folder, fbase = targets[o]
            moves.append((e.rel, f'{folder}/{N.sub_name(fbase, lang, forced, sdh, ext)}'))
        for m in mains:
            folder, fbase = targets[m.rel]
            moves.append((m.rel, f'{folder}/{fbase}{_ext(m.rel)}'))

        if collection:
            for e, _cat in extras:
                notes.append(f'EXTRA INSIDE A BOX SET, sent to cleanup: {e.rel}')
                junk.append(e.rel)
            junk.extend(k.rel for k in keeps)
        else:
            folder = targets[mains[0].rel][0]
            for e, cat in extras:
                moves.append((e.rel, f'{folder}/{cat}/{N.safe_name(_parts(e.rel)[-1])}'))
            for k in keeps:
                moves.append((k.rel, f'{folder}/{_parts(k.rel)[-1]}'))
        junk.extend(other)

    return _finalize(plan, entries, opts)


# ------------------------------------------------------------------ TV

_SHOW_HEAD_SPLIT = re.compile(r'(?i)[ ._\-(\[]+(?:season|complete|s\d{1,2}(?:[ ._\-]|$))')

EpisodeKey = tuple    # (season, episode, episode2, part) or ('D', year, month, day) for daily shows


def _show_key(name: str) -> Tuple[str, Optional[str]]:
    m = YEAR_SUFFIX.search(name)
    year = m.group(1) if m else None
    title = YEAR_SUFFIX.sub('', name)
    return N._alnum(N.norm(title)), year


def guess_show(top: str, is_file: bool) -> str:
    src = _stem(top) if is_file else top
    start = N.episode_match_start(src)
    if start is None and is_file:
        m = N.ABS_EP.match(src)
        if m and N.parse_absolute_episode(src) is not None:
            src, start = m.group('title'), None
            title, year = N.parse_movie(src)
            return f'{title} ({year})' if year else title
    head = src[:start] if start else _SHOW_HEAD_SPLIT.split(src)[0]
    title, year = N.parse_movie(head)
    return f'{title} ({year})' if year else title


def episode_key(fname: str) -> Optional[Tuple[EpisodeKey, str]]:
    """-> (key, kind) where kind is 'se', 'date' or 'absolute'."""
    ep = N.parse_episode(fname)
    if ep:
        return ep, 'se'
    d = N.parse_date_episode(fname)
    if d:
        return ('D',) + d, 'date'
    a = N.parse_absolute_episode(_stem(fname))
    if a is not None:
        return (1, a, None, None), 'absolute'
    return None


def _season_dir(k: EpisodeKey) -> str:
    return f'Season {k[1]}' if k[0] == 'D' else f'Season {k[0]:02d}'


def _ep_label(k: EpisodeKey) -> str:
    return f'{k[1]:04d}-{k[2]:02d}-{k[3]:02d}' if k[0] == 'D' else f'S{k[0]:02d}E{k[1]:02d}'


def _ep_base(show: str, k: EpisodeKey) -> str:
    if k[0] == 'D':
        return f'{show} - {_ep_label(k)}'
    s, ep, ep2, part = k
    return (f'{show} - S{s:02d}E{ep:02d}' + (f'-E{ep2:02d}' if ep2 else '')
            + (f' - Part {part}' if part else ''))


def plan_tv(library: str, base: str, entries: Sequence[Entry], opts: Optional[PlanOptions] = None,
            shows: Optional[Mapping[str, str]] = None, plex_names: Optional[Mapping[str, str]] = None) -> Plan:
    """plex_names: episode rel path -> 'Show (Year)' as matched by Plex."""
    opts = opts or PlanOptions()
    shows = shows or {}
    plex_names = {k: N.safe_title(v) for k, v in (plex_names or {}).items() if N.safe_title(v)}
    plan = Plan(library, 'tv', base, sizes={e.rel: e.size for e in entries})
    moves, junk, notes = plan.moves, plan.junk, plan.notes
    groups = _group(entries, opts, plan)

    # Known show folders (already tidy, named by an override or by Plex) so new downloads merge into them.
    tops_all = {_parts(e.rel)[0]: ('/' not in e.rel) for e in entries}
    known: Dict[str, str] = {}
    for name in plex_names.values():
        known.setdefault(_show_key(name)[0], name)
    for top, is_file in tops_all.items():
        target = shows.get(top) or (top if not is_file and guess_show(top, False) == top else None)
        if target:
            known.setdefault(_show_key(target)[0], target)

    def resolve(top: str, is_file: bool, files: List[Entry]) -> str:
        if top in shows:
            return shows[top]
        from_plex = Counter(plex_names[e.rel] for e in files if e.rel in plex_names)
        if from_plex:
            return from_plex.most_common(1)[0][0]
        g = guess_show(top, is_file)
        key, year = _show_key(g)
        existing = known.get(key)
        if existing and (year is None or _show_key(existing)[1] in (None, year)):
            return existing
        if g != top:
            notes.append(f'SHOW NAME GUESSED (add an override if wrong): {top} -> {g}')
        return g

    # Episodes are collected across all folders, so two copies of a season in different folders
    # are treated as duplicates (the larger file wins) instead of piling up as "versions".
    eps: Dict[Tuple[str, EpisodeKey], Entry] = {}
    show_of: Dict[str, str] = {}
    sub_items: List[Tuple[Tuple[str, Optional[EpisodeKey]], Entry]] = []
    absolute_shows = set()

    for top, files in groups.items():
        is_file = len(files) == 1 and files[0].rel == top
        show = resolve(top, is_file, files)
        if not show:
            notes.append(f'COULD NOT WORK OUT A SHOW NAME, left alone: {top}')
            continue
        show = show_of.setdefault(show.lower(), show)
        subs: List[Entry] = []
        for e in files:
            parts = _parts(e.rel)
            fname, dirs = parts[-1], parts[1:-1]
            ext = _ext(fname)
            in_extra = any(N.is_extra_dir(d) for d in dirs)
            if ext in N.VIDEO_EXT:
                if N.is_sample(fname, dirs):
                    junk.append(e.rel)
                    continue
                suffix_cat = N.extra_suffix(_stem(fname))
                if in_extra or suffix_cat:
                    season = N.season_of_dirs([d for d in dirs if not N.is_extra_dir(d)])
                    cat = suffix_cat or N.extra_category(dirs)
                    where = f'{show}/Season {season:02d}/{cat}' if season is not None else f'{show}/{cat}'
                    moves.append((e.rel, f'{where}/{N.safe_name(fname)}'))
                    continue
                found = episode_key(fname)
                if not found:
                    notes.append(f'NO EPISODE NUMBER, left in place: {e.rel}')
                    continue
                k, kind = found
                if kind == 'absolute':
                    absolute_shows.add(show)
                key = (show, k)
                if key in eps:
                    a, b = eps[key], e
                    keep, drop = (a, b) if a.size >= b.size else (b, a)
                    eps[key] = keep
                    junk.append(drop.rel)
                    notes.append(f'DUPLICATE EPISODE {_ep_label(k)} of {show}: kept {keep.rel}, '
                                 f'sent {drop.rel} to cleanup')
                else:
                    eps[key] = e
            elif ext in N.SUB_EXT and not in_extra:
                subs.append(e)
            elif not is_file and _matches(fname, opts.keep_patterns) and not in_extra:
                # show artwork at the top, season artwork in a season folder
                season = N.season_of_dirs(dirs) if dirs else None
                if not dirs:
                    moves.append((e.rel, f'{show}/{fname}'))
                elif season is not None:
                    moves.append((e.rel, f'{show}/Season {season:02d}/{fname}'))
                else:
                    junk.append(e.rel)
            else:
                junk.append(e.rel)
        for e in subs:
            parts = _parts(e.rel)
            found = episode_key(parts[-1]) or next(
                (episode_key(d) for d in reversed(parts[1:-1]) if episode_key(d)), None)
            sub_items.append(((show, found[0] if found else None), e))

    for show in sorted(absolute_shows):
        notes.append(f'ABSOLUTE NUMBERING: {show} episodes are named S01E<number>; in Plex set this show\'s '
                     f'episode ordering to "Absolute" (Edit > Advanced)')

    for (show, k), e in eps.items():
        moves.append((e.rel, f'{show}/{_season_dir(k)}/{_ep_base(show, k)}{_ext(e.rel)}'))

    items = []
    for key, e in sub_items:
        if key[1] is None or key not in eps:
            junk.append(e.rel)
        else:
            items.append((key, e))
    ref = {key: _stem(_parts(e.rel)[-1]) for key, e in eps.items()}
    for ((show, k), lang, forced, sdh, ext), e in _pick_subs(items, ref, opts.keep_sub_langs, junk).items():
        moves.append((e.rel, f'{show}/{_season_dir(k)}/{N.sub_name(_ep_base(show, k), lang, forced, sdh, ext)}'))

    return _finalize(plan, entries, opts)


def plan_library(kind: str, library: str, base: str, entries: Sequence[Entry], opts: Optional[PlanOptions] = None,
                 overrides: Optional[Mapping[str, str]] = None,
                 plex_names: Optional[Mapping[str, str]] = None) -> Plan:
    if kind == 'movies':
        return plan_movies(library, base, entries, opts, overrides, plex_names)
    if kind == 'tv':
        return plan_tv(library, base, entries, opts, overrides, plex_names)
    raise ValueError(f'unknown library type {kind!r} (expected movies or tv)')
