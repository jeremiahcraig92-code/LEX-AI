from __future__ import annotations

import ast
import calendar
import os
import queue
import re
import subprocess
import shutil
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog
import tkinter as tk
from tkinter import ttk

import psutil
from groq import Groq
from dotenv import load_dotenv

import lex_core as core
from webcam import WebcamController
from weather_service import current_weather

# ---------------------------------------------------------------------------
# LEX visual system: deep black, electric aqua/cyan, and red highlights.
# ---------------------------------------------------------------------------
BG = "#03080d"
BG2 = "#071219"
PANEL = "#07151d"
PANEL2 = "#0b202a"
CYAN = "#00eaff"
CYAN_SOFT = "#00aabe"
RED = "#ff2638"
RED_DARK = "#9e1424"
WHITE = "#e9fbff"
MUTED = "#8bb5bf"
GREEN = "#22ef65"
AMBER = "#ffc247"
BORDER = "#14515e"


def safe_eval(expression: str):
    """Evaluate a restricted arithmetic expression; never eval arbitrary Python."""
    allowed = {
        ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b,
        ast.FloorDiv: lambda a, b: a // b, ast.Mod: lambda a, b: a % b,
        ast.Pow: lambda a, b: a ** b, ast.USub: lambda a: -a,
        ast.UAdd: lambda a: +a,
    }
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in allowed:
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 8:
                raise ValueError("Exponent is too large.")
            return allowed[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in allowed:
            return allowed[type(node.op)](walk(node.operand))
        raise ValueError("Only numbers and basic arithmetic operators are allowed.")
    tree = ast.parse(expression, mode="eval")
    return walk(tree)


class UIWriter:
    """Route prints emitted by the existing assistant brain into the dashboard."""
    def __init__(self, event_queue: queue.Queue):
        self.queue = event_queue
        self.buffer = ""

    def write(self, value: str):
        self.buffer += value.replace("\r", "\n")
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if line.strip():
                self.queue.put(("line", line))

    def flush(self):
        if self.buffer.strip():
            self.queue.put(("line", self.buffer.strip()))
        self.buffer = ""


class NeonPanel(tk.Frame):
    def __init__(self, parent, title: str = "", accent: str = CYAN, **kwargs):
        super().__init__(parent, bg=PANEL, highlightthickness=1,
                         highlightbackground=accent, highlightcolor=accent, **kwargs)
        self.accent = accent
        if title:
            header = tk.Frame(self, bg=PANEL)
            header.pack(fill="x", padx=10, pady=(7, 3))
            tk.Label(header, text=title.upper(), bg=PANEL, fg=accent,
                     font=("Segoe UI", 10, "bold")).pack(side="left")
            tk.Frame(self, bg=accent, height=1).pack(fill="x", padx=9, pady=(0, 5))
        self.body = tk.Frame(self, bg=PANEL)
        self.body.pack(fill="both", expand=True, padx=8, pady=(3, 8))


class NeonButton(tk.Button):
    def __init__(self, parent, text, command=None, accent=CYAN, compact=False, **kwargs):
        super().__init__(parent, text=text, command=command,
                         bg="#102631", fg=WHITE, activebackground=accent,
                         activeforeground=BG, relief="flat", bd=0,
                         highlightthickness=1, highlightbackground=accent,
                         highlightcolor=accent, cursor="hand2",
                         font=("Segoe UI", 9 if compact else 10, "bold"),
                         padx=8 if compact else 12, pady=5 if compact else 8,
                         **kwargs)
        self.default_bg = "#102631"
        self.bind("<Enter>", lambda _e: self.configure(bg="#16404c"))
        self.bind("<Leave>", lambda _e: self.configure(bg=self.default_bg))


class Gauge(tk.Canvas):
    def __init__(self, parent, caption: str, accent: str, size=94):
        super().__init__(parent, width=size, height=size, bg=PANEL,
                         highlightthickness=0, bd=0)
        self.caption = caption
        self.accent = accent
        self.size = size
        self.value = 0
        self.draw()

    def set_value(self, value: float):
        self.value = max(0, min(100, float(value)))
        self.draw()

    def draw(self):
        self.delete("all")
        pad = 9
        self.create_oval(pad, pad, self.size-pad, self.size-pad,
                         outline="#173943", width=8)
        self.create_arc(pad, pad, self.size-pad, self.size-pad,
                        start=90, extent=-3.6*self.value, style="arc",
                        outline=self.accent, width=8)
        self.create_text(self.size/2, self.size/2-9, text=f"{self.value:.0f}%",
                         fill=WHITE, font=("Segoe UI", 15, "bold"))
        self.create_text(self.size/2, self.size/2+14, text=self.caption,
                         fill=self.accent, font=("Segoe UI", 8, "bold"))


class LexDashboard:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.messages: list = []
        self.busy = threading.Lock()
        self.voice_thread = None
        self.chat_text = None
        self.chat_entry = None
        self.status_var = tk.StringVar(value="INITIALIZING")
        self.page_name = "Home"
        self.nav_buttons = {}
        self.cpu_history = [0.0] * 48
        self.current_folder = Path.home()
        self.file_listbox = None
        self.weather_value = "WEATHER: SET LOCATION IN .ENV"
        self.webcam = WebcamController(core.DATA_DIR / "media")
        self._fullscreen_window = None
        self._fullscreen_label = None
        self._fullscreen_image = None
        self._last_snapshot = None
        self._original_stdout = sys.stdout
        self._original_stderr = sys.stderr

        self.root.title("LEX | Your Smart AI Assistant")
        self.root.configure(bg=BG)
        self.root.minsize(1150, 720)
        try:
            self.root.state("zoomed")
        except tk.TclError:
            self.root.geometry("1560x900")

        self._build_header()
        body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=7, pady=(0, 4))
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        self.sidebar = tk.Frame(body, bg=BG2, width=188,
                                highlightthickness=1, highlightbackground=RED)
        self.sidebar.grid(row=0, column=0, sticky="ns", padx=(0, 7))
        self.sidebar.grid_propagate(False)
        self._build_sidebar()

        self.page_host = tk.Frame(body, bg=BG)
        self.page_host.grid(row=0, column=1, sticky="nsew")
        self.page_host.grid_rowconfigure(0, weight=1)
        self.page_host.grid_columnconfigure(0, weight=1)

        self._build_footer()
        self.show_page("Home")

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Escape>", self._escape_fullscreen)
        self.root.bind("<F11>", lambda _e: self.toggle_maximize())
        self.root.after(100, self.poll_events)
        self.root.after(500, self.refresh_system)
        self.root.after(1000, self.update_clock)
        self.root.after(100, self.update_webcam_preview)
        self.root.after(1800, self.refresh_weather)

    # ------------------------------- chrome / reusable UI
    def _build_header(self):
        header = tk.Frame(self.root, bg=BG2, height=78,
                          highlightthickness=1, highlightbackground=CYAN)
        header.pack(fill="x", padx=7, pady=(7, 6))
        header.pack_propagate(False)

        brand = tk.Frame(header, bg=BG2)
        brand.pack(side="left", padx=(17, 24), fill="y")
        logo = tk.Frame(brand, bg=BG2)
        logo.pack(anchor="w", pady=(7, 0))
        tk.Label(logo, text="LE", bg=BG2, fg=CYAN,
                 font=("Segoe UI", 29, "bold", "italic")).pack(side="left")
        tk.Label(logo, text="X", bg=BG2, fg=RED,
                 font=("Segoe UI", 29, "bold", "italic")).pack(side="left")
        tk.Label(brand, text="YOUR SMART AI ASSISTANT", bg=BG2, fg=WHITE,
                 font=("Segoe UI", 8, "bold", "italic")).pack(anchor="w")

        slogan = tk.Label(header, text="Think it. Say it. Let LEX handle it.",
                          bg=BG2, fg=WHITE, font=("Segoe UI", 16, "bold", "italic"))
        slogan.pack(side="left", expand=True)

        self.clock_label = tk.Label(header, text="--:--", bg=BG2, fg=CYAN,
                                    font=("Segoe UI", 18, "bold"))
        self.clock_label.pack(side="right", padx=(8, 5))
        timebox = tk.Frame(header, bg=BG2)
        timebox.pack(side="right", padx=12)
        self.date_label = tk.Label(timebox, text="Loading date...", bg=BG2, fg=WHITE,
                                   font=("Segoe UI", 9, "bold"))
        self.date_label.pack(anchor="e")
        self.weather_label = tk.Label(timebox, text=self.weather_value, bg=BG2, fg=MUTED,
                                      font=("Segoe UI", 8))
        self.weather_label.pack(anchor="e")

        controls = tk.Frame(header, bg=BG2)
        controls.pack(side="right", padx=(8, 12))
        NeonButton(controls, "—", self.root.iconify, accent=CYAN, compact=True).pack(side="left", padx=2)
        NeonButton(controls, "□", self.toggle_maximize, accent=CYAN, compact=True).pack(side="left", padx=2)
        NeonButton(controls, "✕", self.close, accent=RED, compact=True).pack(side="left", padx=2)

    def _build_sidebar(self):
        tk.Label(self.sidebar, text="LEX SYSTEM", bg=BG2, fg=CYAN,
                 font=("Segoe UI", 10, "bold")).pack(fill="x", padx=12, pady=(13, 8))
        items = [
            ("⌂", "Home"), ("▣", "Chat"), ("⌕", "Deep Research"),
            ("♬", "Voice Assistant"), ("▦", "Apps Control"), ("∿", "System Monitor"),
            ("▰", "File Manager"), ("◉", "Web Browser"), ("⚒", "Tools & Utilities"),
            ("⚙", "Settings"), ("ⓘ", "About"),
        ]
        for icon, name in items:
            btn = tk.Button(self.sidebar, text=f"{icon}   {name}", anchor="w",
                            command=lambda n=name: self.show_page(n),
                            bg=BG2, fg=WHITE, activebackground="#123b46",
                            activeforeground=CYAN, relief="flat", bd=0,
                            font=("Segoe UI", 9, "bold"), padx=12, pady=8,
                            cursor="hand2", highlightthickness=0)
            btn.pack(fill="x", padx=7, pady=1)
            self.nav_buttons[name] = btn
        tk.Frame(self.sidebar, bg=RED, height=1).pack(fill="x", padx=10, pady=10)
        self.sidebar_status = tk.Label(self.sidebar, text="● GROQ CONNECTED", bg=BG2,
                                       fg=GREEN, font=("Segoe UI", 8, "bold"))
        self.sidebar_status.pack(anchor="w", padx=12)
        tk.Label(self.sidebar, text="LEX v2.0  •  WINDOWS", bg=BG2, fg=MUTED,
                 font=("Segoe UI", 7)).pack(side="bottom", anchor="w", padx=12, pady=12)

    def _build_footer(self):
        footer = tk.Frame(self.root, bg=BG2, height=48,
                          highlightthickness=1, highlightbackground=CYAN)
        footer.pack(fill="x", padx=7, pady=(0, 7))
        footer.pack_propagate(False)
        tk.Label(footer, text="♫", bg=BG2, fg=CYAN, font=("Segoe UI", 21, "bold")).pack(side="left", padx=(12, 5))
        self.track_label = tk.Label(footer, text="SYSTEM MEDIA CONTROLS", bg=BG2, fg=WHITE,
                                    font=("Segoe UI", 8, "bold"))
        self.track_label.pack(side="left", padx=4)
        NeonButton(footer, "|◀", lambda: self.media_action("prevtrack"), compact=True).pack(side="left", padx=(18, 3))
        NeonButton(footer, "▶ / ❚❚", lambda: self.media_action("playpause"), compact=True).pack(side="left", padx=3)
        NeonButton(footer, "▶|", lambda: self.media_action("nexttrack"), compact=True).pack(side="left", padx=3)
        tk.Label(footer, text="VOL", bg=BG2, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(16, 4))
        self.volume = tk.Scale(footer, from_=0, to=100, orient="horizontal", showvalue=False,
                               length=120, bg=BG2, fg=CYAN, troughcolor="#153a45",
                               highlightthickness=0, command=self.set_volume)
        self.volume.set(65)
        self.volume.pack(side="left")
        self.footer_status = tk.Label(footer, textvariable=self.status_var, bg=BG2, fg=CYAN,
                                      font=("Segoe UI", 8, "bold"))
        self.footer_status.pack(side="right", padx=14)
        tk.Label(footer, text="POWERED BY GROQ AI  |  BUILT WITH LEX", bg=BG2, fg=CYAN,
                 font=("Segoe UI", 8, "bold", "italic")).pack(side="right", padx=18)

    def panel(self, parent, title, accent=CYAN, **kwargs):
        return NeonPanel(parent, title, accent=accent, **kwargs)

    def clear_page(self):
        for child in self.page_host.winfo_children():
            child.destroy()
        self.chat_text = None
        self.chat_entry = None

    def show_page(self, name: str):
        self.page_name = name
        for label, button in self.nav_buttons.items():
            button.configure(bg="#3a1019" if label == name else BG2,
                             fg=RED if label == name else WHITE,
                             highlightthickness=1 if label == name else 0,
                             highlightbackground=RED)
        self.clear_page()
        builders = {
            "Home": self.build_home,
            "Chat": self.build_chat_page,
            "Deep Research": self.build_research_page,
            "Voice Assistant": self.build_voice_page,
            "Apps Control": self.build_apps_page,
            "System Monitor": self.build_system_page,
            "File Manager": self.build_files_page,
            "Web Browser": self.build_browser_page,
            "Tools & Utilities": self.build_tools_page,
            "Settings": self.build_settings_page,
            "About": self.build_about_page,
        }
        builders.get(name, self.build_home)()

    # ----------------------------------------------- home dashboard
    def build_home(self):
        container = tk.Frame(self.page_host, bg=BG)
        container.pack(fill="both", expand=True)
        container.grid_columnconfigure(0, weight=28, uniform="home")
        container.grid_columnconfigure(1, weight=48, uniform="home")
        container.grid_columnconfigure(2, weight=24, uniform="home")
        container.grid_rowconfigure(0, weight=42, minsize=245)
        container.grid_rowconfigure(1, weight=43, minsize=270)
        container.grid_rowconfigure(2, weight=15, minsize=95)

        sys_panel = self.panel(container, "SYSTEM OVERVIEW", CYAN)
        sys_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 5), pady=(0, 5))
        self._build_system_overview(sys_panel.body)

        cam_panel = self.panel(container, "WEBCAM · LIVE", RED)
        cam_panel.grid(row=0, column=1, sticky="nsew", padx=5, pady=(0, 5))
        self._build_webcam_panel(cam_panel.body)

        quick_panel = self.panel(container, "QUICK ACTIONS", RED)
        quick_panel.grid(row=0, column=2, sticky="nsew", padx=(5, 0), pady=(0, 5))
        self._build_quick_actions(quick_panel.body)

        chat_panel = self.panel(container, "LEX CHAT", CYAN)
        chat_panel.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=(0, 5), pady=5)
        self._build_chat_panel(chat_panel.body, compact=True)

        right_mid = tk.Frame(container, bg=BG)
        right_mid.grid(row=1, column=2, sticky="nsew", padx=(5, 0), pady=5)
        right_mid.grid_rowconfigure(0, weight=54)
        right_mid.grid_rowconfigure(1, weight=46)
        right_mid.grid_columnconfigure(0, weight=1)
        voice_panel = self.panel(right_mid, "VOICE CONTROL", CYAN)
        voice_panel.grid(row=0, column=0, sticky="nsew", pady=(0, 5))
        self._build_voice_controls(voice_panel.body, compact=True)
        tools_panel = self.panel(right_mid, "USEFUL TOOLS", RED)
        tools_panel.grid(row=1, column=0, sticky="nsew", pady=(5, 0))
        self._build_useful_tools(tools_panel.body)

        shortcuts = tk.Frame(container, bg=BG)
        shortcuts.grid(row=2, column=0, columnspan=3, sticky="nsew", pady=(5, 0))
        for i in range(8):
            shortcuts.grid_columnconfigure(i, weight=1, uniform="shortcuts")
        tiles = [
            ("▦", "APPLICATIONS", "Launch apps", lambda: self.show_page("Apps Control"), CYAN),
            ("▰", "FILES & DOCS", "Manage files", lambda: self.show_page("File Manager"), CYAN),
            ("⌕", "DEEP RESEARCH", "Search sources", lambda: self.show_page("Deep Research"), CYAN),
            ("LEX", "AI ASSISTANT", "Think · Say · Do", lambda: self.show_page("Chat"), RED),
            ("◆", "SECURITY", "Privacy & status", lambda: self.show_security_page(), CYAN),
            ("◉", "NETWORK", "Network info", lambda: self.show_network_page(), CYAN),
            ("♫", "MULTIMEDIA", "Media controls", lambda: self.media_action("playpause"), CYAN),
            ("⏻", "POWER", "Power options", lambda: self.show_power_page(), RED),
        ]
        for idx, (icon, title, subtitle, command, accent) in enumerate(tiles):
            self._shortcut_tile(shortcuts, idx, icon, title, subtitle, command, accent)

    def _shortcut_tile(self, parent, col, icon, title, subtitle, command, accent):
        tile = tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=accent)
        tile.grid(row=0, column=col, sticky="nsew", padx=3)
        tk.Button(tile, text=icon, command=command, bg=PANEL, fg=accent,
                  activebackground=PANEL2, activeforeground=WHITE, bd=0,
                  font=("Segoe UI", 18, "bold"), cursor="hand2").pack(pady=(6, 0))
        tk.Label(tile, text=title, bg=PANEL, fg=WHITE,
                 font=("Segoe UI", 8, "bold")).pack()
        tk.Label(tile, text=subtitle, bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 7)).pack(pady=(0, 5))

    def _build_system_overview(self, parent):
        gauge_row = tk.Frame(parent, bg=PANEL)
        gauge_row.pack(fill="x", pady=(2, 0))
        for i in range(3):
            gauge_row.grid_columnconfigure(i, weight=1)
        self.cpu_gauge = Gauge(gauge_row, "CPU", CYAN, 91)
        self.ram_gauge = Gauge(gauge_row, "RAM", RED, 91)
        self.disk_gauge = Gauge(gauge_row, "DISK", CYAN, 91)
        self.cpu_gauge.grid(row=0, column=0, padx=2)
        self.ram_gauge.grid(row=0, column=1, padx=2)
        self.disk_gauge.grid(row=0, column=2, padx=2)
        self.uptime_label = tk.Label(parent, text="UPTIME: --", bg=PANEL, fg=WHITE,
                                     font=("Segoe UI", 9, "bold"))
        self.uptime_label.pack(pady=(2, 5))
        self.graph = tk.Canvas(parent, bg="#041018", height=42, highlightthickness=0)
        self.graph.pack(fill="x", padx=4, pady=(0, 4))
        self.draw_graph()

    def draw_graph(self):
        if not hasattr(self, "graph") or not self.graph.winfo_exists():
            return
        self.graph.delete("all")
        w = max(100, self.graph.winfo_width())
        h = max(30, self.graph.winfo_height())
        self.graph.create_line(0, h-2, w, h-2, fill="#153b44")
        bar_w = max(2, w / len(self.cpu_history) - 2)
        for i, val in enumerate(self.cpu_history):
            bh = max(2, (h-7) * val / 100)
            x = i * (w / len(self.cpu_history))
            self.graph.create_rectangle(x, h-bh, x+bar_w, h-2, fill=CYAN_SOFT, outline="")

    def _build_webcam_panel(self, parent):
        self.camera_status = tk.Label(parent,
                                      text="● CAMERA ACTIVE · LOCAL PREVIEW" if self.webcam.active else "● CAMERA OFF · PRIVACY ENABLED",
                                      bg=PANEL, fg=GREEN, font=("Segoe UI", 8, "bold"))
        self.camera_status.pack(anchor="e", padx=4, pady=(0, 3))
        self.camera_preview = tk.Label(parent, text="◉\n\nWEBCAM READY\nPress START CAMERA to activate",
                                       bg="#020b11", fg=CYAN,
                                       font=("Segoe UI", 14, "bold"), justify="center",
                                       relief="flat", highlightthickness=1,
                                       highlightbackground=BORDER)
        self.camera_preview.pack(fill="both", expand=True, padx=2, pady=2)
        controls = tk.Frame(parent, bg=PANEL)
        controls.pack(fill="x", pady=(5, 0))
        self.cam_start_btn = NeonButton(controls, "STOP CAMERA" if self.webcam.active else "START CAMERA", self.toggle_camera, accent=CYAN, compact=True)
        self.cam_start_btn.pack(side="left", padx=2)
        NeonButton(controls, "SNAPSHOT", self.take_snapshot, accent=CYAN, compact=True).pack(side="left", padx=2)
        self.cam_record_btn = NeonButton(controls, "■ STOP RECORD" if self.webcam.recording else "● RECORD", self.toggle_record, accent=RED, compact=True)
        self.cam_record_btn.pack(side="left", padx=2)
        NeonButton(controls, "PAUSE", self.pause_recording, accent=CYAN, compact=True).pack(side="left", padx=2)
        NeonButton(controls, "FULL SCREEN", self.open_camera_fullscreen, accent=CYAN, compact=True).pack(side="right", padx=2)
        NeonButton(parent, "ANALYZE LAST SNAPSHOT WITH LEX", self.analyze_snapshot,
                   accent=RED, compact=True).pack(anchor="e", pady=(4, 0))

    def _build_quick_actions(self, parent):
        actions = [
            ("▤  Open Notepad", lambda: self.open_app("notepad.exe"), CYAN),
            ("◉  Open Browser", lambda: webbrowser.open("https://www.google.com"), CYAN),
            ("⏻  Shutdown PC", lambda: self.power_action("shutdown"), RED),
            ("⟳  Restart PC", lambda: self.power_action("restart"), RED),
            ("▣  Take Screenshot", self.take_desktop_screenshot, CYAN),
        ]
        for label, command, accent in actions:
            NeonButton(parent, label, command, accent=accent, compact=False).pack(fill="x", pady=4)

    def _build_chat_panel(self, parent, compact=False):
        chat_frame = tk.Frame(parent, bg="#041019", highlightthickness=1, highlightbackground=BORDER)
        chat_frame.pack(fill="both", expand=True, pady=(0, 5))
        self.chat_text = tk.Text(chat_frame, bg="#041019", fg=WHITE, wrap="word", bd=0,
                                 padx=10, pady=8, font=("Segoe UI", 9 if compact else 11),
                                 insertbackground=CYAN, state="disabled", relief="flat")
        scrollbar = tk.Scrollbar(chat_frame, command=self.chat_text.yview)
        self.chat_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.chat_text.pack(side="left", fill="both", expand=True)
        self.chat_text.tag_configure("user_name", foreground=CYAN, font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_configure("lex_name", foreground=RED, font=("Segoe UI", 9, "bold"))
        self.chat_text.tag_configure("user_text", foreground=WHITE)
        self.chat_text.tag_configure("lex_text", foreground=WHITE)
        self.chat_text.tag_configure("system_text", foreground=MUTED, font=("Segoe UI", 8, "italic"))
        previous_history = list(getattr(self, "chat_history", []))
        self.chat_history = []
        for role, message in previous_history:
            self.append_chat(role, message)

        input_row = tk.Frame(parent, bg=PANEL)
        input_row.pack(fill="x")
        NeonButton(input_row, "ATTACH", self.attach_file, accent=CYAN, compact=True).pack(side="left", padx=(0, 5))
        self.chat_entry = tk.Entry(input_row, bg="#06131b", fg=WHITE,
                                   insertbackground=CYAN, relief="flat",
                                   font=("Segoe UI", 10), highlightthickness=1,
                                   highlightbackground=BORDER, highlightcolor=CYAN)
        self.chat_entry.pack(side="left", fill="x", expand=True, ipady=8, padx=4)
        self.chat_entry.bind("<Return>", lambda _e: self.send_chat())
        NeonButton(input_row, "🎙", self.toggle_voice, accent=CYAN, compact=True).pack(side="left", padx=3)
        NeonButton(input_row, "SEND ➤", self.send_chat, accent=RED, compact=True).pack(side="right", padx=(4, 0))

    def _build_voice_controls(self, parent, compact=False):
        self.voice_state = tk.Label(parent, text="VOICE IDLE", bg=PANEL, fg=CYAN,
                                    font=("Segoe UI", 11, "bold"))
        self.voice_state.pack(pady=(2, 4))
        mic = tk.Label(parent, text="◉", bg=PANEL, fg=CYAN,
                       font=("Segoe UI", 34 if compact else 56, "bold"))
        mic.pack(pady=(0, 2))
        tk.Label(parent, text="SPEECH RECOGNITION  ·  GROQ WHISPER", bg=PANEL, fg=MUTED,
                 font=("Segoe UI", 7, "bold")).pack()
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", pady=5)
        self.voice_button = NeonButton(row, "START LISTENING", self.toggle_voice, accent=CYAN, compact=True)
        self.voice_button.pack(side="left", expand=True, fill="x", padx=2)
        self.speak_var = tk.BooleanVar(value=core.voice_on)
        tk.Checkbutton(row, text="Speak replies", variable=self.speak_var,
                       command=self.toggle_speak, bg=PANEL, fg=WHITE,
                       selectcolor=BG2, activebackground=PANEL,
                       activeforeground=CYAN, font=("Segoe UI", 8)).pack(side="right", padx=4)
        tk.Label(parent, text='Voice mode stays active only while you enable it.\nCamera and microphone are never started secretly.',
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 7), justify="center").pack(pady=(1, 0))

    def _build_useful_tools(self, parent):
        tools = [
            ("▦  Calculator", self.open_calculator),
            ("▤  Notepad", lambda: self.open_app("notepad.exe")),
            ("✎  Paint", lambda: self.open_app("mspaint.exe")),
            ("▣  Calendar", self.show_calendar),
            ("文  Translator", self.open_translator),
            ("⇄  Unit Converter", self.open_converter),
        ]
        for label, command in tools:
            NeonButton(parent, label, command, accent=CYAN, compact=True).pack(fill="x", pady=2)

    # ---------------------------------------------------------- chat helpers
    def append_chat(self, role: str, text: str):
        if self.chat_text is None or not self.chat_text.winfo_exists():
            if not hasattr(self, "chat_history"):
                self.chat_history = []
            self.chat_history.append((role, text))
            self.chat_history = self.chat_history[-100:]
            return
        self.chat_text.configure(state="normal")
        stamp = datetime.now().strftime("%H:%M")
        if role == "user":
            self.chat_text.insert("end", f"YOU  ·  {stamp}\n", "user_name")
            self.chat_text.insert("end", text + "\n\n", "user_text")
        elif role == "lex":
            self.chat_text.insert("end", f"LEX  ·  {stamp}\n", "lex_name")
            self.chat_text.insert("end", text + "\n\n", "lex_text")
        else:
            self.chat_text.insert("end", text + "\n", "system_text")
        self.chat_text.configure(state="disabled")
        self.chat_text.see("end")
        if not hasattr(self, "chat_history"):
            self.chat_history = []
        self.chat_history.append((role, text))
        self.chat_history = self.chat_history[-100:]

    def send_chat(self):
        if self.chat_entry is None:
            return
        text = self.chat_entry.get().strip()
        if not text:
            return
        self.chat_entry.delete(0, "end")
        self.submit(text)

    def submit(self, text: str):
        if not self.busy.acquire(blocking=False):
            self.append_chat("system", "LEX is still working on the previous request.")
            return
        self.append_chat("user", text)
        threading.Thread(target=self._work, args=(text,), daemon=True).start()

    def _work(self, text: str):
        try:
            self.events.put(("status", "LEX PROCESSING"))
            normalized = re.sub(r"[^\w\s]", "", text.lower()).strip()
            if normalized in {"exit", "quit", "goodbye", "bye", "goodbye lex"}:
                self.events.put(("line", "LEX session close requested. Use the window close button to exit."))
                return
            prompt = core.handle_local_command(text, self.messages)
            if prompt is None:
                return
            core.log(core.OWNER, prompt)
            self.messages.append({"role": "user", "content": prompt})
            try:
                core.run_turn(self.messages)
            except Exception as exc:
                self.events.put(("line", f"LEX ERROR: {exc}"))
                while self.messages and self.messages[-1].get("role") != "user":
                    self.messages.pop()
                if self.messages:
                    self.messages.pop()
        finally:
            self.events.put(("turn_end",))
            self.events.put(("status", "VOICE LISTENING" if core.talk_mode else "LEX ONLINE"))
            self.busy.release()

    def poll_events(self):
        try:
            while True:
                item = self.events.get_nowait()
                kind = item[0]
                if kind == "line":
                    self.show_assistant_line(item[1])
                elif kind == "user":
                    self.append_chat("user", item[1])
                elif kind == "status":
                    self.status_var.set(item[1])
                    if hasattr(self, "voice_state") and self.voice_state.winfo_exists():
                        self.voice_state.configure(text=item[1])
                elif kind == "turn_end":
                    self._assistant_output_active = False
                elif kind == "ask":
                    item[2]["answer"] = self.permission_dialog(item[1])
                    item[3].set()
                elif kind == "image_result":
                    self.append_chat("lex", item[1])
                elif kind == "weather":
                    self.weather_value = item[1]
                    if hasattr(self, "weather_label") and self.weather_label.winfo_exists():
                        self.weather_label.configure(text=item[1])
                elif kind == "research":
                    if hasattr(self, "research_output") and self.research_output.winfo_exists():
                        self.research_output.delete("1.0", "end")
                        self.research_output.insert("end", item[1])
                elif kind == "reminder":
                    messagebox.showinfo("LEX Reminder", item[1], parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self.poll_events)

    def show_assistant_line(self, line: str):
        clean = line.strip()
        if clean.startswith("🎩"):
            self._assistant_output_active = True
            text = re.sub(r"^🎩\s*(LEX:)?\s*", "", clean)
            self.append_chat("lex", text)
        elif clean.startswith("🔧"):
            self._assistant_output_active = False
            self.append_chat("system", clean.replace("🔧", "TOOL ·", 1).strip())
        elif clean.startswith("⏰"):
            self._assistant_output_active = False
            self.events.put(("reminder", clean.replace("⏰", "").strip()))
        elif clean:
            if getattr(self, "_assistant_output_active", False):
                self.append_chat("lex", clean)
            else:
                self.append_chat("system", clean)

    def permission_dialog(self, prompt: str) -> str:
        lines = [line.strip() for line in prompt.strip().splitlines() if line.strip()]
        message = "\n".join(lines[:-1]) if len(lines) > 1 else (lines[0] if lines else "Allow this action?")
        always = "[a]lways" in prompt.lower()
        result = {"value": "n"}
        win = tk.Toplevel(self.root)
        win.title("LEX permission request")
        win.configure(bg=BG2)
        win.transient(self.root)
        win.resizable(False, False)
        tk.Label(win, text="LEX NEEDS YOUR PERMISSION", bg=BG2, fg=RED,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=18, pady=(16, 5))
        tk.Label(win, text=message, bg=BG2, fg=WHITE, justify="left",
                 wraplength=450, font=("Segoe UI", 10)).pack(anchor="w", padx=18, pady=8)
        row = tk.Frame(win, bg=BG2)
        row.pack(anchor="e", padx=18, pady=(6, 16))
        def choose(value):
            result["value"] = value
            win.destroy()
        NeonButton(row, "DENY", lambda: choose("n"), accent=RED, compact=True).pack(side="left", padx=3)
        if always:
            NeonButton(row, "ALWAYS THIS SESSION", lambda: choose("a"), accent=CYAN, compact=True).pack(side="left", padx=3)
        NeonButton(row, "ALLOW", lambda: choose("y"), accent=GREEN, compact=True).pack(side="left", padx=3)
        win.protocol("WM_DELETE_WINDOW", lambda: choose("n"))
        win.grab_set()
        win.wait_window()
        return result["value"]

    def ask_from_worker(self, prompt=""):
        event, result = threading.Event(), {}
        self.events.put(("ask", prompt, result, event))
        event.wait()
        return result.get("answer", "n")

    # -------------------------------------------------------------- voice I/O
    def toggle_speak(self):
        core.voice_on = bool(self.speak_var.get())
        if core.voice_on and core.pyttsx3 is None:
            messagebox.showwarning("Voice output", "Install pyttsx3 to enable spoken replies.", parent=self.root)
            core.voice_on = False
            self.speak_var.set(False)

    def toggle_voice(self):
        if core.sd is None or core.np is None:
            messagebox.showerror("Microphone unavailable", "Install sounddevice and numpy, then check Windows microphone permissions.", parent=self.root)
            return
        core.talk_mode = not core.talk_mode
        if core.talk_mode:
            core.voice_on = True
            if hasattr(self, "speak_var"):
                self.speak_var.set(True)
            self.status_var.set("VOICE LISTENING")
            if hasattr(self, "voice_button") and self.voice_button.winfo_exists():
                self.voice_button.configure(text="STOP LISTENING")
            if self.voice_thread is None or not self.voice_thread.is_alive():
                self.voice_thread = threading.Thread(target=self.voice_loop, daemon=True)
                self.voice_thread.start()
        else:
            self.status_var.set("LEX ONLINE")
            if hasattr(self, "voice_button") and self.voice_button.winfo_exists():
                self.voice_button.configure(text="START LISTENING")

    def voice_loop(self):
        while core.talk_mode:
            self.events.put(("status", "VOICE LISTENING"))
            try:
                spoken = core.listen_once()
            except Exception as exc:
                self.events.put(("line", f"Microphone error: {exc}"))
                core.talk_mode = False
                break
            if not core.talk_mode:
                break
            if not spoken:
                continue
            self.events.put(("user", f"{spoken}  🎙"))
            if not self.busy.acquire(blocking=False):
                continue
            self._work(spoken)
        self.events.put(("status", "LEX ONLINE"))

    # --------------------------------------------------------- camera controls
    def toggle_camera(self):
        if self.webcam.active:
            self.webcam.stop()
            if hasattr(self, "cam_record_btn") and self.cam_record_btn.winfo_exists():
                self.cam_record_btn.configure(text="● RECORD")
            self.camera_preview.configure(image="", text="◉\n\nWEBCAM STOPPED\nCamera access is off", fg=MUTED)
            self.camera_preview.image = None
            self.camera_status.configure(text="● CAMERA OFF · PRIVACY ENABLED", fg=GREEN)
            self.cam_start_btn.configure(text="START CAMERA")
            self._close_fullscreen()
            return
        if self.webcam.start():
            self.camera_status.configure(text="● CAMERA ACTIVE · LOCAL PREVIEW", fg=GREEN)
            self.cam_start_btn.configure(text="STOP CAMERA")
            self.camera_preview.configure(text="Starting camera…")
        else:
            messagebox.showerror("Webcam", self.webcam.last_error, parent=self.root)

    def update_webcam_preview(self):
        if self.webcam.active:
            frame = self.webcam.read()
            if frame is not None:
                try:
                    from PIL import Image, ImageTk
                    import cv2
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    image = Image.fromarray(rgb)
                    w = max(360, self.camera_preview.winfo_width()) if hasattr(self, "camera_preview") and self.camera_preview.winfo_exists() else 640
                    h = max(170, self.camera_preview.winfo_height()) if hasattr(self, "camera_preview") and self.camera_preview.winfo_exists() else 300
                    image.thumbnail((w, h))
                    photo = ImageTk.PhotoImage(image)
                    if hasattr(self, "camera_preview") and self.camera_preview.winfo_exists():
                        self.camera_preview.configure(image=photo, text="")
                        self.camera_preview.image = photo
                    if self._fullscreen_label is not None and self._fullscreen_label.winfo_exists():
                        full = Image.fromarray(rgb)
                        maxw = max(800, self._fullscreen_window.winfo_width())
                        maxh = max(500, self._fullscreen_window.winfo_height())
                        full.thumbnail((maxw, maxh))
                        self._fullscreen_image = ImageTk.PhotoImage(full)
                        self._fullscreen_label.configure(image=self._fullscreen_image)
                except Exception:
                    pass
        self.root.after(55 if self.webcam.active else 250, self.update_webcam_preview)

    def take_snapshot(self):
        if not self.webcam.active:
            messagebox.showinfo("Webcam", "Start the camera first.", parent=self.root)
            return
        path = self.webcam.snapshot()
        if path:
            self._last_snapshot = path
            self.append_chat("system", f"Snapshot saved: {path}")
            messagebox.showinfo("Snapshot saved", str(path), parent=self.root)
        else:
            messagebox.showerror("Snapshot failed", self.webcam.last_error, parent=self.root)

    def toggle_record(self):
        if not self.webcam.active:
            messagebox.showinfo("Recording", "Start the camera first.", parent=self.root)
            return
        if not self.webcam.recording:
            path = self.webcam.start_recording()
            if path:
                self.cam_record_btn.configure(text="■ STOP RECORD")
                self.append_chat("system", f"Recording to: {path}")
            else:
                messagebox.showerror("Recording", self.webcam.last_error, parent=self.root)
        else:
            self.webcam.stop_recording()
            self.cam_record_btn.configure(text="● RECORD")
            messagebox.showinfo("Recording", "Recording saved in the LEX media folder.", parent=self.root)

    def pause_recording(self):
        paused = self.webcam.toggle_pause()
        if self.webcam.recording:
            self.append_chat("system", "Recording paused." if paused else "Recording resumed.")

    def open_camera_fullscreen(self):
        if not self.webcam.active:
            messagebox.showinfo("Webcam", "Start the camera first.", parent=self.root)
            return
        if self._fullscreen_window is not None and self._fullscreen_window.winfo_exists():
            self._fullscreen_window.lift()
            return
        self._fullscreen_window = tk.Toplevel(self.root)
        self._fullscreen_window.configure(bg="#010609")
        self._fullscreen_window.title("LEX · Live Camera")
        self._fullscreen_window.state("zoomed")
        self._fullscreen_label = tk.Label(self._fullscreen_window, bg="#010609", fg=CYAN,
                                          text="LIVE CAMERA", font=("Segoe UI", 16, "bold"))
        self._fullscreen_label.pack(fill="both", expand=True)
        NeonButton(self._fullscreen_window, "CLOSE FULL SCREEN", self._close_fullscreen,
                   accent=RED, compact=True).pack(pady=8)
        self._fullscreen_window.protocol("WM_DELETE_WINDOW", self._close_fullscreen)

    def _close_fullscreen(self):
        if self._fullscreen_window is not None and self._fullscreen_window.winfo_exists():
            self._fullscreen_window.destroy()
        self._fullscreen_window = None
        self._fullscreen_label = None
        self._fullscreen_image = None

    def _escape_fullscreen(self, _event=None):
        self._close_fullscreen()

    def analyze_snapshot(self):
        path = self._last_snapshot or self.webcam.last_snapshot
        if not path or not Path(path).exists():
            messagebox.showinfo("LEX Vision", "Take a webcam snapshot first.", parent=self.root)
            return
        self.status_var.set("LEX ANALYZING IMAGE")
        def task():
            answer = core.analyze_image_file(str(path), "Describe the visible objects and scene. Do not identify people.")
            self.events.put(("image_result", answer))
            self.events.put(("status", "LEX ONLINE"))
        threading.Thread(target=task, daemon=True).start()

    # ------------------------------------------------------------- quick tools
    def open_app(self, target: str):
        def task():
            result = core.open_target(target)
            self.events.put(("line", result))
        threading.Thread(target=task, daemon=True).start()

    def power_action(self, action: str):
        # core.power_action asks for permission through the dashboard dialog.
        def task():
            result = core.power_action(action)
            self.events.put(("line", result))
        threading.Thread(target=task, daemon=True).start()

    def take_desktop_screenshot(self):
        if core.pyautogui is None:
            messagebox.showerror("Screenshot", "Install pyautogui and Pillow to capture the desktop.", parent=self.root)
            return
        if not messagebox.askyesno("Screenshot permission", "Allow LEX to capture your desktop screen?", parent=self.root):
            return
        try:
            target_dir = core.DATA_DIR / "screenshots"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"LEX_desktop_{datetime.now():%Y%m%d_%H%M%S}.png"
            core.pyautogui.screenshot().save(target)
            messagebox.showinfo("Screenshot saved", str(target), parent=self.root)
        except Exception as exc:
            messagebox.showerror("Screenshot", str(exc), parent=self.root)

    def media_action(self, action: str):
        def task():
            result = core.media_key(action)
            self.events.put(("line", result))
        threading.Thread(target=task, daemon=True).start()

    def set_volume(self, value):
        # Use media keys for a coarse hardware-independent volume adjustment.
        target = int(float(value))
        previous = getattr(self, "_last_volume_target", 65)
        delta = target - previous
        if delta and core.pyautogui is not None:
            key = "volumeup" if delta > 0 else "volumedown"
            presses = min(20, max(1, round(abs(delta) / 4)))
            try:
                core.pyautogui.press(key, presses=presses, interval=0.04)
            except Exception:
                pass
        self._last_volume_target = target

    def toggle_maximize(self):
        try:
            self.root.state("normal" if self.root.state() == "zoomed" else "zoomed")
        except tk.TclError:
            pass

    def update_clock(self):
        now = datetime.now()
        if hasattr(self, "clock_label") and self.clock_label.winfo_exists():
            self.clock_label.configure(text=now.strftime("%I:%M %p"))
            self.date_label.configure(text=now.strftime("%a, %d %b %Y"))
        self.root.after(1000, self.update_clock)

    def refresh_weather(self):
        location = os.getenv("LEX_HOME_LOCATION", "").strip()
        if not location:
            self.weather_label.configure(text="WEATHER: SET LEX_HOME_LOCATION IN .ENV")
        else:
            def task():
                try:
                    result = current_weather(location)
                except Exception as exc:
                    result = f"WEATHER UNAVAILABLE: {exc}"
                self.events.put(("weather", result))
            threading.Thread(target=task, daemon=True).start()
        self.root.after(20 * 60 * 1000, self.refresh_weather)

    def refresh_system(self):
        try:
            cpu = psutil.cpu_percent(interval=None)
            mem = psutil.virtual_memory().percent
            disk = psutil.disk_usage(str(Path.home())).percent
            self.cpu_history.append(cpu)
            self.cpu_history = self.cpu_history[-48:]
            if self.page_name == "Home":
                for gauge, value in ((getattr(self, "cpu_gauge", None), cpu),
                                     (getattr(self, "ram_gauge", None), mem),
                                     (getattr(self, "disk_gauge", None), disk)):
                    if gauge is not None and gauge.winfo_exists():
                        gauge.set_value(value)
                if hasattr(self, "uptime_label") and self.uptime_label.winfo_exists():
                    hours = (time.time() - psutil.boot_time()) / 3600
                    self.uptime_label.configure(text=f"SYSTEM UPTIME: {hours:.1f} HOURS")
                self.draw_graph()
            if self.page_name == "System Monitor" and hasattr(self, "monitor_values"):
                self.monitor_values.configure(text=self.system_report())
        except Exception:
            pass
        self.root.after(1800, self.refresh_system)

    def system_report(self):
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(str(Path.home()))
        net = psutil.net_io_counters()
        try:
            battery = psutil.sensors_battery()
        except Exception:
            battery = None
        uptime = (time.time() - psutil.boot_time()) / 3600
        rows = [
            f"CPU LOAD         {psutil.cpu_percent(interval=None):5.1f}%   ·   {psutil.cpu_count()} logical cores",
            f"MEMORY           {mem.percent:5.1f}%   ·   {mem.used/1e9:.1f} / {mem.total/1e9:.1f} GB",
            f"SYSTEM DISK      {disk.percent:5.1f}%   ·   {disk.used/1e9:.1f} / {disk.total/1e9:.1f} GB",
            f"NETWORK SENT     {net.bytes_sent/1e6:.1f} MB",
            f"NETWORK RECEIVED {net.bytes_recv/1e6:.1f} MB",
            f"UPTIME           {uptime:.1f} hours",
        ]
        if battery:
            rows.append(f"BATTERY          {battery.percent}%   ·   {'charging' if battery.power_plugged else 'on battery'}")
        return "\n".join(rows)

    # ------------------------------------------------------------- page views
    def build_chat_page(self):
        p = self.panel(self.page_host, "LEX CONVERSATION CENTER", CYAN)
        p.pack(fill="both", expand=True)
        self._build_chat_panel(p.body, compact=False)
        tk.Label(p.body, text="Tip: ask LEX to open apps, search the web, manage reminders, inspect system usage or work with files.",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", pady=(3, 0))

    def build_research_page(self):
        p = self.panel(self.page_host, "DEEP RESEARCH · WEB SOURCES", RED)
        p.pack(fill="both", expand=True)
        row = tk.Frame(p.body, bg=PANEL)
        row.pack(fill="x", pady=(0, 8))
        self.research_entry = tk.Entry(row, bg="#06131b", fg=WHITE, insertbackground=CYAN,
                                       relief="flat", font=("Segoe UI", 11))
        self.research_entry.pack(side="left", fill="x", expand=True, ipady=9, padx=(0, 8))
        self.research_entry.insert(0, "Enter a topic to research...")
        NeonButton(row, "SEARCH SOURCES", self.run_research, accent=RED).pack(side="right")
        self.research_output = tk.Text(p.body, bg="#041019", fg=WHITE, wrap="word",
                                       insertbackground=CYAN, relief="flat", font=("Segoe UI", 10),
                                       padx=12, pady=10)
        self.research_output.pack(fill="both", expand=True)
        self.research_output.insert("end", "LEX Deep Research uses the configured search provider (DDGS) to gather public web results.\n\nEnter a query above. Search results include source links where supplied by the provider.")

    def run_research(self):
        query = self.research_entry.get().strip()
        if not query or query == "Enter a topic to research...":
            return
        self.research_output.delete("1.0", "end")
        self.research_output.insert("end", f"Researching: {query}\n\nSearching public web results…")
        def task():
            result = core.web_search(query, max_results=8)
            self.events.put(("research", result))
        # Research result is handled through a simple queue callback here.
        self._research_job = threading.Thread(target=task, daemon=True)
        self._research_job.start()
        self.root.after(300, self._poll_research)

    def _poll_research(self):
        if hasattr(self, "_research_job") and self._research_job.is_alive():
            self.root.after(300, self._poll_research)
            return
        # worker's final result is held by the `research` event, which is consumed by poll_events.
        self.status_var.set("RESEARCH COMPLETE")

    def build_voice_page(self):
        p = self.panel(self.page_host, "LEX VOICE ASSISTANT", CYAN)
        p.pack(fill="both", expand=True)
        center = tk.Frame(p.body, bg=PANEL)
        center.pack(expand=True)
        tk.Label(center, text="◉", bg=PANEL, fg=CYAN, font=("Segoe UI", 82, "bold")).pack(pady=8)
        tk.Label(center, text="VOICE INTERACTION", bg=PANEL, fg=CYAN,
                 font=("Segoe UI", 16, "bold")).pack()
        tk.Label(center, text="Push-to-talk / continuous listening is controlled by you.\nThe microphone is not activated until you press Start Listening.",
                 bg=PANEL, fg=WHITE, justify="center", font=("Segoe UI", 10)).pack(pady=12)
        NeonButton(center, "START / STOP LISTENING", self.toggle_voice, accent=CYAN).pack(pady=8)
        self.voice_page_var = tk.BooleanVar(value=core.voice_on)
        tk.Checkbutton(center, text="Speak LEX replies aloud", variable=self.voice_page_var,
                       command=lambda: (setattr(core, "voice_on", self.voice_page_var.get())),
                       bg=PANEL, fg=WHITE, selectcolor=BG2).pack(pady=4)
        tk.Label(center, text="Speech recognition: Groq Whisper · Speech output: pyttsx3",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(pady=8)

    def build_apps_page(self):
        p = self.panel(self.page_host, "APPLICATION LAUNCHER", CYAN)
        p.pack(fill="both", expand=True)
        apps = [
            ("Notepad", "notepad.exe"), ("Calculator", "calc.exe"), ("Paint", "mspaint.exe"),
            ("File Explorer", "explorer.exe"), ("Task Manager", "taskmgr.exe"),
            ("Command Prompt", "cmd.exe"), ("Settings", "ms-settings:"),
            ("Chrome", "chrome"), ("Edge", "msedge"),
        ]
        grid = tk.Frame(p.body, bg=PANEL)
        grid.pack(fill="both", expand=True)
        for i, (label, target) in enumerate(apps):
            grid.grid_columnconfigure(i % 3, weight=1)
            NeonButton(grid, f"▣  {label}", lambda t=target: self.open_app(t),
                       accent=CYAN if i % 2 == 0 else RED).grid(row=i//3, column=i%3, sticky="nsew", padx=7, pady=7, ipady=18)

    def build_system_page(self):
        p = self.panel(self.page_host, "LIVE SYSTEM MONITOR", CYAN)
        p.pack(fill="both", expand=True)
        self.monitor_values = tk.Label(p.body, text=self.system_report(), bg=PANEL,
                                       fg=WHITE, justify="left", anchor="nw",
                                       font=("Consolas", 12), padx=20, pady=20)
        self.monitor_values.pack(fill="both", expand=True)
        NeonButton(p.body, "REFRESH NOW", self.refresh_system, accent=CYAN, compact=True).pack(anchor="e")

    def build_files_page(self):
        p = self.panel(self.page_host, "FILE MANAGER", CYAN)
        p.pack(fill="both", expand=True)
        toolbar = tk.Frame(p.body, bg=PANEL)
        toolbar.pack(fill="x", pady=(0, 8))
        self.folder_label = tk.Label(toolbar, text=f"CURRENT FOLDER: {self.current_folder}", bg=PANEL,
                                     fg=WHITE, font=("Segoe UI", 9), anchor="w")
        self.folder_label.pack(side="left", fill="x", expand=True)
        NeonButton(toolbar, "BROWSE FOLDER", self.choose_folder, accent=CYAN, compact=True).pack(side="right", padx=3)
        NeonButton(toolbar, "OPEN / ENTER", self.open_selected_file, accent=RED, compact=True).pack(side="right", padx=3)
        NeonButton(toolbar, "NEW FOLDER", self.create_folder, accent=CYAN, compact=True).pack(side="right", padx=3)
        NeonButton(toolbar, "RENAME", self.rename_selected, accent=CYAN, compact=True).pack(side="right", padx=3)
        NeonButton(toolbar, "DELETE", self.delete_selected, accent=RED, compact=True).pack(side="right", padx=3)
        frame = tk.Frame(p.body, bg="#041019")
        frame.pack(fill="both", expand=True)
        self.file_listbox = tk.Listbox(frame, bg="#041019", fg=WHITE,
                                       selectbackground="#14515e", relief="flat",
                                       font=("Consolas", 10))
        self.file_listbox.pack(side="left", fill="both", expand=True)
        scroll = tk.Scrollbar(frame, command=self.file_listbox.yview)
        scroll.pack(side="right", fill="y")
        self.file_listbox.configure(yscrollcommand=scroll.set)
        self.refresh_file_list()

    def choose_folder(self):
        selected = filedialog.askdirectory(initialdir=self.current_folder, parent=self.root)
        if selected:
            self.current_folder = Path(selected)
            self.refresh_file_list()

    def refresh_file_list(self):
        if self.file_listbox is None or not self.file_listbox.winfo_exists():
            return
        self.file_listbox.delete(0, "end")
        self.folder_label.configure(text=f"CURRENT FOLDER: {self.current_folder}")
        try:
            for item in sorted(self.current_folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                prefix = "[DIR] " if item.is_dir() else "[FILE]"
                self.file_listbox.insert("end", f"{prefix} {item.name}")
        except Exception as exc:
            self.file_listbox.insert("end", f"Could not list folder: {exc}")

    def open_selected_file(self):
        if self.file_listbox is None or not self.file_listbox.curselection():
            return
        row = self.file_listbox.get(self.file_listbox.curselection()[0])
        name = row[6:] if row.startswith("[DIR] ") else row[6:]
        target = self.current_folder / name.strip()
        if target.is_dir():
            self.current_folder = target
            self.refresh_file_list()
        else:
            self.open_app(str(target))

    def _selected_path(self):
        if self.file_listbox is None or not self.file_listbox.curselection():
            return None
        row = self.file_listbox.get(self.file_listbox.curselection()[0])
        name = row[6:].strip()
        return self.current_folder / name

    def create_folder(self):
        name = simpledialog.askstring("New folder", "Folder name:", parent=self.root)
        if not name:
            return
        target = self.current_folder / name.strip()
        try:
            target.mkdir(parents=False, exist_ok=False)
            self.refresh_file_list()
        except Exception as exc:
            messagebox.showerror("New folder", str(exc), parent=self.root)

    def rename_selected(self):
        source = self._selected_path()
        if source is None:
            return
        new_name = simpledialog.askstring("Rename", "New name:", initialvalue=source.name, parent=self.root)
        if not new_name or new_name == source.name:
            return
        target = source.with_name(new_name)
        if target.exists():
            messagebox.showerror("Rename", "A file or folder with that name already exists.", parent=self.root)
            return
        if not messagebox.askyesno("Confirm rename", f"Rename {source.name} to {new_name}?", parent=self.root):
            return
        try:
            source.rename(target)
            self.refresh_file_list()
        except Exception as exc:
            messagebox.showerror("Rename", str(exc), parent=self.root)

    def delete_selected(self):
        target = self._selected_path()
        if target is None:
            return
        if not messagebox.askyesno("Confirm deletion", f"Permanently delete this item?\n\n{target}", parent=self.root):
            return
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            self.refresh_file_list()
        except Exception as exc:
            messagebox.showerror("Delete", str(exc), parent=self.root)

    def build_browser_page(self):
        p = self.panel(self.page_host, "WEB BROWSER", CYAN)
        p.pack(fill="both", expand=True)
        row = tk.Frame(p.body, bg=PANEL)
        row.pack(fill="x", pady=(0, 10))
        self.url_entry = tk.Entry(row, bg="#06131b", fg=WHITE, insertbackground=CYAN,
                                  relief="flat", font=("Segoe UI", 11))
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=9, padx=(0, 8))
        self.url_entry.insert(0, "https://www.google.com")
        NeonButton(row, "OPEN WEBSITE", self.open_url, accent=CYAN).pack(side="right")
        tk.Label(p.body, text="LEX opens websites in your default system browser. It does not silently capture browser sessions or passwords.",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=5)
        NeonButton(p.body, "GO TO GOOGLE", lambda: webbrowser.open("https://www.google.com"), accent=RED).pack(anchor="w", pady=4)

    def open_url(self):
        url = self.url_entry.get().strip()
        if not url:
            return
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        webbrowser.open(url)

    def build_tools_page(self):
        p = self.panel(self.page_host, "TOOLS & UTILITIES", CYAN)
        p.pack(fill="both", expand=True)
        row = tk.Frame(p.body, bg=PANEL)
        row.pack(fill="x", pady=8)
        actions = [
            ("CALCULATOR", self.open_calculator), ("NOTEPAD", lambda: self.open_app("notepad.exe")),
            ("PAINT", lambda: self.open_app("mspaint.exe")), ("CALENDAR", self.show_calendar),
            ("TRANSLATOR", self.open_translator), ("UNIT CONVERTER", self.open_converter),
            ("NETWORK INFO", self.show_network_page), ("SECURITY", self.show_security_page),
        ]
        for i, (label, command) in enumerate(actions):
            NeonButton(row, label, command, accent=RED if i % 2 else CYAN).grid(row=i//2, column=i%2, sticky="ew", padx=8, pady=8, ipady=15)
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=1)

    def build_settings_page(self):
        p = self.panel(self.page_host, "LEX SETTINGS", CYAN)
        p.pack(fill="both", expand=True)
        env_path = core.BASE_DIR / ".env"
        has_key = bool(core.get_api_key())
        settings = [
            f"AI PROVIDER       Groq",
            f"CHAT MODEL        {core.CHAT_MODEL}",
            f"VISION MODEL      {core.VISION_MODEL}",
            f"API KEY STATUS    {'CONFIGURED · HIDDEN' if has_key else 'NOT CONFIGURED'}",
            f"DATA DIRECTORY    {core.DATA_DIR}",
            f"WEATHER LOCATION {os.getenv('LEX_HOME_LOCATION') or 'Not configured'}",
            f"WEBCAM MODULE     {'Available' if self.webcam.available else 'Install opencv-python'}",
            f"VOICE INPUT       {'Available' if core.sd is not None else 'Install sounddevice + numpy'}",
            f"VOICE OUTPUT      {'Available' if core.pyttsx3 is not None else 'Install pyttsx3'}",
        ]
        tk.Label(p.body, text="\n".join(settings), bg=PANEL, fg=WHITE,
                 justify="left", anchor="nw", font=("Consolas", 10), padx=14, pady=12).pack(fill="x")
        row = tk.Frame(p.body, bg=PANEL)
        row.pack(anchor="w", pady=10)
        NeonButton(row, "OPEN .ENV CONFIG", self.open_env_file, accent=CYAN).pack(side="left", padx=4)
        NeonButton(row, "TEST GROQ CONNECTION", self.test_groq, accent=RED).pack(side="left", padx=4)
        NeonButton(row, "CLEAR CHAT CONTEXT", self.clear_context, accent=CYAN).pack(side="left", padx=4)
        tk.Label(p.body, text="Never share your API key. LEX reads it from the project .env file and does not show it here.",
                 bg=PANEL, fg=AMBER, font=("Segoe UI", 9)).pack(anchor="w", pady=8)

    def open_env_file(self):
        path = core.BASE_DIR / ".env"
        if not path.exists():
            sample = core.BASE_DIR / ".env.example"
            if sample.exists():
                path.write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
            else:
                path.write_text("GROQ_API_KEY=\nGROQ_MODEL=openai/gpt-oss-120b\n", encoding="utf-8")
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(path))
            else:
                webbrowser.open(path.as_uri())
        except Exception as exc:
            messagebox.showerror("Settings", str(exc), parent=self.root)

    def test_groq(self):
        def task():
            try:
                result = core.client.chat.completions.create(
                    model=core.CHAT_MODEL,
                    messages=[{"role": "user", "content": "Reply with exactly: LEX connection verified."}],
                    max_completion_tokens=40,
                )
                message = result.choices[0].message.content or "No response text."
            except Exception as exc:
                message = f"Groq connection failed: {exc}"
            self.events.put(("image_result", message))
        threading.Thread(target=task, daemon=True).start()

    def clear_context(self):
        if messagebox.askyesno("Clear chat", "Clear this conversation context? Saved memory, tasks and reminders will remain.", parent=self.root):
            self.messages.clear()
            if self.chat_text is not None:
                self.chat_text.configure(state="normal")
                self.chat_text.delete("1.0", "end")
                self.chat_text.configure(state="disabled")

    def build_about_page(self):
        p = self.panel(self.page_host, "ABOUT LEX", RED)
        p.pack(fill="both", expand=True)
        tk.Label(p.body, text="L E X", bg=PANEL, fg=CYAN,
                 font=("Segoe UI", 48, "bold", "italic")).pack(pady=(55, 5))
        tk.Label(p.body, text="YOUR SMART AI ASSISTANT", bg=PANEL, fg=WHITE,
                 font=("Segoe UI", 14, "bold")).pack()
        tk.Label(p.body, text="Think it. Say it. Let LEX handle it.", bg=PANEL, fg=RED,
                 font=("Segoe UI", 12, "bold", "italic")).pack(pady=10)
        tk.Label(p.body, text="LEX Desktop Assistant · Version 2.0\nPowered by Groq AI\nBuilt with Python, Tkinter, psutil, PyAutoGUI and OpenCV (optional).",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 10), justify="center").pack(pady=20)

    def show_security_page(self):
        self.clear_page()
        p = self.panel(self.page_host, "SECURITY & PRIVACY STATUS", RED)
        p.pack(fill="both", expand=True)
        text = tk.Text(p.body, bg="#041019", fg=WHITE, wrap="word", relief="flat", font=("Segoe UI", 10), padx=12, pady=12)
        text.pack(fill="both", expand=True)
        lines = [
            "LEX PRIVACY STATUS",
            "• Webcam: only opens after you click START CAMERA; stopped when LEX closes.",
            "• Microphone: only listens while voice mode is enabled.",
            "• Image analysis: a snapshot is sent to Groq only when you click Analyze Snapshot.",
            "• API key: loaded from .env and never shown in this panel.",
            "• Destructive actions: require confirmation.",
            "",
            "WINDOWS SECURITY CHECK",
        ]
        try:
            if sys.platform.startswith("win"):
                result = subprocess.run(["powershell", "-NoProfile", "-Command",
                    "(Get-MpComputerStatus | Select-Object AntivirusEnabled,RealTimeProtectionEnabled | Format-List | Out-String)"],
                    capture_output=True, text=True, timeout=8)
                lines.append(result.stdout.strip() or "Windows Defender status not available.")
            else:
                lines.append("Detailed Defender status is only available on Windows.")
        except Exception as exc:
            lines.append(f"Could not query Windows Defender: {exc}")
        lines += ["", "LEX reports only information it can actually query. It does not claim to replace antivirus software."]
        text.insert("end", "\n".join(lines))
        text.configure(state="disabled")

    def show_network_page(self):
        self.clear_page()
        p = self.panel(self.page_host, "NETWORK INFORMATION", CYAN)
        p.pack(fill="both", expand=True)
        info = []
        stats = psutil.net_io_counters()
        info.append(f"Bytes sent:     {stats.bytes_sent/1e6:.2f} MB")
        info.append(f"Bytes received: {stats.bytes_recv/1e6:.2f} MB")
        info.append("\nNetwork interfaces:")
        for name, addresses in psutil.net_if_addrs().items():
            info.append(f"\n{name}")
            for address in addresses:
                if getattr(address, "address", None):
                    info.append(f"  {address.family}: {address.address}")
        text = tk.Text(p.body, bg="#041019", fg=WHITE, font=("Consolas", 10), relief="flat", padx=12, pady=12)
        text.pack(fill="both", expand=True)
        text.insert("end", "\n".join(info))
        text.configure(state="disabled")

    def show_power_page(self):
        self.clear_page()
        p = self.panel(self.page_host, "POWER OPTIONS", RED)
        p.pack(fill="both", expand=True)
        for label, action in (("LOCK WORKSTATION", "lock"), ("SLEEP", "sleep"),
                              ("RESTART", "restart"), ("SHUTDOWN", "shutdown")):
            NeonButton(p.body, label, lambda a=action: self.power_action(a),
                       accent=RED, compact=False).pack(fill="x", pady=8)
        tk.Label(p.body, text="Restart and shutdown require a separate confirmation. Windows shutdown/restart is scheduled with a 30-second cancellation window.",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 8), wraplength=650, justify="left").pack(anchor="w", pady=10)

    # --------------------------------------------------------------- utilities
    def open_calculator(self):
        expression = simpledialog.askstring("LEX Calculator", "Enter a mathematical expression (e.g. 45 * (12 + 3)):", parent=self.root)
        if not expression:
            return
        try:
            result = safe_eval(expression)
            messagebox.showinfo("Calculator result", f"{expression} = {result}", parent=self.root)
        except Exception as exc:
            messagebox.showerror("Calculator", str(exc), parent=self.root)

    def show_calendar(self):
        now = datetime.now()
        view = calendar.month(now.year, now.month)
        messagebox.showinfo("LEX Calendar", f"{now.strftime('%B %Y')}\n\n{view}\nCalendar events/reminders can be managed through LEX chat.", parent=self.root)

    def open_translator(self):
        text = simpledialog.askstring("LEX Translator", "Text to translate:", parent=self.root)
        if not text:
            return
        language = simpledialog.askstring("LEX Translator", "Translate into which language?", initialvalue="French", parent=self.root)
        if not language:
            return
        self.status_var.set("TRANSLATING")
        def task():
            try:
                response = core.client.chat.completions.create(
                    model=core.CHAT_MODEL,
                    messages=[{"role": "system", "content": "Translate faithfully. Return only the translation."},
                              {"role": "user", "content": f"Translate this into {language}:\n\n{text}"}],
                    max_completion_tokens=700,
                )
                result = response.choices[0].message.content or "No translation returned."
            except Exception as exc:
                result = f"Translation failed: {exc}"
            self.events.put(("image_result", result))
            self.events.put(("status", "LEX ONLINE"))
        threading.Thread(target=task, daemon=True).start()

    def open_converter(self):
        categories = {
            "Length (m to km)": lambda v: f"{v} m = {v/1000:g} km",
            "Weight (kg to lb)": lambda v: f"{v} kg = {v*2.2046226218:g} lb",
            "Temperature (°C to °F)": lambda v: f"{v} °C = {(v*9/5)+32:g} °F",
            "Speed (km/h to m/s)": lambda v: f"{v} km/h = {v/3.6:g} m/s",
            "Volume (L to mL)": lambda v: f"{v} L = {v*1000:g} mL",
            "Data (GB to MB)": lambda v: f"{v} GB = {v*1000:g} MB (decimal)",
        }
        choice = simpledialog.askstring("Unit Converter", "Choose: " + " | ".join(categories), parent=self.root)
        if not choice:
            return
        fn = categories.get(choice)
        if not fn:
            messagebox.showerror("Unit Converter", "Use one of the category names shown in the prompt.", parent=self.root)
            return
        value = simpledialog.askfloat("Unit Converter", "Enter the value:", parent=self.root)
        if value is None:
            return
        messagebox.showinfo("Conversion", fn(value), parent=self.root)

    def attach_file(self):
        path = filedialog.askopenfilename(parent=self.root, title="Attach a file",
                                          filetypes=[("Supported files", "*.txt *.md *.py *.json *.csv *.jpg *.jpeg *.png *.webp"), ("All files", "*.*")])
        if not path:
            return
        ext = Path(path).suffix.lower()
        if ext in {".jpg", ".jpeg", ".png", ".webp"}:
            self.append_chat("system", f"Selected image: {Path(path).name}. Analyzing with Groq vision…")
            def task():
                result = core.analyze_image_file(path, "Describe this image and extract any clearly visible text.")
                self.events.put(("image_result", result))
            threading.Thread(target=task, daemon=True).start()
            return
        try:
            if Path(path).stat().st_size > 1_000_000:
                messagebox.showwarning("Attachment", "For safety, text attachments are limited to 1 MB.", parent=self.root)
                return
            content = Path(path).read_text(encoding="utf-8", errors="replace")
            self.submit(f"Please analyze this attached file: {Path(path).name}\n\n{content[:18000]}")
        except Exception as exc:
            messagebox.showerror("Attachment", str(exc), parent=self.root)

    def close(self):
        if not messagebox.askyesno("Exit LEX", "Close LEX and stop camera/voice activity?", parent=self.root):
            return
        core.talk_mode = False
        try:
            self.webcam.stop()
        except Exception:
            pass
        try:
            sys.stdout = self._original_stdout
            sys.stderr = self._original_stderr
        except Exception:
            pass
        self.root.destroy()


