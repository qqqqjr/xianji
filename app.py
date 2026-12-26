"""色纱分选上位机 —— 入口。

    python app.py                 正常启动界面
    python app.py --selfcheck     不开界面，自检相机 + 识别 + 通道分配
    python app.py --config x.json 指定配置文件
"""

import argparse
import ctypes
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from core.config import load_config, save_config  # noqa: E402
from core.eventlog import EventLog  # noqa: E402
from core.pipeline import JobRunner  # noqa: E402


def selfcheck(cfg, cfg_path):
    import cv2
    from core.camera import Camera

    print("=" * 60)
    print("配置：", cfg_path)
    cam = Camera(cfg)
    if not cam.open():
        print("[相机] 打开失败：", cam.error)
        return 1
    print("[相机]", cam.props_text())

    log = EventLog(cfg)
    runner = JobRunner(cfg, cam, log,
                       on_event=lambda ev: print("  事件:", ev["level"], ev["message"]))
    runner.connect_plc()
    print("[PLC]", runner.plc_status())

    ok, frame = cam.read()
    if not ok:
        print("[相机] 读不到画面")
        return 1
    runner.detector.capture_from_frame(frame)
    print("[识别] 背景已建立，连续处理 20 帧 ……")
    out = frame
    for i in range(20):
        ok, frame = cam.read()
        if not ok:
            continue
        d = runner.detector.process(frame)
        out = frame
        print(f"  #{i:02d} found={d['found']} color={d['color']} rgb={d['rgb']} "
              f"dE={d['delta_e'] if d['delta_e'] is None else round(d['delta_e'],1)} area={d['area_ratio']:.4f}")
    cv2.imwrite(os.path.join(BASE, "selfcheck_last.jpg"), out)
    print("[输出] 已保存 selfcheck_last.jpg")
    print("[对接]", runner.link_status())
    cam.close()
    runner.disconnect_plc()
    return 0


def _single_instance(port=59123):
    """用本地端口占位判断是否已有实例在跑。

    相机同时只能被一个程序占用，所以第二个实例直接提示，而不是只报"相机打不开"。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        return s
    except OSError:
        try:
            s.close()
        except Exception:
            pass
        return None


_GUARD = None


def main():
    global _GUARD
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # 高分屏下不让界面发虚
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(BASE, "config.json"))
    ap.add_argument("--selfcheck", action="store_true", help="不开界面做一次自检")
    ap.add_argument("--auto", action="store_true", help="启动后自动打开相机并采集背景")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if not os.path.isfile(args.config):
        save_config(args.config, cfg)

    if args.selfcheck:
        return selfcheck(cfg, args.config)

    _GUARD = _single_instance()
    if _GUARD is None:
        import tkinter as tk
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(
            "程序已经在运行",
            "检测到已经有一个「色纱识别」在运行了。\n\n"
            "同一台电脑只能开一个（相机只能被一个程序占用）。\n"
            "请先把任务栏里已经打开的那个窗口关掉，再启动这个。")
        r.destroy()
        return 1

    import tkinter as tk
    from ui.main_window import MainWindow

    root = tk.Tk()
    win = MainWindow(root, cfg, args.config)

    # 必须在 mainloop 之前直接调用，放到 after() 里做有时会被窗口管理器忽略
    root.update_idletasks()
    try:
        root.state("zoomed")
    except Exception:
        pass

    def _ensure_max():
        if root.state() != "zoomed":
            try:
                root.state("zoomed")
            except Exception:
                try:
                    root.geometry(f"{root.winfo_screenwidth()}x{root.winfo_screenheight() - 70}+0+0")
                except Exception:
                    pass

    root.after(1500, _ensure_max)
    if args.auto:
        root.after(600, win.toggle_camera)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
