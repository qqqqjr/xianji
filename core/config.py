"""配置管理：所有参数集中在一个 JSON 文件，界面改动会写回该文件。

现流程：轮询 PLC 的触发标志 → 识别颜色 → 调订单 API 拿订单号/货道号 → 记录。
下流通道由其他程序控制，本程序默认不回写 PLC（保留 write_back 开关备用）。
"""

import copy
import json
import os

DEFAULT_CONFIG = {
    "camera": {
        "index": 0,
        "width": 1280,
        "height": 720,
        "fps": 30,
        "backend": "dshow",          # dshow / msmf / any
        "fourcc": "MJPG",
        "process_width": 640,        # 检测时缩到这个宽度，省 CPU
        "auto_wb": True,             # True=自动白平衡（画面颜色自然）；False=锁定（颜色更稳但可能偏色）
        "auto_exposure": True,       # 启动时自动挑回最亮的自动曝光
        "exposure": None,            # 填数字则强制手动曝光
        "controls": {},              # 手动图像参数 {"brightness":128,"contrast":32,"gain":0}
    },
    "vision": {
        "roi": [0.0, 0.0, 1.0, 1.0],        # 归一化 x, y, w, h（黑盒子里只框绿带）
        "diff_threshold": 45,               # 与空带背景的通道差阈值
        "green_hue": [35, 95],              # 绿带色相范围（OpenCV 0-179）
        "green_sat_min": 70,
        "min_area_ratio": 0.0015,
        "min_area_px": 900,
        "max_area_ratio": 0.45,
        "min_brightness": 20,               # 检测区整体太暗时不出结果
        "core_erode": 3,
        "delta_e_max": 25.0,                # Lab 色差上限，超过判为未知颜色
        "min_saturation": 0,
        "auto_capture_bg": True,
        "vote_frames": 3,                   # 触发后取几帧取中位数
        "collect_ms": 1500,                 # 最多等多久（等纱进入画面）
    },
    "colors": [
        {"name": "白色", "rgb": [235, 235, 232]},
        {"name": "黑色", "rgb": [28, 28, 30]},
        {"name": "红色", "rgb": [190, 45, 50]},
        {"name": "蓝色", "rgb": [45, 70, 160]},
    ],
    "plc": {
        "port": "COM3",                     # ← 现场改成实际的 COM 口
        "baud": 19200,
        "bytesize": 8,
        "parity": "N",
        "stopbits": 1,
        "slave_id": 16,                     # 从站地址
        "timeout_s": 0.3,
        "poll_ms": 100,                     # 轮询周期
        "trigger": {
            "address": 800,                 # H320 = 0x320 = 800（若手册是十进制 320 就填 320）
            "mode": "flag",                 # flag=有料1/无料0；counter=累加计数
            "lane_mode": "shared",          # shared=4口共用一个标志位（料道名固定）
                                            # separate=4个连续寄存器各代表一个口（H320~H323）
                                            # single=一个寄存器存放口编号 1~4
            "lane_count": 4,
            "lane_names": ["1号料道", "2号料道", "3号料道", "4号料道"],
            "lane": "1号料道",              # lane_mode=shared 时用的是这个名字
        },
        "result_write": {                   # 串口备用模式：只回写料道号
            "enabled": False,               # ← 地址确认后再打开
            "lane_address": 810,
            "pulse_ms": 0,                  # 写后自动清零的延时，0=不清零
        },
    },
    "link": {
        "inbound": {
            "mode": "http_poll",            # http_poll=我们去拉（当前用这个）/ http_server=我们开端口
            "port": 8088,                   # 仅在 http_server 模式下用
            "path": "/api/lane",
            "lane_field": "lane",           # 对方 JSON 里表示"哪个口"的字段（值 1~4，0=没纱）
            "order_field": "production_no", # 订单号字段（回传时原样带回，可选）
            "color_field": "",              # 对方若也告知颜色就填，可留空
            "channel_field": "channel",     # 货道号（只记日志用，可留空）
            "poll_url": "http://127.0.0.1:8101/api/v1/color-sort/poll",
            "items_path": "",               # 返回值里数组所在的路径，如 "data"
            "poll_ms": 200,
            "timeout_s": 2.0,
            "headers": {"X-ERP-KEY": "YOUR-ERP-KEY"},
        },
        "outbound": {                       # 识别完把「料道 + Lab + 判定」回传
            "enabled": True,                # 地址已知，默认开启
            "url": "http://127.0.0.1:8101/api/v1/color-sort/result",
                                            # 本程序与 ERP 同机用 127.0.0.1；
                                            # 不同机改成 http://10.10.0.53:8101/api/v1/color-sort/result
            "method": "POST",
            "timeout_s": 2.0,
            "headers": {"Content-Type": "application/json", "X-ERP-KEY": "YOUR-ERP-KEY"},
            "lab_round": True,              # Lab 取整（对方示例 [32,79,-108]）
            "on_no_measure": "ng",          # 没测到颜色时：ng=回 NG+[0,0,0]；skip=不回传
            "execution_map": {"PASS": "OK", "FAIL": "NG", "NO_YARN": "OK"},
            "fields": {
                "lane": "lane",             # 料道号 1~4
                "lab": "lab",               # [L,a,b]
                "execution": "execution",   # OK / NG
                "lane_name": "",            # 可选
                "rgb": "",                  # 可选
                "defect": "",               # 可选 PASS/FAIL
                "defect_types": "",         # 可选 ["stain"]
                "order_no": "",             # 可选：把订单号原样带回
                "time": "",
            },
        },
    },
    "defect": {                             # 缺陷检测（复用 yarn_insp 算法）
        "enabled": True,                    # 默认开启；好纱误判成 FAIL 就调大阈值
        "inspect": {                        # 这一段直接喂给 yarn_insp.process_frame
            "preprocess": {"enable_white_balance": False, "gaussian_blur": 3},
            "background": {"image": None, "method": "border",
                           "border_ratio": 0.08, "fg_threshold": 25.0},
            "yarn": {"min_area": 2000, "min_aspect": 1.0,
                     "close_kernel": 5, "open_kernel": 3},
            "defect": {
                "exclude_bright_dl": 15.0,    # 比参考色亮的像素（白芯/高光）不判缺陷
                "min_defect_area": 300,       # 多大算“比较大的”缺陷
                "defect_de_thr": 15.0,        # 像素与参考色的 ΔE，超过即候选
                "min_defect_de": 12.0,        # 缺陷块平均 ΔE 需超过此值
                "spot_dab_thr": 10.0,         # 色度偏差 → 斑点
                "stain_dl_thr": 12.0,         # L 变暗量 → 污渍
                "color_diff_min_ratio": 0.10,  # 长段色差占比
            },
        },
    },
    "log": {"dir": "logs", "csv": True},
}


def _merge(dst, src):
    """把 src 合并进 dst（递归），src 里没有的键保留 dst 原值。"""
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge(dst[k], v)
        else:
            dst[k] = copy.deepcopy(v)
    return dst


def default_config():
    return copy.deepcopy(DEFAULT_CONFIG)


def load_config(path):
    cfg = default_config()
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                user = json.load(f)
            _merge(cfg, user)
        except Exception as e:  # 配置坏了不能让程序起不来
            print(f"[config] 读取 {path} 失败，使用默认配置：{e}")
    return cfg


def save_config(path, cfg):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
