"""Thing's PC agent: Gemini chooses from a fixed set of safe Windows tools and can chain steps.

The OpenJarvis agent pattern (model -> tool calls -> results -> model ... -> spoken answer) on
Thing's own voice pipeline. "Close Chrome, open Notepad and write my shopping list" becomes
close_app -> open_app -> type_text, each step reported to the page as {"type": "agent"}.

Safety, by design:
  * a fixed allow-list of tools; there is no shell, Run dialog or script tool
  * shells, terminals and the registry editor cannot be opened, and nothing is typed or
    key-pressed into them (that would be arbitrary command execution by another route)
  * only documents and folders under the user's home open; programs and scripts never do
  * risky tools (force-closing apps, sleep / shutdown / restart) ask out loud first:
    "Shall I shut down the computer?" -> the next "yes" runs it, anything else cancels
Without a Gemini key, or when Gemini is unreachable, run() returns None and Thing falls back
to its fixed voice commands (skills.py), so offline behaviour is unchanged.
"""
import base64, ctypes, io, json, os, re, subprocess, threading, time, urllib.error, urllib.request
import ctypes.wintypes as wt
from pathlib import Path

import psutil

import skills

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_STEPS = 8
PENDING_S = 30

_cfg = {"key": "", "models": []}
_pending = {"tool": None, "args": None, "text": "", "t": 0.0}
_timers = []


def configure(key, *models):
    _cfg["key"] = (key or "").strip()
    _cfg["models"] = [m for m in models if m]


def available():
    return bool(_cfg["key"] and _cfg["models"])


# ---------------------------------------------------------------- routing
_VERBS = (r"open|close|quit|exit|switch|minimi[sz]e|maximi[sz]e|restore|snap|move|put|bring|type|write|"
          r"press|hit|find|search|look up|show|turn|set|increase|decrease|raise|lower|mute|unmute|play|"
          r"pause|resume|skip|next|previous|take|copy|paste|read|lock|launch|start|go to|save|empty")
_LEAD = r"^(?:(?:hey\s+|ok\s+)?thing[\s,]+)?(?:please\s+|can you\s+|could you\s+|would you\s+|will you\s+)*"
_ACTION = re.compile(_LEAD + rf"(?:{_VERBS})\b", re.IGNORECASE)
_THEN = re.compile(rf"(?:,|\band\b|\bthen\b|\bafter that\b)\s+(?:then\s+)?(?:{_VERBS})\b", re.IGNORECASE)
_ASKS = re.compile(r"\b(?:what(?:'s| is) on (?:my|the) screen|describe (?:my|the) screen|read (?:my|the) screen|"
                   r"what (?:windows|apps) are open|(?:which|what) app is using|how much (?:battery|ram|memory|"
                   r"cpu|disk|storage)|(?:cpu|ram|memory) usage|system (?:info|information)|set (?:a|an) "
                   r"(?:timer|alarm)|timer for|remind me in)\b", re.IGNORECASE)


def compound(text):
    """Two or more actions in one sentence: the agent plans them; the fixed commands would drop all but one."""
    t = " ".join(text.split())
    return bool(_ACTION.search(t) and _THEN.search(t))


def wants(text):
    """Does this utterance ask Thing to do something on the PC?"""
    t = " ".join(text.split())
    return available() and bool(_ACTION.search(t) or _ASKS.search(t))


# ---------------------------------------------------------------- Windows plumbing (ctypes)
user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
user32.GetForegroundWindow.restype = wt.HWND
_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9
WM_CLOSE = 0x0010
KEYUP, UNICODE, EXTENDED = 0x2, 0x4, 0x1


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


def _key_event(vk=0, scan=0, flags=0):
    return _INPUT(type=1, u=_INPUTUNION(ki=_KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))


def _send(events):
    for i in range(0, len(events), 60):          # small batches so slow apps keep up
        chunk = events[i:i + 60]
        user32.SendInput(len(chunk), (_INPUT * len(chunk))(*chunk), ctypes.sizeof(_INPUT))
        time.sleep(0.015)


def _title(h):
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return buf.value


def _class(h):
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(h, buf, 128)
    return buf.value


def _proc(h):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    try:
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


def _cloaked(h):
    val = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(val), ctypes.sizeof(val))
    return bool(val.value)


