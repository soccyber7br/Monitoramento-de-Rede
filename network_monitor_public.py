"""
# Baseado em trabalho original de TDM Network - Cedido por (Érico Mattos)
# Modificações por [Renata Scheiner/Leve Saúde Operadora] — 2026
# Licença: MIT
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import subprocess
import threading
import time
import datetime
import csv
import urllib.request
import urllib.error
import ssl
import re
import os
import sys
from collections import defaultdict
import queue

# ─── Constantes ───────────────────────────────────────────────────────────────

VERSION = "2.2.1"

DARK_BG       = "#090e17"
PANEL_BG      = "#0f1623"
PANEL_BG2     = "#141c2e"
BORDER        = "#1e2d45"
TEXT_PRI      = "#d4e0f0"
TEXT_SEC      = "#5a7a9e"
TEXT_DIM      = "#2e4a6e"
ACCENT_BLUE   = "#3a8cff"
ACCENT_GREEN  = "#2dd67a"
ACCENT_RED    = "#ff4a5e"
ACCENT_WARN   = "#f5a623"
ACCENT_CYAN   = "#00d4e8"
ACCENT_PURPLE = "#a78bfa"
HEADER_BG     = "#0a1220"

LAT_GREEN  = 50
LAT_YELLOW = 150
LAT_RED    = 300

FONT_MONO  = ("Consolas", 9)
FONT_LABEL = ("Segoe UI", 9)
FONT_BOLD  = ("Segoe UI Semibold", 10)
FONT_SMALL = ("Segoe UI", 8)
FONT_TINY  = ("Consolas", 8)

AUTOSAVE_INTERVAL_MS = 30 * 60 * 1000
AUTOSAVE_DEFAULT_DIR = os.path.join(os.path.expanduser("~"), "NetworkMonitor_Reports")

# Thresholds padrão de incidente
DEFAULT_THR_LAT_WARN  = 150   # ms → estado INSTÁVEL
DEFAULT_THR_LAT_CRIT  = 300   # ms → estado DEGRADADO
DEFAULT_THR_LOSS_WARN = 5.0   # % → estado INSTÁVEL
DEFAULT_THR_LOSS_CRIT = 20.0  # % → estado DEGRADADO
# Quantos ciclos consecutivos OK para fechar incidente
DEFAULT_RECOVERY_CYCLES = 3

DEFAULT_HOSTS = [
    ("Google DNS",      "8.8.4.4",              "ping", "DNS"),
    ("Cloudflare DNS",  "1.1.1.1",              "ping", "DNS"),
    ("AWS",             "aws.amazon.com",        "ping", "Cloud"),
    ("Google Cloud",    "cloud.google.com",      "ping", "Cloud"),
    ("Azure",           "azure.microsoft.com",   "ping", "Cloud"),
    ("Amazon",          "https://www.amazon.com.br", "http", "HTTP"),
    ("Google",          "https://www.google.com",    "http", "HTTP"),
    ("Microsoft",       "https://www.microsoft.com", "http", "HTTP"),
]

GROUP_COLORS = {
    "DNS":   "#3a8cff",
    "Cloud": "#a78bfa",
    "HTTP":  "#00d4e8",
    "WAN":   "#f5a623",
    "Leve":  "#2dd67a",
}

# Estados de incidente
INC_NONE  = "ok"
INC_WARN  = "instavel"
INC_CRIT  = "degradado"
INC_DOWN  = "indisponivel"


# ─── Lógica de Testes ─────────────────────────────────────────────────────────

def do_ping(host: str, timeout: int = 2) -> dict:
    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(timeout * 1000), host],
            capture_output=True, text=True, timeout=timeout + 2,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        )
        output = result.stdout
        match = re.search(r"[Tt]empo[=<](\d+)ms|time[=<](\d+)ms", output)
        if match:
            return {"success": True, "latency_ms": int(match.group(1) or match.group(2))}
        if any(x in output.lower() for x in ["esgotado","timed out","inacess","unreachable","falha","failed"]):
            return {"success": False, "latency_ms": None, "error": "Timeout"}
        return {"success": False, "latency_ms": None, "error": "Sem resposta"}
    except subprocess.TimeoutExpired:
        return {"success": False, "latency_ms": None, "error": "Timeout"}
    except Exception as e:
        return {"success": False, "latency_ms": None, "error": str(e)}


def do_http(url: str, timeout: int = 5) -> dict:
    t0 = None
    if not url.startswith("http"):
        url = "https://" + url
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        req = urllib.request.Request(url, headers={"User-Agent": "NetworkMonitor/2.2"}, method="HEAD")
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return {"success": True, "latency_ms": int((time.perf_counter()-t0)*1000), "status_code": resp.status}
    except urllib.error.HTTPError as e:
        lat = int((time.perf_counter()-t0)*1000) if t0 else 0
        return {"success": True, "latency_ms": lat, "status_code": e.code}
    except urllib.error.URLError as e:
        return {"success": False, "latency_ms": None, "error": str(e.reason)}
    except Exception as e:
        return {"success": False, "latency_ms": None, "error": str(e)}


# ─── Incidente ────────────────────────────────────────────────────────────────

class Incident:
    """Representa um incidente com ciclo de vida completo."""

    def __init__(self, host_name: str, state: str, ts: datetime.datetime):
        self.host_name   = host_name
        self.opened_at   = ts
        self.closed_at   = None
        self.peak_state  = state          # pior estado registrado
        self.readings: list[dict] = []    # cada ciclo durante o incidente
        self.recovery_count = 0           # ciclos consecutivos OK para fechar

    @property
    def is_open(self):
        return self.closed_at is None

    @property
    def duration_str(self):
        end = self.closed_at or datetime.datetime.now()
        secs = int((end - self.opened_at).total_seconds())
        h, rem = divmod(secs, 3600)
        m, s   = divmod(rem, 60)
        if h:   return f"{h}h {m:02d}m {s:02d}s"
        if m:   return f"{m}m {s:02d}s"
        return f"{s}s"

    def add_reading(self, ts: datetime.datetime, state: str,
                    latency: int | None, loss_pct: float, error: str = ""):
        self.readings.append({
            "ts": ts.strftime("%d/%m/%Y %H:%M:%S"),
            "state": state,
            "latency_ms": latency if latency is not None else "",
            "loss_pct": f"{loss_pct:.1f}",
            "error": error,
        })
        # atualiza pior estado
        order = {INC_WARN: 1, INC_CRIT: 2, INC_DOWN: 3}
        if order.get(state, 0) > order.get(self.peak_state, 0):
            self.peak_state = state

    def close(self, ts: datetime.datetime):
        self.closed_at = ts

    def to_csv_rows(self) -> list[dict]:
        """Gera linhas para CSV: cabeçalho de abertura + leituras + fechamento."""
        rows = []
        rows.append({
            "host": self.host_name,
            "evento": "ABERTURA",
            "ts": self.opened_at.strftime("%d/%m/%Y %H:%M:%S"),
            "estado": self.peak_state.upper(),
            "latencia_ms": "",
            "perda_%": "",
            "erro": "",
            "duracao": "",
        })
        for r in self.readings:
            rows.append({
                "host": self.host_name,
                "evento": "LEITURA",
                "ts": r["ts"],
                "estado": r["state"].upper(),
                "latencia_ms": r["latency_ms"],
                "perda_%": r["loss_pct"],
                "erro": r["error"],
                "duracao": "",
            })
        status = "RESTABELECIDO" if self.closed_at else "EM ABERTO"
        rows.append({
            "host": self.host_name,
            "evento": status,
            "ts": self.closed_at.strftime("%d/%m/%Y %H:%M:%S") if self.closed_at else "",
            "estado": "",
            "latencia_ms": "",
            "perda_%": "",
            "erro": "",
            "duracao": self.duration_str,
        })
        return rows


# ─── HostStats ────────────────────────────────────────────────────────────────

class HostStats:
    HISTORY_MAX = 60

    def __init__(self, name: str, target: str, method: str, group: str = ""):
        self.name   = name
        self.target = target
        self.method = method.upper()
        self.group  = group
        self.sent   = 0
        self.received = 0
        self.latencies: list[int] = []
        self.sparkline: list[int | None] = []
        self.last_result  = None
        self.last_latency = None
        self.last_error   = ""
        self.start_time   = datetime.datetime.now()
        self.history      = []
        # Estado de incidente
        self.incident_state  = INC_NONE      # estado atual
        self.active_incident: Incident | None = None
        self.incidents: list[Incident] = []  # histórico de incidentes fechados
        self._ok_streak = 0                   # ciclos consecutivos OK

    # ── Propriedades ──────────────────────────────────────────────────────────

    @property
    def lost(self): return self.sent - self.received

    @property
    def loss_pct(self):
        return (self.lost / self.sent * 100) if self.sent > 0 else 0.0

    @property
    def avg_ms(self):
        return (sum(self.latencies) / len(self.latencies)) if self.latencies else 0.0

    @property
    def min_ms(self): return min(self.latencies) if self.latencies else 0

    @property
    def max_ms(self): return max(self.latencies) if self.latencies else 0

    @property
    def jitter(self):
        if len(self.latencies) < 2: return 0.0
        diffs = [abs(self.latencies[i]-self.latencies[i-1]) for i in range(1, len(self.latencies))]
        return sum(diffs) / len(diffs)

    @property
    def uptime_str(self):
        if self.sent == 0: return "—"
        return f"{(self.received/self.sent)*100:.1f}%"

    @property
    def all_incidents(self) -> list[Incident]:
        """Fechados + o ativo (se houver)."""
        result = list(self.incidents)
        if self.active_incident:
            result.append(self.active_incident)
        return result

    # ── Atualização ───────────────────────────────────────────────────────────

    def update(self, result: dict,
               thr_lat_warn: int, thr_lat_crit: int,
               thr_loss_warn: float, thr_loss_crit: float,
               recovery_cycles: int) -> str | None:
        """
        Atualiza stats e avalia incidente.
        Retorna mensagem de evento de incidente (abertura/fechamento) ou None.
        """
        self.sent += 1
        ts = datetime.datetime.now()

        if result["success"]:
            self.received += 1
            self.last_result  = True
            self.last_latency = result["latency_ms"]
            self.latencies    = (self.latencies + [result["latency_ms"]])[-200:]
            self.sparkline    = (self.sparkline + [result["latency_ms"]])[-self.HISTORY_MAX:]
            self.last_error   = ""
        else:
            self.last_result  = False
            self.last_latency = None
            self.last_error   = result.get("error", "Falha")
            self.sparkline    = (self.sparkline + [None])[-self.HISTORY_MAX:]

        self.history = (self.history + [{"ts": ts, **result}])[-50:]

        # ── Avaliação de estado ──────────────────────────────────────────────
        # Calcula perda nos últimos 10 ciclos para suavizar flutuações
        recent = self.history[-10:]
        recent_loss = (sum(1 for r in recent if not r["success"]) / len(recent) * 100) if recent else 0.0
        lat = result["latency_ms"] if result["success"] else None

        new_state = INC_NONE
        if not result["success"]:
            new_state = INC_DOWN
        elif lat is not None:
            if lat >= thr_lat_crit or recent_loss >= thr_loss_crit:
                new_state = INC_CRIT
            elif lat >= thr_lat_warn or recent_loss >= thr_loss_warn:
                new_state = INC_WARN

        incident_event = None

        if new_state == INC_NONE:
            # Potencial recuperação
            if self.active_incident:
                self._ok_streak += 1
                if self._ok_streak >= recovery_cycles:
                    self.active_incident.close(ts)
                    self.incidents.append(self.active_incident)
                    dur = self.active_incident.duration_str
                    incident_event = (
                        f"✔ RESTABELECIDO — {self.name} "
                        f"(duração: {dur})",
                        "ok"
                    )
                    self.active_incident = None
                    self.incident_state  = INC_NONE
                    self._ok_streak      = 0
                else:
                    # Ainda aguardando confirmação de recuperação — registra leitura
                    self.active_incident.add_reading(ts, "recovering", lat, recent_loss)
            else:
                self._ok_streak = 0
                self.incident_state = INC_NONE
        else:
            self._ok_streak = 0
            if not self.active_incident:
                # Abre novo incidente
                self.active_incident = Incident(self.name, new_state, ts)
                self.incident_state  = new_state
                label = {"instavel": "~ INSTÁVEL", "degradado": "▲ DEGRADADO", "indisponivel": "✕ INDISP."}
                incident_event = (
                    f"{label.get(new_state,'⚠')} — {self.name} "
                    f"({lat} ms)" if lat else
                    f"{label.get(new_state,'⚠')} — {self.name} (sem resposta)",
                    "fail" if new_state in (INC_CRIT, INC_DOWN) else "warn"
                )
            else:
                self.incident_state = new_state

            # Registra leitura no incidente ativo
            self.active_incident.add_reading(ts, new_state, lat, recent_loss, self.last_error)

        return incident_event

    def reset(self):
        self.sent = 0; self.received = 0
        self.latencies.clear(); self.sparkline.clear(); self.history.clear()
        self.last_result = None; self.last_latency = None; self.last_error = ""
        self.incident_state = INC_NONE
        self.active_incident = None
        self.incidents.clear()
        self._ok_streak = 0


# ─── Sparkline Canvas ─────────────────────────────────────────────────────────

class Sparkline(tk.Canvas):
    W, H = 80, 22

    def __init__(self, parent, **kw):
        super().__init__(parent, width=self.W, height=self.H,
                         bg=DARK_BG, highlightthickness=0, **kw)
        self._data: list = []

    def update_data(self, data: list):
        self._data = list(data)
        self._draw()

    def _draw(self):
        self.delete("all")
        pts = self._data[-self.W:]
        if not pts: return
        valid = [v for v in pts if v is not None]
        if not valid: return
        mx = max(valid) or 1; mn = min(valid); rng = mx - mn or 1
        sw = self.W / max(len(pts), 1)
        for i, v in enumerate(pts):
            x = int(i * sw + sw / 2)
            if v is None:
                self.create_line(x, self.H//2-3, x, self.H//2+3, fill=ACCENT_RED, width=1)
                continue
            y = int(self.H - 2 - ((v - mn) / rng) * (self.H - 4))
            color = ACCENT_GREEN if v <= LAT_GREEN else (ACCENT_WARN if v <= LAT_YELLOW else ("#ff8c42" if v <= LAT_RED else ACCENT_RED))
            if i > 0 and pts[i-1] is not None:
                xp = int((i-1)*sw+sw/2)
                yp = int(self.H-2-((pts[i-1]-mn)/rng)*(self.H-4))
                self.create_line(xp, yp, x, y, fill=color, width=1, smooth=True)
            self.create_oval(x-1, y-1, x+1, y+1, fill=color, outline="")


# ─── App ──────────────────────────────────────────────────────────────────────

class NetworkMonitorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"Network Monitor v{VERSION}")
        self.root.geometry("1200x760")
        self.root.minsize(940, 600)
        self.root.configure(bg=DARK_BG)

        self.hosts:   list[HostStats] = []
        self.running  = False
        self.threads: list[threading.Thread] = []
        self.lock     = threading.Lock()
        self._stop_event = threading.Event()
        self._log_filter = tk.StringVar(value="all")
        self._log_entries: list[tuple] = []
        # Fila thread-safe: workers depositam resultados, UI consome no refresh
        self._result_queue: queue.Queue = queue.Queue()
        # Fila de mensagens de log pendentes (evita chamar after(0) por thread)
        self._pending_log: queue.Queue = queue.Queue()

        # Thresholds de incidente
        self._thr_lat_warn  = tk.IntVar(value=DEFAULT_THR_LAT_WARN)
        self._thr_lat_crit  = tk.IntVar(value=DEFAULT_THR_LAT_CRIT)
        self._thr_loss_warn = tk.DoubleVar(value=DEFAULT_THR_LOSS_WARN)
        self._thr_loss_crit = tk.DoubleVar(value=DEFAULT_THR_LOSS_CRIT)
        self._recovery_cycles = tk.IntVar(value=DEFAULT_RECOVERY_CYCLES)

        # Auto-save
        self._autosave_enabled = tk.BooleanVar(value=True)
        self._autosave_fmt     = tk.StringVar(value="html")
        self._autosave_dir     = tk.StringVar(value=AUTOSAVE_DEFAULT_DIR)
        self._autosave_job     = None
        self._last_autosave    = None

        # Animação header
        self._pulse_r       = 5.0
        self._pulse_growing = True

        self._build_styles()
        self._build_ui()
        self._load_defaults()
        self._start_ui_refresh()
        self._animate_header()

    # ── Estilos ───────────────────────────────────────────────────────────────

    def _build_styles(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=DARK_BG, foreground=TEXT_PRI, font=FONT_LABEL, borderwidth=0)
        s.configure("TFrame",       background=DARK_BG)
        s.configure("Panel.TFrame", background=PANEL_BG)
        s.configure("TLabel",       background=DARK_BG,  foreground=TEXT_PRI)
        s.configure("Panel.TLabel", background=PANEL_BG, foreground=TEXT_PRI)
        s.configure("TEntry",    fieldbackground="#0e1a2e", foreground=TEXT_PRI, insertcolor=TEXT_PRI)
        s.configure("TCombobox", fieldbackground="#0e1a2e", foreground=TEXT_PRI, background=PANEL_BG)
        s.map("TCombobox", fieldbackground=[("readonly", "#0e1a2e")])
        s.configure("TSpinbox", fieldbackground="#0e1a2e", foreground=TEXT_PRI)
        for name, bg, fg in [
            ("Start.TButton",  ACCENT_GREEN, "#060d0a"),
            ("Stop.TButton",   ACCENT_RED,   "#fff"),
            ("Exp.TButton",    ACCENT_BLUE,  "#fff"),
            ("Add.TButton",    PANEL_BG2,    TEXT_PRI),
            ("Del.TButton",    PANEL_BG2,    ACCENT_RED),
            ("Clear.TButton",  PANEL_BG2,    TEXT_SEC),
            ("Inc.TButton",    "#1a1a2e",    ACCENT_PURPLE),
        ]:
            s.configure(name, background=bg, foreground=fg, font=FONT_BOLD, relief="flat", padding=(10,7))
            s.map(name, background=[("active", bg), ("pressed", bg)])
        s.configure("Treeview", background="#0b1525", foreground=TEXT_PRI,
                    fieldbackground="#0b1525", borderwidth=0, font=FONT_MONO, rowheight=30)
        s.configure("Treeview.Heading", background=PANEL_BG, foreground=TEXT_SEC,
                    font=("Segoe UI Semibold", 8), relief="flat", padding=(6,5))
        s.map("Treeview", background=[("selected","#1a3a5c")], foreground=[("selected",TEXT_PRI)])
        s.configure("TScrollbar", background=PANEL_BG, troughcolor=DARK_BG,
                    arrowcolor=TEXT_DIM, borderwidth=0, width=8)

    # ── UI ────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        self._build_header()
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")
        body = ttk.Frame(self.root)
        body.pack(fill="both", expand=True, padx=10, pady=8)
        left = ttk.Frame(body, style="Panel.TFrame", width=248)
        left.pack(side="left", fill="y", padx=(0,8))
        left.pack_propagate(False)
        self._build_config_panel(left)
        right = ttk.Frame(body)
        right.pack(side="left", fill="both", expand=True)
        self._build_results_panel(right)

    # ── Header ────────────────────────────────────────────────────────────────

    def _build_header(self):
        hf = tk.Frame(self.root, bg=HEADER_BG, height=52)
        hf.pack(fill="x"); hf.pack_propagate(False)
        self._hdr_frame = hf

        self._pulse_canvas = tk.Canvas(hf, width=28, height=28, bg=HEADER_BG, highlightthickness=0)
        self._pulse_canvas.pack(side="left", padx=(14,6), pady=12)
        self._pulse_r = 5.0; self._pulse_growing = True

        tf = tk.Frame(hf, bg=HEADER_BG); tf.pack(side="left")
        tk.Label(tf, text="NETWORK MONITOR", bg=HEADER_BG,
                 fg=ACCENT_CYAN, font=("Segoe UI Semibold", 13)).pack(anchor="w")
        tk.Label(tf, text=f"v{VERSION}  ·  TDM Network", bg=HEADER_BG,
                 fg=TEXT_DIM, font=FONT_SMALL).pack(anchor="w")

        gf = tk.Frame(hf, bg=HEADER_BG); gf.pack(side="left", padx=24)
        self._total_var   = tk.StringVar(value="—")
        self._online_var  = tk.StringVar(value="—")
        self._fail_var    = tk.StringVar(value="—")
        self._inc_var     = tk.StringVar(value="—")
        for var, lbl, color in [
            (self._total_var,  "HOSTS",     TEXT_SEC),
            (self._online_var, "ONLINE",    ACCENT_GREEN),
            (self._fail_var,   "INDISP.",    ACCENT_RED),
            (self._inc_var,    "INCIDENTES",ACCENT_WARN),
        ]:
            f = tk.Frame(gf, bg=HEADER_BG); f.pack(side="left", padx=10)
            tk.Label(f, textvariable=var, bg=HEADER_BG,
                     fg=color, font=("Segoe UI Semibold", 16)).pack()
            tk.Label(f, text=lbl, bg=HEADER_BG,
                     fg=TEXT_DIM, font=("Segoe UI", 7)).pack()

        rf = tk.Frame(hf, bg=HEADER_BG); rf.pack(side="right", padx=16)
        self._status_var = tk.StringVar(value="PARADO")
        self._status_lbl = tk.Label(rf, textvariable=self._status_var, bg=HEADER_BG,
                                     fg=ACCENT_RED, font=("Segoe UI Semibold", 10))
        self._status_lbl.pack()
        self._clock_var = tk.StringVar()
        tk.Label(rf, textvariable=self._clock_var, bg=HEADER_BG,
                 fg=TEXT_DIM, font=FONT_TINY).pack()
        self._tick_clock()

    def _animate_header(self):
        c = self._pulse_canvas; c.delete("all")
        cx, cy = 14, 14; r = self._pulse_r
        col = ACCENT_GREEN if self.running else ACCENT_RED
        c.create_oval(cx-r-4, cy-r-4, cx+r+4, cy+r+4, fill="", outline=col, width=1)
        c.create_oval(cx-r, cy-r, cx+r, cy+r, fill=col if self.running else "#1e0d12", outline="")
        if self.running:
            self._pulse_r += 0.4 if self._pulse_growing else -0.4
            if self._pulse_r >= 8: self._pulse_growing = False
            if self._pulse_r <= 4: self._pulse_growing = True
        else:
            self._pulse_r = 5.0
        self.root.after(60, self._animate_header)

    def _tick_clock(self):
        self._clock_var.set(datetime.datetime.now().strftime("%d/%m/%Y  %H:%M:%S"))
        self.root.after(1000, self._tick_clock)

    # ── Painel lateral ────────────────────────────────────────────────────────

    def _build_config_panel(self, parent):
        canvas = tk.Canvas(parent, bg=PANEL_BG, highlightthickness=0)
        vsb = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y"); canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(canvas, bg=PANEL_BG)
        win = canvas.create_window((0,0), window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win, width=e.width))
        # bind apenas no canvas do painel — evita conflito global com bind_all
        def _scroll_panel(e):
            canvas.yview_scroll(int(-1*(e.delta/120)), "units")
        canvas.bind("<MouseWheel>", _scroll_panel)
        inner.bind("<MouseWheel>", _scroll_panel)

        PAD = {"padx": 10, "pady": 3}

        def section(txt, icon=""):
            tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", padx=8, pady=(10,4))
            tk.Label(inner, text=f"{icon}  {txt}" if icon else txt, bg=PANEL_BG,
                     fg=TEXT_SEC, font=("Segoe UI Semibold", 7)).pack(anchor="w", padx=10, pady=(0,3))

        def spinrow(parent, label, var, frm, to, w=8):
            f = tk.Frame(parent, bg=PANEL_BG); f.pack(fill="x", **PAD)
            tk.Label(f, text=label, bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
            ttk.Spinbox(f, from_=frm, to=to, textvariable=var, width=w).pack(fill="x", pady=2)

        tk.Label(inner, text="CONFIGURAÇÃO", bg=PANEL_BG,
                 fg=ACCENT_CYAN, font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=10, pady=(12,0))

        section("INTERVALO & TIMEOUT", "⏱")
        self._interval_var = tk.IntVar(value=3)
        self._timeout_var  = tk.IntVar(value=3)
        spinrow(inner, "Intervalo (s)", self._interval_var, 1, 60)
        spinrow(inner, "Timeout (s)",   self._timeout_var,  1, 30)

        section("THRESHOLDS DE INCIDENTE", "⚠")
        spinrow(inner, "Lat. instável (ms)", self._thr_lat_warn,  1, 5000)
        spinrow(inner, "Lat. degradada (ms)",   self._thr_lat_crit,  1, 5000)

        f = tk.Frame(inner, bg=PANEL_BG); f.pack(fill="x", **PAD)
        tk.Label(f, text="Perda instável (%)", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        ttk.Spinbox(f, from_=0, to=100, increment=0.5,
                    textvariable=self._thr_loss_warn, width=8, format="%.1f").pack(fill="x", pady=2)

        f2 = tk.Frame(inner, bg=PANEL_BG); f2.pack(fill="x", **PAD)
        tk.Label(f2, text="Perda crítica (%)", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        ttk.Spinbox(f2, from_=0, to=100, increment=0.5,
                    textvariable=self._thr_loss_crit, width=8, format="%.1f").pack(fill="x", pady=2)

        spinrow(inner, "Ciclos p/ recuperação", self._recovery_cycles, 1, 20)

        section("ADICIONAR HOST", "＋")
        self._add_name_var   = tk.StringVar(value="Meu Servidor")
        self._add_addr_var   = tk.StringVar(value="8.8.8.8")
        self._add_method_var = tk.StringVar(value="ping")
        self._add_group_var  = tk.StringVar(value="")

        for lbl, var in [("Nome", self._add_name_var), ("Endereço / URL", self._add_addr_var)]:
            f = tk.Frame(inner, bg=PANEL_BG); f.pack(fill="x", **PAD)
            tk.Label(f, text=lbl, bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
            ttk.Entry(f, textvariable=var).pack(fill="x", pady=2)

        fm = tk.Frame(inner, bg=PANEL_BG); fm.pack(fill="x", **PAD)
        tk.Label(fm, text="Método", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        ttk.Combobox(fm, textvariable=self._add_method_var, values=["ping","http"],
                     state="readonly", width=10).pack(fill="x", pady=2)

        fg2 = tk.Frame(inner, bg=PANEL_BG); fg2.pack(fill="x", **PAD)
        tk.Label(fg2, text="Grupo", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        ttk.Entry(fg2, textvariable=self._add_group_var).pack(fill="x", pady=2)

        ttk.Button(inner, text="＋  Adicionar Host",     style="Add.TButton", command=self._add_host).pack(fill="x", padx=10, pady=(6,2))
        ttk.Button(inner, text="✕  Remover Selecionado", style="Del.TButton", command=self._remove_host).pack(fill="x", padx=10, pady=2)

        section("AÇÕES", "▶")
        self._btn_start = ttk.Button(inner, text="▶   Iniciar Monitor", style="Start.TButton", command=self._start)
        self._btn_start.pack(fill="x", padx=10, pady=2)
        self._btn_stop = ttk.Button(inner, text="■   Parar", style="Stop.TButton", command=self._stop, state="disabled")
        self._btn_stop.pack(fill="x", padx=10, pady=2)
        ttk.Button(inner, text="↺   Zerar Estatísticas", style="Clear.TButton", command=self._reset_stats).pack(fill="x", padx=10, pady=2)
        ttk.Button(inner, text="📋  Ver Incidentes",      style="Inc.TButton",   command=self._show_incidents_window).pack(fill="x", padx=10, pady=2)

        section("EXPORTAR", "↓")
        ttk.Button(inner, text="↓   Exportar CSV",  style="Exp.TButton", command=lambda: self._export("csv")).pack(fill="x", padx=10, pady=2)
        ttk.Button(inner, text="↓   Exportar HTML", style="Exp.TButton", command=lambda: self._export("html")).pack(fill="x", padx=10, pady=2)
        ttk.Button(inner, text="⚡  Exportar Abertos CSV", style="Inc.TButton",
                   command=self._export_open_incidents).pack(fill="x", padx=10, pady=(2,4))

        section("AUTO-SAVE  (30 min)", "⏰")
        tk.Checkbutton(inner, text="Ativar auto-save", variable=self._autosave_enabled,
                       bg=PANEL_BG, fg=TEXT_PRI, selectcolor=PANEL_BG,
                       activebackground=PANEL_BG, font=FONT_LABEL,
                       command=self._toggle_autosave).pack(anchor="w", padx=10, pady=(2,4))

        ff = tk.Frame(inner, bg=PANEL_BG); ff.pack(fill="x", padx=10, pady=2)
        tk.Label(ff, text="Formato", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        ttk.Combobox(ff, textvariable=self._autosave_fmt,
                     values=["html","csv","ambos"], state="readonly", width=10).pack(fill="x", pady=2)

        fd = tk.Frame(inner, bg=PANEL_BG); fd.pack(fill="x", padx=10, pady=2)
        tk.Label(fd, text="Pasta destino", bg=PANEL_BG, fg=TEXT_PRI, font=FONT_LABEL).pack(anchor="w")
        dr = tk.Frame(fd, bg=PANEL_BG); dr.pack(fill="x", pady=2)
        ttk.Entry(dr, textvariable=self._autosave_dir).pack(side="left", fill="x", expand=True)
        ttk.Button(dr, text="…", style="Clear.TButton", width=3,
                   command=self._choose_autosave_dir).pack(side="left", padx=(2,0))

        self._autosave_status_var = tk.StringVar(value="—")
        tk.Label(inner, textvariable=self._autosave_status_var, bg=PANEL_BG,
                 fg=TEXT_DIM, font=("Segoe UI", 8), wraplength=216).pack(anchor="w", padx=10, pady=(2,4))
        ttk.Button(inner, text="💾  Salvar Agora", style="Exp.TButton",
                   command=self._autosave_now).pack(fill="x", padx=10, pady=(2,16))

        tk.Label(inner, text=f"Network Monitor v{VERSION}", bg=PANEL_BG,
                 fg=TEXT_DIM, font=("Segoe UI", 8)).pack(pady=(4,10))

    # ── Painel de Resultados ──────────────────────────────────────────────────

    def _build_results_panel(self, parent):
        # Legenda de grupos
        tbl_hdr = tk.Frame(parent, bg=DARK_BG); tbl_hdr.pack(fill="x", pady=(0,2))
        tk.Label(tbl_hdr, text="HOSTS MONITORADOS", bg=DARK_BG,
                 fg=TEXT_SEC, font=("Segoe UI Semibold", 8)).pack(side="left")
        lf = tk.Frame(tbl_hdr, bg=DARK_BG); lf.pack(side="left", padx=14)
        for grp, color in GROUP_COLORS.items():
            dot = tk.Canvas(lf, width=8, height=8, bg=DARK_BG, highlightthickness=0)
            dot.create_oval(0,0,7,7, fill=color, outline=""); dot.pack(side="left", padx=(6,1))
            tk.Label(lf, text=grp, bg=DARK_BG, fg=TEXT_SEC, font=("Segoe UI",8)).pack(side="left", padx=(0,4))

        # Legenda de estados
        legend_f = tk.Frame(parent, bg=PANEL_BG2, highlightbackground=BORDER, highlightthickness=1)
        legend_f.pack(fill="x", pady=(0,5))
        tk.Label(legend_f, text="ESTADOS:", bg=PANEL_BG2,
                 fg=TEXT_DIM, font=("Segoe UI Semibold", 7)).pack(side="left", padx=(10,8))
        states = [
            ("●  ONLINE",        ACCENT_GREEN,  "Respondendo dentro dos thresholds"),
            ("~  INSTÁVEL",      ACCENT_WARN,   "Latência ou perda acima do limite de atenção"),
            ("▲  DEGRADADO",     "#ff8c42",     "Latência ou perda em nível crítico"),
            ("✕  INDISPONÍVEL",  ACCENT_RED,    "Sem resposta — timeout ou falha total"),
            ("○  AGUARDANDO",    TEXT_DIM,      "Primeiro ciclo ainda não concluído"),
        ]
        for symbol, color, tooltip in states:
            cell = tk.Frame(legend_f, bg=PANEL_BG2); cell.pack(side="left", padx=(0,2))
            lbl = tk.Label(cell, text=symbol, bg=PANEL_BG2, fg=color,
                           font=("Segoe UI Semibold", 8), padx=6, pady=3, cursor="question_arrow")
            lbl.pack()
            # Tooltip ao passar o mouse
            def _enter(e, w=lbl, t=tooltip, c=color):
                w.config(bg="#1a2a3e")
                self._tt_lbl.config(text=f" {t} ")
                self._tooltip.wm_geometry(f"+{e.x_root+12}+{e.y_root+16}")
                self._tooltip.wm_deiconify()
            def _leave(e, w=lbl):
                w.config(bg=PANEL_BG2)
                self._tooltip.wm_withdraw()
            lbl.bind("<Enter>", _enter)
            lbl.bind("<Leave>", _leave)

        # Treeview
        tree_outer = tk.Frame(parent, bg=DARK_BG, highlightbackground=BORDER, highlightthickness=1)
        tree_outer.pack(fill="both", expand=True)

        cols = ("grp","status","inc","nome","alvo","método","último",
                "uptime","enviados","perdidos","perda%","min","avg","max","jitter")
        self._tree = ttk.Treeview(tree_outer, columns=cols, show="headings", selectmode="browse")

        headers = {
            "grp":      ("",       18,  "center"),
            "status":   ("",       26,  "center"),
            "inc":      ("INC",    36,  "center"),
            "nome":     ("NOME",  130,  "w"),
            "alvo":     ("ALVO",  158,  "w"),
            "método":   ("MÉT",    40,  "center"),
            "último":   ("ÚLTIMO", 76,  "center"),
            "uptime":   ("UP%",    52,  "center"),
            "enviados": ("ENV",    42,  "center"),
            "perdidos": ("PERD",   42,  "center"),
            "perda%":   ("PERDA%", 58,  "center"),
            "min":      ("MIN ms", 56,  "center"),
            "avg":      ("MÉD ms", 56,  "center"),
            "max":      ("MAX ms", 56,  "center"),
            "jitter":   ("JITTER", 56,  "center"),
        }
        for col, (hdr, w, anc) in headers.items():
            self._tree.heading(col, text=hdr)
            self._tree.column(col, width=w, anchor=anc, minwidth=max(w-10,18))

        vsb = ttk.Scrollbar(tree_outer, orient="vertical", command=self._tree.yview)
        self._tree.configure(yscrollcommand=vsb.set)
        self._tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self._tree.tag_configure("ok",      foreground=ACCENT_GREEN)
        self._tree.tag_configure("fail",    foreground=ACCENT_RED)
        self._tree.tag_configure("warn",    foreground=ACCENT_WARN)
        self._tree.tag_configure("idle",    foreground=TEXT_DIM)
        self._tree.tag_configure("row_alt", background="#0d1828")
        self._tree.tag_configure("inc_warn",foreground=ACCENT_WARN)
        self._tree.tag_configure("inc_crit",foreground=ACCENT_RED)

        # Tooltip
        self._tooltip = tk.Toplevel(self.root)
        self._tooltip.wm_overrideredirect(True); self._tooltip.wm_withdraw()
        self._tt_lbl = tk.Label(self._tooltip, text="", bg="#1a2c44", fg=TEXT_PRI,
                                 font=FONT_TINY, relief="flat", padx=8, pady=4, justify="left")
        self._tt_lbl.pack()
        self._tree.bind("<Motion>", self._on_tree_motion)
        self._tree.bind("<Leave>",  lambda e: self._tooltip.wm_withdraw())
        self._tree.bind("<Double-1>", self._on_tree_dbl)

        # Log
        log_outer = tk.Frame(parent, bg=DARK_BG); log_outer.pack(fill="x", pady=(8,0))
        log_hdr = tk.Frame(log_outer, bg=DARK_BG); log_hdr.pack(fill="x", pady=(0,3))
        tk.Label(log_hdr, text="LOG DE EVENTOS", bg=DARK_BG,
                 fg=TEXT_SEC, font=("Segoe UI Semibold", 8)).pack(side="left")
        flt_f = tk.Frame(log_hdr, bg=DARK_BG); flt_f.pack(side="left", padx=10)
        for val, lbl in [("all","Todos"),("fail","Falhas"),("warn","Incidentes"),("ok","OK"),("info","Info")]:
            tk.Radiobutton(flt_f, text=lbl, variable=self._log_filter, value=val,
                           bg=DARK_BG, fg=TEXT_SEC, selectcolor=DARK_BG, activebackground=DARK_BG,
                           font=("Segoe UI",8), command=self._apply_log_filter,
                           relief="flat", bd=0, cursor="hand2").pack(side="left", padx=3)
        ttk.Button(log_hdr, text="Limpar", style="Clear.TButton", command=self._clear_log).pack(side="right")

        log_frame = tk.Frame(log_outer, bg=PANEL_BG, highlightbackground=BORDER, highlightthickness=1)
        log_frame.pack(fill="x")
        self._log = tk.Text(log_frame, height=7, bg="#080e1a", fg=TEXT_SEC,
                            font=FONT_MONO, state="disabled", wrap="none",
                            insertbackground=TEXT_PRI, borderwidth=0, selectbackground="#1a3a5c")
        sb2 = ttk.Scrollbar(log_frame, orient="vertical", command=self._log.yview)
        self._log.configure(yscrollcommand=sb2.set)
        self._log.pack(side="left", fill="both", expand=True, padx=4, pady=4)
        sb2.pack(side="right", fill="y")
        for tag, color in [("ok",ACCENT_GREEN),("fail",ACCENT_RED),("warn",ACCENT_WARN),
                            ("ts",TEXT_DIM),("info",ACCENT_CYAN),("inc_open","#ff9800"),("inc_close",ACCENT_GREEN)]:
            self._log.tag_config(tag, foreground=color)

    # ── Janela de Incidentes ──────────────────────────────────────────────────

    def _show_incidents_window(self):
        win = tk.Toplevel(self.root)
        win.title("Incidentes — Network Monitor")
        win.geometry("900x520")
        win.configure(bg=DARK_BG)

        tk.Label(win, text="HISTÓRICO DE INCIDENTES", bg=DARK_BG,
                 fg=ACCENT_CYAN, font=("Segoe UI Semibold", 11)).pack(anchor="w", padx=16, pady=(14,6))

        # Coleta todos os incidentes de todos os hosts
        with self.lock:
            all_incidents = []
            for h in self.hosts:
                all_incidents.extend(h.all_incidents)

        all_incidents.sort(key=lambda i: i.opened_at, reverse=True)

        if not all_incidents:
            tk.Label(win, text="Nenhum incidente registrado nesta sessão.",
                     bg=DARK_BG, fg=TEXT_SEC, font=FONT_LABEL).pack(pady=30)
            return

        # ── Barra inferior (botões) — pack ANTES da tree para garantir visibilidade ──
        def _do_export():
            with self.lock:
                live_incidents = []
                for h in self.hosts:
                    live_incidents.extend(h.all_incidents)
            self._export_incidents_csv(live_incidents)

        def _do_export_open():
            with self.lock:
                open_incs = [inc for h in self.hosts for inc in h.all_incidents if inc.is_open]
            if not open_incs:
                messagebox.showinfo("Sem abertos", "Não há incidentes em aberto no momento.")
                return
            self._export_incidents_csv(open_incs)

        btn_f = tk.Frame(win, bg=DARK_BG); btn_f.pack(side="bottom", fill="x", padx=12, pady=(0,10))
        ttk.Button(btn_f, text="↓  Exportar Todos CSV", style="Exp.TButton",
                   command=_do_export).pack(side="left")
        ttk.Button(btn_f, text="⚡  Exportar Em Aberto CSV", style="Inc.TButton",
                   command=_do_export_open).pack(side="left", padx=(6,0))
        count_var = tk.StringVar()
        def _update_count():
            with self.lock:
                live = []
                for h in self.hosts: live.extend(h.all_incidents)
            count_var.set(f"{len(live)} incidente(s)  |  {sum(1 for i in live if i.is_open)} em aberto")
            if win.winfo_exists(): win.after(1000, _update_count)
        _update_count()
        tk.Label(btn_f, textvariable=count_var,
                 bg=DARK_BG, fg=TEXT_SEC, font=FONT_SMALL).pack(side="left", padx=12)

        # ── Treeview ──
        frame = tk.Frame(win, bg=DARK_BG); frame.pack(fill="both", expand=True, padx=12, pady=(0,4))

        cols = ("host","abertura","fechamento","duração","estado_pico","leituras","status")
        tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
        for col, hdr, w in [
            ("host","HOST",130), ("abertura","ABERTURA",130), ("fechamento","FECHAMENTO",130),
            ("duração","DURAÇÃO",80), ("estado_pico","PICO",80),
            ("leituras","LEITURAS",70), ("status","STATUS",90),
        ]:
            tree.heading(col, text=hdr); tree.column(col, width=w, anchor="center" if col!="host" else "w")

        tree.tag_configure("open",   foreground=ACCENT_WARN)
        tree.tag_configure("closed", foreground=ACCENT_GREEN)
        tree.tag_configure("crit",   foreground=ACCENT_RED)

        for inc in all_incidents:
            tag = "open" if inc.is_open else ("crit" if inc.peak_state in (INC_CRIT,INC_DOWN) else "closed")
            status = "⚡ EM ABERTO" if inc.is_open else "✔ RESTABELECIDO"
            tree.insert("", "end", tags=(tag,), values=(
                inc.host_name,
                inc.opened_at.strftime("%d/%m %H:%M:%S"),
                inc.closed_at.strftime("%d/%m %H:%M:%S") if inc.closed_at else "—",
                inc.duration_str,
                inc.peak_state.upper(),
                len(inc.readings),
                status,
            ))

        vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True); vsb.pack(side="right", fill="y")

    def _export_incidents_csv(self, incidents: list):
        now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV","*.csv"),("Todos","*.*")],
            initialfile=f"incidentes_{now}.csv"
        )
        if not path: return
        fieldnames = ["host","evento","ts","estado","latencia_ms","perda_%","erro","duracao"]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for inc in sorted(incidents, key=lambda i: i.opened_at):
                for row in inc.to_csv_rows():
                    writer.writerow(row)
        self._log_msg(f"Incidentes exportados: {os.path.basename(path)}", "info")
        messagebox.showinfo("Exportado", f"Arquivo salvo em:\n{path}")

    def _export_open_incidents(self):
        """Exporta apenas os incidentes atualmente em aberto (atalho rápido do painel lateral)."""
        with self.lock:
            open_incs = [inc for h in self.hosts for inc in h.all_incidents if inc.is_open]
        if not open_incs:
            messagebox.showinfo("Sem incidentes abertos", "Não há incidentes em aberto no momento.")
            return
        self._export_incidents_csv(open_incs)

    # ── Tooltip & double-click ────────────────────────────────────────────────

    def _on_tree_motion(self, event):
        iid = self._tree.identify_row(event.y)
        if not iid: self._tooltip.wm_withdraw(); return
        try: idx = self._tree.index(iid)
        except: return
        with self.lock:
            if idx >= len(self.hosts): return
            h = self.hosts[idx]
        inc_info = ""
        if h.active_incident:
            inc_info = f"\n ⚡ Incidente aberto há {h.active_incident.duration_str}  ({len(h.active_incident.readings)} leituras)"
        lines = [
            f" {h.name}  [{h.method}]",
            f" Alvo:  {h.target}",
            f" Uptime: {h.uptime_str}   Env:{h.sent}  Rec:{h.received}  Perd:{h.lost}",
            f" Min:{h.min_ms}ms  Méd:{h.avg_ms:.0f}ms  Max:{h.max_ms}ms  Jitter:{h.jitter:.1f}ms",
            f" Incidentes: {len(h.all_incidents)}  (↑ dê duplo-clique para detalhes){inc_info}",
        ]
        if h.last_error: lines.append(f" Último erro: {h.last_error}")
        self._tt_lbl.config(text="\n".join(lines))
        self._tooltip.wm_geometry(f"+{event.x_root+14}+{event.y_root+14}")
        self._tooltip.wm_deiconify()

    def _on_tree_dbl(self, event):
        iid = self._tree.identify_row(event.y)
        if not iid: return
        try: idx = self._tree.index(iid)
        except: return
        with self.lock:
            if idx >= len(self.hosts): return
            h = self.hosts[idx]
            incs = h.all_incidents
        if not incs:
            messagebox.showinfo(h.name, "Nenhum incidente registrado para este host.")
            return
        self._show_host_incident_detail(h.name, incs)

    def _show_host_incident_detail(self, name: str, incidents: list):
        win = tk.Toplevel(self.root)
        win.title(f"Incidentes — {name}")
        win.geometry("820x520")
        win.configure(bg=DARK_BG)
        tk.Label(win, text=f"INCIDENTES — {name}", bg=DARK_BG,
                 fg=ACCENT_CYAN, font=("Segoe UI Semibold", 11)).pack(anchor="w", padx=16, pady=(14,6))

        nb = ttk.Notebook(win); nb.pack(fill="both", expand=True, padx=10, pady=(0,4))

        inc_list = sorted(incidents, key=lambda i: i.opened_at, reverse=True)

        for inc in inc_list:
            tab = tk.Frame(nb, bg=DARK_BG)
            status = "⚡ ABERTO" if inc.is_open else "✔ FECHADO"
            label = f"{inc.opened_at.strftime('%d/%m %H:%M')} [{status}]"
            nb.add(tab, text=label)

            # Botão exportar este incidente — pack ANTES da tree
            def _make_export(i):
                def _do():
                    self._export_incidents_csv([i])
                return _do

            btn_row = tk.Frame(tab, bg=DARK_BG); btn_row.pack(fill="x", padx=8, pady=(6,2))
            info = (
                f"  Abertura: {inc.opened_at.strftime('%d/%m/%Y %H:%M:%S')}   "
                f"Fechamento: {inc.closed_at.strftime('%d/%m/%Y %H:%M:%S') if inc.closed_at else 'Em aberto'}   "
                f"Duração: {inc.duration_str}   "
                f"Pico: {inc.peak_state.upper()}   "
                f"Leituras: {len(inc.readings)}"
            )
            tk.Label(btn_row, text=info, bg=DARK_BG, fg=TEXT_SEC,
                     font=("Segoe UI", 8)).pack(side="left")
            ttk.Button(btn_row, text="↓ Exportar este CSV", style="Exp.TButton",
                       command=_make_export(inc)).pack(side="right", padx=(8,0))

            cols2 = ("ts","estado","latencia","perda","erro")
            t2 = ttk.Treeview(tab, columns=cols2, show="headings", selectmode="none")
            for col, hdr, w in [("ts","HORÁRIO",140),("estado","ESTADO",90),
                                  ("latencia","LATÊNCIA ms",100),("perda","PERDA %",80),("erro","ERRO",220)]:
                t2.heading(col, text=hdr); t2.column(col, width=w, anchor="center" if col!="erro" else "w")
            t2.tag_configure("warn", foreground=ACCENT_WARN)
            t2.tag_configure("crit", foreground=ACCENT_RED)
            t2.tag_configure("down", foreground=ACCENT_RED)
            t2.tag_configure("rec",  foreground=ACCENT_CYAN)

            for r in inc.readings:
                st = r["state"]
                tag2 = "crit" if st == INC_CRIT else ("down" if st == INC_DOWN else ("rec" if st == "recovering" else "warn"))
                t2.insert("", "end", tags=(tag2,), values=(
                    r["ts"], st.upper(), r["latency_ms"], r["loss_pct"], r["error"]
                ))

            sb3 = ttk.Scrollbar(tab, orient="vertical", command=t2.yview)
            t2.configure(yscrollcommand=sb3.set)
            t2.pack(side="left", fill="both", expand=True, padx=(8,0), pady=(0,8))
            sb3.pack(side="right", fill="y", pady=(0,8), padx=(0,8))

    # ── Hosts ─────────────────────────────────────────────────────────────────

    def _load_defaults(self):
        for name, addr, method, group in DEFAULT_HOSTS:
            self.hosts.append(HostStats(name, addr, method, group))
        self._refresh_tree()

    def _add_host(self):
        name = self._add_name_var.get().strip(); addr = self._add_addr_var.get().strip()
        method = self._add_method_var.get().strip(); group = self._add_group_var.get().strip()
        if not name or not addr:
            messagebox.showwarning("Atenção", "Preencha o nome e o endereço.")
            return
        with self.lock:
            self.hosts.append(HostStats(name, addr, method, group))
        self._log_msg(f"Host adicionado: {name} ({addr}) [{method.upper()}]", "info")
        self._refresh_tree()

    def _remove_host(self):
        sel = self._tree.selection()
        if not sel: return
        idx = self._tree.index(sel[0])
        with self.lock:
            if 0 <= idx < len(self.hosts):
                removed = self.hosts.pop(idx)
                self._log_msg(f"Host removido: {removed.name}", "warn")
        self._refresh_tree()

    def _reset_stats(self):
        with self.lock:
            for h in self.hosts: h.reset()
        self._log_msg("Estatísticas e incidentes zerados.", "info")
        self._refresh_tree()

    # ── Monitor ───────────────────────────────────────────────────────────────

    def _start(self):
        if self.running or not self.hosts:
            if not self.hosts: messagebox.showinfo("Aviso", "Adicione pelo menos um host.")
            return
        self.running = True; self._stop_event.clear()
        self._btn_start.configure(state="disabled"); self._btn_stop.configure(state="normal")
        self._status_var.set("MONITORANDO"); self._status_lbl.configure(fg=ACCENT_GREEN)
        self._log_msg("Monitor iniciado.", "info")
        for h in self.hosts:
            t = threading.Thread(target=self._worker, args=(h,), daemon=True)
            t.start(); self.threads.append(t)
        self._schedule_autosave()

    def _stop(self):
        self.running = False; self._stop_event.set()
        self._btn_start.configure(state="normal"); self._btn_stop.configure(state="disabled")
        self._status_var.set("PARADO"); self._status_lbl.configure(fg=ACCENT_RED)
        self._log_msg("Monitor parado.", "info"); self.threads.clear()
        # Esvazia filas de resultados pendentes
        while not self._result_queue.empty():
            try: self._result_queue.get_nowait()
            except queue.Empty: break
        if self._autosave_job: self.root.after_cancel(self._autosave_job); self._autosave_job = None
        self._autosave_status_var.set("—")

    def _worker(self, host: HostStats):
        while self.running and not self._stop_event.is_set():
            interval = self._interval_var.get()
            timeout  = self._timeout_var.get()
            try:
                result = do_ping(host.target, timeout) if host.method == "PING" \
                         else do_http(host.target, timeout)
            except Exception as e:
                result = {"success": False, "latency_ms": None, "error": str(e)}

            # Deposita resultado na fila — a UI processa no próximo tick
            self._result_queue.put((host, result))
            self._stop_event.wait(interval)

    # ── Refresh UI ────────────────────────────────────────────────────────────

    def _start_ui_refresh(self):
        self._drain_result_queue()
        self._drain_log_queue()
        self._refresh_tree()
        self._update_header_stats()
        self.root.after(1000, self._start_ui_refresh)

    def _drain_result_queue(self):
        """Processa todos os resultados pendentes das threads — roda na main thread."""
        processed = 0
        while processed < 50:   # limite por tick para não bloquear a UI
            try:
                host, result = self._result_queue.get_nowait()
            except queue.Empty:
                break
            with self.lock:
                incident_event = host.update(
                    result,
                    self._thr_lat_warn.get(),
                    self._thr_lat_crit.get(),
                    self._thr_loss_warn.get(),
                    self._thr_loss_crit.get(),
                    self._recovery_cycles.get(),
                )
            if incident_event:
                msg, tag = incident_event
                self._pending_log.put((msg, tag))
            if not result["success"] and not host.active_incident and host.sent == 1:
                self._pending_log.put((f"[{host.name}] FALHA — {result.get('error','?')}", "fail"))
            elif result["success"] and host.sent == 1:
                self._pending_log.put((f"[{host.name}] OK — {result['latency_ms']} ms", "ok"))
            processed += 1

    def _drain_log_queue(self):
        """Insere mensagens de log pendentes no widget Text — roda na main thread."""
        count = 0
        self._log.configure(state="normal")
        while count < 20:
            try:
                msg, tag = self._pending_log.get_nowait()
            except queue.Empty:
                break
            ts_full  = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
            ts_short = datetime.datetime.now().strftime("%H:%M:%S")
            self._log_entries.append((ts_full, msg, tag))

            f = self._log_filter.get()
            if f == "all" or tag == f:
                self._log.insert("end", f"[{ts_short}] ", "ts")
                self._log.insert("end", msg + "\n", tag or "")
                self._log.see("end")
            count += 1
        # Limita tamanho do widget (operação barata — só quando necessário)
        try:
            lines = int(self._log.index("end-1c").split(".")[0])
            if lines > 700:
                self._log.delete("1.0", "100.0")
        except Exception:
            pass
        self._log.configure(state="disabled")

    def _update_header_stats(self):
        with self.lock:
            total    = len(self.hosts)
            online   = sum(1 for h in self.hosts if h.last_result is True and h.incident_state == INC_NONE)
            failing  = sum(1 for h in self.hosts if h.last_result is False)
            inc_open = sum(1 for h in self.hosts if h.active_incident is not None)
        self._total_var.set(str(total))
        self._online_var.set(str(online))
        self._fail_var.set(str(failing))
        self._inc_var.set(str(inc_open))

    def _refresh_tree(self):
        with self.lock:
            hosts_copy = list(self.hosts)

        INC_BADGE = {INC_WARN:"~", INC_CRIT:"▲", INC_DOWN:"✕", INC_NONE:""}
        existing = self._tree.get_children()

        for i, h in enumerate(hosts_copy):
            if h.last_result is None:
                status, tag = "○", "idle"
            elif h.last_result:
                if h.incident_state in (INC_CRIT, INC_DOWN): status, tag = "●", "fail"
                elif h.incident_state == INC_WARN:            status, tag = "◑", "warn"
                else:                                          status, tag = "●", "ok"
            else:
                status, tag = "✕", "fail"

            lat_str = (f"{h.last_latency} ms" if h.last_latency is not None
                       else (h.last_error[:14] if h.last_result is False else "—"))
            inc_badge = INC_BADGE.get(h.incident_state, "")
            if h.active_incident:
                inc_badge = f"{INC_BADGE.get(h.incident_state,'⚠')} {h.active_incident.duration_str}"

            row_tags = [tag]
            if h.incident_state == INC_WARN:             row_tags.append("inc_warn")
            if h.incident_state in (INC_CRIT, INC_DOWN): row_tags.append("inc_crit")
            if i % 2 == 0:                               row_tags.append("row_alt")

            values = (
                "▌" if h.group else "",
                status, inc_badge,
                h.name, h.target, h.method,
                lat_str, h.uptime_str, str(h.sent), str(h.lost),
                f"{h.loss_pct:.1f}%",
                str(h.min_ms)     if h.latencies        else "—",
                f"{h.avg_ms:.0f}" if h.latencies        else "—",
                str(h.max_ms)     if h.latencies        else "—",
                f"{h.jitter:.1f}" if len(h.latencies)>=2 else "—",
            )

            if i < len(existing):
                # Atualiza linha existente — muito mais rápido que delete+insert
                self._tree.item(existing[i], values=values, tags=tuple(row_tags))
            else:
                self._tree.insert("", "end", tags=tuple(row_tags), values=values)

        # Remove linhas extras se hosts foram removidos
        for iid in existing[len(hosts_copy):]:
            self._tree.delete(iid)

    # ── Log ───────────────────────────────────────────────────────────────────

    def _log_msg(self, msg: str, tag: str = ""):
        """Pode ser chamado de qualquer thread — deposita na fila, UI processa no tick."""
        self._pending_log.put((msg, tag or ""))

    def _apply_log_filter(self):
        self._log.configure(state="normal"); self._log.delete("1.0","end")
        f = self._log_filter.get()
        for ts_full, msg, tag in self._log_entries[-300:]:
            if f == "all" or tag == f:
                ts_short = ts_full[-8:] if len(ts_full) > 8 else ts_full
                self._log.insert("end", f"[{ts_short}] ", "ts")
                self._log.insert("end", msg + "\n", tag)
        self._log.see("end"); self._log.configure(state="disabled")

    def _clear_log(self):
        self._log_entries.clear()
        self._log.configure(state="normal"); self._log.delete("1.0","end"); self._log.configure(state="disabled")

    # ── Auto-Save ─────────────────────────────────────────────────────────────

    def _choose_autosave_dir(self):
        d = filedialog.askdirectory(initialdir=self._autosave_dir.get(), title="Pasta para auto-save")
        if d: self._autosave_dir.set(d)

    def _toggle_autosave(self):
        if self._autosave_enabled.get() and self.running: self._schedule_autosave()
        elif self._autosave_job:
            self.root.after_cancel(self._autosave_job); self._autosave_job = None
            self._autosave_status_var.set("Auto-save desativado")

    def _schedule_autosave(self):
        if self._autosave_job: self.root.after_cancel(self._autosave_job)
        if not self._autosave_enabled.get(): return
        nxt = datetime.datetime.now() + datetime.timedelta(milliseconds=AUTOSAVE_INTERVAL_MS)
        self._autosave_status_var.set(f"Próximo: {nxt.strftime('%H:%M:%S')}")
        self._autosave_job = self.root.after(AUTOSAVE_INTERVAL_MS, self._autosave_fire)

    def _autosave_fire(self):
        self._autosave_now(silent=True); self._schedule_autosave()

    def _autosave_now(self, silent: bool = False):
        folder = self._autosave_dir.get().strip() or AUTOSAVE_DEFAULT_DIR
        try: os.makedirs(folder, exist_ok=True)
        except Exception as e:
            self._log_msg(f"Auto-save: erro ao criar pasta — {e}", "fail"); return
        now_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        fmt = self._autosave_fmt.get()
        with self.lock: hosts_copy = list(self.hosts)
        log_copy = list(self._log_entries)
        saved = []
        try:
            if fmt in ("csv","ambos"):
                p = os.path.join(folder, f"autosave_{now_str}.csv")
                self._export_csv(p, hosts_copy, log_copy); saved.append(p)
            if fmt in ("html","ambos"):
                p = os.path.join(folder, f"autosave_{now_str}.html")
                self._export_html(p, hosts_copy, log_copy); saved.append(p)
        except Exception as e:
            self._log_msg(f"Auto-save: erro — {e}", "fail"); return
        self._last_autosave = datetime.datetime.now()
        names = ", ".join(os.path.basename(s) for s in saved)
        self._log_msg(f"Auto-save: {names}", "info")
        self._autosave_status_var.set(f"Último: {self._last_autosave.strftime('%H:%M:%S')}")
        if not silent: messagebox.showinfo("Auto-save", f"Salvo em:\n{chr(10).join(saved)}")

    # ── Exportação Manual ─────────────────────────────────────────────────────

    def _export(self, fmt: str):
        now = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        ext = "csv" if fmt == "csv" else "html"
        path = filedialog.asksaveasfilename(
            defaultextension=f".{ext}",
            filetypes=[(ext.upper(), f"*.{ext}"), ("Todos","*.*")],
            initialfile=f"network_report_{now}.{ext}"
        )
        if not path: return
        with self.lock: hosts_copy = list(self.hosts)
        log_copy = list(self._log_entries)
        if fmt == "csv": self._export_csv(path, hosts_copy, log_copy)
        else:            self._export_html(path, hosts_copy, log_copy)
        self._log_msg(f"Relatório exportado: {os.path.basename(path)}", "info")
        messagebox.showinfo("Exportado", f"Arquivo salvo em:\n{path}")

    # ── CSV ───────────────────────────────────────────────────────────────────

    def _export_csv(self, path: str, hosts: list, log_entries: list = None):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            # Seção 1: Estatísticas
            f.write("# ESTATÍSTICAS DE HOSTS\n")
            stats_fields = ["grupo","nome","alvo","método","enviados","recebidos",
                            "perdidos","perda_%","uptime","min_ms","avg_ms","max_ms","jitter_ms","início"]
            w1 = csv.DictWriter(f, fieldnames=stats_fields); w1.writeheader()
            for h in hosts:
                w1.writerow({
                    "grupo": h.group, "nome": h.name, "alvo": h.target, "método": h.method,
                    "enviados": h.sent, "recebidos": h.received, "perdidos": h.lost,
                    "perda_%": f"{h.loss_pct:.2f}", "uptime": h.uptime_str,
                    "min_ms": h.min_ms if h.latencies else "",
                    "avg_ms": f"{h.avg_ms:.1f}" if h.latencies else "",
                    "max_ms": h.max_ms if h.latencies else "",
                    "jitter_ms": f"{h.jitter:.1f}" if len(h.latencies)>=2 else "",
                    "início": h.start_time.strftime("%d/%m/%Y %H:%M:%S"),
                })

            # Seção 2: Incidentes
            all_incs = []
            for h in hosts: all_incs.extend(h.all_incidents)
            if all_incs:
                f.write("\n# INCIDENTES\n")
                inc_fields = ["host","evento","ts","estado","latencia_ms","perda_%","erro","duracao"]
                w2 = csv.DictWriter(f, fieldnames=inc_fields); w2.writeheader()
                for inc in sorted(all_incs, key=lambda i: i.opened_at):
                    for row in inc.to_csv_rows(): w2.writerow(row)

            # Seção 3: Log de eventos
            if log_entries:
                f.write("\n# LOG DE EVENTOS\n")
                w3 = csv.DictWriter(f, fieldnames=["horário","tipo","mensagem"]); w3.writeheader()
                for ts, msg, tag in log_entries:
                    w3.writerow({"horário": ts, "tipo": tag.upper() if tag else "INFO", "mensagem": msg})

    # ── HTML ──────────────────────────────────────────────────────────────────

    def _export_html(self, path: str, hosts: list, log_entries: list = None):
        now = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")

        # ── Tabela de hosts ──
        host_rows = ""
        for i, h in enumerate(hosts):
            lp = h.loss_pct
            lp_color  = ACCENT_GREEN if lp == 0 else (ACCENT_WARN if lp < 10 else ACCENT_RED)
            grp_color = GROUP_COLORS.get(h.group, "#5a7a9e")
            bar_w = max(0, min(100, int(lp)))
            min_s = str(h.min_ms)      if h.latencies else "—"
            avg_s = f"{h.avg_ms:.0f}"  if h.latencies else "—"
            max_s = str(h.max_ms)      if h.latencies else "—"
            jit_s = f"{h.jitter:.1f}"  if len(h.latencies)>=2 else "—"
            bg    = "background:#0f1928" if i%2==0 else ""
            inc_badge = ""
            if h.active_incident:
                inc_badge = f'<span style="background:#2e1a00;color:{ACCENT_WARN};padding:1px 6px;border-radius:3px;font-size:10px">⚡ {h.active_incident.duration_str}</span>'
            host_rows += f"""<tr style="{bg}">
  <td style="color:{grp_color};font-weight:700">{h.group or "—"}</td>
  <td>{h.name} {inc_badge}</td>
  <td style="color:#5a9acc">{h.target}</td>
  <td style="text-align:center">{h.method}</td>
  <td style="text-align:center">{h.sent}</td><td style="text-align:center">{h.received}</td><td style="text-align:center">{h.lost}</td>
  <td style="text-align:center">
    <span style="color:{lp_color};font-weight:700">{lp:.1f}%</span>
    <div style="height:3px;background:#1a2a3e;border-radius:2px;margin-top:3px">
      <div style="width:{bar_w}%;height:3px;background:{lp_color};border-radius:2px"></div>
    </div>
  </td>
  <td style="text-align:center">{h.uptime_str}</td>
  <td style="text-align:center">{min_s}</td><td style="text-align:center">{avg_s}</td>
  <td style="text-align:center">{max_s}</td><td style="text-align:center">{jit_s}</td>
  <td style="text-align:center">{len(h.all_incidents)}</td>
