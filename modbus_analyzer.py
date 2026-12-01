"""
Defensive Modbus TCP Protocol Analyzer & Anomaly Detector (OT IDS/IPS Proxy)
Sits in front of OpenPLC / mock_openplc.py, decodes live Modbus TCP frames,
logs telemetry to JSONL, and raises alerts on unauthorized or out-of-bounds writes.
"""
import argparse
import json
import socket
import struct
import threading
import time

FC_NAMES = {
    0x01: "Read Coils",
    0x03: "Read Holding Registers",
    0x05: "Write Single Coil",
    0x06: "Write Single Register",
    0x0F: "Write Multiple Coils",
    0x10: "Write Multiple Registers",
}
WRITE_FCS = {0x05, 0x06, 0x0F, 0x10}
SAFE_RPM_LIMIT = 1800


class AnalyzerState:
    def __init__(self, allowed_writers: set, enforce: bool = False,
                 log_file: str = "modbus_alerts.jsonl", on_event=None):
        self.lock = threading.Lock()
        self.allowed_writers = set(allowed_writers)
        self.enforce = enforce
        self.log_file = log_file
        self.on_event = on_event
        self.total_packets = 0
        self.blocked_packets = 0
        self.alerts_raised = 0

    def set_enforce(self, enabled: bool):
        with self.lock:
            self.enforce = enabled
        mode = "ENFORCE (IPS - Active Blocking)" if enabled else "MONITOR ONLY (IDS - Passive Alerts)"
        if self.on_event:
            self.on_event("modbus_ids", "INFO", f"Modbus Analyzer mode set to {mode}")

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "enforce": self.enforce,
                "total_packets": self.total_packets,
                "blocked_packets": self.blocked_packets,
                "alerts_raised": self.alerts_raised,
                "safe_rpm_limit": SAFE_RPM_LIMIT,
            }


def log_alert(state: AnalyzerState, severity: str, src_ip: str, fc: int, detail: str, quiet: bool = False):
    event = {
        "timestamp": time.strftime("%H:%M:%S", time.localtime()),
        "component": "modbus_ids",
        "severity": severity,
        "src_ip": src_ip,
        "function_code": f"0x{fc:02X}",
        "fc_name": FC_NAMES.get(fc, "Unknown"),
        "detail": detail,
    }
    with state.lock:
        state.alerts_raised += 1
    if not quiet:
        print(f"\n[{severity}] {event['timestamp']} | {src_ip} | FC {event['function_code']} ({event['fc_name']}) | {detail}")
    with open(state.log_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")
    if state.on_event:
        state.on_event("modbus_ids", severity, f"FC 0x{fc:02X} ({FC_NAMES.get(fc, 'Unknown')}): {detail}")


def inspect_pdu(pdu: bytes, src_ip: str, state: AnalyzerState, quiet: bool = False) -> bool:
    fc = pdu[0]
    with state.lock:
        state.total_packets += 1
        allowed = state.allowed_writers

    if fc in WRITE_FCS:
        if src_ip not in allowed:
            log_alert(state, "HIGH", src_ip, fc, "Unauthorized source IP attempted Modbus write", quiet)
            return False

        if fc == 0x06 and len(pdu) >= 5:
            addr, val = struct.unpack(">HH", pdu[1:5])
            if addr == 0 and val > SAFE_RPM_LIMIT:
                action = "BLOCKED (Exception 0x04)" if state.enforce else "DETECTED (Monitor Only)"
                log_alert(
                    state,
                    "CRITICAL",
                    src_ip,
                    fc,
                    f"Out-of-bounds Target RPM write to HR 0: {val} RPM (limit {SAFE_RPM_LIMIT}) -> {action}",
                    quiet,
                )
                return False
    return True


def proxy_connection(client_sock: socket.socket, client_addr, plc_host: str, plc_port: int,
                     state: AnalyzerState, quiet: bool = False):
    src_ip = client_addr[0]
    try:
        plc_sock = socket.create_connection((plc_host, plc_port), timeout=3.0)
    except OSError as exc:
        if not quiet:
            print(f"[ANALYZER] Failed to reach PLC {plc_host}:{plc_port}: {exc}")
        client_sock.close()
        return

    try:
        while True:
            hdr = client_sock.recv(7)
            if len(hdr) < 7:
                break
            tx_id, proto_id, length, unit_id = struct.unpack(">HHHB", hdr)
            pdu = client_sock.recv(length - 1)
            if not pdu:
                break

            is_safe = inspect_pdu(pdu, src_ip, state, quiet)
            with state.lock:
                should_block = (not is_safe) and state.enforce
                if should_block:
                    state.blocked_packets += 1

            if should_block:
                exc_pdu = struct.pack(">BB", pdu[0] | 0x80, 0x04)
                exc_hdr = struct.pack(">HHHB", tx_id, proto_id, len(exc_pdu) + 1, unit_id)
                client_sock.sendall(exc_hdr + exc_pdu)
                continue

            plc_sock.sendall(hdr + pdu)
            resp_hdr = plc_sock.recv(7)
            if len(resp_hdr) < 7:
                break
            _, _, r_len, _ = struct.unpack(">HHHB", resp_hdr)
            resp_pdu = plc_sock.recv(r_len - 1)
            client_sock.sendall(resp_hdr + resp_pdu)
    except OSError:
        pass
    finally:
        client_sock.close()
        plc_sock.close()


def run_analyzer(listen_port: int = 5021, plc_host: str = "127.0.0.1", plc_port: int = 5020,
                 state: AnalyzerState = None, stop_event: threading.Event = None, quiet: bool = False):
    if state is None:
        state = AnalyzerState({"127.0.0.1"}, enforce=False)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", listen_port))
    srv.listen(16)
    srv.settimeout(0.5)

    if not quiet:
        mode = "ENFORCE (IPS)" if state.enforce else "MONITOR ONLY (IDS)"
        print(f"[ANALYZER] Mode: {mode} | :{listen_port} -> {plc_host}:{plc_port}")

    try:
        while stop_event is None or not stop_event.is_set():
            try:
                c_sock, c_addr = srv.accept()
                threading.Thread(
                    target=proxy_connection,
                    args=(c_sock, c_addr, plc_host, plc_port, state, quiet),
                    daemon=True,
                ).start()
            except socket.timeout:
                continue
    finally:
        srv.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Defensive Modbus TCP Analyzer / OT IDS Proxy")
    parser.add_argument("--listen-port", type=int, default=5021)
    parser.add_argument("--plc-host", default="127.0.0.1")
    parser.add_argument("--plc-port", type=int, default=5020)
    parser.add_argument("--allow-writers", default="127.0.0.1")
    parser.add_argument("--enforce", action="store_true")
    parser.add_argument("--log-file", default="modbus_alerts.jsonl")
    args = parser.parse_args()

    allowed = {ip.strip() for ip in args.allow_writers.split(",") if ip.strip()}
    st = AnalyzerState(allowed, enforce=args.enforce, log_file=args.log_file)
    try:
        run_analyzer(args.listen_port, args.plc_host, args.plc_port, st)
    except KeyboardInterrupt:
        print("\n[ANALYZER] Stopped.")
