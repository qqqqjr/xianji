"""数据源：相机 / 视频文件 / 图片 / 自动生成的仿真样图。

make_source 返回帧生成器，便于实时流水线与离线测试共用同一套逻辑。
相机源带自动重连，适合长时间运行。
"""
import os
import time

import cv2

from tools.gen_sample import generate_sample
from .utils import get


def _apply_props(cap, width, height, fps):
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, fps)


def make_source(spec, width=1280, height=720, fps=30, cfg=None):
    """spec:
      - 'auto' / 'camera' / 'cam' -> 自动寻找可用摄像头（一键启动用）
      - 整数或数字字符串          -> 摄像头索引
      - 'sample'                  -> 生成仿真色纱图（无需硬件即可测试）
      - 图片路径                  -> 单帧
      - 视频路径                  -> 逐帧
    """
    if isinstance(spec, str) and spec.lower() in ('auto', 'camera', 'cam'):
        idx = _find_camera(width, height, fps)
        if idx is None:
            raise RuntimeError('未检测到可用相机，请检查连接，或用 --source sample 测试')
        spec = idx

    if isinstance(spec, str) and spec.isdigit():
        spec = int(spec)

    if isinstance(spec, int):
        retry = int(get(cfg, 'camera', 'reconnect_retry', 5)) if cfg else 5
        delay = float(get(cfg, 'camera', 'reconnect_delay', 1.0)) if cfg else 1.0
        cap = cv2.VideoCapture(spec)
        _apply_props(cap, width, height, fps)
        if not cap.isOpened():
            cap.release()
            cap = cv2.VideoCapture(spec)
            _apply_props(cap, width, height, fps)
        while True:
            ok, frame = cap.read()
            if not ok:
                # 读取失败（相机掉线/松动），尝试重连而不是退出
                cap.release()
                reconnected = False
                for _ in range(max(1, retry)):
                    time.sleep(delay)
                    cap = cv2.VideoCapture(spec)
                    _apply_props(cap, width, height, fps)
                    if cap.isOpened():
                        ok, frame = cap.read()
                        if ok and frame is not None:
                            reconnected = True
                            break
                        cap.release()
                if not reconnected:
                    print('[相机] 读取失败且多次重连无效，停止取帧。')
                    break
                continue
            yield frame
        cap.release()
        return

    if spec == 'sample':
        yield generate_sample(width, height)
        return

    if os.path.isfile(spec):
        if spec.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff')):
            yield cv2.imread(spec)
            return
        cap = cv2.VideoCapture(spec)
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            yield frame
        cap.release()
        return

    raise ValueError(f"未知数据源: {spec}")


def _find_camera(width=1280, height=720, fps=30, max_index=4):
    """依次尝试摄像头索引，返回第一个能成功取帧的索引；都没有则返回 None。"""
    for i in range(max_index):
        try:
            cap = cv2.VideoCapture(i)
            if not cap.isOpened():
                cap.release()
                continue
            _apply_props(cap, width, height, fps)
            ok, frame = cap.read()
            cap.release()
            if ok and frame is not None and frame.size > 0:
                return i
        except Exception:
            continue
    return None

