"""End-to-end: plan -> apply -> plan again (nothing left to do) -> undo (back to the original)."""
import os
import time

from plexlm import applier, fs
from plexlm.planner import plan_movies, plan_tv

from conftest import make_tree, snapshot

YTS = 'Anastasia (1997) [BluRay] [1080p] [YTS.AM]'
HG = 'The Hunger Games 4 Film Complete Collection 1080p BluRay 5.1Ch x265 HEVC SUJAIDR'
FS = 'Friendship (2025) (1080p BluRay x265 10bit EAC3 5.1 r00t)'

MOVIES = {
    f'{YTS}/Anastasia.1997.1080p.BluRay.x264-[YTS.AM].mp4': 1000,
    f'{YTS}/Anastasia.1997.1080p.BluRay.x264-[YTS.AM].srt': 120,
    f'{YTS}/Subs/English.srt': 121,
    f'{YTS}/Subs/SDH.eng.HI.srt': 122,
    f'{YTS}/Subs/Forced.eng.srt': 10,
    f'{YTS}/Subs/Spanish.spa.srt': 100,
    f'{YTS}/www.YTS.AM.jpg': 5,
    'Elf.2003.1080p.BluRay.H264.AAC-RARBG/Elf.2003.1080p.BluRay.H264.AAC-RARBG.mp4': 900,
    'Elf.2003.1080p.BluRay.H264.AAC-RARBG/RARBG_DO_NOT_MIRROR.exe': 1,
    'Elf.2003.1080p.BluRay.H264.AAC-RARBG/RARBG.txt': 1,
    'Black.Bag.2025.1080p.MA.WEB-DL.DDP5.1.x265-NeoNoir.mkv': 800,
    'Rango.2011.Extended.1080p.BluRay.DDP.5.1.x265-EDGE2020.mkv': 800,
    'Obsession.2026.1080p.TELESYNC.x264-UNiON/Obsession.2026.1080p.TELESYNC.x264-UNiON.mkv': 700,
    'Obsession.2026.1080p.TELESYNC.x264-UNiON/Sample/Obsession.2026.1080p.TELESYNC.x264-UNiON.sample.mkv': 60,
    'Alien Resurrection 1997 Extended 1080p KINGDOM_RG/Alien.Resurrection.1997.mkv': 900,
    'Alien Resurrection 1997 Extended 1080p KINGDOM_RG/KINGDOM  RG.mkv': 3,
    f'{HG}/The Hunger Games (2012) 1080p BluRay 5.1Ch x265 HEVC SUJAIDR.mkv': 600,
    f'{HG}/The Hunger Games Catching Fire (2013) 1080p BluRay 5.1Ch x265 HEVC SUJAIDR.mkv': 601,
    f'{HG}/SUJAIDR.txt': 1,
    f'{FS}/Friendship (2025) (1080p BluRay x265 10bit r00t).mkv': 950,
    f'{FS}/Featurettes/Connor Extended Garage Scene.mkv': 100,
    f'{FS}/Featurettes/Deleted Scenes/Scene 15.mkv': 101,
    f'{FS}/Additional Audio/Descriptive Audio.ac3': 102,
    'The Act of Killing 2012 1080p BluRay/Ozlem.png': 6,
    'It Follows (2014) [1080p]/It.Follows.2014.1080p.BluRay.x264.YIFY.mp4': 700,
    'It Follows (2014) [1080p]/It.Follows.2014.1080p.BluRay.x264.YIFY.srt': 70,
    'Dune (2021)/Dune (2021).mkv': 800,
    'Dune.2021.2160p.WEB-DL.DDP5.1.mkv': 1200,
    'the sandlot (1993)/The.Sandlot.1993.1080p.BluRay.x265-RARBG.mp4': 650,
    'Sleepers.1080p.Ita.Eng.Aac.Subs.Chap-Wind166.mkv': 660,
    'Rubbish/tmp/lock': 0,
    '.megaignore': 1,
}
MOVIE_OVERRIDES = {'Sleepers.1080p.Ita.Eng.Aac.Subs.Chap-Wind166.mkv': 'Sleepers (1996)'}

