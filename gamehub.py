# GameHub 1.0 — Premium Gaming Launcher
# Python 3.10+
# Install: py -m pip install customtkinter pillow
# Run:     py gamehub.py
#
# Features:
# - Steam and Epic Games library detection
# - Custom games with executable or launcher URL
# - Search, source filters, sorting and favorites
# - Playtime and launch statistics for directly launched games
# - Cover image caching and asynchronous image loading
# - Add/edit/remove custom games
# - Accent color, fullscreen and persistent settings
# - Local JSON data; no account or payment system required

from __future__ import annotations

import os
import re
import sys
import json
import time
import hashlib
import threading
import subprocess
import webbrowser
import urllib.request
import queue
import shlex
import colorsys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox

import tkinter as tk
import customtkinter as ctk
from PIL import Image, ImageOps

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DATA_DIR = ROOT / "mdt" / "data"
GAMES_DIR = DATA_DIR / "games"
APPDATA = Path(os.environ.get("APPDATA", str(Path.home()))) / "GameHub"
COVERS_DIR = APPDATA / "covers"

SETTINGS_FILE = APPDATA / "settings.json"
STATS_FILE = APPDATA / "stats.json"

for folder in (GAMES_DIR, COVERS_DIR):
    folder.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Appearance
# ---------------------------------------------------------------------------

APP_NAME = "GameHub"
VERSION = "0.41"
WINDOW_SIZE = "1440x900"
MIN_WINDOW_SIZE = (1050, 680)
FONT = "Segoe UI"

BG = "#080B11"
SIDEBAR = "#0D121B"
PANEL = "#121A26"
CARD = "#151F2D"
CARD_HOVER = "#1D2A3B"
LINE = "#263548"
TEXT = "#F3F6FC"
MUTED = "#91A0B4"
DIM = "#617087"
GREEN = "#50D890"
RED = "#FF657A"

ACCENTS = ["#FF9D32", "#8D7CFF", "#32C8B2", "#FF6482", "#58B9F5"]
SOURCE_INFO = {
    "steam": ("STEAM", "#75B9E8"),
    "epic": ("EPIC GAMES", "#D7DCE5"),
    "custom": ("MY GAMES", GREEN),
}
USER_AGENT = {"User-Agent": f"Mozilla/5.0 {APP_NAME}/{VERSION}"}

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("dark-blue")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def read_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError, TypeError):
        return default


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2, ensure_ascii=False)
    os.replace(temp, path)


def format_time(seconds: int | float) -> str:
    seconds = max(0, int(seconds or 0))
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours:
        return f"{hours} h {minutes} min"
    return f"{minutes} min"


def tint_for(name: str) -> str:
    digest = hashlib.md5(name.encode("utf-8", errors="ignore")).hexdigest()
    hue = int(digest[:4], 16) % 360 / 360
    rgb = colorsys.hsv_to_rgb(hue, 0.42, 0.34)
    return "#%02x%02x%02x" % tuple(int(part * 255) for part in rgb)


def shade(hex_color: str, factor: float = 0.86) -> str:
    try:
        values = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
        return "#%02x%02x%02x" % tuple(max(0, min(255, int(v * factor))) for v in values)
    except (ValueError, TypeError):
        return hex_color


def open_folder(path: Path):
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(path))
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def open_safe_url(url: str):
    if not isinstance(url, str):
        raise ValueError("Invalid launch URL.")
    allowed = ("steam:", "com.epicgames.launcher:", "https://", "http://")
    if not url.lower().startswith(allowed):
        raise ValueError("Unsupported URL type.")
    if os.name == "nt":
        os.startfile(url)
    else:
        webbrowser.open(url)


def get_json(url: str):
    request = urllib.request.Request(url, headers=USER_AGENT)
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Game discovery
# ---------------------------------------------------------------------------

def steam_roots() -> list[Path]:
    home = Path.home()
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam",
        Path(r"C:\Program Files\Steam"),
        home / ".steam" / "steam",
        home / ".local" / "share" / "Steam",
    ]

    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                steam_path = winreg.QueryValueEx(key, "SteamPath")[0]
                candidates.insert(0, Path(steam_path.replace("/", "\\")))
        except (ImportError, OSError):
            pass

    found = []
    for path in candidates:
        try:
            path = path.expanduser().resolve()
            if path.is_dir() and path not in found:
                found.append(path)
        except OSError:
            continue
    return found


def steam_games() -> list[dict]:
    games, seen = [], set()

    for root in steam_roots():
        libraries = [root]
        vdf = root / "steamapps" / "libraryfolders.vdf"

        try:
            content = vdf.read_text(encoding="utf-8", errors="ignore")
            for raw_path in re.findall(r'"path"\s+"([^"]+)"', content):
                candidate = Path(raw_path.replace("\\\\", "\\"))
                if candidate not in libraries:
                    libraries.append(candidate)
        except OSError:
            pass

        for library in libraries:
            steamapps = library / "steamapps"
            try:
                manifests = list(steamapps.glob("appmanifest_*.acf"))
            except OSError:
                continue

            for manifest in manifests:
                try:
                    content = manifest.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue

                app_match = re.search(r'"appid"\s+"(\d+)"', content)
                name_match = re.search(r'"name"\s+"([^"]+)"', content)
                if not app_match or not name_match:
                    continue

                app_id, name = app_match.group(1), name_match.group(1)
                if app_id in seen or re.search(r"Steamworks Common|Steam Linux Runtime|^Proton", name, re.I):
                    continue

                seen.add(app_id)
                games.append({
                    "id": f"steam-{app_id}",
                    "name": name,
                    "source": "steam",
                    "cover": f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/library_600x900.jpg",
                    "launch": {"url": f"steam://rungameid/{app_id}"},
                })

    return games


def epic_games() -> list[dict]:
    if os.name != "nt":
        return []

    manifest_dir = Path(r"C:\ProgramData\Epic\EpicGamesLauncher\Data\Manifests")
    games = []

    try:
        manifests = list(manifest_dir.glob("*.item"))
    except OSError:
        return []

    for path in manifests:
        data = read_json(path, {})
        name = data.get("DisplayName")
        app_name = data.get("AppName")
        if not name or not app_name:
            continue

        namespace = data.get("CatalogNamespace", "")
        catalog_id = data.get("CatalogItemId", "")
        url = (
            f"com.epicgames.launcher://apps/{namespace}%3A{catalog_id}%3A{app_name}"
            "?action=launch&silent=true"
        )
        games.append({
            "id": f"epic-{app_name}",
            "name": name,
            "source": "epic",
            "cover": None,
            "launch": {"url": url},
        })

    return games


def custom_games() -> list[dict]:
    games = []
    for path in sorted(GAMES_DIR.glob("*.json")):
        if path.name.startswith("_"):
            continue

        data = read_json(path, {})
        if not data.get("name"):
            continue

        if data.get("url"):
            launch = {"url": data["url"]}
        else:
            launch = {
                "exe": data.get("exe"),
                "args": data.get("args", []),
                "cwd": data.get("cwd"),
            }

        cover = data.get("cover")
        if cover and not re.match(r"^https?://", str(cover), re.I):
            cover = str((GAMES_DIR / cover).resolve())

        games.append({
            "id": f"custom-{path.stem}",
            "name": data["name"],
            "source": "custom",
            "genre": data.get("genre", ""),
            "description": data.get("description", ""),
            "cover": cover,
            "launch": launch,
            "config_file": str(path),
        })

    return games


