import { CONFIG, getColorForLabel } from './config.js';
import { state } from './state.js';

export const stage = new Konva.Stage({
    container: 'container',
    width: window.innerWidth,
    height: window.innerHeight,
    draggable: false
});

export const layer = new Konva.Layer();
stage.add(layer);

export const imageObj = new Image();
export const konvaImage = new Konva.Image({ image: imageObj });
layer.add(konvaImage);

export const predictionGroup = new Konva.Group();
layer.add(predictionGroup);

export const boxGroup = new Konva.Group();
layer.add(boxGroup);

export const tr = new Konva.Transformer({
    ignoreStroke: true,
    keepRatio: false,
    rotateEnabled: false,
    flipEnabled: false,
    borderStroke: '#00c3ff',
    anchorStroke: '#00c3ff',
    anchorSize: 9,
    anchorCornerRadius: 2,
    boundBoxFunc: (oldBox, newBox) => {
        if (newBox.width < 5 || newBox.height < 5) {
            return oldBox;
        }
        return newBox;
    }
});
layer.add(tr);

export function findBoxRect(boxId) {
    return boxGroup.getChildren(n => n.getAttr('kind') === 'rect' && n.getAttr('boxId') === boxId)[0] || null;
}

export function findBoxLabel(boxId) {
    return boxGroup.getChildren(n => n.getAttr('kind') === 'label' && n.getAttr('boxId') === boxId)[0] || null;
}

export function getRelativePointerPosition() {
    const t = stage.getAbsoluteTransform().copy();
    t.invert();
    return t.point(stage.getPointerPosition());
}

export function clampPointToImage(pos) {
    const imgW = imageObj.width || 0;
    const imgH = imageObj.height || 0;
    return {
        x: Math.max(0, Math.min(imgW, pos.x)),
        y: Math.max(0, Math.min(imgH, pos.y))
    };
}

export function clampRectToImage(rectNode) {
    const imgW = imageObj.width || 0;
    const imgH = imageObj.height || 0;
    if (!imgW || !imgH) return;

    let w = Math.min(imgW, Math.max(2, Math.abs(rectNode.width())));
    let h = Math.min(imgH, Math.max(2, Math.abs(rectNode.height())));
    let x = Math.max(0, Math.min(imgW - w, rectNode.x()));
    let y = Math.max(0, Math.min(imgH - h, rectNode.y()));

    rectNode.x(x);
    rectNode.y(y);
    rectNode.width(w);
    rectNode.height(h);
}

export function fitImageToStage() {
    if (!imageObj.width || !imageObj.height) return;

    const leftEl = document.getElementById('left-controls');
    const topEl = document.getElementById('top-tool-panel');
    const rightEl = document.getElementById('right-action-panel');
    const bottomEl = document.getElementById('bottom-timeline-panel');

    const isVisible = (el) => el && !el.classList.contains('collapsed') && el.offsetParent !== null;

    const padLeft = isVisible(leftEl) ? (leftEl.offsetWidth + 24) : 20;
    const padRight = isVisible(rightEl) ? (rightEl.offsetWidth + 24) : 20;
    const padTop = isVisible(topEl) ? (topEl.offsetHeight + 24) : 20;
    const padBottom = isVisible(bottomEl) ? (bottomEl.offsetHeight + 24) : 20;

    const availW = Math.max(120, stage.width() - padLeft - padRight);
    const availH = Math.max(120, stage.height() - padTop - padBottom);

    const scale = Math.min(availW / imageObj.width, availH / imageObj.height);
    stage.scale({ x: scale, y: scale });
    stage.position({
        x: padLeft + (availW - imageObj.width * scale) / 2,
        y: padTop + (availH - imageObj.height * scale) / 2
    });
    refreshZoomDependentStyles();
    layer.batchDraw();
}

export function refreshZoomDependentStyles() {
    const scale = stage.scaleX() || 1;
    const strokeW = CONFIG.strokeWidth / scale;
    const invScale = 1 / scale;

    boxGroup.getChildren().forEach(node => {
        if (node.getAttr('kind') === 'rect') {
            node.strokeWidth(strokeW);
            updateLabelPosition(node);
        } else if (node.getAttr('kind') === 'label') {
            node.scale({ x: invScale, y: invScale });
        }
    });

    predictionGroup.getChildren().forEach(node => {
        if (node instanceof Konva.Rect) {
            node.strokeWidth(strokeW);
        } else if (node instanceof Konva.Label) {
            node.scale({ x: invScale, y: invScale });
        }
    });
}

export function updateLabelPosition(rectNode) {
    const boxId = rectNode.getAttr('boxId');
    const labelNode = findBoxLabel(boxId);
    if (!labelNode) return;

    const scale = stage.scaleX() || 1;
    const invScale = 1 / scale;
    labelNode.scale({ x: invScale, y: invScale });

    const labelH = (labelNode.height() || 18) * invScale;
    labelNode.x(rectNode.x());
    if (rectNode.y() >= labelH + (2 * invScale)) {
        labelNode.y(rectNode.y() - labelH);
    } else {
        labelNode.y(rectNode.y());
    }
}

