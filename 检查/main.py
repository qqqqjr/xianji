"""色纱缺陷检测 命令行入口。

用法示例：
  # 无硬件，用仿真样图测试
  python main.py --source sample --output out

  # 摄像头（索引 0）
  python main.py --source 0

  # 图片 / 视频
  python main.py --source samples/sample_yarn.png
  python main.py --source line.mp4

按 q 退出实时画面。
"""
import argparse
import os
import sys

import cv2
import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from yarn_insp import pipeline, visualize, results as res, sources
from yarn_insp.utils import get


def load_config(path):
    if not os.path.exists(path):
        return {}
    with open(path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f) or {}


def main():
    ap = argparse.ArgumentParser(description='色纱缺陷检测（斑点/色差/污渍）+ LAB 输出')
    ap.add_argument('--source', default='auto',
                    help='auto(自动找相机) / 摄像头索引(0) / 视频或图片路径 / "sample"')
    ap.add_argument('--config', default='config.yaml')
    ap.add_argument('--no-display', action='store_true', help='不弹窗显示')
    args = ap.parse_args()

    cfg = load_config(args.config)
    writer = res.OutputWriter(cfg)

    src = sources.make_source(
        args.source,
        get(cfg, 'camera', 'width', 1280),
        get(cfg, 'camera', 'height', 720),
        get(cfg, 'camera', 'fps', 30),
        cfg)

    print('开始检测，按 q 退出（长时间运行会自动重连相机、仅异常时打印）。')
    try:
        for frame in src:
            if frame is None:
                continue
            try:
                result = pipeline.process_frame(frame, cfg)
            except Exception as e:
                print(f'[帧 {writer.frame_id + 1}] 处理异常，已跳过: {e}')
                continue
            vis = visualize.draw(frame, result, cfg)
            writer.write(result)

            if not args.no_display:
                cv2.imshow('Yarn Inspection', vis)
                if cv2.waitKey(1) & 0xFF == ord('q'):
                    break
    finally:
        writer.close()
        cv2.destroyAllWindows()
        print('结束。')


if __name__ == '__main__':
    main()
