"""
One-Command Launcher & Vessel Engine Room Web Console
Starts all 5 local simulator services and serves a live browser dashboard
at http://127.0.0.1:8080 with:
  - Top-left Remote Access toggle button (turns green + banner when active)
  - RPM, Oil Pressure (PSI), and Fuel Pressure (PSI) gauges
  - Engine Running & Engine Fault alarm indicators
  - Live OT SOC Alert Feed
"""
import argparse
import collections
import json
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from engine_sim import EngineState, run_engine
from gateway import GatewayState, run_gateway
from mock_openplc import SimplePLC, run_plc
from modbus_analyzer import AnalyzerState, run_analyzer
from vsat_bridge import KeySwitchState, run_vsat_bridge

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>Vessel Engine Room HMI &amp; OT Security Simulator</title>
<style>
  :root {
    --bg: #0d131a; --panel: #161f29; --border: #273444;
    --text: #e2e8f0; --muted: #8b9bb4; --green: #22c55e;
    --amber: #f59e0b; --red: #ef4444; --blue: #38bdf8;
  }
  * { box-sizing: border-box; font-family: 'Segoe UI', Consolas, monospace; }
  body { margin: 0; background: var(--bg); color: var(--text); }
  .remote-banner {
    display: none; background: #14532d; border-bottom: 2px solid var(--green);
    color: #dcfce7; text-align: center; padding: 10px 16px; font-weight: bold;
    font-size: 14px; letter-spacing: 0.6px;
  }
  .remote-banner.active { display: block; }
  .wrap { padding: 16px; max-width: 1280px; margin: 0 auto; }
  header {
    display: flex; justify-content: space-between; align-items: center;
    border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 16px; gap: 12px;
  }
  .header-left { display: flex; align-items: center; gap: 14px; }
  .btn-remote {
    background: #23303d; color: #cbd5e1; border: 2px solid #475569;
    padding: 10px 16px; border-radius: 6px; cursor: pointer; font-weight: 700;
    font-size: 13px; text-transform: uppercase; letter-spacing: 0.5px; transition: 0.2s;
  }
  .btn-remote.on {
    background: #16a34a; border-color: #4ade80; color: #ffffff;
    box-shadow: 0 0 14px rgba(34, 197, 94, 0.45);
  }
  h1 { margin: 0; font-size: 18px; color: var(--blue); }
  .subtitle { font-size: 12px; color: var(--muted); }
  .gauges { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-bottom: 16px; }
  .gauge-card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 8px;
    padding: 16px; text-align: center;
  }
  .gauge-title { font-size: 12px; text-transform: uppercase; color: var(--muted); margin-bottom: 8px; }
  .gauge-val { font-size: 32px; font-weight: 800; margin: 6px 0; }
  .gauge-unit { font-size: 13px; color: var(--muted); }
  .bar-wrap { background: #0a0f14; height: 14px; border-radius: 7px; overflow: hidden; margin-top: 10px; border: 1px solid var(--border); }
  .bar-fill { height: 100%; background: var(--green); transition: width 0.25s, background 0.25s; }
  .alarms-row { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 16px; }
  .alarm-box {
    background: var(--panel); border: 1px solid var(--border); border-radius: 6px;
    padding: 12px 14px; display: flex; justify-content: space-between; align-items: center;
  }
  .lamp { width: 14px; height: 14px; border-radius: 50%; background: #334155; border: 1px solid #475569; }
  .lamp.green { background: var(--green); box-shadow: 0 0 10px var(--green); }
  .lamp.red { background: var(--red); box-shadow: 0 0 12px var(--red); }
  .lamp.amber { background: var(--amber); box-shadow: 0 0 10px var(--amber); }
  .grid-2 { display: grid; grid-template-columns: 1fr 1.5fr; gap: 14px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 8px; padding: 14px; }
  .card h3 { margin: 0 0 10px 0; font-size: 13px; text-transform: uppercase; color: var(--blue); border-bottom: 1px solid var(--border); padding-bottom: 6px; }
  .btn-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
  button.ctrl { background: #23303d; color: var(--text); border: 1px solid #3a4c5e; padding: 8px 12px; border-radius: 4px; cursor: pointer; font-size: 12px; font-weight: 600; }
  button.ctrl:hover { background: #2f4052; }
  .log-box { background: #0a0f14; border: 1px solid var(--border); height: 240px; overflow-y: auto; padding: 8px; border-radius: 4px; font-size: 12px; }
  .log-row { padding: 4px 6px; border-bottom: 1px solid #1a232c; display: flex; gap: 8px; }
  .sev-INFO { color: var(--blue); }
  .sev-WARNING { color: var(--amber); }
  .sev-HIGH { color: #fb923c; }
  .sev-CRITICAL { color: var(--red); font-weight: bold; }
</style>
</head>
<body>
<div id="remote-banner" class="remote-banner">
  REMOTE ACCESS ENABLED &mdash; VSAT SHORE-SIDE LINK ACTIVE (PORT :5022 OPEN TO OT NETWORK)
</div>

<div class="wrap">
  <header>
    <div class="header-left">
      <button id="btn-remote" class="btn-remote" onclick="postAction('toggle_key')">Remote Access: OFF</button>
      <div>
        <h1>VESSEL MAIN ENGINE HMI</h1>
        <div class="subtitle">Local OT Security Simulator | Run <code>python modbus_scanner.py</code> in a separate terminal to inspect/test Modbus TCP</div>
      </div>
    </div>
    <button class="ctrl" onclick="postAction('reset_engine')">Reset Engine &amp; Alarms</button>
  </header>

  <section class="gauges">
    <div class="gauge-card">
      <div class="gauge-title">Engine Speed (RPM)</div>
      <div class="gauge-val" id="val-rpm">1200</div>
      <div class="gauge-unit">RPM (Overspeed Trip: 2200)</div>
      <div class="bar-wrap"><div id="bar-rpm" class="bar-fill" style="width:48%"></div></div>
    </div>
    <div class="gauge-card">
      <div class="gauge-title">Lube Oil Pressure</div>
      <div class="gauge-val" id="val-oil">58.0</div>
      <div class="gauge-unit">PSI (Normal: 40 &ndash; 80 PSI)</div>
      <div class="bar-wrap"><div id="bar-oil" class="bar-fill" style="width:65%"></div></div>
    </div>
    <div class="gauge-card">
      <div class="gauge-title">Fuel Rail Pressure</div>
      <div class="gauge-val" id="val-fuel">64.0</div>
      <div class="gauge-unit">PSI (Normal: 45 &ndash; 85 PSI)</div>
      <div class="bar-wrap"><div id="bar-fuel" class="bar-fill" style="width:70%"></div></div>
    </div>
  </section>

  <section class="alarms-row">
    <div class="alarm-box">
      <span>ENGINE RUNNING</span>
      <div id="lamp-running" class="lamp green"></div>
    </div>
    <div class="alarm-box">
      <span id="label-fault">ENGINE FAULT</span>
      <div id="lamp-fault" class="lamp"></div>
    </div>
    <div class="alarm-box">
      <span>MODBUS IPS: <strong id="txt-ips">MONITOR</strong></span>
      <div id="lamp-ips" class="lamp amber"></div>
    </div>
    <div class="alarm-box">
      <span>GATEWAY: <strong id="txt-gw">UNHARDENED</strong></span>
      <div id="lamp-gw" class="lamp amber"></div>
    </div>
  </section>

  <section class="grid-2">
    <div class="card">
      <h3>Defensive Controls</h3>
      <div class="btn-row">
        <button class="ctrl" onclick="postAction('toggle_enforce')">Toggle Modbus IPS Enforce</button>
        <button class="ctrl" onclick="postAction('toggle_hardened')">Toggle Gateway RPM Clamping</button>
      </div>
      <div style="font-size:12px; color:#8b9bb4; line-height:1.6; margin-top:10px;">
        <strong>Separate Terminal Demo:</strong><br>
        1. Open a second PowerShell window and run:<br>
        <code>python modbus_scanner.py</code><br>
        2. Type <code>scan</code> or <code>watch</code> to see raw Modbus TCP registers.<br>
        3. Try <code>wr 0 2500</code> with Remote Access ON vs. OFF, or with Modbus IPS / Gateway Clamping enabled.
      </div>
    </div>

    <div class="card">
      <h3>OT Security Event &amp; Alert Log</h3>
      <div id="log-box" class="log-box"></div>
    </div>
  </section>
</div>

<script>
async function postAction(action) {
  await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action})
  });
  refresh();
}
async function refresh() {
  try {
    const r = await fetch('/api/state');
    const d = await r.json();

    const btnRemote = document.getElementById('btn-remote');
    const banner = document.getElementById('remote-banner');
    if (d.vsat.key_on) {
      btnRemote.className = 'btn-remote on';
      btnRemote.textContent = 'Remote Access: ON';
      banner.className = 'remote-banner active';
    } else {
      btnRemote.className = 'btn-remote';
      btnRemote.textContent = 'Remote Access: OFF';
      banner.className = 'remote-banner';
    }

    document.getElementById('val-rpm').textContent = Math.round(d.engine.current_rpm);
    document.getElementById('val-oil').textContent = d.engine.oil_pressure_psi.toFixed(1);
    document.getElementById('val-fuel').textContent = d.engine.fuel_pressure_psi.toFixed(1);

    const rpmBar = document.getElementById('bar-rpm');
    rpmBar.style.width = Math.min(100, (d.engine.current_rpm / 2500) * 100) + '%';
    rpmBar.style.background = d.engine.fault || d.engine.current_rpm > 1900 ? '#ef4444' : (d.engine.current_rpm > 1600 ? '#f59e0b' : '#22c55e');

    document.getElementById('bar-oil').style.width = Math.min(100, (d.engine.oil_pressure_psi / 90) * 100) + '%';
    document.getElementById('bar-fuel').style.width = Math.min(100, (d.engine.fuel_pressure_psi / 95) * 100) + '%';

    document.getElementById('lamp-running').className = 'lamp ' + (d.engine.running ? 'green' : '');
    document.getElementById('lamp-fault').className = 'lamp ' + (d.engine.fault ? 'red' : '');
    document.getElementById('label-fault').textContent = d.engine.fault_reason ? ('FAULT: ' + d.engine.fault_reason) : 'ENGINE FAULT';

    document.getElementById('txt-ips').textContent = d.analyzer.enforce ? 'ENFORCING' : 'MONITOR';
    document.getElementById('lamp-ips').className = 'lamp ' + (d.analyzer.enforce ? 'green' : 'amber');

    document.getElementById('txt-gw').textContent = d.gateway.hardened ? 'HARDENED' : 'UNHARDENED';
    document.getElementById('lamp-gw').className = 'lamp ' + (d.gateway.hardened ? 'green' : 'amber');

    const box = document.getElementById('log-box');
    box.innerHTML = d.events.slice().reverse().map(e =>
      `<div class="log-row"><span style="color:#64748b">${e.time}</span><span class="sev-${e.severity}">[${e.severity}]</span><span style="color:#94a3b8">${e.component}:</span><span>${e.detail}</span></div>`
    ).join('');
  } catch (e) {}
}
setInterval(refresh, 400);
refresh();
</script>
</body>
</html>
"""


class LabController:
    def __init__(self, key_on: bool = False, max_on_seconds: int = 20):
        self.events = collections.deque(maxlen=80)
        self.events_lock = threading.Lock()
        self.stop_event = threading.Event()

        self.plc = SimplePLC()
        self.engine = EngineState(on_trip=self._on_engine_trip)
        self.gateway = GatewayState(hardened=False, on_event=self.add_event)
        self.analyzer = AnalyzerState({"127.0.0.1"}, enforce=False, on_event=self.add_event)
        self.vsat = KeySwitchState(initial_on=key_on, max_on_seconds=max_on_seconds, on_event=self.add_event)
        self.add_event("system", "INFO", "Vessel HMI Simulator started. Press Remote Access (top-left) to open VSAT port :5022.")

    def add_event(self, component: str, severity: str, detail: str):
        with self.events_lock:
            self.events.append({
                "time": time.strftime("%H:%M:%S", time.localtime()),
                "component": component,
                "severity": severity,
                "detail": detail,
            })

    def _on_engine_trip(self, rpm: float):
        self.add_event("engine_ecu", "CRITICAL", f"OVERSPEED SHUTDOWN TRIP! Engine hit {rpm:.1f} RPM (> 2200 RPM).")

    def start_services(self):
        for target, args in [
            (run_engine, (50000, 50001, self.engine, self.stop_event, True)),
            (run_plc, ("127.0.0.1", 5020, self.plc, self.stop_event, True)),
            (run_analyzer, (5021, "127.0.0.1", 5020, self.analyzer, self.stop_event, True)),
            (run_gateway, ("127.0.0.1", 5021, 50000, 50001, False, self.gateway, self.stop_event, True)),
            (run_vsat_bridge, (5022, "127.0.0.1", 5021, self.vsat, self.stop_event, True)),
        ]:
            threading.Thread(target=target, args=args, daemon=True).start()

    def snapshot(self) -> dict:
        with self.events_lock:
            ev_list = list(self.events)
        return {
            "vsat": self.vsat.snapshot(),
            "analyzer": self.analyzer.snapshot(),
            "plc": self.plc.snapshot(),
            "gateway": self.gateway.snapshot(),
            "engine": self.engine.snapshot(),
            "events": ev_list,
        }


def make_handler(lab: LabController):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send_json(self, obj: dict):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/api/state":
                self._send_json(lab.snapshot())
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/api/action":
                self.send_error(404)
                return
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            action = payload.get("action")
            if action == "toggle_key":
                lab.vsat.set_key(not lab.vsat.is_on(), quiet=True)
            elif action == "toggle_enforce":
                lab.analyzer.set_enforce(not lab.analyzer.enforce)
            elif action == "toggle_hardened":
                lab.gateway.set_hardened(not lab.gateway.hardened)
            elif action == "reset_engine":
                lab.plc.reset()
                lab.engine.reset()
                lab.add_event("system", "INFO", "Engine ECU, alarms, and PLC registers reset.")
            self._send_json({"ok": True})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Vessel Engine Room HMI & OT Security Simulator")
    parser.add_argument("--web-port", type=int, default=8080)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    lab = LabController(key_on=False, max_on_seconds=20)
    lab.start_services()

    url = f"http://127.0.0.1:{args.web_port}"
    server = ThreadingHTTPServer(("127.0.0.1", args.web_port), make_handler(lab))
    print(f"[MARINE OT LAB] HMI Console running at {url}")
    print("[MARINE OT LAB] Open a second terminal and run: python modbus_scanner.py")

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[MARINE OT LAB] Shutting down...")
        lab.stop_event.set()
        server.shutdown()


if __name__ == "__main__":
    main()