def launch_game(game: dict):
    launch = game.get("launch") or {}

    if launch.get("url"):
        open_safe_url(launch["url"])
        return None

    exe_value = launch.get("exe")
    if not exe_value:
        raise ValueError('Game entry is missing both "exe" and "url".')

    exe_path = Path(exe_value).expanduser()
    if not exe_path.is_absolute():
        exe_path = (ROOT / exe_path).resolve()

    if not exe_path.is_file():
        raise FileNotFoundError(f"Game executable was not found:\n{exe_path}")

    args = launch.get("args", [])
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError("Launch arguments must be a list of text values.")

    cwd_value = launch.get("cwd")
    cwd = Path(cwd_value).expanduser() if cwd_value else exe_path.parent
    if not cwd.is_absolute():
        cwd = (ROOT / cwd).resolve()

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return subprocess.Popen([str(exe_path), *args], cwd=str(cwd), creationflags=flags)


# ---------------------------------------------------------------------------
# Add game dialog
# ---------------------------------------------------------------------------

class GameEditor(ctk.CTkToplevel):
    def __init__(self, master, on_save, existing=None):
        super().__init__(master)
        self.on_save = on_save
        self.existing = existing or {}
        self.title("Add a game" if not existing else "Edit game")
        self.geometry("560x590")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        self.transient(master)
        self.grab_set()

        self.name_var = tk.StringVar(value=self.existing.get("name", ""))
        self.exe_var = tk.StringVar(value=self.existing.get("exe", ""))
        self.url_var = tk.StringVar(value=self.existing.get("url", ""))
        self.cwd_var = tk.StringVar(value=self.existing.get("cwd", ""))
        self.cover_var = tk.StringVar(value=self.existing.get("cover", ""))
        self.genre_var = tk.StringVar(value=self.existing.get("genre", ""))
        self.description_var = tk.StringVar(value=self.existing.get("description", ""))
        self.args_var = tk.StringVar(value=" ".join(self.existing.get("args", [])))

        ctk.CTkLabel(self, text="ADD TO YOUR LIBRARY", text_color=ACCENTS[0],
                     font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=28, pady=(25, 4))
        ctk.CTkLabel(self, text="Your game, your collection.", text_color=TEXT,
                     font=("Segoe UI", 24, "bold")).pack(anchor="w", padx=28, pady=(0, 18))

        body = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=16)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 20))

        self._field(body, "GAME NAME", self.name_var)
        self._field(body, "EXECUTABLE (.EXE)", self.exe_var, browse="exe")
        self._field(body, "LAUNCH URL (OPTIONAL)", self.url_var)
        self._field(body, "WORKING DIRECTORY (OPTIONAL)", self.cwd_var, browse="folder")
        self._field(body, "COVER IMAGE (OPTIONAL)", self.cover_var, browse="image")
        self._field(body, "GENRE (OPTIONAL)", self.genre_var)
        self._field(body, "LAUNCH ARGUMENTS (OPTIONAL)", self.args_var)
        self._field(body, "DESCRIPTION (OPTIONAL)", self.description_var)

        ctk.CTkButton(self, text="SAVE GAME", height=44, corner_radius=12,
                      fg_color=ACCENTS[0], hover_color=shade(ACCENTS[0]),
                      text_color="#11151B", font=("Segoe UI", 12, "bold"),
                      command=self.save).pack(fill="x", padx=22, pady=(0, 22))

    def _field(self, parent, label, variable, browse=None):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(row, text=label, text_color=MUTED,
                     font=("Segoe UI", 9, "bold")).pack(anchor="w")
        line = ctk.CTkFrame(row, fg_color="transparent")
        line.pack(fill="x", pady=(4, 0))
        ctk.CTkEntry(line, textvariable=variable, height=34, fg_color=CARD,
                     border_color=LINE, text_color=TEXT).pack(side="left", fill="x", expand=True)
        if browse:
            ctk.CTkButton(line, text="…", width=38, height=34, fg_color=CARD_HOVER,
                          hover_color=LINE, command=lambda: self._browse(variable, browse)).pack(side="right", padx=(6, 0))

    def _browse(self, variable, kind):
        if kind == "exe":
            value = filedialog.askopenfilename(filetypes=[("Applications", "*.exe"), ("All files", "*.*")])
        elif kind == "image":
            value = filedialog.askopenfilename(filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"), ("All files", "*.*")])
        else:
            value = filedialog.askdirectory()
        if value:
            variable.set(value)

    def save(self):
        name = self.name_var.get().strip()
        exe = self.exe_var.get().strip()
        url = self.url_var.get().strip()

        if not name:
            messagebox.showwarning("Missing name", "Enter a game name.", parent=self)
            return
        if not exe and not url:
            messagebox.showwarning("Missing launch target", "Choose an EXE or enter a launcher URL.", parent=self)
            return
        if url and not url.lower().startswith(("steam:", "com.epicgames.launcher:", "https://", "http://")):
            messagebox.showwarning("Unsupported URL", "Use a Steam, Epic or HTTP(S) URL.", parent=self)
            return

        filename = re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_").lower() or "game"
        target = GAMES_DIR / f"{filename}.json"
        counter = 2
        while target.exists() and not self.existing.get("config_file") == str(target):
            target = GAMES_DIR / f"{filename}_{counter}.json"
            counter += 1

        data = {
            "name": name,
            "genre": self.genre_var.get().strip(),
            "description": self.description_var.get().strip(),
            "args": shlex.split(self.args_var.get().strip(), posix=False) if self.args_var.get().strip() else [],
            "exe": exe,
            "url": url,
            "cwd": self.cwd_var.get().strip(),
            "cover": self.cover_var.get().strip(),
        }
        write_json(target, data)

        old_file = self.existing.get("config_file")
        if old_file and old_file != str(target):
            try:
                Path(old_file).unlink(missing_ok=True)
            except OSError:
                pass

        self.on_save()
        self.destroy()


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------

class GameHub(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title(f"{APP_NAME} — v{VERSION}")
        self.geometry(WINDOW_SIZE)
        self.minsize(*MIN_WINDOW_SIZE)
        self.configure(fg_color=BG)

        self.settings = read_json(SETTINGS_FILE, {})
        self.settings.setdefault("accent", 0)
        self.settings.setdefault("favorites", [])
        self.settings.setdefault("fullscreen", False)
        self.stats = read_json(STATS_FILE, {})
        self.store_offers = []
        self.store_loading = False
        self.games = []
        self.current_page = "Home"
        self.source_filter = "All"
        self.search_var = tk.StringVar()
        self.sort_var = tk.StringVar(value="Name A–Z")
        self.image_cache = {}
        self.message_queue = queue.Queue()
        self.executor = ThreadPoolExecutor(max_workers=5)
        self.render_job = None
        self.toast_job = None
        self.is_fullscreen = bool(self.settings.get("fullscreen", False))

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_main()
        self._bind_events()

        self.attributes("-fullscreen", self.is_fullscreen)
        self.refresh_games(show_toast=False)
        self.after(150, self._poll_queue)
        self.protocol("WM_DELETE_WINDOW", self.close)

    @property
    def accent(self):
        try:
            return ACCENTS[int(self.settings.get("accent", 0)) % len(ACCENTS)]
        except (ValueError, TypeError):
            return ACCENTS[0]

    def font(self, size=13, weight="normal"):
        return ctk.CTkFont(family=FONT, size=size, weight=weight)

    def save_all(self):
        write_json(SETTINGS_FILE, self.settings)
        write_json(STATS_FILE, self.stats)

    # ----- UI construction -------------------------------------------------

    def _build_sidebar(self):
        self.sidebar = ctk.CTkFrame(self, width=245, corner_radius=0, fg_color=SIDEBAR)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)

        brand = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        brand.pack(fill="x", padx=22, pady=(27, 30))
        logo = ctk.CTkFrame(brand, width=43, height=43, corner_radius=13, fg_color=self.accent)
        logo.pack(side="left")
        logo.pack_propagate(False)
        ctk.CTkLabel(logo, text="G", font=self.font(26, "bold"), text_color="#11151B").pack(expand=True)
        brand_text = ctk.CTkFrame(brand, fg_color="transparent")
        brand_text.pack(side="left", padx=11)
        ctk.CTkLabel(brand_text, text="GAMEHUB", font=self.font(18, "bold"), text_color=TEXT).pack(anchor="w")
        ctk.CTkLabel(brand_text, text="YOUR GAMING SPACE", font=self.font(9, "bold"), text_color=MUTED).pack(anchor="w")

        ctk.CTkLabel(self.sidebar, text="WORKSPACE", font=self.font(10, "bold"),
                     text_color=DIM).pack(anchor="w", padx=24, pady=(0, 10))

        self.nav_buttons = {}
        for page, icon, label in [
            ("Home", "⌂", "Home"),
            ("Library", "▦", "Library"),
            ("Favorites", "★", "Favorites"),
            ("Store", "⌕", "Discover deals"),
            ("Statistics", "▥", "Statistics"),
            ("Settings", "⚙", "Settings"),
        ]:
            button = ctk.CTkButton(
                self.sidebar, text=f"  {icon}     {label}", anchor="w", height=46,
                corner_radius=12, fg_color="transparent", hover_color=CARD_HOVER,
                text_color=MUTED, font=self.font(14, "bold"),
                command=lambda p=page: self.show_page(p)
            )
            button.pack(fill="x", padx=13, pady=3)
            self.nav_buttons[page] = button

        ctk.CTkFrame(self.sidebar, height=1, fg_color=LINE).pack(fill="x", padx=22, pady=22)
        ctk.CTkLabel(self.sidebar, text="YOUR COLLECTION", font=self.font(10, "bold"),
                     text_color=DIM).pack(anchor="w", padx=24, pady=(0, 10))

        self.total_games_label = ctk.CTkLabel(self.sidebar, text="0 GAMES",
                                              font=self.font(12, "bold"), text_color=TEXT)
        self.total_games_label.pack(anchor="w", padx=24, pady=4)
        self.playtime_label = ctk.CTkLabel(self.sidebar, text="0 min played",
                                           font=self.font(11), text_color=MUTED)
        self.playtime_label.pack(anchor="w", padx=24)

        bottom = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=13, pady=17)
        self._side_button(bottom, "＋   Add a game", self.add_game)
        self._side_button(bottom, "▤   Open games folder", lambda: open_folder(GAMES_DIR))
        self._side_button(bottom, "⛶   Toggle fullscreen", self.toggle_fullscreen)
        ctk.CTkLabel(bottom, text=f"GAMEHUB  •  v{VERSION}", font=self.font(9, "bold"),
                     text_color=DIM).pack(anchor="w", padx=12, pady=(13, 0))

    def _side_button(self, parent, text, command):
        ctk.CTkButton(parent, text=text, command=command, anchor="w", height=38,
                      fg_color="transparent", hover_color=CARD_HOVER, text_color=MUTED,
                      font=self.font(12, "bold"), corner_radius=10).pack(fill="x", pady=2)

    def _build_main(self):
        self.main = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(1, weight=1)

        self.topbar = ctk.CTkFrame(self.main, fg_color=BG, corner_radius=0, height=78)
        self.topbar.grid(row=0, column=0, sticky="ew", padx=28, pady=(18, 8))
        self.topbar.grid_columnconfigure(1, weight=1)

        self.page_title = ctk.CTkLabel(self.topbar, text="Welcome back",
                                       font=self.font(27, "bold"), text_color=TEXT)
        self.page_title.grid(row=0, column=0, sticky="w", pady=(4, 0))

        self.search_entry = ctk.CTkEntry(
            self.topbar, textvariable=self.search_var, width=270, height=40,
            placeholder_text="Search your games  (Ctrl+F)", corner_radius=12,
            fg_color=PANEL, border_color=LINE, text_color=TEXT,
            placeholder_text_color=DIM, font=self.font(12)
        )
        self.search_entry.grid(row=0, column=2, sticky="e", padx=(10, 12))
        self.search_entry.bind("<KeyRelease>", lambda _e: self.defer_render())

        ctk.CTkButton(self.topbar, text="↻", width=42, height=40, corner_radius=12,
                      fg_color=PANEL, hover_color=CARD_HOVER, text_color=TEXT,
                      font=self.font(19, "bold"), command=self.refresh_games).grid(row=0, column=3)

        self.content = ctk.CTkScrollableFrame(
            self.main, fg_color=BG, corner_radius=0,
            scrollbar_button_color=LINE, scrollbar_button_hover_color=MUTED
        )
        self.content.grid(row=1, column=0, sticky="nsew", padx=(25, 12), pady=(0, 17))
        self.content.grid_columnconfigure(0, weight=1)

    def _bind_events(self):
        self.bind("<Control-f>", lambda _e: self.search_entry.focus_set())
        self.bind("<Escape>", self._escape)
        self.bind("<F11>", lambda _e: self.toggle_fullscreen())

    def _escape(self, _event=None):
        if self.is_fullscreen:
            self.toggle_fullscreen()
        else:
            self.search_var.set("")
            self.defer_render()

    # ----- Navigation ------------------------------------------------------

    def _clear_content(self):
        for widget in self.content.winfo_children():
            widget.destroy()

    def _set_active_nav(self):
        for page, button in self.nav_buttons.items():
            active = page == self.current_page
            button.configure(
                fg_color=self.accent if active else "transparent",
                text_color="#10151B" if active else MUTED,
                hover_color=shade(self.accent) if active else CARD_HOVER
            )

    def show_page(self, page):
        self.current_page = page
        self.search_var.set("")
        self._set_active_nav()
        self.page_title.configure(text={
            "Home": "Welcome back",
            "Library": "Your library",
            "Favorites": "Your favorites",
            "Store": "Discover deals",
            "Statistics": "Gaming statistics",
            "Settings": "Settings",
        }.get(page, page))
        self._clear_content()

        if page == "Home":
            self.render_home()
        elif page == "Library":
            self.render_library()
        elif page == "Favorites":
            self.render_favorites()
        elif page == "Store":
            self.render_store()
        elif page == "Statistics":
            self.render_statistics()
        elif page == "Settings":
            self.render_settings()

    def defer_render(self):
        if self.render_job:
            try:
                self.after_cancel(self.render_job)
            except tk.TclError:
                pass
        self.render_job = self.after(180, self._rerender_current)

    def _rerender_current(self):
        self.render_job = None
        if self.current_page == "Home":
            self.render_home()
        elif self.current_page == "Library":
            self.render_library()
        elif self.current_page == "Favorites":
            self.render_favorites()
        elif self.current_page == "Statistics":
            self.render_statistics()
        elif self.current_page == "Store":
            self.render_store()

    # ----- Game refresh ----------------------------------------------------

    def refresh_games(self, show_toast=True):
        self.games = steam_games() + epic_games() + custom_games()
        self.games.sort(key=lambda g: g.get("name", "").casefold())
        self._update_sidebar_stats()

        if self.current_page == "Home":
            self.render_home()
        elif self.current_page == "Library":
            self.render_library()
        elif self.current_page == "Favorites":
            self.render_favorites()
        elif self.current_page == "Statistics":
            self.render_statistics()

        if show_toast:
            self.toast(f"Library refreshed — {len(self.games)} games found")

    def _update_sidebar_stats(self):
        total_seconds = sum(item.get("seconds", 0) for item in self.stats.values())
        self.total_games_label.configure(text=f"{len(self.games)} GAMES")
        self.playtime_label.configure(text=f"{format_time(total_seconds)} played")

    # ----- Shared UI elements ---------------------------------------------

    def _section_heading(self, parent, title, subtitle=None, right_text=None, right_command=None):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=(18, 11))
        left = ctk.CTkFrame(row, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(left, text=title, font=self.font(19, "bold"), text_color=TEXT).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(left, text=subtitle, font=self.font(11), text_color=MUTED).pack(anchor="w", pady=(3, 0))
        if right_text:
            ctk.CTkButton(row, text=right_text, command=right_command, width=115, height=32,
                          corner_radius=9, fg_color=PANEL, hover_color=CARD_HOVER,
                          text_color=TEXT, font=self.font(10, "bold")).pack(side="right")
        return row

    def _stat_card(self, parent, label, value, note):
        card = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=15)
        card.pack(side="left", fill="x", expand=True, padx=(0, 10))
        ctk.CTkLabel(card, text=label, font=self.font(9, "bold"), text_color=MUTED).pack(
            anchor="w", padx=15, pady=(13, 4))
        ctk.CTkLabel(card, text=value, font=self.font(22, "bold"), text_color=TEXT).pack(anchor="w", padx=15)
        ctk.CTkLabel(card, text=note, font=self.font(10), text_color=DIM).pack(
            anchor="w", padx=15, pady=(3, 13))

    def _empty_state(self, title, subtitle, button_text, command):
        panel = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=18)
        panel.pack(fill="x", padx=4, pady=14)
        ctk.CTkLabel(panel, text="◇", font=self.font(42, "bold"), text_color=self.accent).pack(pady=(22, 4))
        ctk.CTkLabel(panel, text=title, font=self.font(18, "bold"), text_color=TEXT).pack()
        ctk.CTkLabel(panel, text=subtitle, font=self.font(11), text_color=MUTED,
                     wraplength=560, justify="center").pack(pady=(6, 15))
        ctk.CTkButton(panel, text=button_text, command=command, height=36, width=190,
                      corner_radius=10, fg_color=self.accent, hover_color=shade(self.accent),
                      text_color="#11151B", font=self.font(10, "bold")).pack(pady=(0, 22))

    # ----- Home ------------------------------------------------------------

    def render_home(self):
        self._clear_content()
        self._set_active_nav()

        total = len(self.games)
        total_seconds = sum(item.get("seconds", 0) for item in self.stats.values())
        favorites = len(self.settings.get("favorites", []))
        played = [g for g in self.games if self.stats.get(g["id"], {}).get("last_played")]
        latest = max(played, key=lambda g: self.stats[g["id"]]["last_played"]) if played else None

        intro = ctk.CTkFrame(self.content, fg_color="transparent")
        intro.pack(fill="x", padx=4, pady=(8, 12))
        ctk.CTkLabel(intro, text="YOUR GAMES. YOUR WORLD.", font=self.font(10, "bold"),
                     text_color=self.accent).pack(anchor="w")
        ctk.CTkLabel(intro, text="Ready for your next session?", font=self.font(26, "bold"),
                     text_color=TEXT).pack(anchor="w", pady=(5, 0))

        stats_row = ctk.CTkFrame(self.content, fg_color="transparent")
        stats_row.pack(fill="x", padx=4, pady=(5, 10))
        self._stat_card(stats_row, "GAMES IN LIBRARY", str(total), "Across connected launchers")
        self._stat_card(stats_row, "TOTAL PLAYTIME", format_time(total_seconds), "Tracked by GameHub")
        self._stat_card(stats_row, "FAVORITES", str(favorites), "Your pinned games")

        if latest:
            data = self.stats[latest["id"]]
            self._banner(latest, "PICK UP WHERE YOU LEFT OFF",
                         f"{format_time(data.get('seconds', 0))} played",
                         "PLAY NOW", lambda g=latest: self.play_game(g))
        elif self.games:
            self._banner(self.games[0], "YOUR LIBRARY IS READY",
                         "Choose a game and start your next session.",
                         "OPEN LIBRARY", lambda: self.show_page("Library"))
        else:
            self._empty_state("Your gaming space is ready",
                              "Install a game from Steam or Epic, or add your own executable.",
                              "ADD YOUR FIRST GAME", self.add_game)

        recent = sorted(played, key=lambda g: self.stats[g["id"]].get("last_played", 0),
                        reverse=True) if played else self.games[:6]
        self._section_heading(self.content, "Recently played", "Jump back into your games",
                              "VIEW LIBRARY", lambda: self.show_page("Library"))
        if recent:
            self._render_grid(recent[:6], columns=3, compact=True)

        self._section_heading(self.content, "Quick actions", "Manage your gaming space")
        actions = ctk.CTkFrame(self.content, fg_color="transparent")
        actions.pack(fill="x", padx=4, pady=(0, 18))
        self._action_tile(actions, "＋", "Add a game", "Add an EXE or launcher URL", self.add_game)
        self._action_tile(actions, "▦", "Open library", "Browse your collection", lambda: self.show_page("Library"))

    def _banner(self, game, eyebrow, detail, button_text, command):
        banner = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=19, height=205)
        banner.pack(fill="x", padx=4, pady=(4, 12))
        banner.pack_propagate(False)

        art = ctk.CTkFrame(banner, width=245, corner_radius=14, fg_color=tint_for(game["name"]))
        art.pack(side="left", fill="y", padx=12, pady=12)
        art.pack_propagate(False)
        image_label = ctk.CTkLabel(art, text=game["name"][:1].upper(),
                                   font=self.font(64, "bold"), text_color="#FFFFFF")
        image_label.pack(expand=True)
        self.load_image(game.get("cover"), (450, 340), image_label)

        info = ctk.CTkFrame(banner, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, padx=18, pady=20)
        ctk.CTkLabel(info, text=eyebrow, text_color=self.accent,
                     font=self.font(10, "bold")).pack(anchor="w")
        ctk.CTkLabel(info, text=game["name"], text_color=TEXT,
                     font=self.font(25, "bold"), wraplength=580).pack(anchor="w", pady=(7, 4))
        ctk.CTkLabel(info, text=detail, text_color=MUTED, font=self.font(12)).pack(anchor="w")
        ctk.CTkButton(info, text=button_text, command=command, height=38, width=150,
                      corner_radius=10, fg_color=self.accent, hover_color=shade(self.accent),
                      text_color="#11151B", font=self.font(11, "bold")).pack(anchor="w", pady=(15, 0))

    def _action_tile(self, parent, icon, title, subtitle, command):
        ctk.CTkButton(parent, text=f"{icon}   {title}\n      {subtitle}", command=command,
                      height=74, corner_radius=13, anchor="w", fg_color=PANEL,
                      hover_color=CARD_HOVER, text_color=TEXT,
                      font=self.font(12, "bold")).pack(side="left", fill="x", expand=True, padx=(0, 9))

    # ----- Library and favorites ------------------------------------------

    def _filtered_games(self, games):
        query = self.search_var.get().strip().casefold()
        result = [g for g in games if not query or query in g.get("name", "").casefold()]
        if self.source_filter != "All":
            result = [g for g in result if g.get("source") == self.source_filter.lower()]
        order = self.sort_var.get()
        if order == "Name Z–A":
            result.sort(key=lambda g: g.get("name", "").casefold(), reverse=True)
        elif order == "Most played":
            result.sort(key=lambda g: self.stats.get(g["id"], {}).get("seconds", 0), reverse=True)
        elif order == "Recently played":
            result.sort(key=lambda g: self.stats.get(g["id"], {}).get("last_played", 0), reverse=True)
        else:
            result.sort(key=lambda g: g.get("name", "").casefold())
        return result

    def _filter_bar(self, parent):
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", padx=4, pady=(0, 10))
        for value in ["All", "Steam", "Epic", "Custom"]:
            selected = value == self.source_filter
            ctk.CTkButton(bar, text=value, command=lambda v=value: self._set_filter(v),
                          width=max(65, len(value) * 9 + 20), height=31, corner_radius=15,
                          fg_color=self.accent if selected else PANEL,
                          hover_color=shade(self.accent) if selected else CARD_HOVER,
                          text_color="#10151B" if selected else MUTED,
                          font=self.font(10, "bold")).pack(side="left", padx=(0, 7))

        ctk.CTkOptionMenu(bar, variable=self.sort_var,
                          values=["Name A–Z", "Name Z–A", "Most played", "Recently played"],
                          width=150, height=31, fg_color=PANEL, button_color=CARD_HOVER,
                          button_hover_color=LINE, dropdown_fg_color=PANEL,
                          font=self.font(10)).pack(side="right")

    def _set_filter(self, value):
        self.source_filter = value
        self.render_library()

    def render_library(self):
        self._clear_content()
        self._set_active_nav()
        self._section_heading(self.content, "All your games",
                              f"{len(self.games)} games detected across your launchers",
                              "ADD GAME", self.add_game)
        self._filter_bar(self.content)
        games = self._filtered_games(self.games)
        if games:
            self._render_grid(games, columns=4)
        else:
            self._empty_state("No games found", "Try another search or add a game to your collection.",
                              "ADD A GAME", self.add_game)

    def render_favorites(self):
        self._clear_content()
        self._set_active_nav()
        favorite_ids = set(self.settings.get("favorites", []))
        games = self._filtered_games([g for g in self.games if g["id"] in favorite_ids])
        self._section_heading(self.content, "Your favorites", f"{len(games)} pinned games")
        if games:
            self._render_grid(games, columns=4)
        else:
            self._empty_state("No favorites yet", "Press the star on a game card to pin it here.",
                              "BROWSE LIBRARY", lambda: self.show_page("Library"))

    def _render_grid(self, games, columns=4, compact=False):
        grid = ctk.CTkFrame(self.content, fg_color="transparent")
        grid.pack(fill="x", padx=0, pady=(0, 15))
        for column in range(columns):
            grid.grid_columnconfigure(column, weight=1, uniform="cards")
        for index, game in enumerate(games):
            card = self._game_card(grid, game, compact)
            card.grid(row=index // columns, column=index % columns,
                      padx=5, pady=6, sticky="nsew")

    def _game_card(self, parent, game, compact=False):
        card = ctk.CTkFrame(parent, fg_color=CARD, corner_radius=15,
                            border_width=1, border_color=LINE)
        card.grid_columnconfigure(0, weight=1)
        image_height = 132 if compact else 165

        art = ctk.CTkFrame(card, height=image_height, corner_radius=11,
                           fg_color=tint_for(game["name"]))
        art.pack(fill="x", padx=8, pady=(8, 7))
        art.pack_propagate(False)
        image_label = ctk.CTkLabel(art, text=game["name"][:1].upper(),
                                   font=self.font(42, "bold"), text_color="#FFFFFF")
        image_label.pack(expand=True)
        self.load_image(game.get("cover"), (340, image_height * 2), image_label)

        info = ctk.CTkFrame(card, fg_color="transparent")
        info.pack(fill="x", padx=10)
        ctk.CTkLabel(info, text=game.get("name", "Unknown game"),
                     font=self.font(12, "bold"), text_color=TEXT,
                     anchor="w", justify="left", wraplength=190).pack(fill="x", anchor="w")

        source, color = SOURCE_INFO.get(game.get("source"), ("GAME", MUTED))
        ctk.CTkLabel(info, text=source, font=self.font(9, "bold"),
                     text_color=color).pack(anchor="w", pady=(3, 0))

        stat = self.stats.get(game["id"], {})
        if stat.get("seconds", 0):
            ctk.CTkLabel(info, text=format_time(stat["seconds"]) + " played",
                         text_color=MUTED, font=self.font(10)).pack(anchor="w", pady=(4, 0))

        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.pack(fill="x", padx=8, pady=(9, 9))
        ctk.CTkButton(actions, text="▶  PLAY", command=lambda g=game: self.play_game(g),
                      height=32, corner_radius=9, fg_color=self.accent,
                      hover_color=shade(self.accent), text_color="#11151B",
                      font=self.font(10, "bold")).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(actions, text="ⓘ", width=34, height=32, corner_radius=9,
                      fg_color=PANEL, hover_color=CARD_HOVER, text_color=TEXT,
                      command=lambda g=game: self.show_game_details(g)).pack(side="left", padx=(6, 0))

        favorite = game["id"] in self.settings.get("favorites", [])
        ctk.CTkButton(actions, text="★" if favorite else "☆", width=35, height=32,
                      corner_radius=9, fg_color=PANEL, hover_color=CARD_HOVER,
                      text_color=self.accent, font=self.font(15),
                      command=lambda g=game: self.toggle_favorite(g)).pack(side="right", padx=(6, 0))

        if game.get("source") == "custom":
            ctk.CTkButton(actions, text="⋯", width=35, height=32, corner_radius=9,
                          fg_color=PANEL, hover_color=CARD_HOVER, text_color=MUTED,
                          font=self.font(15),
                          command=lambda g=game: self.game_options(g)).pack(side="right", padx=(0, 5))
        return card

    # ----- Game details, store and statistics ------------------------------

    def show_game_details(self, game):
        win = ctk.CTkToplevel(self)
        win.title(f"{game['name']} — Game Details")
        win.geometry("760x650")
        win.minsize(620, 520)
        win.configure(fg_color=BG)
        win.transient(self)
        win.grab_set()
        outer = ctk.CTkScrollableFrame(win, fg_color=BG)
        outer.pack(fill="both", expand=True, padx=18, pady=18)
        hero = ctk.CTkFrame(outer, fg_color=PANEL, corner_radius=16)
        hero.pack(fill="x", pady=(0, 14))
        cover = ctk.CTkLabel(hero, text=game.get("name", "G")[:1], width=170, height=220,
                             fg_color=tint_for(game.get("name", "Game")), corner_radius=12,
                             font=self.font(48, "bold"), text_color=TEXT)
        cover.pack(side="left", padx=14, pady=14)
        self.load_image(game.get("cover"), (170, 220), cover)
        info = ctk.CTkFrame(hero, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, padx=8, pady=18)
        source, source_color = SOURCE_INFO.get(game.get("source"), ("GAME", MUTED))
        ctk.CTkLabel(info, text=source, text_color=source_color,
                     font=self.font(10, "bold")).pack(anchor="w")
        ctk.CTkLabel(info, text=game.get("name", "Unknown"), text_color=TEXT,
                     font=self.font(24, "bold"), wraplength=430).pack(anchor="w", pady=(6, 8))
        stat = self.stats.get(game["id"], {})
        ctk.CTkLabel(info, text=f"{format_time(stat.get('seconds', 0))} tracked  •  {stat.get('launches', 0)} launches",
                     text_color=MUTED, font=self.font(11)).pack(anchor="w", pady=3)
        last = stat.get("last_played")
        last_text = time.strftime("%d.%m.%Y %H:%M", time.localtime(last)) if last else "Never"
        ctk.CTkLabel(info, text=f"Last played: {last_text}", text_color=MUTED,
                     font=self.font(11)).pack(anchor="w", pady=3)
        ctk.CTkButton(info, text="▶  PLAY NOW", command=lambda: self.play_game(game),
                      fg_color=self.accent, hover_color=shade(self.accent), text_color="#11151B",
                      height=38, font=self.font(11, "bold")).pack(anchor="w", pady=(16, 0))

        details = ctk.CTkFrame(outer, fg_color=PANEL, corner_radius=14)
        details.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(details, text="ABOUT THIS GAME", text_color=self.accent,
                     font=self.font(10, "bold")).pack(anchor="w", padx=18, pady=(16, 5))
        desc = game.get("description") or "No description has been added for this game yet."
        ctk.CTkLabel(details, text=desc, text_color=TEXT, justify="left", wraplength=660,
                     font=self.font(12)).pack(anchor="w", padx=18, pady=(0, 16))

        tech = ctk.CTkFrame(outer, fg_color=PANEL, corner_radius=14)
        tech.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(tech, text="GAME INFORMATION", text_color=self.accent,
                     font=self.font(10, "bold")).pack(anchor="w", padx=18, pady=(15, 8))
        launch = game.get("launch", {})
        rows = [
            ("Platform", source),
            ("Genre", game.get("genre") or "Not set"),
            ("Install / working folder", launch.get("cwd") or (str(Path(launch.get("exe", "")).parent) if launch.get("exe") else "Managed by launcher")),
            ("Launch target", launch.get("exe") or launch.get("url") or "Not available"),
            ("Launch arguments", " ".join(launch.get("args", [])) or "None"),
            ("Achievements", "Steam achievements are not connected yet" if game.get("source") == "steam" else "Not exposed by this launcher"),
        ]
        for label, value in rows:
            line = ctk.CTkFrame(tech, fg_color="transparent")
            line.pack(fill="x", padx=18, pady=4)
            ctk.CTkLabel(line, text=label, width=155, anchor="w", text_color=MUTED,
                         font=self.font(10, "bold")).pack(side="left")
            ctk.CTkLabel(line, text=str(value), anchor="w", justify="left", wraplength=460,
                         text_color=TEXT, font=self.font(10)).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(tech, text="OPEN INSTALL FOLDER", height=34, fg_color=CARD,
                      hover_color=CARD_HOVER, text_color=TEXT,
                      command=lambda: self._open_game_folder(game)).pack(anchor="w", padx=18, pady=14)

        if game.get("source") == "steam":
            achievement_panel = ctk.CTkFrame(outer, fg_color=PANEL, corner_radius=14)
            achievement_panel.pack(fill="x", pady=(0, 12))
            ctk.CTkLabel(achievement_panel, text="STEAM ACHIEVEMENTS", text_color=self.accent,
                         font=self.font(10, "bold")).pack(anchor="w", padx=18, pady=(14, 6))
            achievement_status = ctk.CTkLabel(achievement_panel,
                text="Connect Steam API credentials in Settings to view achievements.",
                text_color=MUTED, font=self.font(10), wraplength=650, justify="left")
            achievement_status.pack(anchor="w", padx=18, pady=(0, 8))
            ctk.CTkButton(achievement_panel, text="LOAD ACHIEVEMENTS", height=33,
                          fg_color=CARD, hover_color=CARD_HOVER, text_color=TEXT,
                          command=lambda g=game, f=achievement_panel, lab=achievement_status:
                              self.load_steam_achievements(g, f, lab)).pack(anchor="w", padx=18, pady=(0, 14))

    def load_steam_achievements(self, game, panel, status_label):
        key = self.settings.get("steam_api_key", "").strip()
        steam_id = self.settings.get("steam_id", "").strip()
        if not key or not steam_id:
            status_label.configure(text="Add Steam Web API key and SteamID64 in Settings first.")
            return
        app_id = game["id"].removeprefix("steam-")
        status_label.configure(text="Loading achievement data…")
        def worker():
            try:
                base = "https://api.steampowered.com/"
                player_url = (base + "ISteamUserStats/GetPlayerAchievements/v1/?appid=" + app_id
                              + "&key=" + key + "&steamid=" + steam_id)
                schema_url = (base + "ISteamUserStats/GetSchemaForGame/v2/?key=" + key + "&appid=" + app_id)
                player = get_json(player_url).get("playerstats", {})
                schema = get_json(schema_url).get("game", {}).get("availableGameStats", {}).get("achievements", [])
                names = {a.get("name"): a.get("displayName", a.get("name", "Achievement")) for a in schema}
                entries = player.get("achievements", [])
                unlocked = sum(1 for a in entries if int(a.get("achieved", 0)) == 1)
                rows = [(names.get(a.get("apiname"), a.get("apiname", "Achievement")),
                         int(a.get("achieved", 0)) == 1) for a in entries]
                self.message_queue.put(("achievements", (panel, status_label, unlocked, len(rows), rows)))
            except Exception as exc:
                self.message_queue.put(("achievements_error", (panel, status_label, str(exc))))
        threading.Thread(target=worker, daemon=True).start()

    def _open_game_folder(self, game):
        launch = game.get("launch", {})
        value = launch.get("cwd") or (str(Path(launch.get("exe", "")).parent) if launch.get("exe") else None)
        if value and Path(value).exists():
            open_folder(Path(value))
        elif game.get("config_file"):
            open_folder(Path(game["config_file"]).parent)
        else:
            messagebox.showinfo("Install folder", "This launcher's install folder is not available.")

    def render_statistics(self):
        self._clear_content()
        self._set_active_nav()
        total_seconds = sum(int(v.get("seconds", 0)) for v in self.stats.values())
        launches = sum(int(v.get("launches", 0)) for v in self.stats.values())
        played = [g for g in self.games if self.stats.get(g["id"], {}).get("seconds", 0) > 0]
        self._section_heading(self.content, "Your gaming activity", "Playtime and launch history saved on this PC")
        row = ctk.CTkFrame(self.content, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=8)
        self._stat_card(row, "TOTAL TRACKED TIME", format_time(total_seconds), "GameHub process tracking")
        self._stat_card(row, "TOTAL LAUNCHES", str(launches), "Recorded launch attempts")
        self._stat_card(row, "GAMES PLAYED", str(len(played)), "Games with tracked playtime")
        self._section_heading(self.content, "Most played", "Sorted by tracked playtime")
        ordered = sorted(self.games, key=lambda g: self.stats.get(g["id"], {}).get("seconds", 0), reverse=True)
        if not ordered or not any(self.stats.get(g["id"], {}).get("seconds", 0) for g in ordered):
            self._empty_state("No playtime yet", "Launch a directly tracked game from GameHub to start collecting statistics.",
                              "OPEN LIBRARY", lambda: self.show_page("Library"))
            return
        for index, game in enumerate(ordered[:12], 1):
            st = self.stats.get(game["id"], {})
            line = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=11)
            line.pack(fill="x", padx=5, pady=4)
            ctk.CTkLabel(line, text=f"#{index}", width=48, text_color=self.accent,
                         font=self.font(13, "bold")).pack(side="left", padx=10, pady=12)
            ctk.CTkLabel(line, text=game["name"], text_color=TEXT,
                         font=self.font(12, "bold")).pack(side="left", padx=8)
            ctk.CTkLabel(line, text=format_time(st.get("seconds", 0)), text_color=MUTED,
                         font=self.font(11, "bold")).pack(side="right", padx=18)

    def load_store_offers(self):
        if self.store_loading:
            return
        self.store_loading = True
        self.toast("Loading current Steam offers…")
        def worker():
            offers = []
            try:
                data = get_json("https://store.steampowered.com/api/featuredcategories/?cc=fi&l=english")
                specials = data.get("specials", {}).get("items", [])
                for item in specials:
                    offers.append({
                        "name": item.get("name", "Unknown game"),
                        "cover": item.get("header_image"),
                        "discount": item.get("discount_percent", 0),
                        "price": item.get("final_price", 0) / 100,
                        "original": item.get("original_price", 0) / 100,
                        "url": "https://store.steampowered.com/app/" + str(item.get("id", "")),
                        "platform": "STEAM",
                    })
            except Exception:
                pass
            self.message_queue.put(("store", offers))
        threading.Thread(target=worker, daemon=True).start()

    def render_store(self):
        self._clear_content()
        self._set_active_nav()
        self._section_heading(self.content, "Deals worth checking", "Live featured discounts from the Finnish Steam store",
                              "REFRESH", self.load_store_offers)
        ctk.CTkLabel(self.content, text="Offers are provided by Steam Store. Prices and availability can change.",
                     text_color=MUTED, font=self.font(10)).pack(anchor="w", padx=7, pady=(0, 12))
        query = self.search_var.get().strip().casefold()
        visible_offers = [o for o in self.store_offers if not query or query in o["name"].casefold()]
        if not self.store_offers:
            self._empty_state("Find your next game", "Load current Steam discounts and browse offers.",
                              "LOAD STEAM OFFERS", self.load_store_offers)
            return
        if not visible_offers:
            self._empty_state("No matching offers", "Try another search term.", "CLEAR SEARCH",
                              lambda: (self.search_var.set(""), self.render_store()))
            return
        grid = ctk.CTkFrame(self.content, fg_color="transparent")
        grid.pack(fill="x")
        for col in range(3): grid.grid_columnconfigure(col, weight=1, uniform="deals")
        for i, offer in enumerate(visible_offers):
            card = ctk.CTkFrame(grid, fg_color=CARD, corner_radius=14)
            card.grid(row=i//3, column=i%3, padx=5, pady=6, sticky="nsew")
            art = ctk.CTkLabel(card, text="", height=105, fg_color=tint_for(offer["name"]), corner_radius=10)
            art.pack(fill="x", padx=8, pady=8)
            self.load_image(offer.get("cover"), (320, 105), art)
            ctk.CTkLabel(card, text=offer["name"], text_color=TEXT, font=self.font(11, "bold"),
                         wraplength=190).pack(anchor="w", padx=11)
            ctk.CTkLabel(card, text=f"-{offer['discount']}%   €{offer['price']:.2f}  (was €{offer['original']:.2f})",
                         text_color=GREEN, font=self.font(10, "bold")).pack(anchor="w", padx=11, pady=5)
            ctk.CTkButton(card, text="VIEW STEAM OFFER", height=30, fg_color=self.accent,
                          hover_color=shade(self.accent), text_color="#11151B",
                          command=lambda u=offer["url"]: open_safe_url(u)).pack(fill="x", padx=9, pady=(3, 10))

    # ----- Game actions ----------------------------------------------------

    def add_game(self):
        GameEditor(self, self.refresh_games)

    def game_options(self, game):
        window = ctk.CTkToplevel(self)
        window.title(game["name"])
        window.geometry("330x210")
        window.resizable(False, False)
        window.configure(fg_color=BG)
        window.transient(self)
        ctk.CTkLabel(window, text=game["name"], font=self.font(17, "bold"),
                     text_color=TEXT, wraplength=280).pack(pady=(20, 15))
        ctk.CTkButton(window, text="EDIT GAME", height=38, fg_color=PANEL,
                      hover_color=CARD_HOVER, command=lambda: self._edit_game(window, game)).pack(fill="x", padx=22, pady=5)
        ctk.CTkButton(window, text="REMOVE FROM GAMEHUB", height=38, fg_color="#512532",
                      hover_color="#713344", command=lambda: self._remove_game(window, game)).pack(fill="x", padx=22, pady=5)

    def _edit_game(self, window, game):
        window.destroy()
        path = Path(game["config_file"])
        data = read_json(path, {})
        data["config_file"] = str(path)
        GameEditor(self, self.refresh_games, data)

    def _remove_game(self, window, game):
        if messagebox.askyesno("Remove game", f"Remove {game['name']} from GameHub?\nThe game itself will not be uninstalled."):
            try:
                Path(game["config_file"]).unlink(missing_ok=True)
            except OSError as error:
                messagebox.showerror("Could not remove game", str(error))
                return
            window.destroy()
            self.refresh_games()
            self.toast("Game removed from GameHub")

    def toggle_favorite(self, game):
        favorites = self.settings.setdefault("favorites", [])
        if game["id"] in favorites:
            favorites.remove(game["id"])
            message = "Removed from favorites"
        else:
            favorites.append(game["id"])
            message = "Added to favorites"
        self.save_all()
        self.toast(message)
        self._rerender_current()

    def play_game(self, game):
        try:
            process = launch_game(game)
        except Exception as error:
            messagebox.showerror("Could not launch game", str(error))
            return

        stats = self.stats.setdefault(game["id"], {
            "seconds": 0, "launches": 0, "last_played": 0
        })
        stats["launches"] = stats.get("launches", 0) + 1
        stats["last_played"] = time.time()
        self.save_all()
        self.toast(f"Launching {game['name']}")

        if process is not None:
            def track_process():
                start = time.time()
                try:
                    process.wait()
                    elapsed = int(time.time() - start)
                    stats["seconds"] = stats.get("seconds", 0) + elapsed
                    write_json(STATS_FILE, self.stats)
                    self.message_queue.put(("stats_updated", None))
                except Exception:
                    pass
            threading.Thread(target=track_process, daemon=True).start()

        self._update_sidebar_stats()

    # ----- Settings --------------------------------------------------------

    def render_settings(self):
        self._clear_content()
        self._set_active_nav()
        self._section_heading(self.content, "Personalize GameHub", "Make your launcher feel like yours")

        panel = ctk.CTkFrame(self.content, fg_color=PANEL, corner_radius=16)
        panel.pack(fill="x", padx=4, pady=6)

        ctk.CTkLabel(panel, text="ACCENT COLOR", font=self.font(11, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(20, 12))
        swatches = ctk.CTkFrame(panel, fg_color="transparent")
        swatches.pack(anchor="w", padx=16, pady=(0, 18))
        for index, color in enumerate(ACCENTS):
            ctk.CTkButton(swatches, text="✓" if index == int(self.settings.get("accent", 0)) else "",
                          width=42, height=42, corner_radius=13, fg_color=color,
                          hover_color=shade(color), text_color="#11151B",
                          command=lambda i=index: self.set_accent(i)).pack(side="left", padx=5)

        ctk.CTkFrame(panel, height=1, fg_color=LINE).pack(fill="x", padx=20)
        ctk.CTkLabel(panel, text="DISPLAY", font=self.font(11, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(17, 8))
        ctk.CTkButton(panel, text="Toggle fullscreen  (F11)", command=self.toggle_fullscreen,
                      height=38, width=230, fg_color=CARD, hover_color=CARD_HOVER,
                      text_color=TEXT, corner_radius=10, font=self.font(11, "bold")).pack(
                          anchor="w", padx=20, pady=(0, 17))

        ctk.CTkFrame(panel, height=1, fg_color=LINE).pack(fill="x", padx=20)
        ctk.CTkLabel(panel, text="LIBRARY", font=self.font(11, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(17, 8))
        ctk.CTkButton(panel, text="Open custom games folder", command=lambda: open_folder(GAMES_DIR),
                      height=38, width=230, fg_color=CARD, hover_color=CARD_HOVER,
                      text_color=TEXT, corner_radius=10, font=self.font(11, "bold")).pack(
                          anchor="w", padx=20, pady=(0, 8))
        ctk.CTkButton(panel, text="Refresh detected games", command=self.refresh_games,
                      height=38, width=230, fg_color=CARD, hover_color=CARD_HOVER,
                      text_color=TEXT, corner_radius=10, font=self.font(11, "bold")).pack(
                          anchor="w", padx=20, pady=(0, 18))

        ctk.CTkFrame(panel, height=1, fg_color=LINE).pack(fill="x", padx=20, pady=(3, 12))
        ctk.CTkLabel(panel, text="STEAM PLAYTIME SYNC (OPTIONAL)", font=self.font(11, "bold"),
                     text_color=MUTED).pack(anchor="w", padx=20, pady=(0, 7))
        ctk.CTkLabel(panel, text="Requires your Steam Web API key and SteamID64. Steam profile game details must be public.",
                     text_color=MUTED, font=self.font(10), wraplength=760).pack(anchor="w", padx=20, pady=(0, 8))
        self.steam_key_var = tk.StringVar(value=self.settings.get("steam_api_key", ""))
        self.steam_id_var = tk.StringVar(value=self.settings.get("steam_id", ""))
        ctk.CTkEntry(panel, textvariable=self.steam_key_var, placeholder_text="Steam Web API key",
                     show="•", width=360, height=36, fg_color=CARD, border_color=LINE).pack(anchor="w", padx=20, pady=4)
        ctk.CTkEntry(panel, textvariable=self.steam_id_var, placeholder_text="SteamID64",
                     width=360, height=36, fg_color=CARD, border_color=LINE).pack(anchor="w", padx=20, pady=4)
        ctk.CTkButton(panel, text="SAVE STEAM SYNC SETTINGS", height=35, fg_color=self.accent,
                      hover_color=shade(self.accent), text_color="#11151B",
                      command=self.save_steam_settings).pack(anchor="w", padx=20, pady=(7, 10))
        ctk.CTkButton(panel, text="SYNC STEAM PLAYTIME", height=35, fg_color=CARD,
                      hover_color=CARD_HOVER, text_color=TEXT,
                      command=self.sync_steam_playtime).pack(anchor="w", padx=20, pady=(0, 15))

        ctk.CTkLabel(self.content, text=f"GameHub {VERSION}  •  Local data stays on this PC.",
                     text_color=DIM, font=self.font(10)).pack(anchor="w", padx=8, pady=14)

    def save_steam_settings(self):
        self.settings["steam_api_key"] = self.steam_key_var.get().strip()
        self.settings["steam_id"] = self.steam_id_var.get().strip()
        self.save_all()
        self.toast("Steam sync settings saved")

    def sync_steam_playtime(self):
        key = self.settings.get("steam_api_key", "").strip()
        steam_id = self.settings.get("steam_id", "").strip()
        if not key or not steam_id:
            messagebox.showinfo("Steam sync", "Add your Steam Web API key and SteamID64 first.")
            return
        def worker():
            try:
                url = ("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/?key="
                       + key + "&steamid=" + steam_id + "&include_appinfo=1&include_played_free_games=1")
                payload = get_json(url).get("response", {}).get("games", [])
                by_app = {str(item.get("appid")): item for item in payload}
                for game in self.games:
                    if game.get("source") != "steam":
                        continue
                    app_id = game["id"].removeprefix("steam-")
                    item = by_app.get(app_id)
                    if item:
                        st = self.stats.setdefault(game["id"], {"seconds": 0, "launches": 0, "last_played": 0})
                        st["steam_minutes"] = int(item.get("playtime_forever", 0))
                        st["seconds"] = max(int(st.get("seconds", 0)), st["steam_minutes"] * 60)
                write_json(STATS_FILE, self.stats)
                self.message_queue.put(("steam_sync", len(by_app)))
            except Exception as exc:
                self.message_queue.put(("steam_sync_error", str(exc)))
        threading.Thread(target=worker, daemon=True).start()
        self.toast("Syncing Steam playtime…")

    def set_accent(self, index):
        self.settings["accent"] = index
        self.save_all()
        self._build_refresh_theme()
        self.show_page("Settings")
        self.toast("Accent color updated")

    def _build_refresh_theme(self):
        logo = self.sidebar.winfo_children()[0].winfo_children()[0]
        logo.configure(fg_color=self.accent)

    def toggle_fullscreen(self):
        self.is_fullscreen = not self.is_fullscreen
        self.attributes("-fullscreen", self.is_fullscreen)
        self.settings["fullscreen"] = self.is_fullscreen
        self.save_all()

    # ----- Image loading ---------------------------------------------------

    def load_image(self, reference, size, label):
        if not reference:
            return
        key = (str(reference), size)
        if key in self.image_cache:
            label.configure(image=self.image_cache[key], text="")
            return
        self.executor.submit(self._fetch_image, str(reference), size, label)

    def _fetch_image(self, reference, size, label):
        try:
            image_path = reference
            if reference.lower().startswith(("http://", "https://")):
                image_path = COVERS_DIR / (hashlib.md5(reference.encode()).hexdigest() + ".img")
                if not image_path.exists():
                    request = urllib.request.Request(reference, headers=USER_AGENT)
                    with urllib.request.urlopen(request, timeout=12) as response:
                        image_path.write_bytes(response.read())

            with Image.open(image_path) as source:
                image = ImageOps.fit(source.convert("RGB"), size, method=Image.Resampling.LANCZOS)
            self.message_queue.put(("image", (reference, size, image, label)))
        except Exception:
            pass

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.message_queue.get_nowait()
                if kind == "image":
                    reference, size, image, label = payload
                    ctk_image = ctk.CTkImage(light_image=image, dark_image=image, size=size)
                    self.image_cache[(reference, size)] = ctk_image
                    try:
                        if label.winfo_exists():
                            label.configure(image=ctk_image, text="")
                    except tk.TclError:
                        pass
                elif kind == "stats_updated":
                    self._update_sidebar_stats()
                    if self.current_page in ("Home", "Library", "Favorites", "Statistics"):
                        self._rerender_current()
                elif kind == "achievements":
                    panel, status_label, unlocked, total, rows = payload
                    try:
                        if panel.winfo_exists():
                            status_label.configure(text=f"{unlocked} / {total} achievements unlocked")
                            for name, achieved in rows[:30]:
                                ctk.CTkLabel(panel, text=("✓  " if achieved else "○  ") + name,
                                    text_color=GREEN if achieved else MUTED, anchor="w",
                                    font=self.font(10)).pack(anchor="w", padx=20, pady=2)
                    except tk.TclError:
                        pass
                elif kind == "achievements_error":
                    panel, status_label, error = payload
                    try:
                        if panel.winfo_exists(): status_label.configure(text="Could not load achievements. Check profile privacy and API access.")
                    except tk.TclError:
                        pass
                elif kind == "steam_sync":
                    self.toast(f"Steam playtime synced — {payload} games in account")
                    self._update_sidebar_stats()
                    if self.current_page == "Statistics": self.render_statistics()
                elif kind == "steam_sync_error":
                    self.toast("Steam sync failed — check API key, SteamID and privacy")
                    messagebox.showerror("Steam sync failed", str(payload))
                elif kind == "store":
                    self.store_offers = payload or []
                    self.store_loading = False
                    if self.current_page == "Store":
                        self.render_store()
                    self.toast(f"Loaded {len(self.store_offers)} Steam offers")
        except queue.Empty:
            pass

        try:
            self.after(150, self._poll_queue)
        except tk.TclError:
            pass

    # ----- Notifications and shutdown -------------------------------------

    def toast(self, text):
        if hasattr(self, "toast_label"):
            try:
                self.toast_label.destroy()
            except tk.TclError:
                pass

        self.toast_label = ctk.CTkLabel(
            self, text=f"  ✓  {text}  ", fg_color="#202B39",
            text_color=TEXT, corner_radius=11, height=39,
            font=self.font(11, "bold")
        )
        self.toast_label.place(relx=1, rely=1, x=-24, y=-20, anchor="se")

        if self.toast_job:
            try:
                self.after_cancel(self.toast_job)
            except tk.TclError:
                pass
        self.toast_job = self.after(2600, self._hide_toast)

    def _hide_toast(self):
        if hasattr(self, "toast_label"):
            try:
                self.toast_label.destroy()
            except tk.TclError:
                pass
        self.toast_job = None

    def close(self):
        self.save_all()
        try:
            self.executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        self.destroy()


if __name__ == "__main__":
    app = GameHub()
    app.mainloop()
