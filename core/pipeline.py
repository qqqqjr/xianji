"""业务流程：收到「哪个口来料」→ 量出纱的 RGB / Lab → 回传给其他程序。

不做颜色分类（不需要颜色名，也不会有"未识别到颜色"）：
只要画面里框到纱，就统计出它的 RGB 和 Lab 直接返回；颜色配订单是别的程序的事。

线程模型：一个采集线程（读帧 + 识别 + 取口号）。
"""

import threading
import time
from statistics import median

from .api_client import OrderApi  # noqa: F401  （保留模块，当前流程未使用）
from .defect import DefectInspector
from .link import OrderLink
from .modbus_rtu import ModbusRtuError, ModbusRtuMaster
from .vision import ColorLibrary, Detector, bgr_to_lab, draw_overlay


class JobRunner(threading.Thread):
    def __init__(self, cfg, camera, log, on_event=None):
        super().__init__(daemon=True, name="runner")
        self.cfg = cfg
        self.camera = camera
        self.log = log
        self.on_event = on_event or (lambda ev: None)

        self.library = ColorLibrary(cfg.get("colors", []))
        self.detector = Detector(cfg, self.library)
        self.defect = DefectInspector(cfg)
        self.link = OrderLink(cfg)
        self.plc = None
        self.plc_error = ""

        self.stop_event = threading.Event()

        self._lock = threading.Lock()
        self._frame = None
        self._det = None
        self._seq = 0
        self._bg_request = False
        self._warmup = 0

        self.trigger_count = 0
        self.last_result = None
        self.last_flag = 0
        self.last_flags = []
        self._collect = None
        self._last_poll = 0.0
        self._manual = False
        self.error = ""

    # ================= 生命周期 =================
    def start(self):
        mode = self.cfg["link"]["inbound"].get("mode", "http_server")
        if mode == "rtu":
            self.connect_plc()
        ok, msg = self.link.start_inbound()
        self._emit("INFO" if ok else "ERROR", f"对接就绪：{msg}")
        super().start()

    def stop(self):
        self.stop_event.set()
        self.link.stop()
        self.disconnect_plc()

    def link_status(self):
        return self.link.status_text()

    # ================= PLC（串口备用） =================
    def connect_plc(self):
        self.disconnect_plc()
        p = self.cfg["plc"]
        try:
            self.plc = ModbusRtuMaster(
                p["port"], p["baud"], p.get("bytesize", 8), p.get("parity", "N"),
                p.get("stopbits", 1), p.get("slave_id", 1), p.get("timeout_s", 0.3),
            )
            self.plc.open()
            self.plc_error = ""
            self._emit("INFO", f"串口已连接：{p['port']} {p['baud']}-{p.get('bytesize', 8)}-"
                               f"{p.get('parity', 'N')}-{p.get('stopbits', 1)} 站号{p.get('slave_id')}")
            return True
        except Exception as e:
            self.plc_error = str(e)
            self.plc = None
            msg = f"串口连接失败（{p['port']}）：{e}"
            if "PermissionError" in type(e).__name__ or "拒绝访问" in str(e):
                msg += "　→ 串口被别的程序占用，关掉它或换 COM 口"
            self._emit("ERROR", msg)
            return False

    def disconnect_plc(self):
        if self.plc is not None:
            try:
                self.plc.close()
            except Exception:
                pass
            self.plc = None

    def plc_status(self):
        if self.plc is None:
            return f"未连接 {self.plc_error}".strip()
        return self.plc.stats_text()

    # ================= 对外接口 =================
    def latest(self):
        with self._lock:
            return self._frame, self._det, self._seq

    def request_background(self):
        self._bg_request = True

    def trigger_now(self):
        self._manual = True

    # ================= 事件 =================
    def _emit(self, level, message, lane=None, rgb=None, lab=None, order_no=None, defect=None):
        ev = {"ts": time.time(), "level": level, "lane": lane, "rgb": rgb,
              "lab": lab, "order_no": order_no, "defect": defect, "message": message}
        self.log.write(ev)
        self.on_event(ev)

    # ================= 主循环 =================
    def run(self):
        poll_s = max(20, int(self.cfg["link"]["inbound"].get("poll_ms", 100) or 100)) / 1000.0
        while not self.stop_event.is_set():
            ok, frame = self.camera.read()
            if not ok or frame is None:
                self.error = "读取画面失败"
                time.sleep(0.05)
                continue
            self.error = ""
            now = time.time()
            self._warmup += 1

            if self._bg_request:
                self._bg_request = False
                self.detector.capture_from_frame(frame)
                self._emit("INFO", "已采集空带背景")
            elif self._warmup == 30 and self.cfg["vision"].get("auto_capture_bg", True) \
                    and not self.detector.bg_ready:
                self.detector.capture_from_frame(frame)
                self._emit("INFO", "已自动采集空带背景（启动预热 30 帧）")

            det = self.detector.process(frame)
            if self._collect is not None:
                self._collect_step(det, now, frame)

            text = self._hud_text(det)
            annotated = draw_overlay(frame, det, None, text)
            with self._lock:
                self._frame = annotated
                self._det = det
                self._seq += 1

            if now - self._last_poll >= poll_s:
                self._last_poll = now
                self._poll_source(now)

            if self._manual:
                self._manual = False
                self._begin_collect(now, 0, {})

    def _hud_text(self, det):
        parts = []
        if not det["bg_ready"]:
            parts.append("NO BACKGROUND - capture empty belt first")
        elif det.get("state") == "DARK":
            parts.append("TOO DARK - need light")
        elif det["found"]:
            r, g, b = det["rgb"]
            parts.append(f"R{r} G{g} B{b}")
        else:
            parts.append("empty")
        parts.append(f"TRIG {self.trigger_count}")
        lr = self.last_result
        if lr and lr.get("rgb"):
            r, g, b = lr["rgb"]
            parts.append(f"LAST R{r} G{g} B{b}  LANE {lr.get('lane') or '-'}")
        return "   |   ".join(parts)

    # ================= 取料源（哪个口来料） =================
    def _poll_source(self, now):
        mode = self.cfg["link"]["inbound"].get("mode", "http_server")
        if mode == "rtu":
            self._poll_rtu(now)
        elif mode == "manual":
            return
        else:
            if self._collect is not None:      # 上一团还在量，先别取新的
                return
            item = self.link.take()
            if item:
                self._trigger(now, item["lane_index"], item)

    def _poll_rtu(self, now):
        if self.plc is None:
            return
        t = self.cfg["plc"]["trigger"]
        lane_mode = t.get("lane_mode", "shared")
        n = max(1, int(t.get("lane_count", 4))) if lane_mode == "separate" else 1
        addr = int(t.get("address", 0))
        try:
            values = self.plc.read_registers(addr, n)
            self.plc_error = ""
        except (ModbusRtuError, OSError) as e:
            self.plc_error = str(e)
            return
        if not values:
            return

        if lane_mode == "separate":
            prev = self.last_flags
            for i, v in enumerate(values):
                old = prev[i] if i < len(prev) else 0
                if v > 0 and old == 0:
                    self._trigger(now, i)
                    break
            self.last_flags = list(values)
            return

        v = values[0]
        if lane_mode == "single":
            if v > 0 and self.last_flag == 0:
                self._trigger(now, int(v) - 1)
            self.last_flag = v
            return

        if t.get("mode", "flag") == "counter":
            if self.last_flag and v != self.last_flag:
                self._trigger(now, 0)
            self.last_flag = v
        else:
            if v > 0 and self.last_flag == 0:
                self._trigger(now, 0)
            self.last_flag = v

    def _trigger(self, now, lane_index=0, item=None):
        self.trigger_count += 1
        self._begin_collect(now, lane_index, item)

    # ================= 量色（多帧中位数） =================
    def _begin_collect(self, now, lane_index=0, item=None):
        if self._collect is not None:      # 上一团还没量完，先处理完再说
            return
        v = self.cfg["vision"]
        item = item or {}
        self._collect = {
            "votes": [],
            "deadline": now + max(0.1, float(v.get("collect_ms", 1500)) / 1000.0),
            "lane": self._lane_name(lane_index),
            "lane_index": lane_index,
            "order_no": item.get("order_no"),
            "t0": now,
        }

    def _lane_name(self, index=0):
        t = self.cfg["plc"]["trigger"]
        mode = self.cfg["link"]["inbound"].get("mode", "http_server")
        if mode == "rtu" and t.get("lane_mode", "shared") == "shared":
            return t.get("lane") or "1号料道"
        names = t.get("lane_names") or []
        if index < len(names):
            return names[index]
        return f"{index + 1}号料道"

    def _collect_step(self, det, now, frame=None):
        c = self._collect
        if det["found"]:
            c["votes"].append((det["rgb"], det.get("lab")))
            # 留一帧原图给缺陷检测用（必须在 draw_overlay 之前拷）
            if self.defect.enabled and frame is not None:
                c["frame"] = frame.copy()
        need = int(self.cfg["vision"].get("vote_frames", 3))
        if len(c["votes"]) >= need or now >= c["deadline"]:
            self._finalize_collect(now)

    def _finalize_collect(self, now):
        c = self._collect
        self._collect = None
        votes = c["votes"]
        lane = c["lane"]
        lane_index = c.get("lane_index", 0)
        order_no = c.get("order_no")

        rgb, lab = None, None
        if votes:
            rgb = tuple(int(round(median([v[0][i] for v in votes]))) for i in range(3))
            lab = bgr_to_lab((rgb[2], rgb[1], rgb[0]))
            lab = (round(float(lab[0]), 2), round(float(lab[1]), 2), round(float(lab[2]), 2))

        # 缺陷检测（在识别之后、回传之前，约 100~200ms）
        dres = None
        if self.defect.enabled:
            dres = self.defect.inspect(c.get("frame"), self.cfg["vision"]["roi"])

        ok, msg = self._report(lane_index, lane, rgb, lab, order_no, dres)
        if rgb is None:
            txt = f"{lane} 没框到纱（可能纱没进检测区/画面太暗）"
            self._emit("WARN", f"{txt} → 回传 {msg}", lane=lane, order_no=order_no)
        else:
            txt = f"{lane} RGB{rgb} Lab({lab[0]:.0f},{lab[1]:.1f},{lab[2]:.1f})（{len(votes)}帧）"
            if dres is not None:
                txt += "｜" + self.defect.summary(dres)
            level = "INFO"
            if dres and dres.get("judgment") == "FAIL":
                level = "WARN"
            if ok:
                self._emit(level, f"{txt} → 回传 {msg}", lane=lane, rgb=rgb, lab=lab,
                           order_no=order_no, defect=dres)
            else:
                self._emit("ERROR", f"{txt}，但回传失败：{msg}", lane=lane, rgb=rgb, lab=lab,
                           order_no=order_no, defect=dres)
        self.last_result = {"ts": now, "lane": lane, "rgb": rgb, "lab": lab,
                            "order_no": order_no, "defect": dres}

    def _report(self, lane_index, lane_name, rgb, lab, order_no, defect=None):
        mode = self.cfg["link"]["inbound"].get("mode", "http_server")
        if mode == "rtu":
            return self._write_result(lane_index)
        return self.link.send_result(lane_index, lane_name, rgb, lab, order_no, defect)

    def _write_result(self, lane_index):
        """串口备用模式：只回写料道号（RGB 没法塞进寄存器）。"""
        rw = self.cfg["plc"].get("result_write", {})
        if not rw.get("enabled"):
            return True, "回写未启用（只记录）"
        if self.plc is None:
            return False, "串口未连接"
        lane_val = int(lane_index) + 1
        try:
            if rw.get("lane_address") is not None:
                self.plc.write_register(int(rw["lane_address"]), lane_val)
            return True, f"料道{lane_val}"
        except Exception as e:
            return False, str(e)