TV = {
    'Bluey/Bluey.S01.COMPLETE.720p.DSNP.WEBRip.x264-GalaxyTV[TGx]/Bluey.S01E01.Magic.Xylophone.720p.mkv': 500,
    'Bluey/Bluey.S01.COMPLETE.720p.DSNP.WEBRip.x264-GalaxyTV[TGx]/Bluey.S01E02.Hospital.720p.mkv': 501,
    'Bluey/Bluey.S01.COMPLETE.720p.DSNP.WEBRip.x264-GalaxyTV[TGx]/[TGx]Downloaded from torrentgalaxy.to .txt': 1,
    'Bluey.S03E01.Born.Yesterday.1080p.WEB.mkv': 502,
    'South Park/South Park (1997) Season 22 S22 + Extras (1080p BluRay)/South.Park.S22E01.1080p.mkv': 503,
    'South Park/South Park (1997) Season 22 S22 + Extras (1080p BluRay)/Featurettes/Menu Art.mkv': 30,
    'South Park/South Park (1997) Season 22 S22 + Extras (1080p BluRay)/Featurettes/Deleted Scenes/Dead Kids.mkv': 31,
    'Twin Peaks/S01/Twin.Peaks.0S01E00.720p.ITA.ENG.AAC.x265-MaDTiA.mkv': 504,
    'Twin Peaks/S01/Twin.Peaks.S01E01.720p.ITA.ENG.AAC.x265-MaDTiA.mkv': 505,
    # a second copy of the same episode in another folder: the bigger file wins
    'Twin.Peaks.S01.1080p.BluRay/Twin.Peaks.S01E01.1080p.BluRay.mkv': 905,
    "blues-clues-s-03-e-59/Blue's Clues S04E96C Steve Goes to College (Part 3 of 3).mp4": 40,
    "blues-clues-s-03-e-59/Blue's Clues S04E96D Meet Joe Scrapbook Adventure.mp4": 41,
    "blues-clues-s-03-e-59/Blue's Clues S04E96D Meet Joe Scrapbook Adventure.ia.mp4": 42,
    'Shrinking/Shrinking.S02.1080p.WEBRip.x265-KONTRAST/Shrinking.S02E01.1080p.WEBRip.x265-KONTRAST.mkv': 506,
    'Shrinking/Shrinking.S02.1080p.WEBRip.x265-KONTRAST/Subs/Shrinking.S02E01.1080p.WEBRip.x265-KONTRAST/2_English.srt': 60,
    'Shrinking/Shrinking.S02.1080p.WEBRip.x265-KONTRAST/Subs/Shrinking.S02E01.1080p.WEBRip.x265-KONTRAST/3_Spanish.srt': 61,
    'Adventure Time Season S01-S10/Extras/Season 01/Season 01 - Animatic Extra 1.mkv': 62,
    'Adventure Time Season S01-S10/Season 01/Adventure Time - S01E01 - Slumber Party Panic.mkv': 507,
    'Wondla/Wondla S02 APTV 720x264/WondLa (2024) Season 2 Episode 1- Chapter 1- Home - PrimeWire.mp4': 508,
}
TV_SHOWS = {'Bluey': 'Bluey (2018)', 'South Park': 'South Park (1997)', 'Twin Peaks': 'Twin Peaks (1990)',
            'blues-clues-s-03-e-59': "Blue's Clues (1996)", 'Shrinking': 'Shrinking (2023)',
            'Adventure Time Season S01-S10': 'Adventure Time (2010)'}


def _cycle(tmp_path, files, planner, overrides, opts):
    lib = tmp_path / 'lib'
    q = tmp_path / 'cleanup'
    make_tree(str(lib), files)
    before = snapshot(lib)
    plan = planner('Lib', str(lib), fs.inventory(str(lib)), opts, overrides)
    res = applier.apply_plan(plan, str(q), str(tmp_path / 'logs'))
    assert res.errors == []
    after = snapshot(lib)
    again = planner('Lib', str(lib), fs.inventory(str(lib)), opts, {})
    return lib, q, plan, res, before, after, again


