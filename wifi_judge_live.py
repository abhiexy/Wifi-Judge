"""
WIFI//JUDGE - real-time router placement analyzer
-------------------------------------------------
Live Wi-Fi telemetry with an instant before/after verdict.

  B  Lock baseline   - uses the last 5 seconds of live data, instantly
  S  Speed test      - optional download test (adds speed to the verdict)
  R  Reset

After the baseline is locked, the verdict updates live (twice a second) while you
move the router. Green = better than baseline, red = worse.

Install once:   pip install pyside6 pyqtgraph
Run:            python wifi_judge_live.py
Works on Windows and Linux.
"""

import platform
import re
import statistics
import subprocess
import sys
import time
import urllib.request
from collections import deque

import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QPainter, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMainWindow,
    QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

# ---------------- settings ----------------
SAMPLE_INTERVAL = 0.5        # seconds between measurements
WINDOW = 10                  # samples in the live window (10 x 0.5 s = 5 s)
GRAPH_SECONDS = 120
INTERNET_HOST = "8.8.8.8"
SPEED_URL = "https://speed.cloudflare.com/__down?bytes=25000000"   # 25 MB

IS_WINDOWS = platform.system() == "Windows"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0

# ---------------- theme ----------------
BG, PANEL, BORDER = "#0a0e14", "#0f161f", "#1e2a38"
TEXT, DIM = "#c9d1d9", "#5f6b7a"
CYAN, GREEN, AMBER, RED, PURPLE = "#00e5ff", "#00ff9c", "#ffb000", "#ff3b5c", "#c678dd"
MONO = '"JetBrains Mono", "Cascadia Code", "Consolas", "DejaVu Sans Mono", monospace'

STYLE = f"""
QWidget {{ background:{BG}; color:{TEXT}; font-family:{MONO}; font-size:12px; }}
QFrame#panel {{ background:{PANEL}; border:1px solid {BORDER}; border-radius:8px; }}
QLabel {{ background:transparent; }}
QPushButton {{ background:{PANEL}; color:{CYAN}; border:1px solid {CYAN}; border-radius:6px;
              padding:9px 16px; font-weight:bold; letter-spacing:1px; }}
QPushButton:hover {{ background:#0d2a33; }}
QPushButton:pressed {{ background:{CYAN}; color:{BG}; }}
QPushButton:disabled {{ color:{DIM}; border-color:{BORDER}; }}
QTableWidget {{ background:{PANEL}; border:none; gridline-color:{BORDER}; }}
QHeaderView::section {{ background:{BG}; color:{DIM}; border:none; border-bottom:1px solid {BORDER};
                       padding:6px; font-weight:bold; }}
QPlainTextEdit {{ background:#05080c; color:{GREEN}; border:1px solid {BORDER}; border-radius:8px;
                 padding:6px; font-size:12px; }}
QScrollBar:vertical {{ background:{BG}; width:8px; }}
QScrollBar::handle:vertical {{ background:{BORDER}; border-radius:4px; }}
"""


# ================= measurement =================

def run(cmd, timeout=5):
    try:
        # stdin=DEVNULL is needed when running as a windowed .exe (no console attached)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW).stdout
    except Exception:
        return ""


def get_router_ip():
    if IS_WINDOWS:
        out = run(["powershell", "-NoProfile", "-Command",
                   "(Get-NetRoute -DestinationPrefix 0.0.0.0/0 | Sort-Object RouteMetric | "
                   "Select-Object -First 1).NextHop"], timeout=10)
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
    else:
        m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", run(["ip", "route"]))
    return m.group(1) if m else None


def get_wifi_info():
    """Returns (signal %, SSID)."""
    if IS_WINDOWS:
        out = run(["netsh", "wlan", "show", "interfaces"])
        sig = re.search(r"Signal\s*:\s*(\d+)%", out)
        ssid = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE)
    else:
        out = run(["nmcli", "-t", "-f", "ACTIVE,SIGNAL,SSID", "dev", "wifi"])
        m = re.search(r"^yes:(\d+):(.*)$", out, re.MULTILINE)
        sig, ssid = (m, m) if m else (None, None)
        if m:
            return float(m.group(1)), m.group(2).strip()
    return (float(sig.group(1)) if sig else None), (ssid.group(1).strip() if ssid else None)


