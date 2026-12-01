"""
Local Modbus TCP Scanner & Test Client (127.0.0.1 ONLY)
Run this in a separate terminal window to inspect the simulated vessel's
raw Modbus TCP coils and holding registers (without labels, just like an
external scanner sees them) and send test writes through the VSAT bridge (:5022).
"""
import argparse
import socket
import struct
import sys
import time


class LocalModbusScanner:
    def __init__(self, port: int = 5022):
        self.host = "127.0.0.1"  # Locked to local simulator only
        self.port = port
        self.tx_id = 0

    def _request(self, pdu: bytes) -> bytes:
        self.tx_id = (self.tx_id + 1) % 65535
        mbap = struct.pack(">HHHB", self.tx_id, 0, len(pdu) + 1, 1)
        with socket.create_connection((self.host, self.port), timeout=2.0) as s:
            s.sendall(mbap + pdu)
            hdr = s.recv(7)
            if len(hdr) < 7:
                raise ConnectionError("Connection closed (Remote Access is OFF)")
            _, _, length, _ = struct.unpack(">HHHB", hdr)
            return s.recv(length - 1)

    def read_coils(self, count: int = 4):
        resp = self._request(struct.pack(">BHH", 0x01, 0, count))
        byte_val = resp[2]
        return [(byte_val >> i) & 1 for i in range(count)]

    def read_holding_regs(self, count: int = 6):
        resp = self._request(struct.pack(">BHH", 0x03, 0, count))
        return list(struct.unpack(f">{count}H", resp[2:2 + count * 2]))

    def write_coil(self, addr: int, val: int) -> str:
        coil_val = 0xFF00 if val else 0x0000
        resp = self._request(struct.pack(">BHH", 0x05, addr, coil_val))
        if resp[0] & 0x80:
            return f"BLOCKED by Modbus IPS (Exception 0x{resp[1]:02X})"
        return f"OK -> Coil {addr} set to {val}"

    def write_register(self, addr: int, val: int) -> str:
        resp = self._request(struct.pack(">BHH", 0x06, addr, val & 0xFFFF))
        if resp[0] & 0x80:
            return f"BLOCKED by Modbus IPS (Exception 0x{resp[1]:02X})"
        return f"OK -> Holding Register {addr} (4000{addr+1}) set to {val}"


def print_scan(scanner: LocalModbusScanner):
    try:
        coils = scanner.read_coils(4)
        regs = scanner.read_holding_regs(6)
        print("\n--- RAW MODBUS TCP SCAN (127.0.0.1:%d) ---" % scanner.port)
        print("Coils (0x01):            " + "  ".join(f"C{i}={v}" for i, v in enumerate(coils)))
        print("Holding Registers (0x03):")
        for i, v in enumerate(regs):
            print(f"  HR {i} (4000{i+1}): {v:<6} (0x{v:04X})")
        print("------------------------------------------")
    except OSError as exc:
        print(f"\n[SCAN FAILED] {exc}")


def main():
    parser = argparse.ArgumentParser(description="Local Modbus TCP Scanner & Test Client (127.0.0.1)")
    parser.add_argument("--port", type=int, default=5022, help="Local port (5022=VSAT Bridge, 5021=Direct IDS)")
    args = parser.parse_args()

    scanner = LocalModbusScanner(port=args.port)
    print("============================================================")
    print(f" LOCAL MODBUS TCP SCANNER / TEST CONSOLE (127.0.0.1:{args.port})")
    print(" Commands:")
    print("   scan              -> Read raw Coils & Holding Registers")
    print("   watch             -> Live-poll raw registers (Ctrl+C to stop)")
    print("   wr <addr> <val>   -> Write Holding Register (e.g. wr 0 2500)")
    print("   wc <addr> <0|1>   -> Write Coil (e.g. wc 0 0)")
    print("   quit              -> Exit")
    print("============================================================")

    while True:
        try:
            line = input("\nmodbus-lab> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].lower()

        if cmd in ("quit", "exit", "q"):
            break
        elif cmd == "scan":
            print_scan(scanner)
        elif cmd == "watch":
            print("Live polling raw Modbus TCP data... (Press Ctrl+C to return to prompt)")
            try:
                while True:
                    print_scan(scanner)
                    time.sleep(1.0)
            except KeyboardInterrupt:
                print("\nStopped live poll.")
        elif cmd == "wr" and len(parts) == 3:
            try:
                print(scanner.write_register(int(parts[1]), int(parts[2])))
            except Exception as exc:
                print(f"[WRITE FAILED] {exc}")
        elif cmd == "wc" and len(parts) == 3:
            try:
                print(scanner.write_coil(int(parts[1]), int(parts[2])))
            except Exception as exc:
                print(f"[WRITE FAILED] {exc}")
        else:
            print("Unknown command. Use: scan | watch | wr <addr> <val> | wc <addr> <0|1> | quit")


if __name__ == "__main__":
    main()
