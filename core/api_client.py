"""订单查询 API 客户端：把「颜色名 + 料道名」发出去，拿回「订单号 + 货道号」。

接口形态在 config.json 的 api 段里配：方法、字段名、返回字段路径都做成可配的，
他们接口定下来以后只改配置，不用改代码。
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request


def _pick(obj, path, default=None):
    """按 "data.orderNo" / "data.list[0].channel" 这种路径取值。"""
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


class OrderApi:
    def __init__(self, cfg):
        self.cfg = cfg.get("api", {}) or {}

    @property
    def enabled(self):
        return bool(self.cfg.get("enabled")) and bool(self.cfg.get("url"))

    def status_text(self):
        if not self.enabled:
            return "未启用"
        return f"{self.cfg.get('method', 'POST')} {self.cfg.get('url')}"

    def query(self, color, lane):
        """返回 dict：ok / order_no / channel / raw / error / ms"""
        t0 = time.time()
        out = {"ok": False, "order_no": None, "channel": None, "raw": None, "error": "", "ms": 0.0}
        if not self.enabled:
            out["error"] = "API 未启用"
            out["ms"] = (time.time() - t0) * 1000
            return out

        req_map = self.cfg.get("request") or {"color": "color", "lane": "lane"}
        payload = dict(self.cfg.get("static") or {})
        for field, value in (("color", color), ("lane", lane)):
            name = req_map.get(field)
            if name:
                payload[name] = value

        url = self.cfg.get("url", "")
        method = str(self.cfg.get("method", "POST")).upper()
        headers = dict(self.cfg.get("headers") or {})
        timeout = float(self.cfg.get("timeout_s", 2.0))

        try:
            if method == "GET":
                qs = urllib.parse.urlencode(payload)
                full = url + ("&" if "?" in url else "?") + qs
                req = urllib.request.Request(full, headers=headers, method="GET")
            else:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers.setdefault("Content-Type", "application/json")
                req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            out["error"] = f"HTTP {e.code} {e.reason}"
            out["ms"] = (time.time() - t0) * 1000
            return out
        except Exception as e:
            out["error"] = f"{type(e).__name__}: {e}"
            out["ms"] = (time.time() - t0) * 1000
            return out

        out["raw"] = text
        out["ms"] = (time.time() - t0) * 1000
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            out["error"] = "返回不是 JSON"
            return out

        resp_map = self.cfg.get("response") or {}
        code_path = self.cfg.get("code_path")
        ok_values = self.cfg.get("code_ok_values")
        if code_path:
            code = _pick(data, code_path)
            if ok_values is not None and code not in ok_values:
                out["error"] = f"接口返回失败：{code_path}={code}"
                return out

        out["order_no"] = _pick(data, resp_map.get("order_no"))
        channel = _pick(data, resp_map.get("channel"))
        try:
            channel = int(channel)
        except (TypeError, ValueError):
            pass
        out["channel"] = channel
        out["ok"] = channel is not None
        if not out["ok"]:
            out["error"] = f"返回里没有货道号（路径 {resp_map.get('channel')}）"
        return out
