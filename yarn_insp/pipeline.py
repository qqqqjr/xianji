"""流水线：预处理 -> 识别色纱 -> 缺陷分析 -> 返回结果。"""
import cv2

from .color import gray_world_balance
from .yarn_detect import detect_yarns
from .defects import analyze_yarn
from .utils import get


def process_frame(frame, cfg):
    """处理单帧，返回 {'frame', 'yarns', 'fg'}。"""
    roi = get(cfg, 'camera', 'roi')
    if roi:
        x, y, w, h = [int(v) for v in roi]
        hmax, wmax = frame.shape[:2]
        x, y = max(0, x), max(0, y)
        w, h = min(w, wmax - x), min(h, hmax - y)
        if w > 0 and h > 0:
            frame = frame[y:y + h, x:x + w]

    if get(cfg, 'preprocess', 'enable_white_balance', False):
        frame = gray_world_balance(frame)

    gb = get(cfg, 'preprocess', 'gaussian_blur', 0)
    if gb and int(gb) > 0:
        k = int(gb)
        if k % 2 == 0:
            k += 1
        frame = cv2.GaussianBlur(frame, (k, k), 0)

    yarns, fg = detect_yarns(frame, cfg)
    out = []
    for y in yarns:
        a = analyze_yarn(frame, y['mask'], cfg)
        if a:
            out.append(a)
    return {'frame': frame, 'yarns': out, 'fg': fg}
