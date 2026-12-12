#!/usr/bin/env bash
# Plex Library Manager installer for Ubuntu/Debian Plex servers.
#
#   curl -fsSL https://github.com/NickOCorley/plex-library-manager/releases/latest/download/install.sh | sudo bash
#
# Downloads the newest release from GitHub, checks its SHA-256, installs it with apt, then runs setup.
set -euo pipefail

REPO="${PLEXLM_REPO:-NickOCorley/plex-library-manager}"

say()  { printf '\033[1m==> %s\033[0m\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || fail "run as root:  curl -fsSL ... | sudo bash"
command -v apt-get >/dev/null || fail "this installer supports Debian/Ubuntu (apt) only"
command -v systemctl >/dev/null || fail "systemd is required"
apt_update() {
  # A broken third-party repository (e.g. Plex's retired downloads.plex.tv/repo/deb) makes `apt-get update`
  # fail even though everything we need is still available, so warn instead of stopping.
  if ! apt-get update -qq 2>"$1"; then
    echo "Warning: 'apt-get update' reported problems (continuing anyway):" >&2
    sed 's/^/    /' "$1" >&2
    if grep -q 'downloads.plex.tv/repo/deb' "$1"; then
      echo "    Plex moved its apt repository; see https://github.com/$REPO#plex-apt-repository-error" >&2
    fi
  fi
}

for tool in curl python3 sha256sum; do
  command -v "$tool" >/dev/null || { apt_update /dev/null; apt-get install -y -qq curl python3 coreutils >/dev/null; break; }
done

if [[ -d /var/lib/plexmediaserver || -d /var/snap/plexmediaserver ]]; then
  say "Found Plex Media Server on this machine"
else
  echo "Note: Plex Media Server was not found here. That is fine if Plex runs in Docker; setup will ask for its address."
fi

say "Looking up the latest release of $REPO"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsSL -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/$REPO/releases/latest" -o "$TMP/release.json" \
  || fail "could not reach GitHub (is the repository public and does it have a release?)"
read -r TAG DEB_URL SUMS_URL < <(python3 - "$TMP/release.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
assets = {a["name"]: a["browser_download_url"] for a in d.get("assets", [])}
deb = next((u for n, u in assets.items() if n.endswith("_all.deb")), "")
print(d.get("tag_name", "?"), deb or "-", assets.get("SHA256SUMS", "-"))
PY
)
[[ "$DEB_URL" != "-" ]] || fail "release $TAG has no .deb file"
[[ "$SUMS_URL" != "-" ]] || fail "release $TAG has no SHA256SUMS file"
DEB="$(basename "$DEB_URL")"

say "Downloading $DEB ($TAG)"
curl -fsSL "$DEB_URL" -o "$TMP/$DEB"
curl -fsSL "$SUMS_URL" -o "$TMP/SHA256SUMS"
(cd "$TMP" && grep " $DEB\$" SHA256SUMS | sha256sum -c --quiet -) || fail "checksum mismatch, not installing"

say "Installing"
apt_update "$TMP/apt-update.log"
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$TMP/$DEB" >/dev/null \
  || fail "apt-get could not install $DEB (see the messages above)"
echo "    installed $(plexlm --version)"

if [[ -e /dev/tty ]] && (exec </dev/tty) 2>/dev/null; then
  say "Setup"
  plexlm setup </dev/tty || true
else
  echo "No terminal available: run  sudo plexlm setup  to finish."
fi

say "Checking everything"
plexlm check || true

systemctl start --no-block plexlm.service || true
cat <<EOF

Done. Plex Library Manager runs every night (and after reboots); updates install automatically.
  First run started in the background:   journalctl -fu plexlm.service
  Reports of what it changes or would:   ls /var/lib/plexlm/reports/
  Change settings:                       sudo plexlm setup
  Undo a run:                            sudo plexlm history   then   sudo plexlm undo <file>
EOF
