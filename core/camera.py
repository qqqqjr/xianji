"""USB(UVC) 相机采集。用 OpenCV + DirectShow，商家给的 AMCap 只是预览工具，不是 SDK。"""

import threading
import time

import cv2

BACKENDS = {
    "dshow": cv2.CAP_DSHOW,
    "msmf": cv2.CAP_MSMF,
    "any": cv2.CAP_ANY,
}

# 图像调节项（对应 DirectShow 的 IAMVideoProcAmp）
CONTROLS = {
    "brightness": cv2.CAP_PROP_BRIGHTNESS,
    "contrast": cv2.CAP_PROP_CONTRAST,
    "saturation": cv2.CAP_PROP_SATURATION,
    "gain": cv2.CAP_PROP_GAIN,
}


class Camera:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cap = None
        self.lock = threading.Lock()
        self.error = ""
        self.fps = 0.0
        self._last_ts = 0.0
        self._frame_count = 0
        self.auto_brightness = 0.0
        self.auto_exposure_value = None

    @property
    def opened(self):
        return self.cap is not None and self.cap.isOpened()

    def open(self):
        self.close()
        c = self.cfg["camera"]
        api = BACKENDS.get(str(c.get("backend", "dshow")).lower(), cv2.CAP_DSHOW)
        cap = cv2.VideoCapture(int(c.get("index", 0)), api)
        if not cap.isOpened():
            self.error = (f"打不开相机 index={c.get('index')}。\n"
                          f"可能是：① 本程序已经开着一个窗口 ② AMCap/相机App 正占用 ③ USB 没插好")
            return False

        fourcc = str(c.get("fourcc", "") or "").strip()
        if len(fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(c.get("width", 1280)))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(c.get("height", 720)))
        cap.set(cv2.CAP_PROP_FPS, int(c.get("fps", 30)))
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass

        # 曝光/白平衡
        # 注意：UVC 的曝光是"粘"的 —— 任何程序把它设成手动，关掉后设备仍保持该值。
        # 所以这里必须主动恢复自动曝光，否则会一直拍出很暗的画面。
        try:
            cap.set(cv2.CAP_PROP_AUTO_WB, 1 if c.get("auto_wb", True) else 0)
        except Exception:
            pass
        exp = c.get("exposure", None)
        if exp is not None:
            try:
                cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 0)
                cap.set(cv2.CAP_PROP_EXPOSURE, float(exp))
            except Exception:
                pass
        elif c.get("auto_exposure", True):
            self._calibrate_exposure(cap)

        # 手动图像参数（只在配置里显式写了才动）
        with self.lock:
            self.cap = cap
        for k, v in (c.get("controls") or {}).items():
            if v is not None:
                self.set_control(k, v)

        ok, frame = cap.read()
        if not ok or frame is None:
            self.error = "相机能打开但读不到画面"
            cap.release()
            with self.lock:
                self.cap = None
            return False

        self.error = ""
        return True

    # ---------------- 曝光 / 图像参数 ----------------
    @staticmethod
    def _mean(cap, n=8):
        vals = []
        for _ in range(n):
            ok, f = cap.read()
            if ok and f is not None:
                vals.append(float(f.mean()))
        return sum(vals) / len(vals) if vals else 0.0

    def _calibrate_exposure(self, cap):
        """不同 OpenCV 版本/后端对"自动曝光"的取值不一样，逐个试，挑最亮的那个。

        相机被别的程序锁成手动低曝光时，这一步能把它拉回来。
        注意：无论结果如何都必须把相机停在一个亮的设置上——试错过程中
        可能已经把它设成手动低曝光了（那会让画面发黑）。
        """
        base = self._mean(cap)
        readings = []
        for val in (1, 0.75, 3, 0.25):
            try:
                cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, val)
            except Exception:
                continue
            readings.append((val, self._mean(cap)))

        best_val, best = None, base
        for val, b in readings:                 # 有更亮的就选更亮的
            if b > best * 1.02:
                best_val, best = val, b
        if best_val is None:                    # 没有更好的：挑最接近基线亮度的（通常是 auto=1/0.75）
            for val, b in readings:
                if b >= base * 0.9:
                    best_val, best = val, b
                    break
        if best_val is None:                    # 全都很暗（环境真黑），强制回自动
            best_val = 1
            best = readings[0][1] if readings else base
        try:
            cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, best_val)
        except Exception:
            pass
        settled = self._mean(cap)
        self.auto_exposure_value = best_val
        self.auto_brightness = settled if settled > 0 else best

    def recalibrate(self):
        """界面上点「重新自动曝光」时调用，返回校准后的亮度。"""
        with self.lock:
            cap = self.cap
        if cap is None:
            return None
        try:
            self._calibrate_exposure(cap)
            return self.auto_brightness
        except Exception:
            return None

    def set_control(self, name, value):
        with self.lock:
            cap = self.cap
            if cap is None:
                return False
            try:
                cap.set(CONTROLS[name], float(value))
                return True
            except Exception:
                return False

    def set_auto_wb(self, on):
        """白平衡开关：True=自动（画面颜色自然但会轻微漂移），False=锁定（颜色更稳）。"""
        with self.lock:
            cap = self.cap
            if cap is None:
                return False
            try:
                cap.set(cv2.CAP_PROP_AUTO_WB, 1 if on else 0)
                return True
            except Exception:
                return False

    def get_control(self, name):
        with self.lock:
            cap = self.cap
            if cap is None:
                return None
            try:
                return float(cap.get(CONTROLS[name]))
            except Exception:
                return None

    def close(self):
        with self.lock:
            if self.cap is not None:
                try:
                    self.cap.release()
                except Exception:
                    pass
                self.cap = None

    def read(self):
        """返回 (ok, frame)。"""
        with self.lock:
            if self.cap is None:
                return False, None
            ok, frame = self.cap.read()
        if ok and frame is not None:
            now = time.time()
            self._frame_count += 1
            if self._last_ts and now - self._last_ts > 0:
                inst = 1.0 / (now - self._last_ts)
                self.fps = inst if self.fps <= 0 else self.fps * 0.9 + inst * 0.1
            self._last_ts = now
        return ok, frame

    def resolution(self):
        c = self.cfg["camera"]
        return f"{c.get('width')}x{c.get('height')}"

    def props_text(self):
        with self.lock:
            if self.cap is None:
                return "未打开"
            w = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            f = self.cap.get(cv2.CAP_PROP_FPS)
        return f"{w}x{h} @{f:.0f}fps  实测{self.fps:.1f}fps"
