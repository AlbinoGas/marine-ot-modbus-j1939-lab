"""
Lightweight Modbus TCP PLC Simulator (OpenPLC Stand-In)
Register Map:
  Coil 0 (00001): Engine Run Command (1=Run, 0=Stop)
  Coil 1 (00002): Engine Fault Alarm (1=Fault, 0=Normal)
  HR 0   (40001): Target RPM Setpoint (default 1200)
  HR 1   (40002): Live Engine RPM
  HR 2   (40003): Coolant Temp (C)
  HR 3   (40004): Oil Pressure (PSI)
  HR 4   (40005): Fuel Pressure (PSI)
"""
import argparse
import socket
import struct
import threading


class SimplePLC:
    def __init__(self):
        self.lock = threading.Lock()
        self.coils = [1, 0] + [0] * 14
        self.holding_regs = [1200, 1200, 82, 58, 64] + [0] * 11

    def reset(self):
        with self.lock:
            self.coils[0] = 1
            self.coils[1] = 0
            self.holding_regs[0] = 1200
            self.holding_regs[1] = 1200
            self.holding_regs[2] = 82
            self.holding_regs[3] = 58
            self.holding_regs[4] = 64

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "coil_0_run": self.coils[0],
                "coil_1_fault": self.coils[1],
                "hr_0_target_rpm": self.holding_regs[0],
                "hr_1_live_rpm": self.holding_regs[1],
                "hr_2_coolant_c": self.holding_regs[2],
                "hr_3_oil_psi": self.holding_regs[3],
                "hr_4_fuel_psi": self.holding_regs[4],
            }

    def handle_pdu(self, pdu: bytes) -> bytes:
        fc = pdu[0]
        with self.lock:
            if fc == 0x01:
                addr, count = struct.unpack(">HH", pdu[1:5])
                byte_val = 0
                for i in range(min(count, 8)):
                    if addr + i < len(self.coils) and self.coils[addr + i]:
                        byte_val |= (1 << i)
                return struct.pack(">BBB", fc, 1, byte_val)

            if fc == 0x03:
                addr, count = struct.unpack(">HH", pdu[1:5])
                vals = self.holding_regs[addr:addr + count]
                return struct.pack(">BB", fc, len(vals) * 2) + struct.pack(f">{len(vals)}H", *vals)

            if fc == 0x05:
                addr, val = struct.unpack(">HH", pdu[1:5])
                if addr < len(self.coils):
                    self.coils[addr] = 1 if val == 0xFF00 else 0
                return pdu[:5]

            if fc == 0x06:
                addr, val = struct.unpack(">HH", pdu[1:5])
                if addr < len(self.holding_regs):
                    self.holding_regs[addr] = val
                return pdu[:5]

            return struct.pack(">BB", fc | 0x80, 0x01)


def handle_client(conn: socket.socket, plc: SimplePLC):
    try:
        while True:
            header = conn.recv(7)
            if len(header) < 7:
                break
            tx_id, proto_id, length, unit_id = struct.unpack(">HHHB", header)
            pdu = conn.recv(length - 1)
            if not pdu:
                break
            resp_pdu = plc.handle_pdu(pdu)
            resp_header = struct.pack(">HHHB", tx_id, proto_id, len(resp_pdu) + 1, unit_id)
            conn.sendall(resp_header + resp_pdu)
    except OSError:
        pass
    finally:
        conn.close()


def run_plc(host: str = "127.0.0.1", port: int = 5020, plc: SimplePLC = None,
            stop_event: threading.Event = None, quiet: bool = False):
    if plc is None:
        plc = SimplePLC()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(16)
    srv.settimeout(0.5)

    if not quiet:
        print(f"[MOCK PLC] Modbus TCP listening on {host}:{port}")

    try:
        while stop_event is None or not stop_event.is_set():
            try:
                conn, _ = srv.accept()
                threading.Thread(target=handle_client, args=(conn, plc), daemon=True).start()
            except socket.timeout:
                continue
    finally:
        srv.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mock OpenPLC Modbus TCP Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5020)
    args = parser.parse_args()
    try:
        run_plc(args.host, args.port)
    except KeyboardInterrupt:
        print("\n[MOCK PLC] Stopped.")