def windows():
    """Visible top-level app windows: [(hwnd, title, process)]."""
    found = []

    def cb(h, _):
        if user32.IsWindowVisible(h) and not _cloaked(h) and not (user32.GetWindowLongW(h, -20) & 0x80):
            t = _title(h)
            if t and t not in ("Program Manager", "Windows Input Experience"):
                found.append((h, t, _proc(h)))
        return True
    user32.EnumWindows(_ENUM(cb), 0)
    return found


def _find_window(query):
    q = query.lower().strip(" .")
    best = None
    for h, t, p in windows():
        score = 3 if q == t.lower() else 2 if q in t.lower() else 1 if q.replace(" ", "") in p else 0
        if score and (not best or score > best[0]):
            best = (score, h, t)
    return (best[1], best[2]) if best else (None, None)


def _focus(h):
    if user32.IsIconic(h):
        user32.ShowWindow(h, SW_RESTORE)
    _send([_key_event(0x12), _key_event(0x12, flags=KEYUP)])     # Alt tap unlocks SetForegroundWindow
    user32.SetForegroundWindow(h)
    time.sleep(0.25)


# Typing or key presses here would run commands: never.
SHELLS = {"cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "wt.exe", "conhost.exe",
          "openconsole.exe", "wsl.exe", "bash.exe", "regedit.exe", "mmc.exe", "powershell_ise.exe"}
SHELL_NAMES = re.compile(r"\b(cmd|command prompt|powershell|pwsh|terminal|console|regedit|registry|wsl|bash|"
                         r"run dialog|group policy|task scheduler)\b", re.IGNORECASE)


def _foreground_unsafe():
    h = user32.GetForegroundWindow()
    if not h:
        return None
    if _proc(h) in SHELLS:
        return "a command window"
    if _class(h) == "#32770" and _title(h).lower() == "run":
        return "the Run dialog"
    return None


# ---------------------------------------------------------------- tools
def t_list_windows():
    return [t for _, t, _ in windows()][:25] or "No app windows are open."


def t_window(title, action):
    h, t = _find_window(title)
    if not h:
        return f"No open window matches '{title}'."
    if action == "focus":
        _focus(h)
    elif action == "minimize":
        user32.ShowWindow(h, SW_MINIMIZE)
    elif action == "maximize":
        user32.ShowWindow(h, SW_MAXIMIZE)
        _focus(h)
    elif action == "restore":
        user32.ShowWindow(h, SW_RESTORE)
        _focus(h)
    elif action == "close":
        user32.PostMessageW(h, WM_CLOSE, 0, 0)       # graceful: the app still asks to save
    elif action in ("snap_left", "snap_right"):
        area = wt.RECT()
        user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)
        user32.ShowWindow(h, SW_RESTORE)
        half = (area.right - area.left) // 2
        x = area.left if action == "snap_left" else area.left + half
        user32.MoveWindow(h, x, area.top, half, area.bottom - area.top, True)
        _focus(h)
    else:
        return f"Unknown window action {action}."
    return f"{action.replace('_', ' ')} done: {t}"


def t_show_desktop():
    return skills._minimize_all()


def t_open_app(name):
    if SHELL_NAMES.search(name):
        return "Refused: command shells, terminals and system admin tools are not allowed."
    before = {h for h, _, _ in windows()}
    msg = skills._open_app(name)
    if msg.startswith("I do not know"):
        return msg
    word = name.lower().split()[0] if name.split() else name
    deadline = time.time() + 8
    while time.time() < deadline:                    # wait for its window so the next step lands in it
        time.sleep(0.4)
        fresh = [(h, t, p) for h, t, p in windows() if h not in before]
        hit = next(((h, t) for h, t, p in fresh if word in t.lower() or word in p), None) or \
            (fresh[0][:2] if fresh else None)
        if hit:
            _focus(hit[0])
            return f"{msg} Window ready and focused: {hit[1]}"
    return msg + " (no new window seen yet; it may already have been open)"


def t_close_app(name):
    return skills._close_app(name)


def t_type_text(text):
    bad = _foreground_unsafe()
    if bad:
        return f"Refused: the focused window is {bad}; I never type into it."
    events = []
    for ch in text[:4000]:
        if ch == "\r":
            continue
        if ch in "\n\t":
            vk = 0x0D if ch == "\n" else 0x09
            events += [_key_event(vk), _key_event(vk, flags=KEYUP)]
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            code = int.from_bytes(units[i:i + 2], "little")
            events += [_key_event(scan=code, flags=UNICODE), _key_event(scan=code, flags=UNICODE | KEYUP)]
    _send(events)
    return f"Typed {len(text)} characters into {_title(user32.GetForegroundWindow()) or 'the focused window'}."


VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "windows": 0x5B,
      "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
      "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
      "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
      "printscreen": 0x2C, **{f"f{i}": 0x6F + i for i in range(1, 13)}}
EXTENDED_VK = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27}
BLOCKED_COMBOS = {frozenset({"win", "r"}), frozenset({"win", "x"}), frozenset({"ctrl", "shift", "esc"})}


def t_press_keys(keys):
    names = [k.strip().lower() for k in re.split(r"[+\s]+", keys) if k.strip()]
    norm = {"control": "ctrl", "windows": "win", "escape": "esc"}
    if frozenset(norm.get(n, n) for n in names) in BLOCKED_COMBOS:
        return f"Refused: {keys} opens a command or admin menu."
    bad = _foreground_unsafe()
    if bad:
        return f"Refused: the focused window is {bad}; I never press keys in it."
    codes = []
    for n in names:
        if n in VK:
            codes.append(VK[n])
        elif len(n) == 1 and n.isalnum():
            codes.append(ord(n.upper()))
        else:
            return f"Unknown key '{n}'."
    flag = lambda c: EXTENDED if c in EXTENDED_VK else 0
    _send([_key_event(c, flags=flag(c)) for c in codes] +
          [_key_event(c, flags=flag(c) | KEYUP) for c in reversed(codes)])
    return f"Pressed {keys}."


def t_volume(action, steps=5):
    return skills._volume(action, max(1, min(25, int(steps))))


def t_media(action):
    key = {"play_pause": (179, "Play or pause."), "next": (176, "Next track."), "previous": (177, "Previous track.")}
    return skills._media(*key[action])


def t_brightness(change):
    return skills._brightness(max(-100, min(100, int(change))))


SETTINGS = {"display": "display", "sound": "sound", "bluetooth": "bluetooth", "wifi": "network-wifi",
            "network": "network", "battery": "batterysaver", "power": "powersleep", "apps": "appsfeatures",
            "update": "windowsupdate", "personalization": "personalization", "wallpaper": "personalization-background",
            "notifications": "notifications", "privacy": "privacy", "storage": "storagesense",
            "mouse": "mousetouchpad", "keyboard": "typing", "time": "dateandtime", "about": "about"}


def t_open_settings(page):
    os.startfile("ms-settings:" + SETTINGS[page])
    return f"Opened {page} settings."


def t_open_website(url):
    if not re.match(r"^https?://[\w.-]+", url):
        url = "https://" + url.lstrip("/")
    if not re.match(r"^https?://[\w.-]+\.[a-z]{2,}", url, re.IGNORECASE):
        return "That does not look like a website address."
    return skills._web(url, f"Opened {url}.")


def t_search_web(query):
    return skills._search_web(query)


def t_play_youtube(query):
    return skills._play_song(query)


USER_DIRS = ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "OneDrive")
NEVER_OPEN = {".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
              ".msi", ".msp", ".lnk", ".scr", ".pif", ".reg", ".hta", ".jar", ".py", ".pyw", ".cpl", ".url",
              ".application", ".appref-ms", ".dll", ".sys", ".inf", ".scf", ".msc"}


def t_find_files(name, folder=""):
    words = [w for w in re.split(r"\W+", name.lower()) if w]
    roots = [Path.home() / d for d in USER_DIRS if not folder or d.lower() == folder.lower()]
    hits, deadline = [], time.time() + 3
    for root in roots:
        stack = [(root, 0)]
        while stack and time.time() < deadline:
            path, depth = stack.pop()
            try:
                for e in os.scandir(path):
                    if e.name.startswith((".", "$")) or e.name in ("node_modules", "AppData"):
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if depth < 5:
                            stack.append((e.path, depth + 1))
                    if all(w in e.name.lower() for w in words):
                        hits.append((e.stat().st_mtime, e.path))
            except OSError:
                continue
    hits.sort(reverse=True)
    return [p for _, p in hits[:8]] or f"No files named like '{name}' in your user folders."


