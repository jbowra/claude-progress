"""Small always-on-top window showing what Claude Code is running, with a bar and ETA.

A UserPromptSubmit hook in ~/.claude/settings.json starts it; it closes itself when Claude is idle.
Claude writes "steps_done/total seconds_left what it is doing" to ~/.claude/progress/<session id>
(rule in ~/.claude/CLAUDE.md), which is corrected by how long tasks really took after similar estimates;
without that, the ETA is guessed from how long past turns took.
The statusLine command in settings.json saves the usage limits to ~/.claude/progress-usage.json.
While Claude works it keeps the PC from sleeping; the screens can still turn off.
Click a row to open that session, right-click to choose the monitor or quit.
If something goes wrong, the latest error is in errors.txt beside this file.
Self-check: python claude_progress.pyw --test
"""
import ctypes
import json
import math
import os
import re
import subprocess
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
import traceback
import winsound
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

CLAUDE = Path.home() / ".claude"
PROGRESS = CLAUDE / "progress"
USAGE = CLAUDE / "progress-usage.json"
CONFIG = Path(__file__).with_name("monitor.txt")
ESTIMATES = Path(__file__).with_name("estimates.txt")  # "estimated actual" seconds, one per line
ERRORS = Path(__file__).with_name("errors.txt")
FOCUS = Path(__file__).with_name("focus.ps1")
DONE_SOUND = "C:/Windows/Media/Windows Notify System Generic.wav"
LOOK_SOUND = "C:/Windows/Media/Windows Notify Messaging.wav"
LONG_TASK = 60     # seconds of work before finishing makes a sound
QUIET = 5 * 60     # seconds without activity before a row is flagged
DONE_SHOWN = 60    # seconds a finished row stays
user32 = ctypes.WinDLL("user32")
shcore = ctypes.WinDLL("shcore")
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.SetThreadExecutionState.restype = wintypes.DWORD


class MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


MonitorProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                 ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), MonitorProc, wintypes.LPARAM]
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]


def monitors():
    """Connected monitors, main one first."""
    found = []

    def add(handle, _dc, _rect, _data):
        info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            dpi = wintypes.UINT(96)
            shcore.GetDpiForMonitor(wintypes.HMONITOR(handle), 0, ctypes.byref(dpi), ctypes.byref(wintypes.UINT()))
            info.scale = dpi.value / 96
            found.append(info)
        return True

    user32.EnumDisplayMonitors(None, None, MonitorProc(add), 0)
    return sorted(found, key=lambda m: not m.dwFlags & 1)


