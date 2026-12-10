#!/bin/sh
# ENOKIOSK (xyz.enoki.kiosk): build a .deb package.
#
#   ./build.sh [VERSION] [OUTPUT_DIR]   # default output: dist/enokiosk.deb
#   ENOKIOSK_DEPENDS="python3, pciutils" ./build.sh   # override deps
#
# Installing the .deb (sudo apt install ./dist/enokiosk.deb) automatically:
#   - installs dependencies: python3, fastfetch, nvidia-smi, pciutils
#     (fastfetch: Debian 13+/Ubuntu 25.04+ repositories;
#      nvidia-smi: virtual package on Ubuntu -> matching nvidia-utils-*,
#                  real package in Debian non-free)
#   - creates the 'enokiosk' system user
#   - registers, enables (start at boot) and starts enokiosk.service
set -eu

VERSION=${1:-1.0.0}
SRC=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
OUTDIR=${2:-"$SRC/dist"}
DEPENDS=${ENOKIOSK_DEPENDS:-"python3 (>= 3.9), fastfetch, nvidia-smi, pciutils"}
MAINTAINER=${ENOKIOSK_MAINTAINER:-"ときえのき <enoki@enoki.xyz>"}

command -v dpkg-deb >/dev/null 2>&1 || {
  echo "dpkg-deb not found: sudo apt install dpkg-dev" >&2; exit 1; }

STAGE=$(mktemp -d)
chmod 0755 "$STAGE"
trap 'rm -rf "$STAGE"' EXIT INT TERM

# --- payload -------------------------------------------------------------
install -d -m 0755 \
  "$STAGE/DEBIAN" \
  "$STAGE/usr/lib/enokiosk/web" \
  "$STAGE/usr/bin" \
  "$STAGE/etc/enokiosk" \
  "$STAGE/lib/systemd/system" \
  "$STAGE/usr/share/applications" \
  "$STAGE/usr/share/metainfo" \
  "$STAGE/usr/share/icons/hicolor/scalable/apps" \
  "$STAGE/usr/share/doc/enokiosk"

install -m 0644 "$SRC/app.py" "$SRC/fastfetch.jsonc" "$STAGE/usr/lib/enokiosk/"
install -m 0644 "$SRC/web/index.html" "$SRC/web/api.html" \
                "$SRC/web/style.css" "$SRC/web/app.js" "$SRC/web/favicon.svg" \
                "$STAGE/usr/lib/enokiosk/web/"
install -m 0640 "$SRC/config.json" "$STAGE/etc/enokiosk/config.json"
install -m 0644 "$SRC/packaging/enokiosk.service" "$STAGE/lib/systemd/system/"
install -m 0644 "$SRC/packaging/xyz.enoki.kiosk.desktop" \
                "$STAGE/usr/share/applications/"
install -m 0644 "$SRC/packaging/xyz.enoki.kiosk.metainfo.xml" \
                "$STAGE/usr/share/metainfo/"
install -m 0644 "$SRC/web/favicon.svg" \
                "$STAGE/usr/share/icons/hicolor/scalable/apps/xyz.enoki.kiosk.svg"
install -m 0644 "$SRC/README.md" "$STAGE/usr/share/doc/enokiosk/README.md"

printf '#!/bin/sh\nexec python3 /usr/lib/enokiosk/app.py --config /etc/enokiosk/config.json "$@"\n' \
  > "$STAGE/usr/bin/enokiosk"
chmod 0755 "$STAGE/usr/bin/enokiosk"

# --- control -------------------------------------------------------------
cat > "$STAGE/DEBIAN/control" <<EOF
Package: enokiosk
Version: $VERSION
Section: admin
Priority: optional
Architecture: all
Depends: $DEPENDS
Maintainer: $MAINTAINER
Homepage: https://enoki.xyz
Description: ENOKIOSK - display-only server load monitor (xyz.enoki.kiosk)
 ENOKIOSK shows CPU, memory, storage and GPU usage, network throughput
 and temperatures on a single Web UI page (http://localhost:6000),
 readable from a distance on HD to 4K kiosk displays, with a JSON API
 at /api. It runs as the enokiosk systemd service, enabled at boot,
 and uses fastfetch and nvidia-smi when available.
EOF

echo "/etc/enokiosk/config.json" > "$STAGE/DEBIAN/conffiles"

for script in postinst prerm postrm; do
  install -m 0755 "$SRC/packaging/debian/$script" "$STAGE/DEBIAN/$script"
done

# --- build ---------------------------------------------------------------
mkdir -p "$OUTDIR"
DEB="$OUTDIR/enokiosk.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB" >/dev/null
echo "Built: $DEB"
echo "Install: sudo apt install $DEB"
