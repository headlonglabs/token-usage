"""Show the current limits over any app: press Ctrl+Alt+Y. Esc or the same key closes it."""
import ctypes
import json
import sys
import threading
import tkinter as tk
from ctypes import wintypes
from datetime import datetime, timezone
from urllib.request import Request, urlopen

URL = "http://127.0.0.1:5480/api/"
KEY = ord("Y")
CTRL_ALT_NO_REPEAT = 0x4003
ZOOM = 1.2  # Size of the whole popup.
BAND, FADE, BLUR = 50, 20, 14  # Blur around the popup, its faded outer part, and its strength, in pixels at 100%.
STALE = 300  # Rescan when the last check is older than this many seconds, as the page does.

PAGE, TRACK, LINE, INK, SOFT = "#17243b", "#0a1020", "#35475e", "#edf3fa", "#bccadc"
GOOD, WARN, BAD, OLD = "#3b82f6", "#f59e0b", "#f87171", "#a07cf5"

ICONS = {
    "claude": '<path stroke="#d2643c" stroke-width="2.3" stroke-linecap="round" d="M12 12L23 12.8M12 12L20.5 17.7M12 12L16.7 21.7M12 12L11.2 23M12 12L6.3 20.5M12 12L2.3 16.7M12 12L1 11.2M12 12L3.5 6.3M12 12L7.3 2.3M12 12L12.8 1M12 12L17.7 3.5M12 12L21.7 7.3"/>',
    "codex": '<path fill="#1769e0" stroke="#1769e0" stroke-width="3" stroke-linejoin="round" d="M12 2.5 20.2 7.2v9.6L12 21.5l-8.2-4.7V7.2z"/><path fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="m7.5 8.8 3.4 3.2-3.4 3.2M12.8 15.4h4"/>',
    "antigravity": '<defs><linearGradient id="a" gradientUnits="userSpaceOnUse" x1="2" y1="0" x2="22" y2="0"><stop offset="0" stop-color="#2f7de9"/><stop offset=".35" stop-color="#7a5cf0"/><stop offset=".6" stop-color="#e0559b"/><stop offset=".8" stop-color="#f0803c"/><stop offset="1" stop-color="#3a7bea"/></linearGradient></defs><path fill="none" stroke="url(#a)" stroke-width="3.6" stroke-linecap="round" d="M2.5 20C7.5 18.5 7 5 12 5s4.5 13.5 9.5 15"/>',
}
TOOLS = (("claude", "Claude Code"), ("codex", "Codex"), ("antigravity", "Antigravity"))


def span(seconds):
    minutes = round(seconds / 60)
    days, hours = minutes // 1440, minutes // 60 % 24
    return f"{days}d {hours}h" if days else f"{hours}h {minutes % 60}m" if hours else f"{minutes}m"


def project(window, hours, left, age):
    """Percent used at reset if use continues at this window's average pace, and its text.
    Same rule as project() in index.html, including the wait for the first 1/7 of the window."""
    if window["used"] >= 100:
        return None, "Limit reached"
    size = hours * 3600
    passed = size - left - age
    if passed < size / 7:
        return None, "Too early to project"
    total = window["used"] / passed * size
    total = max(101, int(total + .5)) if total > 100 else int(total + .5)
    return total, f"{total}% at reset"


def reading(window, hours, now, checked):
    """Percent used, bar color, time text, projected percent and its text for one limit."""
    if window is None:
        return None
    used = window["used"]
    color = BAD if used >= 90 else WARN if used >= 70 else GOOD
    if not window["resets"]:
        return used, color, "Not started", None, ""
    left = (datetime.fromisoformat(window["resets"]) - now).total_seconds()
    if left <= 0:
        return used, OLD, f"Reset {span(-left)} ago", None, ""
    return used, color, f"{span(left)} left", *project(window, hours, left, (now - checked).total_seconds())


def rows(data, now):
    """One row per set of limits: tool, name, group, 5-hour and weekly.
    Antigravity's limits for Claude models are only on the dashboard."""
    result = []
    for tool, name in TOOLS:
        groups, limits = {}, data["limits"].get(tool) or {}
        # Codex logs a reading with every reply, so no newer reading means no use here since.
        checked = now if tool == "codex" or not limits else datetime.fromisoformat(limits["checked"])
        for window in limits.get("windows", []):
            label = window["label"].lower()
            group = window["label"][:label.find("weekly" if "weekly" in label else "5-hour")].strip()
            if group != "Claude":
                groups.setdefault(group, {})["weekly" in label] = window
        for group, pair in (groups or {"": {}}).items():
            result.append((tool, name, group, reading(pair.get(False), 5, now, checked),
                           reading(pair.get(True), 168, now, checked)))
    return result


