from __future__ import annotations
import math, time

import cv2
import numpy as np
from hexss.frame_publisher import FramePublisher

W, H = 840, 520
MODES = ("0: Original BGR", "1: Canny Edges", "2: Binary Threshold", "3: Turbo Heatmap")


def build_test_frame(t: float) -> np.ndarray:
    xx = np.linspace(0, 255, W, dtype=np.float32)[None, :]
    yy = np.linspace(0, 180, H, dtype=np.float32)[:, None]
    wave = 40.0 * np.sin(xx * 0.04 + t * 2.5) * np.cos(yy * 0.04 - t * 1.8)
    b = np.clip(xx * 0.7 + wave, 0, 255).astype(np.uint8)
    g = np.clip(yy + 40 + wave, 0, 255).astype(np.uint8)
    r = np.clip(255 - xx * 0.6 + wave, 0, 255).astype(np.uint8)
    img = np.dstack([b, g, r])

    cx, cy = int(W * 0.5 + 180 * math.cos(t * 1.4)), int(H * 0.5 + 110 * math.sin(t * 2.1))
    cv2.circle(img, (cx, cy), 58, (30, 35, 45), -1, cv2.LINE_AA)
    cv2.circle(img, (cx, cy), 58, (245, 245, 245), 3, cv2.LINE_AA)
    cv2.line(img, (cx - 40, cy), (cx + 40, cy), (80, 220, 255), 2, cv2.LINE_AA)
    cv2.line(img, (cx, cy - 40), (cx, cy + 40), (80, 220, 255), 2, cv2.LINE_AA)
    return img


def apply_mode(base: np.ndarray, mode: int, thresh: int, blur_k: int) -> np.ndarray:
    src = cv2.GaussianBlur(base, (blur_k, blur_k), 0) if blur_k > 1 else base
    if mode == 0:
        return src.copy()
    gray = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY)
    if mode == 1:
        edges = cv2.Canny(gray, max(1, thresh // 2), max(2, thresh))
        return cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR)
    if mode == 2:
        _, mask = cv2.threshold(gray, thresh, 255, cv2.THRESH_BINARY)
        return cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)
    return cv2.applyColorMap(gray, cv2.COLORMAP_TURBO)


def main() -> None:
    ch = "Vision_Tuner"
    pub = FramePublisher(open_browser=True)
    cx, cy = W // 2, H // 2
    mode, thresh, blur_k = 0, 128, 1
    show_hud = True
    last_key_info = "None (Try WASD, Space, Arrows, H, Q - works in Thai keyboard too!)"
    print("Vision Tuner running! Focus the browser tile and press WASD / Arrows / Space / H / Q.")

    t0 = time.perf_counter()
    try:
        while True:
            t = time.perf_counter() - t0
            base = build_test_frame(t)

            for e in pub.poll_events(ch):
                if e.type == "click" and e.mouse is not None and e.mouse.button == "left":
                    cx, cy = e.mouse.pos
                    last_key_info = f"[{e.client.ip}] Mousejump -> ({cx}, {cy})"
                elif e.type == "keydown" and e.key is not None:
                    k = e.key
                    step = 24 if k.shift else 8
                    last_key_info = f"[{e.client.ip}] code={k.code} (char={k.name!r})"
                    if k.code == "KeyW":
                        cy = max(0, cy - step)
                    elif k.code == "KeyS":
                        cy = min(H - 1, cy + step)
                    elif k.code == "KeyA":
                        cx = max(0, cx - step)
                    elif k.code == "KeyD":
                        cx = min(W - 1, cx + step)
                    elif k.code == "ArrowUp":
                        thresh = min(255, thresh + 5)
                    elif k.code == "ArrowDown":
                        thresh = max(0, thresh - 5)
                    elif k.code == "ArrowRight":
                        blur_k = min(25, blur_k + 2)
                    elif k.code == "ArrowLeft":
                        blur_k = max(1, blur_k - 2)
                    elif k.code == "Space":
                        mode = (mode + 1) % len(MODES)
                    elif k.code == "KeyH":
                        show_hud = not show_hud
                    elif k.code == "KeyQ" or k.name == "Escape":
                        return

            out = apply_mode(base, mode, thresh, blur_k)
            b_v, g_v, r_v = (int(v) for v in base[cy, cx])

            # Draw crosshair target
            cv2.drawMarker(out, (cx, cy), (0, 255, 180), cv2.MARKER_CROSS, 26, 2, cv2.LINE_AA)
            cv2.circle(out, (cx, cy), 16, (255, 255, 255), 1, cv2.LINE_AA)

            if show_hud:
                overlay = out.copy()
                cv2.rectangle(overlay, (14, 14), (W - 14, 112), (12, 15, 20), -1)
                out = cv2.addWeighted(overlay, 0.76, out, 0.24, 0)
                l1 = f"Mode [Space]: {MODES[mode]} | Thresh [Up/Down]: {thresh} | Blur [Left/Right]: {blur_k}px"
                l2 = f"Target [WASD / Click]: ({cx}, {cy}) SrcRGB=({r_v},{g_v},{b_v}) | [H] HUD | [Q] Quit"
                l3 = f"Last Input: {last_key_info}"
                cv2.putText(out, l1, (26, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.53, (120, 205, 255), 1, cv2.LINE_AA)
                cv2.putText(out, l2, (26, 68), cv2.FONT_HERSHEY_SIMPLEX, 0.51, (225, 232, 240), 1, cv2.LINE_AA)
                cv2.putText(out, l3, (26, 96), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (130, 240, 165), 1, cv2.LINE_AA)

            pub.show(ch, out, quality=84)
            time.sleep(1.0 / 60.0)
    except KeyboardInterrupt:
        pass
    finally:
        pub.remove(ch)
        pub.close()


if __name__ == "__main__":
    main()
