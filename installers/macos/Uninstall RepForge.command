#!/bin/bash
# Removes RepForge.app. Asks before deleting your settings.
echo "=== Uninstall RepForge ==="
if curl -s -m 2 http://127.0.0.1:8765/api/ping 2>/dev/null | grep -q repforge; then
  echo "RepForge is running. Quit it first (Dock icon, or the Quit button in the page)."; read -r -p "Press Return to close." _; exit 1
fi
found=0
for app in /Applications/RepForge.app "$HOME/Applications/RepForge.app"; do
  if [ -d "$app" ]; then rm -rf "$app" && echo "Removed $app"; found=1; fi
done
SUPPORT="$HOME/Library/Application Support/RepForge"
if [ -d "$SUPPORT" ]; then rm -rf "$SUPPORT" && echo "Removed $SUPPORT"; found=1; fi
[ $found = 1 ] || echo "RepForge wasn't found."
if [ -d "$HOME/.repforge" ]; then
  read -r -p "Also delete your RepForge settings and log (~/.repforge)? [y/N] " ans
  case "$ans" in [yY]*) rm -rf "$HOME/.repforge" && echo "Settings deleted." ;; *) echo "Settings kept." ;; esac
fi
echo "Done."
read -r -p "Press Return to close." _
