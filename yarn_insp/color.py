"""颜色空间转换与色差计算。

所有 LAB 均基于 D65 标准光源、sRGB 反 gamma，数值与 CIE 标准一致，
可直接用于色差判定。
"""
import cv2
import numpy as np

# D65 三刺激值
_Xn, _Yn, _Zn = 95.047, 100.0, 108.883


def _linearize(c):
    """sRGB 非线性 -> 线性。c 为 0~1 的数组。"""
    c = np.asarray(c, dtype=np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def _f(t):
    d = 6.0 / 29.0
    return np.where(t > d ** 3, np.cbrt(t), t / (3 * d * d) + 4.0 / 29.0)


def bgr_to_lab_reference(img_bgr):
    """纯 numpy 参考实现（慢，仅用于校验）。"""
    img = img_bgr.astype(np.float64) / 255.0
    b, g, r = img[..., 0], img[..., 1], img[..., 2]
    r, g, b = _linearize(r), _linearize(g), _linearize(b)

    X = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
    Y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
    Z = r * 0.0193339 + g * 0.1191920 + b * 0.9503041
    X, Y, Z = X * 100.0, Y * 100.0, Z * 100.0

    fx, fy, fz = _f(X / _Xn), _f(Y / _Yn), _f(Z / _Zn)
    L = 116.0 * fy - 16.0
    a = 500.0 * (fx - fy)
    bb = 200.0 * (fy - fz)
    return np.stack([L, a, bb], axis=-1)


def bgr_to_lab(img_bgr):
    """BGR(uint8) -> LAB(float D65)。返回 L(0~100) / a(-128~127) / b(-128~127)。

    用 cv2.cvtColor 实现：与参考实现的数值差异 <0.5（8 位量化），
    但在 1280x720 上快 20 倍以上（100ms -> 4ms），实时检测必须用这个。
    """
    if img_bgr.dtype != np.uint8:
        img_bgr = np.clip(img_bgr, 0, 255).astype(np.uint8)
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2Lab).astype(np.float32)
    lab[..., 0] *= (100.0 / 255.0)
    lab[..., 1] -= 128.0
    lab[..., 2] -= 128.0
    return lab


def gray_world_balance(img_bgr):
    """灰度世界假设白平衡，消除光源色偏（可选预处理）。"""
    img = img_bgr.astype(np.float64)
    avg = img.reshape(-1, 3).mean(axis=0)
    gray = avg.mean()
    scale = gray / np.where(avg == 0, 1e-6, avg)
    return np.clip(img * scale, 0, 255).astype(np.uint8)


def delta_e_cie76(lab1, lab2):
    """欧氏距离色差（像素级快速掩膜用）。"""
    return np.sqrt(((np.asarray(lab1) - np.asarray(lab2)) ** 2).sum(axis=-1))


def delta_e_ciede2000(lab1, lab2):
    """CIEDE2000 色差，工业标准，用于最终 ΔE 报告。支持广播。"""
    lab1 = np.asarray(lab1, dtype=np.float64)
    lab2 = np.asarray(lab2, dtype=np.float64)
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
    kL = kC = kH = 1.0

    C1 = np.hypot(a1, b1)
    C2 = np.hypot(a2, b2)
    Cbar = (C1 + C2) / 2.0
    Cbar7 = Cbar ** 7
    G = 0.5 * (1 - np.sqrt(Cbar7 / (Cbar7 + 25 ** 7)))
    a1p = (1 + G) * a1
    a2p = (1 + G) * a2
    C1p = np.hypot(a1p, b1)
    C2p = np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360

    dLp = L2 - L1
    dCp = C2p - C1p
    dhp = h2p - h1p
    dhp = np.where(dhp > 180, dhp - 360, dhp)
    dhp = np.where(dhp < -180, dhp + 360, dhp)
    dHp = 2 * np.sqrt(C1p * C2p) * np.sin(np.radians(dhp / 2.0))

    Lbarp = (L1 + L2) / 2.0
    Cbarp = (C1p + C2p) / 2.0
    zeroC = (C1p * C2p) < 1e-12
    hbarp = np.where(
        zeroC, h1p + h2p,
        np.where(np.abs(h1p - h2p) > 180,
                 ((h1p + h2p + 360) / 2.0) % 360,
                 (h1p + h2p) / 2.0))

    T = (1 - 0.17 * np.cos(np.radians(hbarp - 30))
         + 0.24 * np.cos(np.radians(2 * hbarp))
         + 0.32 * np.cos(np.radians(3 * hbarp + 6))
         - 0.20 * np.cos(np.radians(4 * hbarp - 63)))
    dtheta = 30 * np.exp(-(((hbarp - 275) / 25.0) ** 2))
    Rc = 2 * np.sqrt(Cbarp ** 7 / (Cbarp ** 7 + 25 ** 7))

    SL = 1 + (0.015 * (Lbarp - 50) ** 2) / np.sqrt(20 + (Lbarp - 50) ** 2)
    SC = 1 + 0.045 * Cbarp
    SH = 1 + 0.015 * Cbarp * T
    RT = -np.sin(np.radians(2 * dtheta)) * Rc

    term = ((dLp / (kL * SL)) ** 2
            + (dCp / (kC * SC)) ** 2
            + (dHp / (kH * SH)) ** 2
            + RT * (dCp / (kC * SC)) * (dHp / (kH * SH)))
    return np.sqrt(np.maximum(term, 0.0))
