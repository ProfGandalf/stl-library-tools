# Project context

Batch tools for a 3D model library (Warhammer miniatures, STL files from vendors).
Two versions:

- **`app/`**: the current desktop app (tkinter, Windows + Linux). Folder selection,
  pipeline: Blender renders folder N while a separate thread zips folder N-1.
  Progress bars. Described in `app/README.md`.
  - `app/stl_tools.py`: GUI. Standard library only, no dependencies.
  - `app/render_grid.py`: Blender script the app runs as
    `blender --background --python render_grid.py -- --folder X --only name ...`.
    Render logic is identical to version 1. The only additions are the arguments after
    `--` (`--only` takes a path relative to `--folder` with "/", e.g. `_Vehicles/Rhino`,
    and the sheet is saved next to that folder) and the `@@ ...` progress lines (TOTAL / FOLDER / IMPORT / RENDER / DONE), which
    the GUI parses together with Cycles `Sample X/Y` lines. **Changing the `@@` format
    requires a matching change in `stl_tools.py`.** The GUI also marks log lines
    containing `ERROR` / `Error` / `!!!` as errors.
- **Quick preview mode** (`--preview`, radio "quick preview" in the app): Workbench render
  of the same layout at `PREVIEW_RES` 1500 px, one side -> `name_preview_A.png`
  (`setup_workbench()` only overrides settings after the Cycles setup; full sheets untouched),
  plus the largest image in the set folder saved in the chosen format -> `name_preview_B`
  (`find_vendor_image()`, `save_as()`), reported with `@@ IMAGE ok|none|fail <rel>`.
- **Full sheets engine** (`ENGINE` / `--engine cycles|workbench`, "engine" combobox in the app):
  `"workbench"` runs the same `setup_workbench()` at `RES_X` with both sides A/B. Added after
  the user compared a Cycles sheet with a quick preview and found the Workbench one more
  readable (no shadows over neighbours, cavity edges). **Workbench is the default** (user's
  choice), in the app and in `render_grid.py`; Cycles is the second option.
- **Auto resolution** (`--res auto`, "auto" in the resolution list; 4000 stays the default):
  `auto_resolution()` runs after the layout and camera are set and picks the lowest of
  `AUTO_RES_STEPS` (4000/6000/8000) at which the 10th-percentile part (longer side) is at
  least `AUTO_RES_MIN_PART_PX` (150) px across; per set, both engines; not for the preview.
- **Image format** (`IMAGE_FORMAT` / `--format webp|png|jpg`, "save as" in the app; **webp is
  the default** - user's choice, lossless and ~40% smaller than png): applies to the sheets and both previews (`image_ext()`, `set_image_format()`,
  `save_as()`; vendor pictures already in the right type are copied as is). WebP is saved
  with quality 100 = lossless (verified pixel-identical to the PNG), JPG at `JPG_QUALITY` 92.
  With png the render settings are untouched. The GUI accepts a sheet in any of the formats
  as existing (`SHEET_EXTS`) and checks the fresh file in the chosen one.
- **Workbench file size:** `setup_workbench()` sets `dither_intensity = 0` and PNG
  `compression = 90`. Blender's default dithering noise made Workbench PNGs ~4x bigger
  (4000 px: 13.9 -> 3.8 MB; 8000 px: 52.6 -> 11.9 MB), pixels differ by at most 1 level.
  Cycles keeps its dithering (its gradients are where banding could show).
- **Auto resolution with Cycles:** the override of the resolution must come after
  `resolution_y = RES_Y`, otherwise the height falls back to 4000 (was a bug, fixed).
- **Settings in the app:** factory defaults live in `DEFAULTS` (stl_tools.py) and are the
  only ones marked "(default)" in the UI (combobox labels via `Choice`, checkbox / radio
  texts). Options are kept for the next start only via "Save as my settings"
  (`cfg["settings"]`); "Restore defaults" applies `DEFAULTS` without saving. Unsaved changes
  are not kept. Paths (folder, Blender) are still remembered automatically. Old top-level
  option keys from earlier versions are ignored and removed. When adding an option: add it
  to `DEFAULTS`, `_current_settings()`, `_apply_settings()` and the trace list.