def ping_once(host):
    if IS_WINDOWS:
        out = run(["ping", "-n", "1", "-w", "800", host], timeout=3)
        m = re.search(r"time[=<](\d+(?:\.\d+)?)\s*ms", out)
    else:
        out = run(["ping", "-c", "1", "-W", "1", host], timeout=3)
        m = re.search(r"time=(\d+(?:\.\d+)?)\s*ms", out)
    return float(m.group(1)) if m else None


def summarize(values):
    if not values:
        return None, None, None
    got = [v for v in values if v is not None]
    loss = round(100 * (len(values) - len(got)) / len(values), 1)
    if not got:
        return None, None, loss
    jitter = statistics.mean(abs(a - b) for a, b in zip(got, got[1:])) if len(got) > 1 else 0.0
    # median, so one random spike doesn't flip the live verdict
    return round(statistics.median(got), 1), round(jitter, 1), loss


def window_summary(samples, speed):
    signals = [s["signal"] for s in samples if s["signal"] is not None]
    rd, rj, rl = summarize([s["router"] for s in samples if s["router_ip"]])
    idl, ij, il = summarize([s["internet"] for s in samples])
    return {
        "signal_pct": round(statistics.mean(signals), 1) if signals else None,
        "router_delay_ms": rd, "router_jitter_ms": rj, "router_loss_pct": rl,
        "internet_delay_ms": idl, "internet_jitter_ms": ij, "internet_loss_pct": il,
        "speed_mbps": speed,
    }


# ================= threads =================

class Sampler(QThread):
    sample = Signal(dict)

    def __init__(self):
        super().__init__()
        self._running = True
        self.router_ip = None

    def run(self):
        last_lookup = 0.0
        while self._running:
            start = time.time()
            if not self.router_ip and start - last_lookup > 10:
                self.router_ip = get_router_ip()
                last_lookup = start
            signal, ssid = get_wifi_info()
            self.sample.emit({
                "t": start, "signal": signal, "ssid": ssid, "router_ip": self.router_ip,
                "router": ping_once(self.router_ip) if self.router_ip else None,
                "internet": ping_once(INTERNET_HOST),
            })
            while self._running and time.time() - start < SAMPLE_INTERVAL:
                time.sleep(0.02)

    def stop(self):
        self._running = False
        self.wait(4000)


class SpeedTester(QThread):
    done = Signal(object)  # float Mbps or str error

    def run(self):
        try:
            req = urllib.request.Request(SPEED_URL, headers={"User-Agent": "Mozilla/5.0"})
            start, total = time.time(), 0
            with urllib.request.urlopen(req, timeout=60) as resp:
                while chunk := resp.read(65536):
                    total += len(chunk)
            self.done.emit(round(total * 8 / ((time.time() - start) * 1_000_000), 1))
        except Exception as e:
            self.done.emit(f"{type(e).__name__}: {e}")


# ================= judge =================

# key: (label, higher_is_better, weight, smallest change that counts, compare_in_points)
RULES = {
    "signal_pct":         ("SIGNAL %",          True,  2, 5,    True),
    "router_delay_ms":    ("ROUTER PING ms",    False, 2, 0.20, False),
    "router_jitter_ms":   ("ROUTER JITTER ms",  False, 1, 0.30, False),
    "router_loss_pct":    ("ROUTER LOSS %",     False, 2, 5,    True),
    "internet_delay_ms":  ("NET PING ms",       False, 1, 0.20, False),
    "internet_jitter_ms": ("NET JITTER ms",     False, 1, 0.30, False),
    "internet_loss_pct":  ("NET LOSS %",        False, 2, 5,    True),
    "speed_mbps":         ("DOWNLOAD Mbps",     True,  3, 0.10, False),
}
MAX_SCORE = sum(r[2] for r in RULES.values())


def judge(before, after):
    rows, score = [], 0
    for key, (label, higher_better, weight, threshold, in_points) in RULES.items():
        b, a = before.get(key), after.get(key)
        if b is None or a is None:
            rows.append((key, b, a, None, "--"))
            continue
        diff = a - b
        meaningful = abs(diff) >= threshold if in_points else abs(diff) / max(abs(b), 1.0) >= threshold
        if not meaningful:
            rows.append((key, b, a, diff, "same"))
            continue
        improved = (diff > 0) == higher_better
        score += weight if improved else -weight
        rows.append((key, b, a, diff, "better" if improved else "worse"))
    return rows, score