def modified(path):
    """When a file was last written, or 0 if it has just gone."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def past_durations():
    """Seconds each finished turn took in the latest chats; reading every chat ever would delay the window."""
    out = []
    for path in sorted(CLAUDE.glob("projects/*/*.jsonl"), key=modified)[-30:]:
        try:
            with open(path, "rb") as f:
                for line in f:
                    if b'"subtype":"turn_duration"' in line:
                        try:
                            out.append(json.loads(line)["durationMs"] / 1000)
                        except (ValueError, KeyError, TypeError):
                            pass
        except OSError:
            pass
    return out


def past_estimates():
    """The latest (seconds Claude said, seconds it really took) pairs."""
    out = []
    try:
        lines = ESTIMATES.read_text().splitlines()[-300:]
    except (OSError, ValueError):
        return out
    for line in lines:
        try:
            said, took = map(float, line.split())
        except ValueError:
            continue
        if said > 0 and took > 0:
            out.append((said, took))
    return out


def time_left(totals, elapsed, least):
    """Typical time left, judged only by past tasks that also ran this long. totals: [(seconds, weight)]"""
    longer = sorted(t for t in totals if t[0] > elapsed)
    if len(longer) < 5:
        return max(least, elapsed / 2)  # longer than nearly every past one: assume two thirds done
    half = sum(weight for _, weight in longer) / 2
    for seconds, weight in longer:
        half -= weight
        if half <= 0:
            break
    return seconds - elapsed


def corrected(said, waited, history):
    """Time left, given that Claude said `said` seconds `waited` seconds ago."""
    if len(history) < 10:
        return max(said - waited, waited / 20)
    said = max(said, 1)
    # Long estimates are further off than short ones, so estimates of a similar size count most.
    # 0.5 did best when replayed on 128 real ones.
    return time_left([(said * took / before, math.exp(-(math.log(before / said) / 0.5) ** 2 / 2))
                      for before, took in history], waited, least=5)


def reported(session_id, since):
    """(steps done, total, seconds left, activity, time written) as Claude last wrote it this turn, or None."""
    path = PROGRESS / session_id
    try:
        written = path.stat().st_mtime
        match = re.fullmatch(r"(\d+)/(\d+) (\d+)(?: (.*))?", path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    if not match or written < since:
        return None
    done, total, left = map(int, match.groups()[:3])
    return done, total, left, match[4] or "", written


def last_activity(session_id):
    """When the session or one of its subagents last wrote anything."""
    files = [*CLAUDE.glob(f"projects/*/{session_id}.jsonl"),
             *CLAUDE.glob(f"projects/*/{session_id}/subagents/*.jsonl"), PROGRESS / session_id]
    return max(map(modified, files))


def interrupted(session_id, since):
    """Whether the user stopped this turn with Esc."""
    for path in CLAUDE.glob(f"projects/*/{session_id}.jsonl"):
        try:
            with open(path, "rb") as f:
                f.seek(max(0, path.stat().st_size - 50_000))
                lines = f.read().splitlines()
        except OSError:
            continue
        for line in lines:
            if b"[Request interrupted by user" not in line:
                continue
            try:
                entry = json.loads(line)
                content = entry["message"]["content"]
                text = content if isinstance(content, str) else content[0].get("text", "")
                when = datetime.fromisoformat(entry["timestamp"]).timestamp()
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                continue
            if entry["type"] == "user" and text.startswith("[Request interrupted") and when >= since:
                return True
    return False


def usage(now):
    """[(name, percent used, reset time)] for the limits still in force."""
    try:
        limits = json.loads(USAGE.read_text(encoding="utf-8")).get("rate_limits") or {}
        found = [(name, limits[key]["used_percentage"], limits[key]["resets_at"])
                 for key, name in (("five_hour", "5-hour"), ("seven_day", "Weekly")) if limits.get(key)]
        return [u for u in found if u[2] > now]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []


def still_running(pid, proc_start):
    """A crash or power cut leaves the session file behind, and Windows reuses pids."""
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    times = [wintypes.FILETIME() for _ in range(4)]
    ok = kernel32.GetProcessTimes(handle, *map(ctypes.byref, times))
    kernel32.CloseHandle(handle)
    return bool(ok) and (times[0].dwHighDateTime << 32 | times[0].dwLowDateTime) == int(proc_start)


def live_sessions():
    out = []
    for path in CLAUDE.glob("sessions/*.json"):
        try:
            s = json.loads(path.read_text(encoding="utf-8"))
            if s["status"] and s["statusUpdatedAt"] and still_running(s["pid"], s["procStart"]):
                out.append(s)
        except (OSError, ValueError, KeyError, TypeError):
            pass  # being rewritten or removed right now; next tick reads it
    return sorted(out, key=started, reverse=True)


def started(session):
    return (session.get("promptedAt") or session["statusUpdatedAt"]) / 1000


def keep_awake(on):
    """Stop Windows sleeping until called with False or this program ends; returns the previous state."""
    return kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED


def eta(seconds):
    if seconds < 55:
        return f"{max(5, round(seconds / 5) * 5)} sec"
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60}h {minutes % 60:02}m"


def log_error(*error):
    ERRORS.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n{''.join(traceback.format_exception(*error))}",
                      encoding="utf-8")


def only_copy():
    """Whether no other window is open. One that is just closing gets two seconds to go."""
    for _ in range(10):
        handle = kernel32.CreateMutexW(None, False, "ClaudeProgressOverlay")
        if ctypes.get_last_error() != 183:  # ERROR_ALREADY_EXISTS
            return True  # Windows frees the handle when this program ends
        kernel32.CloseHandle(handle)
        time.sleep(0.2)
    return False


def animations_on():
    """The Windows setting Accessibility > Visual effects > Animation effects."""
    on = wintypes.BOOL(True)
    user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(on)


class Tracker:
    """Follows each session's turn from tick to tick to notice finishing, waiting and going quiet."""

    def __init__(self):
        self.turns, self.done = {}, {}  # done: session id -> (session, seconds taken, stopped, hide at)
        self.ended = {}  # session id -> prompt time of its last finished turn
        self.past, self.history = past_durations(), past_estimates()

    def update(self, sessions, now):
        """Take in the current sessions; returns the sound to play, if any."""
        sound = None
        for s in sessions:
            sid, status, turn = s["sessionId"], s["status"], self.turns.get(s["sessionId"])
            if status in ("busy", "shell", "waiting"):
                self.done.pop(sid, None)
                prompt = started(s)
                if not turn or turn["prompt"] != prompt:
                    # A finished background job starts a new turn but keeps the old prompt's time.
                    since = s["statusUpdatedAt"] / 1000 if self.ended.get(sid) == prompt else prompt
                    turn = self.turns[sid] = {"prompt": prompt, "since": since, "busy_since": since, "status": status,
                                              "waited": False, "quiet": False, "reports": {}}
            elif not turn:
                continue
            was, turn["status"], turn["seen"] = turn["status"], status, now
            if status == "waiting":
                turn["waited"] = True
                if was != "waiting":
                    sound = LOOK_SOUND
            elif status == "busy" and was == "shell":
                turn["busy_since"] = now
            elif status != "busy" and was in ("busy", "waiting") and now - turn["busy_since"] >= LONG_TASK:
                sound = sound or DONE_SOUND
            report = reported(sid, turn["since"])
            if report:
                turn["reports"][report[4]] = report[2]
            # A long render is silent too, so give it all the time Claude said, uncorrected.
            due = report[4] + report[2] if report else 0
            quiet = status == "busy" and now - max(last_activity(sid), turn["since"]) > QUIET and now > due
            if quiet and not turn["quiet"]:
                sound = LOOK_SOUND
            turn["quiet"] = quiet
            if status not in ("busy", "shell", "waiting"):
                self.finish(s, turn, now)
        # A session file can be unreadable for a moment, so forget a session only after a few seconds.
        self.turns = {k: t for k, t in self.turns.items() if now - t["seen"] <= 5}
        self.done = {k: d for k, d in self.done.items() if d[3] > now}
        return sound

    def finish(self, session, turn, now):
        sid = session["sessionId"]
        del self.turns[sid]
        self.ended[sid] = turn["prompt"]
        stopped = interrupted(sid, turn["since"])
        took = now - turn["since"]
        self.done[sid] = session, took, stopped, now + DONE_SHOWN
        if stopped or turn["waited"]:
            return  # says nothing about how good the estimate was
        self.past.append(took)
        samples = [(left, max(1, round(now - at))) for at, left in turn["reports"].items() if left >= 30]
        self.history += samples
        if samples:
            with open(ESTIMATES, "a") as f:
                f.writelines(f"{said} {actual}\n" for said, actual in samples)

    def left(self, session, now):
        """(seconds left, what Claude is doing) for a session that is working."""
        since = self.turns[session["sessionId"]]["since"]
        elapsed = max(0, now - since)
        report = reported(session["sessionId"], since)
        if not report:
            return time_left([(seconds, 1) for seconds in self.past], elapsed, least=30), "Rough guess from past chats"
        done, total, said, activity, written = report
        step = f"Step {min(done + 1, total)} of {total}"
        return corrected(said, max(0, now - written), self.history), f"{step}  ·  {activity}" if activity else step

    def working(self):
        """Whether anything is running; a session waiting for the user may sleep."""
        return any(t["status"] in ("busy", "shell") for t in self.turns.values())


