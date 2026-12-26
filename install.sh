#!/bin/bash
# Puts Doorstep in your app menu and in right-click > Open With. No password needed. Safe to run again to update.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

ID=app.doorstep.Doorstep
APP="$HOME/.local/share/doorstep/app"
MENU="$HOME/.local/share/applications"
ICONS="$HOME/.local/share/icons/hicolor/scalable/apps"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/$ID.desktop"

# Doorstep becomes the double-click app for these...
MAIN=(application/vnd.debian.binary-package application/x-rpm application/vnd.appimage application/vnd.flatpak.ref)
# ...and is only offered under Open With for these.
ALSO=(application/vnd.flatpak application/x-shellscript application/x-tar application/x-compressed-tar
      application/x-xz-compressed-tar application/x-bzip-compressed-tar application/x-bzip2-compressed-tar
      application/x-zstd-compressed-tar)

python3 - <<'PY' || { echo "Doorstep needs GTK 4 and libadwaita 1.7 or newer."; exit 1; }
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1"); gi.require_version("GioUnix", "2.0")
from gi.repository import Adw
raise SystemExit(Adw.get_minor_version() < 7)
PY

first_time=yes; [ -d "$APP" ] && first_time=no
if [ -f "$APP/main.py" ]; then python3 "$APP/main.py" --quit || exit 1; fi   # refuses while it's installing something

# What GNOME itself would open. xdg-mime can name apps that GNOME skips because they aren't usable.
opener() {
  python3 -c 'import sys
from gi.repository import Gio
app = Gio.AppInfo.get_default_for_type(sys.argv[1], False)
print(app.get_id() if app else "")' "$1"
}
declare -A before
for t in "${ALSO[@]}"; do before[$t]=$(opener "$t"); done

mkdir -p "$APP" "$MENU" "$ICONS"
rm -rf "$APP"
cp -r src "$APP"
rm -rf "$APP/__pycache__"
cp "src/icons/$ID.svg" "$ICONS/"

cat > "$MENU/$ID.desktop" <<D
[Desktop Entry]
Type=Application
Name=Doorstep
Comment=Install downloaded apps with one click
Exec=/usr/bin/python3 "$APP/main.py" %F
Icon=$ID
Categories=System;PackageManager;
Keywords=install;package;deb;rpm;appimage;flatpak;download;
StartupNotify=true
StartupWMClass=$ID
MimeType=$(IFS=';'; echo "${MAIN[*]};${ALSO[*]}");
D
update-desktop-database "$MENU"

for t in "${MAIN[@]}"; do xdg-mime default "$ID.desktop" "$t"; done
for t in "${ALSO[@]}"; do   # keep whatever opened these before
  if [ -n "${before[$t]}" ] && [ "$(opener "$t")" != "${before[$t]}" ]; then
    xdg-mime default "${before[$t]}" "$t"
  fi
done

# Watching Downloads starts on; turn it off in Doorstep's menu. Updates keep your choice.
if [ "$first_time" = yes ] || [ -f "$AUTOSTART" ]; then
  mkdir -p "$(dirname "$AUTOSTART")"
  cat > "$AUTOSTART" <<D
[Desktop Entry]
Type=Application
Name=Doorstep (watches Downloads)
Exec=/usr/bin/python3 "$APP/main.py" --background
Icon=$ID
NoDisplay=true
D
  # its own service, so closing this terminal doesn't end it
  systemd-run --user --quiet --collect /usr/bin/python3 "$APP/main.py" --background
fi
echo "Doorstep is installed. Find it in your app menu."
