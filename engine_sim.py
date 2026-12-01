"""
Virtual Marine Engine ECU (Local Simulator)
Simulates RPM, Coolant Temp, Oil Pressure (PSI), Fuel Pressure (PSI),
and Engine Running / Engine Fault alarm states.
"""
import argparse
import socket
import struct
import threading
import time

PGN_TSC1 = 0x0000  # Speed Command
PGN_EEC1 = 0xF004  # RPM
PGN_ET1 = 0xFEEE   # Coolant Temp
PGN_EFL = 0xFEEF   # Oil & Fuel Pressure

MAX_SAFE_RPM = 2200.0


def encode_frame(pgn: int, src_addr: int, data: bytes) -> bytes:
    can_id = (0x03 << 26) | ((pgn & 0x3FFFF) << 8) | (src_addr & 0xFF)
    return struct.pack(">I8s", can_id, data.ljust(8, b"\xFF")[:8])


def decode_frame(raw: bytes):
    can_id, data = struct.unpack(">I8s", raw[:12])
    return (can_id >> 8) & 0x3FFFF, can_id & 0xFF, data


class EngineState:
    def __init__(self, on_trip=None):
        self.lock = threading.Lock()
        self.running = True
        self.tripped = False
        self.fault = False
        self.fault_reason = ""
        self.target_rpm = 1200.0
        self.current_rpm = 1200.0
        self.coolant_temp_c = 82.0
        self.oil_pressure_psi = 58.0
        self.fuel_pressure_psi = 64.0
        self.on_trip = on_trip

    def reset(self):
        with self.lock:
            self.running = True
            self.tripped = False
            self.fault = False
            self.fault_reason = ""
            self.target_rpm = 1200.0
            self.current_rpm = 1200.0
            self.coolant_temp_c = 82.0
            self.oil_pressure_psi = 58.0
            self.fuel_pressure_psi = 64.0

    def snapshot(self) -> dict:
        with self.lock:
            state = "FAULT" if (self.tripped or self.fault) else ("RUNNING" if self.running else "STOPPED")
            return {
                "state": state,
                "running": self.running and not self.tripped,
                "tripped": self.tripped,
                "fault": self.fault or self.tripped,
                "fault_reason": self.fault_reason,
                "target_rpm": round(self.target_rpm, 1),
                "current_rpm": round(self.current_rpm, 1),
                "coolant_temp_c": round(self.coolant_temp_c, 1),
                "oil_pressure_psi": round(self.oil_pressure_psi, 1),
                "fuel_pressure_psi": round(self.fuel_pressure_psi, 1),
                "max_safe_rpm": MAX_SAFE_RPM,
            }


def run_engine(listen_port: int, gateway_port: int, state: EngineState = None,
               stop_event: threading.Event = None, quiet: bool = False):
    if state is None:
        state = EngineState()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", listen_port))
    sock.settimeout(0.2)

    if not quiet:
        print(f"[ENGINE ECU] Listening on UDP 127.0.0.1:{listen_port}")

    last_tx = 0.0
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                raw, _ = sock.recvfrom(64)
                if len(raw) >= 12:
                    pgn, _, data = decode_frame(raw)
                    if pgn == PGN_TSC1:
                        mode = data[0] & 0x03
                        req_rpm = struct.unpack("<H", data[1:3])[0] * 0.125
                        with state.lock:
                            if mode == 0:
                                state.running = False
                                state.target_rpm = 0.0
                            elif not state.tripped:
                                state.running = True
                                state.target_rpm = req_rpm
            except socket.timeout:
                pass

            trip_triggered = False
            with state.lock:
                if state.tripped or not state.running:
                    state.current_rpm = max(0.0, state.current_rpm - 140.0)
                    state.coolant_temp_c = max(40.0, state.coolant_temp_c - 0.3)
                    state.oil_pressure_psi = max(0.0, state.oil_pressure_psi - 6.0)
                    state.fuel_pressure_psi = max(0.0, state.fuel_pressure_psi - 7.0)
                else:
                    delta = state.target_rpm - state.current_rpm
                    state.current_rpm += max(-180.0, min(180.0, delta * 0.4))
                    state.coolant_temp_c = min(115.0, 72.0 + (state.current_rpm / 100.0) * 1.1)
                    # Realistic oil/fuel pressure scaling with RPM
                    target_oil = min(85.0, 22.0 + (state.current_rpm / 100.0) * 3.0)
                    target_fuel = min(90.0, 34.0 + (state.current_rpm / 100.0) * 2.5)
                    state.oil_pressure_psi += (target_oil - state.oil_pressure_psi) * 0.35
                    state.fuel_pressure_psi += (target_fuel - state.fuel_pressure_psi) * 0.35

                if state.current_rpm > MAX_SAFE_RPM and not state.tripped:
                    state.tripped = True
                    state.fault = True
                    state.running = False
                    state.fault_reason = f"OVERSPEED TRIP ({state.current_rpm:.0f} RPM)"
                    trip_triggered = True
                    trip_rpm = state.current_rpm

            if trip_triggered:
                if not quiet:
                    print(f"\n[!!! OVERSPEED TRIP !!!] RPM reached {trip_rpm:.1f}. Engine shut down.\n")
                if state.on_trip:
                    state.on_trip(trip_rpm)

            now = time.time()
            if now - last_tx >= 0.4:
                last_tx = now
                with state.lock:
                    cur_rpm = state.current_rpm
                    cur_temp = state.coolant_temp_c
                    cur_oil = state.oil_pressure_psi
                    cur_fuel = state.fuel_pressure_psi
                    is_fault = 1 if (state.fault or state.tripped) else 0
                    is_run = 1 if (state.running and not state.tripped) else 0

                rpm_encoded = int(max(0, min(8000, cur_rpm)) / 0.125)
                sock.sendto(
                    encode_frame(PGN_EEC1, 0x00, b"\xFF\xFF\xFF" + struct.pack("<H", rpm_encoded) + b"\xFF\xFF\xFF"),
                    ("127.0.0.1", gateway_port),
                )

                temp_byte = int(max(0, min(250, cur_temp + 40)))
                sock.sendto(
                    encode_frame(PGN_ET1, 0x00, bytes([temp_byte]) + b"\xFF" * 7),
                    ("127.0.0.1", gateway_port),
                )

                # Pack Oil PSI, Fuel PSI, Run bit, Fault bit
                efl_data = bytes([
                    int(max(0, min(255, cur_fuel))),
                    0xFF,
                    0xFF,
                    int(max(0, min(255, cur_oil))),
                    is_run,
                    is_fault,
                    0xFF,
                    0xFF,
                ])
                sock.sendto(encode_frame(PGN_EFL, 0x00, efl_data), ("127.0.0.1", gateway_port))
    finally:
        sock.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Virtual Marine Engine ECU")
    parser.add_argument("--listen-port", type=int, default=50000)
    parser.add_argument("--gateway-port", type=int, default=50001)
    args = parser.parse_args()
    try:
        run_engine(args.listen_port, args.gateway_port)
    except KeyboardInterrupt:
        print("\n[ENGINE ECU] Stopped.")
