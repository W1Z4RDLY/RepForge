# RepForge

Your own host software for the MakerBot **Replicator** family, replacing ReplicatorG.
Open an `.stl`, slice it, and print over the USB cable. No ReplicatorG, Java or Skeinforge needed.

Supported printers: The Replicator (Single and Dual), Replicator 2, and Replicator 2X. These run MakerBot Mightyboard firmware or Sailfish.

## Install

Installers for Windows, macOS and Linux are in [`installers/`](installers/). Each one installs RepForge with its own private copy of the Python packages it needs, and adds it to your apps menu with an icon. Installing needs an internet connection; printing doesn't.

| System | How to install | Where it ends up |
|---|---|---|
| **Windows 10/11** | Double-click **`Install RepForge.bat`**. If Python isn't installed, it offers to install it for you. | Start menu and desktop shortcut. Uninstall from *Settings → Apps*. |
| **macOS** | Double-click **`Install RepForge.command`**. The first time, macOS may block it: right-click it, choose **Open**, then **Open** again. Needs Python 3.9 or newer from [python.org](https://www.python.org/downloads/macos/) or Homebrew. | **RepForge.app** in Applications (Launchpad, Spotlight). It shows in the Dock while running; quit it there or with the page's Quit button. |
| **Linux** | In a terminal: **`bash install.sh`** | Your applications menu, plus a `repforge` command. It offers to give your user access to the USB port (log out and back in afterwards). |

RepForge opens in your web browser. It runs without a Terminal window, so use the **Quit** button at the top right to close it. Opening RepForge while it's already running just brings its browser tab back. Your settings are kept in `~/.repforge` (on Windows, `C:\Users\<you>\.repforge`) and survive reinstalling and upgrading. If something goes wrong, the log is `repforge.log` in that folder.

**To upgrade**, run the new version's installer. **To uninstall**: on Windows use *Settings → Apps*; on macOS run `Uninstall RepForge.command` (it removes the app and `~/Library/Application Support/RepForge`); on Linux run `bash ~/.local/share/repforge/uninstall.sh`.

### Making installer downloads for other computers

```bash
.venv/bin/python installers/build_packages.py
```

This writes three small packages to `dist/`: `RepForge-<version>-windows.zip`, `-macos.zip` and `-linux.tar.gz`. Copy one to the other computer, unzip it **completely** (on Windows: right-click → *Extract All*), and run the installer inside. `installers/make_icons.py` redraws the app icon.

### Running from this folder (no install)

Double-click **`RepForge.command`** in Finder, or from a terminal:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # once
.venv/bin/python -m repforge
```

The app runs only on your computer. The browser is just its window.

## Print something

1. **Close ReplicatorG** if it's open, because only one program can use the USB port at a time.
2. Plug in the USB cable and turn the printer on.
3. Choose your **Printer** model and the **Port** at the top, then click **Connect**. The port looks like `/dev/cu.usbmodem…` on a Mac, `COM3` (or another number) on Windows, and `/dev/ttyACM0` on Linux. The firmware version appears when the connection works.
4. **Open file…** (or drag a file onto the 3D view) and pick an `.stl`. You can scale it, rotate it, or move it on the plate.
5. On **Print settings**, pick a material (PLA, ABS or PETG) and a quality.
6. Click **Slice**. The view switches to **Toolpaths**. Use the layer slider or the ↑/↓ keys to look through the layers.
7. Click **Print**. You can **Pause**, **Resume** or **Cancel**. **STOP** in the top bar stops all motion and turns off the heaters right away.

The **Printer** tab has live temperatures, jog buttons, home, extrude and retract, heater controls, and a G-code console.

### Other ways to print

- **G-code from other slicers** (Cura, PrusaSlicer and others): open the `.gcode` file and click Print. RepForge translates it for the Replicator. Use RepRap or Marlin flavour, with the build plate origin at the **centre** of the bed.
- **SD card**: **Save .x3g** writes a file you can print from the Replicator's SD card slot, with no computer attached.
- **Command line**:
  ```bash
  .venv/bin/python -m repforge ports
  .venv/bin/python -m repforge slice part.stl --infill 25 --temp 230 --support
  .venv/bin/python -m repforge x3g part.stl          # for the SD card
  .venv/bin/python -m repforge print part.stl --port /dev/cu.usbmodem1411
  ```

### Try it without the printer

Pick **simulator** in the port list. It's a fake printer that answers just like the real one, so you can check the whole workflow first.

## Tips for the Replicator

- **Heated platform:** Use about 110 °C for ABS, or 60 °C for PLA on blue tape.
- **First layer too high or too low?** On the **Printer** tab, click **Go to paper height** and slide a sheet of paper under the nozzle. Use **Closer** or **Further** until the paper drags slightly, then slice again. If the nozzle can't get close enough even at the closest setting, level the build plate with the knobs under it. You can also use the printer's *Utilities → Level Build Plate* menu.
- **No filament comes out?** Heat the extruder and click **Extrude 10 mm** on the Printer tab. If the filament gets pulled up instead, change **Reverse extruder direction**.
- **What the log tells you:** When it connects, the log shows the home offsets stored in your printer. Older firmware can't "recall home offsets" (M132). RepForge then sets that position itself from those stored values, and the log says so.
- **Motion commands:** Leave this on **Classic**, which works on every firmware version. **Accelerated x3g** is for Sailfish or MakerBot firmware 7.x.
- **Homing** uses the same sequence as ReplicatorG. It homes X and Y to their maximum and Z to its minimum, then loads the home offsets stored in the printer.

## What the slicer does

It prints perimeters (walls), rectilinear infill, solid top and bottom skins, a skirt, a brim, and a prime line. It also handles retraction, slows down short layers so they can cool, and controls the part fan. It repairs common mesh problems, such as duplicate faces and internal walls.

### Support material

Tick **Supports** next to the Slice button, then slice again. Support is printed under any overhang steeper than the overhang angle (55° from vertical by default). Support columns go straight down to the bed. They also stand on lower parts of the model unless you turn on **Support only from the build plate**.

The support is built to snap off cleanly:

- It's made of sparse straight lines, 15% by default.
- It stays **0.7 mm** away from the model's sides.
- One empty layer separates it from the part, both above and below.
- The **2 layers** just under the part are dense interface lines, so the part's underside prints smoothly.

All of these settings are in the **Support** section of Print settings. If you slice without supports and the model has big overhangs, RepForge warns you. In the Toolpaths view, support shows in grey.

## Project layout

| File | What it does |
|---|---|
| `repforge/s3g.py` | The Replicator's binary USB protocol (packets, CRC, commands) |
| `repforge/gcode.py` | Translates G-code into s3g/x3g commands |
| `repforge/printer.py` | Serial connection, temperature polling, print streaming, pause and cancel |
| `repforge/slicer.py` | Slices an STL into G-code |
| `repforge/stl.py` | Loads STL files (binary and ASCII), plus scale and rotate |
| `repforge/machines.py` | Printer profiles, using values from ReplicatorG 0040 |
| `repforge/simulator.py` | The fake printer used for testing |
| `repforge/server.py`, `repforge/web/` | The app window (a local web UI with a WebGL 3D view) |

Run the tests with `.venv/bin/python -m unittest discover tests`.

Settings are saved in `~/.repforge/settings.json`.

## Credits

RepForge is written from scratch; it doesn't contain code from ReplicatorG or MakerBot. The Replicator machine settings (steps per mm, speeds, build volume) and the homing sequence match the ones ReplicatorG 0040 uses, so prints behave the same way they did with ReplicatorG. The s3g protocol is implemented for compatibility with the printers' firmware.

## License

MIT. See [LICENSE](LICENSE).

MakerBot and Replicator are trademarks of MakerBot Industries, LLC. RepForge is an independent project and is not affiliated with or endorsed by MakerBot. The names are used only to say which printers it works with.
