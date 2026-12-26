"""通用小工具。"""
import numpy as np


def get(d, section, key, default=None):
    """安全读取两级配置，例如 get(cfg, 'yarn', 'min_area', default=2000)。"""
    if not isinstance(d, dict):
        return default
    sec = d.get(section)
    if not isinstance(sec, dict):
        return default
    val = sec.get(key)
    return val if val is not None else default


def bbox_of(mask):
    """从布尔掩膜得到 (x, y, w, h)，空掩膜返回 None。"""
    ys, xs = np.where(mask)
    if len(xs) == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    return (x0, y0, x1 - x0 + 1, y1 - y0 + 1)
