"""Steam Idler - soma horas na Steam em segundo plano, sem instalar os jogos.

Para cada jogo escolhido, o app abre um processo minúsculo que se anuncia para a
Steam com o AppID daquele jogo (via steam_api64.dll). A Steam entende que o jogo
está aberto e passa a contar o tempo. Nada do jogo é baixado nem executado.

Requisitos: Windows, Python 3.8+ (64 bits), Steam aberta e logada.
Dependências: customtkinter (interface) e, opcionalmente, pystray + pillow (bandeja).
"""
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.request

APP = "SteamIdler"
DATA_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP)
CFG_PATH = os.path.join(DATA_DIR, "config.json")
DLL_NAME = "steam_api64.dll" if struct.calcsize("P") == 8 else "steam_api.dll"
DLL_LOCAL = os.path.join(DATA_DIR, DLL_NAME)
NO_WINDOW = 0x08000000
RETRY_AFTER = 20  # segundos até tentar de novo quando a Steam não responde
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
SKIP_WORDS = ("redistributable", "proton", "steam linux runtime", "steamworks")


# --------------------------------------------------------------------------
# Worker: um processo por jogo
# --------------------------------------------------------------------------
def parent_alive(pid):
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    result = k32.WaitForSingleObject(handle, 0)
    k32.CloseHandle(handle)
    return result == 0x102  # WAIT_TIMEOUT: o app principal ainda vive


def run_worker(appid, parent_pid):
    os.environ["SteamAppId"] = str(appid)
    os.environ["SteamGameId"] = str(appid)
    try:
        lib = ctypes.CDLL(DLL_LOCAL)
        if hasattr(lib, "SteamAPI_InitFlat"):
            lib.SteamAPI_InitFlat.argtypes = [ctypes.c_void_p]
            lib.SteamAPI_InitFlat.restype = ctypes.c_int
            err = ctypes.create_string_buffer(1024)
            ok = lib.SteamAPI_InitFlat(ctypes.addressof(err)) == 0
        else:
            lib.SteamAPI_Init.restype = ctypes.c_bool
            ok = lib.SteamAPI_Init()
    except OSError:
        sys.exit(3)
    if not ok:
        sys.exit(2)
    while parent_alive(parent_pid):
        lib.SteamAPI_RunCallbacks()
        time.sleep(1)
    lib.SteamAPI_Shutdown()


# --------------------------------------------------------------------------
# Steam: caminho, jogos instalados, conta, biblioteca
# --------------------------------------------------------------------------
def steam_path():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return winreg.QueryValueEx(key, "SteamPath")[0].replace("/", "\\")
    except Exception:
        for p in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
            if os.path.isdir(p):
                return p
    return None


def libraries(root):
    libs = [root] if root else []
    if not root:
        return libs
    vdf = os.path.join(root, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, encoding="utf-8", errors="ignore") as f:
            text = f.read()
        for m in re.finditer(r'"path"\s+"([^"]+)"', text):
            p = m.group(1).replace("\\\\", "\\")
            if p.lower() not in [x.lower() for x in libs]:
                libs.append(p)
    except OSError:
        pass
    return libs


def installed_games(root):
    games = {}
    for lib in libraries(root):
        folder = os.path.join(lib, "steamapps")
        try:
            files = os.listdir(folder)
        except OSError:
            continue
        for name in files:
            if not (name.startswith("appmanifest_") and name.endswith(".acf")):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="ignore") as f:
                    text = f.read()
            except OSError:
                continue
            a = re.search(r'"appid"\s+"(\d+)"', text)
            n = re.search(r'"name"\s+"([^"]*)"', text)
            if a and n and not any(w in n.group(1).lower() for w in SKIP_WORDS):
                games[int(a.group(1))] = n.group(1)
    return games


def current_steamid(root):
    """SteamID64 da conta usada por último neste PC (lido do loginusers.vdf)."""
    try:
        with open(os.path.join(root, "config", "loginusers.vdf"), encoding="utf-8", errors="ignore") as f:
            text = f.read()
    except (OSError, TypeError):
        return None
    found = re.findall(r'"(\d{17})"\s*\{([^}]*)\}', text)
    for sid, block in found:
        if re.search(r'"MostRecent"\s+"1"', block):
            return sid
    return found[0][0] if found else None