def t_open_file(path):
    p = Path(path).expanduser().resolve()
    home = Path.home().resolve()
    if home not in p.parents and p != home:
        return "Refused: I only open files inside your user folders."
    if not p.exists():
        return "That file does not exist."
    if p.is_file() and p.suffix.lower() in NEVER_OPEN:
        return f"Refused: {p.suffix} files are programs or scripts, and I never run those."
    os.startfile(str(p))
    return f"Opened {p.name}."


def t_open_folder(name):
    return skills._open_folder(name)


def t_system_info():
    vm, disk = psutil.virtual_memory(), psutil.disk_usage(str(Path.home().anchor))
    bat = psutil.sensors_battery()
    procs = sorted(psutil.process_iter(["name", "memory_info"]),
                   key=lambda p: p.info["memory_info"].rss if p.info["memory_info"] else 0, reverse=True)
    return {"cpu_percent": psutil.cpu_percent(interval=0.4), "ram_used_percent": vm.percent,
            "ram_free_gb": round(vm.available / 2**30, 1), "disk_free_gb": round(disk.free / 2**30, 1),
            "battery_percent": round(bat.percent) if bat else None, "plugged_in": bat.power_plugged if bat else None,
            "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
            "top_memory_apps": [p.info["name"] for p in procs[:5]]}


def t_read_clipboard():
    return skills._clipboard()


def t_write_clipboard(text):
    subprocess.run(["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"], input=text[:10000],
                   text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return "Copied to the clipboard."


def t_screenshot():
    return skills._screenshot()


def t_describe_screen(question="What is on the screen?"):
    from PIL import ImageGrab
    img = ImageGrab.grab()
    img.thumbnail((1280, 1280))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=70)
    body = {"contents": [{"role": "user", "parts": [
        {"text": question + " Answer in two short spoken sentences."},
        {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}]}]}
    out = _gemini(body)
    return _text(out) if out else "I could not look at the screen right now."


def t_set_timer(minutes, label="timer"):
    minutes = max(0.1, min(24 * 60, float(minutes)))
    say = _cfg.get("announce")
    msg = f"Your {label} is done." if label != "timer" else "Time is up."

    def ring():
        if say:
            say(msg)
        else:
            skills._ps("[console]::beep(880,600)")
    t = threading.Timer(minutes * 60, ring)
    t.daemon = True
    t.start()
    _timers.append(t)
    return f"Timer set for {minutes:g} minutes ({label})."


def t_power(action):
    if action == "lock":
        user32.LockWorkStation()
        return "Locked."
    if action == "sleep":
        return skills._sleep_pc()
    if action == "cancel_shutdown":
        return skills._power("cancel")
    return skills._power("off" if action == "shutdown" else "restart")


def _s(**props):
    return {"type": "object", "properties": props, "required": [k for k, v in props.items() if not v.pop("opt", False)]}


