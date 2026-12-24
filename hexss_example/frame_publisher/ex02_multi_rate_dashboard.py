from __future__ import annotations
import math, random, time

import cv2
import numpy as np
from hexss.frame_publisher import FramePublisher


def make_calibration_2k(accent: tuple[int, int, int]) -> np.ndarray:
    h, w = 1200, 1600
    img = np.full((h, w, 3), (16, 18, 22), dtype=np.uint8)
    for x in range(0, w, 50):
        col = accent if x % 200 == 0 else (34, 38, 46)
        cv2.line(img, (x, 0), (x, h), col, 1)
    for y in range(0, h, 50):
        col = accent if y % 200 == 0 else (34, 38, 46)
        cv2.line(img, (0, y), (w, y), col, 1)
    for y in range(200, h, 200):
        for x in range(200, w, 200):
            cv2.putText(img, f"({x},{y})", (x + 6, y - 8), cv2.FONT_HERSHEY_PLAIN, 1.0, (190, 200, 215), 1, cv2.LINE_AA)
    # 1-pixel alternating micro-pattern at top-left for zoom testing
    img[20:100:2, 20:100:2] = (255, 255, 255)
    cv2.putText(img, "2K Pixel Grid (Zoom in here!) | Press 'R' to recolor | 'Q' to quit", (120, 65), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (240, 245, 250), 2, cv2.LINE_AA)
    return img


def main() -> None:
    pub = FramePublisher(open_browser=True)
    channels = ("Live_60FPS", "Metrics_5FPS", "Calibration_2K")
    pub.show("Calibration_2K", make_calibration_2k((245, 135, 55)), fmt="png")
    print("Running multi-rate dashboard... Press 'R' on browser to recolor 2K grid, 'Q' or Esc to quit.")

    t0 = time.perf_counter()
    last_slow = 0.0
    frame_no = 0
    try:
        while True:
            now = time.perf_counter()
            dt_total = now - t0
            frame_no += 1

            # 1) Fast 60 FPS animated channel
            fast = np.full((360, 640, 3), (20, 24, 30), dtype=np.uint8)
            cx = int(320 + 210 * math.cos(dt_total * 2.6))
            cy = int(180 + 110 * math.sin(dt_total * 3.9))
            cv2.circle(fast, (cx, cy), 26, (90, 220, 120), -1, cv2.LINE_AA)
            cv2.circle(fast, (cx, cy), 34, (220, 250, 230), 2, cv2.LINE_AA)
            cv2.putText(fast, f"Live 60 FPS | Frame #{frame_no}", (24, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (235, 240, 245), 2, cv2.LINE_AA)
            pub.show("Live_60FPS", fast, quality=80)

            # 2) Slow 5 FPS telemetry channel
            if now - last_slow >= 0.2:
                last_slow = now
                slow = np.full((360, 640, 3), (28, 22, 34), dtype=np.uint8)
                cv2.putText(slow, "Slow Pipeline (5 FPS)", (24, 44), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (120, 190, 255), 2, cv2.LINE_AA)
                for i in range(4):
                    val = int(120 + 420 * (0.5 + 0.5 * math.sin(dt_total * 1.3 + i)))
                    y0 = 90 + i * 60
                    cv2.rectangle(slow, (24, y0), (580, y0 + 34), (48, 42, 58), -1)
                    cv2.rectangle(slow, (24, y0), (val, y0 + 34), (240, 130, 70), -1)
                pub.show("Metrics_5FPS", slow, quality=85)

            for e in pub.poll_events():
                if e.type == "click" and e.mouse:
                    print(f"[{e.client.ip}] Clicked {e.name} at {e.mouse.pos} | BGR={e.mouse.bgr}")
                elif e.type == "keydown" and e.key:
                    if e.key.code == "KeyR":
                        col = (random.randint(70, 255), random.randint(70, 255), random.randint(70, 255))
                        pub.show("Calibration_2K", make_calibration_2k(col), fmt="png")
                    elif e.key.code == "KeyQ" or e.key.name == "Escape":
                        return

            elapsed = time.perf_counter() - now
            if elapsed < (1.0 / 60.0):
                time.sleep((1.0 / 60.0) - elapsed)
    except KeyboardInterrupt:
        pass
    finally:
        for ch in channels:
            pub.remove(ch)
        pub.close()


if __name__ == "__main__":
    main()
