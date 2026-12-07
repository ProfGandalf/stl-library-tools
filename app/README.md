# STL Library Tools — app

Desktop version of the two scripts in `Scripts - version 1`: rendering preview sheets
(Blender) and packing subfolders into ZIP archives. Works on Windows and Linux.

## Running it

### Easiest: one file, no Python

In the repository open **Releases → “STL Tools (latest version)”** and download:
- **Windows:** `STL-Tools.exe`, then double-click it.
- **Linux:** `STL-Tools-linux.tar.gz`, extract it and double-click `STL-Tools` in the
  extracted folder. The archive keeps the run permission. On start the app adds itself to
  the applications menu with its icon (`~/.local/share/applications/stl-tools.desktop`).

The file is built automatically (GitHub Actions, `.github/workflows/build-app.yml`) after
every change in `app/` on `main`, with the Blender script bundled inside. On first launch
Windows may show a SmartScreen warning because the file is not signed. In that case click
“More info → Run anyway”.

### From the source files (needs Python)

- **Windows:** double-click `STL Tools.bat`.
  Needs Python 3 from [python.org](https://www.python.org/downloads/) (tkinter is included).
- **Linux:** `./stl_tools.sh`.
  Needs `python3-tk` (Ubuntu/Debian: `sudo apt install python3-tk`).

The app can live anywhere. It does not need to be copied into the models folder.

## How to use

1. **Models folder**: the parent folder in which every subfolder is one set
   (same as with the old `.bat` files).
2. **Blender** is detected automatically. If it is not found, select the file by hand.
3. Tick the subfolders to process. Quick buttons:
   *All*, *None*, *Without PNG* (only those without a sheet), *Without ZIP*.
   `Stare`, `Robocze` and `Do sprawdzenia` are unticked by default.

   Folder name prefixes:
   - **`_` = work-in-progress group** (e.g. `_Vehicles`). Shown as a collapsible row;
     the group itself is never rendered or zipped, but the sets inside it can be ticked.
     Clicking the group ticks / unticks all its sets (☑ all, ▣ some, ☐ none). Sets
     inside groups start unticked. A `_` folder inside a group is a sub-group.
     The sheet and the ZIP of a set inside a group go next to it, e.g.
     `_Vehicles/Rhino_A.png` and `_Vehicles/Rhino.zip`.
   - **`__` = hidden completely**, at any depth.

   Inside a set folder (e.g. `Dreadnought/Arms`) every subfolder is part of that set,
   whatever its name.

   **Export list…** saves the ticked folders to a `.txt` file, one per line. Sets inside a
   `_` group are listed under a header line with the group's name, a blank line between
   groups; sets outside any group come as a block without a header:

   ```
   _Vehicles:
   Predator
   Rhino

   _Vehicles/_Forgeworld:
   Spartan

   Dreadnought
   ```

   It only writes the file, nothing is rendered or zipped.
4. Choose what to do: render, ZIP or both. The render has two modes:
   - **full sheets**: `name_A.png` + `name_B.png` (resolution and A/B apply here), with
     an **engine** choice:
     - *Workbench (fast)*, the default: the viewport look of the quick preview (studio
       light, edges and recesses outlined, no shadows) at full resolution; crisp and
       seconds per sheet;
     - *Cycles (realistic)*: real light, ambient occlusion and shadows; slow (samples apply).

     **Resolution** (default 4000 px) has an **auto** option: per set, after laying out
     the sheet, it picks 4000, 6000 or 8000 px, the lowest at which the small parts (the
     smallest 10% of the set) come out at least 150 px across. A set with one huge part and
     many tiny bits therefore gets more pixels than its part count alone would suggest.
     The chosen size is shown in the Log tab.

   **Save as** sets the file type of everything saved (sheets and both previews):
   - *webp* (default): lossless like png and ~40% smaller;
   - *png*: lossless;
   - *jpg*: the smallest (~5x smaller than png), slightly softens fine edges.

   Measured with Workbench at 4000 px, one sheet: png ~3.8 MB, webp ~2.5 MB, jpg ~0.6 MB
   (twice that per set with A + B). Existing sheets in any of these formats count for
   "overwrite existing images" and the *Sheet* / *Preview* columns.
   - **quick preview**, to recognise a set at a glance:
     - `name_preview_A.png`: the same layout, rendered with Blender's fast Workbench
       engine at 1500 px, one side (seconds instead of minutes);
     - `name_preview_B.png`: the largest picture found in the set folder, usually the
       vendor's promo render, converted to PNG if needed. No picture, no `_preview_B`.

   The *Preview* column shows which sets already have `name_preview_A.png`.
   Both "overwrite" options are ticked by default: Both "overwrite" options are ticked by default:
   - **overwrite existing PNGs** off: a folder that already has its sheet(s)
     (`name_A.png` + `name_B.png`, or `name.png` for one side) is not sent to Blender
     at all, so there is no import and no render. It is still zipped.
   - **overwrite existing ZIPs** on: the new archive is written next to the old one and
     replaces it only once it is complete. Off: folders that already have a ZIP are skipped.

   Folders go one by one: Blender renders
   folder 1, and when it is done, folder 1 is zipped while Blender already renders
   folder 2, and so on. Folders without models are zipped right away. **Empty folders**
   (no files at all, also when they only hold empty subfolders) are neither rendered nor
   zipped: both status columns show *— empty folder*, Blender is not started for them and
   no archive is written. A folder with files but no models shows *— no models* for the
   render and is still zipped.
5. **Start.** The top bar shows overall progress and the estimated time left. Below it
   are two bars side by side: Blender (import, side A, side B) and ZIP (megabytes).
   **Pause** freezes everything in place: Blender is suspended mid-render (it keeps its
   memory, also on the GPU) and zipping waits; **Resume** continues exactly where it
   stopped. Paused time is not counted in the elapsed / remaining time.
   **Stop** stops the work, and an unfinished ZIP is deleted.

Full Blender output is in the **Log** tab.

**Size (MB)** shows the total size of all files in a set folder (roughly what goes into its
ZIP); a group row shows the sum of its sets. Very large sets (several GB of STL) need a lot
of memory in Blender - a 5.3 GB set is about 100 million triangles.

**Triangles** shows how many triangles a set has - what Blender really has to load.
Binary STL files keep the exact count in their first bytes, so only those few bytes are
read; PLY, OBJ and small ASCII STL files are counted exactly too. Big ASCII STL, FBX, GLB
and GLTF files are estimated from their size, shown with `~` (e.g. `~1.2 M`).

**Memory warning:** from the triangle count the app works out roughly how much memory
Blender needs for a set (Workbench about 104 bytes of RAM + 53 bytes of VRAM per triangle,
Cycles about 95 + 126). A set that would need more than 80% of this PC's RAM, or of the
graphics card's memory (read with `nvidia-smi`, NVIDIA only), gets a ⚠ in the Triangles
column, and Start asks before rendering it. These numbers are only a guide - a set can
still crash Blender without a warning.

**Time estimate:** before Start the Progress line shows the ticked sets, their size, their
triangles and how long the run should take, e.g. *Ready · 14 sets · 23 GB · 312 M
triangles · estimated about 1 h 50 min*. Each set is counted as a fixed part (start-up,
rendering the sheets - depends on engine, resolution, samples, A + B) plus a part that grows
with its size (import: triangles; ZIP: MB). Rendering and zipping run side by side, and
the estimate takes that into account. Sets that keep their images or ZIPs, and empty
folders, count as no time.

The app times every set it renders and zips and keeps the last 400 timings in
`timings.json` next to `config.json`. From them it fits the numbers to this PC, separately
for every engine / resolution / A+B / samples combination. Until it has timings of its own
(the first run, or a combination never used before) it uses rough defaults and says
*(rough - learns from your runs)*. During a run the remaining time is corrected by how
the finished sets compared with the prediction, and the Log shows the estimate made at
the start next to the real time at the end. With *auto* resolution the estimate learns
from earlier *auto* runs (until then it counts as 4000 px).

**Sorting the list:** click the *Folder*, *Models*, *Size (MB)* or *Triangles* header to sort by it, click
again to reverse (▲ / ▼). Sets are sorted inside their groups; a group sorts by the totals
of its sets. This only changes the view (and the order of *Export list…*); the processing
order comes from **Order**.

**Order** sets the sequence in which the ticked sets are rendered and zipped:
*alphabetical* (default, the order of the list), *smallest first* or *largest first* (by the
Size column; sets inside `_` groups are sorted together with all others). *Smallest first*
gets most sets done early and leaves the heavy ones that might crash Blender for the end;
*largest first* shows right away whether the big sets work.

**Row colours:** green = done, orange = being worked on, yellow = waiting in the queue,
red = error. A `_` group row takes the colour of its sets (red if any of them had an error,
orange while one is worked on, yellow while some still wait, green when all are done), so a
problem is visible even with the group collapsed.

**If Blender crashes** (e.g. runs out of memory on a big set), the app starts a fresh
Blender by itself and continues with the set it crashed on and the rest. A set that crashes
Blender a second time is marked *✖ crashed Blender twice* and skipped (it is still zipped),
so one bad set cannot stop the whole run. The Log shows the exit code with a hint, e.g.
`0xC0000005 (access violation - often out of memory or a GPU driver problem)`.

**Settings.** Every factory default is marked *(default)* in the window. To keep your own
choice of options for the next start, press **Save as my settings**; **Restore defaults**
switches back to the factory defaults (press *Save* afterwards to make that permanent too).
Changes that are not saved are forgotten when the app closes. A small label next to the
buttons shows *using: defaults*, *using: my saved settings* or *changed - not saved*.
The folder and Blender paths are always remembered. Everything is stored in
`%APPDATA%\stl-library-tools\config.json` / `~/.config/stl-library-tools/config.json`.

## Files

| file | role |
|---|---|
| `stl_tools.py` | the app (tkinter, standard library only) |
| `render_grid.py` | Blender script: same as version 1, plus arguments and `@@` progress lines |
| `STL Tools.bat` / `stl_tools.sh` | launchers |
| `icon/` | app icon (`icon.png`, `icon.ico`) and `make_icon.py`, which draws it (needs Pillow) |

All render settings other than resolution, quality and A/B (orientation, `ROTATIONS`,
colours, etc.) are still at the top of `render_grid.py`.
