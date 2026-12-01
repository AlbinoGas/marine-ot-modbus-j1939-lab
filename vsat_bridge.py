"""
Vessel Bridge VSAT Remote Access Key Switch Simulator
Models a physical bridge key switch that gates shore-side VSAT connections
into the vessel's OT control network.
"""
import argparse
import json
import socket
import threading
import time


class KeySwitchState:
    def __init__(self, initial_on: bool = True, max_on_seconds: int = 20,
                 log_file: str = "modbus_alerts.jsonl", on_event=None):
        self.lock = threading.Lock()
        self.key_on = initial_on
        self.turned_on_at = time.time() if initial_on else None
        self.max_on_seconds = max_on_seconds
        self.alerted_timeout = False
        self.blocked_count = 0
        self.forwarded_count = 0
        self.log_file = log_file
        self.on_event = on_event

    def set_key(self, state: bool, quiet: bool = False):
        with self.lock:
            self.key_on = state
            self.turned_on_at = time.time() if state else None
            self.alerted_timeout = False
        label = "ON (VSAT REMOTE ACCESS ENABLED)" if state else "OFF (AIR-GAPPED / ISOLATED)"
        if not quiet:
            print(f"\n[BRIDGE KEY SWITCH] Turned {label}")
        self._log_event("WARNING" if state else "INFO", f"Physical VSAT key switch set to {label}")

    def is_on(self) -> bool:
        with self.lock:
            return self.key_on

    def check_watchdog(self, quiet: bool = False):
        msg = None
        with self.lock:
            if self.key_on and self.turned_on_at and not self.alerted_timeout:
                elapsed = time.time() - self.turned_on_at
                if elapsed >= self.max_on_seconds:
                    self.alerted_timeout = True
                    msg = (
                        f"Physical VSAT remote access key left ON for {int(elapsed)}s "
                        f"(exceeds {self.max_on_seconds}s maintenance window)"
                    )
        if msg:
            if not quiet:
                print(f"\n[WARNING - BRIDGE WATCHDOG] {msg}")
            self._log_event("WARNING", msg)

    def snapshot(self) -> dict:
        with self.lock:
            elapsed = int(time.time() - self.turned_on_at) if (self.key_on and self.turned_on_at) else 0
            return {
                "key_on": self.key_on,
                "elapsed_on_seconds": elapsed,
                "max_on_seconds": self.max_on_seconds,
                "watchdog_tripped": self.alerted_timeout,
                "blocked_count": self.blocked_count,
                "forwarded_count": self.forwarded_count,
            }

    def _log_event(self, severity: str, detail: str):
        event = {
            "timestamp": time.strftime("%H:%M:%S", time.localtime()),
            "component": "vsat_key_switch",
            "severity": severity,
            "detail": detail,
        }
        with open(self.log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")
        if self.on_event:
            self.on_event("vsat_key_switch", severity, detail)


def pipe(src: socket.socket, dst: socket.socket, state: KeySwitchState):
    try:
        while state.is_on():
            data = src.recv(4096)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (src, dst):
            try:
                s.close()
            except OSError:
                pass


def handle_shore_client(client_sock: socket.socket, addr, ot_host: str, ot_port: int,
                        state: KeySwitchState, quiet: bool = False):
    if not state.is_on():
        with state.lock:
            state.blocked_count += 1
        if not quiet:
            print(f"[VSAT-BLOCKED] Shore connection from {addr[0]}:{addr[1]} rejected (Physical Key OFF)")
        state._log_event("INFO", f"Blocked shore-side VSAT connection from {addr[0]}:{addr[1]} (Physical Key OFF)")
        client_sock.close()
        return

    with state.lock:
        state.forwarded_count += 1
    if not quiet:
        print(f"[VSAT-TUNNEL] Shore connection from {addr[0]}:{addr[1]} -> OT {ot_host}:{ot_port} (Key ON)")
    state._log_event("HIGH", f"Shore-side VSAT traffic tunneled into OT network (Physical Key left ON)")
    try:
        ot_sock = socket.create_connection((ot_host, ot_port), timeout=3.0)
    except OSError as exc:
        if not quiet:
            print(f"[VSAT-ERROR] Cannot reach OT target {ot_host}:{ot_port}: {exc}")
        client_sock.close()
        return

    threading.Thread(target=pipe, args=(client_sock, ot_sock, state), daemon=True).start()
    threading.Thread(target=pipe, args=(ot_sock, client_sock, state), daemon=True).start()


def run_vsat_bridge(listen_port: int = 5022, ot_host: str = "127.0.0.1", ot_port: int = 5021,
                    state: KeySwitchState = None, stop_event: threading.Event = None, quiet: bool = False):
    if state is None:
        state = KeySwitchState(initial_on=True)

    def watchdog():
        while stop_event is None or not stop_event.is_set():
            state.check_watchdog(quiet=quiet)
            time.sleep(1.0)

    threading.Thread(target=watchdog, daemon=True).start()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", listen_port))
    srv.listen(16)
    srv.settimeout(0.5)

    if not quiet:
        print(f"[VSAT BRIDGE] Shore port :{listen_port} -> OT {ot_host}:{ot_port}")

    try:
        while stop_event is None or not stop_event.is_set():
            try:
                c_sock, c_addr = srv.accept()
                threading.Thread(
                    target=handle_shore_client,
                    args=(c_sock, c_addr, ot_host, ot_port, state, quiet),
                    daemon=True,
                ).start()
            except socket.timeout:
                continue
    finally:
        srv.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Vessel Bridge VSAT Remote Access Key Switch")
    parser.add_argument("--listen-port", type=int, default=5022)
    parser.add_argument("--ot-host", default="127.0.0.1")
    parser.add_argument("--ot-port", type=int, default=5021)
    parser.add_argument("--key-on", action="store_true")
    parser.add_argument("--max-on-seconds", type=int, default=20)
    args = parser.parse_args()

    st = KeySwitchState(initial_on=args.key_on, max_on_seconds=args.max_on_seconds)
    try:
        run_vsat_bridge(args.listen_port, args.ot_host, args.ot_port, st)
    except KeyboardInterrupt:
        print("\n[VSAT BRIDGE] Stopped.")
