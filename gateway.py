"""
Modbus TCP <-> Engine ECU Protocol Gateway
Polls PLC over Modbus TCP and mirrors live RPM, Coolant, Oil PSI, Fuel PSI,
and Fault status back into PLC registers.
"""
import argparse
import socket
import struct
import threading
import time

PGN_TSC1 = 0x0000
PGN_EEC1 = 0xF004
PGN_ET1 = 0xFEEE
PGN_EFL = 0xFEEF

SAFE_MIN_RPM = 600
SAFE_MAX_RPM = 1800
MAX_STEP_PER_CYCLE = 200


class ModbusClient:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.tx_id = 0

    def _request(self, pdu: bytes) -> bytes:
        self.tx_id = (self.tx_id + 1) % 65535
        mbap = struct.pack(">HHHB", self.tx_id, 0, len(pdu) + 1, 1)
        with socket.create_connection((self.host, self.port), timeout=2.0) as s:
            s.sendall(mbap + pdu)
            hdr = s.recv(7)
            if len(hdr) < 7:
                raise ConnectionError("Incomplete MBAP header")
            _, _, length, _ = struct.unpack(">HHHB", hdr)
            return s.recv(length - 1)

    def read_coil(self, addr: int) -> int:
        resp = self._request(struct.pack(">BHH", 0x01, addr, 1))
        return resp[2] & 0x01

    def write_coil(self, addr: int, val: int) -> bytes:
        coil_val = 0xFF00 if val else 0x0000
        return self._request(struct.pack(">BHH", 0x05, addr, coil_val))

    def read_holding_reg(self, addr: int) -> int:
        resp = self._request(struct.pack(">BHH", 0x03, addr, 1))
        return struct.unpack(">H", resp[2:4])[0]

    def write_holding_reg(self, addr: int, value: int) -> bytes:
        return self._request(struct.pack(">BHH", 0x06, addr, int(value) & 0xFFFF))


def encode_frame(pgn: int, src: int, data: bytes) -> bytes:
    can_id = (0x03 << 26) | ((pgn & 0x3FFFF) << 8) | (src & 0xFF)
    return struct.pack(">I8s", can_id, data.ljust(8, b"\xFF")[:8])


def decode_frame(raw: bytes):
    can_id, data = struct.unpack(">I8s", raw[:12])
    return (can_id >> 8) & 0x3FFFF, can_id & 0xFF, data


class GatewayState:
    def __init__(self, hardened: bool = False, on_event=None):
        self.lock = threading.Lock()
        self.hardened = hardened
        self.last_sent_rpm = 1200
        self.last_plc_rpm = 1200
        self.on_event = on_event

    def set_hardened(self, enabled: bool):
        with self.lock:
            self.hardened = enabled
        if self.on_event:
            mode = "HARDENED (Bounds + Rate Clamping)" if enabled else "UNHARDENED (Pass-Through)"
            self.on_event("gateway", "INFO", f"Gateway mode set to {mode}")

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "hardened": self.hardened,
                "last_plc_rpm": self.last_plc_rpm,
                "last_sent_rpm": self.last_sent_rpm,
                "safe_max_rpm": SAFE_MAX_RPM,
            }


def run_gateway(plc_host: str, plc_port: int, engine_port: int, listen_port: int,
                hardened: bool = False, state: GatewayState = None,
                stop_event: threading.Event = None, quiet: bool = False):
    if state is None:
        state = GatewayState(hardened=hardened)

    client = ModbusClient(plc_host, plc_port)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    udp.bind(("127.0.0.1", listen_port))
    udp.settimeout(0.1)

    last_clamp_alert = 0.0
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                run_cmd = client.read_coil(0)
                plc_rpm = client.read_holding_reg(0)

                with state.lock:
                    is_hardened = state.hardened
                    prev_sent = state.last_sent_rpm
                    state.last_plc_rpm = plc_rpm

                target_rpm = plc_rpm
                if is_hardened:
                    if target_rpm > SAFE_MAX_RPM or target_rpm < SAFE_MIN_RPM:
                        clamped = max(SAFE_MIN_RPM, min(SAFE_MAX_RPM, target_rpm))
                        if time.time() - last_clamp_alert > 3.0:
                            last_clamp_alert = time.time()
                            msg = f"Clamped out-of-bounds PLC RPM {target_rpm} -> {clamped}"
                            if state.on_event:
                                state.on_event("gateway", "WARNING", msg)
                        target_rpm = clamped
                    delta = target_rpm - prev_sent
                    if abs(delta) > MAX_STEP_PER_CYCLE:
                        target_rpm = prev_sent + (MAX_STEP_PER_CYCLE if delta > 0 else -MAX_STEP_PER_CYCLE)

                with state.lock:
                    state.last_sent_rpm = target_rpm

                mode_byte = 0x01 if run_cmd else 0x00
                rpm_raw = int(target_rpm / 0.125)
                tsc1_payload = bytes([mode_byte]) + struct.pack("<H", rpm_raw) + b"\xFF" * 5
                udp.sendto(encode_frame(PGN_TSC1, 0x03, tsc1_payload), ("127.0.0.1", engine_port))

                while True:
                    try:
                        raw, _ = udp.recvfrom(64)
                        pgn, _, data = decode_frame(raw)
                        if pgn == PGN_EEC1:
                            live_rpm = int(struct.unpack("<H", data[3:5])[0] * 0.125)
                            client.write_holding_reg(1, live_rpm)
                        elif pgn == PGN_ET1:
                            live_temp = max(0, data[0] - 40)
                            client.write_holding_reg(2, live_temp)
                        elif pgn == PGN_EFL:
                            fuel_psi = data[0]
                            oil_psi = data[3]
                            fault_bit = data[5]
                            client.write_holding_reg(3, oil_psi)
                            client.write_holding_reg(4, fuel_psi)
                            client.write_coil(1, fault_bit)
                    except socket.timeout:
                        break
            except OSError:
                pass

            time.sleep(0.4)
    finally:
        udp.close()