BG, TRACK, TEXT, MUTED = "#211f1d", "#3b3835", "#faf9f5", "#b5b0a6"
CORAL, AMBER, BLUE, GREEN, GREY = "#d97757", "#e8b74a", "#7fa3c7", "#8fb573", "#8a857c"


class Row(NamedTuple):
    session: dict
    progress: float   # 0-1
    headline: str     # large, on the right
    unit: str         # small, after the headline; empty when the headline is a state, not a time
    caption: str      # under the headline
    detail: str       # under the name
    colour: str
    alert: bool = False


def make_row(session, tracker, now):
    """How a session that is working or waiting looks."""
    left, detail = tracker.left(session, now)
    elapsed = max(0, now - tracker.turns[session["sessionId"]]["since"])
    progress = elapsed / (elapsed + left) if elapsed else 0
    if session["status"] == "waiting":
        return Row(session, progress, "Your turn", "", f"then {eta(left)}", "Waiting for your answer", AMBER, True)
    if tracker.turns[session["sessionId"]]["quiet"]:
        silent = eta(now - last_activity(session["sessionId"]))
        return Row(session, progress, "Stuck?", "", "", f"No activity for {silent}", AMBER, True)
    number, unit = eta(left).split(" ")
    if number.endswith("h"):  # "1h 05m" reads as one figure
        number, unit = f"{number} {unit}", ""
    if session["status"] == "shell":
        detail = f"Background: {detail}"
    return Row(session, progress, number, f"{unit} left".strip(), f"around {datetime.fromtimestamp(now + left):%H:%M}",
               detail, BLUE if session["status"] == "shell" else CORAL)