def fetch_owned(api_key, steamid):
    url = ("https://api.steampowered.com/IPlayerService/GetOwnedGames/v1/"
           f"?key={api_key}&steamid={steamid}&include_appinfo=1"
           "&include_played_free_games=1&format=json")
    with urllib.request.urlopen(url, timeout=20) as r:
        data = json.load(r)
    games = data.get("response", {}).get("games", [])
    return {int(g["appid"]): g.get("name") or f"AppID {g['appid']}" for g in games}


def lookup_name(appid):
    url = f"https://store.steampowered.com/api/appdetails?appids={appid}&filters=basic"
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            data = json.load(r)[str(appid)]
        if data.get("success"):
            return data["data"]["name"]
    except Exception:
        pass
    return f"AppID {appid}"


def ensure_dll(root):
    """Garante uma cópia da steam_api em %APPDATA%, pegando de qualquer jogo instalado."""
    if os.path.isfile(DLL_LOCAL):
        return True
    os.makedirs(DATA_DIR, exist_ok=True)
    for lib in libraries(root):
        base = os.path.join(lib, "steamapps", "common")
        for dirpath, dirs, files in os.walk(base):
            if dirpath[len(base):].count(os.sep) > 3:
                dirs[:] = []
                continue
            if DLL_NAME in files:
                shutil.copy2(os.path.join(dirpath, DLL_NAME), DLL_LOCAL)
                return True
    return False


# --------------------------------------------------------------------------
# Config e iniciar com o Windows
# --------------------------------------------------------------------------
def load_cfg():
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        cfg = {}
    cfg.setdefault("manual", {})
    cfg.setdefault("owned", {})
    cfg.setdefault("wanted", [])
    cfg.setdefault("api_key", "")
    cfg.setdefault("steamid", "")
    cfg.setdefault("theme", "Vermelho e preto")
    cfg.setdefault("accent", "")
    cfg.setdefault("close_to_tray", True)
    cfg.setdefault("start_minimized", True)
    cfg.setdefault("autoresume", True)
    cfg.setdefault("retry", True)
    return cfg


def save_cfg(cfg):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def autostart_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --tray'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.isfile(pyw):
        exe = pyw
    return f'"{exe}" "{os.path.abspath(__file__)}" --tray'


def get_autostart():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP)
        return True
    except Exception:
        return False


def set_autostart(on):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, autostart_cmd())
        else:
            try:
                winreg.DeleteValue(k, APP)
            except FileNotFoundError:
                pass


def fmt(seconds):
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02d}min" if h else f"{m}min {s:02d}s"


# --------------------------------------------------------------------------
# Temas
# --------------------------------------------------------------------------
THEMES = {
    "Vermelho e preto": dict(bg="#0a0a0b", row="#151416", line="#2b1c1f", text="#f2ecec", muted="#8e8588", accent="#e11d2e"),
    "Carmesim": dict(bg="#0f0708", row="#1b0e10", line="#3d1b20", text="#f6e9ea", muted="#9a7f82", accent="#ff3347"),
    "Azul Steam": dict(bg="#171a21", row="#1b2838", line="#2a475e", text="#c7d5e0", muted="#8f98a0", accent="#66c0f4"),
    "Roxo": dict(bg="#0e0b14", row="#17121f", line="#2c2140", text="#ece6f5", muted="#8b819b", accent="#9b5de5"),
}


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def shade(h, f):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v * f))) for v in _rgb(h))


def on_color(h):
    r, g, b = _rgb(h)
    return "#0a0a0b" if (0.299 * r + 0.587 * g + 0.114 * b) > 150 else "#ffffff"


def palette(cfg):
    c = dict(THEMES.get(cfg["theme"], THEMES["Vermelho e preto"]))
    if cfg["accent"]:
        c["accent"] = cfg["accent"]
    c["accent_dk"] = shade(c["accent"], 0.78)
    c["on_accent"] = on_color(c["accent"])
    c["sel"] = shade(c["line"], 1.9)
    c["hover"] = shade(c["line"], 1.6)
    c["danger_bg"] = shade(c["accent"], 0.28)
    c["warn"] = "#e3b341"
    return c


# --------------------------------------------------------------------------
# Interface
# --------------------------------------------------------------------------
LIST_LIMIT = 80  # máximo de jogos desenhados de uma vez (ativos sempre aparecem)


