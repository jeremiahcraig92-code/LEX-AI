#!/usr/bin/env python3
"""
LEX - Groq-powered personal desktop assistant.

Install (Python 3.10+):
    pip install groq psutil pyautogui pyperclip pillow sounddevice numpy pyttsx3 ddgs

Run:
    python main.py            # type to LEX
    python main.py --talk     # natural voice conversation (mic in, voice out)

Your Groq key: get one free at https://console.groq.com/keys
(LEX loads GROQ_API_KEY and GROQ_MODEL from the project .env file.)

Permissions: LEX asks before opening apps, reading a new folder, writing
files, running commands, controlling the mouse/keyboard, or any power action.
"""

import argparse
import base64
import collections
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
import webbrowser
from datetime import datetime
from pathlib import Path

import groq as groq_lib
import psutil
from groq import Groq
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=True)

# Optional dependencies -------------------------------------------------------
try:
    import pyautogui

    pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort
    pyautogui.PAUSE = 0.15
except Exception:
    pyautogui = None
try:
    import pyperclip
except Exception:
    pyperclip = None
try:
    import pyttsx3
except Exception:
    pyttsx3 = None
try:
    import numpy as np
    import sounddevice as sd
except Exception:
    np = sd = None
try:
    from ddgs import DDGS
except Exception:
    try:
        from duckduckgo_search import DDGS
    except Exception:
        DDGS = None

# ------------------------------------------------------------------ settings
OWNER = os.getenv("LEX_OWNER", "Craig")
ASSISTANT_NAME = "LEX"
HOME_LOCATION = os.getenv("LEX_HOME_LOCATION", "")  # optional, e.g. "Kampala, Uganda"

# Model names - check https://console.groq.com/docs/models if one stops working
CHAT_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "qwen/qwen3.8-27b")
STT_MODEL = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")
STT_LANGUAGE = os.getenv("GROQ_STT_LANGUAGE", "en")  # empty = auto-detect

AUTO_APPROVE = False               # True = never ask permission (not recommended)
voice_on = False                   # True = LEX speaks his replies
talk_mode = False                  # True = you talk, LEX listens
MAX_OUTPUT_CHARS = 6000
MAX_HISTORY_MESSAGES = 40

DATA_DIR = Path.home() / ".lex"
DATA_FILE = DATA_DIR / "data.json"
KEY_FILE = DATA_DIR / "groq_key"
LOG_FILE = DATA_DIR / "transcript.log"

BLOCKED_PATTERNS = [
    r"rm\s+-rf\s+/(\s|$)", r"rm\s+-rf\s+~", r"mkfs", r"dd\s+if=", r":\(\)\s*\{",
    r"format\s+[a-z]:", r"del\s+/[sq]\s+.*[a-z]:\\\s*$", r">\s*/dev/sd",
]

client: Groq = None  # type: ignore[assignment]
gui_allowed = False
_lock = threading.RLock()
_speech_lock = threading.Lock()
_trusted: set = set()
_session_folders: set = set()


# ---------------------------------------------------------------- persistence
def load_data() -> dict:
    with _lock:
        try:
            d = json.loads(DATA_FILE.read_text(encoding="utf-8")) if DATA_FILE.exists() else {}
        except Exception:
            d = {}
    for k in ("memory", "todos", "reminders", "granted_folders"):
        d.setdefault(k, [])
    d.setdefault("next_id", 1)
    return d


def save_data(d: dict) -> None:
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        DATA_FILE.write_text(json.dumps(d, indent=2), encoding="utf-8")


def new_id(d: dict) -> int:
    i = d["next_id"]
    d["next_id"] += 1
    return i


def log(role: str, text: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {role}: {text}\n")
    except Exception:
        pass


# --------------------------------------------------------------------- helpers
def as_bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "yes")


def confirm(prompt: str, key: str | None = None) -> bool:
    """Ask permission. If key is given, the user may answer 'a' to always allow it this session."""
    if AUTO_APPROVE or (key and key in _trusted):
        return True
    opts = "[y]es / [n]o" + (" / [a]lways this session" if key else "")
    ans = input(f"\n⚠️  {prompt}\n   Allow, {OWNER}? {opts}: ").strip().lower()
    if key and ans in ("a", "always"):
        _trusted.add(key)
        return True
    return ans in ("y", "yes")


