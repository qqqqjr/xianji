"""Modbus RTU 主站（pyserial），通讯参数 19200 / 8 / N / 1。

寄存器地址按 H320 起算（0x320 = 800 十进制），具体布局在 config.json 的 plc_map 里配。
只实现上位机用得到的几个功能码：01 读线圈、03 读保持寄存器、05 写线圈、06 写寄存器、16 写多个寄存器。
"""

import struct
import threading
import time

try:
    import serial
except ImportError:          # 没装 pyserial 也不影响程序启动，只是 RTU 用不了
    serial = None


def crc16(data):
    """Modbus CRC16（多项式 0xA001，初值 0xFFFF）。"""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def with_crc(frame):
    c = crc16(frame)
    return bytes(frame) + bytes((c & 0xFF, (c >> 8) & 0xFF))


class ModbusRtuError(Exception):
    pass


class ModbusRtuMaster:
    def __init__(self, port, baud=19200, bytesize=8, parity="N", stopbits=1,
                 slave_id=1, timeout=0.3, inter_frame_s=0.02):
        self.port = str(port)
        self.baud = int(baud)
        self.bytesize = int(bytesize)
        self.parity = str(parity).upper()
        self.stopbits = int(stopbits)
        self.slave_id = int(slave_id)
        self.timeout = float(timeout)
        self.inter_frame_s = float(inter_frame_s)
        self.ser = None
        self.lock = threading.Lock()
        self.last_error = ""
        self.ok_count = 0
        self.err_count = 0

    # ---------------- 连接 ----------------
    def open(self):
        if serial is None:
            raise ModbusRtuError("未安装 pyserial（pip install pyserial）")
        self.close()
        self.ser = serial.Serial(
            port=self.port, baudrate=self.baud, bytesize=self.bytesize,
            parity=self.parity, stopbits=self.stopbits,
            timeout=self.timeout, write_timeout=self.timeout,
        )
        self.ser.reset_input_buffer()
        return True

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None

    @property
    def connected(self):
        return self.ser is not None and self.ser.is_open

    # ---------------- 收发 ----------------
    def _read(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.ser.read(n - len(buf))
            if not chunk:
                raise ModbusRtuError(f"超时：只收到 {len(buf)}/{n} 字节")
            buf += chunk
        return buf

    def _transact(self, pdu):
        frame = with_crc(bytes([self.slave_id]) + pdu)
        try:
            self.ser.reset_input_buffer()
        except Exception:
            pass
        self.ser.write(frame)
        time.sleep(self.inter_frame_s)

        hdr = self._read(2)
        if hdr[0] != self.slave_id:
            raise ModbusRtuError(f"从站地址不符：收到 {hdr[0]}，期望 {self.slave_id}")
        fc = hdr[1]
        if fc & 0x80:
            body = self._read(3)
            code = body[0]
            raise ModbusRtuError(f"从站异常响应，异常码 {code:#04x}")

        if fc in (1, 2, 3, 4):
            bc = self._read(1)[0]
            data = self._read(bc + 2)
            payload, crc = data[:bc], data[bc:]
            whole = bytes([hdr[0], hdr[1], bc]) + data
        else:
            rest = self._read(6)
            payload = rest[:4]
            crc = rest[4:]
            whole = bytes([hdr[0], hdr[1]]) + rest

        if with_crc(whole[:-2])[-2:] != crc:
            raise ModbusRtuError("CRC 校验失败")
        return payload

    def _call(self, pdu, retries=1):
        if not self.connected:
            self.open()
        last = None
        for _ in range(retries + 1):
            with self.lock:
                try:
                    r = self._transact(pdu)
                    self.ok_count += 1
                    self.last_error = ""
                    return r
                except (ModbusRtuError, OSError) as e:
                    last = e
                    self.err_count += 1
                    self.last_error = str(e)
                    try:
                        self.close()
                        self.open()
                    except Exception:
                        pass
        raise ModbusRtuError(str(last))

    # ---------------- 功能码 ----------------
    def read_coils(self, address, count):
        payload = self._call(struct.pack(">BHH", 1, int(address), int(count)))
        bits = []
        for byte in payload:
            for i in range(8):
                bits.append((byte >> i) & 1)
        return bits[:count]

    def read_registers(self, address, count):
        payload = self._call(struct.pack(">BHH", 3, int(address), int(count)))
        return list(struct.unpack(">" + "H" * (len(payload) // 2), payload[:len(payload) // 2 * 2]))

    def write_coil(self, address, on=True):
        self._call(struct.pack(">BHH", 5, int(address), 0xFF00 if on else 0x0000))
        return True

    def write_register(self, address, value):
        self._call(struct.pack(">BHH", 6, int(address), int(value) & 0xFFFF))
        return True

    def write_registers(self, address, values):
        vals = [int(v) & 0xFFFF for v in values]
        pdu = struct.pack(">BHHB", 16, int(address), len(vals), len(vals) * 2)
        pdu += struct.pack(">" + "H" * len(vals), *vals)
        self._call(pdu)
        return True

    def stats_text(self):
        state = "已连接" if self.connected else "未连接"
        extra = f" | {self.last_error}" if self.last_error else ""
        return f"RTU {self.port} {self.baud}-{self.bytesize}-{self.parity}-{self.stopbits} {state} " \
               f"OK{self.ok_count}/ERR{self.err_count}{extra}"
