"""缺陷检测封装：直接复用 yarn_insp 那套算法（斑点/污渍/色差）。

原算法为「独立程序上跑一台相机」写的，这里改成：喂一帧 → 拿判定结果，
不启动它自己的取流/显示/写文件。
"""

import time

from yarn_insp.pipeline import process_frame

TYPE_CN = {"stain": "污渍", "spot": "斑点", "color_diff": "色差"}


class DefectInspector:
    def __init__(self, cfg):
        self.cfg = cfg
        d = cfg.get("defect") or {}
        self.enabled = bool(d.get("enabled"))
        self.inspect_cfg = d.get("inspect") or {}
        self.last = None
        self.last_ms = 0.0
        self.last_error = ""

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.cfg.setdefault("defect", {})["enabled"] = bool(on)

    def inspect(self, frame, roi=None):
        """frame: BGR 原图；roi: 归一化 (x,y,w,h) 或 None。
        返回 {ok, judgment, n_defects, types, area, de, yarn_lab, ms, error}
        """
        out = {"ok": False, "judgment": None, "n_defects": 0, "types": [], "area": 0,
               "de": None, "yarn_lab": None, "ms": 0.0, "error": ""}
        if not self.enabled:
            return out
        if frame is None:
            out["error"] = "没有可用画面"
            return out

        cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in self.inspect_cfg.items()}
        cfg.setdefault("camera", {})["roi"] = self._roi_pixels(frame, roi)

        t0 = time.time()
        try:
            r = process_frame(frame, cfg)
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
            out["ms"] = (time.time() - t0) * 1000
            self.last_error = out["error"]
            self.last = out
            return out
        out["ms"] = (time.time() - t0) * 1000
        self.last_ms = out["ms"]

        yarns = r.get("yarns") or []
        if not yarns:
            out.update(ok=True, judgment="NO_YARN")
            self.last = out
            return out

        best = max(yarns, key=lambda y: y.get("area", 0))
        defects = best.get("defects") or []
        out.update(
            ok=True,
            judgment=best.get("judgment"),
            n_defects=best.get("n_defects", 0),
            types=sorted({d.get("type") for d in defects if d.get("type")}),
            area=max([d.get("area", 0) for d in defects] or [0]),
            de=max([d.get("de_to_ref", 0) for d in defects] or [None]) if defects else None,
            yarn_lab=best.get("ref_lab"),
        )
        self.last = out
        self.last_error = ""
        return out

    @staticmethod
    def _roi_pixels(frame, roi):
        if not roi:
            return None
        h, w = frame.shape[:2]
        rx, ry, rw, rh = roi
        if rw >= 0.999 and rh >= 0.999:
            return None
        x = max(0, int(round(rx * w)))
        y = max(0, int(round(ry * h)))
        ww = min(w - x, int(round(rw * w)))
        hh = min(h - y, int(round(rh * h)))
        if ww < 20 or hh < 20:
            return None
        return [x, y, ww, hh]

    def summary(self, res):
        """一句话描述，给日志用。"""
        if not res or not res.get("ok"):
            return "缺陷检测失败" + (f"（{res['error']}）" if res and res.get("error") else "")
        j = res.get("judgment")
        if j == "NO_YARN":
            return "缺陷：画面里没找到纱"
        if j == "PASS":
            return f"缺陷：合格（{res['ms']:.0f}ms）"
        names = "、".join(TYPE_CN.get(t, t) for t in res.get("types") or [])
        return f"缺陷：不合格 {names or ''}（最大 {res.get('area', 0)}px，ΔE {res.get('de') or 0:.1f}，{res['ms']:.0f}ms）"
