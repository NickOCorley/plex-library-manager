# Plex Library Manager

Keeps a Plex library tidy without you lifting a finger:

- **Renames** movies and TV shows to the layout Plex matches best:
  `Movies/Dune (2021)/Dune (2021).mkv` and `TV Shows/Bluey (2018)/Season 01/Bluey (2018) - S01E01.mkv`.
  Splits box sets into separate movies, merges shows spread over several folders, files bonus material
  into `Featurettes` / `Deleted Scenes`, tags Extended/Director's Cut editions.
- **Cleans out junk**: torrent ads (`.txt`, `.nfo`, `RARBG_DO_NOT_MIRROR.exe`, YTS posters), samples, screenshots,
  foreign-language subtitles and duplicate episodes. Nothing is deleted: junk is *moved* to a `_PlexCleanup`
  folder next to the library, and every run can be undone.
- **Downloads missing subtitles** from OpenSubtitles (skipping videos that already have them, inside or out).
- **Tells Plex to rescan** the libraries it changed.

It runs nightly on the Plex server, survives reboots, finds your libraries by asking Plex, and updates itself
from GitHub Releases.

## Install

On the Ubuntu/Debian machine that runs Plex Media Server:

```bash
curl -fsSL https://github.com/NickOCorley/plex-library-manager/releases/latest/download/install.sh | sudo bash
```

The installer downloads the newest release, verifies its checksum, installs it with `apt`, and walks you through
a short setup (preview or apply mode, an optional OpenSubtitles account, automatic updates). That's it: the
libraries and Plex token are read from Plex itself.

