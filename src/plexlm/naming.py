"""Filename parsing: movie titles, years, editions, episode numbers, subtitle languages.

Everything here is pure string work so it can be unit tested without touching a disk.
"""
from __future__ import annotations

import os
import re
from typing import Optional, Sequence, Tuple

VIDEO_EXT = frozenset({'.mkv', '.mp4', '.avi', '.ts', '.m4v', '.mov', '.wmv', '.mpg', '.mpeg', '.webm'})
SUB_EXT = frozenset({'.srt', '.sub', '.idx', '.ass', '.ssa', '.vtt', '.smi'})
# A folder containing any of these is still being downloaded and is left alone.
PARTIAL_EXT = frozenset({'.part', '.partial', '.!qb', '.!ut', '.crdownload', '.aria2', '.filepart'})

# Folder names Plex recognises as extras (lower case -> canonical spelling).
PLEX_EXTRA_DIRS = {
    'behind the scenes': 'Behind The Scenes', 'deleted scenes': 'Deleted Scenes',
    'featurettes': 'Featurettes', 'interviews': 'Interviews', 'scenes': 'Scenes',
    'shorts': 'Shorts', 'trailers': 'Trailers', 'other': 'Other',
}
EXTRA_HINT = re.compile(r'(?i)(extra|featurette|deleted|behind the scenes|interview|histor|lore|bonus|special features)')
SAMPLE_RE = re.compile(r'(?i)(^|[ ._\-\[(])sample\d*($|[ ._\-\])])')
SAMPLE_DIR = re.compile(r'(?i)^samples?$')

TAG_RE = re.compile(
    r'(?i)(?<![a-z0-9])(2160p|1080p|720p|576p|480p|4k|uhd|blu-?ray|brrip|bdrip|remux|web-?rip|web-?dl|hdrip|dvdrip|hdtv|tvrip|'
    r'x264|x265|h[ .]?264|h[ .]?265|hevc|xvid|av1|10bit|hdr|telesync|hdcam|screener|dubbed|internal|proper|repack|'
    r'remastered|extended|unrated|criterion|directors?[ .]cut|theatrical|imax|fhd|rm4k)(?![a-z0-9])')
YEAR_RE = re.compile(r'(?<![0-9])(19[2-9][0-9]|20[0-3][0-9])(?![0-9])')
EDITION_TAG = re.compile(r'(?i)\{edition-([^}]+)\}')
BAD_CHARS = re.compile(r'[<>"/\\|?*\x00-\x1f]')

SEASON_DIR = re.compile(r'(?i)(?:^|[ ._\-])(?:season[ ._]?(\d{1,2})|s(\d{1,2}))(?:$|[ ._\-(])')
SEASON_RANGE = re.compile(r'(?i)s\d{1,2}\s*-\s*s?\d')

EP_PATTERNS = [
    # S01E02, S01E02-E03, S04E96C (lettered part); "0S01E00" seen in the wild is allowed.
    re.compile(r'(?i)(?<![a-z1-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?:([a-d])(?![a-z]))?(?:[ ._-]?-?e(\d{1,3}))?(?![0-9])'),
    re.compile(r'(?i)(?<![a-z0-9])s-(\d{1,2})-e-(\d{1,3})(?![0-9])'),
    re.compile(r'(?i)season (\d{1,2}) episode (\d{1,3})(?![0-9])'),
    re.compile(r'(?i)(?<![a-z0-9])(\d{1,2})x(\d{2,3})(?![0-9])'),
]
PART_RE = re.compile(r'(?i) - part ([a-d])(?![a-z])')

Episode = Tuple[int, int, Optional[int], Optional[str]]   # season, episode, second episode, part letter


# ------------------------------------------------------------------ helpers

def safe_name(name: str) -> str:
    """Strip characters that are illegal in Windows/SMB file names."""
    return BAD_CHARS.sub('', name).strip()


def is_sample(fname: str, dirs: Sequence[str]) -> bool:
    return bool(SAMPLE_RE.search(fname)) or any(SAMPLE_DIR.match(d) for d in dirs)


