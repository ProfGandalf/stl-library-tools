"""
==========================================================================
 STL LIBRARY TOOLS - desktop app (Windows + Linux)
==========================================================================
 Combines the two scripts from "Scripts - version 1" in one window:
   1. RENDER - preview sheets via Blender (render_grid.py next to it)
   2. ZIP    - packing subfolders into archives

 Pick the parent folder, tick the subfolders, click Start.
 Folders go through a pipeline: Blender renders folder 1, then folder 1
 gets zipped while Blender is already rendering folder 2 - and so on.

 Needs only Python 3.8+ with tkinter (bundled on Windows, on Linux:
 the python3-tk package) and Blender for rendering.
 Launch: "STL Tools.bat" (Windows) or stl_tools.sh (Linux), or the
 single-file build STL-Tools.exe from the GitHub releases.
==========================================================================
"""

import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import zipfile
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import tkinter.font as tkfont

# packed into one file (PyInstaller): render_grid.py is extracted
# to the temporary folder sys._MEIPASS while the program runs
APP_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
RENDER_SCRIPT = os.path.join(APP_DIR, "render_grid.py")
ICON_PNG = os.path.join(APP_DIR, "icon", "icon.png")
ICON_ICO = os.path.join(APP_DIR, "icon", "icon.ico")
# file types the sheets / previews can be saved as (render_grid.py --format)
IMAGE_FORMATS = ("webp", "png", "jpg")
SHEET_EXTS = tuple("." + f for f in IMAGE_FORMATS)
APP_ID = "stl-tools"      # WM_CLASS on Linux, .desktop / icon name

# same extensions as in render_grid.py
MODEL_EXTS = ('.stl', '.obj', '.ply', '.fbx', '.glb', '.gltf')

# folders NOT ticked by default (like SKIP in __ZIP.bat) - these are the
# user's real folder names, so they stay as they are
DEFAULT_SKIP = {"stare", "robocze", "do sprawdzenia"}

# colours - same mood as the sheets: dark background + light bone
C_BG = "#1a1c21"
C_PANEL = "#23262d"
C_FIELD = "#2b2f37"
C_TEXT = "#e6e3dc"
C_DIM = "#8b8f98"
C_BONE = "#b8b3a8"
C_ACCENT = "#e0a14a"
C_BUSY = "#f0883e"       # rows being worked on (orange)
C_QUEUED = "#f2d24b"     # rows waiting in the queue (yellow); done = C_OK, error = C_ERR
C_OK = "#6fbf73"
C_ERR = "#e06c5a"

IS_WIN = sys.platform.startswith("win")


def ui_font(size, bold=False):
    """system font in the given size (works only after the window is created)"""
    fam = tkfont.nametofont("TkDefaultFont").actual()["family"]
    return (fam, size, "bold") if bold else (fam, size)


# ============================ configuration =============================

def config_path():
    if IS_WIN:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "stl-library-tools", "config.json")