def done_row(session, took, stopped):
    if stopped:
        return Row(session, 1, "Stopped", "", "", f"After {eta(took)}", GREY)
    return Row(session, 1, "Done", "", "", f"Took {eta(took)}", GREEN)


def mix(a, b, amount):
    """Colour a with `amount` (0-1) of colour b over it."""
    pairs = zip(bytes.fromhex(a[1:]), bytes.fromhex(b[1:]))
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in pairs)


def bar_pixels(width, height, progress, colour, track, background):
    """A round-ended progress bar as PhotoImage data. Tk's own shapes have jagged edges on Windows."""
    radius = height / 2
    filled = max(height, width * progress)  # never less than a dot

    def cover(x, y, length):
        """How much of pixel x, y is inside a round-ended bar this long."""
        nearest = min(max(x + 0.5, radius), length - radius)
        return min(1, max(0, radius + 0.5 - math.hypot(x + 0.5 - nearest, y + 0.5 - radius)))

    solid = range(height, int(filled) - height), range(math.ceil(filled) + height, width - height)
    rows = []
    for y in range(height):
        rows.append("{" + " ".join(
            colour if x in solid[0] else track if x in solid[1] else
            mix(mix(background, track, cover(x, y, width)), colour, cover(x, y, filled))
            for x in range(width)) + "}")
    return " ".join(rows)


