"""颜色识别：绿色输送带背景建模 + 纱团取色 + Lab 色差分类。

为什么用背景差而不是纯阈值：
  画面里除了绿带还有一小块不锈钢，白的纱和银白不锈钢在 RGB 上很接近。
  但机位固定、光源固定，不锈钢和绿带都属于"静止背景"，
  用空带帧做背景相减就能把它们全部消掉，只留下新出现的纱团。
"""

import cv2
import numpy as np

GREEN = (0, 220, 0)
YELLOW = (0, 215, 255)
RED = (40, 40, 235)


def bgr_to_lab(bgr):
    """BGR(0-255) -> CIE Lab，L 0-100，a/b 约 -128~127。"""
    arr = np.uint8([[list(bgr)]])
    lab = cv2.cvtColor(arr, cv2.COLOR_BGR2Lab)[0, 0].astype(np.float32)
    return np.array([lab[0] * 100.0 / 255.0, lab[1] - 128.0, lab[2] - 128.0], dtype=np.float32)


def delta_e(lab1, lab2):
    """CIE76 色差。"""
    return float(np.linalg.norm(np.asarray(lab1, np.float32) - np.asarray(lab2, np.float32)))


def bgr_to_rgb(bgr):
    b, g, r = [int(round(float(v))) for v in bgr]
    return (r, g, b)


class ColorLibrary:
    """样本库：每种颜色一条 RGB 记录，比较时换算成 Lab。"""

    def __init__(self, items=None):
        self.items = []
        for it in items or []:
            self.add(it.get("name", "?"), tuple(it.get("rgb", [0, 0, 0])))

    def add(self, name, rgb):
        bgr = (rgb[2], rgb[1], rgb[0])
        lab = bgr_to_lab(bgr)
        self.items = [i for i in self.items if i["name"] != name]
        self.items.append({"name": name, "rgb": tuple(int(v) for v in rgb), "lab": lab})

    def remove(self, name):
        self.items = [i for i in self.items if i["name"] != name]

    def names(self):
        return [i["name"] for i in self.items]

    def get(self, name):
        for i in self.items:
            if i["name"] == name:
                return i
        return None

    def best_match(self, lab):
        """返回 (名称, 色差, RGB)；样本库为空返回 (None, 999, None)。"""
        best, best_d = None, 1e9
        for i in self.items:
            d = delta_e(lab, i["lab"])
            if d < best_d:
                best, best_d = i, d
        if best is None:
            return None, 999.0, None
        return best["name"], best_d, best["rgb"]

    def to_config(self):
        return [{"name": i["name"], "rgb": list(i["rgb"])} for i in self.items]