</tr>\n"""

        # ── Tabela de incidentes ──
        all_incs = []
        for h in hosts: all_incs.extend(h.all_incidents)
        all_incs.sort(key=lambda i: i.opened_at, reverse=True)

        inc_rows = ""
        state_colors = {INC_WARN:"#f5a623", INC_CRIT:"#ff4a5e", INC_DOWN:"#ff4a5e", INC_NONE:"#2dd67a"}
        for j, inc in enumerate(all_incs):
            bg2 = "background:#0f1928" if j%2==0 else ""
            col = state_colors.get(inc.peak_state, TEXT_SEC)
            status_html = ('<span style="color:#f5a623">⚡ EM ABERTO</span>' if inc.is_open
                           else '<span style="color:#2dd67a">✔ RESTABELECIDO</span>')
            inc_rows += f"""<tr style="{bg2}">
  <td>{inc.host_name}</td>
  <td>{inc.opened_at.strftime('%d/%m/%Y %H:%M:%S')}</td>
  <td>{inc.closed_at.strftime('%d/%m/%Y %H:%M:%S') if inc.closed_at else '—'}</td>
  <td style="text-align:center">{inc.duration_str}</td>
  <td style="text-align:center;color:{col};font-weight:700">{inc.peak_state.upper()}</td>
  <td style="text-align:center">{len(inc.readings)}</td>
  <td>{status_html}</td>
