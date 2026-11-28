"""
Window Tiler LIVE - tile windows on a chosen monitor, then drag the grid
dividers to resize rows and columns in real time (Windows only).

Run:  python window_tiler_live.py

Usage
  1. Pick a screen / layout / gap and click "Tile && Show Handles".
  2. Drag any blue bar:
        horizontal bar -> resizes the rows above/below it
        vertical bar   -> resizes the columns left/right of it
  3. Double-click a bar to reset that direction to equal sizes.
"""
import ctypes
import math
import os
import sys
import tkinter as tk
from ctypes import wintypes
from tkinter import ttk

if sys.platform != "win32":
    sys.exit("This app only runs on Windows.")

# ---------------------------------------------------------------- DPI awareness
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi

# ---------------------------------------------------------------- Win32 plumbing
HWND = wintypes.HWND
RECT = wintypes.RECT
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM)


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(RECT), MONITORENUMPROC, wintypes.LPARAM]
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEXW)]
user32.MonitorFromWindow.argtypes = [HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.IsWindowVisible.argtypes = [HWND]
user32.IsIconic.argtypes = [HWND]
user32.IsZoomed.argtypes = [HWND]
user32.GetWindowTextLengthW.argtypes = [HWND]
user32.GetWindowTextW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
user32.SetWindowLongW.argtypes = [HWND, ctypes.c_int, ctypes.c_long]
user32.GetWindow.argtypes = [HWND, wintypes.UINT]
user32.GetWindow.restype = HWND
user32.GetParent.argtypes = [HWND]
user32.GetParent.restype = HWND
user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(RECT)]
user32.ShowWindow.argtypes = [HWND, ctypes.c_int]
user32.SetWindowPos.argtypes = [HWND, HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
dwmapi.DwmGetWindowAttribute.argtypes = [HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

GW_OWNER = 4
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
SW_RESTORE = 9
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_ASYNCWINDOWPOS = 0x4000  # don't block on a hung/slow window while dragging
MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 1
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
                "Windows.UI.Core.CoreWindow", "XamlExplorerHostIslandWindow"}


def get_monitors():
    monitors = []

    def cb(hmon, hdc, lprc, lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        w = info.rcWork
        monitors.append({"handle": hmon, "name": info.szDevice,
                         "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                         "work": (w.left, w.top, w.right, w.bottom)})
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    monitors.sort(key=lambda m: (not m["primary"], m["name"]))
    return monitors


def monitor_label(i, m):
    l, t, r, b = m["work"]
    star = " (primary)" if m["primary"] else ""
    return f"{i + 1}: {m['name'].replace(chr(92) * 2 + '.' + chr(92), '')} - {r - l}x{b - t}{star}"


def _title(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _is_cloaked(hwnd):
    val = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(val), ctypes.sizeof(val))
    return val.value != 0


def _is_tileable(hwnd, include_minimized):
    iconic = bool(user32.IsIconic(hwnd))
    if iconic and not include_minimized:
        return False
    if not iconic and not user32.IsWindowVisible(hwnd):
        return False
    if not _title(hwnd) or _class(hwnd) in SKIP_CLASSES or _is_cloaked(hwnd):
        return False
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    if (ex & WS_EX_TOOLWINDOW) and not (ex & WS_EX_APPWINDOW):
        return False
    if user32.GetWindow(hwnd, GW_OWNER):
        return False
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value != os.getpid()


def get_windows_on_monitor(monitor, include_minimized=False):
    found = []

    def cb(hwnd, lparam):
        if _is_tileable(hwnd, include_minimized):
            if user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST) == monitor["handle"]:
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


# ---------------------------------------------------------------- Grid model
MIN_PX = 80  # smallest a row/column may be dragged to


class GridModel:
    """Rows have height fractions; each row has its own column width fractions."""

    def __init__(self, n, layout):
        self.n, self.layout = n, layout
        self.reset()

    def reset(self):
        n = self.n
        if n == 0:
            counts = []
        elif self.layout == "columns":
            counts = [n]
        elif self.layout == "rows":
            counts = [1] * n
        else:
            cols = math.ceil(math.sqrt(n))
            rows = math.ceil(n / cols)
            counts = [cols] * (rows - 1) + [n - cols * (rows - 1)]
        self.row_h = [1.0 / len(counts)] * len(counts) if counts else []
        self.cols = [[1.0 / c] * c for c in counts]

    def reset_rows(self):
        if self.row_h:
            self.row_h = [1.0 / len(self.row_h)] * len(self.row_h)

    def reset_cols(self, ri, link):
        cnt = len(self.cols[ri])
        for k, c in enumerate(self.cols):
            if k == ri or (link and len(c) == cnt):
                self.cols[k] = [1.0 / len(c)] * len(c)

    def geometry(self, work, gap):
        """-> cells [(x,y,w,h)], hdiv [(i, y_center, x0, width)], vdiv [((ri,ci), x_center, y0, height)]"""
        l, t, r, b = work
        W, H = r - l, b - t
        nrows = len(self.row_h)
        usable_h = max(1, H - gap * (nrows + 1))
        cells, hdiv, vdiv = [], [], []
        y = t + gap
        for ri, rh in enumerate(self.row_h):
            h = rh * usable_h
            cnt = len(self.cols[ri])
            usable_w = max(1, W - gap * (cnt + 1))
            x = l + gap
            for ci, cf in enumerate(self.cols[ri]):
                w = cf * usable_w
                cells.append((round(x), round(y), round(w), round(h)))
                if ci < cnt - 1:
                    vdiv.append(((ri, ci), x + w + gap / 2, y, h))
                x += w + gap
            if ri < nrows - 1:
                hdiv.append((ri, y + h + gap / 2, l, W))
            y += h + gap
        return cells, hdiv, vdiv

    def drag_h(self, i, py, work, gap):
        l, t, r, b = work
        nrows = len(self.row_h)
        usable = max(1, (b - t) - gap * (nrows + 1))
        top = t + gap + sum(self.row_h[:i]) * usable + gap * i
        s = self.row_h[i] + self.row_h[i + 1]
        pair = s * usable
        mn = min(MIN_PX, pair / 2)
        new = max(mn, min(pair - mn, py - gap / 2 - top))
        self.row_h[i] = new / usable
        self.row_h[i + 1] = s - self.row_h[i]

    def drag_v(self, ri, ci, px, work, gap, link):
        l, t, r, b = work
        cnt = len(self.cols[ri])
        usable = max(1, (r - l) - gap * (cnt + 1))
        left = l + gap + sum(self.cols[ri][:ci]) * usable + gap * ci
        frac = (px - gap / 2 - left) / usable
        mnf = MIN_PX / usable
        for k, c in enumerate(self.cols):
            if k == ri or (link and len(c) == cnt):
                s = c[ci] + c[ci + 1]
                lo = min(mnf, s / 2)
                f = max(lo, min(s - lo, frac))
                c[ci], c[ci + 1] = f, s - f


# ---------------------------------------------------------------- App
HANDLE_T = 10
HANDLE_COLOR = "#2f7cf6"


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Window Tiler LIVE")
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.monitors = get_monitors()
        self.model = None
        self.wins = []
        self.cache = {}      # hwnd -> last applied cell
        self.borders = {}    # hwnd -> invisible-border compensation (L,T,R,B)
        self.handles = {}    # key -> Toplevel
        self.active = False

        self.build_ui()

    # ---- UI
    def build_ui(self):
        frm = ttk.Frame(self.root, padding=14)
        frm.grid()

        ttk.Label(frm, text="Screen:").grid(row=0, column=0, sticky="w", pady=4)
        self.mon_box = ttk.Combobox(frm, state="readonly", width=34,
                                    values=[monitor_label(i, m) for i, m in enumerate(self.monitors)])
        self.mon_box.grid(row=0, column=1, sticky="w")
        self.mon_box.current(0)
        self.mon_box.bind("<<ComboboxSelected>>", lambda e: self.restart_if_active())

        ttk.Label(frm, text="Layout:").grid(row=1, column=0, sticky="w", pady=4)
        self.layout_var = tk.StringVar(value="grid")
        lf = ttk.Frame(frm)
        lf.grid(row=1, column=1, sticky="w")
        for txt, val in [("Grid", "grid"), ("Columns", "columns"), ("Rows", "rows")]:
            ttk.Radiobutton(lf, text=txt, value=val, variable=self.layout_var,
                            command=self.restart_if_active).pack(side="left", padx=(0, 10))

        ttk.Label(frm, text="Gap (px):").grid(row=2, column=0, sticky="w", pady=4)
        self.gap_var = tk.StringVar(value="6")
        sp = ttk.Spinbox(frm, from_=0, to=60, textvariable=self.gap_var, width=6,
                         command=self.refresh_if_active)
        sp.grid(row=2, column=1, sticky="w")
        sp.bind("<KeyRelease>", lambda e: self.refresh_if_active())

        self.min_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(frm, text="Include minimized windows", variable=self.min_var).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=2)
        self.link_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(frm, text="Link columns across rows (keep them aligned)",
                        variable=self.link_var).grid(row=4, column=0, columnspan=2, sticky="w", pady=2)

        btns = ttk.Frame(frm)
        btns.grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 2))
        ttk.Button(btns, text="Tile && Show Handles".replace("&&", "&"), command=self.start).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Reset Sizes", command=self.reset_sizes).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Hide Handles", command=self.stop).pack(side="left")

        self.status = tk.StringVar(value="Ready.")
        ttk.Label(frm, textvariable=self.status, foreground="#555", wraplength=380).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def gap(self):
        try:
            return max(0, min(60, int(self.gap_var.get())))
        except ValueError:
            return 0

    def monitor(self):
        return self.monitors[self.mon_box.current()]

    # ---- lifecycle
    def start(self):
        self.stop(keep_status=True)
        self.monitors = get_monitors()
        idx = min(self.mon_box.current(), len(self.monitors) - 1)
        mon = self.monitors[idx]
        self.wins = get_windows_on_monitor(mon, self.min_var.get())
        if not self.wins:
            self.status.set("No tileable windows found on that screen.")
            return
        self.model = GridModel(len(self.wins), self.layout_var.get())
        self.cache.clear()
        self.active = True
        self.refresh()
        self.status.set(f"Tiling {len(self.wins)} windows. Drag the blue bars to resize; "
                        "double-click a bar to reset it.")

    def stop(self, keep_status=False):
        self.active = False
        for top in self.handles.values():
            top.destroy()
        self.handles.clear()
        if not keep_status:
            self.status.set("Handles hidden. Windows stay where they are.")

    def restart_if_active(self):
        if self.active:
            self.start()

    def refresh_if_active(self):
        if self.active:
            self.refresh()

    def reset_sizes(self):
        if self.active:
            self.model.reset()
            self.refresh()

    def on_close(self):
        self.stop(keep_status=True)
        self.root.destroy()

    # ---- applying the layout
    def refresh(self):
        work = self.monitor()["work"]
        cells, hdiv, vdiv = self.model.geometry(work, self.gap())
        for hwnd, cell in zip(self.wins, cells):
            self.place(hwnd, cell)
        self.sync_handles(hdiv, vdiv)

    def place(self, hwnd, cell):
        if self.cache.get(hwnd) == cell:
            return
        if hwnd not in self.borders:
            if user32.IsIconic(hwnd) or user32.IsZoomed(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            win, frame = RECT(), RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(win))
            ok = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS,
                                              ctypes.byref(frame), ctypes.sizeof(frame)) == 0
            self.borders[hwnd] = ((frame.left - win.left, frame.top - win.top,
                                   win.right - frame.right, win.bottom - frame.bottom)
                                  if ok else (0, 0, 0, 0))
        L, T, R, B = self.borders[hwnd]
        x, y, w, h = cell
        user32.SetWindowPos(hwnd, None, x - L, y - T, w + L + R, h + T + B,
                            SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
        self.cache[hwnd] = cell

    # ---- drag handles
    def sync_handles(self, hdiv, vdiv):
        needed = {}
        for i, y, x0, w in hdiv:
            needed[("h", i)] = (round(x0), round(y - HANDLE_T / 2), round(w), HANDLE_T)
        for (ri, ci), x, y0, h in vdiv:
            needed[("v", ri, ci)] = (round(x - HANDLE_T / 2), round(y0), HANDLE_T, round(h))

        for key in list(self.handles):
            if key not in needed:
                self.handles.pop(key).destroy()
        for key, (x, y, w, h) in needed.items():
            if key not in self.handles:
                self.handles[key] = self.make_handle(key)
            self.handles[key].geometry(f"{max(1, w)}x{max(1, h)}+{x}+{y}")

    def make_handle(self, key):
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.attributes("-alpha", 0.5)
        cursor = "sb_v_double_arrow" if key[0] == "h" else "sb_h_double_arrow"
        f = tk.Frame(top, bg=HANDLE_COLOR, cursor=cursor)
        f.pack(fill="both", expand=True)
        f.bind("<Enter>", lambda e: top.attributes("-alpha", 0.85))
        f.bind("<Leave>", lambda e: top.attributes("-alpha", 0.5))
        f.bind("<B1-Motion>", lambda e, k=key: self.on_drag(k, e.x_root, e.y_root))
        f.bind("<Double-Button-1>", lambda e, k=key: self.on_reset(k))
        try:  # keep clicks on handles from stealing focus from your apps
            top.update_idletasks()
            wid = top.winfo_id()
            hwnd = user32.GetParent(wid) or wid
            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        except Exception:
            pass
        return top

    def on_drag(self, key, px, py):
        if not self.active:
            return
        work = self.monitor()["work"]
        if key[0] == "h":
            self.model.drag_h(key[1], py, work, self.gap())
        else:
            self.model.drag_v(key[1], key[2], px, work, self.gap(), self.link_var.get())
        self.refresh()

    def on_reset(self, key):
        if key[0] == "h":
            self.model.reset_rows()
        else:
            self.model.reset_cols(key[1], self.link_var.get())
        self.refresh()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    App().run()
