"""在已识别的色纱区域内检测缺陷：斑点(spot) / 污渍(stain) / 色差(color_diff)。

思路：
  - 参考色：取该纱带 LAB 的中位数（对噪声与小缺陷稳健）。
  - 候选缺陷：像素与参考色的 LAB 距离超过阈值即判为候选（对斑点/大污渍/长段色差统一有效）。
  - 分类（按缺陷块相对整根纱的统计量）：
      * ΔL* 明显为负（变暗）            -> 污渍 stain
      * 沿纱长度方向占比大（长段偏移）  -> 色差 color_diff
      * (Δa*,Δb*) 色度偏差大           -> 斑点 spot
      * 其余整体偏差                    -> 色差 color_diff
  - 面积 ≥ min_defect_area 才算“比较大的”缺陷；存在即判 FAIL。
"""
import cv2
import numpy as np

from .color import bgr_to_lab, delta_e_ciede2000
from .utils import get, bbox_of


def _components(binary):
    """连通域 -> list of {mask, bbox, area}。"""
    num, labels, stats, _ = cv2.connectedComponentsWithStats(binary.astype(np.uint8), 8)
    comps = []
    for i in range(1, num):
        x, y, w, h, area = [int(v) for v in stats[i]]
        comps.append({'mask': labels == i, 'bbox': (x, y, w, h), 'area': area})
    return comps


def analyze_yarn(frame_bgr, mask_bool, cfg):
    """分析单根纱带，返回 LAB 统计、缺陷列表与判定。"""
    lab = bgr_to_lab(frame_bgr).astype(np.float32)
    ys, xs = np.where(mask_bool)
    if len(ys) == 0:
        return None

    yarn_lab = lab[ys, xs]
    ref = np.median(yarn_lab, axis=0)           # 参考色（中位数，对局部缺陷稳健）

    # 排除“明显比纱身亮”的像素：白色筒芯端面、高光、褶皱亮边等结构性的亮区，
    # 它们不是颜色缺陷，不参与参考色统计，也不参与缺陷判定。
    exclude_bright = get(cfg, 'defect', 'exclude_bright_dl', 15.0)
    if exclude_bright and exclude_bright > 0:
        dL_all = lab[..., 0] - ref[0]
        core = mask_bool & (dL_all <= exclude_bright)
        if core.sum() > 100:                    # 排除后仍要有足够像素才算有效
            mask_bool = core
            ys, xs = np.where(mask_bool)
            yarn_lab = lab[ys, xs]
            ref = np.median(yarn_lab, axis=0)   # 用纱身真实颜色重算参考色

    mean = yarn_lab.mean(axis=0)
    yb = bbox_of(mask_bool)                     # 纱带外接框，用于计算缺陷沿长度占比

    # 候选缺陷：像素与整根纱参考色的 LAB 距离（小斑点/大污渍/长段色差统一有效）
    dref = np.sqrt(((lab - ref) ** 2).sum(axis=2))
    cand = (dref > get(cfg, 'defect', 'defect_de_thr', 15.0)) & mask_bool
    cand = cv2.morphologyEx(cand.astype(np.uint8), cv2.MORPH_OPEN,
                            np.ones((3, 3), np.uint8))   # 去掉孤立噪点
    min_area = get(cfg, 'defect', 'min_defect_area', 300)
    min_de = get(cfg, 'defect', 'min_defect_de', 12.0)
    stain_dl = get(cfg, 'defect', 'stain_dl_thr', 12.0)
    spot_dab = get(cfg, 'defect', 'spot_dab_thr', 10.0)
    min_ratio = get(cfg, 'defect', 'color_diff_min_ratio', 0.10)

    defects = []
    for c in _components(cand):
        if c['area'] < min_area:
            continue
        m = c['mask']
        mlab = lab[m].mean(axis=0)
        de = float(np.asarray(delta_e_ciede2000(mlab, ref)))
        if de < min_de:                 # 均值 ΔE 太小 -> 视作噪声，滤除
            continue
        dL_ref = float(mlab[0] - ref[0])
        dab_ref = float(np.hypot(mlab[1] - ref[1], mlab[2] - ref[2]))
        cw, ch = c['bbox'][2], c['bbox'][3]
        if yb[2] >= yb[3]:   # 水平纱：沿 x 为长度方向
            ratio = cw / yb[2]
        else:                 # 垂直纱：沿 y 为长度方向
            ratio = ch / yb[3]
        # 分类：变暗->污渍；沿长度占比大->色差；色度偏移大->斑点；其余->色差
        if dL_ref < -stain_dl:
            dtype = 'stain'
        elif ratio >= min_ratio:
            dtype = 'color_diff'
        elif dab_ref > spot_dab:
            dtype = 'spot'
        else:
            dtype = 'color_diff'
        defects.append({
            'type': dtype, 'bbox': c['bbox'], 'area': c['area'],
            'length_ratio': round(ratio, 3),
            'mean_lab': [round(float(v), 2) for v in mlab],
            'de_to_ref': round(de, 2),
        })

    big = [d for d in defects if d['area'] >= min_area]
    judgment = 'FAIL' if big else 'PASS'

    return {
        'ref_lab': [round(float(v), 2) for v in ref],
        'mean_lab': [round(float(v), 2) for v in mean],
        'area': int(len(ys)),
        'bbox': yb,
        'defects': defects,
        'n_defects': len(defects),
        'judgment': judgment,
    }
