# WIFI//JUDGE

**Real-time Wi-Fi router placement analyzer.** Move your router, and the app tells you instantly whether your connection got **BETTER**, **WORSE**, or showed **NO CHANGE**.

![WIFI//JUDGE screenshot](screenshot.png)

## Why

When people move a Wi-Fi router, they usually guess whether it helped. WIFI//JUDGE replaces the guess with live measurements and a clear verdict.

## Features

- **Live telemetry at 2 Hz:** Wi-Fi signal, router ping, internet ping, jitter, packet loss
- **Instant baseline:** press `B` to lock the last 5 seconds as your "before"
- **Live verdict:** compares the current readings against the baseline while you move the router
- **Weighted scoring** with change thresholds, so normal Wi-Fi noise doesn't flip the result
- **Median-based ping**, so a single latency spike doesn't distort the verdict
- **Optional download speed test** (`S`)
- **Live graphs** with a baseline reference line
- **Event log** for packet loss, latency spikes and verdict changes
- **Standalone Windows .exe** build (no Python needed on the target PC)

## What it measures

| Metric | Meaning | Source |
|---|---|---|
| Signal % | Wi-Fi radio signal strength | `netsh` (Windows) / `nmcli` (Linux) |
| Router ping | Delay on the Wi-Fi link only | `ping` to the default gateway |
| Internet ping | Delay to the internet (8.8.8.8) | `ping` |
| Jitter | How much ping varies between packets | calculated |
| Packet loss | % of pings that never came back | calculated |
| Download | Throughput in Mbps (optional) | 25 MB test download |

## How the verdict works

1. The app keeps a rolling window of the last 10 samples (5 seconds).
2. `B` saves a summary of that window as the baseline.
3. Every new sample, the current window is compared with the baseline, metric by metric.
4. A change only counts if it passes a threshold (for example 5 signal points or 20% ping).
5. Each counted change adds or removes weighted points: speed 3; signal, router ping and loss 2; jitter and internet ping 1.
6. Score **≥ +3 → BETTER**, **≤ −3 → WORSE**, otherwise **NO CHANGE**.

## Run from source

```bash
pip install -r requirements.txt
python wifi_judge_live.py
```

Works on Windows and Linux.

## Build the Windows .exe

Double-click `build_exe.bat`. The app is created at `dist\WiFiJudge.exe`.

## Keyboard shortcuts

| Key | Action |
|---|---|
| `B` | Lock baseline |
| `S` | Run speed test |
| `R` | Reset |

## Tech stack

Python · PySide6 (Qt) · pyqtgraph · PyInstaller · multithreading with Qt signals

## Architecture

- **Sampler thread:** measures every 0.5 s and sends results to the UI with Qt signals
- **SpeedTester thread:** runs the download test on demand
- **MainWindow:** updates the cards, graphs, verdict and event log; runs the scoring engine

## Limitations and ideas

- Tests one device at one spot; signal is a percentage, not dBm
- Ideas: multi-spot coverage heatmap, dBm readings, PDF report export, multi-client testing

## Author

Madini Abhishek