def is_extra_dir(name: str) -> bool:
    """True for folders holding bonus material. A season folder such as
    'Season 22 S22 + Extras' is still a season folder, not an extras folder."""
    n = name.lower()
    if n in PLEX_EXTRA_DIRS:
        return True
    return bool(EXTRA_HINT.search(n)) and not SEASON_DIR.search(name)


def extra_category(dirs: Sequence[str]) -> str:
    low = [d.lower() for d in dirs]
    if any('deleted' in d for d in low):
        return 'Deleted Scenes'
    for d in reversed(low):
        if d in PLEX_EXTRA_DIRS:
            return PLEX_EXTRA_DIRS[d]
    return 'Featurettes'


def norm(s: str) -> str:
    """Turn release-style separators (dots, underscores, dashes) into spaces."""
    dotted = s.count('.') > s.count(' ')
    s = s.replace('_', ' ')
    if dotted or s.count(' ') < 2:
        s = s.replace('.', ' ')
        if s.count('-') >= 3:
            s = s.replace('-', ' ')
    return re.sub(r'\s+', ' ', s).strip()


def tidy_title(t: str, strip_index: bool = False) -> str:
    t = EDITION_TAG.sub(' ', t)
    t = re.sub(r'\[[^\]]*\]', ' ', t)
    if strip_index:
        t = re.sub(r'^\d{1,2}\s+(?=\D)', '', t)
    t = t.replace(':', ' -')
    t = BAD_CHARS.sub('', t)
    t = re.sub(r'\s+', ' ', t).strip(' -([{.,_+')
    if t and t == t.lower():
        t = ' '.join(w[:1].upper() + w[1:] for w in t.split())
    return t


def parse_movie(name: str, strip_index: bool = False) -> Tuple[str, Optional[str]]:
    """'Elf.2003.1080p.BluRay.H264-RARBG' -> ('Elf', '2003')."""
    s = norm(EDITION_TAG.sub(' ', name))
    tm = TAG_RE.search(s)
    tagpos = tm.start() if tm else len(s)
    years = [m for m in YEAR_RE.finditer(s) if m.start() > 0]
    before_tags = [m for m in years if m.start() < tagpos]
    y = before_tags[-1] if before_tags else (years[0] if years else None)
    title = s[:y.start()] if y else s[:tagpos]
    return tidy_title(title, strip_index), (y.group(1) if y else None)


def edition_of(name: str) -> Optional[str]:
    """Plex edition from an explicit {edition-X} tag, or from release keywords after the year."""
    m = EDITION_TAG.search(name)
    if m:
        return m.group(1).strip()
    y = YEAR_RE.search(name, 1)
    tail = name[y.end():] if y else name
    n = tail.lower()
    if re.search(r"director'?s[ ._]cut|(?<![a-z])dc(?![a-z])", n):
        return "Director's Cut"
    if 'extended' in n:
        return 'Extended'
    if 'unrated' in n:
        return 'Unrated'
    return None


def parse_episode(text: str) -> Optional[Episode]:
    for i, rx in enumerate(EP_PATTERNS):
        m = rx.search(text)
        if not m:
            continue
        g = m.groups()
        if i == 0:
            part = g[2].upper() if g[2] else None
            if not part:
                pm = PART_RE.search(text)
                part = pm.group(1).upper() if pm else None
            return int(g[0]), int(g[1]), (int(g[3]) if g[3] else None), part
        return int(g[0]), int(g[1]), None, None
    return None


def episode_match_start(text: str) -> Optional[int]:
    starts = [m.start() for rx in EP_PATTERNS for m in [rx.search(text)] if m]
    return min(starts) if starts else None


def season_of_dirs(dirs: Sequence[str]) -> Optional[int]:
    for d in reversed(list(dirs)):
        m = SEASON_DIR.search(d)
        if m and not SEASON_RANGE.search(d):
            return int(m.group(1) or m.group(2))
    return None


# ------------------------------------------------------------------ subtitles

