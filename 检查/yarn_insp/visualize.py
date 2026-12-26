"""在画面上叠加色纱 LAB 与缺陷标注（英文标签，避免中文字体缺失）。"""
import cv2

_COLOR = {
    'spot': (0, 255, 255),       # 黄：斑点
    'stain': (0, 0, 255),        # 红：污渍
    'color_diff': (255, 0, 255),  # 品红：色差
}


def draw(frame, result, cfg=None):
    vis = frame.copy()
    for y in result['yarns']:
        bbox = y['bbox']
        if bbox:
            x, yy, w, h = bbox
            cv2.rectangle(vis, (x, yy), (x + w, yy + h), (0, 255, 0), 2)
            lab = y['mean_lab']
            txt = f"L*{lab[0]:.1f} a*{lab[1]:.1f} b*{lab[2]:.1f} {y['judgment']}"
            ty = yy - 8 if yy > 12 else yy + h + 16
            cv2.putText(vis, txt, (x, ty), cv2.FONT_HERSHEY_SIMPLEX,
                        0.5, (0, 255, 0), 1, cv2.LINE_AA)
        for d in y['defects']:
            dx, dyy, dw, dh = d['bbox']
            c = _COLOR.get(d['type'], (255, 255, 255))
            cv2.rectangle(vis, (dx, dyy), (dx + dw, dyy + dh), c, 2)
            label = f"{d['type']} dE{d['de_to_ref']:.1f}"
            cv2.putText(vis, label, (dx, dyy - 4), cv2.FONT_HERSHEY_SIMPLEX,
                        0.45, c, 1, cv2.LINE_AA)
    return vis