# ================= widgets =================

def panel():
    f = QFrame()
    f.setObjectName("panel")
    return f


class Card(QFrame):
    def __init__(self, title, unit, good, ok, higher_better):
        super().__init__()
        self.setObjectName("panel")
        self.unit, self.good, self.ok, self.higher_better = unit, good, ok, higher_better
        self.title = QLabel(title)
        self.title.setStyleSheet(f"color:{DIM}; font-size:11px; font-weight:bold; letter-spacing:2px;")
        self.value = QLabel("--")
        self.value.setStyleSheet("font-size:30px; font-weight:bold;")
        self.delta = QLabel("Δ vs baseline: --")
        self.delta.setStyleSheet(f"color:{DIM}; font-size:11px;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.addWidget(self.title)
        lay.addWidget(self.value)
        lay.addWidget(self.delta)
        self.set(None)

    def color_for(self, v):
        if v is None:
            return DIM
        if self.higher_better:
            return GREEN if v >= self.good else AMBER if v >= self.ok else RED
        return GREEN if v <= self.good else AMBER if v <= self.ok else RED

    def set(self, v):
        c = self.color_for(v)
        text = "--" if v is None else (f"{v:.0f}" if v >= 10 else f"{v:.1f}")
        self.value.setText(f"{text}<span style='font-size:14px; color:{DIM};'> {self.unit}</span>")
        self.value.setStyleSheet(f"font-size:30px; font-weight:bold; color:{c};")
        self.setStyleSheet(f"QFrame#panel {{ background:{PANEL}; border:1px solid {BORDER};"
                           f" border-left:3px solid {c}; border-radius:8px; }}")

    def set_delta(self, diff, verdict):
        if diff is None:
            self.delta.setText("Δ vs baseline: --")
            self.delta.setStyleSheet(f"color:{DIM}; font-size:11px;")
            return
        arrow = "▲" if diff > 0 else "▼" if diff < 0 else "■"
        color = {"better": GREEN, "worse": RED}.get(verdict, DIM)
        self.delta.setText(f"{arrow} {diff:+.1f} {self.unit}  {verdict.upper()}")
        self.delta.setStyleSheet(f"color:{color}; font-size:11px; font-weight:bold;")


class ScoreBar(QWidget):
    """Horizontal bar from WORSE (left) to BETTER (right), centred on zero."""

    def __init__(self):
        super().__init__()
        self.score, self.color = 0, DIM
        self.setMinimumHeight(26)

    def set(self, score, color):
        self.score, self.color = score, color
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(BORDER))
        p.drawRoundedRect(QRectF(0, h / 2 - 5, w, 10), 5, 5)
        mid = w / 2
        x = mid + (self.score / MAX_SCORE) * (w / 2)
        p.setBrush(QColor(self.color))
        p.drawRoundedRect(QRectF(min(mid, x), h / 2 - 5, abs(x - mid), 10), 5, 5)
        p.setBrush(QColor(TEXT))
        p.drawRect(QRectF(mid - 1, 2, 2, h - 4))
        p.end()


class LiveGraph(pg.PlotWidget):
    def __init__(self, title, unit, color):
        super().__init__(background=PANEL)
        self.setTitle(f"<span style='color:{DIM}; font-size:10pt; letter-spacing:2px;'>{title}</span>")
        for ax in ("left", "bottom"):
            self.getAxis(ax).setPen(pg.mkPen(BORDER))
            self.getAxis(ax).setTextPen(pg.mkPen(DIM))
        self.setLabel("left", unit, color=DIM)
        self.showGrid(x=True, y=True, alpha=0.12)
        self.setXRange(-GRAPH_SECONDS, 0, padding=0)
        self.setMouseEnabled(x=False, y=False)
        self.hideButtons()
        glow = QColor(color)
        glow.setAlpha(55)
        self.curve = self.plot(pen=pg.mkPen(color, width=2), shadowPen=pg.mkPen(glow, width=7),
                               connect="finite")
        self.base = pg.InfiniteLine(angle=0, pen=pg.mkPen(PURPLE, width=1.5, style=Qt.DashLine),
                                    label="BASELINE", labelOpts={"position": 0.06, "color": PURPLE})
        self.addItem(self.base)
        self.base.hide()

    def update_data(self, history, now):
        self.curve.setData([t - now for t, _ in history],
                           [float("nan") if v is None else v for _, v in history], connect="finite")

    def set_base(self, v):
        if v is None:
            self.base.hide()
        else:
            self.base.setPos(v)
            self.base.show()


