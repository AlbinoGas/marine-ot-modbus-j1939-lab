# Vessel Engine Room HMI & OT Security Simulator

A zero-dependency local Python simulator (`127.0.0.1` only) demonstrating how an unattended VSAT remote-access switch exposes raw Modbus TCP engine registers, and how defense-in-depth (Physical Key, Modbus IPS, Gateway Clamping) protects the vessel.

## Quick Start (2 Windows)

1. **Window 1 — Vessel Engine Room HMI (Browser Console):**
   ```powershell
   python run_demo.py
   ```
   Opens `http://127.0.0.1:8080` showing:
   - Top-left **Remote Access** toggle button (turns green with a top banner when active)
   - Live **RPM**, **Lube Oil Pressure (PSI)**, and **Fuel Rail Pressure (PSI)** gauges
   - **Engine Running** and **Engine Fault** alarm indicators
   - Live **OT Security Event & Alert Log**

2. **Window 2 — Local Modbus TCP Scanner / Test Terminal:**
   ```powershell
   python modbus_scanner.py
   ```
   Commands inside the scanner terminal:
   - `scan` — Read raw Coils (`C0`..`C3`) and Holding Registers (`HR 0`..`HR 5`)
   - `watch` — Continuously poll raw Modbus TCP registers
   - `wr 0 2500` — Write `2500` to Holding Register `0` (Target RPM)
   - `wc 0 0` — Write `0` to Coil `0` (Engine Run/Stop)


