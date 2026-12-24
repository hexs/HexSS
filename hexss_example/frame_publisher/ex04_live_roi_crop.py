from __future__ import annotations
import math, time
import cv2
import numpy as np
from hexss.frame_publisher import FramePublisher

W, H = 800, 480
DEFAULT_ROI = (260, 140, 540, 340)


def clamp_box(p1: tuple[int, int], p2: tuple[int, int]) -> tuple[int, int, int, int] | None:
    x1, x2 = sorted((max(0, min(W - 1, p1[0])), max(0, min(W - 1, p2[0]))))
    y1, y2 = sorted((max(0, min(H - 1, p1[1])), max(0, min(H - 1, p2[1]))))
    return (x1, y1, x2, y2) if (x2 - x1 >= 16 and y2 - y1 >= 16) else None


def render_scene(t: float) -> np.ndarray:
    img = np.full((H, W, 3), (22, 25, 32), dtype=np.uint8)
    for x in range(0, W, 80):
        cv2.line(img, (x, 0), (x, H), (34, 38, 48), 1)
    for y in range(0, H, 80):
        cv2.line(img, (0, y), (W, y), (34, 38, 48), 1)
    parts = [
        ((70, 90, 245), 1.1, 120, "LED-R"),
        ((85, 220, 100), 1.6, 240, "LED-G"),
        ((245, 175, 55), 2.1, 360, "LED-B"),
    ]
    for col, spd, y_base, label in parts:
        cx = int((t * 140 * spd) % (W + 120)) - 60
        cy = int(y_base + 28 * math.sin(t * 2.5 + y_base))
        cv2.circle(img, (cx, cy), 34, col, -1, cv2.LINE_AA)
        cv2.circle(img, (cx, cy), 38, (230, 235, 240), 2, cv2.LINE_AA)
        cv2.putText(img, label, (cx - 24, cy + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (15, 15, 20), 2, cv2.LINE_AA)
    return img


def make_roi_panel(raw: np.ndarray, box: tuple[int, int, int, int], actor: str) -> np.ndarray:
    x1, y1, x2, y2 = box
    crop = raw[y1:y2, x1:x2]
    b_m, g_m, r_m = (int(round(v)) for v in crop.mean(axis=(0, 1)))
    cw, ch = x2 - x1, y2 - y1
    scale = min(560 / cw, 360 / ch)
    tw, th = max(1, int(round(cw * scale))), max(1, int(round(ch * scale)))
    interp = cv2.INTER_NEAREST if scale >= 2.0 else cv2.INTER_LINEAR
    zoomed = cv2.resize(crop, (tw, th), interpolation=interp)

    panel = np.full((420, 580, 3), (16, 18, 24), dtype=np.uint8)
    ox, oy = (580 - tw) // 2, 52 + (360 - th) // 2
    panel[oy : oy + th, ox : ox + tw] = zoomed
    cv2.rectangle(panel, (ox, oy), (ox + tw - 1, oy + th - 1), (90, 175, 250), 1)
    cv2.rectangle(panel, (14, 12), (42, 40), (b_m, g_m, r_m), -1)
    cv2.rectangle(panel, (14, 12), (42, 40), (220, 220, 220), 1)
    txt = f"ROI ({x1},{y1})-({x2},{y2}) [{cw}x{ch}] | Mean RGB=({r_m},{g_m},{b_m}) {actor}"
    cv2.putText(panel, txt, (52, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (230, 235, 245), 1, cv2.LINE_AA)
    return panel


def main() -> None:
    pub = FramePublisher(open_browser=True)
    channels = ("Camera_Feed", "ROI_Zoom")
    roi_box = DEFAULT_ROI
    anchor_pt: tuple[int, int] | None = None
    hover_pt: tuple[int, int] | None = None
    dragging = False
    actor = ""
    print("Live ROI Crop running! Click 2 corners (or switch 'Pan'->'Lock' and drag). Right-click or 'R' resets, 'Q' quits.")

    t0 = time.perf_counter()
    try:
        while True:
            t = time.perf_counter() - t0
            raw = render_scene(t)

            for e in pub.poll_events("Camera_Feed", include_move=True):
                if e.mouse is not None:
                    pos = e.mouse.pos
                    hover_pt = pos
                    if e.type == "mousedown" and e.mouse.button == "right":
                        roi_box, anchor_pt, dragging = DEFAULT_ROI, None, False
                        actor = f"[{e.client.ip}] Reset"
                    elif e.type == "mousedown" and e.mouse.button == "left":
                        if anchor_pt is None:
                            anchor_pt, dragging = pos, True
                    elif e.type == "mousemove" and dragging and not (e.mouse.buttons & 1):
                        dragging = False
                    elif e.type == "mouseup" and e.mouse.button == "left" and dragging and anchor_pt is not None:
                        cand = clamp_box(anchor_pt, pos)
                        if cand is not None:
                            roi_box = cand
                            actor = f"[{e.client.ip}]"
                            anchor_pt = None
                        dragging = False
                    elif e.type == "click" and e.mouse.button == "left":
                        if anchor_pt is None or anchor_pt == pos:
                            anchor_pt = pos
                        else:
                            cand = clamp_box(anchor_pt, pos)
                            if cand is not None:
                                roi_box = cand
                                actor = f"[{e.client.ip}]"
                            anchor_pt = None
                if e.type == "keydown" and e.key is not None:
                    if e.key.code == "KeyR":
                        roi_box, anchor_pt, dragging = DEFAULT_ROI, None, False
                    elif e.key.code == "KeyQ" or e.key.name == "Escape":
                        return

            view = raw.copy()
            rx1, ry1, rx2, ry2 = roi_box
            cv2.rectangle(view, (rx1, ry1), (rx2, ry2), (80, 235, 130), 2)
            if anchor_pt is not None and hover_pt is not None:
                cv2.rectangle(view, anchor_pt, hover_pt, (70, 200, 255), 1, cv2.LINE_AA)
                cv2.circle(view, anchor_pt, 4, (70, 200, 255), -1, cv2.LINE_AA)
            cv2.putText(
                view,
                "Click 2 points (or Lock+Drag) to set ROI | Right-Click / 'R': Reset | 'Q': Quit",
                (16, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (230, 238, 248), 1, cv2.LINE_AA,
            )

            pub.show("Camera_Feed", view, quality=82)
            pub.show("ROI_Zoom", make_roi_panel(raw, roi_box, actor), quality=88)
            time.sleep(1.0 / 60.0)
    except KeyboardInterrupt:
        pass
    finally:
        for ch in channels:
            pub.remove(ch)
        pub.close()


if __name__ == "__main__":
    main()