# ================= main window =================

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("WIFI//JUDGE - real-time router placement analyzer")
        self.resize(1440, 900)

        n = int(GRAPH_SECONDS / SAMPLE_INTERVAL)
        self.hist = {k: deque(maxlen=n) for k in ("signal", "router", "internet")}
        self.window = deque(maxlen=WINDOW)
        self.baseline = None
        self.last_speed = None
        self.last_verdict = None
        self.last_spike_log = 0.0
        self.router_seen = None
        self.speed_thread = None
        self.blink = False

        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(14, 12, 14, 12)
        main.setSpacing(10)

        # --- header ---
        head = QHBoxLayout()
        logo = QLabel(f"<span style='color:{CYAN}; font-size:22px; font-weight:bold;'>WIFI</span>"
                      f"<span style='color:{PURPLE}; font-size:22px; font-weight:bold;'>//</span>"
                      f"<span style='color:{GREEN}; font-size:22px; font-weight:bold;'>JUDGE</span>"
                      f"<span style='color:{DIM}; font-size:12px;'>  real-time router placement analyzer</span>")
        self.info = QLabel("")
        self.info.setStyleSheet(f"color:{DIM};")
        self.live = QLabel("● LIVE")
        self.live.setStyleSheet(f"color:{RED}; font-weight:bold;")
        head.addWidget(logo)
        head.addStretch()
        head.addWidget(self.info)
        head.addSpacing(16)
        head.addWidget(self.live)
        main.addLayout(head)

        # --- cards ---
        cards = QHBoxLayout()
        self.cards = {
            "signal_pct":        Card("SIGNAL", "%", 70, 40, True),
            "router_delay_ms":   Card("ROUTER PING", "ms", 10, 30, False),
            "internet_delay_ms": Card("INTERNET PING", "ms", 50, 100, False),
            "router_jitter_ms":  Card("JITTER", "ms", 5, 20, False),
            "router_loss_pct":   Card("PACKET LOSS", "%", 0, 5, False),
            "speed_mbps":        Card("DOWNLOAD", "Mbps", 50, 10, True),
        }
        for c in self.cards.values():
            cards.addWidget(c)
        main.addLayout(cards)

        # --- middle: graphs | verdict ---
        mid = QHBoxLayout()
        graphs = QVBoxLayout()
        self.g_signal = LiveGraph("WI-FI SIGNAL", "%", CYAN)
        self.g_router = LiveGraph("PING → ROUTER", "ms", GREEN)
        self.g_internet = LiveGraph("PING → INTERNET", "ms", AMBER)
        self.g_signal.setYRange(0, 100)
        for g in (self.g_signal, self.g_router, self.g_internet):
            graphs.addWidget(g)
        mid.addLayout(graphs, 3)

        right = panel()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(16, 14, 16, 14)
        t = QLabel("LIVE VERDICT")
        t.setStyleSheet(f"color:{DIM}; font-weight:bold; letter-spacing:3px;")
        self.verdict = QLabel()
        self.verdict.setAlignment(Qt.AlignCenter)
        self.verdict.setMinimumHeight(110)
        self.verdict_sub = QLabel()
        self.verdict_sub.setAlignment(Qt.AlignCenter)
        self.verdict_sub.setStyleSheet(f"color:{DIM};")
        self.scorebar = ScoreBar()
        scale = QHBoxLayout()
        for txt, col in (("WORSE", RED), ("", DIM), ("BETTER", GREEN)):
            lab = QLabel(txt)
            lab.setStyleSheet(f"color:{col}; font-size:10px; font-weight:bold;")
            scale.addWidget(lab)
            if txt == "WORSE":
                scale.addStretch()
        self.table = QTableWidget(len(RULES), 4)
        self.table.setHorizontalHeaderLabels(["METRIC", "BASE", "NOW", "Δ"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.NoSelection)
        self.table.setFocusPolicy(Qt.NoFocus)
        self.table.setShowGrid(False)
        for i, (label, *_r) in enumerate(RULES.values()):
            it = QTableWidgetItem(label)
            it.setForeground(QColor(DIM))
            self.table.setItem(i, 0, it)
        btns = QHBoxLayout()
        self.btn_lock = QPushButton("[B] LOCK BASELINE")
        self.btn_speed = QPushButton("[S] SPEED TEST")
        self.btn_reset = QPushButton("[R] RESET")
        self.btn_lock.clicked.connect(self.lock_baseline)
        self.btn_speed.clicked.connect(self.start_speed)
        self.btn_reset.clicked.connect(self.reset)
        for b in (self.btn_lock, self.btn_speed, self.btn_reset):
            btns.addWidget(b)
        rl.addWidget(t)
        rl.addWidget(self.verdict)
        rl.addWidget(self.verdict_sub)
        rl.addWidget(self.scorebar)
        rl.addLayout(scale)
        rl.addSpacing(6)
        rl.addWidget(self.table, 1)
        rl.addLayout(btns)
        mid.addWidget(right, 2)
        main.addLayout(mid, 1)

        # --- event log ---
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setFixedHeight(130)
        main.addWidget(self.log)

        for key, fn in (("B", self.lock_baseline), ("S", self.start_speed), ("R", self.reset)):
            QShortcut(QKeySequence(key), self, activated=fn)

        self.show_verdict(None, 0)
        self.log_event("WIFI//JUDGE online. Sampling every 0.5 s.", CYAN)
        self.log_event("Stand where you use Wi-Fi and press [B] to lock a baseline.", TEXT)

        self.sampler = Sampler()
        self.sampler.sample.connect(self.on_sample)
        self.sampler.start()

    # ---------- log ----------

    def log_event(self, msg, color=GREEN):
        ts = time.strftime("%H:%M:%S")
        self.log.appendHtml(f"<span style='color:{DIM};'>[{ts}]</span> "
                            f"<span style='color:{color};'>{msg}</span>")

    # ---------- live ----------

    def on_sample(self, s):
        now = s["t"]
        self.window.append(s)
        self.hist["signal"].append((now, s["signal"]))
        self.hist["internet"].append((now, s["internet"]))
        if s["router_ip"]:
            self.hist["router"].append((now, s["router"]))
        self.g_signal.update_data(self.hist["signal"], now)
        self.g_router.update_data(self.hist["router"], now)
        self.g_internet.update_data(self.hist["internet"], now)

        # header
        self.blink = not self.blink
        self.live.setStyleSheet(f"color:{RED if self.blink else '#5a1020'}; font-weight:bold;")
        self.info.setText(f"SSID {s['ssid'] or '?'}   GW {s['router_ip'] or '?'}   "
                          f"HOST {INTERNET_HOST}   RATE {1 / SAMPLE_INTERVAL:.0f} Hz")
        if s["router_ip"] != self.router_seen:
            self.router_seen = s["router_ip"]
            if s["router_ip"]:
                self.log_event(f"Router detected at {s['router_ip']}", CYAN)
            else:
                self.log_event("Router not found - are you connected to Wi-Fi?", RED)

        cur = window_summary(list(self.window), self.last_speed)
        self.cards["signal_pct"].set(s["signal"])
        self.cards["router_delay_ms"].set(s["router"])
        self.cards["internet_delay_ms"].set(s["internet"])
        self.cards["router_jitter_ms"].set(cur["router_jitter_ms"])
        self.cards["router_loss_pct"].set(cur["router_loss_pct"])
        self.cards["speed_mbps"].set(self.last_speed)

        if self.baseline:
            rows, score = judge(self.baseline, cur)
            self.fill_table(rows)
            for key, _b, _a, diff, verdict in rows:
                if key in self.cards:
                    self.cards[key].set_delta(diff, verdict)
            self.show_verdict(self.baseline, score)
        else:
            self.fill_table([(k, None, cur.get(k), None, "--") for k in RULES])

        self.detect_events(s)

    def detect_events(self, s):
        now = s["t"]
        if s["router_ip"] and s["router"] is None and now - self.last_spike_log > 2:
            self.log_event("Packet lost on the router link", RED)
            self.last_spike_log = now
        elif s["router"] is not None:
            base = (self.baseline or {}).get("router_delay_ms") or 5
            if s["router"] > max(40, base * 4) and now - self.last_spike_log > 2:
                self.log_event(f"Latency spike: router ping {s['router']:.0f} ms", AMBER)
                self.last_spike_log = now

    # ---------- actions ----------

    def lock_baseline(self):
        if len(self.window) < 4:
            self.log_event("Need a couple more seconds of data before locking a baseline.", AMBER)
            return
        self.baseline = window_summary(list(self.window), self.last_speed)
        self.last_speed = None
        b = self.baseline
        self.g_signal.set_base(b["signal_pct"])
        self.g_router.set_base(b["router_delay_ms"])
        self.g_internet.set_base(b["internet_delay_ms"])
        self.last_verdict = None
        self.log_event(f"BASELINE LOCKED  signal={b['signal_pct']}%  router={b['router_delay_ms']} ms  "
                       f"net={b['internet_delay_ms']} ms"
                       + (f"  download={b['speed_mbps']} Mbps" if b["speed_mbps"] else ""), PURPLE)
        self.log_event("Now move the router. The verdict updates live.", TEXT)

    def start_speed(self):
        if self.speed_thread and self.speed_thread.isRunning():
            return
        self.btn_speed.setEnabled(False)
        self.btn_speed.setText("TESTING...")
        self.log_event("Speed test started (25 MB download)...", CYAN)
        self.speed_thread = SpeedTester()
        self.speed_thread.done.connect(self.on_speed)
        self.speed_thread.start()

    def on_speed(self, result):
        self.btn_speed.setEnabled(True)
        self.btn_speed.setText("[S] SPEED TEST")
        if isinstance(result, str):
            self.log_event(f"Speed test failed: {result}", RED)
            return
        self.last_speed = result
        where = "current spot" if self.baseline else "baseline candidate"
        self.log_event(f"Download speed: {result} Mbps ({where})", GREEN)

    def reset(self):
        self.baseline = None
        self.last_speed = None
        self.last_verdict = None
        for g in (self.g_signal, self.g_router, self.g_internet):
            g.set_base(None)
        for c in self.cards.values():
            c.set_delta(None, None)
        self.show_verdict(None, 0)
        self.log_event("Reset. Press [B] to lock a new baseline.", CYAN)

    # ---------- display ----------

    def fill_table(self, rows):
        colors = {"better": GREEN, "worse": RED, "same": DIM, "--": DIM}
        for i, (_key, b, a, diff, verdict) in enumerate(rows):
            for col, val in ((1, b), (2, a)):
                it = QTableWidgetItem("--" if val is None else f"{val}")
                it.setForeground(QColor(PURPLE if col == 1 else TEXT))
                self.table.setItem(i, col, it)
            d = QTableWidgetItem("--" if diff is None else f"{diff:+.1f}")
            d.setForeground(QColor(colors[verdict]))
            f = d.font()
            f.setBold(verdict in ("better", "worse"))
            d.setFont(f)
            self.table.setItem(i, 3, d)

    def show_verdict(self, baseline, score):
        if baseline is None:
            word, color, sub = "AWAITING BASELINE", CYAN, "press [B] at your usual spot"
            key = None
        elif score >= 3:
            word, color, sub, key = "BETTER", GREEN, "keep the router here", "better"
        elif score <= -3:
            word, color, sub, key = "WORSE", RED, "move it back or try another spot", "worse"
        else:
            word, color, sub, key = "NO CHANGE", AMBER, "no meaningful difference yet", "same"
        size = 20 if baseline is None else 46
        self.verdict.setText(word)
        self.verdict.setStyleSheet(f"color:{color}; font-size:{size}px; font-weight:bold; letter-spacing:4px;"
                                   f" border:1px solid {color}; border-radius:8px; background:{BG};")
        self.verdict_sub.setText(sub if baseline is None else f"score {score:+d} / {MAX_SCORE}  ·  {sub}")
        self.scorebar.set(score, color)
        if baseline is not None and key != self.last_verdict:
            self.log_event(f"Verdict → {word} (score {score:+d})", color)
            self.last_verdict = key

    def closeEvent(self, event):
        self.sampler.stop()
        if self.speed_thread and self.speed_thread.isRunning():
            self.speed_thread.wait(2000)
        event.accept()


def main():
    pg.setConfigOptions(antialias=True)
    app = QApplication(sys.argv)
    app.setStyle("Fusion")          # same look in Windows light or dark mode
    app.setStyleSheet(STYLE)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
