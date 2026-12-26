"""主界面：左边看画面，右边看运行状态/改参数，下面滚日志。"""

import queue
import time
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
from PIL import Image, ImageTk

from core.camera import Camera
from core.defect import TYPE_CN
from core.eventlog import EventLog
from core.pipeline import JobRunner
from core.vision import ColorLibrary

FONT = ("Microsoft YaHei", 9)
FONT_B = ("Microsoft YaHei", 9, "bold")


class MainWindow:
    def __init__(self, root, cfg, cfg_path):
        self.root = root
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.library = ColorLibrary(cfg.get("colors", []))
        self.log = EventLog(cfg)
        self.camera = Camera(cfg)
        self.runner = None
        self.events = queue.Queue()

        self._photo = None
        self._img_item = None
        self._last_seq = -1
        self._stat_tick = 0
        self._closing = False
        self._view = (0, 0, 1.0, 1, 1)
        self._drag = None
        self._drag_item = None
        self._last_det = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(50, self._tick)

    # ================= 界面骨架 =================
    def _build_ui(self):
        self.root.title("色纱识别 — 相机量色 + 服务器对接")
        self.root.geometry("1380x880")
        self.root.minsize(1120, 720)
        self.root.columnconfigure(0, weight=1)

        style = ttk.Style()
        try:
            style.theme_use("vista")
        except Exception:
            pass
        style.configure("Treeview", font=FONT, rowheight=21)
        style.configure("Treeview.Heading", font=FONT_B)

        self._build_toolbar()
        self._build_main()
        self._build_log()

    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(8, 6, 8, 4))
        bar.grid(row=0, column=0, sticky="ew")

        self.btn_cam = ttk.Button(bar, text="打开相机", width=11, command=self.toggle_camera)
        self.btn_bg = ttk.Button(bar, text="采集空带背景", width=13, command=self.capture_bg)
        self.btn_trig = ttk.Button(bar, text="手动量一次", width=13, command=self.manual_trigger)
        self.btn_save = ttk.Button(bar, text="保存配置", width=10, command=self.save_config)
        for b in (self.btn_cam, self.btn_bg, self.btn_trig, self.btn_save):
            b.pack(side="left", padx=(0, 6))

        self.lbl_cam = ttk.Label(bar, text="相机：未打开", font=FONT)
        self.lbl_plc = ttk.Label(bar, text="PLC：未连接", font=FONT)
        self.lbl_stat = ttk.Label(bar, text="", font=FONT_B, foreground="#1a6b1a")
        self.lbl_stat.pack(side="right", padx=6)
        self.lbl_plc.pack(side="right", padx=10)
        self.lbl_cam.pack(side="left", padx=10)

    def _build_main(self):
        main = ttk.Frame(self.root, padding=(8, 0))
        main.grid(row=1, column=0, sticky="nsew")
        self.root.rowconfigure(1, weight=1)
        main.rowconfigure(0, weight=1)
        main.columnconfigure(0, weight=1)

        left = ttk.Frame(main)
        left.grid(row=0, column=0, sticky="nsew")
        self.canvas = tk.Canvas(left, bg="#111111", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<Button-3>", self._on_roi_reset)

        right = ttk.Frame(main, padding=(10, 0, 0, 0), width=470)
        right.grid(row=0, column=1, sticky="ns")
        right.pack_propagate(False)
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)

        self._build_run_tab(nb)
        self._build_param_tab(nb)
        self._build_link_tab(nb)
        self._build_plc_tab(nb)

    # ---------------- 运行 ----------------
    def _build_run_tab(self, nb):
        tab = ttk.Frame(nb, padding=10)
        nb.add(tab, text="运行")
        tab.columnconfigure(1, weight=1)
        r = 0

        def kv(text):
            nonlocal r
            ttk.Label(tab, text=text, font=FONT).grid(row=r, column=0, sticky="w", pady=3)
            lbl = ttk.Label(tab, text="-", font=FONT_B)
            lbl.grid(row=r, column=1, sticky="w", padx=6)
            r += 1
            return lbl

        self.v_lane = kv("料道")
        self.v_rgb = kv("RGB")
        self.v_lab = kv("Lab")
        self.v_defect = kv("缺陷判定")
        self.v_order = kv("订单号")
        self.v_trig = kv("触发次数")
        r += 1

        self.defect_var = tk.BooleanVar(value=bool(self.cfg["defect"].get("enabled")))
        ttk.Checkbutton(tab, text="启用缺陷检测（斑点/污渍/色差）", variable=self.defect_var,
                        command=self._on_defect_toggle).grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(2, 2))
        r += 1

        self.lbl_run_plc = ttk.Label(tab, text="", font=("Microsoft YaHei", 8), foreground="#555555",
                                     wraplength=400, justify="left")
        self.lbl_run_plc.grid(row=r, column=0, columnspan=2, sticky="w", pady=(8, 2))
        r += 1

        row = ttk.Frame(tab)
        row.grid(row=r, column=0, columnspan=2, sticky="w", pady=8)
        ttk.Button(row, text="手动量一次", width=14, command=self.manual_trigger).pack(side="left")
        ttk.Button(row, text="清空统计", width=10, command=self.clear_stats).pack(side="left", padx=8)
        r += 1

        ttk.Label(tab, text="流程：其他程序告诉我们是哪个口 → 相机量出纱的 RGB/Lab → 回传给其他程序\n"
                           "颜色和订单由对方匹配，本程序不分类、不查库。",
                  font=("Microsoft YaHei", 8), foreground="#777777", justify="left").grid(
            row=r, column=0, columnspan=2, sticky="w", pady=(4, 0))

    # ---------------- 参数 ----------------
    def _build_param_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        nb.add(tab, text="参数")
        v = self.cfg["vision"]
        c = self.cfg["camera"]
        r = 0
        tab.columnconfigure(1, weight=1)

        def label(text, hint=""):
            nonlocal r
            ttk.Label(tab, text=text, font=FONT).grid(row=r, column=0, sticky="w", pady=3)
            if hint:
                ttk.Label(tab, text=hint, font=("Microsoft YaHei", 8), foreground="#777777").grid(
                    row=r, column=2, sticky="w", padx=4)

        def scale_row(text, lo, hi, init, cb, hint=""):
            nonlocal r
            label(text, hint)
            var = tk.DoubleVar(value=init)
            s = ttk.Scale(tab, from_=lo, to=hi, variable=var, orient="horizontal",
                          command=lambda _v, cb=cb, var=var: cb(var.get()))
            s.grid(row=r, column=1, sticky="ew", padx=6)
            ttk.Label(tab, textvariable=var, font=FONT, width=6).grid(row=r, column=3, sticky="e")
            r += 1
            return s

        def spin_row(text, lo, hi, init, cb, hint=""):
            nonlocal r
            label(text, hint)
            var = tk.IntVar(value=init)
            sp = ttk.Spinbox(tab, from_=lo, to=hi, textvariable=var, width=8, font=FONT,
                             command=lambda cb=cb, var=var: cb(var.get()))
            sp.grid(row=r, column=1, sticky="w", padx=6)
            sp.bind("<FocusOut>", lambda _e, cb=cb, var=var: cb(var.get()))
            r += 1
            return sp

        def entry_row(text, init, cb, hint=""):
            nonlocal r
            label(text, hint)
            var = tk.StringVar(value=str(init))
            e = ttk.Entry(tab, textvariable=var, width=16, font=FONT)
            e.grid(row=r, column=1, sticky="w", padx=6)
            e.bind("<FocusOut>", lambda _e, cb=cb, var=var: cb(var.get()))
            e.bind("<Return>", lambda _e, cb=cb, var=var: cb(var.get()))
            r += 1
            return var

        def set_de(val):
            v["delta_e_max"] = round(float(val), 1)

        def set_diff(val):
            v["diff_threshold"] = int(float(val))

        def set_area(val):
            v["min_area_ratio"] = round(float(val) / 1000.0, 5)

        def set_idx(val):
            c["index"] = max(0, int(val))

        def set_res(val):
            try:
                w, h = str(val).lower().split("x")
                c["width"], c["height"] = int(w), int(h)
            except Exception:
                pass

        scale_row("色差阈值 ΔE", 5, 60, v["delta_e_max"], set_de, "越小越严格")
        scale_row("背景差阈值", 10, 120, v["diff_threshold"], set_diff, "越大越不敏感")
        scale_row("最小面积(‰)", 1, 40, v["min_area_ratio"] * 1000, set_area)
        spin_row("投票帧数", 1, 10, v["vote_frames"],
                 lambda x: v.__setitem__("vote_frames", max(1, int(x))))
        spin_row("集色超时(ms)", 100, 3000, v["collect_ms"],
                 lambda x: v.__setitem__("collect_ms", max(100, int(x))))
        r += 1
        ttk.Label(tab, text="— 相机 —", font=FONT_B).grid(row=r, column=0, sticky="w", pady=(8, 3))
        r += 1
        spin_row("相机序号", 0, 9, c["index"], set_idx, hint="改完重新打开相机")
        entry_row("分辨率", f"{c['width']}x{c['height']}", set_res, hint="如 1280x720")
        self.wb_var = tk.BooleanVar(value=bool(c.get("auto_wb", True)))
        ttk.Label(tab, text="自动白平衡", font=FONT).grid(row=r, column=0, sticky="w", pady=3)
        ttk.Checkbutton(tab, text="跟随环境（取消=锁定）", variable=self.wb_var,
                        command=self._on_auto_wb).grid(row=r, column=1, columnspan=2, sticky="w", padx=6)
        r += 1

        ttk.Label(tab, text="— 图像调节（画面暗时用）—", font=FONT_B).grid(
            row=r, column=0, columnspan=4, sticky="w", pady=(10, 3))
        r += 1
        self.img_vars = {}
        ctrl = c.get("controls") or {}
        for key, text, lo, hi in (("brightness", "亮度", 0, 255), ("contrast", "对比度", 0, 100),
                                  ("saturation", "饱和度", 0, 100), ("gain", "增益", 0, 100)):
            label(text)
            var = tk.DoubleVar(value=ctrl.get(key, 0))
            self.img_vars[key] = var
            ttk.Scale(tab, from_=lo, to=hi, variable=var, orient="horizontal",
                      command=lambda _v, k=key, vv=var: self._on_image_ctl(k, vv.get())
                      ).grid(row=r, column=1, sticky="ew", padx=6)
            ttk.Label(tab, textvariable=var, font=FONT, width=6).grid(row=r, column=3, sticky="e")
            r += 1

        row = ttk.Frame(tab)
        row.grid(row=r, column=0, columnspan=4, sticky="w", pady=(4, 2))
        ttk.Button(row, text="重新自动曝光", width=14, command=self.recalibrate).pack(side="left")
        ttk.Button(row, text="刷新当前值", width=12, command=self.sync_image_controls).pack(side="left", padx=6)
        r += 1
        self.lbl_bright = ttk.Label(tab, text="", font=("Microsoft YaHei", 8), foreground="#555555",
                                    wraplength=340, justify="left")
        self.lbl_bright.grid(row=r, column=0, columnspan=4, sticky="w")
        r += 1
        self.lbl_roi = ttk.Label(tab, text="", font=("Microsoft YaHei", 8), foreground="#555555",
                                 wraplength=340, justify="left")
        self.lbl_roi.grid(row=r, column=0, columnspan=4, sticky="w", pady=(8, 0))
        self._update_roi_label()
        r += 1

        ttk.Label(tab, text="— 缺陷检测（斑点/污渍/色差）—", font=FONT_B).grid(
            row=r, column=0, columnspan=4, sticky="w", pady=(12, 3))
        r += 1
        ttk.Label(tab, text="启用", font=FONT).grid(row=r, column=0, sticky="w", pady=3)
        ttk.Checkbutton(tab, text="每团纱判定一次（约 +100~200ms）", variable=self.defect_var,
                        command=self._on_defect_toggle).grid(
            row=r, column=1, columnspan=2, sticky="w", padx=6)
        r += 1
        dc = self.cfg["defect"]["inspect"]["defect"]
        dc_yarn = self.cfg["defect"]["inspect"]["yarn"]
        scale_row("缺陷 ΔE 阈值", 5, 40, dc.get("defect_de_thr", 15.0),
                  lambda x: dc.__setitem__("defect_de_thr", round(float(x), 1)), "越小越严")
        spin_row("缺陷最小面积(px)", 50, 5000, dc.get("min_defect_area", 300),
                 lambda x: dc.__setitem__("min_defect_area", max(50, int(x))), hint="小于它不算缺陷")
        spin_row("纱最小面积(px)", 200, 100000, dc_yarn.get("min_area", 2000),
                 lambda x: dc_yarn.__setitem__("min_area", max(200, int(x))))

    # ---------------- 对接（与服务器上其他程序） ----------------
    def _build_link_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        nb.add(tab, text="对接")
        tab.columnconfigure(1, weight=1)
        inc = self.cfg["link"]["inbound"]
        out = self.cfg["link"]["outbound"]
        f = out.get("fields") or {}
        self.link_vars = {}
        r = 0

        def row(text, key, init, values=None, hint=""):
            nonlocal r
            ttk.Label(tab, text=text, font=FONT).grid(row=r, column=0, sticky="w", pady=3)
            var = tk.StringVar(value="" if init is None else str(init))
            self.link_vars[key] = var
            if values:
                w = ttk.Combobox(tab, textvariable=var, values=values, width=13, font=FONT,
                                 state="readonly")
            else:
                w = ttk.Entry(tab, textvariable=var, width=30, font=FONT)
            w.grid(row=r, column=1, sticky="we", padx=6)
            if hint:
                ttk.Label(tab, text=hint, font=("Microsoft YaHei", 8), foreground="#777777").grid(
                    row=r, column=2, sticky="w")
            r += 1
            return var

        ttk.Label(tab, text="— 上流：告诉我 4 个口里的哪一个 —", font=FONT_B).grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(0, 4))
        r += 1
        row("接收方式", "mode", inc.get("mode", "http_server"),
            ["http_server", "http_poll", "rtu", "manual"],
            hint="http_server=本机开端口；http_poll=去拉对方")
        row("监听端口", "port", inc.get("port", 8088))
        row("接口路径", "path", inc.get("path", "/api/lane"))
        row("口号字段", "lane_field", inc.get("lane_field", "lane"), hint="对方JSON里的字段名")
        row("订单号字段", "order_field", inc.get("order_field", ""), hint="可留空")
        row("货道号字段", "channel_field", inc.get("channel_field", ""), hint="只记日志，可留空")
        row("轮询地址", "poll_url", inc.get("poll_url", ""), hint="仅 http_poll 用")
        row("轮询周期(ms)", "poll_ms", inc.get("poll_ms", 300))
        row("轮询请求头", "headers_in", self._fmt_headers(inc.get("headers")),
            hint="格式 名称: 值")

        ttk.Label(tab, text="— 下流：把「料道 + Lab + 判定」回传 —", font=FONT_B).grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(10, 4))
        r += 1
        self.out_enabled = tk.BooleanVar(value=bool(out.get("enabled")))
        ttk.Checkbutton(tab, text="启用回传", variable=self.out_enabled).grid(
            row=r, column=0, columnspan=2, sticky="w")
        r += 1
        row("回传地址", "out_url", out.get("url", ""), hint="对方接收结果的接口")
        row("回传请求头", "headers_out", self._fmt_headers(out.get("headers")), hint="格式 名称: 值")
        row("回传-料道字段", "f_lane", f.get("lane", "lane"))
        row("回传-Lab字段", "f_lab", f.get("lab", "lab"))
        row("回传-判定字段", "f_exec", f.get("execution", "execution"), hint="OK / NG")
        row("回传-订单字段", "f_order", f.get("order_no", ""), hint="可留空")

        rowf = ttk.Frame(tab)
        rowf.grid(row=r, column=0, columnspan=3, sticky="w", pady=8)
        ttk.Button(rowf, text="应用并启动", width=13, command=self.apply_link).pack(side="left")
        ttk.Button(rowf, text="测试轮询", width=10, command=self.test_poll).pack(side="left", padx=6)
        ttk.Button(rowf, text="试回传", width=8, command=self.test_result).pack(side="left")
        ttk.Button(rowf, text="停止", width=7, command=self.stop_link).pack(side="left", padx=6)
        r += 1
        self.lbl_link = ttk.Label(tab, text="", font=("Microsoft YaHei", 8), foreground="#555555",
                                  wraplength=400, justify="left")
        self.lbl_link.grid(row=r, column=0, columnspan=3, sticky="w")
        r += 1
        ttk.Label(tab, text="对方返回示例：{\"lane\":3,\"production_no\":985222,\"channel\":1}　"
                           "无纱时 lane=0",
                  font=("Microsoft YaHei", 8), foreground="#777777", wraplength=400,
                  justify="left").grid(row=r, column=0, columnspan=3, sticky="w", pady=(6, 0))

    # ---------------- 串口（备用） ----------------
    def _build_plc_tab(self, nb):
        tab = ttk.Frame(nb, padding=8)
        nb.add(tab, text="串口(备用)")
        tab.columnconfigure(1, weight=1)
        p = self.cfg["plc"]
        t = p["trigger"]
        self.plc_vars = {}
        r = 0

        def row(text, key, init, values=None, hint=""):
            nonlocal r
            ttk.Label(tab, text=text, font=FONT).grid(row=r, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=str(init))
            self.plc_vars[key] = var
            if values:
                w = ttk.Combobox(tab, textvariable=var, values=values, width=14, font=FONT,
                                 state="readonly")
            else:
                w = ttk.Entry(tab, textvariable=var, width=16, font=FONT)
            w.grid(row=r, column=1, sticky="w", padx=6)
            if hint:
                ttk.Label(tab, text=hint, font=("Microsoft YaHei", 8), foreground="#777777").grid(
                    row=r, column=2, sticky="w")
            r += 1
            return var

        row("串口号", "port", p["port"], hint="设备管理器里看，如 COM3")
        row("波特率", "baud", p["baud"], ["4800", "9600", "19200", "38400", "57600", "115200"])
        row("数据位", "bytesize", p.get("bytesize", 8), ["8", "7"])
        row("校验位", "parity", p.get("parity", "N"), ["N", "E", "O"])
        row("停止位", "stopbits", p.get("stopbits", 1), ["1", "2"])
        row("从站地址", "slave_id", p.get("slave_id", 16), hint="现场是 16")
        row("触发寄存器", "address", t.get("address", 800), hint="H320=0x320=800")
        row("触发方式", "mode", t.get("mode", "flag"), ["flag", "counter"],
            hint="flag=有料1/无料0；counter=累加计数")
        row("通道模式", "lane_mode", t.get("lane_mode", "shared"), ["shared", "separate", "single"],
            hint="shared=共用标志位 / separate=4个寄存器 / single=1个寄存器存口号")
        row("通道数", "lane_count", t.get("lane_count", 4))
        row("轮询周期(ms)", "poll_ms", p.get("poll_ms", 100))
        row("料道名", "lane", t.get("lane", "1号料道"), hint="shared 模式用的名字")

        rw = p.get("result_write") or {}
        self.rw_enabled = tk.BooleanVar(value=bool(rw.get("enabled")))
        ttk.Checkbutton(tab, text="识别结果回写给下流（料道 + 颜色码）", variable=self.rw_enabled).grid(
            row=r, column=0, columnspan=3, sticky="w", pady=(8, 2))
        r += 1
        row("回写-料道地址", "rw_lane", rw.get("lane_address") if rw.get("lane_address") is not None else "")
        row("回写脉冲(ms)", "rw_pulse", rw.get("pulse_ms", 0), hint="0=写后不清零")
        r += 1

        rowf = ttk.Frame(tab)
        rowf.grid(row=r, column=0, columnspan=3, sticky="w", pady=6)
        ttk.Button(rowf, text="应用并连接", width=14, command=self.apply_plc).pack(side="left")
        ttk.Button(rowf, text="断开", width=8, command=self.disconnect_plc).pack(side="left", padx=8)
        ttk.Button(rowf, text="读一次试试", width=12, command=self.test_read).pack(side="left")
        r += 1
        self.lbl_plc_tab = ttk.Label(tab, text="", font=("Microsoft YaHei", 8), foreground="#555555",
                                     wraplength=400, justify="left")
        self.lbl_plc_tab.grid(row=r, column=0, columnspan=3, sticky="w", pady=(4, 0))

    def _build_log(self):
        frame = ttk.Frame(self.root, padding=(8, 6))
        frame.grid(row=2, column=0, sticky="ew")
        cols = ("time", "level", "lane", "rgb", "lab", "order", "msg")
        heads = {"time": "时间", "level": "级别", "lane": "料道", "rgb": "RGB",
                 "lab": "Lab", "order": "订单号", "msg": "说明"}
        widths = {"time": 70, "level": 60, "lane": 80, "rgb": 120, "lab": 150,
                  "order": 140, "msg": 560}
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", height=8)
        for c in cols:
            self.tree.heading(c, text=heads[c])
            self.tree.column(c, width=widths[c], anchor="w", stretch=(c == "msg"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.tag_configure("WARN", foreground="#b26a00")
        self.tree.tag_configure("ERROR", foreground="#c02020")

    # ================= 主循环 =================
    def _tick(self):
        if self._closing:
            return
        try:
            self._drain_events()
            if self.runner is not None:
                frame, det, seq = self.runner.latest()
                if frame is not None and seq != self._last_seq:
                    self._last_seq = seq
                    self._last_det = det
                    self._show(frame)
            self._stat_tick += 1
            if self._stat_tick % 8 == 0:
                self._update_status()
        except Exception as e:
            print("界面刷新异常:", e)
        self.root.after(33, self._tick)

    def _drain_events(self):
        n = 0
        while n < 40:
            try:
                ev = self.events.get_nowait()
            except queue.Empty:
                break
            n += 1
            self._append_log(ev)

    def _append_log(self, ev):
        rgb = ev.get("rgb")
        lab = ev.get("lab")
        row = (
            time.strftime("%H:%M:%S", time.localtime(ev.get("ts", time.time()))),
            ev.get("level", "INFO"),
            ev.get("lane") or "-",
            f"{rgb[0]},{rgb[1]},{rgb[2]}" if rgb else "-",
            f"{lab[0]:.1f},{lab[1]:.1f},{lab[2]:.1f}" if lab else "-",
            ev.get("order_no") or "-",
            ev.get("message", ""),
        )
        tags = (ev.get("level"),) if ev.get("level") in ("WARN", "ERROR") else ()
        self.tree.insert("", "end", values=row, tags=tags)
        kids = self.tree.get_children()
        if len(kids) > 800:
            self.tree.delete(kids[0])
        self.tree.yview_moveto(1.0)

    def _show(self, frame):
        cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
        if cw < 20 or ch < 20:
            return
        h, w = frame.shape[:2]
        s = min(cw / w, ch / h)
        nw, nh = max(1, int(w * s)), max(1, int(h * s))
        img = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        img = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        self._photo = ImageTk.PhotoImage(Image.fromarray(img))
        ox, oy = (cw - nw) // 2, (ch - nh) // 2
        self._view = (ox, oy, nw / float(w), w, h)
        if self._img_item is None:
            self._img_item = self.canvas.create_image(cw // 2, ch // 2, image=self._photo)
        else:
            self.canvas.itemconfig(self._img_item, image=self._photo)
            self.canvas.coords(self._img_item, cw // 2, ch // 2)

    def _on_canvas_resize(self, _e):
        self._img_item = None
        self.canvas.delete("all")

    # ---------------- 鼠标框选检测区 ----------------
    def _to_image(self, cx, cy):
        ox, oy, s, w, h = self._view
        return (cx - ox) / max(s, 1e-6), (cy - oy) / max(s, 1e-6)

    def _on_drag_start(self, e):
        self._drag = (e.x, e.y)
        if self._drag_item is not None:
            self.canvas.delete(self._drag_item)
        self._drag_item = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#ffcc00", width=2)

    def _on_drag_move(self, e):
        if self._drag and self._drag_item is not None:
            self.canvas.coords(self._drag_item, self._drag[0], self._drag[1], e.x, e.y)

    def _on_drag_end(self, e):
        if not self._drag:
            return
        x0, y0 = self._drag
        self._drag = None
        if self._drag_item is not None:
            self.canvas.delete(self._drag_item)
            self._drag_item = None
        if abs(e.x - x0) < 15 or abs(e.y - y0) < 15:
            return
        ox, oy, s, w, h = self._view
        ix0, iy0 = self._to_image(min(x0, e.x), min(y0, e.y))
        ix1, iy1 = self._to_image(max(x0, e.x), max(y0, e.y))
        nx0, ny0 = max(0.0, ix0 / w), max(0.0, iy0 / h)
        nx1, ny1 = min(1.0, ix1 / w), min(1.0, iy1 / h)
        if nx1 - nx0 < 0.05 or ny1 - ny0 < 0.05:
            return
        self.cfg["vision"]["roi"] = [round(nx0, 4), round(ny0, 4),
                                     round(nx1 - nx0, 4), round(ny1 - ny0, 4)]
        if self.runner is not None:
            self.runner.detector.reset_background()
        self._update_roi_label()
        self._toast("检测区已设置，请重新采集空带背景")

    def _on_roi_reset(self, _e):
        self.cfg["vision"]["roi"] = [0.0, 0.0, 1.0, 1.0]
        if self.runner is not None:
            self.runner.detector.reset_background()
        self._update_roi_label()
        self._toast("检测区已重置为整幅画面")

    def _update_roi_label(self):
        x, y, w, h = self.cfg["vision"]["roi"]
        self.lbl_roi.configure(
            text=f"检测区 {x*100:.0f}%,{y*100:.0f}%  宽{w*100:.0f}% 高{h*100:.0f}%"
                 f"　（画面上拖框重设，右键重置）")

    # ================= 状态刷新 =================
    def _update_status(self):
        if self.camera.opened:
            txt = f"相机：{self.camera.props_text()}"
            if self._last_det and self._last_det.get("brightness") is not None:
                txt += f" | 亮度{self._last_det['brightness']:.0f}"
            self.lbl_cam.configure(text=txt)
        else:
            self.lbl_cam.configure(text="相机：未打开")

        if self.runner is None:
            self.lbl_plc.configure(text="对接：未启动")
            self.lbl_plc_tab.configure(text="未连接（打开相机后自动启动）")
        else:
            mode = self.cfg["link"]["inbound"].get("mode", "http_server")
            st = self.runner.plc_status() if mode == "rtu" else self.runner.link_status()
            self.lbl_plc.configure(text=f"对接：{st[:60]}")
            self.lbl_plc_tab.configure(text=st)
            self.lbl_link.configure(text=st)
            self.v_trig.configure(text=str(self.runner.trigger_count))
            lr = self.runner.last_result
            if lr:
                self.v_lane.configure(text=lr.get("lane") or "-")
                rgb = lr.get("rgb")
                self.v_rgb.configure(text=f"{rgb[0]},{rgb[1]},{rgb[2]}" if rgb else "-")
                lab = lr.get("lab")
                self.v_lab.configure(text=f"{lab[0]:.1f},{lab[1]:.1f},{lab[2]:.1f}" if lab else "-")
                d = lr.get("defect")
                if d and d.get("ok"):
                    j = d.get("judgment")
                    names = "、".join(TYPE_CN.get(t, t) for t in (d.get("types") or []))
                    self.v_defect.configure(text=f"{j}{(' ' + names) if names else ''}")
                else:
                    self.v_defect.configure(text="-")
                self.v_order.configure(text=lr.get("order_no") or "-")

        if self._last_det:
            b = self._last_det.get("brightness")
            if b is not None and b < 22:
                self.lbl_stat.configure(text=f"画面偏暗（{b:.0f}），建议补光", foreground="#b26a00")
                return
        if self.runner is not None and self.runner.error:
            self.lbl_stat.configure(text=self.runner.error, foreground="#c02020")
        else:
            self.lbl_stat.configure(text="运行中", foreground="#1a6b1a")

    # ================= 相机 =================
    def toggle_camera(self):
        if self.runner is not None:
            self.stop_camera()
            return
        if not self.camera.open():
            messagebox.showerror("相机", self.camera.error or "打开相机失败")
            return
        self.runner = JobRunner(self.cfg, self.camera, self.log)
        self.runner.on_event = lambda ev: self.events.put(ev)
        self.runner.start()
        self.btn_cam.configure(text="关闭相机")
        self.sync_image_controls()
        self._toast(f"相机已打开，亮度 {self.camera.auto_brightness:.0f}，正在自动采集空带背景")

    def stop_camera(self):
        if self.runner is not None:
            self.runner.stop()
            self.runner.join(timeout=2.0)
            self.runner = None
        self.camera.close()
        self.btn_cam.configure(text="打开相机")
        self._img_item = None
        self.canvas.delete("all")

    def capture_bg(self):
        if self.runner is None:
            messagebox.showinfo("提示", "请先打开相机")
            return
        self.runner.request_background()

    # ================= 图像调节 =================
    def _on_auto_wb(self):
        on = bool(self.wb_var.get())
        self.cfg["camera"]["auto_wb"] = on
        self.camera.set_auto_wb(on)
        self._toast("白平衡：自动" if on else "白平衡：已锁定")

    def _on_defect_toggle(self):
        on = bool(self.defect_var.get())
        self.cfg["defect"]["enabled"] = on
        if self.runner is not None:
            self.runner.defect.set_enabled(on)
        self.save_config(silent=True)
        self._toast("缺陷检测：已开启" if on else "缺陷检测：已关闭（只量色）")

    def _on_image_ctl(self, key, val):
        self.cfg["camera"].setdefault("controls", {})[key] = int(val)
        self.camera.set_control(key, val)

    def sync_image_controls(self):
        for key, var in getattr(self, "img_vars", {}).items():
            v = self.camera.get_control(key)
            if v is not None:
                var.set(round(v))
        b = self.camera.auto_brightness
        self.lbl_bright.configure(
            text=f"当前画面亮度 {b:.0f}（一般 60~140 合适）；曝光设置值={self.camera.auto_exposure_value}")

    def recalibrate(self):
        b = self.camera.recalibrate()
        if b is None:
            messagebox.showinfo("提示", "请先打开相机")
            return
        self.sync_image_controls()
        tip = "" if b >= 40 else "　仍偏暗：开补光或手动调亮度/增益"
        self._toast(f"已重新自动曝光，亮度 {b:.0f}{tip}")

    # ================= 对接（HTTP） =================
    @staticmethod
    def _fmt_headers(d):
        return "; ".join(f"{k}: {v}" for k, v in (d or {}).items())

    @staticmethod
    def _parse_headers(text):
        out = {}
        for part in str(text).replace("\n", ";").split(";"):
            if ":" in part:
                k, v = part.split(":", 1)
                k, v = k.strip(), v.strip()
                if k:
                    out[k] = v
        return out

    def test_poll(self):
        """按当前填的地址+请求头拉一次，看看对方返回什么。"""
        import json
        import urllib.request
        url = self.link_vars["poll_url"].get().strip()
        if not url:
            messagebox.showinfo("提示", "轮询地址为空")
            return
        headers = self._parse_headers(self.link_vars["headers_in"].get())
        try:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=3) as r:
                text = r.read().decode("utf-8", errors="replace")
        except Exception as e:
            messagebox.showerror("测试轮询", f"失败：{type(e).__name__}: {e}")
            return
        try:
            pretty = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except Exception:
            pretty = text
        messagebox.showinfo("测试轮询", f"返回：\n{pretty[:800]}")

    def test_result(self):
        """按填的地址发一条示例结果，用来确认真实的回传路径。"""
        import json
        import urllib.error
        import urllib.request
        url = self.link_vars["out_url"].get().strip()
        if not url:
            messagebox.showinfo("提示", "回传地址为空")
            return
        headers = self._parse_headers(self.link_vars["headers_out"].get())
        headers.setdefault("Content-Type", "application/json")
        body = json.dumps({"lane": 3, "lab": [32, 79, -108], "execution": "OK"}).encode()
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=3) as r:
                code = getattr(r, "status", 200)
                text = r.read().decode("utf-8", errors="replace")[:300]
            messagebox.showinfo("试回传", f"HTTP {code}\n{text or '（空响应）'}")
        except urllib.error.HTTPError as e:
            messagebox.showerror("试回传", f"HTTP {e.code} {e.reason}\n地址可能不对，问对方要准确路径")
        except Exception as e:
            messagebox.showerror("试回传", f"{type(e).__name__}: {e}")

    def apply_link(self):
        inc = self.cfg["link"]["inbound"]
        out = self.cfg["link"]["outbound"]
        try:
            inc["mode"] = self.link_vars["mode"].get()
            inc["port"] = int(float(self.link_vars["port"].get() or 8088))
            inc["path"] = self.link_vars["path"].get().strip() or "/api/lane"
            inc["lane_field"] = self.link_vars["lane_field"].get().strip() or "lane"
            inc["order_field"] = self.link_vars["order_field"].get().strip()
            inc["channel_field"] = self.link_vars["channel_field"].get().strip()
            inc["poll_url"] = self.link_vars["poll_url"].get().strip()
            inc["poll_ms"] = max(50, int(float(self.link_vars["poll_ms"].get() or 300)))
            inc["headers"] = self._parse_headers(self.link_vars["headers_in"].get())
            out["enabled"] = bool(self.out_enabled.get())
            out["url"] = self.link_vars["out_url"].get().strip()
            out["headers"] = self._parse_headers(self.link_vars["headers_out"].get())
            out.setdefault("fields", {})
            out["fields"]["lane"] = self.link_vars["f_lane"].get().strip() or "lane"
            out["fields"]["lab"] = self.link_vars["f_lab"].get().strip() or "lab"
            out["fields"]["execution"] = self.link_vars["f_exec"].get().strip() or "execution"
            out["fields"]["order_no"] = self.link_vars["f_order"].get().strip()
        except ValueError as e:
            messagebox.showerror("对接", f"参数格式不对：{e}")
            return
        self.save_config(silent=True)
        if self.runner is None:
            self._toast("参数已保存，打开相机会自动启动对接")
            return
        self.runner.link.stop()
        self.runner.link.link = self.cfg["link"]
        ok, msg = self.runner.link.start_inbound()
        self.lbl_link.configure(text=self.runner.link_status())
        self._update_status()
        if ok:
            self._toast(f"对接已启动：{msg}")
        else:
            messagebox.showwarning("对接", msg)

    def stop_link(self):
        if self.runner is not None:
            self.runner.link.stop()
        self._toast("对接监听已停止")
        self._update_status()

    # ================= PLC / API =================
    @staticmethod
    def _opt_int(text):
        s = str(text).strip()
        return int(float(s)) if s else None

    def apply_plc(self):
        p = self.cfg["plc"]
        t = p["trigger"]
        rw = p.setdefault("result_write", {})
        try:
            p["port"] = self.plc_vars["port"].get().strip()
            p["baud"] = int(float(self.plc_vars["baud"].get()))
            p["bytesize"] = int(self.plc_vars["bytesize"].get())
            p["parity"] = self.plc_vars["parity"].get()
            p["stopbits"] = int(self.plc_vars["stopbits"].get())
            p["slave_id"] = int(float(self.plc_vars["slave_id"].get()))
            t["address"] = int(float(self.plc_vars["address"].get()))
            t["mode"] = self.plc_vars["mode"].get()
            t["lane_mode"] = self.plc_vars["lane_mode"].get()
            t["lane_count"] = max(1, int(float(self.plc_vars["lane_count"].get() or 4)))
            p["poll_ms"] = int(float(self.plc_vars["poll_ms"].get()))
            t["lane"] = self.plc_vars["lane"].get().strip() or "1号料道"
            rw["enabled"] = bool(self.rw_enabled.get())
            rw["lane_address"] = self._opt_int(self.plc_vars["rw_lane"].get())
            rw["pulse_ms"] = max(0, int(float(self.plc_vars["rw_pulse"].get() or 0)))
        except ValueError as e:
            messagebox.showerror("PLC", f"参数格式不对：{e}")
            return
        self.save_config(silent=True)
        if self.runner is not None:
            self.runner.last_flag = 0
            self.runner.last_flags = []
            ok = self.runner.connect_plc()
            self._update_status()
            if not ok:
                messagebox.showwarning("PLC", f"连接失败：{self.runner.plc_error}")
            else:
                self._toast("PLC 已连接")
        else:
            self._toast("参数已保存，打开相机会自动连接")

    def disconnect_plc(self):
        if self.runner is not None:
            self.runner.disconnect_plc()
        self._update_status()

    def test_read(self):
        if self.runner is None or self.runner.plc is None:
            messagebox.showinfo("提示", "PLC 未连接")
            return
        try:
            addr = int(float(self.plc_vars["address"].get()))
            vals = self.runner.plc.read_registers(addr, 1)
            messagebox.showinfo("读寄存器", f"地址 {addr} 的值 = {vals}")
        except Exception as e:
            messagebox.showerror("读寄存器", str(e))

    # ================= 其它 =================
    def manual_trigger(self):
        if self.runner is None:
            messagebox.showinfo("提示", "请先打开相机")
            return
        self.runner.trigger_now()
        self._toast("已手动量一次")

    def clear_stats(self):
        if self.runner is not None:
            self.runner.trigger_count = 0
            self.runner.last_result = None

    def save_config(self, silent=False):
        try:
            self.cfg["colors"] = self.library.to_config()
            from core.config import save_config as _save
            _save(self.cfg_path, self.cfg)
            if not silent:
                self._toast(f"配置已保存：{self.cfg_path}")
        except Exception as e:
            messagebox.showerror("保存配置", str(e))

    def _toast(self, text):
        self.lbl_stat.configure(text=text, foreground="#1a4f8a")

    def on_close(self):
        self._closing = True
        try:
            self.save_config(silent=True)
        except Exception:
            pass
        try:
            if self.runner is not None:
                self.runner.stop()
                self.runner.join(timeout=1.5)
            self.camera.close()
        except Exception:
            pass
        self.root.after(100, self.root.destroy)
