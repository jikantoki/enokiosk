#!/bin/sh
# ENOKIOSK (xyz.enoki.kiosk): install as a systemd service that starts at boot.
#
#   sudo ./packaging/install-service.sh [--with-deps] [--no-start]
#   sudo ./packaging/install-service.sh --uninstall
#   ./packaging/install-service.sh --dry-run
#
# Installs to /usr/lib/enokiosk, config to /etc/enokiosk/config.json
# (an existing config is kept), unit to /etc/systemd/system/enokiosk.service.
set -eu

APP=ENOKIOSK
ID=xyz.enoki.kiosk
LIBDIR=/usr/lib/enokiosk
CONFDIR=/etc/enokiosk
UNIT=/etc/systemd/system/enokiosk.service
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)

WITH_DEPS=0; NO_START=0; UNINSTALL=0; DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --with-deps) WITH_DEPS=1 ;;
    --no-start)  NO_START=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --dry-run)   DRY_RUN=1 ;;
    -h|--help)   sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

run() {
  if [ "$DRY_RUN" = 1 ]; then echo "[dry-run] $*"; else "$@"; fi
}

if [ "$DRY_RUN" = 0 ] && [ "$(id -u)" != 0 ]; then
  echo "root required: sudo $0 $*" >&2; exit 1
fi

if [ "$UNINSTALL" = 1 ]; then
  run systemctl disable --now enokiosk.service || true
  run rm -f "$UNIT"
  run systemctl daemon-reload || true
  run rm -rf "$LIBDIR"
  echo "Removed service and $LIBDIR (config kept in $CONFDIR, user 'enokiosk' kept)."
  exit 0
fi

# Optional: packages ENOKIOSK uses when present
# (fastfetch: Debian 13+/Ubuntu 25.04+; nvidia-smi: virtual pkg on Ubuntu,
#  real pkg in Debian non-free -- pulls the matching NVIDIA utils)
if [ "$WITH_DEPS" = 1 ]; then
  run apt-get update
  run apt-get install -y python3 fastfetch nvidia-smi pciutils
fi

# Dedicated system user
if ! getent passwd enokiosk >/dev/null 2>&1; then
  run adduser --system --group --no-create-home \
      --home /nonexistent --shell /usr/sbin/nologin \
      --gecos "ENOKIOSK server monitor" enokiosk
fi
for grp in video render; do
  if getent group "$grp" >/dev/null 2>&1; then
    run usermod -a -G "$grp" enokiosk || true
  fi
done

# Application files
run install -d -m 0755 "$LIBDIR" "$LIBDIR/web" "$CONFDIR"
run install -m 0644 "$SRC/app.py" "$SRC/fastfetch.jsonc" "$LIBDIR/"
run install -m 0644 "$SRC/web/index.html" "$SRC/web/api.html" \
                    "$SRC/web/style.css" "$SRC/web/app.js" "$SRC/web/favicon.svg" "$LIBDIR/web/"
if [ -f "$CONFDIR/config.json" ]; then
  echo "Keeping existing $CONFDIR/config.json"
else
  run install -m 0640 "$SRC/config.json" "$CONFDIR/config.json"
fi
run chown root:enokiosk "$CONFDIR/config.json" || true

# Launcher + desktop entry (ID: xyz.enoki.kiosk)
if [ "$DRY_RUN" = 1 ]; then
  echo "[dry-run] write /usr/bin/enokiosk, /usr/share/applications/$ID.desktop"
else
  printf '#!/bin/sh\nexec python3 %s/app.py --config %s/config.json "$@"\n' \
         "$LIBDIR" "$CONFDIR" > /usr/bin/enokiosk
  chmod 0755 /usr/bin/enokiosk
  install -d -m 0755 /usr/share/applications /usr/share/metainfo
  install -m 0644 "$SRC/packaging/$ID.desktop" /usr/share/applications/
  install -m 0644 "$SRC/packaging/$ID.metainfo.xml" /usr/share/metainfo/
  install -d -m 0755 /usr/share/icons/hicolor/scalable/apps
  install -m 0644 "$SRC/web/favicon.svg" /usr/share/icons/hicolor/scalable/apps/$ID.svg
fi

# systemd unit: enable = start at boot, then start now
run install -m 0644 "$SRC/packaging/enokiosk.service" "$UNIT"
run systemctl daemon-reload
run systemctl enable enokiosk.service
if [ "$NO_START" = 0 ]; then
  run systemctl restart enokiosk.service
  if [ "$DRY_RUN" = 0 ]; then
    systemctl --no-pager --lines=0 status enokiosk.service || true
  fi
fi

echo "$APP ($ID) installed. http://localhost:6000  config: $CONFDIR/config.json"
echo "Logs: journalctl -u enokiosk -f"
