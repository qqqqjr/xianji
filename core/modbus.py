"""Modbus TCP 客户端（只用标准库 socket 实现，不依赖 pymodbus）。

支持功能码 03（读保持寄存器）、05（写单个线圈）、06（写单个寄存器）、
16（写多个寄存器）。地址表确定后，只需要改 config.json 里的 modbus 段。

另外提供 MockPlc：PLC 未接好时先跑模拟，指令只写日志。
"""

import socket
import struct
import threading
import time


class ModbusError(Exception):
    pass


class ModbusTcpClient:
    def __init__(self, host, port=502, unit_id=1, timeout=0.6):
        self.host = host
        self.port = int(port)
        self.unit_id = int(unit_id)
        self.timeout = float(timeout)
        self._sock = None
        self._tid = 0
        self._lock = threading.Lock()

    # ---------------- 连接管理 ----------------
    def connect(self):
        with self._lock:
            self._connect_locked()
        return True

    def _connect_locked(self):
        if self._sock is not None:
            return
        if not self.host:
            raise ModbusError("Modbus IP 未配置")
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        s.settimeout(self.timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = s

    def close(self):
        with self._lock:
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None

    @property
    def connected(self):
        return self._sock is not None

    # ---------------- 协议收发 ----------------
    def _request_locked(self, pdu):
        self._tid = (self._tid + 1) & 0xFFFF
        header = struct.pack(">HHHB", self._tid, 0, len(pdu) + 1, self.unit_id)
        self._sock.sendall(header + pdu)

        head = self._recv_exact(7)
        _tid, _pid, length, _uid = struct.unpack(">HHHB", head)
        body = self._recv_exact(length - 1)
        func = body[0]
        if func & 0x80:
            code = body[1] if len(body) > 1 else -1
            raise ModbusError(f"PLC 返回异常码 {code:#04x}（功能码 {func & 0x7F}）")
        return body

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))
            if not chunk:
                raise ModbusError("连接被对端关闭")
            buf += chunk
        return buf

    def _call(self, pdu):
        """带一次自动重连的调用。"""
        with self._lock:
            try:
                self._connect_locked()
                return self._request_locked(pdu)
            except (OSError, ModbusError):
                try:
                    if self._sock is not None:
                        self._sock.close()
                except Exception:
                    pass
                self._sock = None
                self._connect_locked()
                return self._request_locked(pdu)

    # ---------------- 功能码封装 ----------------
    def read_registers(self, address, count):
        body = self._call(struct.pack(">BHH", 3, int(address), int(count)))
        n = body[1]
        data = body[2:2 + n]
        return list(struct.unpack(">" + "H" * (len(data) // 2), data))

    def write_register(self, address, value):
        self._call(struct.pack(">BHH", 6, int(address), int(value) & 0xFFFF))
        return True

    def write_coil(self, address, on=True):
        self._call(struct.pack(">BHH", 5, int(address), 0xFF00 if on else 0x0000))
        return True

    def write_registers(self, address, values):
        vals = [int(v) & 0xFFFF for v in values]
        pdu = struct.pack(">BHHB", 16, int(address), len(vals), len(vals) * 2)
        pdu += struct.pack(">" + "H" * len(vals), *vals)
        self._call(pdu)
        return True


class MockPlc:
    """PLC 没接时使用：只记录指令，行为与真实接口一致。"""

    def __init__(self):
        self.sent = []

    def connect(self):
        return True

    def close(self):
        pass

    @property
    def connected(self):
        return True

    def write_register(self, address, value):
        self.sent.append(f"FC06 addr={address} val={value}")
        return True

    def write_coil(self, address, on=True):
        self.sent.append(f"FC05 addr={address} val={1 if on else 0}")
        return True

    def write_registers(self, address, values):
        self.sent.append(f"FC16 addr={address} vals={list(values)}")
        return True

    def read_registers(self, address, count):
        return [0] * int(count)


class PlcController:
    """把"打开第 N 号通道"翻译成具体报文，报文格式由 config.modbus 决定。"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.last_error = ""
        self._build()

    def _build(self):
        mb = self.cfg["modbus"]
        self.mode = mb["mode"]
        if self.mode == "tcp" and mb.get("host"):
            self.client = ModbusTcpClient(
                mb["host"], mb.get("port", 502), mb.get("unit_id", 1), mb.get("timeout_s", 0.6)
            )
        else:
            self.client = MockPlc()
            if self.mode == "tcp":
                self.last_error = "IP 未配置，已退回模拟模式"
        self.cmd = mb["open_cmd"]

    def apply(self, cfg=None):
        if cfg is not None:
            self.cfg = cfg
        with self.lock:
            try:
                self.client.close()
            except Exception:
                pass
            self._build()

    @property
    def is_mock(self):
        return isinstance(self.client, MockPlc)

    def start(self):
        with self.lock:
            try:
                self.client.connect()
                self.last_error = ""
                return True
            except Exception as e:
                self.last_error = str(e)
                return False

    def stop(self):
        self.client.close()

    def open_channel(self, ch):
        """向下游 PLC 发送"打开第 ch 号通道"。返回 (ok, 说明)。"""
        fn = int(self.cmd.get("function", 6))
        addr = int(self.cmd.get("address", 0))
        mode = self.cmd.get("value_mode", "channel_number")
        base = int(self.cmd.get("base", 1))
        with self.lock:
            try:
                if mode == "bitmask":
                    bits = 1 << (int(ch) - 1)
                    words = [bits & 0xFFFF, (bits >> 16) & 0xFFFF]
                    self.client.write_registers(addr, words)
                    return True, f"FC16 addr={addr} words={words}"
                if mode == "coil_index" or fn == 5:
                    a = addr + int(ch) - base
                    self.client.write_coil(a, True)
                    return True, f"FC05 addr={a}"
                value = int(ch) - base + 1
                if fn == 16:
                    self.client.write_registers(addr, [value])
                    return True, f"FC16 addr={addr} val={value}"
                self.client.write_register(addr, value)
                return True, f"FC06 addr={addr} val={value}"
            except Exception as e:
                self.last_error = str(e)
                return False, f"发送失败：{e}"

    def write_no_channel(self):
        """通道不足时按配置写"无效值"，让 PLC 保持全关。"""
        val = self.cmd.get("no_channel_value", None)
        if val is None:
            return True, "未配置无效值，跳过"
        with self.lock:
            try:
                self.client.write_register(int(self.cmd.get("address", 0)), int(val))
                return True, f"FC06 addr={self.cmd.get('address')} val={val}"
            except Exception as e:
                self.last_error = str(e)
                return False, f"发送失败：{e}"

    def read_release_signals(self):
        """读取下游 PLC 的"通道已清空"信号，返回已清空的通道号列表。"""
        rr = self.cfg["modbus"].get("release_read", {})
        if not rr.get("enabled"):
            return []
        n = int(self.cfg["channels"]["count"])
        with self.lock:
            try:
                values = self.client.read_registers(int(rr.get("address", 0)), int(rr.get("count", n)))
            except Exception as e:
                self.last_error = str(e)
                return []
        released = []
        if rr.get("bit_mode"):
            for i in range(n):
                word = values[i // 16] if i // 16 < len(values) else 0
                if word & (1 << (i % 16)):
                    released.append(i + 1)
        else:
            for i, v in enumerate(values[:n]):
                if v:
                    released.append(i + 1)
        return released

    def status_text(self):
        kind = "模拟" if self.is_mock else ("已连接" if self.client.connected else "未连接")
        extra = f" | {self.last_error}" if self.last_error else ""
        return f"{self.mode.upper()} / {kind}{extra}"