Requirements: Ubuntu 22.04+ or Debian 12+ with systemd, and Plex installed on the same machine (Docker works too,
see [Plex in Docker](#plex-in-docker)). Your media folders must be visible on the server, which they already are if
Plex can play them.

## First days: preview mode

Setup starts in **preview mode** (`mode: report`). The nightly run changes nothing and writes a report of what it
*would* do:

```bash
ls /var/lib/plexlm/reports/
less /var/lib/plexlm/reports/<newest>_Movies.txt
```

Each report lists every rename (old → new), everything headed for the cleanup folder, and a "NEEDS A LOOK"
section (missing years, guessed show names, duplicates). Fix anything odd with an
[override](#when-a-name-comes-out-wrong), then switch to apply mode with `sudo plexlm setup` (or set
`mode: apply` in `/etc/plexlm/config.yaml`).

## Everyday commands

| Command | What it does |
|---|---|
| `sudo plexlm plan` | Write a fresh report now, change nothing |
| `sudo systemctl start plexlm` | Do a full run now (same as the nightly one) |
| `sudo plexlm history` | List past runs that changed files |
| `sudo plexlm undo <log file>` | Put every file from that run back where it was |
| `sudo plexlm check` | Check Plex, folders, OpenSubtitles login, updates |
| `sudo plexlm setup` | Change settings |
| `sudo plexlm self-update` | Install the newest release now (`--check` to only look) |
| `journalctl -u plexlm` | Logs of the nightly runs |

## How it stays safe

- **Nothing is deleted.** Junk goes to `_PlexCleanup` next to each library (e.g. `/mnt/media/_PlexCleanup`),
  keeping the original folder structure. Empty it yourself when you're happy.
- **Every run can be undone** exactly, from the change log in `/var/lib/plexlm/changes/`.
- **Downloads in progress are left alone**: folders changed in the last hour, or holding `.part`/`.!qB` files,
  are skipped until a later night.
- **Unmounted shares are detected**: a missing or empty library folder stops the run for that library.
- **Existing files are never overwritten**: a second copy of a movie is kept as another Plex version
  (`Dune (2021) - v2.mkv`); for duplicate episodes the larger file is kept and the other moved to cleanup.
- **It runs as the Plex user**, so it can touch exactly what Plex can.

## Subtitles

Subtitles come from [OpenSubtitles.com](https://www.opensubtitles.com), the current home of opensubtitles.org
(same account). Create a free account and an API key at <https://www.opensubtitles.com/en/consumers>, then run
`sudo plexlm setup`. Matches are made by file hash first (exact sync for that release), then by title/year or
show/season/episode. Machine-translated subtitles are ignored. Videos with built-in subtitles in your language are
skipped (detected with `ffprobe`).

Free accounts get a limited number of downloads per day, so a large library fills in over several nights.
`max_downloads_per_run` caps each night. Titles with no subtitles available are retried weekly.

## Automatic updates

A daily timer (plus a check 15 minutes after boot) looks for a newer
[GitHub release](https://github.com/NickOCorley/plex-library-manager/releases), verifies the `.deb` against the
release's `SHA256SUMS`, and installs it with `apt`. Running `sudo apt update` also kicks off that check in the
background. Turn it off with `updates: {auto_install: false}` in the config (you can still run
`sudo plexlm self-update`), or delete `/etc/apt/apt.conf.d/80plexlm-update` to drop the `apt update` hook only.

## When a name comes out wrong

Add the item to `/etc/plexlm/overrides.yaml` (examples in
`/usr/share/doc/plex-library-manager/overrides.example.yaml`):

```yaml
movies:
  "The Star Chamber.mp4": "The Star Chamber (1983)"     # current file or folder name: wanted name
tv:
  "Bluey": "Bluey (2018)"
```

## Media on a network share

If your media lives on a NAS or Windows share (e.g. `\\10.5.10.18\Media`), mount it on the Plex server so Plex
and this tool see a normal folder. Plex can't use `\\server\share` paths on Linux.

```bash
sudo apt install cifs-utils
sudo mkdir -p /mnt/media
sudo sh -c 'printf "username=YOUR_USER\npassword=YOUR_PASSWORD\n" > /etc/smb-media.cred && chmod 600 /etc/smb-media.cred'
echo '//10.5.10.18/Media /mnt/media cifs credentials=/etc/smb-media.cred,uid=plex,gid=plex,iocharset=utf8,vers=3.0,nofail,_netdev,x-systemd.automount 0 0' | sudo tee -a /etc/fstab
sudo mount -a
```

Then add `/mnt/media/Movies` and `/mnt/media/TVShows` as libraries in Plex. Plex's automatic change detection
doesn't work over network shares, which is why this tool asks Plex to rescan after each run.

## Plex in Docker

Plex inside a container sees paths like `/data/movies`. `sudo plexlm setup` notices when those folders don't exist
on the host and asks where they are, saving a mapping such as:

```yaml
plex:
  url: http://127.0.0.1:32400
  token: YOUR_PLEX_TOKEN        # https://support.plex.tv/articles/204059436
  path_map:
    /data/movies: /srv/media/Movies
```

## Configuration

Everything lives in `/etc/plexlm/config.yaml`. Every setting has a sensible default, and the fully commented
reference is [`config.example.yaml`](config.example.yaml). Useful ones:
`keep_subtitle_languages`, `subtitles.languages`, `min_age_minutes`, `quarantine_dir`, and `libraries` (if you'd
rather list folders yourself than use `auto`).

## Plex apt repository error

If `apt update` says `The repository 'https://downloads.plex.tv/repo/deb public Release' no longer has a Release
file`, your server still points at Plex's retired repository. Switch it to the current one:

```bash
grep -rl 'downloads.plex.tv/repo/deb' /etc/apt/sources.list /etc/apt/sources.list.d/   # shows the file(s)
curl -fsSL https://downloads.plex.tv/plex-keys/PlexSign.key | sudo gpg --dearmor -o /usr/share/keyrings/plex.gpg
echo 'deb [signed-by=/usr/share/keyrings/plex.gpg] https://repo.plex.tv/deb/ public main' \
  | sudo tee /etc/apt/sources.list.d/plexmediaserver.list
# then delete or comment out the old downloads.plex.tv line in any other file grep listed
sudo apt update
```

## Uninstall

```bash
sudo apt remove plex-library-manager     # keeps settings and history
sudo apt purge plex-library-manager      # removes those too
```

Your media and `_PlexCleanup` folders are never touched by uninstalling.

## Development and releases

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest
python -m plexlm --config my-test-config.yaml plan
```

It also runs from Windows against UNC paths (`\\server\share\Movies`) for one-off use.

To publish a release: bump `__version__` in `src/plexlm/__init__.py`, commit, then

```bash
git tag v0.2.0 && git push origin v0.2.0
```

GitHub Actions tests, builds `plex-library-manager_<version>_all.deb`, smoke-installs it, and publishes the
release with `install.sh` and `SHA256SUMS`. Installed copies pick it up within a day. The repository must be
public for the installer and updater to download releases without a login.