def test_movies_tidy_rerun_and_undo(tmp_path, opts):
    lib, q, plan, res, before, after, again = _cycle(tmp_path, MOVIES, plan_movies, MOVIE_OVERRIDES, opts)
    names = set(after)
    assert names == {
        '.megaignore', 'Rubbish/tmp/lock',
        'Anastasia (1997)/Anastasia (1997).mp4',
        'Anastasia (1997)/Anastasia (1997).en.srt',
        'Anastasia (1997)/Anastasia (1997).en.sdh.srt',
        'Anastasia (1997)/Anastasia (1997).en.forced.srt',
        'Elf (2003)/Elf (2003).mp4',
        'Black Bag (2025)/Black Bag (2025).mkv',
        'Rango (2011) {edition-Extended}/Rango (2011) {edition-Extended}.mkv',
        'Obsession (2026)/Obsession (2026).mkv',
        'Alien Resurrection (1997) {edition-Extended}/Alien Resurrection (1997) {edition-Extended}.mkv',
        'The Hunger Games (2012)/The Hunger Games (2012).mkv',
        'The Hunger Games Catching Fire (2013)/The Hunger Games Catching Fire (2013).mkv',
        'Friendship (2025)/Friendship (2025).mkv',
        'Friendship (2025)/Featurettes/Connor Extended Garage Scene.mkv',
        'Friendship (2025)/Deleted Scenes/Scene 15.mkv',
        'It Follows (2014)/It Follows (2014).mp4',
        'It Follows (2014)/It Follows (2014).srt',
        'Dune (2021)/Dune (2021).mkv',
        'Dune (2021)/Dune (2021) - v2.mkv',
        'The Sandlot (1993)/The Sandlot (1993).mp4',
        'Sleepers (1996)/Sleepers (1996).mkv',
    }
    # folder capitalisation was fixed on disk, not just in the plan
    assert 'The Sandlot (1993)' in os.listdir(lib)
    # junk went to the cleanup folder, nothing deleted
    assert len(snapshot(q)) == len(before) - len(after)
    assert any('NO VIDEO' in n for n in plan.notes)
    # second run: nothing left to change
    assert again.moves == [] and again.junk == [], (again.moves, again.junk)
    # undo restores the exact original tree
    undone = applier.undo(res.log_path)
    assert undone.errors == []
    assert snapshot(lib) == before
    assert snapshot(q) == {}


def test_tv_tidy_rerun_and_undo(tmp_path, opts):
    lib, q, plan, res, before, after, again = _cycle(tmp_path, TV, plan_tv, TV_SHOWS, opts)
    assert set(after) == {
        'Bluey (2018)/Season 01/Bluey (2018) - S01E01.mkv',
        'Bluey (2018)/Season 01/Bluey (2018) - S01E02.mkv',
        'Bluey (2018)/Season 03/Bluey (2018) - S03E01.mkv',            # loose download merged into the show
        'South Park (1997)/Season 22/South Park (1997) - S22E01.mkv',
        'South Park (1997)/Season 22/Featurettes/Menu Art.mkv',
        'South Park (1997)/Season 22/Deleted Scenes/Dead Kids.mkv',
        'Twin Peaks (1990)/Season 01/Twin Peaks (1990) - S01E00.mkv',
        'Twin Peaks (1990)/Season 01/Twin Peaks (1990) - S01E01.mkv',
        "Blue's Clues (1996)/Season 04/Blue's Clues (1996) - S04E96 - Part C.mp4",
        "Blue's Clues (1996)/Season 04/Blue's Clues (1996) - S04E96 - Part D.mp4",
        'Shrinking (2023)/Season 02/Shrinking (2023) - S02E01.mkv',
        'Shrinking (2023)/Season 02/Shrinking (2023) - S02E01.en.srt',
        'Adventure Time (2010)/Season 01/Adventure Time (2010) - S01E01.mkv',
        'Adventure Time (2010)/Season 01/Featurettes/Season 01 - Animatic Extra 1.mkv',
        'Wondla/Season 02/Wondla - S02E01.mp4',
    }
    assert sum('DUPLICATE EPISODE' in n for n in plan.notes) == 2
    assert len(after['Twin Peaks (1990)/Season 01/Twin Peaks (1990) - S01E01.mkv']) == 905
    assert again.moves == [] and again.junk == [], (again.moves, again.junk)
    undone = applier.undo(res.log_path)
    assert undone.errors == []
    assert snapshot(lib) == before


def test_folders_still_downloading_are_skipped(tmp_path, opts):
    lib = tmp_path / 'lib'
    make_tree(str(lib), {'New.Movie.2026.1080p/New.Movie.2026.1080p.mkv': 900,
                         'Busy.Movie.2026.1080p/Busy.Movie.2026.1080p.mkv.part': 900,
                         'Elf.2003.1080p.mkv': 900})
    fresh = lib / 'New.Movie.2026.1080p' / 'New.Movie.2026.1080p.mkv'
    os.utime(fresh, (time.time(), time.time()))
    plan = plan_movies('Lib', str(lib), fs.inventory(str(lib)), opts)
    assert sorted(plan.skipped) == ['Busy.Movie.2026.1080p', 'New.Movie.2026.1080p']
    assert plan.moves == [('Elf.2003.1080p.mkv', 'Elf (2003)/Elf (2003).mkv')]


def test_existing_target_is_not_overwritten(tmp_path, opts):
    lib = tmp_path / 'lib'
    make_tree(str(lib), {'Elf (2003)/Elf (2003).mkv': 900, 'Elf.2003.720p.mkv': 500})
    plan = plan_movies('Lib', str(lib), fs.inventory(str(lib)), opts)
    assert plan.moves == [('Elf.2003.720p.mkv', 'Elf (2003)/Elf (2003) - v2.mkv')]
