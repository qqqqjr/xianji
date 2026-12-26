"""生成一张仿真色纱图，用于无硬件时端到端测试。

画面：灰色传送带背景 + 3 根彩色纱带（红/绿/蓝），并人工注入：
  - 斑点 spot：红纱上一个绿斑
  - 污渍 stain：蓝纱上一块变暗区
  - 色差 color_diff：绿纱中间一段整体偏色
"""
import os

import cv2
import numpy as np


def generate_sample(w=1280, h=400):
    rng = np.random.default_rng(0)
    img = np.full((h, w, 3), 128, np.uint8)  # 灰色传送带

    yarns = [
        (60, 110, (40, 40, 200)),    # 红纱 BGR
        (160, 210, (40, 180, 60)),   # 绿纱
        (260, 310, (200, 60, 60)),   # 蓝纱
    ]
    for y0, y1, col in yarns:
        band = img[y0:y1, :].astype(np.float32)
        noise = rng.normal(0, 8, band.shape)
        band = band * 0.4 + np.array(col, np.float32) * 0.6 + noise
        img[y0:y1, :] = np.clip(band, 0, 255).astype(np.uint8)

    # 1) 斑点：红纱上的绿斑
    cv2.ellipse(img, (400, 85), (40, 22), 0, 0, 360, (60, 180, 60), -1)
    # 2) 污渍：蓝纱上一块明显变暗的污渍（L* 明显下降）
    cv2.ellipse(img, (800, 285), (50, 25), 0, 0, 360, (25, 15, 15), -1)
    # 3) 色差：绿纱中段整体偏色（偏粉）
    x0, x1 = int(w * 0.4), int(w * 0.6)
    seg = img[160:210, x0:x1].astype(np.float32)
    seg = seg * 0.6 + np.array([160, 80, 80], np.float32) * 0.4
    img[160:210, x0:x1] = np.clip(seg, 0, 255).astype(np.uint8)

    return img


if __name__ == '__main__':
    os.makedirs('samples', exist_ok=True)
    im = generate_sample()
    cv2.imwrite('samples/sample_yarn.png', im)
    print('已生成 samples/sample_yarn.png')
