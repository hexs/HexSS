from __future__ import annotations
import io, struct
from typing import Any, Tuple, Union
import hexss

hexss.check_packages("numpy", "opencv-python", "Pillow", auto_install=True)

import cv2, numpy as np
from PIL import Image as PILImage

try:
    from turbojpeg import TurboJPEG, TJPF_BGR, TJPF_GRAY
    _TURBO: TurboJPEG | None = TurboJPEG()
except Exception:
    _TURBO = None

SourceType = Union[np.ndarray, PILImage.Image, bytes, bytearray, memoryview, Any]
_JPEG_SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})


def parse_image_info(data: bytes) -> Tuple[int, int, str]:
    """Extract (width, height, mime_type) from image header without decoding pixels."""
    n = len(data)
    if n < 16:
        return 0, 0, "application/octet-stream"
    if data[:8] == b"\x89PNG\r\n\x1a\n" and n >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h), "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ck = data[12:16]
        if ck == b"VP8 " and n >= 30:
            w, h = struct.unpack("<HH", data[26:30])
            return int(w & 0x3FFF), int(h & 0x3FFF), "image/webp"
        if ck == b"VP8L" and n >= 25:
            b0, b1, b2, b3 = data[21], data[22], data[23], data[24]
            return 1 + (((b1 & 0x3F) << 8) | b0), 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6)), "image/webp"
        if ck == b"VP8X" and n >= 30:
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little"), "image/webp"
        return 0, 0, "image/webp"
    if data[0] == 0xFF and data[1] == 0xD8:
        idx = 2
        while idx + 4 < n:
            if data[idx] != 0xFF:
                idx += 1
                continue
            while idx < n and data[idx] == 0xFF:
                idx += 1
            if idx >= n:
                break
            m = data[idx]
            idx += 1
            if m in (0xD8, 0xD9, 0x01) or (0xD0 <= m <= 0xD7):
                continue
            if idx + 2 > n:
                break
            seg = (data[idx] << 8) | data[idx + 1]
            if seg < 2 or idx + seg > n:
                break
            if m in _JPEG_SOF and idx + 7 <= n:
                h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
                return int(w), int(h), "image/jpeg"
            idx += seg
        return 0, 0, "image/jpeg"
    return 0, 0, "image/jpeg"


def _gpu_or_tensor_to_ndarray(src: Any) -> np.ndarray | None:
    if hasattr(src, "download") and callable(src.download):
        return src.download()
    mod = getattr(type(src), "__module__", "")
    if mod.startswith("torch"):
        t = src.detach()
        if getattr(t, "is_cuda", False) or str(getattr(t, "device", "")).startswith("cuda"):
            t = t.cpu()
        arr = t.numpy()
        if arr.ndim == 3 and arr.shape[0] in (1, 3, 4) and arr.shape[2] not in (1, 3, 4):
            arr = np.transpose(arr, (1, 2, 0))
            if arr.shape[2] == 3:
                arr = arr[..., ::-1]
        return arr
    return src.get() if (mod.startswith("cupy") and hasattr(src, "get")) else None


def normalize_ndarray(arr: np.ndarray) -> np.ndarray:
    if arr is None or arr.size == 0:
        raise ValueError("Empty or None ndarray")
    if arr.ndim > 3:
        arr = np.squeeze(arr)
    if arr.ndim == 3 and arr.shape[2] == 1:
        arr = arr[:, :, 0]
    if arr.ndim not in (2, 3):
        raise ValueError(f"Unsupported ndarray shape: {arr.shape}")
    if arr.dtype == np.bool_:
        arr = arr.astype(np.uint8) * 255
    elif np.issubdtype(arr.dtype, np.floating):
        arr = np.nan_to_num(arr, nan=0.0, posinf=255.0, neginf=0.0)
        scale = 255.0 if (float(arr.min()) >= 0.0 and float(arr.max()) <= 1.0) else 1.0
        arr = (arr * scale).clip(0, 255).astype(np.uint8)
    elif arr.dtype == np.uint16:
        arr = (arr >> 8).astype(np.uint8)
    elif arr.dtype != np.uint8:
        arr = np.clip(arr, 0, 255).astype(np.uint8)
    if arr.ndim == 3:
        c = arr.shape[2]
        if c == 4:
            arr = cv2.cvtColor(arr, cv2.COLOR_BGRA2BGR)
        elif c == 2:
            arr = arr[:, :, 0]
        elif c not in (1, 3):
            raise ValueError(f"Unsupported channel count: {c}")
    return np.ascontiguousarray(arr)


def encode_frame(source: SourceType, quality: int = 80, fmt: str = "jpeg") -> Tuple[bytes, int, int, str]:
    q, fmt_l = int(max(1, min(100, quality))), fmt.lower().lstrip(".")
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        return (raw, *parse_image_info(raw))
    if isinstance(source, PILImage.Image):
        w, h = source.size
        bio = io.BytesIO()
        if fmt_l == "webp":
            (source if source.mode in ("RGB", "RGBA", "L") else source.convert("RGB")).save(bio, format="WEBP", quality=q)
            return bio.getvalue(), w, h, "image/webp"
        if fmt_l == "png":
            source.save(bio, format="PNG")
            return bio.getvalue(), w, h, "image/png"
        (source if source.mode in ("RGB", "L") else source.convert("RGB")).save(bio, format="JPEG", quality=q)
        return bio.getvalue(), w, h, "image/jpeg"
    if not isinstance(source, np.ndarray):
        conv = _gpu_or_tensor_to_ndarray(source)
        if conv is None:
            raise TypeError(f"Unsupported frame source: {type(source)!r}")
        source = conv
    arr = normalize_ndarray(source)
    h, w = arr.shape[:2]
    if fmt_l in ("webp", "png"):
        ext = ".webp" if fmt_l == "webp" else ".png"
        flag = [int(cv2.IMWRITE_WEBP_QUALITY), q] if fmt_l == "webp" else [int(cv2.IMWRITE_PNG_COMPRESSION), 1]
        ok, buf = cv2.imencode(ext, arr, flag)
        if not ok:
            raise RuntimeError(f"cv2.imencode({ext}) failed")
        return buf.tobytes(), w, h, f"image/{fmt_l}"
    if _TURBO is not None:
        try:
            return _TURBO.encode(arr, quality=q, pixel_format=(TJPF_GRAY if arr.ndim == 2 else TJPF_BGR)), w, h, "image/jpeg"
        except Exception:
            pass
    ok, buf = cv2.imencode(".jpg", arr, [int(cv2.IMWRITE_JPEG_QUALITY), q])
    if not ok:
        raise RuntimeError("cv2.imencode(.jpg) failed")
    return buf.tobytes(), w, h, "image/jpeg"
