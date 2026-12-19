#!/bin/bash
# RepForge installer for Linux. Run it from a terminal:   bash install.sh
#
# Installs into ~/.local/share/repforge (no root needed), adds RepForge to your
# applications menu and a "repforge" command. It may ask for your password once
# to let your user account talk to the printer's USB port.

set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
fail() { echo; echo "ERROR: $*"; exit 1; }
ask() { [ -t 0 ] || return 1; read -r -p "$1 [Y/n] " a; case "$a" in [nN]*) return 1 ;; *) return 0 ;; esac; }

SRC=""
for d in "$HERE" "$HERE/.." "$HERE/../.."; do
  if [ -f "$d/repforge/__init__.py" ]; then SRC="$(cd "$d" && pwd)"; break; fi
done
[ -n "$SRC" ] || fail "Can't find the RepForge program files next to this installer."
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/repforge/__init__.py")"

DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
DEST="$DATA/repforge"
BIN="$HOME/.local/bin"

echo "=== Installing RepForge $VERSION ==="
echo

# --- 1. Python 3.9+ with venv -----------------------------------------------
PY=""
for p in python3 python3.13 python3.12 python3.11 python3.10 python3.9; do
  command -v "$p" >/dev/null 2>&1 || continue
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then PY="$(command -v "$p")"; break; fi
done
if [ -z "$PY" ]; then
  echo "RepForge needs Python 3.9 or newer. Install it with your package manager, e.g.:"
  echo "  Ubuntu/Debian/Mint:  sudo apt install python3 python3-venv"
  echo "  Fedora:              sudo dnf install python3"
  echo "  Arch:                sudo pacman -S python"
  fail "Python 3 not found."
fi
echo "Using Python: $PY ($("$PY" -c 'import platform; print(platform.python_version())'))"

if curl -s -m 2 http://127.0.0.1:8765/api/ping 2>/dev/null | grep -q repforge; then
  fail "RepForge is running. Click Quit in its browser tab, then run this installer again."
fi

# --- 2. Program files and Python environment ---------------------------------
mkdir -p "$DEST" "$BIN" || fail "Can't create $DEST"
rm -rf "$DEST/app" "$DEST/venv"
mkdir -p "$DEST/app"
echo "Copying program files..."
cp -R "$SRC/repforge" "$SRC/requirements.txt" "$DEST/app/"
find "$DEST/app" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$SRC/installers/assets/icon.png" "$DEST/icon.png" 2>/dev/null || true
cp "$SRC/installers/linux/uninstall.sh" "$DEST/uninstall.sh" 2>/dev/null && chmod +x "$DEST/uninstall.sh"

echo "Setting up Python packages (this can take a minute)..."
if ! "$PY" -m venv "$DEST/venv" 2>/dev/null; then
  rm -rf "$DEST/venv"
  if command -v apt-get >/dev/null 2>&1; then
    PYV="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
    echo "Python's 'venv' module is missing (Debian/Ubuntu ship it separately)."
    if ask "Install it now with: sudo apt-get install python3-venv python$PYV-venv ?"; then
      sudo apt-get install -y python3-venv "python$PYV-venv" || sudo apt-get install -y python3-venv
      "$PY" -m venv "$DEST/venv" || fail "Still couldn't create the Python environment."
    else
      fail "Install python3-venv, then run this installer again."
    fi
  else
    fail "Couldn't create a Python environment (python -m venv failed)."
  fi
fi
"$DEST/venv/bin/python" -m pip install --disable-pip-version-check -q -r "$SRC/requirements.txt" \
  || fail "Couldn't download the Python packages. Check your internet connection and try again."

# --- 3. Launcher, menu entry -------------------------------------------------
cat > "$BIN/repforge" <<LAUNCH
#!/bin/bash
# RepForge launcher. With no arguments it starts the app in the background
# (it opens in your browser). With arguments it runs the command line tool,
# e.g.  repforge slice model.stl
export PYTHONPATH="$DEST/app"
PY="$DEST/venv/bin/python"
if [ \$# -gt 0 ]; then exec "\$PY" -m repforge "\$@"; fi
LOG="\$HOME/.repforge/repforge.log"
mkdir -p "\$HOME/.repforge"
[ -f "\$LOG" ] && [ "\$(stat -c %s "\$LOG")" -gt 1000000 ] && mv -f "\$LOG" "\$LOG.old"
nohup "\$PY" -m repforge >> "\$LOG" 2>&1 &
LAUNCH
chmod +x "$BIN/repforge"

mkdir -p "$DATA/applications"
cat > "$DATA/applications/repforge.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=RepForge
GenericName=3D Printer Host
Comment=Slice STL files and print on a MakerBot Replicator over USB
Exec="$BIN/repforge"
Icon=$DEST/icon.png
Terminal=false
Categories=Graphics;3DGraphics;Engineering;
Keywords=3d;printer;slicer;stl;makerbot;replicator;
DESK
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA/applications" >/dev/null 2>&1 || true

# --- 4. USB serial access ----------------------------------------------------
# The printer shows up as /dev/ttyACM0; your user must be in the group that owns it.
GROUP=""
for dev in /dev/ttyACM*; do [ -e "$dev" ] && GROUP="$(stat -c %G "$dev")" && break; done
if [ -z "$GROUP" ]; then
  for g in dialout uucp; do getent group "$g" >/dev/null 2>&1 && GROUP="$g" && break; done
fi
NEED_GROUP=0
if [ -n "$GROUP" ] && [ "$GROUP" != root ] && ! id -nG "$USER" | tr ' ' '\n' | grep -qx "$GROUP"; then NEED_GROUP=1; fi
# ModemManager probes new USB serial devices and can confuse the printer.
RULE=/etc/udev/rules.d/99-repforge-makerbot.rules
NEED_RULE=0
[ -f "$RULE" ] || NEED_RULE=1

if [ $NEED_GROUP = 1 ] || [ $NEED_RULE = 1 ]; then
  echo
  echo "To use the printer's USB port, RepForge needs to:"
  [ $NEED_GROUP = 1 ] && echo "  - add your user to the '$GROUP' group"
  [ $NEED_RULE = 1 ] && echo "  - add a udev rule so ModemManager leaves MakerBot printers alone"
  if ask "Do this now (asks for your password)?"; then
    [ $NEED_GROUP = 1 ] && sudo usermod -aG "$GROUP" "$USER" && \
      echo "  Added. Log out and back in (or restart) before connecting to the printer."
    if [ $NEED_RULE = 1 ]; then
      echo 'ATTRS{idVendor}=="23c1", ENV{ID_MM_DEVICE_IGNORE}="1"' | sudo tee "$RULE" >/dev/null && \
        sudo udevadm control --reload-rules 2>/dev/null; true
    fi
  else
    [ $NEED_GROUP = 1 ] && echo "  Skipped. Later run:  sudo usermod -aG $GROUP \$USER"
  fi
fi

echo
echo "=== Done! RepForge is installed ==="
echo "Open it from your applications menu, or run:  repforge"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "(Add $BIN to your PATH to use the 'repforge' command, or log out and back in.)" ;; esac
echo "It opens in your web browser; use the Quit button there to close it."
echo "To uninstall: bash $DEST/uninstall.sh"
echo
if ask "Start RepForge now?"; then "$BIN/repforge"; fi