def check_access(path: Path) -> str | None:
    """Folder-level permission for reading. Returns an error string if denied."""
    target = (path if path.is_dir() else path.parent).resolve()
    d = load_data()
    granted = [Path(g) for g in d["granted_folders"]] + list(_session_folders)
    if AUTO_APPROVE or any(target == g or g in target.parents for g in granted):
        return None
    ans = input(f"\n📂 {ASSISTANT_NAME} wants to access the folder:\n   {target}\n"
                f"   Allow, {OWNER}? [y]es this session / [a]lways / [n]o: ").strip().lower()
    if ans in ("a", "always"):
        d["granted_folders"].append(str(target))
        save_data(d)
    elif ans in ("y", "yes"):
        _session_folders.add(target)
    else:
        return f"User denied access to {target}."
    return None


def truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n...[truncated {len(text) - MAX_OUTPUT_CHARS} chars]"


def greeting() -> str:
    h = datetime.now().hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"


def current_time() -> str:
    return datetime.now().strftime("%A, %d %B %Y, %H:%M")


def load_config() -> None:
    """Load the project .env file. Environment variables from Windows are overridden."""
    load_dotenv(BASE_DIR / ".env", override=True)


def get_api_key() -> str:
    """Get the Groq key from .env, environment, or the local fallback key file."""
    load_config()
    key = (os.environ.get("GROQ_API_KEY") or
           (KEY_FILE.read_text(encoding="utf-8").strip() if KEY_FILE.exists() else ""))
    key = key.strip()
    if key.lower() in {"put_your_groq_api_key_here", "your_actual_api_key", "paste_your_groq_api_key_here"}:
        return ""
    return key



# ----------------------------------------------------------------- voice I/O
def speak(text: str) -> None:
    if not (voice_on and pyttsx3):
        return
    clean = re.sub(r"[*_`#>|]+", "", text).strip()
    if not clean:
        return
    with _speech_lock:
        try:
            engine = pyttsx3.init()
            engine.setProperty("rate", 180)
            engine.say(clean[:800])
            engine.runAndWait()
        except Exception:
            pass


def record_speech(max_seconds: int = 30, silence_seconds: float = 1.2) -> bytes | None:
    """Record from the mic until you stop talking. Returns WAV bytes (or None if nothing heard)."""
    rate, block = 16000, 1600  # 0.1s blocks
    preroll = collections.deque(maxlen=3)
    frames, started, silent, waited = [], False, 0.0, 0.0
    with sd.InputStream(samplerate=rate, channels=1, dtype="int16", blocksize=block) as stream:
        ambient = [float(np.sqrt(np.mean(stream.read(block)[0].astype(np.float32) ** 2))) for _ in range(5)]
        threshold = max(250.0, (sum(ambient) / len(ambient)) * 2.5 + 100)
        while True:
            data, _ = stream.read(block)
            rms = float(np.sqrt(np.mean(data.astype(np.float32) ** 2)))
            if not started:
                preroll.append(data.copy())
                if rms > threshold:
                    started = True
                    frames.extend(preroll)
                else:
                    waited += 0.1
                    if waited > 12:
                        return None
                continue
            frames.append(data.copy())
            silent = 0.0 if rms > threshold else silent + 0.1
            if silent >= silence_seconds or len(frames) * 0.1 >= max_seconds:
                break
    audio = np.concatenate(frames)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    return buf.getvalue()


def listen_once() -> str | None:
    if sd is None:
        print("Voice input needs: pip install sounddevice numpy")
        return None
    print("🎙️  Listening...", end="\r", flush=True)
    wav = record_speech()
    if not wav:
        return None
    kwargs = {"file": ("speech.wav", wav), "model": STT_MODEL, "response_format": "json"}
    if STT_LANGUAGE:
        kwargs["language"] = STT_LANGUAGE
    res = client.audio.transcriptions.create(**kwargs)
    text = (getattr(res, "text", "") or "").strip()
    return text if len(text) > 1 else None


