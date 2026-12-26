"""下游 20 通道的分配与占用管理。

规则（按现场要求）：
  * 颜色不绑定固定通道，任何通道都可以；
  * 唯一硬约束：同一个通道里不能出现两种颜色；
  * 通道一旦装了某种颜色，就锁定为该颜色，直到被释放（手动 / 超时 / PLC 信号）；
  * 同一颜色再次到来时，优先继续用那个已经装了该颜色的通道（不浪费通道）；
  * 20 个通道全被占用时，不打开任何通道。
"""

import time


class ChannelManager:
    def __init__(self, count=20, prefer_same_color=True):
        self.count = int(count)
        self.prefer_same_color = bool(prefer_same_color)
        self.channels = {}   # idx -> {"color","rgb","since","count"}
        for i in range(1, self.count + 1):
            self.channels[i] = {"color": None, "rgb": None, "since": 0.0, "count": 0}

    # ---------------- 分配 ----------------
    def alloc(self, color_name, rgb):
        """返回 (通道号, 说明)；无可用通道返回 (None, 原因)。"""
        if color_name and self.prefer_same_color:
            for idx in range(1, self.count + 1):
                ch = self.channels[idx]
                if ch["color"] == color_name:
                    ch["since"] = time.time()
                    ch["count"] += 1
                    return idx, f"沿用{idx}号（同色）"

        if color_name:
            for idx in range(1, self.count + 1):
                ch = self.channels[idx]
                if ch["color"] is None:
                    ch.update(color=color_name, rgb=rgb, since=time.time(), count=1)
                    return idx, f"分配{idx}号（空通道）"
            return None, f"{self.count}个通道已全部占用"

        # 未知颜色：占用任意空通道，避免它混进已有颜色的通道
        for idx in range(1, self.count + 1):
            if self.channels[idx]["color"] is None:
                name = "未知"
                self.channels[idx].update(color=name, rgb=rgb, since=time.time(), count=1)
                return idx, f"分配{idx}号（未知颜色兜底）"
        return None, f"{self.count}个通道已全部占用"

    def mark_sent(self, idx):
        ch = self.channels.get(idx)
        if not ch or ch["color"] is None:
            return
        ch["since"] = time.time()

    # ---------------- 释放 ----------------
    def release(self, idx):
        ch = self.channels.get(idx)
        if not ch or ch["color"] is None:
            return False
        ch.update(color=None, rgb=None, since=0.0, count=0)
        return True

    def release_all(self):
        for i in self.channels:
            self.channels[i].update(color=None, rgb=None, since=0.0, count=0)

    def expired(self, ttl_s, now=None):
        """定时释放：返回超时的通道号列表（只在 release.mode == timer 时用）。"""
        now = now or time.time()
        out = []
        for idx, ch in self.channels.items():
            if ch["color"] is not None and ch["since"] and (now - ch["since"]) >= ttl_s:
                out.append(idx)
        return out

    # ---------------- 查询 ----------------
    def occupied_count(self):
        return sum(1 for c in self.channels.values() if c["color"] is not None)

    def free_count(self):
        return self.count - self.occupied_count()

    def color_of(self, idx):
        return self.channels[idx]["color"]

    def snapshot(self):
        return {i: dict(v) for i, v in self.channels.items()}
