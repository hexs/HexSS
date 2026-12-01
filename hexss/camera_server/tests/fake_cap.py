import time

import cv2
import numpy as np


def _fourcc(code: str) -> int:
    return cv2.VideoWriter_fourcc(*code)


class FakeCap:
    """Simulated USB VideoCapture (Appendix H) for camera-free unit tests."""

    SUPPORTED = {
        'YUYV': [(640, 480), (1280, 720)],
        'MJPG': [(640, 480), (1280, 720), (1920, 1080)],
    }
    races = 0

    def __init__(self, index=0, api=None):
        self.index = index
        self.api = api
        self.fourcc = 'YUYV'
        self.width, self.height = 640, 480
        self.req = [640, 480]
        self.fps = 30.0
        self.props = {}
        self.stale = 0
        self.old_size = (640, 480)
        self.busy = False
        self.released = False

    def isOpened(self):
        return not self.released

    def release(self):
        self.released = True

    def _negotiate(self):
        sizes = self.SUPPORTED.get(self.fourcc, self.SUPPORTED['YUYV'])
        best = min(sizes, key=lambda s: abs(s[0] - self.req[0]) + abs(s[1] - self.req[1]))
        if best != (self.width, self.height):
            self.old_size = (self.width, self.height)
            self.width, self.height = best
            self.stale = 3

    def set(self, prop, value):
        self.busy = True
        try:
            time.sleep(0.001)
            if prop == cv2.CAP_PROP_FOURCC:
                for name in self.SUPPORTED:
                    if int(value) == _fourcc(name):
                        self.fourcc = name
                        self._negotiate()
                        return True
                return False
            if prop == cv2.CAP_PROP_FRAME_WIDTH:
                self.req[0] = int(value)
                self._negotiate()
            elif prop == cv2.CAP_PROP_FRAME_HEIGHT:
                self.req[1] = int(value)
                self._negotiate()
            elif prop == cv2.CAP_PROP_FPS:
                self.fps = float(value)
            else:
                self.props[prop] = float(value)
            return True
        finally:
            self.busy = False

    def get(self, prop):
        table = {
            cv2.CAP_PROP_FOURCC: float(_fourcc(self.fourcc)),
            cv2.CAP_PROP_FRAME_WIDTH: float(self.width),
            cv2.CAP_PROP_FRAME_HEIGHT: float(self.height),
            cv2.CAP_PROP_FPS: self.fps,
        }
        return table.get(prop, self.props.get(prop, 0.0))

    def read(self):
        if self.busy:
            FakeCap.races += 1
        time.sleep(0.003)
        if self.stale > 0:
            self.stale -= 1
            h, w = self.old_size[1], self.old_size[0]
            return True, np.zeros((h, w, 3), dtype=np.uint8)
        return True, np.zeros((self.height, self.width, 3), dtype=np.uint8)