# ------------------------------------------------------------- tools: system
def run_command(command: str, timeout: int = 60) -> str:
    for pat in BLOCKED_PATTERNS:
        if re.search(pat, command, re.IGNORECASE):
            return "Blocked: this command looks destructive and is on the safety blocklist."
    if not confirm(f"Run command: {command}"):
        return "User denied permission to run this command."
    try:
        r = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=int(timeout))
        out = f"exit code: {r.returncode}\n"
        if r.stdout:
            out += f"stdout:\n{r.stdout}\n"
        if r.stderr:
            out += f"stderr:\n{r.stderr}\n"
        return truncate(out)
    except subprocess.TimeoutExpired:
        return f"Command timed out after {timeout}s."
    except Exception as e:
        return f"Error: {e}"


def system_info() -> str:
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(str(Path.home()))
    lines = [
        f"OS: {platform.platform()}",
        f"CPU: {psutil.cpu_percent(interval=0.5)}% used, {psutil.cpu_count()} cores",
        f"RAM: {mem.used / 1e9:.1f} / {mem.total / 1e9:.1f} GB ({mem.percent}%)",
        f"Disk: {disk.used / 1e9:.0f} / {disk.total / 1e9:.0f} GB ({disk.percent}%)",
        f"Uptime: {(time.time() - psutil.boot_time()) / 3600:.1f} hours",
    ]
    try:
        b = psutil.sensors_battery()
        if b:
            lines.append(f"Battery: {b.percent:.0f}% ({'charging' if b.power_plugged else 'on battery'})")
    except Exception:
        pass
    return "\n".join(lines)


def list_processes(limit: int = 15) -> str:
    procs = [p.info for p in psutil.process_iter(["pid", "name", "memory_percent"])]
    procs.sort(key=lambda x: x["memory_percent"] or 0, reverse=True)
    return "\n".join(f"{p['pid']:>7}  {p['name']}  ({(p['memory_percent'] or 0):.1f}% RAM)"
                     for p in procs[:int(limit)])


def kill_process(target: str) -> str:
    matches = [p for p in psutil.process_iter(["pid", "name"])
               if str(p.info["pid"]) == str(target) or (p.info["name"] or "").lower() == str(target).lower()]
    if not matches:
        return f"No process found matching '{target}'."
    names = ", ".join(f"{p.info['name']}({p.info['pid']})" for p in matches)
    if not confirm(f"Terminate process(es): {names}"):
        return "User denied permission."
    done = []
    for p in matches:
        try:
            p.terminate()
            done.append(p.info["pid"])
        except Exception as e:
            done.append(f"{p.info['pid']} failed: {e}")
    return f"Terminated: {done}"


def power_action(action: str) -> str:
    system = platform.system()
    cmds = {
        "Windows": {"lock": "rundll32.exe user32.dll,LockWorkStation",
                    "sleep": "rundll32.exe powrprof.dll,SetSuspendState 0,1,0",
                    "shutdown": "shutdown /s /t 30", "restart": "shutdown /r /t 30"},
        "Darwin": {"lock": "pmset displaysleepnow", "sleep": "pmset sleepnow",
                   "shutdown": "osascript -e 'tell app \"System Events\" to shut down'",
                   "restart": "osascript -e 'tell app \"System Events\" to restart'"},
        "Linux": {"lock": "loginctl lock-session", "sleep": "systemctl suspend",
                  "shutdown": "systemctl poweroff", "restart": "systemctl reboot"},
    }
    cmd = cmds.get(system, {}).get(str(action).lower())
    if not cmd:
        return "Unsupported action. Use lock, sleep, shutdown or restart."
    if not confirm(f"Power action: {str(action).upper()}"):
        return "User denied permission."
    subprocess.Popen(cmd, shell=True)
    return f"{action} initiated." + (" (30s delay; cancel with 'shutdown /a')" if system == "Windows" and action in ("shutdown", "restart") else "")


# --------------------------------------------------------------- tools: files
def read_file(path: str) -> str:
    p = Path(path).expanduser()
    err = check_access(p)
    if err:
        return err
    try:
        return truncate(p.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        return f"Error reading file: {e}"


def write_file(path: str, content: str) -> str:
    p = Path(path).expanduser()
    if not confirm(f"{'Overwrite' if p.exists() else 'Create'} file: {p} ({len(content)} chars)"):
        return "User denied permission."
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} characters to {p}"
    except Exception as e:
        return f"Error writing file: {e}"