export function createBoxLabelNode(boxId, textStr, color) {
    const scale = stage.scaleX() || 1;
    const invScale = 1 / scale;

    const label = new Konva.Label({
        x: 0,
        y: 0,
        listening: false,
        scaleX: invScale,
        scaleY: invScale
    });
    label.setAttr('kind', 'label');
    label.setAttr('boxId', boxId);

    label.add(new Konva.Tag({
        fill: color,
        cornerRadius: 2,
        opacity: 0.9
    }));

    label.add(new Konva.Text({
        text: textStr,
        fontSize: CONFIG.fontSize,
        fontFamily: 'Segoe UI, Arial, sans-serif',
        fontStyle: 'bold',
        fill: CONFIG.labelColor,
        padding: 3
    }));

    return label;
}

export function updateBoxVisual(boxId, labelText) {
    const color = getColorForLabel(labelText, state.labelNames);
    const rect = findBoxRect(boxId);
    if (rect) {
        rect.stroke(color);
    }
    const labelNode = findBoxLabel(boxId);
    if (labelNode) {
        const tag = labelNode.getTag();
        const text = labelNode.getText();
        if (tag) tag.fill(color);
        if (text) text.text(labelText || boxId);
        if (rect) updateLabelPosition(rect);
    }
}

export function drawPredictions(preds, onDblClickCallback) {
    predictionGroup.destroyChildren();

    const imgW = imageObj.width;
    const imgH = imageObj.height;
    if (!imgW || imgW === 0 || !preds) return;

    const scale = stage.scaleX() || 1;
    const invScale = 1 / scale;

    preds.forEach((p, idx) => {
        const [cx, cy, nw, nh] = p.xywhn || [0, 0, 0, 0];
        const w = nw * imgW;
        const h = nh * imgH;
        const x = (cx * imgW) - (w / 2);
        const y = (cy * imgH) - (h / 2);
        const labelText = p.conf !== undefined
            ? `${p.label || '?'} ${Math.round(Number(p.conf) * 100)}%`
            : `${p.label || '?'}`;

        const rect = new Konva.Rect({
            x, y, width: w, height: h,
            stroke: CONFIG.predictionColor,
            strokeWidth: CONFIG.strokeWidth / scale,
            dash: CONFIG.predictionDash,
            opacity: CONFIG.predictionOpacity,
            listening: true,
            name: `pred_${idx}`
        });

        const badge = new Konva.Label({
            x,
            y: Math.max(0, y - (20 * invScale)),
            opacity: 0.8,
            listening: false,
            scaleX: invScale,
            scaleY: invScale
        });
        badge.add(new Konva.Tag({
            fill: CONFIG.predictionColor,
            cornerRadius: 2
        }));
        badge.add(new Konva.Text({
            text: labelText,
            fontSize: 11,
            fontFamily: 'Segoe UI, Arial, sans-serif',
            fontStyle: 'bold',
            fill: '#ffffff',
            padding: 2
        }));

        rect.on('mouseenter', () => {
            document.body.style.cursor = 'pointer';
            rect.opacity(0.85);
            badge.opacity(1);
            layer.batchDraw();
        });
        rect.on('mouseleave', () => {
            document.body.style.cursor = state.currentTool === 'rect' ? 'crosshair' : 'default';
            rect.opacity(CONFIG.predictionOpacity);
            badge.opacity(0.8);
            layer.batchDraw();
        });
        rect.on('dblclick', () => {
            if (onDblClickCallback) onDblClickCallback(p, idx);
        });

        predictionGroup.add(rect);
        predictionGroup.add(badge);
    });
}

export function drawAnnotations(boxes) {
    boxGroup.destroyChildren();
    tr.nodes([]);
    const imgW = imageObj.width;
    const imgH = imageObj.height;
    if (!imgW || imgW === 0) return;

    const scale = stage.scaleX() || 1;
    Object.entries(boxes || {}).forEach(([id, data]) => {
        const [cx, cy, nw, nh] = data.xywhn || [0, 0, 0, 0];
        const w = nw * imgW;
        const h = nh * imgH;
        const x = (cx * imgW) - (w / 2);
        const y = (cy * imgH) - (h / 2);
        const labelStr = data.detection?.label || data.classification?.label || id;
        const color = getColorForLabel(labelStr, state.labelNames);

        const rect = new Konva.Rect({
            x, y, width: w, height: h,
            stroke: color,
            strokeWidth: CONFIG.strokeWidth / scale,
            draggable: state.currentTool === 'move'
        });
        rect.setAttr('kind', 'rect');
        rect.setAttr('boxId', id);

        const labelNode = createBoxLabelNode(id, labelStr, color);

        boxGroup.add(rect);
        boxGroup.add(labelNode);
        updateLabelPosition(rect);
    });
}
