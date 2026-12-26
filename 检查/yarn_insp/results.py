"""结果输出：仅终端打印（不写任何文件，适合长时间运行）。"""
import sys as _sys
import time

from .utils import get

# 缺陷类型 -> 中文名（终端/日志用）
TYPE_CN = {
    'spot': '斑点',
    'stain': '污渍',
    'color_diff': '色差',
}


def _ensure_utf8_streams():
    """Windows 控制台默认 GBK 无法输出 ⚠ 等字符会崩溃，强制 UTF-8。"""
    for s in (_sys.stdout, _sys.stderr):
        if s is None:
            continue
        reconf = getattr(s, 'reconfigure', None)
        if callable(reconf):
            try:
                reconf(encoding='utf-8')
            except Exception:
                pass


class OutputWriter:
    """只做终端输出：有 FAIL / 未识别到纱 时打印明细；正常运行仅周期性心跳。"""
    def __init__(self, cfg):
        _ensure_utf8_streams()
        self.cfg = cfg
        self.frame_id = 0
        self._last_beat = 0.0

    def write(self, result):
        self.frame_id += 1
        if not get(self.cfg, 'output', 'verbose', True):
            return

        yarns = result['yarns']
        now = time.time()

        if yarns and any(y['judgment'] == 'FAIL' for y in yarns):
            self._report(yarns, self.frame_id)
            self._last_beat = now
            return

        # 正常 PASS / 未识别到纱：只在心跳间隔打印，避免刷屏
        beat = float(get(self.cfg, 'output', 'heartbeat', 10.0))
        if beat > 0 and (now - self._last_beat) >= beat:
            if not yarns:
                print(f"[帧 {self.frame_id}] ⚠ 未识别到色纱（检查背景/光照/相机是否被遮挡）")
            else:
                print(f"[帧 {self.frame_id}] 运行中… 当前 PASS（无缺陷）")
            self._last_beat = now

    @staticmethod
    def _report(yarns, fid):
        """把 FAIL 纱的判定与缺陷明细用中文清晰打印到终端，并给出醒目异常提示。"""
        for yi, y in enumerate(yarns):
            if y['judgment'] != 'FAIL':
                continue
            lab = y['mean_lab']
            ref = y['ref_lab']
            print(f"[帧 {fid}] 色纱#{yi} 参考LAB=({ref[0]},{ref[1]},{ref[2]}) "
                  f"平均LAB=({lab[0]},{lab[1]},{lab[2]}) 面积={y['area']} -> ⚠ 异常 FAIL")
            for d in y['defects']:
                cn = TYPE_CN.get(d['type'], d['type'])
                x, yy, w, h = d['bbox']
                print(f"    └ 发现{cn}  位置=({x},{yy},{w},{h}) 面积={d['area']} "
                      f"ΔE={d['de_to_ref']} 占比={d['length_ratio']} "
                      f"色块LAB=({d['mean_lab'][0]},{d['mean_lab'][1]},{d['mean_lab'][2]})")
            print(f"    >>> ⚠ 该色纱检出 {y['n_defects']} 处缺陷，判定不合格！")

    def close(self):
        pass