def list_directory(path: str = ".") -> str:
    p = Path(path).expanduser()
    err = check_access(p)
    if err:
        return err
    try:
        out = [f"{'DIR ' if i.is_dir() else 'FILE'}  {i.name}" + ("" if i.is_dir() else f" ({i.stat().st_size} bytes)")
               for i in sorted(p.iterdir())]
        return truncate("\n".join(out) or "(empty)")
    except Exception as e:
        return f"Error: {e}"


def search_files(query: str, root: str = "~", max_results: int = 30) -> str:
    base = Path(root).expanduser()
    err = check_access(base)
    if err:
        return err
    skip = {"node_modules", ".git", "__pycache__", "AppData", "Library", "$Recycle.Bin"}
    q, hits, start = query.lower(), [], time.time()
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith(".")]
        for name in filenames:
            if q in name.lower():
                hits.append(os.path.join(dirpath, name))
                if len(hits) >= int(max_results):
                    return "\n".join(hits) + "\n(limit reached)"
        if time.time() - start > 20:
            hits.append("(search stopped after 20s)")
            break
    return "\n".join(hits) or "No matching files found."


CATEGORIES = {
    "Images": {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".heic"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".odt", ".ppt", ".pptx", ".xls", ".xlsx", ".csv"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Installers": {".exe", ".msi", ".dmg", ".pkg", ".deb", ".apk"},
}


def organize_folder(path: str, apply: bool = False) -> str:
    folder = Path(path).expanduser()
    err = check_access(folder)
    if err:
        return err
    plan = [(f, folder / cat / f.name) for f in folder.iterdir()
            if f.is_file() and not f.name.startswith(".")
            for cat, exts in CATEGORIES.items() if f.suffix.lower() in exts]
    if not plan:
        return "Nothing to organise."
    preview = "\n".join(f"{s.name} -> {d.parent.name}/" for s, d in plan[:40])
    if not as_bool(apply):
        return f"Preview ({len(plan)} files):\n{preview}\nCall again with apply=true to proceed."
    if not confirm(f"Move {len(plan)} files into category folders inside {folder}"):
        return "User denied permission."
    for src, dst in plan:
        dst.parent.mkdir(exist_ok=True)
        target, n = dst, 1
        while target.exists():
            target = dst.with_name(f"{dst.stem}_{n}{dst.suffix}")
            n += 1
        shutil.move(str(src), str(target))
    return f"Organised {len(plan)} files in {folder}."


def open_target(target: str) -> str:
    """Open an app, file, folder or URL (asks permission)."""
    if not confirm(f"Open: {target}", key="open"):
        return "User denied permission to open this."
    try:
        system = platform.system()
        if target.startswith(("http://", "https://")):
            webbrowser.open(target)
        elif system == "Windows":
            if Path(target).expanduser().exists():
                os.startfile(str(Path(target).expanduser()))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(f'start "" "{target}"', shell=True)
        elif system == "Darwin":
            p = Path(target).expanduser()
            subprocess.Popen(["open", str(p)] if p.exists() else ["open", "-a", target])
        else:
            p = Path(target).expanduser()
            subprocess.Popen(["xdg-open", str(p)] if p.exists() else [target])
        return f"Opened {target}."
    except Exception as e:
        return f"Error opening {target}: {e}"


# ------------------------------------------------- tools: screen & input
def require_gui() -> str | None:
    global gui_allowed
    if pyautogui is None:
        return "Screen/keyboard control needs: pip install pyautogui pillow (and a desktop session)."
    if not gui_allowed:
        if not confirm("Let LEX see your screen and control your keyboard/mouse for this session?"):
            return "User denied screen/keyboard/mouse control."
        gui_allowed = True
    return None


def describe_screen(question: str = "Describe what is on the screen in detail.") -> str:
    """Screenshot -> Groq vision model -> text description."""
    err = require_gui()
    if err:
        return err
    try:
        img = pyautogui.screenshot().convert("RGB")
        img.thumbnail((1280, 1280))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        b64 = base64.b64encode(buf.getvalue()).decode()
        r = client.chat.completions.create(
            model=VISION_MODEL, max_completion_tokens=700,
            messages=[{"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]}],
        )
        return r.choices[0].message.content or "(no description)"
    except Exception as e:
        return f"Could not read the screen: {e}"


def analyze_image_file(image_path: str, question: str = "Describe this image.") -> str:
    """Send a user-selected image to the configured Groq vision model for analysis."""
    if client is None:
        return "Groq is not connected."
    path = Path(image_path).expanduser()
    if not path.is_file():
        return f"Image not found: {path}"
    try:
        from PIL import Image
        image = Image.open(path).convert("RGB")
        image.thumbnail((1280, 1280))
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=82)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        response = client.chat.completions.create(
            model=VISION_MODEL,
            max_completion_tokens=700,
            messages=[{"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ]}],
        )
        return response.choices[0].message.content or "The vision model returned no description."
    except Exception as exc:
        return f"Image analysis failed: {exc}"


def screen_size() -> str:
    err = require_gui()
    return err or f"Screen size: {pyautogui.size().width}x{pyautogui.size().height} pixels"


def mouse_click(x: int, y: int, button: str = "left", double: bool = False) -> str:
    err = require_gui()
    if err:
        return err
    try:
        pyautogui.click(int(x), int(y), button=button, clicks=2 if as_bool(double) else 1)
        return f"Clicked at {x},{y}."
    except Exception as e:
        return f"Click failed: {e}"


def type_text(text: str, press_enter: bool = False) -> str:
    err = require_gui()
    if err:
        return err
    try:
        if text.isascii():
            pyautogui.write(text, interval=0.02)
        elif pyperclip:
            pyperclip.copy(text)
            pyautogui.hotkey("command" if platform.system() == "Darwin" else "ctrl", "v")
        else:
            return "Non-ASCII text needs: pip install pyperclip"
        if as_bool(press_enter):
            pyautogui.press("enter")
        return "Typed."
    except Exception as e:
        return f"Typing failed: {e}"


def press_keys(keys: str) -> str:
    err = require_gui()
    if err:
        return err
    try:
        pyautogui.hotkey(*[k.strip().lower() for k in keys.split("+")])
        return f"Pressed {keys}."
    except Exception as e:
        return f"Key press failed: {e}"


def media_key(action: str) -> str:
    err = require_gui()
    if err:
        return err
    if action not in {"volumeup", "volumedown", "volumemute", "playpause", "nexttrack", "prevtrack"}:
        return "Use: volumeup, volumedown, volumemute, playpause, nexttrack, prevtrack"
    pyautogui.press(action)
    return f"Sent {action}."


def get_clipboard() -> str:
    return truncate(pyperclip.paste() or "(empty)") if pyperclip else "Needs: pip install pyperclip"


def set_clipboard(text: str) -> str:
    if not pyperclip:
        return "Needs: pip install pyperclip"
    pyperclip.copy(text)
    return "Copied to clipboard."


def web_search(query: str, max_results: int = 5) -> str:
    if DDGS is None:
        return "Web search needs: pip install ddgs"
    try:
        results = DDGS().text(query, max_results=int(max_results))
        return truncate("\n\n".join(f"{r.get('title')}\n{r.get('body')}\n{r.get('href')}" for r in results)
                        or "No results.")
    except Exception as e:
        return f"Search failed: {e}"


# --------------------------------------------- tools: memory, todos, reminders
def remember(fact: str) -> str:
    d = load_data()
    if fact not in d["memory"]:
        d["memory"].append(fact)
        save_data(d)
    return f"Noted: {fact}"


def forget(keyword: str) -> str:
    d = load_data()
    before = len(d["memory"])
    d["memory"] = [m for m in d["memory"] if keyword.lower() not in m.lower()]
    save_data(d)
    return f"Forgot {before - len(d['memory'])} item(s)."


def add_todo(task: str) -> str:
    d = load_data()
    tid = new_id(d)
    d["todos"].append({"id": tid, "task": task, "done": False})
    save_data(d)
    return f"Added task #{tid}: {task}"


def list_todos() -> str:
    d = load_data()
    return "\n".join(f"[{'x' if t['done'] else ' '}] #{t['id']} {t['task']}" for t in d["todos"]) or "No tasks."


def complete_todo(task_id: int) -> str:
    d = load_data()
    for t in d["todos"]:
        if t["id"] == int(task_id):
            t["done"] = True
            save_data(d)
            return f"Marked #{task_id} complete."
    return f"No task #{task_id}."


def _fire_reminder(rid: int, message: str) -> None:
    d = load_data()
    d["reminders"] = [r for r in d["reminders"] if r["id"] != rid]
    save_data(d)
    print(f"\n\n⏰ REMINDER for {OWNER}: {message}\n")
    log("REMINDER", message)
    speak(f"{OWNER}, a reminder: {message}")


def _schedule(rid: int, message: str, delay: float) -> None:
    t = threading.Timer(max(delay, 1), _fire_reminder, args=(rid, message))
    t.daemon = True
    t.start()


def set_reminder(message: str, minutes: float) -> str:
    minutes = float(minutes)
    d = load_data()
    rid = new_id(d)
    due = time.time() + minutes * 60
    d["reminders"].append({"id": rid, "message": message, "due": due})
    save_data(d)
    _schedule(rid, message, minutes * 60)
    return f"Reminder #{rid} set for {datetime.fromtimestamp(due):%H:%M}: {message}"


def list_reminders() -> str:
    rs = load_data()["reminders"]
    return "\n".join(f"#{r['id']} at {datetime.fromtimestamp(r['due']):%a %H:%M} - {r['message']}" for r in rs) \
        or "No pending reminders."


def restore_reminders() -> None:
    for r in load_data()["reminders"]:
        _schedule(r["id"], r["message"], r["due"] - time.time())


# ------------------------------------------------------------ tool registry
TOOL_FUNCTIONS = {f.__name__: f for f in (
    run_command, system_info, list_processes, kill_process, power_action, current_time,
    read_file, write_file, list_directory, search_files, organize_folder, open_target,
    describe_screen, screen_size, mouse_click, type_text, press_keys, media_key,
    get_clipboard, set_clipboard, web_search, remember, forget,
    add_todo, list_todos, complete_todo, set_reminder, list_reminders,
)}

S, I, N, B = "string", "integer", "number", "boolean"


def tool(name: str, desc: str, props: dict | None = None, required: list | None = None) -> dict:
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object",
                       "properties": {k: {"type": v} for k, v in (props or {}).items()},
                       "required": required or []}}}


TOOLS = [
    tool("run_command", "Run a shell command (asks permission).", {"command": S, "timeout": I}, ["command"]),
    tool("system_info", "CPU, RAM, disk, uptime, battery."),
    tool("list_processes", "Top processes by memory.", {"limit": I}),
    tool("kill_process", "Terminate a process by PID or name (asks permission).", {"target": S}, ["target"]),
    tool("power_action", "lock, sleep, shutdown or restart the PC (asks permission).", {"action": S}, ["action"]),
    tool("current_time", "Current date and time."),
    tool("read_file", "Read a text file.", {"path": S}, ["path"]),
    tool("write_file", "Create or overwrite a text file (asks permission).", {"path": S, "content": S}, ["path", "content"]),
    tool("list_directory", "List files in a folder.", {"path": S}),
    tool("search_files", "Find files by part of their name.", {"query": S, "root": S, "max_results": I}, ["query"]),
    tool("organize_folder", "Sort a folder's files into Images/Documents/Videos etc. Preview first; apply=true to do it.", {"path": S, "apply": B}, ["path"]),
    tool("open_target", "Open an application, file, folder or website (asks permission).", {"target": S}, ["target"]),
    tool("describe_screen", "Look at the screen and answer a question about it.", {"question": S}),
    tool("screen_size", "Get the screen resolution."),
    tool("mouse_click", "Click at screen pixel coordinates x,y.", {"x": I, "y": I, "button": S, "double": B}, ["x", "y"]),
    tool("type_text", "Type text into the active window.", {"text": S, "press_enter": B}, ["text"]),
    tool("press_keys", "Press a key or combo like 'ctrl+s', 'alt+tab', 'enter', 'win'.", {"keys": S}, ["keys"]),
    tool("media_key", "volumeup, volumedown, volumemute, playpause, nexttrack, prevtrack.", {"action": S}, ["action"]),
    tool("get_clipboard", "Read the clipboard."),
    tool("set_clipboard", "Copy text to the clipboard.", {"text": S}, ["text"]),
    tool("web_search", "Search the web for news, weather, facts or anything current.", {"query": S, "max_results": I}, ["query"]),
    tool("remember", "Save a lasting fact or preference about the user.", {"fact": S}, ["fact"]),
    tool("forget", "Delete remembered facts containing a keyword.", {"keyword": S}, ["keyword"]),
    tool("add_todo", "Add a task to the to-do list.", {"task": S}, ["task"]),
    tool("list_todos", "Show the to-do list."),
    tool("complete_todo", "Mark a task done.", {"task_id": I}, ["task_id"]),
    tool("set_reminder", "Remind the user in N minutes (convert clock times using the current time).", {"message": S, "minutes": N}, ["message", "minutes"]),
    tool("list_reminders", "Show pending reminders."),
]


# ---------------------------------------------------------------- the brain
def build_system_prompt() -> str:
    d = load_data()
    memory = "\n".join(f"- {m}" for m in d["memory"]) or "- (nothing yet)"
    open_tasks = sum(1 for t in d["todos"] if not t["done"])
    return f"""You are {ASSISTANT_NAME}, the personal AI butler of {OWNER}. Always address him as "{OWNER}".
Personality: polished, warm, efficient, light dry wit, never grovelling.
This is a spoken CONVERSATION: reply in short natural sentences (1-3 usually). No markdown, no bullet lists, no emojis, no code blocks unless asked.
Ask a brief follow-up question when a request is ambiguous.

Environment: {platform.system()} {platform.release()}, home folder {Path.home()}. Now: {current_time()}. Location: {HOME_LOCATION or 'not set'}.
What you remember about {OWNER}:
{memory}
Open tasks: {open_tasks}.

Rules:
- Use the provided tools to actually do things; call them through the tool-calling interface, never write function syntax in your reply.
- Opening apps, reading new folders, writing files and running commands ask {OWNER} for permission automatically; if denied, accept gracefully.
- When {OWNER} shares a lasting preference or fact, call remember.
- To type into an app: open_target it first, then type_text. To check the screen use describe_screen.
- Use web_search for anything current (news, weather, prices).
- Prefer safe, reversible actions; preview before bulk changes."""


def trim_history(messages: list) -> None:
    if len(messages) <= MAX_HISTORY_MESSAGES:
        return
    for i in range(len(messages) - MAX_HISTORY_MESSAGES + 10, len(messages)):
        if messages[i]["role"] == "user":
            del messages[:i]
            return


def chat(messages: list):
    for attempt in range(3):
        try:
            return client.chat.completions.create(
                model=CHAT_MODEL, temperature=0.5, max_completion_tokens=1200,
                messages=[{"role": "system", "content": build_system_prompt()}] + messages,
                tools=TOOLS, tool_choice="auto",
            )
        except groq_lib.BadRequestError as e:  # model occasionally mangles a tool call - retry
            if "tool_use_failed" in str(e) and attempt < 2:
                continue
            raise


def run_tool(name: str, args: dict) -> str:
    fn = TOOL_FUNCTIONS.get(name)
    if not fn:
        return f"Unknown tool: {name}"
    try:
        return str(fn(**{k: v for k, v in args.items() if v is not None}))
    except TypeError as e:
        return f"Bad arguments for {name}: {e}"
    except Exception as e:
        return f"Tool error: {e}"


def run_turn(messages: list) -> None:
    spoken = []
    for _ in range(12):  # safety cap on tool-calling rounds
        msg = chat(messages).choices[0].message
        entry = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            entry["tool_calls"] = [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in msg.tool_calls]
        messages.append(entry)

        if msg.content and msg.content.strip():
            print(f"\n🎩 {ASSISTANT_NAME}: {msg.content.strip()}")
            log(ASSISTANT_NAME, msg.content)
            spoken.append(msg.content.strip())
        if not msg.tool_calls:
            break

        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            print(f"\n🔧 {tc.function.name}({json.dumps(args)[:140]})")
            messages.append({"role": "tool", "tool_call_id": tc.id,
                             "content": truncate(run_tool(tc.function.name, args))})
    speak(" ".join(spoken))
    trim_history(messages)


# -------------------------------------------------------------------- CLI
HELP = f"""
Commands (type or say them):
  talk / text    Start / stop natural voice conversation
  voice on/off   Toggle spoken replies
  briefing       Daily briefing (time, system, tasks, weather, news)
  todos, reminders, memory     Show lists
  permissions    Show folders {ASSISTANT_NAME} may read    revoke   Withdraw all permissions
  reset          Clear this conversation                    exit     Dismiss {ASSISTANT_NAME}
Or just talk naturally: "open notepad and type a shopping list", "find my CV",
"what's on my screen?", "remind me in 20 minutes to call mum", "tidy my Downloads".
"""

BRIEFING_PROMPT = (f"Give {OWNER} his briefing: greet him, state the date and time, system health, "
                   "open tasks and reminders, then use web search for the weather and top news. Keep it brief.")


def handle_local_command(text: str, messages: list) -> str | None:
    """Returns None if handled locally, otherwise the prompt to send to the model."""
    global voice_on, talk_mode
    t = re.sub(r"[^\w\s]", "", text.lower()).strip()
    if t == "help":
        print(HELP)
    elif t == "todos":
        print(list_todos())
    elif t == "reminders":
        print(list_reminders())
    elif t == "memory":
        print("\n".join(f"- {m}" for m in load_data()["memory"]) or "(nothing remembered yet)")
    elif t == "permissions":
        print("Always-allowed folders:", load_data()["granted_folders"] or "none",
              "\nThis session:", [str(p) for p in _session_folders] or "none")
    elif t == "revoke":
        d = load_data()
        d["granted_folders"] = []
        save_data(d)
        _session_folders.clear()
        _trusted.clear()
        print("All folder and 'always allow' permissions withdrawn.")
    elif t == "reset":
        messages.clear()
        print("Conversation cleared (memory, tasks and reminders are kept).")
    elif t in ("voice on", "voice off"):
        voice_on = t.endswith("on")
        print(f"Voice replies {'on' if voice_on else 'off'}." + (" (install pyttsx3 first)" if voice_on and not pyttsx3 else ""))
    elif t in ("talk", "talk mode", "start talking", "lets talk"):
        talk_mode = voice_on = True
        print("Conversation mode on - just speak. Say 'text' to go back to typing, 'goodbye' to exit.")
    elif t in ("text", "text mode", "stop talking", "stop listening"):
        talk_mode = False
        print("Back to typing.")
    elif t == "briefing":
        return BRIEFING_PROMPT
    else:
        return text
    return None


def main() -> None:
    global client, voice_on, talk_mode
    ap = argparse.ArgumentParser()
    ap.add_argument("--talk", action="store_true", help="natural voice conversation")
    ap.add_argument("--voice", action="store_true", help="speak replies aloud")
    args = ap.parse_args()
    talk_mode = args.talk
    voice_on = args.talk or args.voice

    api_key = get_api_key()
    if not api_key:
        sys.exit("GROQ_API_KEY was not found. Add it to the .env file next to main.py.")
    client = Groq(api_key=api_key)
    restore_reminders()

    open_tasks = sum(1 for t in load_data()["todos"] if not t["done"])
    hello = f"{greeting()}, {OWNER}. {ASSISTANT_NAME} at your service."
    if open_tasks:
        hello += f" You have {open_tasks} open task{'s' if open_tasks != 1 else ''}."
    print(f"\n🎩 {hello}\n   (type 'help' for commands, 'talk' for voice conversation)")
    speak(hello)
    messages: list = []

    while True:
        try:
            text = None
            if talk_mode:
                try:
                    text = listen_once()
                except Exception as e:
                    print(f"\nMicrophone problem ({e}). Switching to typing.")
                    talk_mode = False
                    continue
                if text is None:
                    continue
                print(f"\nYou (voice): {text}")
            else:
                text = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if re.sub(r"[^\w\s]", "", text.lower()).strip() in ("exit", "quit", "goodbye", "bye", "goodbye LEX"):
            break

        prompt = handle_local_command(text, messages)
        if prompt is None:
            continue

        log(OWNER, prompt)
        messages.append({"role": "user", "content": prompt})
        try:
            run_turn(messages)
        except groq_lib.APIError as e:
            if isinstance(e, groq_lib.RateLimitError):
                print(f"\nMy apologies, {OWNER} - Groq's rate limit was reached. Please try again in a moment.")
            else:
                print(f"\nMy apologies, {OWNER} - a Groq API error occurred: {e}")
            while messages and messages[-1]["role"] != "user":
                messages.pop()
            if messages:
                messages.pop()

    bye = f"Very good, {OWNER}. Until next time."
    print(f"\n🎩 {bye}")
    speak(bye)


if __name__ == "__main__":
    main()
