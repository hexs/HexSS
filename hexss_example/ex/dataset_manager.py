from pathlib import Path
import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
DATASETS_DIR = ROOT / "generated_datasets"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp"}

DATASET_SPECS = {
    "easy_case": {
        "id": "easy_case",
        "name": "ชุดที่ 1: งานง่าย (คราบไหม้ชัดเจน แสงนิ่ง)",
        "short_name": "งานง่าย (แยกกราฟขาด)",
        "description": "สภาพแสงคงที่ รอยเสียเป็นคราบดำขนาดใหญ่ ค่าความสว่างเฉลี่ย 1 มิติแยกกลุ่ม OK และ NG ออกจากกันชัดเจน",
    },
    "hard_case": {
        "id": "hard_case",
        "name": "ชุดที่ 2: งานปราบเซียน (แสงหน้างานแกว่ง + รอยร้าวเล็ก)",
        "short_name": "งานแสงกวน + รอยเล็ก (กราฟทับซ้อน)",
        "description": "แสงสะท้อนแต่ละชิ้นไม่เท่ากัน และรอยขีดข่วนมีขนาดเล็กมาก ทำให้ค่าความสว่างเฉลี่ย 1 มิติของ OK และ NG ซ้อนทับกัน",
    },
}


def _write_png(path: Path, bgr: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", bgr)
    if not ok:
        raise RuntimeError(f"Failed to encode PNG: {path}")
    path.write_bytes(buf.tobytes())


def _read_gray(path: Path) -> np.ndarray | None:
    raw = np.frombuffer(path.read_bytes(), dtype=np.uint8)
    if raw.size == 0:
        return None
    return cv2.imdecode(raw, cv2.IMREAD_GRAYSCALE)


def _make_metal_bgr(base_gray: np.ndarray) -> np.ndarray:
    b = np.clip(base_gray + 18.0, 0, 255).astype(np.uint8)
    g = np.clip(base_gray + 4.0, 0, 255).astype(np.uint8)
    r = np.clip(base_gray - 22.0, 0, 255).astype(np.uint8)
    return cv2.merge([b, g, r])


def _generate_easy(folder: Path, rng: np.random.Generator) -> None:
    yy, _ = np.mgrid[0:160, 0:160]
    for i in range(1, 16):
        bg = rng.uniform(180.0, 194.0)
        tex = 2.5 * np.sin(yy / 3.2 + rng.uniform(0, 6.28)) + rng.normal(0.0, 3.0, (160, 160))
        bgr = _make_metal_bgr(bg + tex)
        _write_png(folder / "ok" / f"easy_ok_{i:02d}.png", bgr)
    for i in range(1, 16):
        bg = rng.uniform(176.0, 190.0)
        tex = 2.5 * np.sin(yy / 3.2 + rng.uniform(0, 6.28)) + rng.normal(0.0, 3.0, (160, 160))
        bgr = _make_metal_bgr(bg + tex)
        mask = np.zeros((160, 160), dtype=np.float32)
        cx, cy = int(rng.integers(62, 98)), int(rng.integers(62, 98))
        ax, ay = int(rng.integers(48, 60)), int(rng.integers(42, 54))
        cv2.ellipse(mask, (cx, cy), (ax, ay), float(rng.uniform(0, 180)), 0, 360, 1.0, -1)
        mask = cv2.GaussianBlur(mask, (31, 31), 10.0)
        drop = rng.uniform(125.0, 148.0)
        for ch, mult in enumerate((0.95, 0.90, 0.72)):
            bgr[:, :, ch] = np.clip(bgr[:, :, ch].astype(np.float32) - mask * drop * mult, 0, 255).astype(np.uint8)
        _write_png(folder / "ng" / f"easy_ng_{i:02d}.png", bgr)


def _generate_hard(folder: Path, rng: np.random.Generator) -> None:
    yy, xx = np.mgrid[0:160, 0:160]
    xn, yn = (xx - 80.0) / 80.0, (yy - 80.0) / 80.0
    for label, count in (("ok", 18), ("ng", 18)):
        for i in range(1, count + 1):
            ambient = rng.uniform(126.0, 184.0)
            gx, gy = rng.uniform(-22.0, 22.0), rng.uniform(-18.0, 18.0)
            glare = gx * xn + gy * yn + 2.2 * np.sin(yy / 3.5 + rng.uniform(0, 6.28))
            gray = ambient + glare + rng.normal(0.0, 3.5, (160, 160))
            bgr = _make_metal_bgr(gray)
            if label == "ng":
                x1, y1 = int(rng.integers(28, 70)), int(rng.integers(28, 75))
                x2, y2 = x1 + int(rng.integers(35, 65)), y1 + int(rng.integers(25, 60))
                mx = (x1 + x2) // 2 + int(rng.integers(-12, 13))
                my = (y1 + y2) // 2 + int(rng.integers(-12, 13))
                pts = np.array([[x1, y1], [mx, my], [x2, y2]], dtype=np.int32)
                scratch = np.zeros((160, 160), dtype=np.float32)
                cv2.polylines(scratch, [pts], False, 1.0, thickness=2, lineType=cv2.LINE_AA)
                cv2.circle(scratch, (mx, my), int(rng.integers(3, 6)), 1.0, -1)
                scratch = cv2.GaussianBlur(scratch, (3, 3), 0.7)
                bgr = np.clip(bgr.astype(np.float32) - scratch[:, :, None] * 115.0, 0, 255).astype(np.uint8)
            _write_png(folder / label / f"hard_{label}_{i:02d}.png", bgr)


def ensure_datasets(force: bool = False) -> None:
    rng = np.random.default_rng(2026)
    for ds_id, gen_fn in (("easy_case", _generate_easy), ("hard_case", _generate_hard)):
        ds_dir = DATASETS_DIR / ds_id
        has_ok = (ds_dir / "ok").exists() and any((ds_dir / "ok").iterdir())
        has_ng = (ds_dir / "ng").exists() and any((ds_dir / "ng").iterdir())
        if force or not (has_ok and has_ng):
            for sub in ("ok", "ng"):
                sub_dir = ds_dir / sub
                if sub_dir.exists():
                    for f in sub_dir.glob("*.png"):
                        f.unlink(missing_ok=True)
            gen_fn(ds_dir, rng)


def _calc_group_stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "mean": 128.0, "std": 5.0, "raw_std": 0.0, "min": 0.0, "max": 255.0}
    arr = np.array(values, dtype=np.float64)
    raw_std = float(np.std(arr))
    return {
        "count": int(arr.size),
        "mean": round(float(np.mean(arr)), 2),
        "std": round(max(raw_std, 1.5), 2),
        "raw_std": round(raw_std, 2),
        "min": round(float(np.min(arr)), 2),
        "max": round(float(np.max(arr)), 2),
    }


