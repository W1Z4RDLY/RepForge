#!/bin/bash
# RepForge installer for macOS. Double-click this file in Finder.
# (First time: right-click it and choose Open, then Open again.)
#
# Builds RepForge.app in /Applications (or ~/Applications) with its own
# private Python environment inside. Your settings in ~/.repforge are kept.

set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
fail() { echo; echo "ERROR: $*"; echo; read -r -p "Press Return to close." _; exit 1; }

# The installer works from the project folder or from a release download.
SRC=""
for d in "$HERE" "$HERE/.." "$HERE/../.."; do
  if [ -f "$d/repforge/__init__.py" ]; then SRC="$(cd "$d" && pwd)"; break; fi
done
[ -n "$SRC" ] || fail "Can't find the RepForge program files next to this installer."
ICON="$SRC/installers/assets/icon.icns"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$SRC/repforge/__init__.py")"

echo "=== Installing RepForge $VERSION ==="
echo

# --- 1. Python 3.9 or newer -------------------------------------------------
PY=""
CANDIDATES=(/opt/homebrew/bin/python3 /usr/local/bin/python3
            /Library/Frameworks/Python.framework/Versions/Current/bin/python3
            "$(command -v python3 2>/dev/null || true)")
# Apple's /usr/bin/python3 is only real once the Command Line Tools are installed.
xcode-select -p >/dev/null 2>&1 && CANDIDATES+=(/usr/bin/python3)
for p in "${CANDIDATES[@]}"; do
  [ -n "$p" ] && [ -x "$p" ] || continue
  if "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then PY="$p"; break; fi
done
if [ -z "$PY" ]; then
  echo "RepForge needs Python 3 (version 3.9 or newer), which isn't installed."
  echo "Opening the Python download page: install it, then run this installer again."
  open "https://www.python.org/downloads/macos/"
  fail "Python 3 not found."
fi
echo "Using Python: $PY ($("$PY" -c 'import platform; print(platform.python_version())'))"

# --- 2. Don't replace the app while it is running ----------------------------
if curl -s -m 2 http://127.0.0.1:8765/api/ping 2>/dev/null | grep -q repforge; then
  fail "RepForge is running. Quit it (Dock icon, or the Quit button in the page), then run this installer again."
fi

# --- 3. Program files and Python environment ---------------------------------
# These live outside the app bundle (macOS won't sign a bundle holding a Python
# environment); the app itself is a small launcher.
SUPPORT="$HOME/Library/Application Support/RepForge"
mkdir -p "$SUPPORT" || fail "Can't create $SUPPORT"
# Keep the previous version until the new one is ready (a venv can't be moved, so build in place).
rm -rf "$SUPPORT/app.old" "$SUPPORT/venv.old"
[ -d "$SUPPORT/app" ] && mv "$SUPPORT/app" "$SUPPORT/app.old"
[ -d "$SUPPORT/venv" ] && mv "$SUPPORT/venv" "$SUPPORT/venv.old"
restore() {
  rm -rf "$SUPPORT/app" "$SUPPORT/venv"
  [ -d "$SUPPORT/app.old" ] && mv "$SUPPORT/app.old" "$SUPPORT/app"
  [ -d "$SUPPORT/venv.old" ] && mv "$SUPPORT/venv.old" "$SUPPORT/venv"
  fail "$1"
}
mkdir -p "$SUPPORT/app"
echo "Copying program files..."
cp -R "$SRC/repforge" "$SRC/requirements.txt" "$SUPPORT/app/"
find "$SUPPORT/app" -name __pycache__ -type d -prune -exec rm -rf {} +

echo "Setting up Python packages (this can take a minute)..."
"$PY" -m venv "$SUPPORT/venv" || restore "Couldn't create the Python environment."
"$SUPPORT/venv/bin/python3" -m pip install --disable-pip-version-check -q -r "$SRC/requirements.txt" \
  || restore "Couldn't download the Python packages. Check your internet connection and try again."
rm -rf "$SUPPORT/app.old" "$SUPPORT/venv.old"