- **Skipped sets are always explained:** with `--only`, a set the script does not start
  prints a reason and `@@ SKIP missing|nomodels|error <rel>`; the app shows "✖ folder not
  found" / "✖ no model files" / "✖ could not read folder" and still zips the set. Only a set
  with no line at all is "✖ not rendered".
- **Empty folders are neither rendered nor zipped:** `has_files()` = any file at any
  depth (only empty subfolders = empty). `start()` re-checks it for the ticked sets (the
  scan may be stale) and keeps empty ones out of the render list -> render status
  "— empty folder" (files but no models: "— no models"). `_zip_worker` checks it again
  before packing -> "— empty folder" (no row colour), a log line, its own count in the
  summary ("N empty (not zipped)"). An old ZIP next to an empty folder is left alone.
- **Export list…** (button next to "Without ZIP"): writes the ticked sets to a chosen `.txt`
  (default `selected_folders.txt` in the models folder), grouped as the user asked: a
  "_Vehicles:" header (sub-groups with their full path, "_Vehicles/_Forgeworld:"), then the
  set names one per line, a blank line between blocks; each group once, in list order;
  sets outside groups as a block without a header.
- **Auto-retry when Blender dies:** `_run_render` loops: `_read_blender` reads one Blender run
  and returns (finished sets, set it died on, exit code); a fresh Blender is started with
  `--only` for the set it died on + the rest. Second crash on the same set -> "✖ crashed
  Blender twice", skipped, still zipped. Two runs in a row without any progress (dies at
  start) -> give up, rest "✖ not rendered". Stop / cancel never triggers a retry.
  `describe_exit()` turns exit codes into hints (Windows 0xC0000005 etc., Linux signals).
  Seen in a real run: Blender died on a 106-model set and all later sets were lost.
- **Size (MB) column** (between Models and Sheet): `scan_tree()` sums the size of all files
  in a set folder (`"size"`), `fmt_mb()` formats it ("5 300", "<1"); group rows show the sum.
  The user's crashing set was 5.3 GB of STL (~100 M triangles) - memory, not a bug.
- **Triangles column** (between Size and Sheet): `count_triangles()` per model file in
  `scan_tree()` -> `"tris"` / `"tris_exact"`; binary STL = 84-byte header (exact when the
  size is `84 + 50 n`, even if it starts with "solid"), ASCII STL / OBJ counted
  (`endfacet` / `f ` lines; > 16 MB: scaled from the first 1 MB), PLY from the header,
  FBX / GLB / GLTF ~30 B per triangle; cached by (path, size, mtime). `fmt_tris()`: "106 M",
  "~1.2 M" when estimated. Sortable header.
- **Memory warning:** `MEM_PER_TRI` (bytes RAM, VRAM per triangle: Workbench 104 / 53,
  Cycles 95 / 126 - from the earlier test, a guide only); `total_ram()`, `total_vram()`
  (nvidia-smi, in a background thread). Over `MEM_WARN` 80% -> "⚠" in the Triangles column
  and an askyesno in `start()`.
- **Time estimate:** `_plan()` (shared with `start()`) says what Start would do;
  `_estimate()` predicts seconds per set with `TimeModel` (render = import(M tris) +
  render(key, M tris), key = `render_key()` engine/res/sides[/samples] or "preview"; ZIP =
  f(MB); `fit()` = line through the timings when they spread, else the defaults scaled to
  them) and `simulate()` plays the render -> ZIP pipeline. Shown on the Progress line before
  Start (`_show_estimate()`, debounced, on ticks / options). Timings: the worker emits
  `("timing", "s"|"r"|"z", ...)` and `("est", "rs"|"rd"|"zs"|"zd", ...)`; `_record()` saves
  them to `timings.json` (last `HISTORY_MAX` 400) - "auto" runs are stored under the picked
  resolution and the requested "auto" key (`AUTO_RES_RE`). During the run `_remaining()` =
  the not-done sets times a correction factor (actual / predicted so far, with a prior),
  `time_left()` for the current ones. Progress-bar weights = predicted seconds. Log prints
  "Estimated at the start: X, took: Y".
