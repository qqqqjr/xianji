"""与服务器上其他程序对接：收「是哪个通道口」，回「料道 + 颜色」。

三种收法（config.link.inbound.mode）：
    http_server  我们开一个 HTTP 端口，对方 POST 过来（最省事，推荐）
    http_poll    我们定时去拉对方的接口
    rtu          走串口 Modbus（老办法，留作备用）
对方接口/字段名都在 config.json 里配，不写死在代码里。
"""

import json
import queue
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def pick(obj, path, default=None):
    """按 "data.orderNo" / "list[0].lane" 取值。"""
    if not path:
        return default
    cur = obj
    for part in str(path).split("."):
        name, _, idx = part.partition("[")
        if name:
            if not isinstance(cur, dict) or name not in cur:
                return default
            cur = cur[name]
        if idx:
            try:
                cur = cur[int(idx.rstrip("]"))]
            except (KeyError, IndexError, ValueError, TypeError):
                return default
    return cur


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "service": "color-sorter", "queue": self.server.hub.qsize()},
                          ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        cfg = self.server.hub_cfg
        n = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
        except json.JSONDecodeError:
            data = None
        ok, msg = self.server.hub.accept(data)
        body = json.dumps({"ok": ok, "msg": msg}, ensure_ascii=False).encode()
        code = 200 if ok else 400
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class OrderLink:
    def __init__(self, cfg, on_event=None):
        self.cfg = cfg
        self.link = cfg.get("link", {})
        self.on_event = on_event or (lambda ev: None)
        self.queue = queue.Queue(maxsize=200)
        self.server = None
        self.poller = None
        self.stop_event = threading.Event()
        self.last_in = None          # 最近收到的告知
        self.last_out = None         # 最近一次回传结果
        self._last_poll_key = None   # 轮询去重：(lane, 订单号)
        self.in_count = 0
        self.out_ok = 0
        self.out_err = 0
        self.error = ""

    # ---------------- 接收 ----------------
    def accept(self, data):
        """收到一条告知（HTTP 或轮询都走这里）。"""
        inc = self.link.get("inbound", {})
        lane_raw = pick(data, inc.get("lane_field", "lane"))
        try:
            lane = int(lane_raw)
        except (TypeError, ValueError):
            return False, f"缺少/无法解析口号：{inc.get('lane_field')}={lane_raw!r}"
        n = int(self.cfg["plc"]["trigger"].get("lane_count", 4))
        if lane < 1 or lane > n:
            return False, f"口号 {lane} 超出范围 1~{n}"

        item = {
            "ts": time.time(),
            "lane_index": lane - 1,
            "order_no": pick(data, inc.get("order_field")) if inc.get("order_field") else None,
            "expect_color": pick(data, inc.get("color_field")) if inc.get("color_field") else None,
            "channel": pick(data, inc.get("channel_field")) if inc.get("channel_field") else None,
            "raw": data,
        }
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            return False, "队列已满，丢弃"
        self.last_in = item
        self.in_count += 1
        return True, "ok"

    def take(self):
        try:
            return self.queue.get_nowait()
        except queue.Empty:
            return None

    def start_inbound(self):
        mode = self.link.get("inbound", {}).get("mode", "http_server")
        if mode == "http_server":
            return self._start_server()
        if mode == "http_poll":
            return self._start_poller()
        return True, "被动模式，等待手动触发"

    def _start_server(self):
        inc = self.link.get("inbound", {})
        port = int(inc.get("port", 8088))
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
        except OSError as e:
            self.error = str(e)
            return False, f"端口 {port} 被占用或无法监听：{e}"
        srv.hub = self
        srv.hub_cfg = self.cfg
        srv.daemon_threads = True
        self.server = srv
        threading.Thread(target=srv.serve_forever, daemon=True, name="link-http").start()
        return True, f"已监听 0.0.0.0:{port}{inc.get('path', '/')}，等待对方推送口号"

    def _start_poller(self):
        inc = self.link.get("inbound", {})
        url = inc.get("poll_url") or ""
        if not url:
            return False, "轮询地址为空"
        self.stop_event.clear()
        self.poller = threading.Thread(target=self._poll_loop, daemon=True, name="link-poll")
        self.poller.start()
        return True, f"每 {inc.get('poll_ms', 300)}ms 轮询 {url}"

    def _poll_loop(self):
        inc = self.link.get("inbound", {})
        url = inc["poll_url"]
        headers = dict(inc.get("headers") or {})
        interval = max(50, int(inc.get("poll_ms", 300))) / 1000.0
        while not self.stop_event.is_set():
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=float(inc.get("timeout_s", 2.0))) as r:
                    data = json.loads(r.read().decode("utf-8", errors="replace") or "{}")
                self._handle_poll(data, inc)
                self.error = ""
            except Exception as e:
                self.error = str(e)
            self.stop_event.wait(interval)

    def _handle_poll(self, data, inc):
        """把轮询返回到的「当前状态」转成一次触发。

        对方返回的是状态不是队列：lane 一直为 3 会连续返回几十次，
        所以必须做去重——只有 (lane, 订单号) 变化时才认作新的一团纱；
        lane<=0 表示没有纱，同时把去重状态清掉，下一团才能再次触发。
        """
        items = data
        if inc.get("items_path"):
            items = pick(data, inc.get("items_path"), [])
        if isinstance(items, dict):
            items = [items]
        for it in items or []:
            try:
                lane = int(pick(it, inc.get("lane_field", "lane")))
            except (TypeError, ValueError):
                continue
            order = pick(it, inc.get("order_field")) if inc.get("order_field") else None
            if lane <= 0:
                self._last_poll_key = None
                continue
            key = (lane, "" if order is None else str(order))
            if key == self._last_poll_key:
                continue
            self._last_poll_key = key
            self.accept(it)

    def stop(self):
        self.stop_event.set()
        if self.server is not None:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
            self.server = None

    # ---------------- 回传 ----------------
    def send_result(self, lane_index, lane_name, rgb, lab, order_no=None, defect=None):
        """把「料道 + RGB/Lab（+ 缺陷判定）」交给其他程序，由他们自己匹配颜色和订单。"""
        out = self.link.get("outbound", {})
        if not out.get("enabled"):
            return True, "回传未启用（只记录）"
        fields = out.get("fields") or {}
        d = defect or {}
        no_measure = rgb is None or lab is None
        if no_measure and str(out.get("on_no_measure", "ng")).lower() == "skip":
            return True, "未测到颜色，按配置不回传"
        payload = {}
        if fields.get("lane"):
            payload[fields["lane"]] = int(lane_index) + 1
        if fields.get("lane_name"):
            payload[fields["lane_name"]] = lane_name
        if fields.get("rgb"):
            payload[fields["rgb"]] = [int(v) for v in rgb] if rgb else None
        if fields.get("lab"):
            if no_measure:
                payload[fields["lab"]] = [0, 0, 0]      # 对方 lab 必填，不能给 null
            else:
                vals = [round(float(v), 2) for v in lab]
                if out.get("lab_round", False):
                    vals = [int(round(v)) for v in vals]
                payload[fields["lab"]] = vals
        if fields.get("execution"):
            emap = out.get("execution_map") or {"PASS": "OK", "FAIL": "NG", "NO_YARN": "OK"}
            payload[fields["execution"]] = "NG" if no_measure else emap.get(d.get("judgment"), "OK")
        if fields.get("defect"):
            payload[fields["defect"]] = d.get("judgment")
        if fields.get("defect_types"):
            payload[fields["defect_types"]] = list(d.get("types") or [])
        if fields.get("defect_area"):
            payload[fields["defect_area"]] = d.get("area")
        if fields.get("order_no") and order_no is not None:
            payload[fields["order_no"]] = order_no
        if fields.get("time"):
            payload[fields["time"]] = time.strftime("%Y-%m-%d %H:%M:%S")

        url = out.get("url") or ""
        if not url:
            return False, "回传地址为空"
        method = str(out.get("method", "POST")).upper()
        headers = dict(out.get("headers") or {})
        headers.setdefault("Content-Type", "application/json")

        t0 = time.time()
        try:
            if method == "GET":
                qs = urllib.parse.urlencode(payload, doseq=True)
                full = url + ("&" if "?" in url else "?") + qs
                req = urllib.request.Request(full, headers=headers, method="GET")
            else:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=float(out.get("timeout_s", 2.0))) as r:
                text = r.read().decode("utf-8", errors="replace")[:200]
            ms = (time.time() - t0) * 1000
            self.out_ok += 1
            self.last_out = {"ts": time.time(), "payload": payload, "ok": True, "ms": ms}
            return True, f"{json.dumps(payload, ensure_ascii=False)}（{ms:.0f}ms）{text[:60]}"
        except urllib.error.HTTPError as e:
            self.out_err += 1
            self.last_out = {"ts": time.time(), "payload": payload, "ok": False, "error": str(e)}
            return False, f"HTTP {e.code} {e.reason}"
        except Exception as e:
            self.out_err += 1
            self.last_out = {"ts": time.time(), "payload": payload, "ok": False, "error": str(e)}
            return False, f"{type(e).__name__}: {e}"

    # ---------------- 状态 ----------------
    def status_text(self):
        inc = self.link.get("inbound", {})
        out = self.link.get("outbound", {})
        mode = inc.get("mode", "http_server")
        if mode == "http_server":
            s = f"接收 监听:{inc.get('port')}" if self.server else "接收 未启动"
        elif mode == "http_poll":
            s = f"接收 轮询:{inc.get('poll_url') or '未填'}"
        else:
            s = "接收 手动/串口"
        s += f" | 已收{self.in_count}"
        s += f" | 回传 {'开' if out.get('enabled') else '关'}"
        s += f" 成功{self.out_ok}/失败{self.out_err}"
        if self.error:
            s += f" | {self.error}"
        return s
