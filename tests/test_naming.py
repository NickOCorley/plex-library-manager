import pytest

from plexlm import naming as N


@pytest.mark.parametrize('name, expected', [
    ('Elf.2003.1080p.BluRay.H264.AAC-RARBG', ('Elf', '2003')),
    ('Anastasia (1997) [BluRay] [1080p] [YTS.AM]', ('Anastasia', '1997')),
    ('Mulholland.Drive.2001.Criterion.1080p.BluRay.x265.10bit.AAC 5.1 #Tigole', ('Mulholland Drive', '2001')),
    ('Avatar.Fire.and.Ash.2025.1080P.TELESYNC.X265-Enhanced_EN_Stereo_Mix-TheMrG', ('Avatar Fire and Ash', '2025')),
    ('Lilo and Stitch [2025] 1080p HDCAM AC3 (UKB)', ('Lilo and Stitch', '2025')),
    ('2001 A Space Odyssey (1968)', ('2001 A Space Odyssey', '1968')),
    ('28.Years.Later.2025.Proper.1080p.WEB-DL.DDP5.1.x265-NeoNoir', ('28 Years Later', '2025')),
    ('Pokemon the Movie 2000 (1999)', ('Pokemon the Movie 2000', '1999')),
    ('O Brother, Where Art Thou (2000) [1080p]', ('O Brother, Where Art Thou', '2000')),
    ('Night.at.the.Museum.-.Secret.of.the.Tomb.2014.ENG.1080p.HD.WEBRip', ('Night at the Museum - Secret of the Tomb', '2014')),
    ('the-animals-of-farthing-wood-the-journey-begins-1993-uk-vhs', ('The Animals Of Farthing Wood The Journey Begins', '1993')),
    ('Charlottes Web 2006 1080p WEB', ("Charlottes Web", '2006')),
    ('The Lord of the Rings - The Two Towers (2002) {edition-Extended}', ('The Lord of the Rings - The Two Towers', '2002')),
    ('Sleepers.1080p.Ita.Eng.Aac.Subs.Chap-Wind166', ('Sleepers', None)),
])
def test_parse_movie(name, expected):
    assert N.parse_movie(name) == expected


def test_parse_movie_strips_box_set_track_numbers():
    assert N.parse_movie('01 Indiana Jones And The Temple Of Doom - 1984 Eng Subs 1080p', strip_index=True) == \
        ('Indiana Jones And The Temple Of Doom', '1984')


@pytest.mark.parametrize('name, edition', [
    ('Rango.2011.Extended.1080p.BluRay', 'Extended'),
    ('Alien.3.1992.DC.1080p.BluRay', "Director's Cut"),
    ('The.Iron.Giant.1999.Directors.Cut.1080p', "Director's Cut"),
    ('DC League of Super-Pets 2022 1080p', None),          # "DC" before the year is part of the title
    ("Avatar (2009) {edition-Extended Collector's Edition}", "Extended Collector's Edition"),
    ('Elf.2003.1080p', None),
])
def test_edition_of(name, edition):
    assert N.edition_of(name) == edition


@pytest.mark.parametrize('text, ep', [
    ('Bluey.S01E01.Magic.Xylophone.720p.mkv', (1, 1, None, None)),
    ('Show.S01E01-E02.1080p.mkv', (1, 1, 2, None)),
    ("Blue's Clues S04E96C Steve Goes to College (Part 3 of 3).mp4", (4, 96, None, 'C')),
    ("Blue's Clues (1996) - S04E96 - Part C.mp4", (4, 96, None, 'C')),
    ('Twin.Peaks.0S01E00.720p.ITA.ENG.mkv', (1, 0, None, None)),
    ('blues-clues-s-03-e-59-blues-big-musical-movie.mp4', (3, 59, None, None)),
    ('WondLa (2024) Season 2 Episode 1- Chapter 1- Home - PrimeWire.mp4', (2, 1, None, None)),
    ('Wondla S02 APTV 720x264.mkv', None),
    ('Game of Thrones S08 Episode 1 Game Revealed.mkv', None),
])
def test_parse_episode(text, ep):
    assert N.parse_episode(text) == ep


def test_season_folders():
    assert N.season_of_dirs(['South Park (1997) Season 22 S22 + Extras (1080p)']) == 22
    assert N.season_of_dirs(['Mythbusters Season 3']) == 3
    assert N.season_of_dirs(['Adventure Time Season S01-S10']) is None


def test_extra_dirs():
    assert N.is_extra_dir('Featurettes')
    assert N.is_extra_dir('Histories & Lore')
    assert N.is_extra_dir('EXTRAS')
    assert not N.is_extra_dir('South Park (1997) Season 22 S22 + Extras (1080p BluRay)')
    assert N.extra_category(['Featurettes', 'Deleted Scenes']) == 'Deleted Scenes'


@pytest.mark.parametrize('stem, video, expected', [
    ('2_English', None, ('en', False, False)),
    ('SDH.eng.HI', None, ('en', False, True)),
    ('Forced.eng', None, ('en', True, False)),
    ('Portuguese (Portugal).por', None, ('pt', False, False)),
    ('It Follows (2014)', 'It Follows (2014)', ('und', False, False)),    # not Italian
    ('It Follows (2014).en.sdh', 'It Follows (2014)', ('en', False, True)),
    ('Gladiator.II.2024.1080p.WEBRip.x264.AAC5.1-[YTS.MX]', 'Gladiator.II.2024.1080p.WEBRip.x264.AAC5.1-[YTS.MX]',
     ('und', False, False)),
])
def test_parse_sub_lang(stem, video, expected):
    assert N.parse_sub_lang(stem, video) == expected