</tr>\n"""

            # Sub-leituras do incidente (detalhes expansíveis via details/summary)
            detail_rows = ""
            for r in inc.readings:
                rc = state_colors.get(r["state"], TEXT_SEC)
                safe_err = r["error"].replace("&","&amp;").replace("<","&lt;")
                detail_rows += f'<tr><td style="color:#3a5a7e">{r["ts"]}</td><td style="color:{rc}">{r["state"].upper()}</td><td style="text-align:center">{r["latency_ms"]}</td><td style="text-align:center">{r["loss_pct"]}%</td><td style="color:#5a7a9e">{safe_err}</td></tr>\n'

            if detail_rows:
                inc_rows += f"""<tr style="background:#080e1a"><td colspan="7" style="padding:0 0 8px 32px">
  <details><summary style="color:#3a5a7e;font-size:11px;cursor:pointer;padding:4px 0">
    {len(inc.readings)} leituras durante o incidente</summary>
  <table style="font-size:11px;width:700px;margin-top:4px">
    <thead><tr><th>HORÁRIO</th><th>ESTADO</th><th>LATÊNCIA ms</th><th>PERDA %</th><th>ERRO</th></tr></thead>
    <tbody>{detail_rows}</tbody>
  </table></details>
</td></tr>\n"""

        # ── Tabela de log ──
        log_rows = ""
        if log_entries:
            tag_colors = {"ok": ACCENT_GREEN, "fail": ACCENT_RED, "warn": ACCENT_WARN, "info": ACCENT_CYAN}
            for j, (ts, msg, tag) in enumerate(log_entries):
                color = tag_colors.get(tag, TEXT_SEC)
                badge_bg = {"ok":"#0d2e1a","fail":"#2e0d10","warn":"#2e2200","info":"#0d1f2e"}.get(tag,"#0f1928")
                tipo = tag.upper() if tag else "INFO"
                bg3  = "background:#0f1928" if j%2==0 else ""
                safe_msg = msg.replace("&","&amp;").replace("<","&lt;")
                log_rows += f'<tr style="{bg3}"><td style="color:#3a5a7e;white-space:nowrap">{ts}</td><td><span style="background:{badge_bg};color:{color};padding:1px 8px;border-radius:3px;font-size:10px">{tipo}</span></td><td>{safe_msg}</td></tr>\n'

        inc_section = f"""
  <h2 class="section-title">INCIDENTES
    <span class="section-badge">{len(all_incs)} total · {sum(1 for i in all_incs if i.is_open)} em aberto</span>
  </h2>
  <table>
    <thead><tr><th>HOST</th><th>ABERTURA</th><th>FECHAMENTO</th><th>DURAÇÃO</th><th>PICO</th><th>LEITURAS</th><th>STATUS</th></tr></thead>
    <tbody>{inc_rows if inc_rows else '<tr><td colspan="7" style="text-align:center;color:#2e4a6e;padding:20px">Nenhum incidente registrado</td></tr>'}</tbody>
  </table>"""

        log_section = f"""
  <h2 class="section-title">LOG DE EVENTOS
    <span class="section-badge">{len(log_entries) if log_entries else 0} entradas</span>
  </h2>
  <table>
    <thead><tr><th style="width:160px">HORÁRIO</th><th style="width:80px">TIPO</th><th>MENSAGEM</th></tr></thead>
    <tbody>{log_rows if log_rows else '<tr><td colspan="3" style="text-align:center;color:#2e4a6e;padding:20px">Log vazio</td></tr>'}</tbody>
  </table>""" if log_entries else ""

        html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <title>Network Monitor — Relatório</title>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;600&family=Inter:wght@400;600;700&display=swap');
    *{{margin:0;padding:0;box-sizing:border-box}}
    body{{background:#080e1a;color:#d4e0f0;font-family:'Inter',sans-serif;padding:40px;line-height:1.5}}
    .header{{border-left:3px solid #00d4e8;padding-left:16px;margin-bottom:32px}}
    h1{{color:#00d4e8;font-size:22px;letter-spacing:.05em}}
    .sub{{color:#3a5a7e;font-size:13px;margin-top:4px;font-family:'JetBrains Mono',monospace}}
    .stats{{display:flex;gap:16px;margin-bottom:32px;flex-wrap:wrap}}
    .stat{{background:#0f1928;border:1px solid #1a2d45;border-radius:6px;padding:12px 20px;text-align:center;min-width:90px}}
    .stat-n{{font-size:26px;font-weight:700;color:#3a8cff}}
    .stat-l{{font-size:10px;color:#3a5a7e;margin-top:2px;letter-spacing:.1em}}
    .section-title{{color:#00d4e8;font-size:15px;margin:36px 0 12px;border-left:3px solid #00d4e8;padding-left:12px;display:flex;align-items:center;gap:10px}}
    .section-badge{{font-size:11px;color:#3a5a7e;font-weight:400}}
    table{{width:100%;border-collapse:collapse;font-size:12px;font-family:'JetBrains Mono',monospace}}
    th{{background:#0a1525;color:#3a5a7e;padding:9px 12px;text-align:left;border-bottom:2px solid #1a2d45;font-size:10px;letter-spacing:.1em}}
    td{{padding:9px 12px;border-bottom:1px solid #0f1928;vertical-align:middle}}
    tr:hover td{{background:#111e33}}
    details summary{{outline:none}}
    .footer{{margin-top:36px;color:#2e4a6e;font-size:11px;font-family:'JetBrains Mono',monospace;border-top:1px solid #1a2d45;padding-top:16px}}
  </style>
</head>
<body>
  <div class="header">
    <h1>⬡ NETWORK MONITOR</h1>
    <p class="sub">Relatório gerado em {now} &nbsp;·&nbsp; v{VERSION} &nbsp;·&nbsp; TDM Network</p>
  </div>
  <div class="stats">
    <div class="stat"><div class="stat-n">{len(hosts)}</div><div class="stat-l">HOSTS</div></div>
    <div class="stat"><div class="stat-n" style="color:#2dd67a">{sum(1 for h in hosts if h.loss_pct==0 and h.sent>0)}</div><div class="stat-l">OK</div></div>
    <div class="stat"><div class="stat-n" style="color:#ff4a5e">{sum(1 for h in hosts if h.last_result is False)}</div><div class="stat-l">INDISP.</div></div>
    <div class="stat"><div class="stat-n" style="color:#f5a623">{sum(1 for h in hosts if h.incident_state==INC_WARN)}</div><div class="stat-l">INSTÁVEL</div></div>
    <div class="stat"><div class="stat-n" style="color:#ff4a5e">{len(all_incs)}</div><div class="stat-l">INCIDENTES</div></div>
    <div class="stat"><div class="stat-n" style="color:#5a7a9e">{len(log_entries) if log_entries else 0}</div><div class="stat-l">EVENTOS LOG</div></div>
  </div>
  <h2 class="section-title">ESTATÍSTICAS DE HOSTS</h2>
  <table>
    <thead><tr>
      <th>GRUPO</th><th>NOME</th><th>ALVO</th><th>MÉT</th>
      <th>ENV</th><th>REC</th><th>PERD</th><th>PERDA%</th><th>UPTIME</th>
      <th>MIN ms</th><th>MÉD ms</th><th>MAX ms</th><th>JITTER ms</th><th>INC</th>
    </tr></thead>
    <tbody>{host_rows}</tbody>
  </table>
  {inc_section}
  {log_section}
  <p class="footer">Network Monitor v{VERSION} — TDM Network — Ferramenta de diagnóstico de rede</p>
</body>
</html>"""
        with open(path, "w", encoding="utf-8") as f:
            f.write(html)


# ─── Entrypoint ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    root = tk.Tk()
    try: root.iconbitmap(default="")
    except: pass
    app = NetworkMonitorApp(root)
    root.mainloop()