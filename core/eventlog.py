"""事件日志：界面日志表 + 按天 CSV（Excel 可直接打开）。"""

import csv
import os
import threading
import time
from collections import deque


class EventLog:
    FIELDS = ["时间", "级别", "料道", "RGB", "Lab", "订单号", "说明"]

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.memory = deque(maxlen=2000)
        self._path = None
        self._fp = None
        d = cfg.get("log", {}).get("dir", "logs")
        self.dir = d
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass

    def _open_for_today(self):
        day = time.strftime("%Y-%m-%d")
        path = os.path.join(self.dir, f"sort_{day}.csv")
        if path == self._path and self._fp:
            return
        if self._fp:
            try:
                self._fp.close()
            except Exception:
                pass
        new = not os.path.isfile(path)
        self._fp = open(path, "a", newline="", encoding="utf-8-sig")
        self._path = path
        if new:
            csv.writer(self._fp).writerow(self.FIELDS)
            self._fp.flush()

    def write(self, ev):
        """ev: {"ts","level","lane","rgb","lab","order_no","message"}"""
        rgb = ev.get("rgb") or (None, None, None)
        lab = ev.get("lab") or (None, None, None)
        row = [
            time.strftime("%H:%M:%S", time.localtime(ev.get("ts", time.time()))),
            ev.get("level", "INFO"),
            ev.get("lane") or "-",
            f"{rgb[0]},{rgb[1]},{rgb[2]}" if rgb[0] is not None else "-",
            f"{lab[0]},{lab[1]},{lab[2]}" if lab[0] is not None else "-",
            ev.get("order_no") or "-",
            ev.get("message", ""),
        ]
        with self.lock:
            self.memory.append(row)
            if self.cfg.get("log", {}).get("csv", True):
                try:
                    self._open_for_today()
                    csv.writer(self._fp).writerow(row)
                    self._fp.flush()
                except Exception:
                    pass
        return row