- **Order** (`DEFAULTS["order"]`: "name" / "smallest" / "largest", combobox on the "save as"
  row): `start()` sorts the ticked rel paths by `rows[n]["size"]` (stable, so ties stay in
  list order); render and ZIP follow the same order. Saved with the other settings.
- **Clickable headers** (Folder / Models / Size / Triangles): `sort_by()` toggles (column, descending),
  `_apply_sort()` reorders the children of every parent with `tree.move` (groups by the
  totals of their sets, name as tie-break) and shows ▲/▼; kept across Refresh. View only:
  `start()` still uses `self.rows` + the "order" dropdown; Export list uses `_visible_order()`.
- **Row colours** (user's choice): `ok` green = done, `busy` orange (`C_BUSY`) = being worked
  on, `queued` yellow (`C_QUEUED`) = waiting (also: rendered, ZIP still queued), `err` red,
  from both status columns in `set_status()` (priority err > busy > queued > ok).
  `_colour_groups()` colours the `_` group rows above a set with one tag each
  (`group_ok/busy/queued/err`, same priority).
- **Pause:** `suspend_process()` freezes Blender (SIGSTOP/SIGCONT, Windows
  NtSuspendProcess/NtResumeProcess); the ZIP thread waits on the `self.running` event
  between 1 MB chunks. Stop while paused must thaw the process first, otherwise it never
  handles the terminate. Elapsed / ETA use `_active_time()` (paused time excluded).
- **Blender must never outlive a run:** `_run_render` ends it in a `finally`
  (`end_process`: thaw, terminate, kill after 5 s). Stop kills after 5 s if the polite
  terminate is ignored; closing the window waits for Blender and the ZIP thread. If the app
  itself dies, `ChildGuard` takes Blender with it (Windows job object with
  KILL_ON_JOB_CLOSE, Linux PR_SET_PDEATHSIG). A garbled `@@` line is logged, not fatal.
- **Folder prefixes in the app:** `_` = work-in-progress group (collapsible, never a set
  itself, its sets selectable and unticked by default, nesting allowed), `__` = hidden
  completely. Sets are keyed by their relative path everywhere in the GUI (tree iids,
  `self.rows`, `@@` lines). Inside a set all subfolders belong to the set.
- **`Scripts - version 1/`**: the original scripts, run by double-click inside the
  parent folder, kept as an archive. Make new heuristic changes in `app/render_grid.py`.
  - `__RENDER.bat` + `__render_grid.py`: renders model folders as preview sheets
  - `__ZIP.bat`: packs subfolders into ZIP archives
- **Release:** `.github/workflows/build-app.yml` builds `STL-Tools.exe` (with the icon),
  `STL-Tools-linux.tar.gz` (folder with the binary, icon, README; keeps the executable
  bit) and the bare `STL-Tools-linux` with PyInstaller (render script and `app/icon/`
  bundled), and updates the `app-latest` release in place, only from `main`. The README
  links to `releases/latest/download/<file>`, so asset names must not change.
- **Icon:** `app/icon/make_icon.py` draws `icon.png` / `icon.ico` (contact sheet + zipper,
  simpler drawing at <= 48 px). The app sets it as the window icon; on Linux the
  single-file build writes `~/.local/share/applications/stl-tools.desktop` and the icon
  on every start (only if changed), and `className="stl-tools"` matches `StartupWMClass`.

The decisions below apply to the render script in both versions.

**Everything in English.** Conversation, code, comments, UI text, console messages,
commit messages, PR titles and descriptions, documentation — all in English. Keep code
comments ASCII-only (no special characters): the script runs through
`blender --background` in the Windows console, which garbles non-ASCII characters.

**Every message starts with the user's name: "Marcin".** The first word of every
reply is always "Marcin", no exceptions.

---

## How it works

The render script goes into a folder containing model subfolders. For every subfolder it
produces two PNG files: `name_A.png` and `name_B.png` — the same layout, but on B every
model is rotated 180° around the X axis. That way every part is visible from both sides,
without guessing which side is "better".

Key property: a 180° rotation around X **does not change the footprint dimensions**
(X the same, Y mirrored, Z the same), so packing is computed once and the parts sit in
exactly the same places on both sheets. They are easy to compare by switching between
the images.

Settings are at the top of `render_grid.py`, split into 7 categories. In addition,
a `_settings.json` dropped into a specific folder overrides them for that folder only.

> Note: `_settings.json`, `ORIENT_METHOD`, `ORIENT_BIAS` and `VIEW_MODE = "auto"`
> described in this file are **not** in the code in this repository (only `FLIP_METHOD`
> `"density"` / `"depth"` and `VIEW_MODE` `"top"` / `"iso"` exist). They may live in a
> local copy that was never committed — ask the user before assuming either way.

---

## Decisions NOT to reverse

Each of these is a fixed bug or a deliberate choice after testing on real files.
Ask the user before changing any of them.

### 1. Rotations only through `rotate_world()`, never `rotation_euler[i] +=`

Blender composes Euler angles in XYZ order (`R = Rz @ Ry @ Rx`), so the X component
acts **first**. If a model was previously laid down by a rotation around Y, adding
180° to the X component **will not flip it over** — it rotates it in-plane, because
the Y rotation remapped the X axis.

This caused a real bug: version B showed the model rotated sideways instead of from
below, and `AUTO_FLIP` and `ROTATIONS` did something other than what they claimed.

`rotate_world()` composes the world matrix (`R @ matrix_world`) and is immune to the
order of earlier rotations.

### 2. Packing uses the real bbox, not percentiles

`robust_bounds()` (1–99% percentiles of vertex positions) exists so that a stray
vertex does not blow up the frame. But **packing needs the real dimensions**.

With large flat plates (walls, panels) geometry is dense in the middle and sparse at
the edges — percentiles then cut off real edges, understating dimensions by up to 40%.
Result: slots too small, neighbouring parts overlapping.

Now `dims` comes from `world_bbox()`, and percentiles are only a safety net: if the
real bbox is more than 3× larger than the trimmed one, the trimmed one is used and the
file name is printed to the console.

**Centring in the slot must use the same measure as the slot dimensions** — otherwise
the part shifts relative to its place and runs into its neighbour.

### 3. The camera has `clip_start` / `clip_end` set explicitly

Without this Blender clips at its default range and the render comes out **empty** —
only the world background, no models and no floor. Models have footprints of 100+
units, and the camera is placed `grid_diag * 3` away, i.e. hundreds or thousands of
units for larger sets.

Symptom: a plain grey square for large folders, everything fine for small ones.
The console now prints `Camera: distance X, range Y - Z` for diagnosis.

### 4. Orientation — 5 methods tested, we stay with `"flat"`

**Do not propose new orientation heuristics unless explicitly asked.** We went through:

| `ORIENT_METHOD` | principle | result |
|---|---|---|
| `"flat"` | shortest axis up + `AUTO_FLIP` | **in use** |
| `"detail"` | 6 faces, mesh density | worse |
| `"normals"` | 6 faces, area-weighted normal spread | worse |
| `"raster"` | 6 directions, depth map with occlusion | worse |
| `"entropy"` | viewpoint entropy (Vázquez) | worse |

`AUTO_FLIP` itself has two variants (`FLIP_METHOD`): `"density"` (in use) and `"depth"`.
The `"depth"` variant was reworked three times — the first version measured height
spread and consistently picked **hollow backs**, because a big smooth bowl has a larger
amplitude than fine relief. Fix: local gradient (frequency of change), not amplitude.
Then a concavity penalty was added.

All methods stay in the code as options — **do not delete anything**.

**The user's conclusion, more accurate than my hypotheses:** the orientation saved in
the file is a deliberate decision by the sculptor, and "front" is a semantic concept,
not a geometric one. No measure computed from geometry can guess it. With organic
parts (Nurgle, rounded sculpts, no flat faces) automation clearly does harm.

That is why `ORIENT_BIAS` exists (default 1.25) — a model is rotated only when another
face is that many times better than the current top. Simulation: with `BIAS = 1.0`
the script broke 35 of 80 correctly placed models; with 1.15+ it broke none, while
still fixing all the ones that were actually wrong.

For parts sculpted on both sides the choice is inherently arbitrary — which is exactly
why we render A and B.

Exceptions are fixed by hand through `ROTATIONS` (key = file name, including the
subfolder path when `RECURSIVE = True`, e.g. `"Arms/left.stl"`). Use
`SHOW_LABELS = True` to read the names.

### 5. `VIEW_MODE = "top"` is the default, but has a known limitation

Looking at a **standing miniature** from above you see the top of its head — which is
why folders of finished miniatures look bad, while folders of loose parts look good.

An `"auto"` mode (detects by median height/width, threshold `AUTO_ISO_RATIO = 1.2`)
and `"iso"` (camera from a corner at an angle) are implemented. The user deliberately
went back to a fixed `"top"`. **Do not enable `"auto"` without asking.**

### 6. One import, two renders

`main()` imports the models and packs the layout once, renders A, flips everything,
renders B. Do not split this back into two passes — it was a time optimisation
(the second import and the second `AUTO_FLIP` computation went away).

---

## Things the user has already asked about

- **3MF** is not supported (Blender does not import it natively). Files are skipped and
  their names printed to the console. Workaround: export to STL from the slicer.
  Supported: STL, OBJ, PLY, FBX, GLB/GLTF.
- **Parallel Blender instances** give only ~1.2–1.4×, not 2× — one GPU handles renders
  one after another, and the gain comes only from overlapping the CPU phase (import,
  packing, denoising) of one instance with the GPU phase of the other.
  Card: RTX 4070 Ti Super, 16 GB.
- **Model scale** — `NORMALIZE = False` is a deliberate choice, the user wants real
  proportions. Do not turn normalisation on as a "fix" for anything.
- **`ALLOW_ROTATE`** rotates parts by 90° when packing — tighter, but swords and axes
  lie horizontally instead of vertically. Measured trade-off: frame fill 39% → 72%,
  layout area 45% smaller.
- **Colours** live in `make_clay_material()` and in the floor code (search for
  `Base Color`), not in the settings section. Currently: dark background
  `(0.10, 0.11, 0.13)` + light bone `(0.72, 0.70, 0.66)`. The model colour appears in
  **two** places (BSDF and the RGB node feeding the AO mix) — change both, otherwise
  they drift apart with AO enabled.
- **Lights** are `SUN`, not `AREA` — they do not depend on scene scale, which is crucial
  with `NORMALIZE = False`.
  **Correction (tested):** the X rotation of 70–75° does *not* give short shadows. A sun
  with X = 0 points straight down, so X = 70° is a sun only 20° above the horizon:
  shadows are ~2.75× the part height (70° → 2.75×, 45° → 1×, 25° → 0.47×) and they do
  spill onto neighbours. A test with real Blender (Cycles, same scene, tilts 70–75 vs
  45–55 vs 25–45) showed the trade-off: steeper suns give compact shadows but flatten the
  surface relief (raking light is what shows it) and brighten the background (corner
  63 → 96 → 105 of 255). The user found a Workbench sheet more readable than both, which
  is why `ENGINE = "workbench"` exists. The Cycles tilts were left unchanged - change them
  only if the user asks.

---

## Working style

- Before changing a heuristic — check it numerically on a simulation and **show the
  result**. In this project's history several "theoretically better" methods turned out
  worse in practice.
- **A simulation confirming your own hypothesis is weak evidence.** The user's renders
  are decisive. Several times my simulations confirmed a method that worked badly on
  real files.
- After changing `app/render_grid.py` or `app/stl_tools.py`, check the syntax:
  `python3 -m py_compile app/render_grid.py app/stl_tools.py`
- The script runs through `blender --background --python`, so it has no access to the
  Blender UI nor (in normal mode) to `bpy.context.space_data`.
- Blender 5.2 LTS prints `DeprecationWarning: 'Material.use_nodes'` — informational only,
  it breaks nothing.
