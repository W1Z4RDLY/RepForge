"""Builds the downloadable installer packages into dist/:

  RepForge-<version>-windows.zip    unzip, double-click "Install RepForge.bat"
  RepForge-<version>-macos.zip      unzip, double-click "Install RepForge.command"
  RepForge-<version>-linux.tar.gz   extract, run "bash install.sh"

Each package holds the program, the README, the icon and that system's installer.
The installers download Python packages when they run, so the packages are small
and work on any processor type.

    python installers/build_packages.py
"""
import io
import os
import re
import tarfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")


def version():
    with open(os.path.join(ROOT, "repforge", "__init__.py")) as f:
        return re.search(r'__version__ = "(.*)"', f.read()).group(1)


def program_files():
    """(archive path, source path, executable) for the files every package needs."""
    out = []
    for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, "repforge")):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            if name.endswith((".pyc", ".DS_Store")) or name == ".DS_Store":
                continue
            src = os.path.join(dirpath, name)
            out.append((os.path.relpath(src, ROOT), src, False))
    for name in ("requirements.txt", "README.md", "LICENSE"):
        out.append((name, os.path.join(ROOT, name), False))
    return out


def inst(*parts):
    return os.path.join(ROOT, "installers", *parts)


PACKAGES = {
    "windows": [
        ("Install RepForge.bat", inst("windows", "Install RepForge.bat"), False),
        ("installers/windows/install.ps1", inst("windows", "install.ps1"), False),
        ("installers/windows/uninstall.ps1", inst("windows", "uninstall.ps1"), False),
        ("installers/assets/icon.ico", inst("assets", "icon.ico"), False),
    ],
    "macos": [
        ("Install RepForge.command", inst("macos", "Install RepForge.command"), True),
        ("Uninstall RepForge.command", inst("macos", "Uninstall RepForge.command"), True),
        ("installers/assets/icon.icns", inst("assets", "icon.icns"), False),
    ],
    "linux": [
        ("install.sh", inst("linux", "install.sh"), True),
        ("installers/linux/uninstall.sh", inst("linux", "uninstall.sh"), True),
        ("installers/assets/icon.png", inst("assets", "icon.png"), False),
    ],
}


def build_zip(path, top, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for arc, src, exe in files:
            info = zipfile.ZipInfo("%s/%s" % (top, arc), date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = ((0o100755 if exe else 0o100644) << 16)
            info.create_system = 3          # unix, so the permissions above are honoured
            with open(src, "rb") as f:
                z.writestr(info, f.read())


def build_tar(path, top, files):
    with tarfile.open(path, "w:gz") as t:
        for arc, src, exe in files:
            with open(src, "rb") as f:
                data = f.read()
            info = tarfile.TarInfo("%s/%s" % (top, arc))
            info.size, info.mode, info.mtime = len(data), (0o755 if exe else 0o644), 1767225600
            t.addfile(info, io.BytesIO(data))


def main():
    v = version()
    os.makedirs(DIST, exist_ok=True)
    common = program_files()
    for system, extra in PACKAGES.items():
        top = "RepForge-%s-%s" % (v, system)
        files = extra + common
        if system == "linux":
            out = os.path.join(DIST, top + ".tar.gz")
            build_tar(out, top, files)
        else:
            out = os.path.join(DIST, top + ".zip")
            build_zip(out, top, files)
        print("%-40s %6.0f KB" % (os.path.relpath(out, ROOT), os.path.getsize(out) / 1024))


if __name__ == "__main__":
    main()