def list_datasets() -> list[dict]:
    ensure_datasets()
    result = []
    for ds_id, spec in DATASET_SPECS.items():
        ds_dir = DATASETS_DIR / ds_id
        ok_n = sum(1 for p in (ds_dir / "ok").iterdir() if p.suffix.lower() in IMAGE_EXTS)
        ng_n = sum(1 for p in (ds_dir / "ng").iterdir() if p.suffix.lower() in IMAGE_EXTS)
        result.append({**spec, "ok_count": ok_n, "ng_count": ng_n, "total_count": ok_n + ng_n})
    return result


# --- Phase 2A: 2D Feature Extraction & Fisher LDA ---
LAP_KERNEL = np.array([[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]], dtype=np.float32)


def _extract_edge_score(gray: np.ndarray) -> float:
    gray_f = gray.astype(np.float32)
    smooth = cv2.GaussianBlur(gray_f, (5, 5), 1.1, borderType=cv2.BORDER_REFLECT)
    lap = np.abs(cv2.filter2D(smooth, cv2.CV_32F, LAP_KERNEL, borderType=cv2.BORDER_REFLECT))
    inner = lap[4:-4, 4:-4] if lap.shape[0] > 12 and lap.shape[1] > 12 else lap
    flat = inner.ravel()
    k = min(80, max(1, flat.size // 200))
    top_vals = np.partition(flat, -k)[-k:]
    return round(float(np.mean(top_vals)), 2)


def _normalize_0_100(values: list[float]) -> tuple[list[float], float, float]:
    if not values:
        return [], 0.0, 100.0
    lo, hi = float(min(values)), float(max(values))
    span = hi - lo
    if span < 1e-6:
        return [50.0 for _ in values], round(lo, 2), round(hi, 2)
    return [round(((v - lo) / span) * 100.0, 2) for v in values], round(lo, 2), round(hi, 2)


def _compute_optimal_2d(
    ok_pts: list[tuple[float, float]],
    ng_pts: list[tuple[float, float]],
) -> dict:
    if not ok_pts or not ng_pts:
        return {
            "angle_deg": 45.0,
            "w_x": 0.7071,
            "w_y": 0.7071,
            "threshold": 50.0,
            "polarity": "gt_is_ok",
            "separable": False,
        }
    ok_arr = np.array(ok_pts, dtype=np.float64)
    ng_arr = np.array(ng_pts, dtype=np.float64)
    mu_ok = np.mean(ok_arr, axis=0)
    mu_ng = np.mean(ng_arr, axis=0)
    cov_ok = np.cov(ok_arr, rowvar=False, bias=True) if len(ok_arr) > 1 else np.zeros((2, 2))
    cov_ng = np.cov(ng_arr, rowvar=False, bias=True) if len(ng_arr) > 1 else np.zeros((2, 2))
    sw = cov_ok + cov_ng + np.eye(2, dtype=np.float64) * 1.5
    w = np.linalg.solve(sw, mu_ok - mu_ng)
    if w[1] < 0 or (abs(w[1]) < 1e-9 and w[0] < 0):
        w = -w
    norm = float(np.hypot(w[0], w[1]))
    raw_deg = 0.0 if norm < 1e-9 else float(np.degrees(np.arctan2(w[1], w[0])))
    deg = min(180.0, max(0.0, round(raw_deg * 2.0) / 2.0))
    rad = np.radians(deg)
    wx, wy = float(np.cos(rad)), float(np.sin(rad))
    proj_ok = ok_arr[:, 0] * wx + ok_arr[:, 1] * wy
    proj_ng = ng_arr[:, 0] * wx + ng_arr[:, 1] * wy
    m_ok, m_ng = float(np.mean(proj_ok)), float(np.mean(proj_ng))
    if m_ok >= m_ng:
        polarity = "gt_is_ok"
        lo_max, hi_min = float(np.max(proj_ng)), float(np.min(proj_ok))
    else:
        polarity = "lt_is_ok"
        lo_max, hi_min = float(np.max(proj_ok)), float(np.min(proj_ng))
    separable = bool(lo_max < hi_min)
    thresh = (lo_max + hi_min) / 2.0 if separable else (m_ok + m_ng) / 2.0
    return {
        "angle_deg": round(deg, 1),
        "w_x": round(wx, 4),
        "w_y": round(wy, 4),
        "threshold": round(float(thresh), 2),
        "polarity": polarity,
        "separable": separable,
    }


def get_dataset_payload(dataset_id: str) -> dict | None:
    ensure_datasets()
    if dataset_id not in DATASET_SPECS:
        return None
    spec = DATASET_SPECS[dataset_id]
    ds_dir = DATASETS_DIR / dataset_id
    samples, ok_vals, ng_vals = [], [], []
    ok_edges, ng_edges, ok_stds, ng_stds = [], [], [], []
    for sub, label in (("ok", "OK"), ("ng", "NG")):
        files = sorted(p for p in (ds_dir / sub).iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS)
        for p in files:
            gray = _read_gray(p)
            if gray is None:
                continue
            mean_val = round(float(np.mean(gray)), 2)
            std_val = round(float(np.std(gray)), 2)
            edge_val = _extract_edge_score(gray)
            if label == "OK":
                ok_vals.append(mean_val)
                ok_edges.append(edge_val)
                ok_stds.append(std_val)
            else:
                ng_vals.append(mean_val)
                ng_edges.append(edge_val)
                ng_stds.append(std_val)
            samples.append({
                "id": p.stem,
                "filename": p.name,
                "label": label,
                "url": f"/datasets/{dataset_id}/{sub}/{p.name}",
                "mean_gray": mean_val,
                "std_gray": std_val,
                "edge_score": edge_val,
            })

    x_norms, x_min, x_max = _normalize_0_100([s["mean_gray"] for s in samples])
    e_norms, e_min, e_max = _normalize_0_100([s["edge_score"] for s in samples])
    c_norms, c_min, c_max = _normalize_0_100([s["std_gray"] for s in samples])

    ok_edge_pts, ng_edge_pts = [], []
    ok_cont_pts, ng_cont_pts = [], []
    for idx, s in enumerate(samples):
        s["x_norm"] = x_norms[idx]
        s["edge_norm"] = e_norms[idx]
        s["contrast_norm"] = c_norms[idx]
        if s["label"] == "OK":
            ok_edge_pts.append((x_norms[idx], e_norms[idx]))
            ok_cont_pts.append((x_norms[idx], c_norms[idx]))
        else:
            ng_edge_pts.append((x_norms[idx], e_norms[idx]))
            ng_cont_pts.append((x_norms[idx], c_norms[idx]))

    ok_stats = _calc_group_stats(ok_vals)
    ng_stats = _calc_group_stats(ng_vals)
    midpoint = round((ok_stats["mean"] + ng_stats["mean"]) / 2.0, 1)
    polarity = "gt_is_ok" if ok_stats["mean"] >= ng_stats["mean"] else "lt_is_ok"

    return {
        **spec,
        "samples": samples,
        "stats": {"ok": ok_stats, "ng": ng_stats},
        "suggested_threshold": midpoint,
        "suggested_polarity": polarity,
        "phase2": {
            "x_feature": {
                "key": "mean_gray",
                "norm_key": "x_norm",
                "label": "แกน X: ความสว่างเฉลี่ยทั้งภาพ (Mean Gray)",
                "min": x_min,
                "max": x_max,
            },
            "y_features": {
                "edge": {
                    "key": "edge_score",
                    "norm_key": "edge_norm",
                    "label": "ความคมชัดรอยขอบเฉพาะจุด (Local Edge)",
                    "description": "กรองแสงเงาพื้นหลังออกแล้วดึงเฉพาะขอบที่คมชัด จึงจับรอยร้าวเล็กๆ ได้แม่นยำแม้แสงหน้างานแกว่ง",
                    "min": e_min,
                    "max": e_max,
                    "stats": {"ok": _calc_group_stats(ok_edges), "ng": _calc_group_stats(ng_edges)},
                    "optimal": _compute_optimal_2d(ok_edge_pts, ng_edge_pts),
                },
                "contrast": {
                    "key": "std_gray",
                    "norm_key": "contrast_norm",
                    "label": "ความแปรปรวนแสงทั้งภาพ (Global SD)",
                    "description": "วัดความต่างมืด-สว่างรวมทั้งแผ่น เมื่อเจอเงาสะท้อนกวน ค่าของ OK และ NG ก็ยังซ้อนทับกันอยู่ดี",
                    "min": c_min,
                    "max": c_max,
                    "stats": {"ok": _calc_group_stats(ok_stds), "ng": _calc_group_stats(ng_stds)},
                    "optimal": _compute_optimal_2d(ok_cont_pts, ng_cont_pts),
                },
            },
            "default_y": "edge",
        },
    }