class Detector:
    """单帧处理：背景差 -> 找纱团 -> 取纱体中心色 -> 分类。

    参数全部来自 cfg，运行中改 cfg 立即生效（界面里直接调）。
    """

    def __init__(self, cfg, library: ColorLibrary):
        self.cfg = cfg
        self.lib = library
        self.bg = None            # float32，process 尺寸的 ROI 背景
        self._bg_shape = None
        self.bg_ready = False
        self._empty_streak = 0

    # ---------------- 背景 ----------------
    def capture_background(self, roi_img):
        self.bg = roi_img.astype(np.float32)
        self._bg_shape = roi_img.shape
        self.bg_ready = True
        self._empty_streak = 0

    def reset_background(self):
        self.bg = None
        self.bg_ready = False
        self._empty_streak = 0

    def _slow_update(self, roi_img, mask):
        """空带时缓慢更新背景，抵消光源/温漂。"""
        if self.bg is None or self.bg.shape != roi_img.shape:
            return
        alpha = 0.03
        inv = (mask == 0)
        f32 = roi_img.astype(np.float32)
        self.bg[inv] = self.bg[inv] * (1.0 - alpha) + f32[inv] * alpha

    # ---------------- 主流程 ----------------
    def _prepare(self, frame, lane_rect=None):
        """裁剪出本车道的 ROI（缩放后），返回 (proc, roi, x0, y0, scale, rect)。"""
        v = self.cfg["vision"]
        h, w = frame.shape[:2]
        proc_w = max(160, min(int(self.cfg["camera"].get("process_width", 640)), w))
        scale = proc_w / float(w)
        proc = cv2.resize(frame, (proc_w, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)

        rx, ry, rw, rh = v["roi"]
        if lane_rect:
            lx0, ly0, lx1, ly1 = lane_rect
            rx, rw = rx + rw * lx0, rw * (lx1 - lx0)
            ry, rh = ry + rh * ly0, rh * (ly1 - ly0)
        ph, pw = proc.shape[:2]
        x0 = int(max(0, min(pw - 2, round(rx * pw))))
        y0 = int(max(0, min(ph - 2, round(ry * ph))))
        x1 = int(max(x0 + 2, min(pw, round((rx + rw) * pw))))
        y1 = int(max(y0 + 2, min(ph, round((ry + rh) * ph))))
        return proc, proc[y0:y1, x0:x1], x0, y0, scale, (rx, ry, rw, rh)

    def capture_from_frame(self, frame, lane_rect=None):
        """用当前画面（应为空带状态）建立背景模型。"""
        _proc, roi, *_ = self._prepare(frame, lane_rect)
        if roi.size:
            self.capture_background(roi)
        return self.bg_ready

    def process(self, frame, lane_rect=None):
        """frame: 原始 BGR 全图；lane_rect: (x0,y0,x1,y1) 归一化车道范围。"""
        v = self.cfg["vision"]
        proc, roi, x0, y0, scale, rect = self._prepare(frame, lane_rect)
        rx, ry, rw, rh = rect
        x1, y1 = x0 + roi.shape[1], y0 + roi.shape[0]

        result = {
            "found": False, "bg_ready": self.bg_ready, "color": None, "delta_e": None,
            "rgb": None, "hsv": None, "bbox": None, "area_ratio": 0.0,
            "brightness": float(roi.mean()),
            "roi_proc": (x0, y0, x1, y1), "scale": scale, "rect": (rx, ry, rw, rh),
            "state": "NO_BG" if not self.bg_ready else "EMPTY",
        }
        if self.bg is None or self.bg.shape != roi.shape:
            return result

        # 0. 画面太暗时直接放弃（暗场景下噪点会被判成"黑色"）
        min_br = float(v.get("min_brightness", 0) or 0)
        if min_br and result["brightness"] < min_br:
            result["state"] = "DARK"
            return result

        # 1. 背景差
        diff = cv2.absdiff(roi, cv2.convertScaleAbs(self.bg))
        diff = diff.max(axis=2)

        # 2. 剔除绿色输送带像素（绿带边缘、反光也会产生差分）
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        lo, hi = v["green_hue"]
        green = ((hsv[:, :, 0] >= lo) & (hsv[:, :, 0] <= hi) & (hsv[:, :, 1] >= v["green_sat_min"]))
        diff[green] = 0

        # 3. 二值 + 形态学
        mask = (diff > v["diff_threshold"]).astype(np.uint8) * 255
        k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        k5 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k3)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k5)

        # 4. 最大连通域
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        roi_area = float(roi.shape[0] * roi.shape[1])
        if not cnts:
            self._on_empty(roi, mask)
            return result

        c = max(cnts, key=cv2.contourArea)
        area = cv2.contourArea(c)
        ratio = area / roi_area
        if ratio < v["min_area_ratio"] or ratio > v["max_area_ratio"] or area < v.get("min_area_px", 0):
            self._on_empty(roi, mask)
            result["area_ratio"] = ratio
            return result

        # 5. 纱体取色：腐蚀掉边缘，避开与背景的混色；再取中位数抗反光
        core = np.zeros(mask.shape, np.uint8)
        cv2.drawContours(core, [c], -1, 255, -1)
        k = int(v.get("core_erode", 3)) * 2 + 1
        core = cv2.erode(core, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
        if cv2.countNonZero(core) < 30:   # 纱团太小，腐蚀后没剩点，退回原始轮廓
            core = np.zeros(mask.shape, np.uint8)
            cv2.drawContours(core, [c], -1, 255, -1)
        ys, xs = np.nonzero(core)
        if len(xs) > 4000:
            sel = np.random.choice(len(xs), 4000, replace=False)
            ys, xs = ys[sel], xs[sel]
        px = roi[ys, xs].astype(np.float32)
        med = np.median(px, axis=0)             # BGR
        rgb = bgr_to_rgb(med)
        bgr = (rgb[2], rgb[1], rgb[0])
        px_hsv = cv2.cvtColor(np.uint8([[list(bgr)]]), cv2.COLOR_BGR2HSV)[0, 0]
        lab = bgr_to_lab(bgr)

        # 6. 分类
        sat_min = float(v.get("min_saturation", 0))
        if sat_min and px_hsv[1] < sat_min:
            name, d, ref = None, 999.0, None
        else:
            name, d, ref = self.lib.best_match(lab)
            if name is not None and d > float(v["delta_e_max"]):
                name, ref = None, None

        # 7. bbox 换算回全图坐标
        bx, by, bw, bh = cv2.boundingRect(c)
        inv_s = 1.0 / scale
        bbox = (
            int((x0 + bx) * inv_s), int((y0 + by) * inv_s),
            int(bw * inv_s), int(bh * inv_s),
        )

        result.update(
            found=True, state="OBJECT", bbox=bbox, area_ratio=ratio,
            rgb=rgb, hsv=(int(px_hsv[0]), int(px_hsv[1]), int(px_hsv[2])),
            lab=lab, color=name, delta_e=d, ref_rgb=ref,
        )
        self._empty_streak = 0
        return result

    def _on_empty(self, roi, mask):
        self._empty_streak += 1
        if self._empty_streak >= 10:
            self._slow_update(roi, mask)


def draw_overlay(frame, det, lanes=None, extra_text=None):
    """在显示帧上画 ROI / 车道线 / 识别框。"""
    out = frame
    h, w = out.shape[:2]
    rx, ry, rw, rh = det["rect"]
    cv2.rectangle(out, (int(rx * w), int(ry * h)), (int((rx + rw) * w), int((ry + rh) * h)), YELLOW, 1)
    if lanes:
        for (lx0, _ly0, lx1, _ly1) in lanes:
            x = int((rx + rw * lx1) * w)
            cv2.line(out, (x, int(ry * h)), (x, int((ry + rh) * h)), (200, 200, 200), 1)
    if det.get("bbox"):
        bx, by, bw, bh = det["bbox"]
        color = GREEN
        cv2.rectangle(out, (bx, by), (bx + bw, by + bh), color, 2)
        # OpenCV 的 putText 不支持中文，这里只画 ASCII
        label = "UNKNOWN"
        if det.get("rgb"):
            label = f"R{det['rgb'][0]} G{det['rgb'][1]} B{det['rgb'][2]}"
            cv2.rectangle(out, (bx, by - 22), (bx + 160, by), det["rgb"][::-1], -1)
        cv2.putText(out, label, (bx + 2, by - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(out, label, (bx + 2, by - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 1, cv2.LINE_AA)
    if extra_text:
        cv2.putText(out, extra_text, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 3, cv2.LINE_AA)
        cv2.putText(out, extra_text, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (30, 30, 30), 1, cv2.LINE_AA)
    return out