# --- 4. The app: a stay-open AppleScript applet --------------------------------
# It starts the server, shows RepForge in the Dock while it runs, reopens the
# browser page when clicked, and stops the server when quit.
if [ -n "${REPFORGE_DEST_DIR:-}" ]; then DEST_DIR="$REPFORGE_DEST_DIR"; mkdir -p "$DEST_DIR"   # for testing
elif [ -w /Applications ]; then DEST_DIR=/Applications;
else DEST_DIR="$HOME/Applications"; mkdir -p "$DEST_DIR"; fi
APP="$DEST_DIR/RepForge.app"
STAGE="$(mktemp -d)/RepForge.app"
asq() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }   # AppleScript string escape
SCRIPT="$(mktemp -t repforge).applescript"
cat > "$SCRIPT" <<APPLESCRIPT
property appDir : "$(asq "$SUPPORT/app")"
property pythonExe : "$(asq "$SUPPORT/venv/bin/python3")"
property pageURL : "http://127.0.0.1:8765/"
property startedAt : missing value

on serverUp()
	try
		return (do shell script "curl -s -m 1 " & pageURL & "api/ping") contains "repforge"
	on error
		return false
	end try
end serverUp

on startServer()
	set startedAt to current date
	set cmd to "mkdir -p ~/.repforge; L=~/.repforge/repforge.log; "
	set cmd to cmd & "[ -f \$L ] && [ \$(stat -f %z \$L) -gt 1000000 ] && mv -f \$L \$L.old; "
	set cmd to cmd & "cd ~ && PYTHONPATH=" & quoted form of appDir & " " & quoted form of pythonExe
	set cmd to cmd & " -m repforge >> ~/.repforge/repforge.log 2>&1 < /dev/null &"
	do shell script cmd
end startServer

on run
	if serverUp() then
		set startedAt to current date
		open location pageURL
	else
		startServer()
	end if
end run

on reopen
	if serverUp() then
		open location pageURL
	else
		startServer()
	end if
end reopen

on idle
	-- The Quit button in the page stops the server; then close this app too.
	if startedAt is not missing value and ((current date) - startedAt) > 20 then
		if not serverUp() then
			set startedAt to missing value
			quit
		end if
	end if
	return 3
end idle

on quit
	try
		do shell script "curl -s -m 3 -X POST -H 'Content-Type: application/json' -d '{}' " & pageURL & "api/quit"
	end try
	continue quit
end quit
APPLESCRIPT
OSA_ERR="$(osacompile -s -o "$STAGE" "$SCRIPT" 2>&1)" || fail "Couldn't build RepForge.app: $OSA_ERR"
rm -f "$SCRIPT"
PB=/usr/libexec/PlistBuddy
INFO="$STAGE/Contents/Info.plist"
$PB -c "Set :CFBundleName RepForge" "$INFO"
$PB -c "Add :CFBundleDisplayName string RepForge" "$INFO" 2>/dev/null || $PB -c "Set :CFBundleDisplayName RepForge" "$INFO"
$PB -c "Set :CFBundleIdentifier local.repforge.app" "$INFO" 2>/dev/null || $PB -c "Add :CFBundleIdentifier string local.repforge.app" "$INFO"
$PB -c "Add :CFBundleShortVersionString string $VERSION" "$INFO" 2>/dev/null || $PB -c "Set :CFBundleShortVersionString $VERSION" "$INFO"
$PB -c "Add :CFBundleVersion string $VERSION" "$INFO" 2>/dev/null || $PB -c "Set :CFBundleVersion $VERSION" "$INFO"
if [ -f "$ICON" ]; then
  cp "$ICON" "$STAGE/Contents/Resources/applet.icns"
  rm -f "$STAGE/Contents/Resources/Assets.car"
  $PB -c "Delete :CFBundleIconName" "$INFO" 2>/dev/null
  $PB -c "Set :CFBundleIconFile applet" "$INFO" 2>/dev/null || $PB -c "Add :CFBundleIconFile string applet" "$INFO"
fi
codesign --force --sign - "$STAGE" >/dev/null 2>&1 || true

# Swap the new app into place.
rm -rf "$APP" && mv "$STAGE" "$APP" || fail "Couldn't move RepForge.app into $DEST_DIR"
rmdir "$(dirname "$STAGE")" 2>/dev/null
xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true
LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
[ -x "$LSREG" ] && "$LSREG" -f "$APP" >/dev/null 2>&1 || true

echo
echo "=== Done! RepForge is installed in $DEST_DIR ==="
echo "Open it from Launchpad, Spotlight or the Applications folder."
echo "It opens in your web browser and shows in the Dock while running."
echo "Quit it from the Dock or with the Quit button in the page."
echo
read -r -p "Start RepForge now? [Y/n] " ans
case "$ans" in [nN]*) ;; *) open "$APP" ;; esac