S = lambda d, **k: {"type": "string", "description": d, **k}
N = lambda d, **k: {"type": "number", "description": d, **k}
# name: (function, description, parameters, step label, risky -> spoken question or None)
TOOLS = {
    "list_windows": (t_list_windows, "List the titles of open app windows.", _s(), "Checking open windows", None),
    "window": (t_window, "Act on an open window found by part of its title or app name.",
               _s(title=S("Part of the window title or app name, e.g. 'chrome', 'notepad'."),
                  action=S("What to do.", enum=["focus", "minimize", "maximize", "restore", "close",
                                                "snap_left", "snap_right"])),
               "{action} {title}", None),
    "show_desktop": (t_show_desktop, "Minimize every window and show the desktop.", _s(), "Showing the desktop", None),
    "open_app": (t_open_app, "Open an installed app or a well-known website by name and focus its window.",
                 _s(name=S("App name, e.g. 'notepad', 'chrome', 'spotify', 'word'.")), "Opening {name}", None),
    "close_app": (t_close_app, "Close every window of an app (forces it closed if it does not respond).",
                  _s(name=S("App name.")), "Closing {name}",
                  lambda a: f"Shall I close {a.get('name', 'that app')}? Unsaved work could be lost."),
    "type_text": (t_type_text, "Type text into the focused window, as if on the keyboard. Newlines press Enter.",
                  _s(text=S("The exact text to type.")), "Typing", None),
    "press_keys": (t_press_keys, "Press a key or shortcut in the focused window, e.g. 'ctrl+s', 'alt+tab', 'enter'.",
                   _s(keys=S("Keys joined by +.")), "Pressing {keys}", None),
    "volume": (t_volume, "Change the speaker volume.",
               _s(action=S("Direction.", enum=["up", "down", "mute"]), steps=N("Key steps 1-25 (2% each).", opt=True)),
               "Volume {action}", None),
    "media": (t_media, "Control music or video playback.",
              _s(action=S("Media key.", enum=["play_pause", "next", "previous"])), "Media {action}", None),
    "brightness": (t_brightness, "Change screen brightness by a percentage.",
                   _s(change=N("Percent change, -100 to 100.")), "Brightness {change}", None),
    "open_settings": (t_open_settings, "Open a Windows Settings page.",
                      _s(page=S("Settings page.", enum=sorted(SETTINGS))), "Opening {page} settings", None),
    "open_website": (t_open_website, "Open a website address in the browser.",
                     _s(url=S("Address, e.g. 'github.com'.")), "Opening {url}", None),
    "search_web": (t_search_web, "Search Google in the browser.", _s(query=S("Search words.")), "Searching {query}", None),
    "play_youtube": (t_play_youtube, "Play a song or video on YouTube.", _s(query=S("What to play.")),
                     "Playing {query}", None),
    "find_files": (t_find_files, "Find files or folders by name in the user's Desktop, Documents, Downloads, "
                   "Pictures, Music, Videos and OneDrive. Returns full paths, newest first.",
                   _s(name=S("Words in the file name."), folder=S("Limit to one of those folders.", opt=True)),
                   "Searching files for {name}", None),
    "open_file": (t_open_file, "Open a document, picture, video or folder by full path (from find_files).",
                  _s(path=S("Full path.")), "Opening a file", None),
    "open_folder": (t_open_folder, "Open one of the user's standard folders.",
                    _s(name=S("Folder.", enum=sorted(skills.FOLDERS))), "Opening {name}", None),
    "system_info": (t_system_info, "CPU, memory, disk, battery, uptime and the apps using the most memory.",
                    _s(), "Checking the system", None),
    "read_clipboard": (t_read_clipboard, "Read the text on the clipboard.", _s(), "Reading the clipboard", None),
    "write_clipboard": (t_write_clipboard, "Put text on the clipboard.", _s(text=S("Text to copy.")),
                        "Copying to the clipboard", None),
    "screenshot": (t_screenshot, "Save a screenshot to the Pictures folder.", _s(), "Taking a screenshot", None),
    "describe_screen": (t_describe_screen, "Look at the screen and answer a question about what is shown.",
                        _s(question=S("What to find out.", opt=True)), "Looking at the screen", None),
    "set_timer": (t_set_timer, "Start a countdown; Thing speaks when it ends.",
                  _s(minutes=N("Minutes, decimals allowed."), label=S("Short name, e.g. 'tea'.", opt=True)),
                  "Timer {minutes} min", None),
    "power": (t_power, "Lock, sleep, shut down or restart the PC, or cancel a pending shutdown.",
              _s(action=S("Power action.", enum=["lock", "sleep", "shutdown", "restart", "cancel_shutdown"])),
              "Power {action}",
              lambda a: {"sleep": "Shall I put the computer to sleep?", "shutdown": "Shall I shut down the computer?",
                         "restart": "Shall I restart the computer?"}.get(a.get("action"))),
}

AGENT_RULES = (
    "\n\nPC CONTROL: you are operating this Windows laptop for the user through the provided tools. "
    "Do what they ask with the tools, step by step and in order; each tool result tells you what happened. "
    "Never claim something happened unless a tool confirmed it. If a tool fails, try one sensible alternative, "
    "then say briefly what went wrong. To write text into an app, open it first, then type. "
    "When finished, reply with one or two short spoken sentences in your current character: no lists, "
    "no markdown, no full file paths (say the file name).")


def declarations():
    return [{"name": n, "description": d, **({"parameters": p} if p["properties"] else {})}
            for n, (_, d, p, _, _) in TOOLS.items()]


def _label(name, args):
    try:
        return TOOLS[name][3].format(**{k: str(v).replace("_", " ") for k, v in args.items()})
    except (KeyError, IndexError):
        return name.replace("_", " ")