def load_config():
    try:
        with open(config_path(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        os.makedirs(os.path.dirname(config_path()), exist_ok=True)
        with open(config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


# =========================== finding Blender ============================

def _newest_in(folder, exe):
    """folder with version subfolders (e.g. Blender Foundation\\Blender 4.2) -
    returns the exe from the newest name, like :scan in __RENDER.bat"""
    try:
        subs = sorted(os.listdir(folder), reverse=True)
    except OSError:
        return None
    for s in subs:
        p = os.path.join(folder, s, exe)
        if os.path.isfile(p):
            return p
    return None


def find_blender():
    found = shutil.which("blender")
    if found:
        return found
    if IS_WIN:
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        lap = os.environ.get("LOCALAPPDATA", "")
        for base in (os.path.join(pf, "Blender Foundation"),
                     os.path.join(pf86, "Blender Foundation"),
                     os.path.join(lap, "Programs", "Blender Foundation"),
                     r"D:\Blender Foundation", r"E:\Blender Foundation"):
            p = _newest_in(base, "blender.exe")
            if p:
                return p
        candidates = [os.path.join(pf86, r"Steam\steamapps\common\Blender\blender.exe"),
                      os.path.join(pf, r"Steam\steamapps\common\Blender\blender.exe")]
        candidates += [d + r":\SteamLibrary\steamapps\common\Blender\blender.exe"
                       for d in "CDEFGX"]
    elif sys.platform == "darwin":
        candidates = ["/Applications/Blender.app/Contents/MacOS/Blender"]
    else:
        home = os.path.expanduser("~")
        candidates = ["/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender",
                      os.path.join(home, ".steam/steam/steamapps/common/Blender/blender"),
                      os.path.join(home, ".local/share/Steam/steamapps/common/Blender/blender")]
        p = _newest_in(os.path.join(home, "blender"), "blender")
        if p:
            candidates.insert(0, p)
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


# ===================== pausing the Blender process ======================

def suspend_process(proc, pause):
    """Freezes (pause=True) or thaws a running child process in place.
    POSIX: SIGSTOP / SIGCONT. Windows: NtSuspendProcess / NtResumeProcess.
    A frozen Blender keeps its memory (also on the GPU) and continues
    from the same sample when resumed."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if IS_WIN:
            import ctypes
            fn = ctypes.windll.ntdll.NtSuspendProcess if pause else ctypes.windll.ntdll.NtResumeProcess
            fn(ctypes.c_void_p(int(proc._handle)))
        else:
            import signal
            os.kill(proc.pid, signal.SIGSTOP if pause else signal.SIGCONT)
    except Exception:
        pass


def end_process(proc, grace=5.0):
    """Makes sure a child process is gone: thaws it (if paused), asks it to
    quit, and kills it if it is still there after `grace` seconds. Also
    closes its output pipe. Safe to call on a process that already ended."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            suspend_process(proc, False)
            proc.terminate()
            try:
                proc.wait(grace)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
    except Exception:
        pass
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:
        pass


class ChildGuard:
    """Ties child processes to the life of this app, so Blender cannot be left
    running if the app is killed or crashes (not only when it closes nicely).
    Windows: a job object that kills its processes when the app's handle to it
    closes - which the OS does on any exit. Linux: each child gets
    PR_SET_PDEATHSIG = SIGKILL (sent when the thread that started it ends)."""

    def __init__(self):
        self.job = None
        if IS_WIN:
            try:
                self.job = self._make_job()
            except Exception:
                self.job = None

    @staticmethod
    def _make_job():
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class IOC(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IOC),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                                ctypes.c_void_p, wintypes.DWORD]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000      # KILL_ON_JOB_CLOSE
        # 9 = JobObjectExtendedLimitInformation
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None
        return job

    def popen_kwargs(self):
        """Extra Popen arguments (Linux: the death signal)."""
        if not sys.platform.startswith("linux"):
            return {}

        def die_with_parent():
            try:
                import ctypes
                import signal
                ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
            except Exception:
                pass
        return {"preexec_fn": die_with_parent}

    def adopt(self, proc):
        """Windows: puts a freshly started process into the job."""
        if not self.job:
            return
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject(self.job, int(proc._handle))
        except Exception:
            pass


def describe_exit(code):
    """Human-readable Blender exit code, for the log."""
    if code is None:
        return "no exit code"
    known = {0xC0000005: "access violation - often out of memory or a GPU driver problem",
             0xC0000409: "Blender crashed (stack buffer overrun)",
             0xC00000FD: "stack overflow",
             0xC0000017: "out of memory",
             0xC000001D: "illegal instruction",
             0xE06D7363: "unhandled exception in Blender"}
    if IS_WIN and code != 0:
        u = code & 0xFFFFFFFF
        return "code %d = 0x%08X%s" % (code, u, " (%s)" % known[u] if u in known else "")
    if code < 0:
        import signal
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = "signal %d" % -code
        hint = {"SIGKILL": " - killed, often by the system when memory runs out",
                "SIGSEGV": " - Blender crashed (segmentation fault)",
                "SIGABRT": " - Blender aborted"}.get(name, "")
        return "code %d (%s%s)" % (code, name, hint)
    return "code %d" % code


# ======================= Linux menu integration =========================

def install_desktop_entry():
    """Linux, single-file build only: adds the app to the applications menu
    (~/.local/share/applications) with its icon, pointing at this binary.
    Rewritten only when something changed, e.g. the binary was moved."""
    if not getattr(sys, "frozen", False) or not sys.platform.startswith("linux"):
        return
    try:
        data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        icon_dst = os.path.join(data, "icons", "hicolor", "256x256", "apps", APP_ID + ".png")
        desktop = os.path.join(data, "applications", APP_ID + ".desktop")
        exe = sys.executable.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
        entry = ("[Desktop Entry]\n"
                 "Type=Application\n"
                 "Name=STL Library Tools\n"
                 "Comment=Render preview sheets of 3D models and pack folders into ZIP\n"
                 'Exec="%s"\n'
                 "Icon=%s\n"
                 "Terminal=false\n"
                 "Categories=Graphics;Utility;\n"
                 "StartupWMClass=%s\n") % (exe, APP_ID, APP_ID)
        if os.path.isfile(ICON_PNG):
            with open(ICON_PNG, "rb") as f:
                new_icon = f.read()
            try:
                with open(icon_dst, "rb") as f:
                    same = f.read() == new_icon
            except OSError:
                same = False
            if not same:
                os.makedirs(os.path.dirname(icon_dst), exist_ok=True)
                with open(icon_dst, "wb") as f:
                    f.write(new_icon)
        try:
            with open(desktop, encoding="utf-8") as f:
                if f.read() == entry:
                    return
        except OSError:
            pass
        os.makedirs(os.path.dirname(desktop), exist_ok=True)
        with open(desktop, "w", encoding="utf-8") as f:
            f.write(entry)
    except Exception:
        pass        # the menu entry is a nicety - never block the app over it


# ============================ folder scan ===============================

def split_rel(root, rel):
    """'_Vehicles/Rhino' -> (root/_Vehicles, 'Rhino'): the folder a set lives in
    (where its PNG and ZIP go) and the set's own folder name."""
    parts = rel.split("/")
    return os.path.join(root, *parts[:-1]), parts[-1]


def has_files(folder):
    """True if the folder holds at least one file at any depth. A folder with
    only empty subfolders counts as empty (it is not zipped)."""
    for _root, _dirs, files in os.walk(folder):
        if files:
            return True
    return False


def scan_tree(root):
    """Returns the folder tree under root as a list of nodes:
      {"kind": "group", "rel", "name", "children": [...]}   folder starting with _
      {"kind": "set", "rel", "name", "models", "mf3", "png", "zip", "size",
       "tris", "tris_exact"}   any other folder
    Folders starting with __ are hidden completely. "rel" is the path relative
    to root with "/" (e.g. "_Vehicles/Rhino"). Inside a set everything counts
    as part of that set, same as in render_grid.py (RECURSIVE)."""
    def walk(rel_dir):
        base = os.path.join(root, *rel_dir.split("/")) if rel_dir else root
        try:
            names = sorted(os.listdir(base), key=str.lower)
        except OSError:
            return []
        nodes = []
        for name in names:
            d = os.path.join(base, name)
            if not os.path.isdir(d) or name.startswith("__"):
                continue
            rel = rel_dir + "/" + name if rel_dir else name
            if name.startswith("_"):
                nodes.append({"kind": "group", "rel": rel, "name": name,
                              "children": walk(rel)})
                continue
            models = mf3 = size = tris = 0
            exact = True
            for _root, _dirs, files in os.walk(d):
                for f in files:
                    full = os.path.join(_root, f)
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    size += st.st_size
                    fl = f.lower()
                    if fl.endswith(MODEL_EXTS):
                        models += 1
                        n, ok = count_triangles(full, st.st_size, st.st_mtime_ns)
                        tris += n
                        exact = exact and ok
                    elif fl.endswith(".3mf"):
                        mf3 += 1
            png = any(os.path.isfile(os.path.join(base, name + suf + ext))
                      for suf in ("_A", "") for ext in SHEET_EXTS)
            nodes.append({"kind": "set", "rel": rel, "name": name,
                          "models": models, "mf3": mf3, "png": png, "size": size,
                          "tris": tris, "tris_exact": exact,
                          "prev": any(os.path.isfile(os.path.join(base, name + "_preview_A" + ext))
                                      for ext in SHEET_EXTS),
                          "zip": os.path.isfile(os.path.join(base, name + ".zip"))})
        return nodes
    return walk("")


# ===================== triangles, memory, time estimate =================
# The list shows how many triangles every set has. Binary STL keeps the exact
# count in its header (80 bytes, then a 4-byte count, then 50 bytes per
# triangle), so only 84 bytes are read; other formats are counted or estimated.

TRI_CACHE = {}              # (path, size, mtime) -> (triangles, exact)
SMALL_TEXT = 16 << 20       # text models up to this size are counted line by line
SAMPLE = 1 << 20            # bigger ones: counted in the first 1 MB, scaled up
EST_BYTES_PER_TRI = 30      # FBX / GLB / GLTF: only estimated from the file size


def _count_text(path, size, token):
    """ASCII STL / OBJ: counts occurrences of token (b"endfacet", b"\\nf ").
    Exact for small files, otherwise scaled from a sample at the start."""
    with open(path, "rb") as f:
        data = f.read(SMALL_TEXT if size <= SMALL_TEXT else SAMPLE)
    n = data.count(token) + (token.startswith(b"\n") and data.startswith(token[1:]))
    if len(data) >= size:
        return n, True
    return int(n * size / max(1, len(data))), False


def count_triangles(path, size, mtime=0):
    """(triangles, exact) of one model file; never raises."""
    key = (path, size, mtime)
    if key in TRI_CACHE:
        return TRI_CACHE[key]
    ext = os.path.splitext(path)[1].lower()
    res = (size // EST_BYTES_PER_TRI, False)
    try:
        if ext == ".stl":
            with open(path, "rb") as f:
                head = f.read(84)
            n = struct.unpack("<I", head[80:84])[0] if len(head) == 84 else -1
            if n >= 0 and 84 + 50 * n == size:
                res = (n, True)                     # binary STL (also when it says "solid")
            elif head[:5].lower() == b"solid":
                res = _count_text(path, size, b"endfacet")
            else:
                res = (max(0, size - 84) // 50, False)  # binary with extra bytes
        elif ext == ".obj":
            res = _count_text(path, size, b"\nf ")
        elif ext == ".ply":
            with open(path, "rb") as f:
                head = f.read(4096).decode("latin-1", "replace")
            for line in head.splitlines():
                p = line.split()
                if len(p) == 3 and p[0] == "element" and p[1] == "face" and p[2].isdigit():
                    res = (int(p[2]), True)
                    break
                if line.strip() == "end_header":
                    break
    except (OSError, struct.error):
        pass
    TRI_CACHE[key] = res
    return res


def fmt_tris(n, exact=True):
    """'106 M', '1.2 M', '850 k', '420'; '~' in front when estimated."""
    if n >= 10e6:
        s = "%.0f M" % (n / 1e6)
    elif n >= 1e6:
        s = "%.1f M" % (n / 1e6)
    elif n >= 1e3:
        s = "%.0f k" % (n / 1e3)
    else:
        s = str(n)
    return s if exact else "~" + s


# Memory Blender needs per triangle, measured on test sets (bytes: RAM, VRAM).
# Only a guide - it varies with the Blender version and the GPU driver.
MEM_PER_TRI = {"workbench": (104, 53), "cycles": (95, 126)}
MEM_WARN = 0.8              # warn when a set needs more than 80% of RAM or VRAM


def total_ram():
    """Physical memory in bytes, or None."""
    try:
        if IS_WIN:
            import ctypes

            class MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                    [(n, ctypes.c_ulonglong) for n in (
                        "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                        "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]
            m = MemStatus()
            m.dwLength = ctypes.sizeof(MemStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return int(m.ullTotalPhys)
            return None
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except Exception:
        return None


def total_vram():
    """Memory of the biggest NVIDIA card in bytes (via nvidia-smi), or None."""
    exe = shutil.which("nvidia-smi")
    if not exe and IS_WIN:
        p = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
        exe = p if os.path.isfile(p) else None
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=0x08000000 if IS_WIN else 0).stdout
        vals = [int(v) for v in out.split() if v.strip().isdigit()]
        return max(vals) * 1024 * 1024 if vals else None
    except Exception:
        return None


def fmt_gb(nbytes):
    if nbytes < 1e9:
        return "%.0f MB" % (nbytes / 1e6)
    return "%.0f GB" % (nbytes / 1e9) if nbytes >= 10e9 else "%.1f GB" % (nbytes / 1e9)


# Time estimate: every set costs a fixed part + a part that grows with its size
# (triangles for Blender, MB for ZIP). The app times every set it processes,
# keeps the last HISTORY_MAX timings and fits the numbers to this PC; until it
# has timings of its own it uses the defaults below.
HISTORY_MAX = 400


def history_path():
    return os.path.join(os.path.dirname(config_path()), "timings.json")


def load_history():
    try:
        with open(history_path(), encoding="utf-8") as f:
            data = json.load(f)
        return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def save_history(records):
    try:
        os.makedirs(os.path.dirname(history_path()), exist_ok=True)
        with open(history_path(), "w", encoding="utf-8") as f:
            json.dump(records[-HISTORY_MAX:], f)
    except Exception:
        pass


def render_key(mode, engine, res, sides, samples):
    """What a render's time depends on besides the set itself."""
    if mode == "preview":
        return "preview"
    key = "%s/%s/%d" % (engine, res, sides)
    return key + "/" + str(samples) if engine == "cycles" else key


def default_import(m):
    """Seconds to import m million triangles (defaults until the app has timings)."""
    return 2.0 + 1.0 * m


def default_render(key, m):
    """Seconds from the first render to the saved sheets (defaults)."""
    if key == "preview":
        return 3.0 + 0.1 * m
    p = key.split("/")
    res = int(p[1]) if p[1].isdigit() else 4000     # "auto": counted as 4000
    scale = (res / 4000.0) ** 2
    if p[0] == "cycles":
        per_side = 25.0 * scale * int(p[3]) / 128.0 + 0.3 * m
    else:
        per_side = 3.0 * scale + 0.1 * m
    return 1.0 + int(p[2]) * per_side


def default_zip(mb):
    return 0.2 + mb / 40.0


def fit(points, default):
    """points: [(size, seconds)]. Returns a function size -> seconds. With
    enough spread in size: a straight line through the points; otherwise the
    default, scaled so it matches the points on average."""
    if not points:
        return default
    xs = [p[0] for p in points]
    ts = [p[1] for p in points]
    n = len(points)
    if n >= 3 and max(xs) > 0 and max(xs) - min(xs) > 0.3 * max(xs):
        mx, mt = sum(xs) / n, sum(ts) / n
        sxx = sum((x - mx) ** 2 for x in xs)
        b = sum((x - mx) * (t - mt) for x, t in zip(xs, ts)) / sxx if sxx else -1
        a = mt - b * mx
        if b >= 0 and a >= 0:
            return lambda x: a + b * x
    ratio = sum(ts) / max(1e-6, sum(default(x) for x in xs))
    ratio = min(10.0, max(0.1, ratio))
    return lambda x: default(x) * ratio


class TimeModel:
    """Predicts seconds per set from the saved timings (or the defaults)."""
    def __init__(self, records):
        recent = records[-HISTORY_MAX:]
        renders = [r for r in recent if r.get("type") == "render"]
        zips = [r for r in recent if r.get("type") == "zip"]
        starts = sorted(r["secs"] for r in recent if r.get("type") == "start")
        self.imp = fit([(r["mtris"], r["import"]) for r in renders][-60:], default_import)
        self.zip_fn = fit([(r["mb"], r["secs"]) for r in zips][-60:], default_zip)
        self.zip_learned = bool(zips)
        self.startup = starts[len(starts) // 2] if starts else 6.0
        self.by_key = {}
        for r in renders:
            for k in {r.get("key"), r.get("key_req")}:
                if k:
                    self.by_key.setdefault(k, []).append((r["mtris"], r["render"]))
        self.fns = {}

    def learned(self, key):
        return key in self.by_key

    def render(self, key, mtris):
        if key not in self.fns:
            self.fns[key] = fit(self.by_key.get(key, [])[-60:], lambda m: default_render(key, m))
        return self.imp(mtris) + self.fns[key](mtris)

    def zip(self, mb):
        return self.zip_fn(mb)


def simulate(render_items, zip_items, startup=0.0):
    """Seconds until everything is done. render_items: [(set, seconds)] in the
    order Blender takes them; zip_items: [(set, seconds)] in the order the ZIP
    thread gets them. A set is zipped only after it was rendered, while
    Blender already renders the next one - the two run side by side."""
    t = startup if render_items else 0.0
    ready = {}
    for name, s in render_items:
        t += s
        ready[name] = t
    t_zip = 0.0
    for name, s in zip_items:
        t_zip = max(t_zip, ready.get(name, 0.0)) + s
    return max(t, t_zip)


def time_left(predicted, elapsed, frac):
    """Remaining seconds of a set that is being worked on."""
    if elapsed < predicted:
        return predicted - elapsed
    if frac > 0.05:                     # taking longer than predicted
        return elapsed * (1 - frac) / frac
    return elapsed


# ====================== fancy progress bar (Canvas) =====================

def _mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


class FancyBar(tk.Canvas):
    """Rounded bar with the percentage inside and a moving shine while
    working. The colour shifts from amber to green."""

    def __init__(self, master, height=26, **kw):
        super().__init__(master, height=height, bg=C_PANEL,
                         highlightthickness=0, bd=0, **kw)
        self.h = height
        self.value = 0.0
        self.text = ""
        self.running = False
        self.error = False
        self._shine = 0.0
        self.bind("<Configure>", lambda e: self._draw())
        self._tick()

    def set(self, value, text=None):
        self.value = max(0.0, min(1.0, value))
        if text is not None:
            self.text = text
        self._draw()

    def _rrect(self, x1, y1, x2, y2, r, **kw):
        r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(pts, smooth=True, **kw)

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.h
        if w < 10:
            return
        r = h / 2
        self._rrect(1, 1, w - 1, h - 1, r, fill=C_FIELD, outline="#383c46")
        fw = (w - 4) * self.value
        if fw >= 2:
            if self.error:
                col = C_ERR
            else:
                col = _mix(C_ACCENT, C_OK, self.value ** 3)
            self._rrect(2, 2, 2 + fw, h - 2, r - 1, fill=col, outline="")
            # gloss on the upper half
            self._rrect(4, 3, 2 + fw - 2, h / 2, r / 2,
                        fill=_mix(col, "#ffffff", 0.25), outline="")
            if self.running and fw > 30:
                sw = min(60, fw / 3)
                sx = 2 + (fw + sw) * self._shine - sw
                x1, x2 = max(2 + r / 2, sx), min(2 + fw - r / 2, sx + sw)
                if x2 > x1:
                    self._rrect(x1, 3, x2, h - 3, 4,
                                fill=_mix(col, "#ffffff", 0.35), outline="")
        label = self.text or ("%d%%" % round(self.value * 100))
        self.create_text(w / 2 + 1, h / 2 + 1, text=label, fill="#000000",
                         font=ui_font(10, True))
        self.create_text(w / 2, h / 2, text=label, fill=C_TEXT,
                         font=ui_font(10, True))

    def _tick(self):
        if self.running:
            self._shine = (self._shine + 0.02) % 1.0
            self._draw()
        self.after(40, self._tick)


# ============================== the app =================================

# full sheets engine: label in the app -> value for render_grid.py --engine
# the first one is the default - Workbench, the user found it more readable
# order in which the ticked sets are rendered and zipped
ORDER_NAMES = {"name": "alphabetical", "smallest": "smallest first", "largest": "largest first"}
ENGINE_NAMES = {"workbench": "Workbench (fast)", "cycles": "Cycles (realistic)"}

# factory defaults of every option; "(default)" in the UI always marks these,
# not the user's saved settings
DEFAULTS = {
    "do_render": True,
    "render_mode": "full",
    "engine": "workbench",
    "res": "4000",
    "samples": "128",
    "both_sides": True,
    "image_format": "webp",
    "overwrite_png": True,
    "do_zip": True,
    "overwrite_zip": True,
    "order": "name",
}
CHOICES = {
    "engine": ("workbench", "cycles"),
    "res": ("1000", "2000", "3000", "4000", "6000", "8000", "auto"),
    "samples": ("16", "32", "64", "128", "256", "512"),
    "image_format": IMAGE_FORMATS,
    "render_mode": ("full", "preview"),
    "order": ("name", "smallest", "largest"),
}
DEFAULT_TAG = " (default)"


class Choice:
    """A combobox option: shows labels ("webp (default)", "Workbench (fast)")
    but get() / set() work with the plain values ("webp", "workbench")."""

    def __init__(self, key, value, names=None):
        self.key, self.names = key, names or {}
        self.values = CHOICES[key]
        self.var = tk.StringVar()
        self.set(value)

    def label(self, v):
        text = self.names.get(v, v)
        return text + DEFAULT_TAG if v == DEFAULTS[self.key] else text

    def labels(self):
        return [self.label(v) for v in self.values]

    def get(self):
        shown = self.var.get()
        for v in self.values:
            if self.label(v) == shown:
                return v
        return DEFAULTS[self.key]

    def set(self, v):
        self.var.set(self.label(v if v in self.values else DEFAULTS[self.key]))

SAMPLE_RE = re.compile(r"Sample (\d+)/(\d+)")
AUTO_RES_RE = re.compile(r"Auto resolution: (\d+) px")
# Cycles renders large images in tiles: "Rendered 1/4 Tiles, Sample 64/128"
TILES_RE = re.compile(r"(\d+)/(\d+) Tiles")


def fmt_mb(nbytes):
    """Folder size for the list, in MB with a thousands separator: '5 427'."""
    mb = nbytes / (1024.0 * 1024.0)
    if 0 < mb < 1:
        return "<1"
    return "{:,.0f}".format(mb).replace(",", " ")


def fmt_time(sec):
    sec = int(sec)
    if sec >= 3600:
        return "%d h %d min" % (sec // 3600, (sec % 3600) // 60)
    if sec >= 60:
        return "%d min %d s" % (sec // 60, sec % 60)
    return "%d s" % sec


class App(tk.Tk):
    def __init__(self):
        # className sets WM_CLASS on Linux, so the taskbar matches the menu entry
        super().__init__(className=APP_ID)
        self.title("STL Library Tools")
        self._set_icon()
        # tall, so the folder list is long - but not taller than the screen
        self.geometry("1000x%d" % min(900, self.winfo_screenheight() - 80))
        self.minsize(820, 640)
        self.configure(bg=C_BG)

        self.cfg = load_config()
        self.events = queue.Queue()
        self.worker = None
        self.proc = None
        self.guard = ChildGuard()
        self.cancel = threading.Event()
        self.running = threading.Event()    # cleared = paused (worker threads wait)
        self.running.set()
        self.pause_t0 = None                # when the current pause started
        self.paused_total = 0.0             # seconds spent paused in this run
        self.rows = {}          # set rel path -> dict from the scan (tree order)
        self.groups = {}        # group rel path -> [rel paths of all sets inside]
        self.checked = set()
        # time estimate: timings of earlier runs on this PC, and the memory
        # Blender can use (VRAM is read in the background - nvidia-smi is slow)
        self.history = load_history()
        self.est = None                 # estimate state of the running job
        self._est_after = None
        self.ram = total_ram()
        self.vram = None
        threading.Thread(target=lambda: self.emit("vram", total_vram()), daemon=True).start()

        self.var_folder = tk.StringVar(value=self.cfg.get("folder", ""))
        self.var_blender = tk.StringVar(value=self.cfg.get("blender") or find_blender() or "")
        # options: the user's saved settings ("Save as my settings") or the
        # factory defaults - changes that are not saved are not kept
        self.var_render = tk.BooleanVar()
        self.var_zip = tk.BooleanVar()
        self.var_overwrite_png = tk.BooleanVar()
        self.var_overwrite_zip = tk.BooleanVar()
        self.var_both = tk.BooleanVar()
        # "full" = the real sheets (name_A/_B), "preview" = quick look
        # (name_preview_A fast render + name_preview_B vendor image)
        self.var_mode = tk.StringVar()
        self.opt_format = Choice("image_format", None)
        self.opt_engine = Choice("engine", None, ENGINE_NAMES)
        self.opt_res = Choice("res", None)
        self.opt_samples = Choice("samples", None)
        self.opt_order = Choice("order", None, ORDER_NAMES)
        self._apply_settings(self._saved_settings() or DEFAULTS)

        self._style()
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self._mode_changed()
        self._settings_state()
        self.after(100, self._poll)
        if self.var_folder.get():
            self.refresh()

    def _set_icon(self):
        try:
            self._icon = tk.PhotoImage(file=ICON_PNG)     # keep a reference
            self.iconphoto(True, self._icon)
            if IS_WIN:
                self.iconbitmap(default=ICON_ICO)
        except Exception:
            pass

    # ---------------------------------------------------------- styling
    def _style(self):
        for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont"):
            try:
                f = tkfont.nametofont(name)
                f.configure(size=10)
                if IS_WIN:
                    f.configure(family="Segoe UI")
            except tk.TclError:
                pass
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure(".", background=C_PANEL, foreground=C_TEXT,
                     fieldbackground=C_FIELD, bordercolor="#383c46",
                     lightcolor=C_PANEL, darkcolor=C_PANEL, troughcolor=C_FIELD)
        st.configure("Bg.TFrame", background=C_BG)
        st.configure("TFrame", background=C_PANEL)
        st.configure("TLabel", background=C_PANEL, foreground=C_TEXT)
        st.configure("Bg.TLabel", background=C_BG, foreground=C_TEXT)
        st.configure("Dim.TLabel", background=C_PANEL, foreground=C_DIM)
        st.configure("Title.TLabel", background=C_BG, foreground=C_BONE,
                     font=ui_font(16, True))
        st.configure("Head.TLabel", background=C_PANEL, foreground=C_BONE,
                     font=ui_font(11, True))
        st.configure("TCheckbutton", background=C_PANEL, foreground=C_TEXT,
                     indicatorbackground=C_FIELD, indicatorforeground=C_ACCENT)
        st.map("TCheckbutton", background=[("active", C_PANEL)],
               indicatorbackground=[("pressed", "#383c46"), ("active", "#383c46")])
        st.configure("TRadiobutton", background=C_PANEL, foreground=C_TEXT,
                     indicatorbackground=C_FIELD, indicatorforeground=C_ACCENT)
        st.map("TRadiobutton", background=[("active", C_PANEL)],
               foreground=[("disabled", C_DIM)],
               indicatorbackground=[("pressed", "#383c46"), ("active", "#383c46")])
        st.map("TCheckbutton", foreground=[("disabled", C_DIM)])
        st.configure("TNotebook", background=C_BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        st.configure("TNotebook.Tab", background=C_BG, foreground=C_DIM,
                     padding=(10, 5), font=ui_font(11, True), borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", C_PANEL), ("active", C_FIELD)],
               foreground=[("selected", C_BONE), ("active", C_TEXT)])
        st.configure("TButton", background=C_FIELD, foreground=C_TEXT, padding=(10, 4))
        st.map("TButton", background=[("active", "#383c46"), ("disabled", C_PANEL)],
               foreground=[("disabled", C_DIM)])
        st.configure("Start.TButton", background=C_ACCENT, foreground="#1a1c21",
                     font=ui_font(11, True), padding=(18, 6))
        st.map("Start.TButton", background=[("active", "#f0b560"), ("disabled", C_FIELD)],
               foreground=[("disabled", C_DIM)])
        st.configure("TEntry", foreground=C_TEXT, insertcolor=C_TEXT)
        st.configure("TCombobox", foreground=C_TEXT, arrowcolor=C_TEXT)
        st.map("TCombobox", fieldbackground=[("disabled", C_PANEL), ("readonly", C_FIELD)],
               foreground=[("disabled", C_DIM), ("readonly", C_TEXT)],
               arrowcolor=[("disabled", C_DIM)])
        st.configure("Treeview", background=C_FIELD, fieldbackground=C_FIELD,
                     foreground=C_TEXT, rowheight=24, borderwidth=0)
        st.map("Treeview", background=[("selected", "#3a3f4a")])
        st.configure("Treeview.Heading", background=C_PANEL, foreground=C_BONE,
                     font=ui_font(10, True), relief="flat")
        st.map("Treeview.Heading", background=[("active", C_FIELD)])
        st.configure("Vertical.TScrollbar", background=C_FIELD, arrowcolor=C_DIM)
        self.option_add("*TCombobox*Listbox.background", C_FIELD)
        self.option_add("*TCombobox*Listbox.foreground", C_TEXT)

    def _panel(self, parent, title):
        outer = ttk.Frame(parent, padding=(12, 8))
        ttk.Label(outer, text=title, style="Head.TLabel").pack(anchor="w", pady=(0, 6))
        return outer

    def _build(self):
        root = ttk.Frame(self, style="Bg.TFrame", padding=12)
        root.pack(fill="both", expand=True)

        ttk.Label(root, text="STL Library Tools", style="Title.TLabel").pack(anchor="w")
        ttk.Label(root, text="Render preview sheets and pack folders into ZIP archives",
                  style="Bg.TLabel", foreground=C_DIM).pack(anchor="w", pady=(0, 8))

        # --- paths
        p = self._panel(root, "Paths")
        p.pack(fill="x", pady=(0, 8))
        g = ttk.Frame(p)
        g.pack(fill="x")
        g.columnconfigure(1, weight=1)
        ttk.Label(g, text="Models folder:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(g, textvariable=self.var_folder).grid(row=0, column=1, sticky="ew")
        ttk.Button(g, text="Browse…", command=self.pick_folder).grid(row=0, column=2, padx=(6, 0))
        ttk.Button(g, text="Refresh", command=self.refresh).grid(row=0, column=3, padx=(6, 0))
        ttk.Label(g, text="Blender:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(6, 0))
        ttk.Entry(g, textvariable=self.var_blender).grid(row=1, column=1, sticky="ew", pady=(6, 0))
        ttk.Button(g, text="Browse…", command=self.pick_blender).grid(row=1, column=2, padx=(6, 0), pady=(6, 0))
        ttk.Button(g, text="Detect", command=self.detect_blender).grid(row=1, column=3, padx=(6, 0), pady=(6, 0))

        # --- folder list and log as two tabs (saves window height)
        self.tabs = ttk.Notebook(root)

        p = ttk.Frame(self.tabs, padding=(12, 8))
        self.tabs.add(p, text="  Subfolders  ")
        ttk.Label(p, text="Click a row to tick / untick it. Folders starting with _ are "
                          "work-in-progress groups: open them with the arrow and tick what "
                          "you need. Folders starting with __ are hidden.",
                  style="Dim.TLabel", wraplength=900, justify="left").pack(anchor="w", pady=(0, 6))
        bar = ttk.Frame(p)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="All", command=lambda: self.select("all")).pack(side="left")
        ttk.Button(bar, text="None", command=lambda: self.select("none")).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Without sheet", command=lambda: self.select("nopng")).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Without ZIP", command=lambda: self.select("nozip")).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Export list…", command=self.export_list).pack(side="left", padx=(18, 0))
        self.lbl_count = ttk.Label(bar, text="", style="Dim.TLabel")
        self.lbl_count.pack(side="right")

        tf = ttk.Frame(p)
        tf.pack(fill="both", expand=True)
        cols = ("models", "size", "tris", "png", "prev", "zip", "st_render", "st_zip")
        self.tree = ttk.Treeview(tf, columns=cols, show="tree headings", selectmode="none", height=6)
        # tree column: expand arrow + tick + folder name
        self.tree.heading("#0", text="Folder", anchor="w", command=lambda: self.sort_by("#0"))
        self.tree.column("#0", width=240, anchor="w", stretch=True)
        for c, txt, w, anchor, stretch in (
                ("models", "Models", 66, "center", False),
                ("size", "Size (MB)", 96, "e", False),
                ("tris", "Triangles", 92, "e", False),
                ("png", "Sheet", 50, "center", False),
                ("prev", "Preview", 64, "center", False),
                ("zip", "ZIP", 50, "center", False),
                ("st_render", "Render", 150, "w", True),
                ("st_zip", "Zip", 130, "w", True)):
            self.tree.heading(c, text=txt)
            self.tree.column(c, width=w, anchor=anchor, stretch=stretch)
        # clicking these headers sorts the list (view only - the processing order
        # comes from the "order" dropdown)
        self.sort_titles = {"#0": "Folder", "models": "Models", "size": "Size (MB)",
                            "tris": "Triangles"}
        self.sort_state = None          # (column, descending) or None = as scanned
        for c in ("models", "size", "tris"):
            self.tree.heading(c, command=lambda c=c: self.sort_by(c))
        self.tree.tag_configure("off", foreground=C_DIM)
        self.tree.tag_configure("ok", foreground=C_OK)
        self.tree.tag_configure("err", foreground=C_ERR)
        self.tree.tag_configure("busy", foreground=C_BUSY)
        self.tree.tag_configure("queued", foreground=C_QUEUED)
        self.tree.tag_configure("group", foreground=C_BONE, font=ui_font(10, True))
        # group rows take the colour of their sets (one tag each - with two tags
        # on a row Tk would pick the colour by tag order, not by intent)
        for t, col in (("group_ok", C_OK), ("group_busy", C_BUSY),
                       ("group_queued", C_QUEUED), ("group_err", C_ERR)):
            self.tree.tag_configure(t, foreground=col, font=ui_font(10, True))
        sb = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self.on_click)

        # --- tasks
        p = self._panel(root, "What to do — folder by folder: render, then ZIP "
                            "(zips in the background while Blender renders the next one)")
        p.pack(side="bottom", fill="x", pady=(0, 8))
        tasks_panel = p
        r0 = ttk.Frame(p)
        r0.pack(fill="x", pady=(0, 6))
        ttk.Checkbutton(r0, text="Render (Blender) (default):", variable=self.var_render).pack(side="left")
        ttk.Radiobutton(r0, text="full sheets (default)  (name_A / _B)", value="full",
                        variable=self.var_mode, command=self._mode_changed).pack(side="left", padx=(10, 0))
        ttk.Radiobutton(r0, text="quick preview  (name_preview_A: fast render, _B: folder picture)", value="preview",
                        variable=self.var_mode, command=self._mode_changed).pack(side="left", padx=(14, 0))
        r1 = ttk.Frame(p)
        r1.pack(fill="x")
        ttk.Label(r1, text="engine:").pack(side="left", padx=(24, 0))
        self.cb_engine = ttk.Combobox(r1, textvariable=self.opt_engine.var, width=26,
                                      state="readonly", values=self.opt_engine.labels())
        self.cb_engine.pack(side="left", padx=(4, 0))
        self.cb_engine.bind("<<ComboboxSelected>>", lambda e: self._mode_changed())
        ttk.Label(r1, text="  resolution:").pack(side="left")
        self.cb_res = ttk.Combobox(r1, textvariable=self.opt_res.var, width=14, state="readonly",
                                   values=self.opt_res.labels())
        self.cb_res.pack(side="left", padx=(4, 0))
        ttk.Label(r1, text="  samples:").pack(side="left")
        self.cb_samples = ttk.Combobox(r1, textvariable=self.opt_samples.var, width=13,
                                       state="readonly", values=self.opt_samples.labels())
        self.cb_samples.pack(side="left", padx=(4, 0))
        self.chk_both = ttk.Checkbutton(r1, text="sides A + B (default)", variable=self.var_both)
        self.chk_both.pack(side="left", padx=(10, 0))
        r1b = ttk.Frame(p)
        r1b.pack(fill="x", pady=(4, 0))
        ttk.Label(r1b, text="save as:").pack(side="left", padx=(24, 0))
        ttk.Combobox(r1b, textvariable=self.opt_format.var, width=14, state="readonly",
                     values=self.opt_format.labels()).pack(side="left", padx=(4, 0))
        ttk.Label(r1b, text="(webp/png lossless, jpg smallest)",
                  style="Dim.TLabel").pack(side="left", padx=(6, 0))
        ttk.Checkbutton(r1b, text="overwrite existing images (default)",
                        variable=self.var_overwrite_png).pack(side="left", padx=(12, 0))
        ttk.Label(r1b, text="order:").pack(side="left", padx=(14, 0))
        ttk.Combobox(r1b, textvariable=self.opt_order.var, width=24, state="readonly",
                     values=self.opt_order.labels()).pack(side="left", padx=(4, 0))
        r2 = ttk.Frame(p)
        r2.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(r2, text="Pack into ZIP (default)", variable=self.var_zip).pack(side="left")
        ttk.Checkbutton(r2, text="overwrite existing ZIPs (default)",
                        variable=self.var_overwrite_zip).pack(side="left", padx=(12, 0))
        # saved settings: kept for the next start only when saved here
        ttk.Button(r2, text="Restore defaults", command=self.restore_defaults).pack(side="right")
        ttk.Button(r2, text="Save as my settings",
                   command=self.save_settings).pack(side="right", padx=(0, 6))
        self.lbl_settings = ttk.Label(r2, text="", style="Dim.TLabel")
        self.lbl_settings.pack(side="right", padx=(0, 10))
        for v in (self.var_render, self.var_mode, self.var_both, self.var_overwrite_png,
                  self.var_zip, self.var_overwrite_zip, self.opt_engine.var,
                  self.opt_res.var, self.opt_samples.var, self.opt_format.var,
                  self.opt_order.var):
            v.trace_add("write", self._settings_state)

        # --- progress
        p = self._panel(root, "Progress")
        p.pack(side="bottom", fill="x", before=tasks_panel)
        self.lbl_stage = ttk.Label(p, text="Ready.", style="Dim.TLabel")
        self.lbl_stage.pack(anchor="w")
        self.bar_total = FancyBar(p, height=28)
        self.bar_total.pack(fill="x", pady=(4, 8))
        # two bars side by side - Blender and ZIP work at the same time
        two = ttk.Frame(p)
        two.pack(fill="x")
        two.columnconfigure(0, weight=1, uniform="b")
        two.columnconfigure(1, weight=1, uniform="b")
        self.lbl_render = ttk.Label(two, text="Blender: —", style="Dim.TLabel")
        self.lbl_render.grid(row=0, column=0, sticky="w")
        self.bar_render = FancyBar(two, height=20)
        self.bar_render.grid(row=1, column=0, sticky="ew", pady=(4, 0), padx=(0, 6))
        self.lbl_zip = ttk.Label(two, text="ZIP: —", style="Dim.TLabel")
        self.lbl_zip.grid(row=0, column=1, sticky="w", padx=(6, 0))
        self.bar_zip = FancyBar(two, height=20)
        self.bar_zip.grid(row=1, column=1, sticky="ew", pady=(4, 0), padx=(6, 0))
        self.bars = (self.bar_total, self.bar_render, self.bar_zip)

        btns = ttk.Frame(p)
        btns.pack(fill="x", pady=(10, 0))
        self.btn_start = ttk.Button(btns, text="▶  Start", style="Start.TButton", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_pause = ttk.Button(btns, text="‖  Pause", command=self.toggle_pause, state="disabled")
        self.btn_pause.pack(side="left", padx=(8, 0))
        self.btn_stop = ttk.Button(btns, text="■  Stop", command=self.stop, state="disabled")
        self.btn_stop.pack(side="left", padx=(8, 0))

        # --- log in the second tab
        self.log_frame = ttk.Frame(self.tabs, padding=(12, 8))
        self.tabs.add(self.log_frame, text="  Log  ")
        self.log = tk.Text(self.log_frame, height=6, bg="#121317", fg=C_DIM,
                           insertbackground=C_TEXT, relief="flat", wrap="word",
                           font=("Consolas" if IS_WIN else "TkFixedFont", 9))
        lsb = ttk.Scrollbar(self.log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=lsb.set, state="disabled")
        self.log.tag_configure("err", foreground=C_ERR)
        self.log.tag_configure("ok", foreground=C_OK)
        self.log.tag_configure("head", foreground=C_ACCENT)
        self.log.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")

        # tabs are packed last - they only get the space that is left,
        # so in a small window the list shrinks, not the progress bars
        self.tabs.pack(fill="both", expand=True, pady=(0, 8))

    # ------------------------------------------------------- UI actions
    def _mode_changed(self):
        """Resolution, samples and A/B belong to the full sheets only."""
        full = self.var_mode.get() == "full"
        for w in (self.cb_engine, self.cb_res):
            w.configure(state="readonly" if full else "disabled")
        # samples only mean something for Cycles
        cycles = self.opt_engine.get() == "cycles"
        self.cb_samples.configure(state="readonly" if full and cycles else "disabled")
        self.chk_both.configure(state="normal" if full else "disabled")


    def pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.var_folder.get() or os.path.expanduser("~"),
                                    title="Folder with model subfolders")
        if d:
            self.var_folder.set(os.path.normpath(d))
            self.refresh()

    def pick_blender(self):
        types = [("Blender", "blender.exe"), ("All files", "*.*")] if IS_WIN else [("All files", "*")]
        f = filedialog.askopenfilename(title="Select the Blender executable", filetypes=types)
        if f:
            self.var_blender.set(os.path.normpath(f))

    def detect_blender(self):
        b = find_blender()
        if b:
            self.var_blender.set(b)
        else:
            messagebox.showwarning("Blender", "Could not find Blender automatically.\n"
                                   "Select the file manually with the “Browse…” button.")

    def refresh(self):
        folder = self.var_folder.get().strip()
        # ticks and open groups are remembered only within the same folder
        same = os.path.normcase(folder) == getattr(self, "_scanned", None)
        keep = set(self.checked) if same else None
        opened = {g for g in self.groups if self.tree.exists(g) and self.tree.item(g, "open")} \
            if same else set()
        self._scanned = os.path.normcase(folder)
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.groups.clear()
        self.checked.clear()
        if not os.path.isdir(folder):
            self.lbl_count.configure(text="")
            return
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            nodes = scan_tree(folder)
        finally:
            self.configure(cursor="")

        def add(parent_iid, nodes, in_group):
            sets = []
            for it in nodes:
                rel = it["rel"]
                if it["kind"] == "group":
                    self.tree.insert(parent_iid, "end", iid=rel, open=rel in opened,
                                     tags=("group",))
                    inner = add(rel, it["children"], True)
                    self.groups[rel] = inner
                    self.tree.item(rel, values=("%d set%s" % (len(inner), "" if len(inner) == 1 else "s"),
                                                     fmt_mb(sum(self.rows[r]["size"] for r in inner)),
                                                     fmt_tris(sum(self.rows[r]["tris"] for r in inner),
                                                              all(self.rows[r]["tris_exact"]
                                                                  for r in inner)),
                                                     "", "", "", "", ""))
                    sets += inner
                    continue
                self.rows[rel] = it
                if it["models"] == 0:
                    status = "3MF only" if it["mf3"] else "no models"
                else:
                    status = ""
                if keep is None:
                    # sets inside _ groups are work in progress - unticked by default
                    on = not in_group and it["name"].lower() not in DEFAULT_SKIP
                else:
                    on = rel in keep
                if on:
                    self.checked.add(rel)
                models = str(it["models"]) + (" +%d 3MF" % it["mf3"] if it["mf3"] else "")
                self.tree.insert(parent_iid, "end", iid=rel, values=(
                    models, fmt_mb(it["size"]),
                    fmt_tris(it["tris"], it["tris_exact"]) if it["models"] else "",
                    "✔" if it["png"] else "—", "✔" if it["prev"] else "—",
                    "✔" if it["zip"] else "—", status, ""))
                sets.append(rel)
            return sets

        add("", nodes, False)
        if self.sort_state:
            self._apply_sort()
        self._draw_checks()
        self._update_count()

    # ------------------------------------------------- sorting the list
    def sort_by(self, col):
        """Header click: sort by this column; a second click reverses it."""
        if self.sort_state and self.sort_state[0] == col:
            self.sort_state = (col, not self.sort_state[1])
        else:
            self.sort_state = (col, False)
        self._apply_sort()

    def _sort_key(self, iid, col):
        """Value to sort a row by; group rows use the totals of their sets."""
        inner = self.groups.get(iid)
        if col == "#0":
            return iid.split("/")[-1].lower()
        key = {"models": "models", "size": "size", "tris": "tris"}[col]
        return sum(self.rows[r][key] for r in inner) if inner is not None \
            else self.rows[iid][key]

    def _apply_sort(self):
        col, desc = self.sort_state

        def sort_children(parent):
            kids = list(self.tree.get_children(parent))
            # name as the second key, so equal values stay alphabetical
            kids.sort(key=lambda i: (self._sort_key(i, col), i.lower()), reverse=desc)
            for idx, iid in enumerate(kids):
                self.tree.move(iid, parent, idx)
                if iid in self.groups:
                    sort_children(iid)
        sort_children("")
        for c, title in self.sort_titles.items():
            arrow = (" ▼" if desc else " ▲") if c == col else ""
            self.tree.heading(c, text=title + arrow)

    def _visible_order(self):
        """Set rel paths in the order they are shown (after any header sort)."""
        out = []

        def walk(parent):
            for iid in self.tree.get_children(parent):
                if iid in self.groups:
                    walk(iid)
                elif iid in self.rows:
                    out.append(iid)
        walk("")
        return out

    def _draw_checks(self):
        """Tick glyphs: sets ☑ / ☐, groups ☑ all, ▣ some, ☐ none of their sets."""
        for rel, it in self.rows.items():
            self.tree.item(rel, text="%s  %s" % ("☑" if rel in self.checked else "☐", it["name"]))
        for rel, inner in self.groups.items():
            n = sum(1 for r in inner if r in self.checked)
            glyph = "☑" if inner and n == len(inner) else ("▣" if n else "☐")
            self.tree.item(rel, text="%s  %s" % (glyph, rel.split("/")[-1]))

    def _update_count(self):
        self.lbl_count.configure(text="ticked: %d / %d" % (len(self.checked), len(self.rows)))
        self._schedule_estimate()

    def on_click(self, event):
        if self.tree.identify_region(event.x, event.y) == "heading":
            return None
        # the expand arrow keeps its normal job, also while working
        if "indicator" in self.tree.identify_element(event.x, event.y):
            return None
        if self.worker:
            return "break"
        rel = self.tree.identify_row(event.y)
        if rel in self.groups:
            # a group ticks / unticks all its sets at once
            inner = self.groups[rel]
            if all(r in self.checked for r in inner):
                self.checked.difference_update(inner)
            else:
                self.checked.update(inner)
        elif rel in self.rows:
            if rel in self.checked:
                self.checked.discard(rel)
            else:
                self.checked.add(rel)
        else:
            return "break"
        self._draw_checks()
        self._update_count()
        return "break"

    def export_list(self):
        """Writes the ticked folders to a .txt file, one per line, in list order.
        Sets inside _ groups are listed under a "_Vehicles:" header line (a
        sub-group gets its full path, "_Vehicles/_Forgeworld:"), blocks are
        separated by a blank line. Only writes the file - nothing is rendered
        or zipped."""
        names = [n for n in self._visible_order() if n in self.checked]
        if not names:
            messagebox.showinfo("Export list", "Tick at least one folder.")
            return
        folder = self.var_folder.get().strip()
        path = filedialog.asksaveasfilename(
            title="Save the list of ticked folders",
            initialdir=folder if os.path.isdir(folder) else os.path.expanduser("~"),
            initialfile="selected_folders.txt", defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        # one block per group: "_Vehicles:" then its sets by name; sets outside any
        # group come as a block without a header; blank line between blocks
        # (each group once, in the order it first appears in the list)
        blocks = {}                         # group path or "" -> [set names]
        for rel in names:
            group, _, name = rel.rpartition("/")
            blocks.setdefault(group, []).append(name)
        lines = []
        for group, sets in blocks.items():
            if lines:
                lines.append("")
            if group:
                lines.append(group + ":")
            lines.extend(sets)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError as e:
            messagebox.showerror("Export list", "Could not save the list:\n%s" % e)
            return
        self.log_line("[list] %d folders saved to %s" % (len(names), path), "ok")
        messagebox.showinfo("Export list", "Saved %d folders to:\n%s" % (len(names), path))

    def select(self, mode):
        if self.worker:
            return
        self.checked.clear()
        for name, it in self.rows.items():
            if mode == "none":
                continue
            have = it["prev"] if self.var_mode.get() == "preview" else it["png"]
            if mode == "nopng" and (have or it["models"] == 0):
                continue
            if mode == "nozip" and it["zip"]:
                continue
            self.checked.add(name)
        self._draw_checks()
        self._update_count()

    def set_status(self, name, col, text):
        """col: "st_render" or "st_zip"; the row colour follows both columns"""
        if not self.tree.exists(name):
            return
        self.tree.set(name, col, text)
        both = self.tree.set(name, "st_render") + " " + self.tree.set(name, "st_zip")
        if "✖" in both:
            tag = "err"
        elif "…" in both:
            tag = "busy"
            if col == "st_render":
                self.tree.see(name)
        elif "queued" in both:              # also: rendered, ZIP still waiting
            tag = "queued"
        elif "✔" in both or "already exists" in both:
            tag = "ok"
        else:
            tag = None
        self.tree.item(name, tags=(tag,) if tag else ())
        self._colour_groups(name)

    def _colour_groups(self, rel):
        """Colours the group rows above a set: red if any of their sets had an
        error, orange while one is being worked on, yellow while some are still
        queued, green when all that were worked on are done; plain when none of
        their sets has a status yet."""
        parts = rel.split("/")
        for i in range(len(parts) - 1, 0, -1):
            group = "/".join(parts[:i])
            if group not in self.groups or not self.tree.exists(group):
                continue
            sets = [r for r in self.groups[group] if self.tree.exists(r)]
            tags = {t for r in sets for t in self.tree.item(r, "tags")}
            if "err" in tags:
                tag = "group_err"
            elif "busy" in tags:
                tag = "group_busy"
            elif "queued" in tags:
                tag = "group_queued"
            elif "ok" in tags:
                tag = "group_ok"
            else:
                tag = "group"
            self.tree.item(group, tags=(tag,))

    def log_line(self, text, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag)
        # cap the log length
        if int(self.log.index("end-1c").split(".")[0]) > 5000:
            self.log.delete("1.0", "1000.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _save(self):
        """Remembers the paths automatically. Options are only kept when the user
        presses "Save as my settings" (they live under cfg["settings"])."""
        for k in DEFAULTS:                  # old versions auto-saved the options
            self.cfg.pop(k, None)
        self.cfg.update({
            "folder": self.var_folder.get(),
            "blender": self.var_blender.get(),
        })
        save_config(self.cfg)

    # ---------------------------------------------------- saved settings
    def _current_settings(self):
        return {
            "do_render": self.var_render.get(),
            "render_mode": self.var_mode.get(),
            "engine": self.opt_engine.get(),
            "res": self.opt_res.get(),
            "samples": self.opt_samples.get(),
            "both_sides": self.var_both.get(),
            "image_format": self.opt_format.get(),
            "overwrite_png": self.var_overwrite_png.get(),
            "do_zip": self.var_zip.get(),
            "overwrite_zip": self.var_overwrite_zip.get(),
            "order": self.opt_order.get(),
        }

    def _saved_settings(self):
        saved = self.cfg.get("settings")
        if not isinstance(saved, dict):
            return None
        out = dict(DEFAULTS)
        for k, v in saved.items():
            if k in out and (k not in CHOICES or v in CHOICES[k]):
                out[k] = v
        return out

    def _apply_settings(self, st):
        self.var_render.set(st["do_render"])
        self.var_mode.set(st["render_mode"])
        self.opt_engine.set(st["engine"])
        self.opt_res.set(st["res"])
        self.opt_samples.set(st["samples"])
        self.var_both.set(st["both_sides"])
        self.opt_format.set(st["image_format"])
        self.var_overwrite_png.set(st["overwrite_png"])
        self.var_zip.set(st["do_zip"])
        self.var_overwrite_zip.set(st["overwrite_zip"])
        self.opt_order.set(st["order"])
        if hasattr(self, "cb_engine"):
            self._mode_changed()

    def save_settings(self):
        self.cfg["settings"] = self._current_settings()
        self._save()
        self._settings_state()

    def restore_defaults(self):
        self._apply_settings(DEFAULTS)
        self._settings_state()

    def _settings_state(self, *_):
        """Shows whether the options are the defaults, the saved ones or changed."""
        if not hasattr(self, "lbl_settings"):
            return
        cur = self._current_settings()
        saved = self._saved_settings()
        if saved is not None and cur == saved:
            text = "using: my saved settings" + (" (= defaults)" if cur == DEFAULTS else "")
        elif cur == DEFAULTS:
            text = "using: defaults"
        else:
            text = "changed - not saved"
        self.lbl_settings.configure(text=text)
        self._schedule_estimate()

    # ------------------------------------------------ plan and estimate
    def _plan(self):
        """What Start would do with the current ticks and options: the ticked
        sets in processing order, which of them Blender renders, which keep
        their existing images and which are empty."""
        folder = self.var_folder.get().strip()
        do_render = self.var_render.get()
        names = [n for n in self.rows if n in self.checked]  # same order as the list
        # processing order (render and ZIP follow it); the sort is stable, so sets
        # of equal size stay alphabetical
        if self.opt_order.get() == "smallest":
            names.sort(key=lambda n: self.rows[n]["size"])
        elif self.opt_order.get() == "largest":
            names.sort(key=lambda n: -self.rows[n]["size"])
        # empty folders (no files at all) are neither rendered nor zipped; checked
        # again now, the list may be older than the folders
        empty = {n for n in names
                 if not has_files(os.path.join(folder, *n.split("/")))}
        render_names = [n for n in names if self.rows[n]["models"] > 0 and n not in empty]
        # without "overwrite existing images" a folder that already has its sheet(s)
        # is not sent to Blender at all - no import, no render (it is still zipped)
        png_kept = []
        if do_render and not self.var_overwrite_png.get():
            both = self.var_both.get()
            png_kept = [n for n in render_names
                        if self._has_png(folder, n, both, self.var_mode.get())]
            render_names = [n for n in render_names if n not in png_kept]
        return {"folder": folder, "names": names, "empty": empty,
                "render": render_names if do_render else [], "png_kept": png_kept,
                "zip": names if self.var_zip.get() else []}

    def _render_key(self, res=None):
        return render_key(self.var_mode.get(), self.opt_engine.get(),
                          res or self.opt_res.get(), 2 if self.var_both.get() else 1,
                          self.opt_samples.get())

    def _estimate(self, plan):
        """Predicted seconds per set and in total, for a plan from _plan()."""
        model = TimeModel(self.history)
        key = self._render_key()
        pred_r = {n: model.render(key, self.rows[n]["tris"] / 1e6) for n in plan["render"]}
        pred_z = {}
        for n in plan["zip"]:
            if n in plan["empty"]:
                continue
            if not self.var_overwrite_zip.get() and self.rows[n]["zip"]:
                continue                    # kept as it is - takes no time
            pred_z[n] = model.zip(self.rows[n]["size"] / 1e6)
        # the ZIP thread first gets the sets Blender does not render, then the
        # rendered ones as Blender finishes them
        zip_order = [n for n in plan["zip"] if n not in pred_r] + \
                    [n for n in plan["render"] if n in plan["zip"]]
        total = simulate([(n, pred_r[n]) for n in plan["render"]],
                         [(n, pred_z.get(n, 0.0)) for n in zip_order], model.startup)
        learned = (not pred_r or model.learned(key)) and (not pred_z or model.zip_learned)
        return {"key": key, "pred_r": pred_r, "pred_z": pred_z, "zip_order": zip_order,
                "startup": model.startup, "total": total, "learned": learned}

    def _memory_need(self, rel):
        engine = "workbench" if self.var_mode.get() == "preview" else self.opt_engine.get()
        ram, vram = MEM_PER_TRI.get(engine, MEM_PER_TRI["workbench"])
        tris = self.rows[rel]["tris"]
        return tris * ram, tris * vram

    def _too_big(self, rel):
        ram, vram = self._memory_need(rel)
        return bool(self.ram and ram > MEM_WARN * self.ram or
                    self.vram and vram > MEM_WARN * self.vram)

    def _memory_warnings(self, names):
        """[(set, RAM bytes, VRAM bytes)] for the sets that may not fit."""
        return [(n,) + self._memory_need(n) for n in names if self._too_big(n)]

    def _schedule_estimate(self):
        if getattr(self, "_est_after", None):
            self.after_cancel(self._est_after)
        self._est_after = self.after(150, self._show_estimate)

    def _show_estimate(self):
        """Before Start: what the ticked sets will take, shown under Progress;
        sets that may not fit in memory get a warning sign in the list."""
        self._est_after = None
        if not hasattr(self, "lbl_stage") or self.worker:
            return
        render_on = self.var_render.get()
        for rel, it in self.rows.items():
            if self.tree.exists(rel) and it["models"]:
                mark = "⚠ " if render_on and self._too_big(rel) else ""
                self.tree.set(rel, "tris", mark + fmt_tris(it["tris"], it["tris_exact"]))
        if not self.checked or not (render_on or self.var_zip.get()):
            self.lbl_stage.configure(text="Ready.")
            return
        plan = self._plan()
        est = self._estimate(plan)
        names = plan["names"]
        size = sum(self.rows[n]["size"] for n in names)
        tris = sum(self.rows[n]["tris"] for n in names)
        txt = "Ready   ·   %d set%s   ·   %s   ·   %s triangles   ·   estimated about %s" % (
            len(names), "" if len(names) == 1 else "s", fmt_gb(size), fmt_tris(tris),
            fmt_time(est["total"]))
        if not est["learned"]:
            txt += "  (rough - learns from your runs)"
        self.lbl_stage.configure(text=txt)

    def _record(self, kind, name, data):
        """A timing from the worker: kept for the next estimates and used to
        correct the estimate of this run."""
        e = self.est
        if kind == "s":
            rec = {"type": "start", "secs": round(data, 2)}
            if e:
                e["started"] = True
        elif kind == "r":
            imp, ren, res_used = data
            it = self.rows.get(name)
            if not it or not e:
                return
            key = self._key_used(e["key"], res_used)
            rec = {"type": "render", "key": key, "key_req": e["key"],
                   "mtris": round(it["tris"] / 1e6, 4), "mb": round(it["size"] / 1e6, 2),
                   "import": round(imp, 2), "render": round(ren, 2)}
            if name in e["pred_r"]:
                e["f_r"][0] += imp + ren
                e["f_r"][1] += e["pred_r"][name]
        else:
            it = self.rows.get(name)
            if not it or not e:
                return
            rec = {"type": "zip", "mb": round(it["size"] / 1e6, 2), "secs": round(data, 2)}
            if name in e["pred_z"]:
                e["f_z"][0] += data
                e["f_z"][1] += e["pred_z"][name]
        rec["t"] = int(time.time())
        self.history.append(rec)
        del self.history[:-HISTORY_MAX]
        save_history(self.history)

    @staticmethod
    def _key_used(key, res_used):
        """The requested key with "auto" replaced by the resolution it picked."""
        p = key.split("/")
        if len(p) > 1 and p[1] == "auto" and res_used:
            p[1] = str(res_used)
        return "/".join(p)

    def _remaining(self):
        """Seconds left in the running job: the predicted time of what is not
        done yet, corrected by how this run compares with the prediction so
        far, with Blender and ZIP running side by side."""
        e = self.est
        now = self._active_time()

        def factor(f, prior):
            return min(4.0, max(0.25, (f[0] + prior) / (f[1] + prior)))
        fr, fz = factor(e["f_r"], 60.0), factor(e["f_z"], 20.0)
        r_items = []
        for n in e["render"]:
            if n in e["r_done"]:
                continue
            p = e["pred_r"].get(n, 0.0) * fr
            if e["r_cur"] and e["r_cur"][0] == n:
                p = time_left(p, now - e["r_cur"][1], self.parts[n]["r"])
            r_items.append((n, p))
        z_items = []
        for n in e["zip_order"]:
            if n in e["z_done"] or n not in e["zip"]:
                continue
            p = e["pred_z"].get(n, 0.0) * fz
            if e["z_cur"] and e["z_cur"][0] == n:
                p = time_left(p, now - e["z_cur"][1], self.parts[n]["z"])
            z_items.append((n, p))
        startup = 0.0 if e["started"] else max(0.0, e["startup"] - now)
        return simulate(r_items, z_items, startup)

    # -------------------------------------------------------- start/stop
    def start(self):
        if self.worker:
            return
        folder = self.var_folder.get().strip()
        if not os.path.isdir(folder):
            messagebox.showerror("Folder", "Select an existing models folder.")
            return
        do_render, do_zip = self.var_render.get(), self.var_zip.get()
        if not (do_render or do_zip):
            messagebox.showinfo("Nothing to do", "Tick render, ZIP or both.")
            return
        plan = self._plan()
        names, empty = plan["names"], plan["empty"]
        render_names, png_kept = plan["render"], plan["png_kept"]
        if not names:
            messagebox.showinfo("Nothing to do", "Tick at least one folder.")
            return
        heavy = self._memory_warnings(render_names) if do_render else []
        if heavy:
            lines = ["%s: %s triangles, needs about %s RAM + %s VRAM" % (
                n, fmt_tris(self.rows[n]["tris"], self.rows[n]["tris_exact"]),
                fmt_gb(ram), fmt_gb(vram)) for n, ram, vram in heavy[:8]]
            if len(heavy) > 8:
                lines.append("… and %d more" % (len(heavy) - 8))
            have = "This PC: %s RAM%s." % (
                fmt_gb(self.ram) if self.ram else "unknown",
                ", %s VRAM" % fmt_gb(self.vram) if self.vram else "")
            if not messagebox.askyesno(
                    "Big sets",
                    "These sets may need more memory than this PC has:\n\n%s\n\n%s\n"
                    "Blender may crash on them; the app then retries once and skips "
                    "the set.\n\nStart anyway?" % ("\n".join(lines), have),
                    icon="warning"):
                return
        blender = self.var_blender.get().strip()
        if do_render and render_names and not os.path.isfile(blender):
            messagebox.showerror("Blender", "Blender is not at the given path.\n"
                                 "Select it manually or click “Detect”.")
            return
        if do_render and not os.path.isfile(RENDER_SCRIPT):
            messagebox.showerror("Missing file", "Could not find render_grid.py next to the app:\n"
                                 + RENDER_SCRIPT)
            return
        self._save()

        job = {
            "folder": folder,
            "blender": blender,
            "render": render_names if do_render else [],
            "zip": names if do_zip else [],
            "overwrite_zip": self.var_overwrite_zip.get(),
            "res": self.opt_res.get(),
            "samples": self.opt_samples.get(),
            "both": self.var_both.get(),
            "mode": self.var_mode.get(),
            "engine": self.opt_engine.get(),
            "format": self.opt_format.get(),
        }
        for n in names:
            if n in job["render"]:
                self.set_status(n, "st_render", "queued")
            elif n in png_kept:
                self.set_status(n, "st_render", "already exists")
            elif do_render:
                self.set_status(n, "st_render", "— empty folder" if n in empty
                                else "— no models")
            self.set_status(n, "st_zip", "queued" if do_zip else "")
        # time estimate and overall progress: every set weighs as much as the
        # time it is expected to take (render and ZIP separately)
        est = self._estimate(plan)
        self.est = dict(est, r_done=set(), z_done=set(), r_cur=None, z_cur=None,
                        f_r=[0.0, 0.0], f_z=[0.0, 0.0], started=False,
                        render=job["render"], zip=job["zip"])
        self.parts = {}
        for n in names:
            self.parts[n] = {"w_r": est["pred_r"].get(n, 0.0) if n in job["render"] else 0.0,
                             "w_z": est["pred_z"].get(n, 0.0) if n in job["zip"] else 0.0,
                             "r": 0.0, "z": 0.0}
        self.log_line("Estimate: about %s%s" % (
            fmt_time(est["total"]), "" if est["learned"] else
            " (rough - the estimate learns from the runs on this PC)"), "head")
        self.png_kept = len(png_kept)
        self.t0 = time.time()
        self.cancel.clear()
        self.running.set()
        self.pause_t0 = None
        self.paused_total = 0.0
        self.btn_start.configure(state="disabled")
        self.btn_pause.configure(state="normal", text="‖  Pause")
        self.btn_stop.configure(state="normal")
        for b in self.bars:
            b.error = False
            b.running = True
            b.set(0, "")
        if job["render"]:
            self.lbl_render.configure(text="Blender: —")
        else:
            self.lbl_render.configure(text="Blender: nothing to render" if do_render else "Blender: off")
        self.lbl_zip.configure(text="ZIP: —" if job["zip"] else "ZIP: off")
        self.worker = threading.Thread(target=self._run, args=(job,), daemon=True)
        self.worker.start()

    def toggle_pause(self):
        if not self.worker:
            return
        if self.running.is_set():
            self.running.clear()
            self.pause_t0 = time.time()
            suspend_process(self.proc, True)
            self.btn_pause.configure(text="▶  Resume")
            self.lbl_stage.configure(text="Paused")
            for b in self.bars:
                b.running = False
                b.set(b.value, "paused" if b is not self.bar_total else
                      "Paused  ·  %d%%" % round(b.value * 100))
            self.log_line("═══ Paused ═══", "head")
        else:
            self._resume()
            self.log_line("═══ Resumed ═══", "head")

    def _resume(self):
        if self.pause_t0 is not None:
            self.paused_total += time.time() - self.pause_t0
            self.pause_t0 = None
        suspend_process(self.proc, False)
        self.running.set()
        self.btn_pause.configure(text="‖  Pause")
        for b in self.bars:
            b.running = True

    def _active_time(self):
        """Seconds of this run without the paused time."""
        paused = self.paused_total + (time.time() - self.pause_t0 if self.pause_t0 else 0.0)
        return time.time() - self.t0 - paused

    def stop(self):
        if not self.worker:
            return
        self.cancel.set()
        # a frozen process would never handle the terminate - thaw it first
        if not self.running.is_set():
            self._resume()
        self.btn_pause.configure(state="disabled")
        self.btn_stop.configure(state="disabled")
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
            # Blender busy in a long GPU call may ignore the polite request
            self.after(5000, lambda: p.poll() is None and p.kill())
        self.lbl_stage.configure(text="Stopping…")

    def on_close(self):
        if self.worker:
            if not messagebox.askyesno("Work in progress", "Work is still running. Stop and close?"):
                return
            self.stop()
            # do not leave before Blender is really gone and the ZIP thread has
            # removed its unfinished .part file (both take a few seconds at most)
            self.lbl_stage.configure(text="Closing…")
            self.update_idletasks()
            end_process(self.proc)
            if self.worker:
                self.worker.join(15)
        self._save()
        self.destroy()

    # ------------------------------------------ worker threads (background)
    def emit(self, *ev):
        self.events.put(ev)

    def _run(self, job):
        """Pipeline: Blender renders folders one by one, and every finished
        folder goes straight to the ZIP queue. Zipping runs in a separate
        thread, so folder 1 is zipped while Blender already renders folder 2."""
        results = {"render": [0, 0], "zip": [0, 0, 0, 0]}   # zip: ok, exists, err, empty
        t0 = time.time()
        zip_q = queue.Queue()
        zipper = None
        sent = set()

        def to_zip(name):
            self.emit("est", "rd", name, 0)
            if name in job["zip"] and name not in sent:
                sent.add(name)
                zip_q.put(name)

        if job["zip"]:
            zipper = threading.Thread(target=self._zip_worker,
                                      args=(job, zip_q, results["zip"]), daemon=True)
            zipper.start()
        try:
            # folders Blender does not render (no models / render off)
            # have nothing to wait for - straight to zipping
            for n in job["zip"]:
                if n not in job["render"]:
                    to_zip(n)
            if job["render"]:
                self._run_render(job, results["render"], to_zip)
            # Blender finished (or crashed) - the rest goes to ZIP anyway
            if not self.cancel.is_set():
                for n in job["zip"]:
                    to_zip(n)
        except Exception as e:
            self.emit("log", "!!! Error: %s" % e, "err")
        if zipper:
            zip_q.put(None)         # end of queue
            zipper.join()
        self.emit("finished", results, time.time() - t0, self.cancel.is_set(),
                  bool(job["render"]), bool(job["zip"]))

    def _run_render(self, job, res, on_done):
        """Runs Blender on the sets; if Blender dies, starts a fresh one for the
        set it died on and the rest. A set that crashes Blender twice is marked
        and skipped, so one bad set cannot stop the whole run."""
        names = list(job["render"])
        base = [job["blender"], "--background", "--python", RENDER_SCRIPT, "--",
                "--folder", job["folder"]]
        base += ["--format", job["format"]]
        if job["mode"] == "preview":
            base.append("--preview")
        else:
            base += ["--res", job["res"], "--samples", job["samples"], "--engine", job["engine"]]
            if not job["both"]:
                base.append("--one-side")

        flags = 0x08000000 if IS_WIN else 0     # CREATE_NO_WINDOW - no black console window
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        t_start = time.time() - 2
        done = set()            # sets finished (ok, error or skipped) in any Blender run
        crashes = {}            # set -> how many times Blender died on it
        idle_runs = 0           # Blender runs that ended without any progress
        remaining = names
        while remaining and not self.cancel.is_set():
            cmd = list(base)
            for n in remaining:
                cmd += ["--only", n]
            self.emit("log", "> " + " ".join('"%s"' % c if " " in c else c for c in cmd), "head")
            self.running.wait()     # pressed Pause before Blender even started
            if self.cancel.is_set():
                return
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         cwd=job["folder"], creationflags=flags, env=env,
                                         **self.guard.popen_kwargs())
            self.guard.adopt(self.proc)
            t_popen = self._active_time()
            if not self.running.is_set():
                suspend_process(self.proc, True)    # Pause pressed while it was starting
            try:
                finished, died_on, code = self._read_blender(
                    job, res, on_done, remaining, t_start, len(done), len(names), t_popen)
            finally:
                # whatever happened (also an exception while reading its output),
                # Blender must not outlive this run
                end_process(self.proc)
                self.proc = None
            if self.cancel.is_set():
                return
            done |= finished
            remaining = [n for n in remaining if n not in done]
            if not remaining:
                break
            # Blender ended before all sets were done: it crashed or was killed
            self.emit("log", "!!! Blender stopped before finishing all sets", "err")
            if died_on:
                crashes[died_on] = crashes.get(died_on, 0) + 1
                if crashes[died_on] >= 2:
                    res[1] += 1
                    done.add(died_on)
                    remaining.remove(died_on)
                    self.emit("status", died_on, "st_render", "✖ crashed Blender twice")
                    self.emit("log", "!!! %s crashed Blender twice - skipped" % died_on, "err")
                    on_done(died_on)            # still zipped
                else:
                    self.emit("status", died_on, "st_render", "↻ retrying… (Blender crashed)")
            idle_runs = idle_runs + 1 if not finished and not died_on else 0
            if idle_runs >= 2:
                # Blender dies before it even starts a set - retrying will not help
                self.emit("log", "!!! Blender keeps stopping before it starts - giving up", "err")
                break
            if remaining:
                self.emit("log", "↻ starting a fresh Blender for the %d remaining set(s)"
                          % len(remaining), "head")
        if not self.cancel.is_set():
            for n in remaining:
                if n not in done:
                    res[1] += 1
                    self.emit("status", n, "st_render", "✖ not rendered")
        self.emit("prog", "r", None, 1.0, "Blender: finished", "")

    def _read_blender(self, job, res, on_done, names, t_start, offset, grand_total,
                      t_popen=None):
        """Reads one Blender run. Returns (sets finished in this run, the set it
        was working on when it ended early or None, exit code)."""
        total = len(names)
        sides = 2 if job["both"] and job["mode"] == "full" else 1
        preview = job["mode"] == "preview"
        picture = {}            # preview mode: set -> "ok" / "none" / "fail" for preview B
        idx = 0                 # which folder (1..total)
        cur = None
        imp = 0.0               # import progress 0..1
        rend = -1               # which render in the folder (0 = A, 1 = B)
        samp = 0.0
        finished = set()        # sets the script reported as done (ok or fail)
        t_folder = t_render = None  # when the current set started / its first render
        res_used = None             # resolution picked by "auto"

        def push():
            if not cur:
                return
            if rend < 0:
                frac = 0.2 * imp
                txt = "importing models"
            else:
                frac = 0.2 + 0.8 * (rend + samp) / sides
                side = ("side A" if rend == 0 else "side B") if sides == 2 else "render"
                txt = "%s — %d%%" % (side, samp * 100)
            self.emit("prog", "r", cur, frac,
                      "Blender [%d/%d]: %s" % (offset + idx, grand_total, cur), txt)

        for raw in self.proc.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line.startswith("@@ "):
                parts = line[3:].split(" ", 2)
                kind = parts[0]
                try:
                    num = [int(p) for p in parts[1:3] if p.isdigit()]
                    if kind in ("TOTAL", "FOLDER") and not num or kind == "IMPORT" and len(num) < 2:
                        raise ValueError
                except ValueError:
                    self.emit("log", "[?] unreadable progress line: " + line, "err")
                    continue
                if kind == "TOTAL":
                    total = int(parts[1])
                elif kind == "FOLDER":
                    idx = int(parts[1])
                    cur = parts[2] if len(parts) > 2 else "?"
                    imp, rend, samp = 0.0, -1, 0.0
                    t_folder, t_render, res_used = self._active_time(), None, None
                    if t_popen is not None:     # Blender start-up, once per run
                        self.emit("timing", "s", None, t_folder - t_popen)
                        t_popen = None
                    self.emit("est", "rs", cur, t_folder)
                    self.emit("status", cur, "st_render", "rendering…")
                    self.emit("log", "── Blender [%d/%d] %s" % (offset + idx, grand_total, cur), "head")
                elif kind == "IMPORT":
                    imp = int(parts[1]) / max(1, int(parts[2]))
                elif kind == "RENDER":
                    if t_render is None:
                        t_render = self._active_time()
                    rend += 1
                    samp = 0.0
                elif kind == "SKIP":
                    # the script did not even start this set - say why
                    name = parts[2] if len(parts) > 2 else "?"
                    why = {"missing": "folder not found", "nomodels": "no model files",
                           "error": "could not read folder"}.get(parts[1], parts[1])
                    finished.add(name)
                    res[1] += 1
                    self.emit("status", name, "st_render", "✖ " + why)
                    on_done(name)       # still zipped, like a set that failed to render
                    continue
                elif kind == "IMAGE":
                    picture[parts[2] if len(parts) > 2 else cur] = parts[1]
                elif kind == "DONE":
                    name = parts[2] if len(parts) > 2 else cur
                    finished.add(name)
                    # "ok" from the script is not enough - main() returns without
                    # rendering when nothing was imported; a fresh PNG on disk counts
                    ok = parts[1] == "ok" and self._fresh_png(job["folder"], name, t_start,
                                                              "." + job["format"],
                                                              job["mode"])
                    res[0 if ok else 1] += 1
                    if ok and t_folder is not None and t_render is not None:
                        now = self._active_time()
                        self.emit("timing", "r", name, (t_render - t_folder, now - t_render,
                                                        res_used))
                    if ok and preview:
                        text = {"ok": "✔ preview A + B", "none": "✔ preview A (no picture)",
                                "fail": "✔ preview A, ✖ B"}.get(picture.get(name), "✔ preview A")
                    else:
                        text = "✔ done" if ok else "✖ error"
                    self.emit("status", name, "st_render", text)
                    self.emit("rowflag", name, "prev" if preview else "png", ok)
                    self.emit("prog", "r", name, 1.0, "Blender: waiting for the next one", "")
                    cur = None
                    on_done(name)
                push()
                continue
            m = SAMPLE_RE.search(line)
            if m:
                s = int(m.group(1)) / max(1, int(m.group(2)))
                t = TILES_RE.search(line)
                if t:
                    s = (int(t.group(1)) + s) / max(1, int(t.group(2)))
                # never backwards (adaptive sampling / new tile)
                samp = max(samp, min(1.0, s))
                push()
                continue
            m = AUTO_RES_RE.search(line)
            if m:
                res_used = m.group(1)
            if line.startswith("Fra:"):
                continue        # Blender noise (memory, time) - keep it out of the log
            if line.strip():
                tag = "err" if ("ERROR" in line or "Error" in line or "!!!" in line) else None
                self.emit("log", line, tag)
        code = self.proc.wait()
        if code != 0 and not self.cancel.is_set():
            self.emit("log", "!!! Blender exited: %s" % describe_exit(code), "err")
        return finished, cur, code

    @staticmethod
    def _has_png(root, rel, both, mode="full"):
        """True when the set already has its sheet(s), in any of the image
        formats: name_A + name_B for A + B, or name for one side; in preview
        mode name_preview_A (preview B depends on a picture being there)."""
        parent, name = split_rel(root, rel)

        def has(suffix):
            return any(os.path.isfile(os.path.join(parent, name + suffix + ext))
                       for ext in SHEET_EXTS)
        if mode == "preview":
            return has("_preview_A")
        if both:
            return has("_A") and has("_B")
        return has("")

    @staticmethod
    def _fresh_png(root, rel, since, ext=".png", mode="full"):
        """A sheet in the format just rendered, written during this run."""
        parent, name = split_rel(root, rel)
        for suf in (("_preview_A",) if mode == "preview" else ("_A", "")):
            p = os.path.join(parent, name + suf + ext)
            if os.path.isfile(p) and os.path.getmtime(p) >= since:
                return True
        return False

    def _wait_if_paused(self):
        """Blocks a worker thread while paused (Stop also wakes it)."""
        while not self.running.is_set() and not self.cancel.is_set():
            self.running.wait(0.2)

    def _zip_worker(self, job, zip_q, res):
        """Separate thread: zips folders in the order Blender hands them over."""
        root = job["folder"]
        total = len(job["zip"])
        k = 0
        prev = None
        while True:
            if prev is not None:            # the one before is finished (any outcome)
                self.emit("est", "zd", prev, 0)
            self.emit("prog", "z", None, 0.0, "ZIP: waiting for a folder from Blender", "")
            name = prev = zip_q.get()
            if name is None:
                break
            self._wait_if_paused()
            k += 1
            if self.cancel.is_set():
                continue
            label = "ZIP [%d/%d]: %s" % (k, total, name)
            parent, base = split_rel(root, name)       # name is the set's rel path
            dst = os.path.join(parent, base + ".zip")
            if not has_files(os.path.join(parent, base)):
                res[3] += 1             # nothing to pack - no empty archive
                self.emit("status", name, "st_zip", "— empty folder")
                self.emit("prog", "z", name, 1.0, label, "empty folder, skipped")
                self.emit("log", "[=] not zipped, the folder has no files: %s" % name)
                continue
            if os.path.exists(dst) and not job["overwrite_zip"]:
                res[1] += 1
                self.emit("status", name, "st_zip", "already exists")
                self.emit("prog", "z", name, 1.0, label, "already exists")
                self.emit("log", "[=] ZIP already exists: %s.zip" % name)
                continue
            self.emit("status", name, "st_zip", "zipping…")
            self.emit("log", "[+] zipping: %s" % name)
            t_zip = self._active_time()
            self.emit("est", "zs", name, t_zip)
            try:
                done = self._zip_one(parent, name, os.path.join(parent, base), dst, label)
            except Exception as e:
                done = False
                self.emit("log", "    [ERROR] %s: %s" % (name, e), "err")
            if done:
                self.emit("timing", "z", name, self._active_time() - t_zip)
                res[0] += 1
                self.emit("status", name, "st_zip", "✔ done")
                self.emit("rowflag", name, "zip", True)
            elif self.cancel.is_set():
                self.emit("status", name, "st_zip", "stopped")
            else:
                res[2] += 1
                self.emit("status", name, "st_zip", "✖ error")
        self.emit("prog", "z", None, 1.0, "ZIP: finished", "")

    def _zip_one(self, parent, name, src, dst, label):
        # file list with sizes - progress is counted in bytes
        entries = []
        for root, dirs, files in os.walk(src):
            dirs.sort()
            rel_root = os.path.relpath(root, parent)
            if not files and not dirs:
                entries.append((root, rel_root + "/", 0, True))
            for f in sorted(files):
                full = os.path.join(root, f)
                try:
                    size = os.path.getsize(full)
                except OSError:
                    size = 0
                entries.append((full, os.path.join(rel_root, f), size, False))
        total_bytes = sum(e[2] for e in entries) or 1
        done_bytes = 0
        last = 0.0
        tmp = dst + ".part"
        try:
            # the archive holds a "name/..." folder - same as tar / 7-Zip in __ZIP.bat
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=5,
                                 allowZip64=True) as zf:
                for full, arc, size, is_dir in entries:
                    if self.cancel.is_set():
                        raise InterruptedError
                    arc = arc.replace(os.sep, "/")
                    if is_dir:
                        zf.writestr(arc, b"")
                        continue
                    zi = zipfile.ZipInfo.from_file(full, arc, strict_timestamps=False)
                    zi.compress_type = zipfile.ZIP_DEFLATED
                    with open(full, "rb") as fin, \
                            zf.open(zi, "w", force_zip64=size > 0x7FFFFFFF) as fout:
                        while True:
                            chunk = fin.read(1 << 20)
                            if not chunk:
                                break
                            self._wait_if_paused()
                            fout.write(chunk)
                            done_bytes += len(chunk)
                            now = time.time()
                            if now - last > 0.1:
                                last = now
                                frac = done_bytes / total_bytes
                                self.emit("prog", "z", name, frac, label, "%d%% — %.0f / %.0f MB" % (
                                    frac * 100, done_bytes / 1e6, total_bytes / 1e6))
                            if self.cancel.is_set():
                                raise InterruptedError
            os.replace(tmp, dst)
            self.emit("prog", "z", name, 1.0, label, "done")
            return True
        except InterruptedError:
            return False
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    # ------------------------------------ receiving events in the UI thread
    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                self._handle(ev)
        except queue.Empty:
            pass
        self._update_eta()
        self.after(80, self._poll)

    def _overall(self):
        """(overall fraction, how many folders are fully done)"""
        if not self.parts:
            return 0.0, 0
        frac = done = 0
        weight = 0.0
        for p in self.parts.values():
            w = p["w_r"] + p["w_z"]
            f = p["w_r"] * p["r"] + p["w_z"] * p["z"]
            frac += f
            weight += w
            done += f >= 0.999 * w
        return (frac / weight if weight else 1.0), done

    def _handle(self, ev):
        kind = ev[0]
        if kind == "log":
            self.log_line(ev[1], ev[2] if len(ev) > 2 else None)
        elif kind == "prog":
            _, which, name, frac, label, txt = ev
            paused = not self.running.is_set()
            if paused:
                txt = "paused"      # lines that were already on their way when Pause was hit
            if which == "r":
                self.lbl_render.configure(text=label)
                self.bar_render.set(frac if name else 0, txt)
                if not name:
                    self.bar_render.running = False
            else:
                self.lbl_zip.configure(text=label)
                self.bar_zip.set(frac if name else 0, txt)
            if name in self.parts:
                self.parts[name][which] = max(self.parts[name][which], frac)
                total, done = self._overall()
                self.bar_total.set(total, "%s%d / %d folders done  ·  %d%%" % (
                    "Paused  ·  " if paused else "", done, len(self.parts), round(total * 100)))
        elif kind == "status":
            self.set_status(ev[1], ev[2], ev[3])
        elif kind == "rowflag":
            _, name, col, val = ev
            if val and name in self.rows:
                self.rows[name][col] = True
                self.tree.set(name, col, "✔")
        elif kind == "finished":
            self._finished(*ev[1:])
        elif kind == "est":
            _, what, name, t = ev
            e = self.est
            if not e:
                return
            if what == "rs":
                e["started"] = True
                e["r_cur"] = (name, t)
            elif what == "rd":
                e["r_done"].add(name)
            elif what == "zs":
                e["z_cur"] = (name, t)
            elif what == "zd":
                e["z_done"].add(name)
        elif kind == "timing":
            self._record(ev[1], ev[2], ev[3])
        elif kind == "vram":
            self.vram = ev[1]
            self._schedule_estimate()

    def _update_eta(self):
        if not self.worker or not self.running.is_set() or self.cancel.is_set():
            return
        el = self._active_time()
        txt = "Working   ·   elapsed %s" % fmt_time(el)
        if self.est:
            txt += "   ·   about %s left" % fmt_time(self._remaining())
        self.lbl_stage.configure(text=txt)

    def _finished(self, results, elapsed, cancelled, did_render, did_zip):
        self.worker = None
        elapsed = self._active_time()       # wall time minus pauses
        self.running.set()
        self.pause_t0 = None
        self.btn_pause.configure(state="disabled", text="‖  Pause")
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        for b in self.bars:
            b.running = False
        for n in self.rows:
            for col in ("st_render", "st_zip"):
                text = self.tree.set(n, col)
                if text == "queued" or "…" in text:
                    self.set_status(n, col, "stopped")
        parts = []
        r, z = results["render"], results["zip"]
        if did_render or self.png_kept:
            parts.append("render: %d ok%s%s" % (
                r[0], ", %d skipped (image exists)" % self.png_kept if self.png_kept else "",
                ", %d errors" % r[1] if r[1] else ""))
        if did_zip:
            parts.append("ZIP: %d zipped, %d skipped%s%s" % (
                z[0], z[1], ", %d empty (not zipped)" % z[3] if z[3] else "",
                ", %d errors" % z[2] if z[2] else ""))
        summary = " · ".join(parts)
        errors = r[1] + z[2]
        if cancelled:
            head = "Stopped"
            self.bar_total.error = True
        elif errors:
            head = "Finished with errors"
            self.bar_total.error = True
        else:
            head = "Finished"
            self.bar_total.value = 1.0
        self.bar_total.set(self.bar_total.value, "%s — %s" % (head, summary))
        self.lbl_stage.configure(text="%s in %s" % (head, fmt_time(elapsed)))
        self.log_line("═══ %s (%s): %s ═══" % (head, fmt_time(elapsed), summary),
                      "err" if errors or cancelled else "ok")
        if self.est and not cancelled:
            self.log_line("Estimated at the start: %s, took: %s" % (
                fmt_time(self.est["total"]), fmt_time(elapsed)), "head")
        self.est = None
        self.bell()


def main():
    if IS_WIN:
        # own taskbar identity, otherwise running from source shows the Python icon
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass
    install_desktop_entry()
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