# ---------------------------------------------------------------------------
def bootstrap(root: tk.Tk):
    core.load_config()
    key = core.get_api_key()
    if not key:
        key = simpledialog.askstring("Groq API key", "Enter your Groq API key (input is hidden):",
                                     parent=root, show="*")
        if not key:
            raise RuntimeError("No GROQ_API_KEY found. Add it to .env and restart LEX.")
        env_path = core.BASE_DIR / ".env"
        previous = env_path.read_text(encoding="utf-8") if env_path.exists() else "GROQ_MODEL=openai/gpt-oss-120b\n"
        lines = [line for line in previous.splitlines() if not line.strip().startswith("GROQ_API_KEY=")]
        lines.insert(0, f"GROQ_API_KEY={key.strip()}")
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        load_dotenv(env_path, override=True)
        key = core.get_api_key()
    core.client = Groq(api_key=key)
    # A low-impact validation request makes the online badge truthful.
    core.client.models.list()
    core.restore_reminders()


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        bootstrap(root)
    except Exception as exc:
        messagebox.showerror("LEX startup failed", str(exc), parent=root)
        root.destroy()
        return
    root.deiconify()
    app = LexDashboard(root)
    sys.stdout = UIWriter(app.events)
    import builtins
    builtins.input = app.ask_from_worker
    hello = f"{core.greeting()}, {core.OWNER}. LEX is online and ready."
    pending = sum(1 for item in core.load_data()["todos"] if not item["done"])
    if pending:
        hello += f" You have {pending} open task{'s' if pending != 1 else ''}."
    app.append_chat("lex", hello)
    app.append_chat("system", "Dashboard initialized. Camera and microphone remain off until you activate them.")
    threading.Thread(target=core.speak, args=(hello,), daemon=True).start()
    root.mainloop()
