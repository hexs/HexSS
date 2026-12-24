from __future__ import annotations

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from hexss.frame_publisher import imshow


def make_bgr_card() -> np.ndarray:
    img = np.full((360, 640, 3), (24, 28, 36), dtype=np.uint8)
    colors = [(60, 60, 235), (60, 170, 245), (70, 210, 90), (235, 190, 50), (220, 90, 180)]
    for i, col in enumerate(colors):
        x0, x1 = 40 + i * 112, 40 + (i + 1) * 112 - 12
        cv2.rectangle(img, (x0, 70), (x1, 230), col, -1)
    cv2.putText(img, "01: OpenCV BGR (uint8)", (40, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (240, 245, 250), 2,
                cv2.LINE_AA)
    cv2.putText(img, "Scroll wheel on browser to zoom >3x for crisp pixels!", (40, 295), cv2.FONT_HERSHEY_SIMPLEX, 0.58,
                (160, 175, 195), 1, cv2.LINE_AA)
    return img


def make_float_heatmap() -> np.ndarray:
    y = np.linspace(-3.0, 3.0, 360, dtype=np.float32)[:, None]
    x = np.linspace(-5.3, 5.3, 640, dtype=np.float32)[None, :]
    r = np.sqrt(x * x + y * y)
    b = 0.5 + 0.5 * np.cos(r * 3.8)
    g = 0.5 + 0.5 * np.sin(x * 1.5 + y)
    red = 1.0 - b
    return np.dstack([b, g, red]).astype(np.float32)


def make_bool_mask() -> np.ndarray:
    yy, xx = np.ogrid[:360, :640]
    dist = np.hypot(xx - 320, yy - 180)
    checker = ((xx // 6) + (yy // 6)) % 2 == 0
    ring = (dist >= 45) & (dist <= 155)
    cross = (np.abs(xx - 320) <= 2) | (np.abs(yy - 180) <= 2)
    return (ring & checker) | cross


def make_pil_card() -> Image.Image:
    im = Image.new("RGBA", (1920, 1080), (22, 34, 52, 255))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle((108, 120, 1812, 960), radius=66, fill=(34, 54, 84, 255), outline=(90, 170, 255, 255), width=9)
    dr.ellipse((1260, 255, 1695, 690), fill=(255, 140, 65, 255))
    font = ImageFont.truetype("arial.ttf", size=40)
    dr.text((195, 285), "04: PIL.Image (WebP)", fill=(240, 248, 255, 255), font=font)
    dr.text((195, 405), "Sent directly without manual numpy conversion.", fill=(170, 200, 235, 255), font=font)
    return im


def main() -> None:
    imshow("01_BGR_Uint8", make_bgr_card(), open_browser=True)
    imshow("02_Float32_Wave", make_float_heatmap())
    imshow("03_Bool_Mask_PNG", make_bool_mask(), fmt="png")
    imshow("04_PIL_WebP", make_pil_card(), fmt="webp", quality=100)
    print("Published 4 channels! Check your browser window.")


if __name__ == "__main__":
    main()
