#!/bin/bash
# Takes Doorstep away. Apps you installed with it stay, and so does the list of them.
set -euo pipefail
ID=app.doorstep.Doorstep
APP="$HOME/.local/share/doorstep/app"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"
if [ -f "$APP/main.py" ]; then python3 "$APP/main.py" --quit || exit 1; fi   # refuses while it's installing something
rm -rf "$APP" "$HOME/.cache/doorstep"
rm -f "$CONFIG/autostart/$ID.desktop" "$HOME/.local/share/applications/$ID.desktop" \
      "$HOME/.local/share/icons/hicolor/scalable/apps/$ID.svg"
[ -f "$CONFIG/mimeapps.list" ] && sed -i "/=$ID\.desktop;\?$/d" "$CONFIG/mimeapps.list"
update-desktop-database "$HOME/.local/share/applications"
echo "Doorstep is removed."