def run_gui(start_hidden):
    import webbrowser
    from tkinter import colorchooser, filedialog, messagebox

    import customtkinter as ctk
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        pystray = None

    def make_icon(accent):
        rgb = _rgb(accent)
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((2, 2, 62, 62), radius=16, fill=(10, 10, 11, 255), outline=rgb + (255,), width=3)
        d.polygon([(25, 18), (25, 46), (47, 32)], fill=rgb + (255,))
        return img

    def short(text, n=46):
        return text if len(text) <= n else text[: n - 1] + "…"

    class App:
        def __init__(self, win):
            self.win = win
            self.cfg = load_cfg()
            self.c = palette(self.cfg)
            self.steam = steam_path()
            self.games = {}
            self.rows = {}
            self.visible = []
            self.running = {}   # appid -> {"proc", "start"}
            self.failed = {}    # appid -> {"msg", "at"}
            self.wanted = set(self.cfg["wanted"]) if self.cfg["autoresume"] else set()
            self.dll_ok = False
            self.tray = None
            self.search_job = None
            self.syncing = False
            self.page_name = "Jogos"
            self.query = ctk.StringVar()
            self.query.trace_add("write", lambda *_: self.on_search())

            win.title("Steam Idler")
            win.geometry("900x680")
            win.minsize(760, 520)
            win.configure(fg_color=self.c["bg"])
            self.f_title = ctk.CTkFont(family="Segoe UI", size=24, weight="bold")
            self.f_name = ctk.CTkFont(family="Segoe UI", size=14, weight="bold")
            self.f_body = ctk.CTkFont(family="Segoe UI", size=13)
            self.f_small = ctk.CTkFont(family="Segoe UI", size=12)
            self.f_btn = ctk.CTkFont(family="Segoe UI", size=13, weight="bold")
            self.build_ui()
            win.protocol("WM_DELETE_WINDOW", self.on_close)

            self.dll_ok = self.prepare_dll(silent=start_hidden)
            self.reload_games()
            for aid in sorted(self.wanted):
                if aid in self.games and self.dll_ok:
                    self.start(aid, keep_wanted=True)
            self.setup_tray()
            if start_hidden and self.cfg["start_minimized"]:
                self.hide()
            self.tick()

        # ---- construção da interface ----
        def build_ui(self):
            c = self.c
            head = ctk.CTkFrame(self.win, fg_color="transparent")
            head.pack(fill="x", padx=26, pady=(24, 12))
            ctk.CTkLabel(head, text="Steam Idler", font=self.f_title, text_color=c["text"]).pack(side="left")
            self.summary = ctk.CTkLabel(head, text="", font=self.f_body, text_color=c["muted"])
            self.summary.pack(side="right")
            self.nav = ctk.CTkSegmentedButton(head, values=["Jogos", "Configurações"], command=self.show_page,
                                              height=34, corner_radius=10, fg_color=c["row"],
                                              selected_color=c["accent"], selected_hover_color=c["accent_dk"],
                                              unselected_color=c["row"], unselected_hover_color=c["hover"],
                                              text_color=c["text"], font=self.f_body)
            self.nav.pack(side="left", padx=26)

            self.body = ctk.CTkFrame(self.win, fg_color="transparent")
            self.body.pack(fill="both", expand=True)
            self.page_games = ctk.CTkFrame(self.body, fg_color="transparent")
            self.page_settings = ctk.CTkFrame(self.body, fg_color="transparent")
            self.build_games_page()
            self.build_settings_page()
            self.nav.set(self.page_name)
            self.show_page(self.page_name)
            self.layout()

        def show_page(self, name):
            self.page_name = name
            self.page_games.pack_forget()
            self.page_settings.pack_forget()
            (self.page_games if name == "Jogos" else self.page_settings).pack(fill="both", expand=True)

        def btn(self, parent, text, command, primary=False, danger=False, **kw):
            c = self.c
            if primary:
                colors = dict(fg_color=c["accent"], hover_color=c["accent_dk"], text_color=c["on_accent"], border_width=0)
            elif danger:
                colors = dict(fg_color="transparent", hover_color=c["danger_bg"], text_color=c["accent"],
                              border_width=1, border_color=c["accent"])
            else:
                colors = dict(fg_color=c["line"], hover_color=c["hover"], text_color=c["text"], border_width=0)
            colors.update(kw)
            return ctk.CTkButton(parent, text=text, command=command, height=38, corner_radius=10,
                                 font=self.f_btn, **colors)

        def switch(self, parent, **kw):
            c = self.c
            return ctk.CTkSwitch(parent, text="", width=48, progress_color=c["accent"], fg_color=c["hover"],
                                 button_color=c["text"], button_hover_color=c["text"], **kw)

        # ---- aba Jogos ----
        def build_games_page(self):
            c, page = self.c, self.page_games
            ctk.CTkLabel(page, text="Ligue o botão de um jogo e a Steam passa a contar as horas, sem instalar nada.",
                         font=self.f_small, text_color=c["muted"], anchor="w").pack(fill="x", padx=26, pady=(0, 14))

            bar = ctk.CTkFrame(page, fg_color="transparent")
            bar.pack(fill="x", padx=26, pady=(0, 12))
            ctk.CTkEntry(bar, textvariable=self.query, placeholder_text="Buscar jogo ou AppID", height=38,
                         corner_radius=10, fg_color=c["row"], border_color=c["line"], border_width=1,
                         text_color=c["text"], placeholder_text_color=c["muted"],
                         font=self.f_body).pack(side="left", fill="x", expand=True)
            self.seg = ctk.CTkSegmentedButton(bar, values=["Todos", "Ativos"], command=lambda _: self.layout(),
                                              height=38, corner_radius=10, fg_color=c["row"],
                                              selected_color=c["sel"], selected_hover_color=c["sel"],
                                              unselected_color=c["row"], unselected_hover_color=c["hover"],
                                              text_color=c["text"], font=self.f_body)
            self.seg.set("Todos")
            self.seg.pack(side="left", padx=(12, 0))
            self.btn(bar, "Importar biblioteca", self.import_library, primary=True).pack(side="left", padx=(12, 0))
            self.btn(bar, "+ AppID", self.add_manual).pack(side="left", padx=(8, 0))

            self.list = ctk.CTkScrollableFrame(page, fg_color="transparent", corner_radius=0,
                                               scrollbar_button_color=c["line"],
                                               scrollbar_button_hover_color=c["accent_dk"])
            self.list.pack(fill="both", expand=True, padx=(22, 14), pady=(0, 8))
            self.empty = ctk.CTkLabel(self.list, font=self.f_body, text_color=c["muted"], justify="center",
                                      text="Nada por aqui ainda.\n\nClique em “Importar biblioteca” para trazer\n"
                                           "os jogos da sua conta, ou em “+ AppID” para adicionar um.")
            self.more = ctk.CTkLabel(self.list, font=self.f_small, text_color=c["muted"])

            foot = ctk.CTkFrame(page, fg_color="transparent")
            foot.pack(fill="x", padx=26, pady=(6, 20))
            hint = ("Fechar a janela mantém tudo rodando na bandeja" if (pystray and self.cfg["close_to_tray"])
                    else "Fechar a janela encerra o app" if not self.cfg["close_to_tray"]
                    else "Instale pystray e pillow para usar a bandeja")
            ctk.CTkLabel(foot, font=self.f_small, text_color=c["muted"], text=hint).pack(side="left")
            self.btn(foot, "Sair do app", self.quit).pack(side="right")
            self.btn(foot, "Parar todos", self.stop_all, danger=True).pack(side="right", padx=(0, 8))

        def make_row(self, aid, name):
            if aid in self.rows:
                return self.rows[aid]
            c = self.c
            f = ctk.CTkFrame(self.list, fg_color=c["row"], corner_radius=12, border_width=0,
                             border_color=c["accent"])
            f.grid_columnconfigure(0, weight=1)
            left = ctk.CTkFrame(f, fg_color="transparent")
            left.grid(row=0, column=0, sticky="w", padx=(18, 8), pady=10)
            ctk.CTkLabel(left, text=short(name), font=self.f_name, text_color=c["text"], anchor="w").pack(anchor="w")
            ctk.CTkLabel(left, text=f"AppID {aid}", font=self.f_small, text_color=c["muted"], anchor="w").pack(anchor="w")
            status = ctk.CTkLabel(f, text="", width=220, anchor="w", font=self.f_small)
            status.grid(row=0, column=1, padx=6)
            tm = ctk.CTkLabel(f, text="", width=84, anchor="e", font=self.f_body, text_color=c["text"])
            tm.grid(row=0, column=2, padx=6)
            sw = self.switch(f, command=lambda a=aid: self.on_switch(a))
            sw.grid(row=0, column=3, padx=(8, 8))
            if str(aid) in self.cfg["manual"]:
                ctk.CTkButton(f, text="✕", width=28, height=28, fg_color="transparent", hover_color=c["danger_bg"],
                              text_color=c["muted"], corner_radius=8,
                              command=lambda a=aid: self.remove_manual(a)).grid(row=0, column=4, padx=(0, 12))
            else:
                ctk.CTkLabel(f, text="", width=40).grid(row=0, column=4)
            self.rows[aid] = {"frame": f, "status": status, "time": tm, "switch": sw, "last": None}
            return self.rows[aid]

        # ---- aba Configurações ----
        def card(self, parent, title, subtitle=None):
            c = self.c
            box = ctk.CTkFrame(parent, fg_color=c["row"], corner_radius=14)
            box.pack(fill="x", pady=7, padx=(0, 8))
            ctk.CTkLabel(box, text=title, font=self.f_name, text_color=c["text"], anchor="w").pack(
                fill="x", padx=20, pady=(16, 0 if subtitle else 6))
            if subtitle:
                ctk.CTkLabel(box, text=subtitle, font=self.f_small, text_color=c["muted"], anchor="w",
                             justify="left").pack(fill="x", padx=20, pady=(0, 6))
            inner = ctk.CTkFrame(box, fg_color="transparent")
            inner.pack(fill="x", padx=20, pady=(0, 14))
            return inner

        def option(self, parent, text, hint, key, extra=None):
            c = self.c
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", pady=6)
            box = ctk.CTkFrame(row, fg_color="transparent")
            box.pack(side="left")
            ctk.CTkLabel(box, text=text, font=self.f_body, text_color=c["text"], anchor="w").pack(anchor="w")
            if hint:
                ctk.CTkLabel(box, text=hint, font=self.f_small, text_color=c["muted"], anchor="w",
                             justify="left").pack(anchor="w")
            sw = self.switch(row)
            value = get_autostart() if key == "autostart" else self.cfg[key]
            sw.select() if value else sw.deselect()
            sw.configure(command=lambda: self.on_option(key, sw))
            sw.pack(side="right")

        def build_settings_page(self):
            c = self.c
            page = ctk.CTkScrollableFrame(self.page_settings, fg_color="transparent", corner_radius=0,
                                          scrollbar_button_color=c["line"], scrollbar_button_hover_color=c["accent_dk"])
            page.pack(fill="both", expand=True, padx=(26, 14), pady=(0, 16))

            look = self.card(page, "Aparência", "Escolha um tema pronto ou uma cor de destaque só sua.")
            themes = ctk.CTkFrame(look, fg_color="transparent")
            themes.pack(fill="x", pady=(2, 8))
            for name, t in THEMES.items():
                current = self.cfg["theme"] == name and not self.cfg["accent"]
                ctk.CTkButton(themes, text=("✓ " if current else "") + name, height=38, corner_radius=10,
                              font=self.f_btn, fg_color=t["accent"], hover_color=shade(t["accent"], 0.8),
                              text_color=on_color(t["accent"]), border_width=2 if current else 0,
                              border_color=c["text"],
                              command=lambda n=name: self.set_theme(n)).pack(side="left", padx=(0, 8))
            custom = ctk.CTkFrame(look, fg_color="transparent")
            custom.pack(fill="x", pady=(4, 0))
            ctk.CTkFrame(custom, width=38, height=38, corner_radius=10, fg_color=c["accent"]).pack(side="left")
            self.btn(custom, "Escolher outra cor…", self.pick_accent).pack(side="left", padx=10)
            if self.cfg["accent"]:
                self.btn(custom, "Voltar à cor do tema", lambda: self.set_theme(self.cfg["theme"])).pack(side="left")

            bg = self.card(page, "Rodar em segundo plano",
                           "O app só precisa ficar aberto (mesmo escondido) para as horas continuarem somando.")
            self.option(bg, "Abrir com o Windows", "Liga sozinho quando você entra no PC.", "autostart")
            self.option(bg, "Começar escondido na bandeja", "Quando abrir com o Windows, não mostra a janela.",
                        "start_minimized")
            self.option(bg, "Fechar a janela mantém rodando",
                        "O X esconde o app na bandeja, em vez de encerrar." if pystray
                        else "Precisa de pystray e pillow instalados.", "close_to_tray")
            self.option(bg, "Retomar os jogos ao abrir", "Volta a farmar os jogos que estavam ligados.", "autoresume")
            self.option(bg, "Tentar de novo se a Steam estiver fechada",
                        "Confere a cada 20 segundos até a Steam abrir.", "retry")

            acc = self.card(page, "Conta da Steam")
            has_key = bool(self.cfg["api_key"])
            ctk.CTkLabel(acc, font=self.f_small, text_color=c["muted"], anchor="w", justify="left",
                         text=("Chave da API: salva neste PC" if has_key else "Chave da API: não configurada (opcional)")
                         + (f"\nSteamID: {self.cfg['steamid']}" if self.cfg["steamid"] else "")).pack(fill="x", pady=(0, 8))
            row = ctk.CTkFrame(acc, fg_color="transparent")
            row.pack(fill="x")
            self.btn(row, "Importar biblioteca", self.import_library).pack(side="left")
            if has_key:
                self.btn(row, "Apagar chave salva", self.forget_key, danger=True).pack(side="left", padx=8)
            self.btn(row, "Abrir pasta de dados", lambda: os.startfile(DATA_DIR) if os.path.isdir(DATA_DIR) else None
                     ).pack(side="left", padx=(0 if has_key else 8, 0))

        # ---- configurações: ações ----
        def set_theme(self, name):
            self.cfg["theme"] = name
            self.cfg["accent"] = ""
            save_cfg(self.cfg)
            self.apply_theme()

        def pick_accent(self):
            _, hexv = colorchooser.askcolor(color=self.c["accent"], title="Cor de destaque", parent=self.win)
            if hexv:
                self.cfg["accent"] = hexv
                save_cfg(self.cfg)
                self.apply_theme()

        def apply_theme(self):
            if self.search_job:
                self.win.after_cancel(self.search_job)
                self.search_job = None
            self.c = palette(self.cfg)
            for w in self.win.winfo_children():
                w.destroy()
            self.rows = {}
            self.win.configure(fg_color=self.c["bg"])
            self.build_ui()
            if self.tray:
                self.tray.icon = make_icon(self.c["accent"])

        def on_option(self, key, sw):
            value = bool(sw.get())
            if key == "autostart":
                try:
                    set_autostart(value)
                except Exception as e:
                    sw.deselect() if value else sw.select()
                    messagebox.showerror("Abrir com o Windows", f"Não consegui alterar: {e}")
                return
            self.cfg[key] = value
            save_cfg(self.cfg)

        def forget_key(self):
            if messagebox.askyesno("Apagar chave", "Apagar a chave da API salva neste PC?\n"
                                                   "Os jogos já importados continuam na lista."):
                self.cfg["api_key"] = ""
                save_cfg(self.cfg)
                self.apply_theme()

        # ---- bandeja ----
        def setup_tray(self):
            if not pystray:
                return
            menu = pystray.Menu(
                pystray.MenuItem("Abrir Steam Idler", lambda: self.win.after(0, self.show), default=True),
                pystray.MenuItem("Parar todos", lambda: self.win.after(0, self.stop_all)),
                pystray.MenuItem("Sair", lambda: self.win.after(0, self.quit)),
            )
            self.tray = pystray.Icon(APP, make_icon(self.c["accent"]), "Steam Idler", menu)
            self.tray.run_detached()

        def show(self):
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()

        def hide(self):
            if self.tray:
                self.win.withdraw()
            else:
                self.win.iconify()

        def on_close(self):
            if self.cfg["close_to_tray"]:
                self.hide()
            else:
                self.quit()

        def quit(self):
            for r in self.running.values():
                r["proc"].terminate()
            if self.tray:
                self.tray.stop()
            self.win.destroy()

        # ---- dados ----
        def prepare_dll(self, silent=False):
            if ensure_dll(self.steam):
                return True
            if silent:
                return False
            messagebox.showinfo(
                "Falta um arquivo",
                f"Não achei o {DLL_NAME} nas pastas dos seus jogos (normal se você não tem nenhum "
                f"instalado).\n\nEle vem dentro de quase todo jogo da Steam. No próximo passo, "
                f"selecione um {DLL_NAME} (de qualquer jogo, em qualquer pasta). Você só faz isso uma vez.")
            path = filedialog.askopenfilename(title=f"Escolha o {DLL_NAME}", filetypes=[(DLL_NAME, DLL_NAME)])
            if path:
                os.makedirs(DATA_DIR, exist_ok=True)
                shutil.copy2(path, DLL_LOCAL)
                return True
            return False

        def reload_games(self):
            games = {int(a): n for a, n in self.cfg["owned"].items()}
            games.update(installed_games(self.steam) if self.steam else {})
            games.update({int(a): n for a, n in self.cfg["manual"].items()})
            self.games = games
            for r in self.rows.values():
                r["frame"].destroy()
            self.rows = {}
            self.layout()

        def on_search(self):
            if self.search_job:
                self.win.after_cancel(self.search_job)
            self.search_job = self.win.after(220, self.layout)

        def layout(self):
            q = self.query.get().strip().lower()
            only_active = self.seg.get() == "Ativos"
            items = [(a, n) for a, n in self.games.items()
                     if (not q or q in n.lower() or q in str(a)) and (not only_active or a in self.wanted)]
            pinned = sorted([g for g in items if g[0] in self.wanted], key=lambda g: g[1].casefold())
            rest = sorted([g for g in items if g[0] not in self.wanted], key=lambda g: g[1].casefold())
            shown = pinned + rest[: max(0, LIST_LIMIT - len(pinned))]

            for r in self.rows.values():
                r["frame"].pack_forget()
            self.empty.pack_forget()
            self.more.pack_forget()
            for aid, name in shown:
                self.make_row(aid, name)["frame"].pack(fill="x", pady=4, padx=(0, 6))
            self.visible = [a for a, _ in shown]
            if not shown:
                self.empty.pack(pady=70)
            elif len(items) > len(shown):
                self.more.configure(text=f"Mostrando {len(shown)} de {len(items)} jogos. Use a busca para achar os outros.")
                self.more.pack(pady=10)
            self.update_rows()

        def update_rows(self):
            c, now = self.c, time.time()
            self.syncing = True
            for aid in self.visible:
                r = self.rows.get(aid)
                if not r:
                    continue
                if aid in self.running:
                    state = ("● Rodando em segundo plano", c["accent"], fmt(now - self.running[aid]["start"]), True)
                elif aid in self.failed:
                    state = ("⚠ " + self.failed[aid]["msg"], c["warn"], "", False)
                else:
                    state = ("○ Parado", c["muted"], "", False)
                if state != r["last"]:
                    r["status"].configure(text=state[0], text_color=state[1])
                    r["time"].configure(text=state[2])
                    r["frame"].configure(border_width=1 if state[3] else 0)
                    r["last"] = state
                if (aid in self.wanted) != bool(r["switch"].get()):
                    r["switch"].select() if aid in self.wanted else r["switch"].deselect()
            self.syncing = False
            total = sum(now - r["start"] for r in self.running.values())
            n = len(self.running)
            txt = f"{n} ativo{'s' if n != 1 else ''}"
            self.summary.configure(text=txt + (f"   ·   {fmt(total)} somados" if n else ""))
            if self.tray:
                self.tray.title = f"Steam Idler - {txt}"

        # ---- biblioteca ----
        def ask(self, title, text):
            value = ctk.CTkInputDialog(title=title, text=text).get_input()
            return value.strip() if value else None

        def import_library(self):
            sid = self.cfg["steamid"] or current_steamid(self.steam)
            if not sid:
                sid = self.ask("SteamID", "Não achei sua conta automaticamente.\nCole seu SteamID64 (17 números):")
                if not sid:
                    return
            key = self.cfg["api_key"]
            if not key:
                if messagebox.askyesno("Chave da API da Steam",
                                       "Para listar os jogos da sua conta (sem instalar nada) preciso de uma "
                                       "chave gratuita da API da Steam.\n\nAbrir a página para gerar a chave agora? "
                                       "(No campo de domínio, pode colocar localhost.)"):
                    webbrowser.open("https://steamcommunity.com/dev/apikey")
                key = self.ask("Chave da API", "Cole sua chave (32 caracteres):")
                if not key:
                    return

            def job():
                try:
                    owned = fetch_owned(key, sid)
                    err = None if owned else ("Nenhum jogo veio. Confira o SteamID e se os detalhes de "
                                              "jogos do perfil estão públicos.")
                except Exception as e:
                    owned, err = {}, f"Não consegui acessar a Steam ({e}). Confira a chave e a internet."
                self.win.after(0, lambda: self.finish_import(key, sid, owned, err))
            threading.Thread(target=job, daemon=True).start()

        def finish_import(self, key, sid, owned, err):
            if err:
                messagebox.showerror("Importar biblioteca", err)
                return
            self.cfg.update(api_key=key, steamid=sid, owned={str(a): n for a, n in owned.items()})
            save_cfg(self.cfg)
            self.reload_games()
            messagebox.showinfo("Importar biblioteca", f"{len(owned)} jogos importados.")

        def add_manual(self):
            raw = self.ask("Adicionar jogo", "AppID do jogo (o número na URL da loja:\nstore.steampowered.com/app/NÚMERO)")
            if not raw or not raw.isdigit():
                return
            aid = int(raw)

            def job():
                name = lookup_name(aid)
                self.win.after(0, lambda: self.finish_add(aid, name))
            threading.Thread(target=job, daemon=True).start()

        def finish_add(self, aid, name):
            self.cfg["manual"][str(aid)] = name
            save_cfg(self.cfg)
            self.reload_games()

        def remove_manual(self, aid):
            self.stop(aid)
            self.cfg["manual"].pop(str(aid), None)
            save_cfg(self.cfg)
            self.reload_games()

        # ---- ações ----
        def save_wanted(self):
            self.cfg["wanted"] = sorted(self.wanted)
            save_cfg(self.cfg)

        def start(self, aid, keep_wanted=False):
            if aid in self.running:
                return
            if not self.dll_ok:
                self.dll_ok = self.prepare_dll()
                if not self.dll_ok:
                    return
            cmd = [sys.executable]
            if not getattr(sys, "frozen", False):
                cmd.append(os.path.abspath(__file__))
            cmd += ["--worker", str(aid), "--parent", str(os.getpid())]
            proc = subprocess.Popen(cmd, creationflags=NO_WINDOW)
            self.running[aid] = {"proc": proc, "start": time.time()}
            self.failed.pop(aid, None)
            if not keep_wanted:
                self.wanted.add(aid)
                self.save_wanted()

        def stop(self, aid):
            r = self.running.pop(aid, None)
            if r:
                r["proc"].terminate()
            self.failed.pop(aid, None)
            self.wanted.discard(aid)
            self.save_wanted()

        def on_switch(self, aid):
            if self.syncing or aid not in self.rows:
                return
            if self.rows[aid]["switch"].get():
                self.start(aid)
            else:
                self.stop(aid)
            self.update_rows()

        def stop_all(self):
            for aid in list(self.wanted | set(self.running)):
                self.stop(aid)
            self.update_rows()

        # ---- ciclo ----
        def tick(self):
            now = time.time()
            for aid, r in list(self.running.items()):
                code = r["proc"].poll()
                if code is None:
                    continue
                del self.running[aid]
                if code == 2 and self.cfg["retry"]:
                    self.failed[aid] = {"msg": "Esperando a Steam (tentando de novo)", "at": now}
                else:
                    msg = {2: "Steam fechada ou jogo fora da conta", 3: "não carregou a steam_api"}.get(
                        code, f"encerrou (código {code})")
                    self.failed[aid] = {"msg": "Falhou: " + msg, "at": now}
                    self.wanted.discard(aid)
                    self.save_wanted()
            if self.cfg["retry"]:
                for aid, f in list(self.failed.items()):
                    if aid in self.wanted and now - f["at"] >= RETRY_AFTER:
                        self.start(aid, keep_wanted=True)
            self.update_rows()
            self.win.after(1000, self.tick)

    ctk.set_appearance_mode("dark")
    root = ctk.CTk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    if "--worker" in sys.argv:
        a = sys.argv
        run_worker(int(a[a.index("--worker") + 1]), int(a[a.index("--parent") + 1]))
    else:
        run_gui("--tray" in sys.argv)
