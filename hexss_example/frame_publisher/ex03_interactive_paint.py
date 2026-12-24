from __future__ import annotations
import cv2
import numpy as np
from hexss.frame_publisher import FramePublisher

PALETTE = [
    (75, 75, 255), (55, 165, 255), (60, 235, 255), (95, 225, 85),
    (235, 210, 55), (255, 130, 70), (235, 90, 205), (245, 245, 245),
]
TOP_H, CANVAS_W, CANVAS_H = 48, 960, 640


def reset_board() -> np.ndarray:
    board = np.full((CANVAS_H, CANVAS_W, 3), (26, 28, 34), dtype=np.uint8)
    sw_w = 96
    for i, col in enumerate(PALETTE):
        x0, x1 = i * sw_w, (i + 1) * sw_w - 2
        cv2.rectangle(board, (x0, 0), (x1, TOP_H), col, -1)
        cv2.putText(board, str(i + 1), (x0 + 10, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (20, 20, 20), 2, cv2.LINE_AA)
    cv2.rectangle(board, (800, 0), (CANVAS_W, TOP_H), (55, 62, 76), -1)
    cv2.putText(board, "[C] CLEAR", (825, 31), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (240, 245, 250), 2, cv2.LINE_AA)
    return board


def compose_view(board: np.ndarray, color: tuple[int, int, int], radius: int, status: str) -> np.ndarray:
    view = board.copy()
    cv2.rectangle(view, (0, CANVAS_H - 36), (CANVAS_W, CANVAS_H), (16, 18, 22), -1)
    cv2.circle(view, (24, CANVAS_H - 18), 10, color, -1, cv2.LINE_AA)
    cv2.circle(view, (24, CANVAS_H - 18), 10, (220, 220, 220), 1, cv2.LINE_AA)
    info = f"Brush: {radius}px ([ / ] to resize, Right-Click: Eyedropper, Toggle 'Pan'->'Lock' to drag) | {status}"
    cv2.putText(view, info, (46, CANVAS_H - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (200, 210, 225), 1, cv2.LINE_AA)
    return view


def main() -> None:
    ch = "Paint_Studio"
    board = reset_board()
    color: tuple[int, int, int] = PALETTE[3]
    radius = 6
    drawing = False
    last_pt: tuple[int, int] | None = None
    status = "Ready"

    pub = FramePublisher(open_browser=True)
    pub.show(ch, compose_view(board, color, radius, status))
    print("Paint Studio ready! Switch 'Pan' -> 'Lock' on the tile header to drag smooth strokes.")

    def draw_pts(pts: list[tuple[int, int]], cur: tuple[int, int] | None) -> tuple[tuple[int, int] | None, bool]:
        drew = False
        for px, py in pts:
            if TOP_H < py < CANVAS_H - 36:
                if cur is not None:
                    cv2.line(board, cur, (px, py), color, radius * 2, cv2.LINE_AA)
                else:
                    cv2.circle(board, (px, py), radius, color, -1, cv2.LINE_AA)
                cur, drew = (px, py), True
            else:
                cur = None
        return cur, drew

    try:
        for first_ev in pub.events(ch, include_move=True):
            batch = [first_ev, *pub.poll_events(ch, include_move=True, max_events=128)]
            quit_flag = False
            for e in batch:
                if e.mouse is not None:
                    x, y = e.mouse.pos
                    if e.type == "mousedown":
                        if e.mouse.button == "right":
                            b, g, r = (int(v) for v in board[y, x])
                            color = (b, g, r)
                            status = f"[{e.client.ip}] Picked BGR={color}"
                        elif e.mouse.button == "left":
                            if y <= TOP_H:
                                idx = x // 96
                                if 0 <= idx < len(PALETTE):
                                    color = PALETTE[idx]
                                    status = f"[{e.client.ip}] Color #{idx + 1}"
                                elif x >= 800:
                                    board = reset_board()
                                    status = f"[{e.client.ip}] Cleared board"
                            elif y < CANVAS_H - 36:
                                drawing = True
                                last_pt = (x, y)
                                cv2.circle(board, (x, y), radius, color, -1, cv2.LINE_AA)
                                status = f"[{e.client.ip}] Draw ({x}, {y})"
                    elif e.type == "mousemove" and drawing:
                        if e.mouse.buttons & 1:
                            last_pt, drew = draw_pts(e.mouse.points, last_pt)
                            if drew:
                                status = f"[{e.client.ip}] Draw ({x}, {y})"
                        else:
                            drawing, last_pt = False, None
                    elif e.type == "mouseup":
                        if drawing:
                            _, drew = draw_pts(e.mouse.points, last_pt)
                        drawing, last_pt = False, None
                    elif e.type == "click" and e.mouse.button == "left" and TOP_H < y < CANVAS_H - 36:
                        cv2.circle(board, (x, y), radius, color, -1, cv2.LINE_AA)
                        status = f"[{e.client.ip}] Dot ({x}, {y})"
                if e.type == "keydown" and e.key is not None:
                    code = e.key.code
                    if code.startswith("Digit") and code[-1].isdigit():
                        idx = int(code[-1]) - 1
                        if 0 <= idx < len(PALETTE):
                            color = PALETTE[idx]
                    elif code in ("BracketLeft", "ArrowDown"):
                        radius = max(1, radius - 2)
                        status = f"Brush {radius}px"
                    elif code in ("BracketRight", "ArrowUp"):
                        radius = min(40, radius + 2)
                        status = f"Brush {radius}px"
                    elif code == "KeyC":
                        board = reset_board()
                        status = "Cleared board"
                    elif code == "KeyQ" or e.key.name == "Escape":
                        quit_flag = True
                        break

            pub.show(ch, compose_view(board, color, radius, status), quality=85)
            if quit_flag:
                break
    except KeyboardInterrupt:
        pass
    finally:
        pub.remove(ch)
        pub.close()


if __name__ == "__main__":
    main()
