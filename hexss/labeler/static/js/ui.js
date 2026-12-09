import { getColorForLabel } from './config.js';
import { dom, state } from './state.js';
import { findBoxRect, tr, layer } from './canvas.js';

export const ctxState = { targetBoxId: null, active: false };

export function openContextMenu(x, y, boxId) {
    if (!state.annotations[boxId]) return;
    ctxState.targetBoxId = boxId;
    ctxState.active = true;

    dom.ctxInputId.value = boxId;
    dom.ctxSelectLabel.innerHTML = '';
    state.labelNames.forEach(name => {
        const opt = document.createElement('option');
        opt.value = name;
        opt.textContent = name;
        dom.ctxSelectLabel.appendChild(opt);
    });

    const currentLabel = state.annotations[boxId]?.detection?.label;
    if (currentLabel && !state.labelNames.includes(currentLabel)) {
        const extra = document.createElement('option');
        extra.value = currentLabel;
        extra.textContent = currentLabel;
        dom.ctxSelectLabel.appendChild(extra);
    }
    dom.ctxSelectLabel.value = currentLabel || (dom.ctxSelectLabel.options[0] ? dom.ctxSelectLabel.options[0].value : '');

    dom.ctxMenu.style.display = 'block';
    const menuRect = dom.ctxMenu.getBoundingClientRect();
    const clampedX = Math.max(8, Math.min(x, window.innerWidth - menuRect.width - 8));
    const clampedY = Math.max(8, Math.min(y, window.innerHeight - menuRect.height - 8));
    dom.ctxMenu.style.left = clampedX + 'px';
    dom.ctxMenu.style.top = clampedY + 'px';
}

export function closeContextMenu() {
    dom.ctxMenu.style.display = 'none';
    ctxState.active = false;
    ctxState.targetBoxId = null;
}

export function updateInfoPanel(frameKey, boxes, callbacks = {}) {
    const { onDelete, onSelect, onContextMenu } = callbacks;
    dom.infoDisplay.innerHTML = '';

    const header = document.createElement('div');
    header.className = 'info-header';
    header.textContent = 'Frame: ';
    const keySpan = document.createElement('span');
    keySpan.style.color = '#fff';
    keySpan.textContent = frameKey || '-';
    header.appendChild(keySpan);
    dom.infoDisplay.appendChild(header);

    const boxIds = Object.keys(boxes || {}).sort();
    if (boxIds.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'waiting-text';
        empty.textContent = 'No boxes on this frame';
        dom.infoDisplay.appendChild(empty);
        return;
    }

    const countEl = document.createElement('div');
    countEl.className = 'info-subhead';
    countEl.textContent = `Boxes (${boxIds.length})`;
    dom.infoDisplay.appendChild(countEl);

    boxIds.forEach(id => {
        const b = boxes[id];
        const label = b.detection?.label || '';
        const color = getColorForLabel(label, state.labelNames);

        const item = document.createElement('div');
        item.className = 'box-item';
        item.style.borderLeftColor = color;

        item.addEventListener('click', () => {
            if (onSelect) onSelect(id);
            else window.selectBox(id);
        });
        item.addEventListener('contextmenu', (ev) => {
            ev.preventDefault();
            if (onContextMenu) onContextMenu(ev.clientX, ev.clientY, id);
            else openContextMenu(ev.clientX, ev.clientY, id);
        });

        const delBtn = document.createElement('div');
        delBtn.className = 'delete-btn';
        delBtn.title = 'Delete box';
        delBtn.innerHTML = '<i class="fa-solid fa-xmark"></i>';
        delBtn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            if (onDelete) onDelete(id);
            else if (window.deleteBox) window.deleteBox(id);
        });

        const idEl = document.createElement('div');
        idEl.className = 'box-id';
        idEl.textContent = id;

        const coordsEl = document.createElement('div');
        const k1 = document.createElement('span');
        k1.className = 'prop-key';
        k1.textContent = 'xywhn';
        const v1 = document.createElement('span');
        v1.className = 'prop-val';
        const xywhnStr = (b.xywhn || []).map(n => Number(n).toFixed(3)).join(', ');
        v1.textContent = `[${xywhnStr}]`;
        coordsEl.append(k1, v1);

        item.append(delBtn, idEl, coordsEl);

        if (label) {
            const lblRow = document.createElement('div');
            const k2 = document.createElement('span');
            k2.className = 'prop-key';
            k2.textContent = 'label';
            const v2 = document.createElement('span');
            v2.className = 'prop-val';
            v2.style.color = color;
            v2.textContent = label;
            lblRow.append(k2, v2);
            item.appendChild(lblRow);
        }

        dom.infoDisplay.appendChild(item);
    });
}

