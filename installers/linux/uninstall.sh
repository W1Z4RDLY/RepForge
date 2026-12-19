#!/bin/bash
# Removes RepForge. Asks before deleting your settings.
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
echo "=== Uninstall RepForge ==="
if curl -s -m 2 http://127.0.0.1:8765/api/ping 2>/dev/null | grep -q repforge; then
  echo "RepForge is running. Click Quit in its browser tab first."; exit 1
fi
rm -rf "$DATA/repforge" "$DATA/applications/repforge.desktop" "$HOME/.local/bin/repforge"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA/applications" >/dev/null 2>&1
echo "Removed the program, menu entry and 'repforge' command."
if [ -f /etc/udev/rules.d/99-repforge-makerbot.rules ]; then
  echo "(The udev rule /etc/udev/rules.d/99-repforge-makerbot.rules was left in place; delete it with sudo if you like.)"
fi
if [ -d "$HOME/.repforge" ] && [ -t 0 ]; then
  read -r -p "Also delete your RepForge settings and log (~/.repforge)? [y/N] " a
  case "$a" in [yY]*) rm -rf "$HOME/.repforge" && echo "Settings deleted." ;; *) echo "Settings kept." ;; esac
fi
echo "Done."
