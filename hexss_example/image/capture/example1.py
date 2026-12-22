import cv2
import time
from hexss.image import ImageDraw
from hexss.image.capture import WindowCapture, DisplayCapture
from hexss import mouse



cap = DisplayCapture(1)
while True:
    print(mouse.get_position())
    im = cap.capture()
    im = im.resize('80%')
    draw = ImageDraw(im)
    draw.text((10, 10), f'FPS: {cap.fps:.2f}', fill=(255, 255, 255), stroke_width=2, stroke_fill='black')

    cv2.imshow('DisplayCapture', im.numpy())
    if cv2.waitKey(1) & 0xFF == ord('q'):
        cv2.destroyAllWindows()
        break

    if cv2.getWindowProperty('DisplayCapture', cv2.WND_PROP_VISIBLE) < 1:
        break