def fade_edges(pixels, width, height, fade):
    """Fade the outer pixels of a premultiplied BGRA picture to transparent, so the blur has no hard edge."""
    row = width * 4
    for n in range(fade):
        part = (n + .5) / fade
        dim = bytes(round(value * part * part * (3 - 2 * part)) for value in range(256))
        for y in (n, height - 1 - n):
            pixels[y * row:(y + 1) * row] = pixels[y * row:(y + 1) * row].translate(dim)
        for x in (n, width - 1 - n):
            for byte in range(x * 4, x * 4 + 4):
                pixels[byte::row] = pixels[byte::row].translate(dim)


class BlurEffect(ctypes.Structure):
    """The ID of the blur in GDI+, Windows' drawing library."""
    _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]


class Backdrop:
    """A click-through window just behind the popup, with a blurred picture of the screen around it.
    The picture is taken as the popup opens: Windows' live blur is off when its transparency effects are off."""
    def __init__(self):
        self.user, self.gdi, self.plus = (ctypes.WinDLL(name) for name in ("user32", "gdi32", "gdiplus"))
        hwnd, number, pointer, dword = wintypes.HWND, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        for call, result, *arguments in (
                (self.user.CreateWindowExW, hwnd, dword, wintypes.LPCWSTR, wintypes.LPCWSTR, dword,
                 number, number, number, number, hwnd, pointer, pointer, pointer),
                (self.user.UpdateLayeredWindow, number, hwnd, pointer, pointer, pointer, pointer, pointer,
                 dword, pointer, dword),
                (self.user.SetWindowPos, number, hwnd, hwnd, number, number, number, number, wintypes.UINT),
                (self.user.ShowWindow, number, hwnd, number),
                (self.user.GetDC, pointer, hwnd), (self.user.ReleaseDC, number, hwnd, pointer),
                (self.gdi.CreateCompatibleDC, pointer, pointer),
                (self.gdi.CreateDIBSection, pointer, pointer, pointer, wintypes.UINT, pointer, pointer, dword),
                (self.gdi.BitBlt, number, pointer, number, number, number, number, pointer, number, number, dword),
                (self.gdi.SelectObject, pointer, pointer, pointer),
                (self.gdi.DeleteObject, number, pointer), (self.gdi.DeleteDC, number, pointer),
                (self.plus.GdiplusStartup, number, pointer, pointer, pointer),
                (self.plus.GdipCreateEffect, number, BlurEffect, pointer),
                (self.plus.GdipSetEffectParameters, number, pointer, pointer, wintypes.UINT),
                (self.plus.GdipCreateBitmapFromScan0, number, number, number, number, number, pointer, pointer),
                (self.plus.GdipBitmapApplyEffect, number, pointer, pointer, pointer, number, pointer, pointer),
                (self.plus.GdipDisposeImage, number, pointer)):
            call.restype, call.argtypes = result, arguments
        # Layered, click-through, no taskbar button, never takes focus.
        self.window = self.user.CreateWindowExW(0x080800A0, "Static", None, 0x80000000, 0, 0, 0, 0, None, None, None, None)
        self.effect = ctypes.c_void_p()
        self.plus.GdiplusStartup(ctypes.byref(ctypes.c_void_p()), (ctypes.c_uint64 * 3)(1), None)
        self.plus.GdipCreateEffect(BlurEffect(0x633C80A4, 0x1843, 0x482B, (ctypes.c_ubyte * 8)(
            0x9E, 0xF2, 0xBE, 0x28, 0x34, 0xC5, 0xFD, 0xD4)), ctypes.byref(self.effect))

    def bitmap(self, width, height):
        """A drawing surface, its bitmap and the address of its pixels (top row first, BGRA)."""
        memory, header = ctypes.c_void_p(), (wintypes.DWORD * 10)(40, width, 2**32 - height, 1 | 32 << 16)
        device = self.gdi.CreateCompatibleDC(None)
        bitmap = self.gdi.CreateDIBSection(device, header, 0, ctypes.byref(memory), None, 0)
        self.gdi.SelectObject(device, bitmap)
        return device, bitmap, memory

    def free(self, device, bitmap):
        self.gdi.DeleteDC(device)
        self.gdi.DeleteObject(bitmap)

    def capture(self, left, top, width, height, scale):
        """Blur the screen around this box. Call it before the popup shows."""
        self.band, self.fade = round(BAND * scale), round(FADE * scale)
        # Twice the band above and below, because the popup grows if it reports a problem.
        self.left, self.top = left - self.band, top - 2 * self.band
        self.width, height = width + 2 * self.band, height + 4 * self.band
        device, bitmap, memory = self.bitmap(self.width, height)
        screen = self.user.GetDC(None)
        self.gdi.BitBlt(device, 0, 0, self.width, height, screen, self.left, self.top, 0x00CC0020)
        self.user.ReleaseDC(None, screen)
        image, settings = ctypes.c_void_p(), (ctypes.c_float * 2)(BLUR * scale, 0)
        self.plus.GdipCreateBitmapFromScan0(self.width, height, self.width * 4, 0x22009, memory, ctypes.byref(image))
        self.plus.GdipSetEffectParameters(self.effect, settings, 8)
        self.plus.GdipBitmapApplyEffect(image, self.effect, None, 0, None, None)
        self.plus.GdipDisposeImage(image)
        self.pixels = bytearray(ctypes.string_at(memory, self.width * height * 4))
        self.pixels[3::4] = b"\xff" * (self.width * height)
        self.free(device, bitmap)
        self.painted = None

    def show(self, popup, top, height):
        height, top = height + 2 * self.band, top - self.band
        if self.painted != (top, height):
            self.painted = top, height
            start = (top - self.top) * self.width * 4
            pixels = self.pixels[start:start + self.width * height * 4]
            fade_edges(pixels, self.width, height, self.fade)
            device, bitmap, memory = self.bitmap(self.width, height)
            ctypes.memmove(memory, bytes(pixels), len(pixels))
            place, size = (ctypes.c_long * 2)(self.left, top), (ctypes.c_long * 2)(self.width, height)
            blend = (ctypes.c_ubyte * 4)(0, 0, 255, 1)  # Use each pixel's own opacity.
            self.user.UpdateLayeredWindow(self.window, None, place, size, device, (ctypes.c_long * 2)(), 0, blend, 2)
            self.free(device, bitmap)
        self.user.SetWindowPos(self.window, popup, 0, 0, 0, 0, 0x0053)  # Show it just behind the popup.

    def hide(self):
        self.user.ShowWindow(self.window, 0)