def execute(name, args):
    fn = TOOLS[name][0]
    try:
        result = fn(**args)
    except Exception as exc:
        return f"Error: {exc}"
    return result if isinstance(result, (str, dict)) else {"result": result}


# ---------------------------------------------------------------- Gemini
def _post(model, body):
    req = urllib.request.Request(GEMINI_URL.format(model=model), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": _cfg["key"]})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def _gemini(body):
    """First model that answers, else None (busy, retired, offline)."""
    for model in _cfg["models"]:
        b = dict(body)
        gen = dict(b.get("generationConfig") or {}, maxOutputTokens=2048)
        if model.startswith("gemini-3"):
            gen["thinkingConfig"] = {"thinkingLevel": "low"}
        elif "2.5" in model or model == "gemini-flash-latest":
            gen["thinkingConfig"] = {"thinkingBudget": 0}
        b["generationConfig"] = gen
        for attempt in (0, 1):
            try:
                return _post(model, b)
            except urllib.error.HTTPError as exc:
                if exc.code in (500, 503) and attempt == 0:      # "high demand": one short retry
                    time.sleep(1.5)
                    continue
                if exc.code in (400, 401, 403):
                    print("pc_agent:", model, exc.code, exc.read()[:200], flush=True)
                break                                            # 429 quota / retired: next model
            except (urllib.error.URLError, TimeoutError, OSError):
                return None
    return None


def _parts(resp):
    try:
        return resp["candidates"][0]["content"].get("parts") or []
    except (KeyError, IndexError, TypeError):
        return []


def _text(resp):
    return " ".join(p["text"].strip() for p in _parts(resp) if p.get("text") and not p.get("thought")).strip()


def run(user_text, system, history=(), on_step=None, announce=None):
    """Carry out a spoken PC request. Returns the sentence to speak, or None to fall back."""
    if not available():
        return None
    if announce:
        _cfg["announce"] = announce
    contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                for m in history if m.get("content")]
    contents.append({"role": "user", "parts": [{"text": user_text}]})
    body = {"system_instruction": {"parts": [{"text": system + AGENT_RULES}]},
            "tools": [{"functionDeclarations": declarations()}], "contents": contents}
    did = False
    for _ in range(MAX_STEPS):
        resp = _gemini(body)
        if resp is None:
            return "I could not reach my cloud brain to finish that." if did else None
        parts = _parts(resp)
        calls = [p["functionCall"] for p in parts if p.get("functionCall")]
        if not calls:
            return _text(resp) or ("Done." if did else None)
        contents.append({"role": "model", "parts": parts})    # as returned: keeps Gemini 3 thought signatures
        answers = []
        for call in calls:
            name, args = call.get("name"), dict(call.get("args") or {})
            if name not in TOOLS:
                answers.append({"functionResponse": {"name": name, "response": {"result": "Unknown tool."}}})
                continue
            risky = TOOLS[name][4]
            question = risky(args) if risky else None
            if question:
                _pending.update(tool=name, args=args, text=question, t=time.time())
                return question + " Say yes or no."
            if on_step:
                on_step(_label(name, args))
            result = execute(name, args)
            did = True
            answers.append({"functionResponse": {"name": name, "response": {"result": result}}})
        contents.append({"role": "user", "parts": answers})
    return "I stopped there; that was more steps than I take at once."


# ---------------------------------------------------------------- spoken confirmation
_YES = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?|do it|go ahead|confirm(?:ed)?|please do|ஆமா|சரி)\b", re.IGNORECASE)


def pending_text():
    if _pending["tool"] and time.time() - _pending["t"] > PENDING_S:
        clear_pending()
    return _pending["text"] if _pending["tool"] else ""


def clear_pending():
    _pending.update(tool=None, args=None, text="", t=0.0)


def answer_pending(text):
    """The reply when this utterance answers a pending question, else None (the question lapses)."""
    if not pending_text():
        return None
    name, args = _pending["tool"], _pending["args"]
    clear_pending()
    words = re.sub(r"^(?:(?:hey\s+)?thing[\s,]+)", "", " ".join(text.split()), flags=re.IGNORECASE).strip(" .!")
    if _YES.match(words):
        result = execute(name, args)
        return result if isinstance(result, str) else "Done."
    if re.match(r"^(?:no|nope|cancel|stop|don't|do not|never mind|leave it|வேண்டாம்)\b", words, re.IGNORECASE):
        return "Okay, I will leave it."
    return None