class Overlay:
    WIDTH, ROW, FOOTER, GAP, PAD = 340, 78, 62, 12, 16

    def __init__(self):
        self.tracker = Tracker()
        self.rows, self.limits, self.bars, self.shown = [], {}, {}, {}
        self.hover = self.gliding = self.place = None
        self.scale = 1
        self.idle_ticks = 0
        self.root = root = tk.Tk()
        root.withdraw()
        root.title("Claude progress")
        root.report_callback_exception = log_error
        root.overrideredirect(True)
        root.attributes("-topmost", True, "-alpha", 0.97)
        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Button-1>", self.open_session)
        self.canvas.bind("<Button-3>", self.menu)
        self.canvas.bind("<Motion>", lambda event: self.point_at(self.row_at(event)))
        self.canvas.bind("<Leave>", lambda event: self.point_at(None))
        self.name_font = tkfont.Font(family="Segoe UI Variable Text Semibold")
        self.big_font = tkfont.Font(family="Segoe UI Variable Display Semibold")
        self.small_font = tkfont.Font(family="Segoe UI Variable Text")
        root.update_idletasks()
        rounded = ctypes.c_int(2)  # DWMWCP_ROUND, attribute 33: Windows 11 corners and shadow
        dwmapi.DwmSetWindowAttribute(wintypes.HWND(user32.GetAncestor(root.winfo_id(), 2)), 33,
                                     ctypes.byref(rounded), 4)
        try:
            self.device = CONFIG.read_text(encoding="utf-8").strip()
        except OSError:
            self.device = ""

    # Mouse

    def row_at(self, event):
        row = int(event.y / self.scale // self.ROW)
        return row if 0 <= row < len(self.rows) else None

    def point_at(self, row):
        if row != self.hover:
            self.hover = row
            self.canvas.configure(cursor="" if row is None else "hand2")
            self.draw(time.time())

    def open_session(self, event):
        row = self.row_at(event)
        if row is None:
            return
        session = self.rows[row].session
        user32.AllowSetForegroundWindow(wintypes.DWORD(-1))  # the click gives us this right; pass it on
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(FOCUS),
                          str(session["pid"])], env={**os.environ, "CLAUDE_TAB": session.get("name") or ""},
                         creationflags=subprocess.CREATE_NO_WINDOW)

    def menu(self, event):
        menu = tk.Menu(self.root, tearoff=False)
        chosen = tk.StringVar(value=self.device)
        for i, m in enumerate(monitors(), 1):
            r = m.rcMonitor
            label = f"Monitor {i}: {r.right - r.left} x {r.bottom - r.top}" + (" (main)" if m.dwFlags & 1 else "")
            menu.add_radiobutton(label=label, variable=chosen, value=m.szDevice,
                                 command=lambda d=m.szDevice: self.choose(d))
        menu.add_separator()
        menu.add_command(label="Quit", command=self.root.destroy)
        menu.tk_popup(event.x_root, event.y_root)

    def choose(self, device):
        self.device = device
        CONFIG.write_text(device, encoding="utf-8")
        self.draw(time.time())

    # Every second

    def tick(self):
        self.root.after(1000, self.tick)  # first, so an error below cannot freeze the window
        now = time.time()
        self.collect(now)
        self.draw(now)
        self.idle_ticks = 0 if self.rows else self.idle_ticks + 1
        if self.idle_ticks > 10:  # the next prompt's hook starts a new one
            self.root.destroy()

    def collect(self, now):
        """Bring self.rows and self.limits up to date, and play a sound if something needs hearing."""
        sessions = live_sessions()
        sound = self.tracker.update(sessions, now)
        keep_awake(self.tracker.working())
        if sound:
            try:
                winsound.PlaySound(sound, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            except RuntimeError:
                pass  # no sound device
        self.rows = [make_row(s, self.tracker, now) for s in sessions if s["sessionId"] in self.tracker.turns]
        self.rows += [done_row(s, took, stopped) for s, took, stopped, _ in self.tracker.done.values()]
        for name, used, resets in usage(now):
            old = self.limits.get(name)
            # Every session writes the file, so ignore older figures: use only grows until a reset.
            if not old or (resets // 60, used) >= (old[1] // 60, old[0]):
                self.limits[name] = used, resets
        self.limits = {name: limit for name, limit in self.limits.items() if limit[1] > now}

    # Drawing: positions are in unscaled pixels, px() turns them into real ones

    def px(self, n):
        return round(n * self.scale)

    def text(self, x, baseline, text, font, colour, anchor="w"):
        """Write on a baseline, so different sizes line up; returns the width."""
        self.canvas.create_text(x, self.px(baseline) + font.metrics("descent"), anchor=f"s{anchor}",
                                text=text, font=font, fill=colour)
        return font.measure(text)

    def fit(self, text, font, room):
        if font.measure(text) <= room:
            return text
        while text and font.measure(text + "…") > room:
            text = text[:-1]
        return text.rstrip() + "…"

    def draw(self, now):
        screens = monitors()
        if not self.rows or not screens:  # no screens for a moment while displays wake up
            self.root.withdraw()
            self.place = None
            return
        screen = next((m for m in screens if m.szDevice == self.device), screens[0])
        self.scale = screen.scale
        for font, size in (self.name_font, 14), (self.big_font, 22), (self.small_font, 12):
            font.configure(size=-self.px(size))
        self.canvas.delete("all")
        self.bars = {}
        for i, row in enumerate(self.rows):
            self.draw_row(row, self.ROW * i, i == self.hover)
        self.shown = {k: v for k, v in self.shown.items() if k in self.bars}
        height = self.ROW * len(self.rows)
        if self.limits:
            self.draw_limits(height, now)
            height += self.FOOTER
        area, px = screen.rcWork, self.px
        place = f"{px(self.WIDTH)}x{px(height)}+{area.left + px(self.GAP)}+{area.top + px(self.GAP)}"
        if place != self.place:
            self.place = place
            self.root.geometry(place)
            self.root.deiconify()
        if self.gliding:
            self.root.after_cancel(self.gliding)
        self.glide()

    def draw_row(self, row, y, hovered):
        px, left, right = self.px, self.px(self.PAD), self.px(self.WIDTH - self.PAD)
        background = mix(BG, AMBER, 0.13) if row.alert else BG
        if hovered:
            background = mix(background, TEXT, 0.05)
        self.canvas.create_rectangle(0, px(y), px(self.WIDTH), px(y + self.ROW), fill=background, width=0)
        if y:
            self.canvas.create_line(left, px(y), right, px(y), fill=TRACK)

        x = right
        if row.unit:
            x -= self.text(x, y + 31, row.unit, self.small_font, MUTED, "e") + px(4)
        x -= self.text(x, y + 31, row.headline, self.big_font, TEXT if row.unit else row.colour, "e")
        name = row.session.get("name") or Path(row.session.get("cwd", "Claude")).name
        self.text(left, y + 31, self.fit(name, self.name_font, x - left - px(14)), self.name_font, TEXT)

        x = right - self.text(right, y + 50, row.caption, self.small_font, MUTED, "e")
        self.text(left, y + 50, self.fit(row.detail, self.small_font, x - left - px(14)), self.small_font, MUTED)

        image = self.canvas_image(left, y + 60, right - left, 6)
        self.bars[row.session["sessionId"]] = image, row.progress, row.colour, mix(background, TEXT, 0.13), background

    def draw_limits(self, y, now):
        """The usage limits side by side, each with a bar of what is left; amber when nearly used up."""
        px, gap = self.px, 24
        width = (self.WIDTH - 2 * self.PAD - gap) / 2
        self.canvas.create_line(px(self.PAD), px(y), px(self.WIDTH - self.PAD), px(y), fill=TRACK)
        for i, (name, (used, resets)) in enumerate(self.limits.items()):
            left = self.PAD + (width + gap) * i
            low, share = used >= 85, max(0, 100 - used) / 100
            self.text(px(left), y + 21, name, self.small_font, MUTED)
            self.text(px(left + width), y + 21, f"{share:.0%} left", self.small_font, AMBER if low else TEXT, "e")
            image = self.canvas_image(px(left), y + 28, px(width), 4)
            image.put(bar_pixels(image.width(), image.height(), share, AMBER if low else MUTED, TRACK, BG))
            self.bars[name] = image, None, None, None, None  # Tk drops an image nobody holds
            when = datetime.fromtimestamp(resets).strftime("%H:%M" if resets - now < 86400 else "%a %H:%M")
            self.text(px(left), y + 48, f"Resets {when}", self.small_font, MUTED)

    def canvas_image(self, x, y, width, height):
        image = tk.PhotoImage(master=self.root, width=width, height=self.px(height))
        self.canvas.create_image(x, self.px(y), anchor="nw", image=image)
        return image

    def glide(self):
        """Paint the bars, easing towards any big change instead of jumping."""
        self.gliding = None
        animate, moving = animations_on(), False
        for key, (image, target, *colours) in self.bars.items():
            if target is None:
                continue
            shown = self.shown.get(key, 0 if animate else target)
            if animate and abs(target - shown) * image.width() > 1:
                shown += (target - shown) * 0.2
                moving = True
            else:
                shown = target
            self.shown[key] = shown
            image.put(bar_pixels(image.width(), image.height(), shown, *colours))
        if moving:
            self.gliding = self.root.after(33, self.glide)


def test():
    global CLAUDE, PROGRESS, ESTIMATES, USAGE
    import tempfile
    past = [(n, 1) for n in (70, 10, 20, 30, 40, 50, 60)]
    assert time_left(past, 0, 30) == 40 and time_left(past, 20, 30) == 30
    assert time_left(past, 100, 30) == 50 and time_left([], 0, 30) == 30  # always gives an ETA
    assert corrected(60, 20, []) == 40 and corrected(60, 100, []) == 5  # no history yet: Claude's own figure
    history = [(60, 60)] * 10 + [(1200, 300)] * 10  # right about short tasks, far too long about long ones
    assert round(corrected(60, 0, history)) == 60 and round(corrected(1200, 100, history)) == 200
    assert corrected(0, 0, history) > 0 and corrected(1200, 5000, history) == 2500
    assert [eta(0), eta(42), eta(58), eta(150), eta(3900)] == ["5 sec", "40 sec", "1 min", "2 min", "1h 05m"]
    assert mix("#000000", "#ffffff", 0.5) == "#808080"
    for share in (0, 0.5, 1):
        pixels = [line.split() for line in bar_pixels(40, 6, share, CORAL, TRACK, BG)[1:-1].split("} {")]
        assert [len(line) for line in pixels] == [40] * 6 and pixels[0][0] != CORAL and pixels[3][3] == CORAL
        assert (pixels[3][36] == CORAL) == (share == 1) and (pixels[3][15] == CORAL) == (share >= 0.5)
    assert not still_running(4_000_000_000, "1")
    assert monitors()[0].dwFlags & 1
    keep_awake(True)
    assert keep_awake(False) == 0x80000001 and keep_awake(False) == 0x80000000

    with tempfile.TemporaryDirectory() as folder:
        CLAUDE = PROGRESS = Path(folder)
        ESTIMATES, USAGE = CLAUDE / "estimates", CLAUDE / "usage"
        now = time.time()
        s = {"status": "busy", "sessionId": "x", "promptedAt": (now - 20) * 1000, "statusUpdatedAt": 1}
        report = PROGRESS / "x"

        t = Tracker()
        t.past = [seconds for seconds, _ in past]
        t.update([s], now)
        row = make_row(s, t, now)
        assert (row.progress, row.headline, row.unit, row.detail) == (0.4, "30", "sec left", "Rough guess from past chats")
        report.write_text("2/5 60 Rendering scene 4\n")
        row = make_row(s, t, now)
        assert abs(row.progress - 0.25) < 0.01 and (row.headline, row.unit) == ("1", "min left")
        assert row.detail == "Step 3 of 5  ·  Rendering scene 4" and not row.alert
        t.history = [(60, 120)] * 10
        assert make_row(s, t, now).headline == "2"  # corrected for past underestimates
        report.write_text("2/5 7200")
        assert make_row(s, t, now).headline == "4h 00m"
        report.write_text("2/5 60 Rendering scene 4\n")
        row = make_row({**s, "status": "waiting"}, t, now)
        assert row.alert and row.caption == "then 2 min"
        assert done_row(s, 90, True).headline == "Stopped" and done_row(s, 90, False).colour == GREEN
        assert reported("x", now + 60) is None  # written during an earlier turn

        t = Tracker()
        assert t.update([s], now) is None
        assert t.update([], now + 2) is None and "x" in t.turns  # unreadable for a moment
        assert t.working()
        assert t.update([{**s, "status": "idle"}], now + 120) == DONE_SOUND
        assert round(t.done["x"][1]) == 140 and not t.done["x"][2] and not t.turns and not t.working()
        assert ESTIMATES.read_text().startswith("60 1") and len(t.history) == len(t.past) == 1  # learns at once
        assert t.update([{**s, "status": "idle"}], now + 121) is None  # announced once
        t.update([], now + 200)
        assert not t.done
        again = {**s, "statusUpdatedAt": (now + 300) * 1000}  # resumed by a background job, same promptedAt
        t.update([again], now + 300)
        assert make_row(again, t, now + 310).detail == "Rough guess from past chats"
        assert t.update([{**again, "status": "idle"}], now + 303) is None and round(t.done["x"][1]) == 3
        assert len(t.history) == 1  # the old estimate is not counted twice

        t = Tracker()
        t.update([s], now)
        assert t.update([{**s, "status": "waiting"}], now + 1) == LOOK_SOUND
        assert t.update([{**s, "status": "waiting"}], now + 2) is None and not t.working()
        t.update([{**s, "status": "shell"}], now + 3)
        assert t.working()  # a background job counts
        t.update([{**s, "status": "idle"}], now + 9)
        assert len(ESTIMATES.read_text().splitlines()) == 1  # waiting for the user is not recorded

        t = Tracker()
        t.update([s], now)
        assert t.update([s], now + 50) is None and not t.turns["x"]["quiet"]
        assert t.update([s], now + QUIET + 5) == LOOK_SOUND and t.turns["x"]["quiet"]
        report.write_text("2/5 900")  # a long job Claude said would take 15 minutes
        assert t.update([s], now + QUIET + 9) is None and not t.turns["x"]["quiet"]

        (CLAUDE / "projects/p").mkdir(parents=True)
        stamp = datetime.fromtimestamp(now).astimezone().isoformat()
        (CLAUDE / "projects/p/x.jsonl").write_text(json.dumps({"type": "user", "timestamp": stamp, "message": {
            "content": [{"type": "text", "text": "[Request interrupted by user]"}]}}))
        assert interrupted("x", now - 20) and not interrupted("x", now + 20)

        ESTIMATES.write_text("60 90\nhalf a li\n0 5\n30 20\n")
        assert past_estimates() == [(60, 90), (30, 20)]  # one bad line does not lose the rest
        USAGE.write_text(json.dumps({"rate_limits": {"five_hour": {"used_percentage": 40, "resets_at": now + 9},
                                                     "seven_day": {"used_percentage": 9, "resets_at": now - 9}}}))
        assert usage(now) == [("5-hour", 40, now + 9)]
        for bad in "{", '{"rate_limits": {"five_hour": {"used_percentage": 0, "resets_at": null}}}':
            USAGE.write_text(bad)
            assert usage(now) == []
        (CLAUDE / "sessions").mkdir()
        (CLAUDE / "sessions/1.json").write_text(json.dumps({"status": "busy", "statusUpdatedAt": 1,
                                                            "pid": os.getpid(), "procStart": None}))
        assert live_sessions() == []
        assert started({"promptedAt": None, "statusUpdatedAt": 5000}) == 5
    print("ok")


if __name__ == "__main__":
    shcore.SetProcessDpiAwareness(2)  # real pixels on every monitor
    if "--test" in sys.argv:
        test()
    elif only_copy():
        try:
            PROGRESS.mkdir(exist_ok=True)
            for old in PROGRESS.iterdir():
                if old.stat().st_mtime < time.time() - 7 * 86400:
                    old.unlink()
            overlay = Overlay()
            overlay.tick()
            overlay.root.mainloop()
        except Exception:
            log_error(*sys.exc_info())  # pythonw has no console to show it on
            raise