LANGS = {
    'english': 'en', 'eng': 'en', 'en': 'en', 'spanish': 'es', 'spa': 'es', 'esp': 'es', 'es': 'es', 'castilian': 'es',
    'latin': 'es', 'french': 'fr', 'fre': 'fr', 'fra': 'fr', 'fr': 'fr', 'canadian': 'fr', 'german': 'de', 'ger': 'de',
    'deu': 'de', 'de': 'de', 'italian': 'it', 'ita': 'it', 'portuguese': 'pt', 'por': 'pt', 'pt': 'pt',
    'brazilian': 'pt', 'dutch': 'nl', 'dut': 'nl', 'nld': 'nl', 'nl': 'nl', 'swedish': 'sv', 'swe': 'sv',
    'finnish': 'fi', 'fin': 'fi', 'danish': 'da', 'dan': 'da', 'norwegian': 'no', 'nor': 'no', 'nob': 'no',
    'russian': 'ru', 'rus': 'ru', 'ru': 'ru', 'chinese': 'zh', 'chi': 'zh', 'zho': 'zh', 'chs': 'zh', 'cht': 'zh',
    'japanese': 'ja', 'jpn': 'ja', 'korean': 'ko', 'kor': 'ko', 'arabic': 'ar', 'ara': 'ar', 'polish': 'pl',
    'pol': 'pl', 'turkish': 'tr', 'tur': 'tr', 'greek': 'el', 'gre': 'el', 'ell': 'el', 'hebrew': 'he', 'heb': 'he',
    'czech': 'cs', 'cze': 'cs', 'ces': 'cs', 'hungarian': 'hu', 'hun': 'hu', 'romanian': 'ro', 'rum': 'ro',
    'ron': 'ro', 'indonesian': 'id', 'ind': 'id', 'malay': 'ms', 'may': 'ms', 'msa': 'ms', 'thai': 'th',
    'tha': 'th', 'vietnamese': 'vi', 'vie': 'vi', 'hindi': 'hi', 'hin': 'hi', 'bulgarian': 'bg', 'bul': 'bg',
    'croatian': 'hr', 'hrv': 'hr', 'serbian': 'sr', 'srp': 'sr', 'slovenian': 'sl', 'slv': 'sl', 'slovak': 'sk',
    'slo': 'sk', 'ukrainian': 'uk', 'ukr': 'uk', 'persian': 'fa', 'per': 'fa', 'fas': 'fa', 'farsi': 'fa',
    'icelandic': 'is', 'ice': 'is', 'estonian': 'et', 'est': 'et', 'latvian': 'lv', 'lav': 'lv',
    'lithuanian': 'lt', 'lit': 'lt', 'catalan': 'ca', 'cat': 'ca', 'basque': 'eu', 'baq': 'eu', 'galician': 'gl',
    'glg': 'gl', 'filipino': 'tl', 'fil': 'tl', 'tamil': 'ta', 'tam': 'ta', 'telugu': 'te', 'tel': 'te',
    'bengali': 'bn', 'ben': 'bn',
}


def _alnum(s: str) -> str:
    return re.sub(r'[^a-z0-9]', '', s.lower())


def parse_sub_lang(stem: str, video_stem: Optional[str] = None) -> Tuple[str, bool, bool]:
    """-> (language code or 'und', forced, hearing_impaired).

    When the subtitle shares a prefix with its video ('Movie (2004).en' next to 'Movie (2004)'),
    only the part after that prefix is examined, so titles like 'It Follows' are not read as Italian.
    """
    rest = stem
    if video_stem:
        common = len(os.path.commonprefix([stem.lower(), video_stem.lower()]))
        if common >= 5:
            rest = stem[common:]
    toks = [t for t in re.split(r'[^a-z0-9]+', rest.lower()) if t]
    tail = toks[-4:]
    lang = next((LANGS[t] for t in tail if t in LANGS), 'und')
    forced = 'forced' in toks
    sdh = any(t in ('sdh', 'hi', 'cc') for t in tail)
    return lang, forced, sdh


def sub_name(base: str, lang: str, forced: bool, sdh: bool, ext: str) -> str:
    parts = [base]
    if lang != 'und':
        parts.append(lang)
    if forced:
        parts.append('forced')
    if sdh:
        parts.append('sdh')
    return '.'.join(parts) + ext
