#!/usr/bin/env bash
# Build build/plex-library-manager_<version>_all.deb (needs dpkg-deb; run on Debian/Ubuntu or in CI).
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
PKG=plex-library-manager
VERSION="${1:-$(sed -n "s/^__version__ = '\(.*\)'/\1/p" src/plexlm/__init__.py)}"
[[ -n "$VERSION" ]] || { echo "could not read version" >&2; exit 1; }

ROOT="build/deb/${PKG}_${VERSION}_all"
rm -rf build/deb
mkdir -p "$ROOT/DEBIAN" "$ROOT/usr/lib/python3/dist-packages" "$ROOT/usr/bin" "$ROOT/lib/systemd/system" \
         "$ROOT/etc/apt/apt.conf.d" "$ROOT/usr/share/doc/$PKG"

cp -r src/plexlm "$ROOT/usr/lib/python3/dist-packages/"
find "$ROOT" -name __pycache__ -type d -prune -exec rm -rf {} +
sed -i "s/^__version__ = .*/__version__ = '$VERSION'/" "$ROOT/usr/lib/python3/dist-packages/plexlm/__init__.py"

cat > "$ROOT/usr/bin/plexlm" <<'EOF'
#!/bin/sh
exec /usr/bin/python3 -m plexlm "$@"
EOF
chmod 755 "$ROOT/usr/bin/plexlm"

install -m 644 packaging/systemd/*.service packaging/systemd/*.timer "$ROOT/lib/systemd/system/"
install -m 644 packaging/apt/80plexlm-update "$ROOT/etc/apt/apt.conf.d/"
install -m 644 README.md config.example.yaml overrides.example.yaml "$ROOT/usr/share/doc/$PKG/"

install -m 755 packaging/debian/postinst packaging/debian/prerm packaging/debian/postrm "$ROOT/DEBIAN/"
echo "/etc/apt/apt.conf.d/80plexlm-update" > "$ROOT/DEBIAN/conffiles"
SIZE="$(du -sk --exclude=DEBIAN "$ROOT" | cut -f1)"
sed "s/@VERSION@/$VERSION/; s/@SIZE@/$SIZE/" packaging/debian/control.in > "$ROOT/DEBIAN/control"

# CRLF line endings would break the maintainer scripts on Linux
find "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/lib" "$ROOT/etc" -type f -exec sed -i 's/\r$//' {} +

mkdir -p build
dpkg-deb --root-owner-group --build "$ROOT" "build/${PKG}_${VERSION}_all.deb" >/dev/null
echo "build/${PKG}_${VERSION}_all.deb"