class Popup:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Token usage")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.canvas = tk.Canvas(self.root, bg=PAGE, highlightthickness=0)
        self.canvas.pack()
        self.backdrop = Backdrop()
        self.data, self.note, self.scale, self.shown = None, "", 1, False
        self.root.bind("<Escape>", lambda _: self.hide())
        self.root.bind("<<Toggle>>", lambda _: self.hide() if self.shown else self.show())
        self.root.bind("<<Loaded>>", lambda _: self.draw())

    def hide(self):
        self.shown = False
        self.backdrop.hide()
        self.root.withdraw()

    def show(self):
        """Open centered in the upper half of the monitor that has the mouse pointer."""
        user32 = ctypes.windll.user32
        point, area, dpi = wintypes.POINT(), (wintypes.DWORD * 10)(40), wintypes.UINT(96)
        user32.GetCursorPos(ctypes.byref(point))
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        monitor = wintypes.HMONITOR(user32.MonitorFromPoint(point, 2))
        user32.GetMonitorInfoW(monitor, area)
        ctypes.windll.shcore.GetDpiForMonitor(monitor, 0, ctypes.byref(dpi), ctypes.byref(wintypes.UINT()))
        self.area = [ctypes.c_long(n).value for n in area[5:9]]  # Work area: left, top, right, bottom.
        self.scale, self.shown = dpi.value / 96 * ZOOM, True
        self.note = "Checking…"
        self.draw()
        self.backdrop.capture(*self.box, self.scale / ZOOM)
        self.root.deiconify()
        window = wintypes.HWND(int(self.root.wm_frame(), 16))
        for attribute, value in ((33, 2), (34, 0xFAA560)):  # Rounded corners, border color (BGR).
            ctypes.windll.dwmapi.DwmSetWindowAttribute(window, attribute, ctypes.byref(ctypes.c_int(value)), 4)
        self.root.lift()
        self.root.focus_force()
        self.place_backdrop()
        self.update()

    def update(self):
        if self.shown:
            threading.Thread(target=self.load, daemon=True).start()
            if getattr(self, "timer", None):
                self.root.after_cancel(self.timer)
            self.timer = self.root.after(60_000, self.update)

    def load(self):
        """Show the saved reading at once, then a new one if the saved one is old."""
        try:
            self.data = json.load(urlopen(URL + "usage", timeout=5))
            scanned = self.data["scanned"]
            old = not scanned or (datetime.now(timezone.utc) - datetime.fromisoformat(scanned)).total_seconds() > STALE
            self.note = "Checking…" if old else ""
            self.root.event_generate("<<Loaded>>", when="tail")
            if old:
                self.data = json.load(urlopen(Request(URL + "refresh", b"", {"X-Token-Usage": "1"}), timeout=180))
                self.note = ""
        except OSError:
            self.note = "The dashboard server isn't answering"
        self.root.event_generate("<<Loaded>>", when="tail")

    def draw(self):
        if not self.shown:
            return
        c, s = self.canvas, lambda n: round(n * self.scale)
        c.delete("all")
        self.images = []  # Tk drops an image that nothing refers to.

        def text(x, y, words, size=13, color=INK, anchor="w", family="Segoe UI"):
            c.create_text(s(x), s(y), text=words, fill=color, anchor=anchor, font=(family, -s(size)))

        def svg(x, y, width, height, body, box):
            self.images.append(tk.PhotoImage(master=self.root, format=f"svg -scaletowidth {s(width)}", data=
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{box[0]}" height="{box[1]}" viewBox="0 0 {box[0]} {box[1]}">{body}</svg>'))
            c.create_image(s(x), s(y), image=self.images[-1], anchor="nw")

        bold, width, wide, columns = "Segoe UI Semibold", 528, 156, (176, 352)
        text(20, 26, "Token usage", 16, family=bold)
        note = self.note
        if not note and self.data and self.data["scanned"]:
            at = datetime.fromisoformat(self.data["scanned"]).astimezone()
            note = f"Last check {at:%H:%M}" if at.date() == datetime.now().date() else f"Last check {at:%m/%d/%Y %H:%M}"
        text(width - 20, 26, note, 13, SOFT, "e")
        for x, name in zip(columns, ("5-hour", "Weekly")):
            text(x, 58, name, 13, SOFT)
        y, before = 74, None
        for tool, name, group, *limits in rows(self.data or {"limits": {}}, datetime.now(timezone.utc)):
            if tool != before:
                c.create_line(s(20), s(y), s(width - 20), s(y), fill=LINE)
                svg(20, y + 25, 22, 22, ICONS[tool], (24, 24))
                text(52, y + (28 if group else 36), name, 14, family=bold)
            if group:
                text(52, y + (46 if tool != before else 36), group, 13, SOFT)
            before = tool
            for x, limit in zip(columns, limits):
                if limit is None:
                    text(x, y + 36, "No reading yet" if self.data else "", 13, SOFT)
                    continue
                used, color, when, total, then = limit
                text(x, y + 21, f"{used:.0f}%", 15, family=bold)
                text(x + wide, y + 21, when, 13, SOFT, "e")
                text(x, y + 55, then, 13, BAD if total and total > 100 else SOFT)
                # Used so far, over a lighter part up to where it's heading.
                parts = ((total or 0, BAD if total and total > 100 else color, .4), (used, color, 1))
                svg(x, y + 36, wide, 6, f'<rect width="{wide}" height="6" rx="3" fill="{TRACK}"/>' +
                    "".join(f'<rect width="{max(6, min(100, n) / 100 * wide):.1f}" height="6" rx="3" fill="{shade}" fill-opacity="{solid}"/>'
                            for n, shade, solid in parts if n > 0), (wide, 6))
            y += 72
        for tool, name in TOOLS:
            if (self.data or {}).get("problems", {}).get(tool):
                text(20, y + 8, f"{name}: the last check had a problem. See the dashboard.", 13, BAD)
                y += 22
        width, height = s(width), s(y + 8)
        c.configure(width=width, height=height)
        left, top, right, bottom = self.area
        x, y = (left + right - width) // 2, max(top, top + (bottom - top) // 4 - height // 2)
        self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.box = x, y, width, height
        if self.root.winfo_viewable():
            self.place_backdrop()

    def place_backdrop(self):
        self.backdrop.show(int(self.root.wm_frame(), 16), self.box[1], self.box[3])


def listen(popup, ready, state):
    """Windows sends the shortcut to the thread that registered it."""
    user32, message = ctypes.windll.user32, wintypes.MSG()
    state["registered"] = user32.RegisterHotKey(None, 1, CTRL_ALT_NO_REPEAT, KEY)
    ready.set()
    while state["registered"] and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        if message.message == 0x0312:  # WM_HOTKEY
            popup.root.event_generate("<<Toggle>>", when="tail")


if __name__ == "__main__":
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Sharp on every monitor.
    popup, ready, state = Popup(), threading.Event(), {}
    threading.Thread(target=listen, args=(popup, ready, state), daemon=True).start()
    ready.wait()
    if not state["registered"]:
        sys.exit("Another program is using Ctrl+Alt+Y.")
    popup.root.mainloop()
