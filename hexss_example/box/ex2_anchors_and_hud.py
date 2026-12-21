from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple
import numpy as np

from hexss.box import Box

ANCHOR_NAMES = ("x1y1", "xy1", "x2y1", "x2y", "x2y2", "xy2", "x1y2", "x1y")


@dataclass
class HudElements:
    target: Box
    title_badge: Box
    status_pill: Box
    handles: Dict[str, Box]
    clamped_inside: bool


def build_hud_layout(
        target: Box,
        title_wh: Tuple[float, float] = (150, 26),
        pill_wh: Tuple[float, float] = (120, 22),
        handle_size: float = 8.0,
        gap: float = 6.0,
) -> HudElements:
    '''Compute UI HUD elements anchored around a Box or Polygon.'''
    size = target.size
    x1, y1 = target.x1y1
    tw, th = title_wh

    # Place title badge above top-left corner; flip inside if near top border
    if y1 - gap - th >= 0:
        title_badge = Box(size=size, x1y2wh=(x1, y1 - gap, tw, th))
        clamped_inside = False
    else:
        title_badge = Box(size=size, x1y1wh=(x1, y1 + gap, tw, th))
        clamped_inside = True

    # Place status pill centered below bottom edge (xy2 -> pill's xy1)
    bx, by2 = target.xy2
    pw, ph = pill_wh
    status_pill = Box(size=size, xy1wh=(bx, by2 + gap, pw, ph))

    # Place 8 resize handles centered on each anchor point
    handles: Dict[str, Box] = {}
    for name in ANCHOR_NAMES:
        ax, ay = getattr(target, name)
        handles[name] = Box(size=size, xy=(ax, ay), wh=(handle_size, handle_size))

    return HudElements(
        target=target,
        title_badge=title_badge,
        status_pill=status_pill,
        handles=handles,
        clamped_inside=clamped_inside,
    )


def print_hud_report(label: str, hud: HudElements) -> None:
    placement = "inside-top (auto-clamped)" if hud.clamped_inside else "above-top"
    print(f"\n[{label}] type={hud.target.type} | bbox_xyxy={np.round(hud.target.xyxy, 1).tolist()}")
    print(f"  Title badge ({placement}): xyxy={np.round(hud.title_badge.xyxy, 1).tolist()}")
    print(f"  Status pill (below-center): xyxy={np.round(hud.status_pill.xyxy, 1).tolist()}")
    sample_anchors = ", ".join(
        f"{k}={np.round(hud.handles[k].xy, 1).tolist()}" for k in ("x1y1", "xy1", "x2y2", "xy2")
    )
    print(f"  Sample handles            : {sample_anchors}")


def render_hud_preview(
        canvas_size: Tuple[int, int],
        items: list[Tuple[str, str, HudElements, Tuple[int, int, int]]]
) -> None:
    try:
        import cv2
    except ImportError:
        print("\n[INFO] OpenCV (cv2) is not installed; skipped PNG rendering (console report completed).")
        return

    W, H = canvas_size
    img = np.full((H, W, 3), (28, 30, 36), dtype=np.uint8)

    # Subtle background grid
    for gx in range(0, W, 80):
        cv2.line(img, (gx, 0), (gx, H), (42, 45, 54), 1)
    for gy in range(0, H, 80):
        cv2.line(img, (0, gy), (W, gy), (42, 45, 54), 1)

    for title_txt, status_txt, hud, color in items:
        t = hud.target
        if t.type == "polygon":
            pts = t.points.astype(np.int32)
            overlay = img.copy()
            cv2.fillPoly(overlay, [pts], color)
            cv2.addWeighted(overlay, 0.18, img, 0.82, 0, img)
            cv2.polylines(img, [pts], isClosed=True, color=color, thickness=2, lineType=cv2.LINE_AA)
            cv2.rectangle(img, tuple(t.x1y1.astype(int)), tuple(t.x2y2.astype(int)), (110, 115, 130), 1)
        else:
            cv2.rectangle(img, tuple(t.x1y1.astype(int)), tuple(t.x2y2.astype(int)), color, 2)

        # Draw title badge
        tb1, tb2 = tuple(hud.title_badge.x1y1.astype(int)), tuple(hud.title_badge.x2y2.astype(int))
        cv2.rectangle(img, tb1, tb2, color, -1)
        cv2.putText(img, title_txt, (tb1[0] + 8, tb2[1] - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 15, 15), 1,
                    cv2.LINE_AA)

        # Draw status pill
        sp1, sp2 = tuple(hud.status_pill.x1y1.astype(int)), tuple(hud.status_pill.x2y2.astype(int))
        cv2.rectangle(img, sp1, sp2, (52, 56, 68), -1)
        cv2.rectangle(img, sp1, sp2, color, 1)
        cv2.putText(img, status_txt, (sp1[0] + 8, sp2[1] - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (235, 235, 240), 1,
                    cv2.LINE_AA)

        # Draw 8 anchor handles
        for hbox in hud.handles.values():
            cv2.rectangle(img, tuple(hbox.x1y1.astype(int)), tuple(hbox.x2y2.astype(int)), (245, 245, 245), -1)
            cv2.rectangle(img, tuple(hbox.x1y1.astype(int)), tuple(hbox.x2y2.astype(int)), color, 1)

    out_file = Path(__file__).resolve().parent / "outputs" / "ex2_hud_preview.png"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_file), img)
    print(f"\n[SAVED] Rendered HUD preview image -> {out_file}")


def main() -> None:
    canvas = (960, 540)
    print("=== Phase 2: 8-Anchor Labeler HUD & Smart Clamping Demo ===")

    # 1. Near-top box triggers automatic inside-top badge clamping
    top_box = Box(size=canvas, x1y1wh=(70, 14, 210, 140))
    hud_top = build_hud_layout(top_box, title_wh=(165, 26), pill_wh=(130, 22))

    # 2. Original polygon (e.g., segmented component)
    base_poly = Box(
        size=canvas,
        points=[(120, 280), (240, 250), (310, 330), (270, 440), (140, 430)],
    )
    hud_poly1 = build_hud_layout(base_poly, title_wh=(155, 26), pill_wh=(135, 22))

    # 3. Cloned, moved, and scaled polygon with automatically updated HUD
    transformed_poly = base_poly.copy().move(430, -30).scale(1.25, 1.15)
    hud_poly2 = build_hud_layout(transformed_poly, title_wh=(185, 26), pill_wh=(145, 22))

    print_hud_report("1. Near-Top Box", hud_top)
    print_hud_report("2. Base Polygon", hud_poly1)
    print_hud_report("3. Transformed Polygon", hud_poly2)

    render_hud_preview(
        canvas,
        [
            ("charger_port #1", "conf: 0.98", hud_top, (80, 200, 255)),
            ("led_window #2", f"area: {base_poly.area:.0f}px2", hud_poly1, (120, 235, 140)),
            ("led_window #2 (x1.25)", f"area: {transformed_poly.area:.0f}px2", hud_poly2, (255, 165, 90)),
        ],
    )


if __name__ == "__main__":
    main()
