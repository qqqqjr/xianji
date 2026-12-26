"""自动识别流水线上的色纱区域。

方法：
  1. 转 LAB；
  2. 估计背景（大核 medianBlur，因为纱线相对背景是稀疏细条，中值≈背景；
     也可提供一张无纱的背景图做差分）；
  3. 计算像素与背景的 LAB 距离，超过阈值即判为前景（色纱）；
  4. 形态学去噪 + 连通域分析，过滤面积/长宽比，得到细长纱带。
"""
import cv2
import numpy as np

from .color import bgr_to_lab
from .utils import get


def detect_yarns(frame_bgr, cfg):
    """返回 (yarns, fg_mask)。
    yarns: list of dict{label, bbox, mask(bool), area}
    """
    lab = bgr_to_lab(frame_bgr).astype(np.float32)

    bg_path = get(cfg, 'background', 'image')
    if bg_path:
        bg = cv2.imread(bg_path)
        if bg.shape[:2] != frame_bgr.shape[:2]:
            bg = cv2.resize(bg, (frame_bgr.shape[1], frame_bgr.shape[0]))
        bg_lab = bgr_to_lab(bg)
    else:
        h, w = frame_bgr.shape[:2]
        method = str(get(cfg, 'background', 'method', 'border'))
        if method == 'border':
            # 取图像四周边缘环带的中值作背景色：
            # 目标（纱筒/纱带）通常在画面中央且可能占很大比例，
            # 边缘环带几乎全是背景，比全局中值稳健得多。
            br = float(get(cfg, 'background', 'border_ratio', 0.08))
            bw, bh = max(1, int(w * br)), max(1, int(h * br))
            ring = np.zeros((h, w), bool)
            ring[:bh, :] = True
            ring[-bh:, :] = True
            ring[:, :bw] = True
            ring[:, -bw:] = True
            med = np.median(frame_bgr[ring], axis=0).reshape(1, 1, 3)
        else:
            # 全局中值：仅适合“稀疏细纱带 + 均匀背景”（纱占画面 < 一半）
            med = np.median(frame_bgr.reshape(-1, 3), axis=0).reshape(1, 1, 3)
        bg_lab = bgr_to_lab(med)

    d = np.sqrt(((lab - bg_lab) ** 2).sum(axis=2))
    fg = (d > get(cfg, 'background', 'fg_threshold', 12.0)).astype(np.uint8) * 255

    ck = int(get(cfg, 'yarn', 'close_kernel', 5))
    ok = int(get(cfg, 'yarn', 'open_kernel', 3))
    if ck > 1:
        fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((ck, ck), np.uint8))
    if ok > 1:
        fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, np.ones((ok, ok), np.uint8))

    num, labels, stats, _ = cv2.connectedComponentsWithStats(fg, 8)
    min_area = get(cfg, 'yarn', 'min_area', 2000)
    min_aspect = get(cfg, 'yarn', 'min_aspect', 3.0)

    yarns = []
    for i in range(1, num):
        x, y, w, h, area = stats[i]
        if area < min_area:
            continue
        aspect = max(w, h) / max(1, min(w, h))
        if aspect < min_aspect:
            continue
        yarns.append({'label': i, 'bbox': (x, y, w, h),
                      'mask': labels == i, 'area': int(area)})
    return yarns, fg