export function renderLabelChips(names, selectedLabel, onSelect) {
    if (!dom.labelChips) return;
    dom.labelChips.innerHTML = '';

    if (!names || names.length === 0) {
        const hint = document.createElement('span');
        hint.className = 'chip-empty';
        hint.textContent = 'Press + to create a label';
        dom.labelChips.appendChild(hint);
        return;
    }

    names.forEach((name, idx) => {
        const color = getColorForLabel(name, names);
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'label-chip' + (name === selectedLabel ? ' active' : '');
        btn.style.setProperty('--chip-color', color);
        btn.title = idx < 9 ? `${name} (Hotkey ${idx + 1})` : name;

        const dot = document.createElement('span');
        dot.className = 'chip-dot';
        dot.style.backgroundColor = color;

        const txt = document.createElement('span');
        txt.textContent = idx < 9 ? `${idx + 1}. ${name}` : name;

        btn.append(dot, txt);
        btn.addEventListener('click', () => onSelect(name));
        dom.labelChips.appendChild(btn);
    });
}

export function renderTimelineTicks(frameKeys, annotatedKeys, currentIndex) {
    if (!dom.timelineTicks) return;
    dom.timelineTicks.innerHTML = '';
    const total = frameKeys.length;
    if (total === 0) return;

    // Sample ticks if video has thousands of frames so DOM stays fast
    const maxSegments = 250;
    if (total <= maxSegments) {
        frameKeys.forEach((key, idx) => {
            const tick = document.createElement('div');
            tick.className = 'timeline-tick';
            if (annotatedKeys.has(key)) tick.classList.add('annotated');
            if (idx === currentIndex) tick.classList.add('current');
            dom.timelineTicks.appendChild(tick);
        });
    } else {
        for (let b = 0; b < maxSegments; b++) {
            const start = Math.floor((b * total) / maxSegments);
            const end = Math.max(start + 1, Math.floor(((b + 1) * total) / maxSegments));
            let hasAnn = false;
            let isCur = false;
            for (let i = start; i < end; i++) {
                if (annotatedKeys.has(frameKeys[i])) hasAnn = true;
                if (i === currentIndex) isCur = true;
            }
            const tick = document.createElement('div');
            tick.className = 'timeline-tick';
            if (hasAnn) tick.classList.add('annotated');
            if (isCur) tick.classList.add('current');
            dom.timelineTicks.appendChild(tick);
        }
    }

    if (dom.annotatedCounter) {
        dom.annotatedCounter.textContent = `Labeled: ${annotatedKeys.size} / ${total}`;
    }
}

export function renderFrameGrid(frameKeys, annotatedKeys, currentIndex, onJump) {
    if (!dom.frameGridBody) return;
    dom.frameGridBody.innerHTML = '';

    const total = frameKeys ? frameKeys.length : 0;
    const labeledItems = [];
    if (total > 0 && annotatedKeys && annotatedKeys.size > 0) {
        for (let idx = 0; idx < total; idx++) {
            const key = frameKeys[idx];
            if (annotatedKeys.has(key)) {
                labeledItems.push({ key, idx });
            }
        }
    }

    if (dom.frameGridTitle) {
        dom.frameGridTitle.textContent = `Labeled Frames (${labeledItems.length} / ${total})`;
    }

    if (total === 0) {
        dom.frameGridBody.innerHTML = '<div class="waiting-text" style="grid-column: 1 / -1;">No frames available</div>';
        return;
    }

    if (labeledItems.length === 0) {
        dom.frameGridBody.innerHTML = '<div class="waiting-text" style="grid-column: 1 / -1;">No labeled frames yet</div>';
        return;
    }

    let activeCard = null;
    labeledItems.forEach(({ key, idx }) => {
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'frame-grid-item annotated';
        if (idx === currentIndex) {
            card.classList.add('current');
            activeCard = card;
        }

        const idxEl = document.createElement('span');
        idxEl.className = 'frame-grid-idx';
        idxEl.textContent = `#${idx + 1}`;

        const nameEl = document.createElement('span');
        nameEl.className = 'frame-grid-name';
        nameEl.textContent = key;
        nameEl.title = key;

        const statusEl = document.createElement('span');
        statusEl.className = 'frame-grid-badge';
        statusEl.textContent = 'Labeled';

        card.append(idxEl, nameEl, statusEl);
        card.addEventListener('click', () => onJump(idx));
        dom.frameGridBody.appendChild(card);
    });

    if (activeCard) {
        requestAnimationFrame(() => activeCard.scrollIntoView({ block: 'nearest' }));
    }
}

window.selectBox = function(id) {
    const r = findBoxRect(id);
    if (r) {
        tr.nodes([r]);
        layer.batchDraw();
    }
};

window.openContextMenu = openContextMenu;
