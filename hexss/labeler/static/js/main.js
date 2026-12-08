import {CONFIG, getColorForLabel} from './config.js';
import {state, dom, isFetching, setFetching, newAbortController, abortPendingFetch} from './state.js';
import * as api from './api.js';
import * as canvas from './canvas.js';
import * as ui from './ui.js';

let lastSelectedLabel = '';
let boxSeq = 0;

function nextBoxId() {
    boxSeq = (boxSeq + 1) % 1000;
    return `${Date.now()}_${boxSeq}`;
}

function cloneBoxes(boxes) {
    return JSON.parse(JSON.stringify(boxes || {}));
}

function pushUndoSnapshot(prevBoxes) {
    state.undoStack.push(cloneBoxes(prevBoxes));
    if (state.undoStack.length > 40) state.undoStack.shift();
    state.redoStack = [];
    updateHistoryButtons();
}

function updateHistoryButtons() {
    if (dom.btnUndo) dom.btnUndo.disabled = state.undoStack.length === 0;
    if (dom.btnRedo) dom.btnRedo.disabled = state.redoStack.length === 0;
}

function syncAnnotatedKeyStatus(frameKey) {
    if (!frameKey) return;
    if (Object.keys(state.annotations || {}).length > 0) {
        state.annotatedKeys.add(frameKey);
    } else {
        state.annotatedKeys.delete(frameKey);
    }
    ui.renderTimelineTicks(state.frameKeys, state.annotatedKeys, state.currentIndex);
}

function formatFrameStatus(index, frameKey) {
    const total = state.frameKeys.length;
    if (total === 0) return 'No frames';
    const base = `Frame ${index + 1} / ${total}`;
    if (state.mediaType === 'dir') {
        return `${base} — ${frameKey}`;
    }
    if (state.fps > 0) {
        const sec = index / state.fps;
        const mins = Math.floor(sec / 60);
        const rem = (sec % 60).toFixed(1).padStart(4, '0');
        return `${base} (${mins}:${rem})`;
    }
    return base;
}

function updateMediaTypeBadge() {
    if (!dom.mediaTypeBadge) return;
    if (state.mediaType === 'dir') {
        dom.mediaTypeBadge.textContent = 'IMAGE DIR';
        dom.mediaTypeBadge.className = 'media-badge dir';
    } else if (state.mediaType === 'video') {
        dom.mediaTypeBadge.textContent = state.fps > 0 ? `VIDEO ${Math.round(state.fps)}fps` : 'VIDEO';
        dom.mediaTypeBadge.className = 'media-badge video';
    } else {
        dom.mediaTypeBadge.textContent = '-';
        dom.mediaTypeBadge.className = 'media-badge';
    }
}

// ========================================================
// 1. SYNC LOOP & FRAME UPDATING
// ========================================================
setInterval(async () => {
    if (state.frameKeys.length > 0 &&
        state.targetIndex !== state.currentIndex &&
        !isFetching) {
        try {
            setFetching(true);
            await updateFrame(state.targetIndex, false);
        } catch (err) {
            console.error('Sync Loop Error:', err);
        } finally {
            setFetching(false);
        }
    }
}, 80);

async function updateFrame(index, isNewMedia = false) {
    if (state.frameKeys.length === 0) return;
    const signal = newAbortController().signal;
    const attemptIndex = Math.max(0, Math.min(parseInt(index, 10) || 0, state.frameKeys.length - 1));
    const frameKey = state.frameKeys[attemptIndex];

    dom.status.innerText = formatFrameStatus(attemptIndex, frameKey);
    if (parseInt(dom.slider.value, 10) !== attemptIndex) dom.slider.value = attemptIndex;

    try {
        const data = await api.fetchUpdateFrame(frameKey, state.source, signal);

        state.currentIndex = attemptIndex;
        state.undoStack = [];
        state.redoStack = [];
        updateHistoryButtons();

        if (data && data.status === 'success') {
            state.annotations = data.annotation.boxes || {};
            if (data.annotation.detections &&
                data.annotation.detections.result &&
                data.annotation.detections.result.boxes) {
                state.predictions = data.annotation.detections.result.boxes;
            } else {
                state.predictions = [];
            }
            syncAnnotatedKeyStatus(frameKey);
            ui.updateInfoPanel(frameKey, state.annotations, {
                onDelete: deleteBox,
                onSelect: (id) => window.selectBox(id),
                onContextMenu: ui.openContextMenu
            });
        }

        const newSrc = api.getImageURL(state.source, frameKey);
        await new Promise((resolve, reject) => {
            canvas.imageObj.onload = () => {
                canvas.konvaImage.width(canvas.imageObj.width);
                canvas.konvaImage.height(canvas.imageObj.height);
                if (isNewMedia || state.autoFit) {
                    canvas.fitImageToStage();
                }
                redrawCanvasBoxes();
                resolve();
            };
            canvas.imageObj.onerror = (e) => reject(e);
            canvas.imageObj.src = newSrc;
        });

    } catch (e) {
        if (e.name !== 'AbortError') {
            console.error('UpdateFrame Error:', e);
            state.currentIndex = -1;
        }
    }
}

function redrawCanvasBoxes() {
    canvas.drawAnnotations(state.annotations);
    canvas.drawPredictions(state.predictions, convertPredictionToBox);
    canvas.boxGroup.getChildren().forEach(child => {
        if (child.getAttr('kind') === 'rect') attachBoxEvents(child);
    });
    updatePredictButtons();
    canvas.layer.batchDraw();
}

async function ensureLabelRegistered(label) {
    if (!label || label === 'New' || state.labelNames.includes(label)) return;
    try {
        await api.fetchLoadDetectionLabels(label);
        await loadDetectionLabels();
    } catch (e) {
        console.error('Failed to register label:', e);
    }
}

async function convertPredictionToBox(predData, predIdx = null) {
    const prevSnapshot = cloneBoxes(state.annotations);
    const newId = nextBoxId();
    const label = predData.label || getActiveLabel();
    const fk = state.frameKeys[state.currentIndex];
    state.annotations[newId] = {xywhn: predData.xywhn, detection: {label}};
    try {
        await api.postUpdateBox({
            source: state.source,
            frame_key: fk,
            box_id: newId,
            xywhn: predData.xywhn,
            detection_label: label
        });
        await ensureLabelRegistered(label);
        if (predIdx !== null && predIdx >= 0) {
            const dismissRes = await api.fetchPredictDismiss({
                source: state.source,
                frame_key: fk,
                index: predIdx
            });
            state.predictions = dismissRes?.remaining || state.predictions.filter((_, i) => i !== predIdx);
        } else {
            state.predictions = state.predictions.filter(p => p !== predData);
        }
        pushUndoSnapshot(prevSnapshot);
        syncAnnotatedKeyStatus(fk);
        ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
        redrawCanvasBoxes();
    } catch (e) {
        console.error(e);
        delete state.annotations[newId];
    }
}

async function loadMedia(src) {
    stopPlayback();
    dom.slider.disabled = true;
    abortPendingFetch();
    setFetching(true);
    try {
        const d = await api.fetchSetMedia(src);
        state.source = d.source || src;
        state.mediaType = d.media_type || null;
        state.fps = d.fps || 0;
        state.frameKeys = d.frame_keys || [];
        state.annotatedKeys = new Set(d.annotated_keys || []);
        state.currentIndex = -1;
        state.targetIndex = 0;
        state.undoStack = [];
        state.redoStack = [];
        updateHistoryButtons();
        updateMediaTypeBadge();

        if (state.frameKeys.length === 0) {
            dom.slider.min = 0;
            dom.slider.max = 0;
            dom.slider.value = 0;
            dom.slider.disabled = true;
            dom.status.innerText = 'No frames found';
            ui.renderTimelineTicks([], new Set(), 0);
            ui.updateInfoPanel('-', {});
            canvas.boxGroup.destroyChildren();
            canvas.predictionGroup.destroyChildren();
            canvas.layer.batchDraw();
            setFetching(false);
            return;
        }

        dom.slider.min = 0;
        dom.slider.max = state.frameKeys.length - 1;
        dom.slider.value = 0;
        dom.slider.disabled = false;
        ui.renderTimelineTicks(state.frameKeys, state.annotatedKeys, 0);
        canvas.stage.scale({x: 1, y: 1});
        canvas.stage.position({x: 0, y: 0});
        setFetching(false);
        await updateFrame(0, true);
    } catch (e) {
        console.error(e);
        alert(`Failed to load media "${src}": ${e.message}`);
        setFetching(false);
    }
}

// ========================================================
// 2. BOX CRUD, UNDO/REDO & COPY PREVIOUS FRAME
// ========================================================
function getActiveLabel() {
    const lbl = dom.detectLabel.value;
    if (!lbl || lbl === '__NEW_LABEL__') return 'New';
    return lbl;
}

async function saveAnnotation(rectNode) {
    const imgW = canvas.imageObj.width;
    const imgH = canvas.imageObj.height;
    if (!imgW || !imgH) return;
    canvas.clampRectToImage(rectNode);
    updateLocalBoxState(rectNode);
    const boxId = rectNode.getAttr('boxId');
    const boxData = state.annotations[boxId];
    const fk = state.frameKeys[state.currentIndex];
    try {
        await api.postUpdateBox({
            source: state.source,
            frame_key: fk,
            box_id: boxId,
            xywhn: boxData.xywhn,
            detection_label: boxData.detection ? boxData.detection.label : null
        });
        syncAnnotatedKeyStatus(fk);
    } catch (e) {
        console.error(e);
    }
}

async function deleteBox(boxId) {
    if (!boxId || !state.annotations[boxId]) return;
    const prevSnapshot = cloneBoxes(state.annotations);
    const rect = canvas.findBoxRect(boxId);
    if (rect) {
        if (canvas.tr.nodes().indexOf(rect) >= 0) {
            canvas.tr.nodes([]);
        }
        const lbl = canvas.findBoxLabel(boxId);
        if (lbl) lbl.destroy();
        rect.destroy();
        canvas.layer.batchDraw();
    }
    delete state.annotations[boxId];
    pushUndoSnapshot(prevSnapshot);

    const fk = state.frameKeys[state.currentIndex];
    syncAnnotatedKeyStatus(fk);
    ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
    try {
        await api.postRemoveBox({source: state.source, frame_key: fk, box_id: boxId});
    } catch (e) {
        console.error(e);
    }
}

function updateLocalBoxState(rectNode) {
    const imgW = canvas.imageObj.width;
    const imgH = canvas.imageObj.height;
    if (!imgW || !imgH) return;

    const id = rectNode.getAttr('boxId');
    const x = rectNode.x();
    const y = rectNode.y();
    const w = Math.abs(rectNode.width());
    const h = Math.abs(rectNode.height());
    const ncx = Math.max(0, Math.min(1, (x + w / 2) / imgW));
    const ncy = Math.max(0, Math.min(1, (y + h / 2) / imgH));
    const nw = Math.max(0, Math.min(1, w / imgW));
    const nh = Math.max(0, Math.min(1, h / imgH));

    state.annotations[id] = state.annotations[id] || {};
    state.annotations[id].xywhn = [ncx, ncy, nw, nh];
    const fk = state.frameKeys[state.currentIndex];
    ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
}

let transformStartSnapshot = null;

function attachBoxEvents(rect) {
    rect.on('click tap', (e) => {
        if (state.currentTool === 'move' && !state.spacePanning) {
            canvas.tr.nodes([rect]);
            canvas.layer.batchDraw();
            e.cancelBubble = true;
        }
    });
    rect.on('dragstart', () => {
        transformStartSnapshot = cloneBoxes(state.annotations);
    });
    rect.on('dragmove', () => {
        canvas.clampRectToImage(rect);
        canvas.updateLabelPosition(rect);
        updateLocalBoxState(rect);
    });
    rect.on('dragend', () => {
        if (transformStartSnapshot) {
            pushUndoSnapshot(transformStartSnapshot);
            transformStartSnapshot = null;
        }
        saveAnnotation(rect);
    });
    rect.on('transformstart', () => {
        transformStartSnapshot = cloneBoxes(state.annotations);
    });
    rect.on('transform', () => {
        rect.width(Math.abs(rect.width() * rect.scaleX()));
        rect.height(Math.abs(rect.height() * rect.scaleY()));
        rect.scaleX(1);
        rect.scaleY(1);
        canvas.clampRectToImage(rect);
        canvas.updateLabelPosition(rect);
        updateLocalBoxState(rect);
    });
    rect.on('transformend', () => {
        if (transformStartSnapshot) {
            pushUndoSnapshot(transformStartSnapshot);
            transformStartSnapshot = null;
        }
        saveAnnotation(rect);
    });
}

async function applyFrameBoxesState(newBoxes) {
    const fk = state.frameKeys[state.currentIndex];
    if (!fk) return;
    state.annotations = cloneBoxes(newBoxes);
    syncAnnotatedKeyStatus(fk);
    ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
    redrawCanvasBoxes();
    await api.postSetFrameBoxes({
        source: state.source,
        frame_key: fk,
        boxes: state.annotations
    });
}

async function undo() {
    if (state.undoStack.length === 0) return;
    const prev = state.undoStack.pop();
    state.redoStack.push(cloneBoxes(state.annotations));
    updateHistoryButtons();
    await applyFrameBoxesState(prev);
}

async function redo() {
    if (state.redoStack.length === 0) return;
    const next = state.redoStack.pop();
    state.undoStack.push(cloneBoxes(state.annotations));
    updateHistoryButtons();
    await applyFrameBoxesState(next);
}

async function copyFromPreviousFrame() {
    if (state.currentIndex <= 0 || state.frameKeys.length === 0) return;
    const prevKey = state.frameKeys[state.currentIndex - 1];
    try {
        const res = await api.fetchUpdateFrame(prevKey, state.source);
        const prevBoxes = res?.annotation?.boxes || {};
        const entries = Object.values(prevBoxes);
        if (entries.length === 0) return;

        const beforeSnapshot = cloneBoxes(state.annotations);
        const merged = cloneBoxes(state.annotations);
        entries.forEach(box => {
            merged[nextBoxId()] = cloneBoxes(box);
        });
        pushUndoSnapshot(beforeSnapshot);
        await applyFrameBoxesState(merged);
    } catch (e) {
        console.error('Copy from previous frame failed:', e);
    }
}

// ========================================================
// 3. PLAYBACK, NAVIGATION & FRAME GRID
// ========================================================
function goToFrame(index) {
    if (state.frameKeys.length === 0) return;
    const clamped = Math.max(0, Math.min(index, state.frameKeys.length - 1));
    state.targetIndex = clamped;
    dom.slider.value = clamped;
    dom.status.innerText = `Seeking... ${clamped + 1} / ${state.frameKeys.length}`;
}

function jumpToUnlabeled(direction) {
    const total = state.frameKeys.length;
    if (total === 0) return;
    let i = state.targetIndex + direction;
    while (i >= 0 && i < total) {
        if (!state.annotatedKeys.has(state.frameKeys[i])) {
            goToFrame(i);
            return;
        }
        i += direction;
    }
}

function stopPlayback() {
    if (state.playTimer) {
        clearInterval(state.playTimer);
        state.playTimer = null;
    }
    state.isPlaying = false;
    if (dom.btnPlay) {
        dom.btnPlay.innerHTML = '<i class="fa-solid fa-play"></i>';
        dom.btnPlay.classList.remove('playing');
    }
}

function togglePlayback() {
    if (state.isPlaying) {
        stopPlayback();
        return;
    }
    if (state.frameKeys.length <= 1) return;
    const fps = parseInt(dom.playSpeed?.value || '5', 10) || 5;
    state.isPlaying = true;
    if (dom.btnPlay) {
        dom.btnPlay.innerHTML = '<i class="fa-solid fa-pause"></i>';
        dom.btnPlay.classList.add('playing');
    }
    state.playTimer = setInterval(() => {
        if (isFetching) return;
        if (state.currentIndex >= state.frameKeys.length - 1) {
            stopPlayback();
            return;
        }
        goToFrame(state.currentIndex + 1);
    }, Math.max(50, Math.round(1000 / fps)));
}

function openFrameGridModal() {
    if (!dom.frameGridModal) return;
    ui.renderFrameGrid(state.frameKeys, state.annotatedKeys, state.currentIndex, (idx) => {
        goToFrame(idx);
        closeFrameGridModal();
    });
    dom.frameGridModal.style.display = 'flex';
}

function closeFrameGridModal() {
    if (dom.frameGridModal) dom.frameGridModal.style.display = 'none';
}

window.closeFrameGridModal = closeFrameGridModal;

// ========================================================
// 4. EXPORT & AUGMENTATION LOGIC
// ========================================================
const btnExportCurrent = document.getElementById('btn-export-current');
const btnExportAll = document.getElementById('btn-export-all');
const btnExportStop = document.getElementById('btn-export-stop');
const progressContainer = document.getElementById('export-progress-container');
const progressBar = document.getElementById('export-bar');
const progressPercent = document.getElementById('export-percent');
const statusText = document.getElementById('export-status-text');
const folderNameInput = document.getElementById('outputFolderName');

const btnAugSettings = document.getElementById('btn-aug-settings');
const augSummaryText = document.getElementById('aug-summary-text');
const augModal = document.getElementById('aug-modal');
const augControlsCol = document.getElementById('aug-controls-col');

const inpAugEnabled = document.getElementById('aug-enabled');
const inpAugOutputs = document.getElementById('aug-outputs');
const inpAugValidPct = document.getElementById('aug-valid-pct');
const inpFlipH = document.getElementById('aug-flip-h');
const inpFlipV = document.getElementById('aug-flip-v');
const inpRot90CW = document.getElementById('aug-rot90-cw');
const inpRot90CCW = document.getElementById('aug-rot90-ccw');
const inpRot90180 = document.getElementById('aug-rot90-180');
const inpRotationDeg = document.getElementById('aug-rotation-deg');
const inpShearH = document.getElementById('aug-shear-h');
const inpShearV = document.getElementById('aug-shear-v');
const inpSatPct = document.getElementById('aug-saturation-pct');
const inpExpPct = document.getElementById('aug-exposure-pct');
const inpBriPct = document.getElementById('aug-brightness-pct');
const inpBrighten = document.getElementById('aug-brighten');
const inpDarken = document.getElementById('aug-darken');
const inpHueDeg = document.getElementById('aug-hue-deg');

const valAugRotation = document.getElementById('val-aug-rotation');
const valAugShear = document.getElementById('val-aug-shear');
const valAugSat = document.getElementById('val-aug-saturation');
const valAugExp = document.getElementById('val-aug-exposure');
const valAugBri = document.getElementById('val-aug-brightness');
const valAugHue = document.getElementById('val-aug-hue');

const btnAugPreview = document.getElementById('btn-aug-preview');
const augPreviewImg = document.getElementById('aug-preview-img');
const augPreviewEmpty = document.getElementById('aug-preview-empty');
const augPreviewMeta = document.getElementById('aug-preview-meta');
const btnAugReset = document.getElementById('btn-aug-reset');
const btnAugSave = document.getElementById('btn-aug-save');

const AUG_STORAGE_KEY = 'hexss_labeler_export_aug_v1';

function getDefaultExportSettings() {
    return {
        validRatio: 0.2,
        augmentation: {
            enabled: false,
            outputs_per_example: 2,
            flip: {horizontal: false, vertical: false},
            rotate90: {clockwise: false, counter_clockwise: false, upside_down: false},
            rotation: {deg: 0},
            shear: {horizontal: 0, vertical: 0},
            saturation: {percent: 0},
            exposure: {percent: 0},
            brightness: {percent: 0, brighten: true, darken: true},
            hue: {deg: 0}
        }
    };
}

let exportSettings = loadExportSettingsFromStorage();

function loadExportSettingsFromStorage() {
    const fallback = getDefaultExportSettings();
    try {
        const raw = localStorage.getItem(AUG_STORAGE_KEY);
        if (!raw) return fallback;
        const parsed = JSON.parse(raw);
        return {
            validRatio: typeof parsed.validRatio === 'number' ? parsed.validRatio : 0.2,
            augmentation: {
                ...fallback.augmentation,
                ...(parsed.augmentation || {}),
                flip: {...fallback.augmentation.flip, ...(parsed.augmentation?.flip || {})},
                rotate90: {...fallback.augmentation.rotate90, ...(parsed.augmentation?.rotate90 || {})},
                rotation: {...fallback.augmentation.rotation, ...(parsed.augmentation?.rotation || {})},
                shear: {...fallback.augmentation.shear, ...(parsed.augmentation?.shear || {})},
                saturation: {...fallback.augmentation.saturation, ...(parsed.augmentation?.saturation || {})},
                exposure: {...fallback.augmentation.exposure, ...(parsed.augmentation?.exposure || {})},
                brightness: {...fallback.augmentation.brightness, ...(parsed.augmentation?.brightness || {})},
                hue: {...fallback.augmentation.hue, ...(parsed.augmentation?.hue || {})},
            }
        };
    } catch (_) {
        return fallback;
    }
}

function countActiveAugTransforms(aug) {
    if (!aug) return 0;
    let n = 0;
    if (aug.flip?.horizontal || aug.flip?.vertical) n++;
    if (aug.rotate90?.clockwise || aug.rotate90?.counter_clockwise || aug.rotate90?.upside_down) n++;
    if ((aug.rotation?.deg || 0) > 0) n++;
    if ((aug.shear?.horizontal || 0) > 0 || (aug.shear?.vertical || 0) > 0) n++;
    if ((aug.saturation?.percent || 0) > 0) n++;
    if ((aug.exposure?.percent || 0) > 0) n++;
    if ((aug.brightness?.percent || 0) > 0 && (aug.brightness?.brighten || aug.brightness?.darken)) n++;
    if ((aug.hue?.deg || 0) > 0) n++;
    return n;
}

function updateAugTriggerBadge() {
    if (!btnAugSettings || !augSummaryText) return;
    const aug = exportSettings.augmentation;
    const activeCount = countActiveAugTransforms(aug);
    if (aug.enabled && activeCount > 0 && aug.outputs_per_example > 0) {
        btnAugSettings.classList.add('aug-on');
        augSummaryText.textContent = `Augment: +${aug.outputs_per_example}x (${activeCount} active)`;
    } else {
        btnAugSettings.classList.remove('aug-on');
        augSummaryText.textContent = `Augment: OFF (Val ${Math.round(exportSettings.validRatio * 100)}%)`;
    }
}

function readAugFormState() {
    const validPct = Math.max(0, Math.min(80, parseFloat(inpAugValidPct?.value || '20') || 0));
    return {
        validRatio: validPct / 100.0,
        augmentation: {
            enabled: Boolean(inpAugEnabled?.checked),
            outputs_per_example: Math.max(1, Math.min(20, parseInt(inpAugOutputs?.value || '2', 10) || 2)),
            flip: {
                horizontal: Boolean(inpFlipH?.checked),
                vertical: Boolean(inpFlipV?.checked),
            },
            rotate90: {
                clockwise: Boolean(inpRot90CW?.checked),
                counter_clockwise: Boolean(inpRot90CCW?.checked),
                upside_down: Boolean(inpRot90180?.checked),
            },
            rotation: {
                deg: parseInt(inpRotationDeg?.value || '0', 10) || 0,
            },
            shear: {
                horizontal: parseInt(inpShearH?.value || '0', 10) || 0,
                vertical: parseInt(inpShearV?.value || '0', 10) || 0,
            },
            saturation: {
                percent: parseInt(inpSatPct?.value || '0', 10) || 0,
            },
            exposure: {
                percent: parseInt(inpExpPct?.value || '0', 10) || 0,
            },
            brightness: {
                percent: parseInt(inpBriPct?.value || '0', 10) || 0,
                brighten: Boolean(inpBrighten?.checked),
                darken: Boolean(inpDarken?.checked),
            },
            hue: {
                deg: parseInt(inpHueDeg?.value || '0', 10) || 0,
            },
        }
    };
}

function populateAugForm(settingsObj) {
    const s = settingsObj || exportSettings;
    const aug = s.augmentation;
    if (inpAugEnabled) inpAugEnabled.checked = Boolean(aug.enabled);
    if (inpAugOutputs) inpAugOutputs.value = aug.outputs_per_example ?? 2;
    if (inpAugValidPct) inpAugValidPct.value = Math.round((s.validRatio ?? 0.2) * 100);

    if (inpFlipH) inpFlipH.checked = Boolean(aug.flip?.horizontal);
    if (inpFlipV) inpFlipV.checked = Boolean(aug.flip?.vertical);
    if (inpRot90CW) inpRot90CW.checked = Boolean(aug.rotate90?.clockwise);
    if (inpRot90CCW) inpRot90CCW.checked = Boolean(aug.rotate90?.counter_clockwise);
    if (inpRot90180) inpRot90180.checked = Boolean(aug.rotate90?.upside_down);

    if (inpRotationDeg) inpRotationDeg.value = aug.rotation?.deg ?? 0;
    if (inpShearH) inpShearH.value = aug.shear?.horizontal ?? 0;
    if (inpShearV) inpShearV.value = aug.shear?.vertical ?? 0;
    if (inpSatPct) inpSatPct.value = aug.saturation?.percent ?? 0;
    if (inpExpPct) inpExpPct.value = aug.exposure?.percent ?? 0;
    if (inpBriPct) inpBriPct.value = aug.brightness?.percent ?? 0;
    if (inpBrighten) inpBrighten.checked = aug.brightness?.brighten !== false;
    if (inpDarken) inpDarken.checked = aug.brightness?.darken !== false;
    if (inpHueDeg) inpHueDeg.value = aug.hue?.deg ?? 0;

    refreshAugFormLabels();
}

function refreshAugFormLabels() {
    if (valAugRotation && inpRotationDeg) valAugRotation.textContent = `±${inpRotationDeg.value}°`;
    if (valAugShear && inpShearH && inpShearV) {
        valAugShear.textContent = `H: ±${inpShearH.value}° | V: ±${inpShearV.value}°`;
    }
    if (valAugSat && inpSatPct) valAugSat.textContent = `±${inpSatPct.value}%`;
    if (valAugExp && inpExpPct) valAugExp.textContent = `±${inpExpPct.value}%`;
    if (valAugBri && inpBriPct) {
        const dirs = [];
        if (inpBrighten?.checked) dirs.push('+');
        if (inpDarken?.checked) dirs.push('-');
        valAugBri.textContent = dirs.length ? `${dirs.join('/')} ${inpBriPct.value}%` : '0% (uncheck)';
    }
    if (valAugHue && inpHueDeg) valAugHue.textContent = `±${inpHueDeg.value}°`;
    if (augControlsCol && inpAugEnabled) {
        augControlsCol.classList.toggle('disabled-look', !inpAugEnabled.checked);
    }
}

[
    inpAugEnabled, inpRotationDeg, inpShearH, inpShearV,
    inpSatPct, inpExpPct, inpBriPct, inpBrighten, inpDarken, inpHueDeg
].forEach(el => {
    if (el) el.addEventListener('input', refreshAugFormLabels);
    if (el) el.addEventListener('change', refreshAugFormLabels);
});

// Auto-enable master toggle if user drags any slider or ticks a transform checkbox
[
    inpFlipH, inpFlipV, inpRot90CW, inpRot90CCW, inpRot90180,
    inpRotationDeg, inpShearH, inpShearV, inpSatPct, inpExpPct, inpBriPct, inpHueDeg
].forEach(el => {
    if (!el) return;
    el.addEventListener('input', () => {
        if (inpAugEnabled && !inpAugEnabled.checked) {
            inpAugEnabled.checked = true;
            refreshAugFormLabels();
        }
    });
});

function openAugModal() {
    if (!augModal) return;
    populateAugForm(exportSettings);
    augModal.style.display = 'flex';
}

function closeAugModal() {
    if (augModal) augModal.style.display = 'none';
}

window.closeAugModal = closeAugModal;

if (btnAugSettings) btnAugSettings.addEventListener('click', openAugModal);

if (btnAugReset) {
    btnAugReset.addEventListener('click', () => {
        populateAugForm(getDefaultExportSettings());
    });
}

if (btnAugSave) {
    btnAugSave.addEventListener('click', () => {
        exportSettings = readAugFormState();
        try {
            localStorage.setItem(AUG_STORAGE_KEY, JSON.stringify(exportSettings));
        } catch (_) {
        }
        updateAugTriggerBadge();
        closeAugModal();
    });
}

if (btnAugPreview) {
    btnAugPreview.addEventListener('click', async () => {
        if (!state.source || state.frameKeys.length === 0) {
            alert('Please load a media source first to preview.');
            return;
        }
        const draft = readAugFormState();
        const fk = state.frameKeys[Math.max(0, state.currentIndex)] || state.frameKeys[0];
        btnAugPreview.disabled = true;
        if (augPreviewMeta) augPreviewMeta.textContent = 'Generating sample preview...';
        try {
            const res = await api.fetchExportPreview({
                source: state.source,
                frame_key: fk,
                augmentation: {...draft.augmentation, enabled: true},
            });
            if (res.status === 'success' && res.image) {
                if (augPreviewImg) {
                    augPreviewImg.src = res.image;
                    augPreviewImg.style.display = 'block';
                }
                if (augPreviewEmpty) augPreviewEmpty.style.display = 'none';
                const sp = res.sampled || {};
                if (augPreviewMeta) {
                    augPreviewMeta.textContent =
                        `Frame: ${res.frame_key} | Boxes: ${res.box_count} | ` +
                        `Flip(H:${sp.hflip ? 'Y' : 'N'},V:${sp.vflip ? 'Y' : 'N'}) ` +
                        `Rot90:${sp.rot90_mode} | Rot:${Number(sp.angle_deg || 0).toFixed(1)}° ` +
                        `Shear(${Number(sp.shear_x_deg || 0).toFixed(1)}°,${Number(sp.shear_y_deg || 0).toFixed(1)}°)`;
                }
            } else {
                alert('Preview error: ' + (res.message || 'Unknown error'));
            }
        } catch (e) {
            console.error(e);
            if (augPreviewMeta) augPreviewMeta.textContent = 'Preview failed: ' + e.message;
        } finally {
            btnAugPreview.disabled = false;
        }
    });
}

updateAugTriggerBadge();

let exportEventSource = null;

async function handleExport(isAll) {
    const label = isAll ? 'ALL media sources' : 'CURRENT media source';
    const aug = exportSettings.augmentation;
    const activeCount = countActiveAugTransforms(aug);
    const augNote = (aug.enabled && activeCount > 0)
        ? `\nAugmentation: ON (+${aug.outputs_per_example}x per train frame, ${activeCount} transform groups)`
        : '\nAugmentation: OFF';
    if (!confirm(`Start converting ${label} to YOLO dataset?${augNote}`)) return;

    const folderName = folderNameInput.value.trim() || 'export_result';

    setExportUIState('running');
    statusText.innerText = 'Initializing...';
    progressBar.style.width = '0%';
    progressPercent.innerText = '0%';
    progressBar.style.backgroundColor = '#3498db';

    try {
        const res = await api.fetchExportStart(isAll, folderName, state.source, exportSettings);
        if (res.status === 'success') {
            startExportStream();
        } else {
            alert('Error starting export: ' + res.message);
            setExportUIState('idle');
        }
    } catch (e) {
        console.error(e);
        alert('Failed to send export request.');
        setExportUIState('idle');
    }
}

function startExportStream() {
    if (exportEventSource) exportEventSource.close();

    exportEventSource = new EventSource(api.getExportStreamURL());

    exportEventSource.onmessage = (e) => {
        const data = JSON.parse(e.data);
        const pct = data.progress || 0;
        progressBar.style.width = pct + '%';
        progressPercent.innerText = Math.round(pct) + '%';
        statusText.innerText = data.message || data.status;

        if (['completed', 'error', 'stopped'].includes(data.status)) {
            exportEventSource.close();
            exportEventSource = null;

            if (data.status === 'completed') {
                progressBar.style.backgroundColor = '#2ecc71';
                setTimeout(() => {
                    alert(data.message || 'Export Completed Successfully!');
                    setExportUIState('idle');
                }, 300);
            } else if (data.status === 'error') {
                progressBar.style.backgroundColor = '#e74c3c';
                alert('Export Failed: ' + data.message);
                setExportUIState('idle');
            } else {
                statusText.innerText = 'Stopped by user.';
                progressBar.style.backgroundColor = '#95a5a6';
                setTimeout(() => setExportUIState('idle'), 800);
            }
        }
    };

    exportEventSource.onerror = () => {
        console.error('Export Stream Connection Lost');
        if (exportEventSource) exportEventSource.close();
        statusText.innerText = 'Connection lost.';
        setExportUIState('idle');
    };
}

async function stopExport() {
    if (!confirm('Stop Export process?')) return;
    try {
        statusText.innerText = 'Stopping...';
        await api.fetchExportStop();
    } catch (e) {
        console.error(e);
        statusText.innerText = 'Error stopping.';
    }
}

function setExportUIState(uiState) {
    const running = uiState === 'running';
    btnExportCurrent.disabled = running;
    btnExportAll.disabled = running;
    folderNameInput.disabled = running;
    if (btnAugSettings) btnAugSettings.disabled = running;
    progressContainer.style.display = running ? 'block' : 'none';
}

if (btnExportCurrent) btnExportCurrent.addEventListener('click', () => handleExport(false));
if (btnExportAll) btnExportAll.addEventListener('click', () => handleExport(true));
if (btnExportStop) btnExportStop.addEventListener('click', stopExport);

// ========================================================
// 5. TRAINING LOGIC & SETTINGS
// ========================================================
const btnTrain = document.getElementById('btn-train');
const btnStopTrain = document.getElementById('btn-stop-train');
const btnViewLogs = document.getElementById('btn-view-logs');
const trainContainer = document.getElementById('train-progress-container');
const trainStatusText = document.getElementById('train-status-text');
const trainPercent = document.getElementById('train-percent');
const trainBar = document.getElementById('train-bar');

const modalTrain = document.getElementById('train-modal');
const logsArea = document.getElementById('train-logs-area');

const settingsModal = document.getElementById('settings-modal');
const btnSettings = document.getElementById('btn-train-settings');
const btnSaveSettings = document.getElementById('btn-save-settings');
const inpModel = document.getElementById('cfg-model');
const inpEpochs = document.getElementById('cfg-epochs');
const inpImgsz = document.getElementById('cfg-imgsz');

let trainEventSource = null;

window.closeSettingsModal = function () {
    if (settingsModal) settingsModal.style.display = 'none';
};

if (btnSettings) {
    btnSettings.addEventListener('click', async () => {
        if (settingsModal) settingsModal.style.display = 'flex';
        try {
            const res = await api.fetchGetConfig();
            if (res.status === 'success' && res.config) {
                if (res.config.model) inpModel.value = res.config.model.value;
                if (res.config.epochs) inpEpochs.value = res.config.epochs.value;
                if (res.config.imgsz) inpImgsz.value = res.config.imgsz.value;
            }
        } catch (e) {
            console.error('Failed to load config', e);
            alert('Could not load current configuration.');
        }
    });
}

if (btnSaveSettings) {
    btnSaveSettings.addEventListener('click', async () => {
        const payload = {
            model: inpModel.value,
            epochs: parseInt(inpEpochs.value, 10),
            imgsz: parseInt(inpImgsz.value, 10)
        };

        try {
            btnSaveSettings.innerText = 'Saving...';
            const res = await api.fetchSaveConfig(payload);
            if (res.status === 'success') {
                window.closeSettingsModal();
            } else {
                alert('Error saving config: ' + (res.message || 'Unknown error'));
            }
        } catch (e) {
            console.error(e);
            alert('Connection error while saving.');
        } finally {
            btnSaveSettings.innerText = 'Save Config';
        }
    });
}

if (btnTrain) {
    btnTrain.addEventListener('click', async () => {
        const folderName = folderNameInput.value.trim() || 'export_result';
        if (!confirm(`Start YOLO Training using dataset "${folderName}"?`)) return;

        setTrainUIState('running');
        logsArea.innerText = 'Initializing training sequence...\n';
        trainBar.style.width = '0%';
        trainPercent.innerText = '0%';
        trainStatusText.innerText = 'Initializing...';
        trainBar.style.backgroundColor = '#9b59b6';

        try {
            const res = await api.fetchTrainStart(folderName);
            if (res.status === 'success') {
                startTrainingStream();
            } else {
                alert(`Error: ${res.message}`);
                logsArea.innerText += `Error: ${res.message}\n`;
                setTrainUIState('idle');
            }
        } catch (e) {
            console.error(e);
            alert(`Connection Error: ${e.message}`);
            setTrainUIState('idle');
        }
    });
}

if (btnViewLogs) btnViewLogs.addEventListener('click', () => {
    modalTrain.style.display = 'flex';
});
window.closeTrainModal = function () {
    modalTrain.style.display = 'none';
};

function startTrainingStream() {
    if (trainEventSource) trainEventSource.close();
    trainEventSource = new EventSource(api.getTrainStreamURL());

    trainEventSource.onmessage = (e) => {
        const data = JSON.parse(e.data);
        if (data.status === 'idle') return;

        const pct = data.progress || data.display_percent || data.percent || 0;
        trainBar.style.width = pct + '%';
        trainPercent.innerText = Math.round(pct) + '%';

        if (data.total_epochs > 0 && data.remaining) {
            const timeRem = `${data.remaining.hours}h ${data.remaining.minutes}m`;
            trainStatusText.innerText = `Ep: ${data.epoch}/${data.total_epochs} | ${timeRem}`;
        } else {
            trainStatusText.innerText = data.message;
        }

        if (data.message) {
            const timeStr = new Date().toLocaleTimeString();
            const lines = logsArea.innerText.split('\n');
            const lastLine = lines[lines.length - 2] || '';
            if (!lastLine.endsWith(data.message)) {
                logsArea.innerText += `[${timeStr}] ${data.message}\n`;
                logsArea.scrollTop = logsArea.scrollHeight;
            }
        }

        if (['completed', 'error', 'stopped'].includes(data.status)) {
            trainEventSource.close();
            trainEventSource = null;

            if (data.status === 'completed') {
                trainBar.style.backgroundColor = '#2ecc71';
                trainStatusText.innerText = 'Completed!';
                loadPredictModels();
                alert('Training Completed Successfully!');
            } else if (data.status === 'error') {
                trainBar.style.backgroundColor = '#e74c3c';
                trainStatusText.innerText = 'Error';
                alert('Training Failed: ' + data.message);
            } else {
                trainBar.style.backgroundColor = '#95a5a6';
                trainStatusText.innerText = 'Stopped';
            }

            setTimeout(() => setTrainUIState('idle'), 3000);
        }
    };

    trainEventSource.onerror = () => {
        console.error('Train Stream Lost');
        trainStatusText.innerText = 'Connection lost';
        if (trainEventSource) trainEventSource.close();
        setTrainUIState('idle');
    };
}

if (btnStopTrain) {
    btnStopTrain.addEventListener('click', async () => {
        if (!confirm('Stop current training?')) return;
        try {
            trainStatusText.innerText = 'Stopping...';
            logsArea.innerText += '\n--- Sending stop signal... ---\n';
            await api.fetchTrainStop();
        } catch (e) {
            console.error(e);
        }
    });
}

function setTrainUIState(uiState) {
    if (uiState === 'running') {
        btnTrain.disabled = true;
        btnTrain.style.display = 'none';
        trainContainer.style.display = 'block';
        if (btnSettings) btnSettings.disabled = true;
    } else {
        btnTrain.disabled = false;
        btnTrain.style.display = 'block';
        trainContainer.style.display = 'none';
        if (btnSettings) btnSettings.disabled = false;
    }
}

// ========================================================
// 5B. AI AUTO-PREDICT LOGIC
// ========================================================
const predictModelSelect = document.getElementById('predictModel');
const btnRefreshModels = document.getElementById('btn-refresh-models');
const predictConfInput = document.getElementById('predictConf');
const btnPredictFrame = document.getElementById('btn-predict-frame');
const btnPredictAll = document.getElementById('btn-predict-all');
const btnAcceptAll = document.getElementById('btn-accept-all');
const btnClearPreds = document.getElementById('btn-clear-preds');
const predictProgressContainer = document.getElementById('predict-progress-container');
const predictBar = document.getElementById('predict-bar');
const predictStatusText = document.getElementById('predict-status-text');
const predictPercent = document.getElementById('predict-percent');
const btnPredictStop = document.getElementById('btn-predict-stop');

let predictEventSource = null;

function updatePredictButtons() {
    const count = (state.predictions || []).length;
    if (btnAcceptAll) {
        btnAcceptAll.disabled = count === 0;
        btnAcceptAll.innerHTML = `<i class="fa-solid fa-check-double"></i> Accept (${count})`;
    }
    if (btnClearPreds) {
        btnClearPreds.disabled = state.frameKeys.length === 0;
    }
}

async function loadPredictModels() {
    if (!predictModelSelect) return;
    const prev = predictModelSelect.value;
    try {
        const res = await api.fetchPredictModels();
        if (res.status === 'success' && Array.isArray(res.models)) {
            predictModelSelect.innerHTML = '';
            res.models.forEach(m => {
                const opt = document.createElement('option');
                opt.value = m;
                opt.textContent = m;
                predictModelSelect.appendChild(opt);
            });
            if (prev && res.models.includes(prev)) {
                predictModelSelect.value = prev;
            }
        }
    } catch (e) {
        console.error('Failed to load predict models:', e);
    }
}

function setPredictUIState(uiState) {
    const running = uiState === 'running';
    if (btnPredictFrame) btnPredictFrame.disabled = running;
    if (btnPredictAll) btnPredictAll.disabled = running;
    if (predictModelSelect) predictModelSelect.disabled = running;
    if (predictConfInput) predictConfInput.disabled = running;
    if (predictProgressContainer) {
        predictProgressContainer.style.display = running ? 'block' : 'none';
    }
}

async function refreshCurrentFramePredictions() {
    if (state.currentIndex < 0 || state.currentIndex >= state.frameKeys.length) return;
    const fk = state.frameKeys[state.currentIndex];
    try {
        const data = await api.fetchUpdateFrame(fk, state.source);
        if (data?.status === 'success') {
            state.predictions = data.annotation?.detections?.result?.boxes || [];
            redrawCanvasBoxes();
        }
    } catch (e) {
        console.error('Failed to refresh predictions:', e);
    }
}

async function startPredict(mode = 'frame') {
    if (!state.source || state.frameKeys.length === 0) {
        alert('Please select a media source first.');
        return;
    }
    if (mode === 'all' && !confirm(`Run AI Auto-Predict on ALL ${state.frameKeys.length} frames?`)) {
        return;
    }

    const fk = state.frameKeys[Math.max(0, state.currentIndex)] || state.frameKeys[0];
    const conf = parseFloat(predictConfInput?.value || '0.5') || 0.5;
    const model = predictModelSelect?.value || 'yolo11m.pt';

    setPredictUIState('running');
    if (predictBar) {
        predictBar.style.width = '0%';
        predictBar.style.backgroundColor = '#2980b9';
    }
    if (predictPercent) predictPercent.innerText = '0%';
    if (predictStatusText) predictStatusText.innerText = 'Starting...';

    try {
        const res = await api.fetchPredictStart({
            source: state.source,
            model,
            conf,
            mode,
            frame_key: fk,
            overwrite: mode === 'frame'
        });
        if (res.status === 'success') {
            startPredictStream(mode);
        } else {
            alert('Predict error: ' + res.message);
            setPredictUIState('idle');
        }
    } catch (e) {
        console.error(e);
        alert('Failed to start prediction.');
        setPredictUIState('idle');
    }
}

function startPredictStream(mode) {
    if (predictEventSource) predictEventSource.close();
    predictEventSource = new EventSource(api.getPredictStreamURL());

    predictEventSource.onmessage = async (e) => {
        const data = JSON.parse(e.data);
        if (data.status === 'idle') return;

        const pct = data.progress || 0;
        if (predictBar) predictBar.style.width = pct + '%';
        if (predictPercent) predictPercent.innerText = Math.round(pct) + '%';
        if (predictStatusText) predictStatusText.innerText = data.message || data.status;

        if (mode === 'all' && data.processed === 1) {
            refreshCurrentFramePredictions();
        }

        if (['completed', 'error', 'stopped'].includes(data.status)) {
            predictEventSource.close();
            predictEventSource = null;

            if (data.status === 'completed') {
                if (predictBar) predictBar.style.backgroundColor = '#2ecc71';
                await refreshCurrentFramePredictions();
                setTimeout(() => setPredictUIState('idle'), 400);
            } else if (data.status === 'error') {
                if (predictBar) predictBar.style.backgroundColor = '#e74c3c';
                alert('Prediction Failed: ' + data.message);
                setPredictUIState('idle');
            } else {
                if (predictBar) predictBar.style.backgroundColor = '#95a5a6';
                await refreshCurrentFramePredictions();
                setTimeout(() => setPredictUIState('idle'), 600);
            }
        }
    };

    predictEventSource.onerror = () => {
        if (predictEventSource) predictEventSource.close();
        predictEventSource = null;
        setPredictUIState('idle');
    };
}

async function acceptAllPredictions() {
    const preds = state.predictions || [];
    if (preds.length === 0 || state.currentIndex < 0) return;

    const fk = state.frameKeys[state.currentIndex];
    const prevSnapshot = cloneBoxes(state.annotations);
    const merged = cloneBoxes(state.annotations);
    const newLabels = new Set();

    preds.forEach(p => {
        const lbl = p.label || getActiveLabel();
        merged[nextBoxId()] = {
            xywhn: p.xywhn,
            detection: {label: lbl}
        };
        if (lbl && lbl !== 'New' && !state.labelNames.includes(lbl)) {
            newLabels.add(lbl);
        }
    });

    try {
        for (const lbl of newLabels) {
            await ensureLabelRegistered(lbl);
        }
        pushUndoSnapshot(prevSnapshot);
        await applyFrameBoxesState(merged);
        await api.fetchPredictDismiss({source: state.source, frame_key: fk});
        state.predictions = [];
        redrawCanvasBoxes();
    } catch (e) {
        console.error('Accept all predictions failed:', e);
    }
}

async function clearPredictionsHandler(allFrames = false) {
    if (!state.source) return;
    if (allFrames && !confirm(`Clear cached AI predictions for ALL frames of "${state.source}"?`)) return;
    const fk = allFrames ? null : state.frameKeys[state.currentIndex];
    try {
        await api.fetchPredictClear({source: state.source, frame_key: fk});
        state.predictions = [];
        redrawCanvasBoxes();
    } catch (e) {
        console.error('Clear predictions failed:', e);
    }
}

if (btnRefreshModels) btnRefreshModels.addEventListener('click', loadPredictModels);
if (btnPredictFrame) btnPredictFrame.addEventListener('click', () => startPredict('frame'));
if (btnPredictAll) btnPredictAll.addEventListener('click', () => startPredict('all'));
if (btnAcceptAll) btnAcceptAll.addEventListener('click', acceptAllPredictions);
if (btnClearPreds) btnClearPreds.addEventListener('click', (e) => clearPredictionsHandler(e.shiftKey));
if (btnPredictStop) btnPredictStop.addEventListener('click', () => api.fetchPredictStop());


// ========================================================
// 6. TOOLS, LABELS & CANVAS INTERACTION
// ========================================================
window.setTool = function (t) {
    state.currentTool = t;
    canvas.tr.nodes([]);
    canvas.layer.batchDraw();
    if (t === 'move') {
        dom.btnMove.classList.add('active');
        dom.btnRect.classList.remove('active');
        canvas.stage.container().style.cursor = state.spacePanning ? 'grab' : 'default';
        canvas.boxGroup.getChildren().forEach(c => {
            if (c.getAttr('kind') === 'rect') c.draggable(true);
        });
    } else {
        dom.btnMove.classList.remove('active');
        dom.btnRect.classList.add('active');
        canvas.stage.container().style.cursor = state.spacePanning ? 'grab' : 'crosshair';
        canvas.boxGroup.getChildren().forEach(c => {
            if (c.getAttr('kind') === 'rect') c.draggable(false);
        });
    }
};

window.deleteBox = deleteBox;

window.saveContextMenu = async function () {
    const oldId = ui.ctxState.targetBoxId;
    const newId = dom.ctxInputId.value.trim();
    const newLabel = dom.ctxSelectLabel.value;
    const frameKey = state.frameKeys[state.currentIndex];

    if (!newId) return alert('ID cannot be empty');
    const prevSnapshot = cloneBoxes(state.annotations);
    try {
        if (newId !== oldId) {
            if (state.annotations[newId]) return alert('ID already exists!');
            await api.postRenameBox({source: state.source, frame_key: frameKey, box_id: oldId, new_box_id: newId});
            state.annotations[newId] = state.annotations[oldId];
            delete state.annotations[oldId];
            const rect = canvas.findBoxRect(oldId);
            const lbl = canvas.findBoxLabel(oldId);
            if (rect) rect.setAttr('boxId', newId);
            if (lbl) lbl.setAttr('boxId', newId);
        }
        const targetId = newId;
        const currentData = state.annotations[targetId];
        if (currentData.detection?.label !== newLabel || newId !== oldId) {
            if (!state.annotations[targetId].detection) state.annotations[targetId].detection = {};
            state.annotations[targetId].detection.label = newLabel;
            canvas.updateBoxVisual(targetId, newLabel);
            await api.postUpdateBox({
                source: state.source,
                frame_key: frameKey,
                box_id: targetId,
                xywhn: state.annotations[targetId].xywhn,
                detection_label: newLabel
            });
        }
        pushUndoSnapshot(prevSnapshot);
        ui.updateInfoPanel(frameKey, state.annotations, {onDelete: deleteBox});
        canvas.layer.batchDraw();
        ui.closeContextMenu();
    } catch (e) {
        console.error(e);
        alert('Error saving: ' + e.message);
    }
};

window.deleteFromMenu = function () {
    if (confirm(`Delete box "${ui.ctxState.targetBoxId}"?`)) {
        deleteBox(ui.ctxState.targetBoxId);
        ui.closeContextMenu();
    }
};
window.closeContextMenu = ui.closeContextMenu;

function selectDetectionLabel(labelName, applyToSelected = false) {
    if (!labelName || !state.labelNames.includes(labelName)) return;
    dom.detectLabel.value = labelName;
    lastSelectedLabel = labelName;
    ui.renderLabelChips(state.labelNames, labelName, (chosen) => selectDetectionLabel(chosen, true));

    if (applyToSelected) {
        const selected = canvas.tr.nodes();
        if (selected.length > 0) {
            const prevSnapshot = cloneBoxes(state.annotations);
            const fk = state.frameKeys[state.currentIndex];
            selected.forEach(async (rect) => {
                const boxId = rect.getAttr('boxId');
                if (!boxId || !state.annotations[boxId]) return;
                if (!state.annotations[boxId].detection) state.annotations[boxId].detection = {};
                state.annotations[boxId].detection.label = labelName;
                canvas.updateBoxVisual(boxId, labelName);
                await api.postUpdateBox({
                    source: state.source,
                    frame_key: fk,
                    box_id: boxId,
                    xywhn: state.annotations[boxId].xywhn,
                    detection_label: labelName
                });
            });
            pushUndoSnapshot(prevSnapshot);
            ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
            canvas.layer.batchDraw();
        }
    }
}

async function promptNewLabel() {
    const newLabel = prompt('Enter new label name:');
    if (newLabel && newLabel.trim()) {
        const cleaned = newLabel.trim();
        await api.fetchLoadDetectionLabels(cleaned);
        await loadDetectionLabels();
        selectDetectionLabel(cleaned, false);
    }
}

async function loadDetectionLabels() {
    try {
        const currentSelection = dom.detectLabel.value || lastSelectedLabel;
        const data = await api.fetchLoadDetectionLabels();
        if (data.status === 'success' && data.names) {
            state.labelNames = data.names;
            dom.detectLabel.innerHTML = '';

            if (data.names.length === 0) {
                const placeholder = document.createElement('option');
                placeholder.text = '-- Create a Label --';
                placeholder.value = '';
                placeholder.disabled = true;
                placeholder.selected = true;
                dom.detectLabel.appendChild(placeholder);
            }
            data.names.forEach(name => {
                const opt = document.createElement('option');
                opt.value = name;
                opt.innerText = name;
                dom.detectLabel.appendChild(opt);
            });
            const newOpt = document.createElement('option');
            newOpt.value = '__NEW_LABEL__';
            newOpt.innerText = '< new label >';
            newOpt.style.fontStyle = 'italic';
            newOpt.style.fontWeight = 'bold';
            dom.detectLabel.appendChild(newOpt);
            dom.detectLabel.disabled = false;

            if (currentSelection && data.names.includes(currentSelection)) {
                dom.detectLabel.value = currentSelection;
                lastSelectedLabel = currentSelection;
            } else if (data.names.length > 0) {
                dom.detectLabel.value = data.names[0];
                lastSelectedLabel = data.names[0];
            }

            ui.renderLabelChips(state.labelNames, lastSelectedLabel, (chosen) => selectDetectionLabel(chosen, true));
            if (state.frameKeys.length > 0) redrawCanvasBoxes();
        }
    } catch (e) {
        console.error(e);
    }
}

async function refreshMediaSourceList(forceSelect = null) {
    try {
        const currentSelection = forceSelect || dom.select.value;
        const list = await api.fetchMediaList();
        dom.select.innerHTML = '';

        if (list.length === 0) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.innerText = '(No media in media_source)';
            dom.select.appendChild(opt);
            dom.select.disabled = true;
            state.source = null;
            state.mediaType = null;
            state.frameKeys = [];
            state.annotatedKeys = new Set();
            state.currentIndex = -1;
            state.annotations = {};
            state.predictions = [];
            updateMediaTypeBadge();
            dom.slider.disabled = true;
            dom.status.innerText = 'No media in folder';
            ui.renderTimelineTicks([], new Set(), 0);
            ui.updateInfoPanel('-', {});
            canvas.imageObj.src = '';
            canvas.konvaImage.width(0);
            canvas.konvaImage.height(0);
            canvas.boxGroup.destroyChildren();
            canvas.predictionGroup.destroyChildren();
            canvas.tr.nodes([]);
            canvas.layer.batchDraw();
            return;
        }

        list.forEach(n => {
            const opt = document.createElement('option');
            opt.value = n;
            opt.innerText = n;
            dom.select.appendChild(opt);
        });
        dom.select.disabled = false;

        if (forceSelect && list.includes(forceSelect)) {
            dom.select.value = forceSelect;
            await loadMedia(forceSelect);
        } else if (list.includes(currentSelection)) {
            dom.select.value = currentSelection;
        } else if (list.length > 0) {
            dom.select.value = list[0];
            await loadMedia(list[0]);
        }
    } catch (e) {
        console.error('Failed to refresh media list:', e);
    }
}

// ========================================================
// 6B. WORKSPACE (media_source) & UPLOAD MODALS
// ========================================================
const wsModal = document.getElementById('workspace-modal');
const wsDirInput = document.getElementById('ws-media-dir-input');
const wsRecentSelect = document.getElementById('ws-recent-select');
const wsBrowseCurrent = document.getElementById('ws-browse-current');
const wsBrowseList = document.getElementById('ws-browse-list');
const wsYoloDirText = document.getElementById('ws-yolo-dir-text');
const btnWsBrowseGo = document.getElementById('btn-ws-browse-go');
const btnWsUp = document.getElementById('btn-ws-up');
const btnWsRoots = document.getElementById('btn-ws-roots');
const btnWsApply = document.getElementById('btn-ws-apply');

let wsBrowseParent = '';

async function loadWorkspaceInfo() {
    try {
        const info = await api.fetchWorkspaceInfo();
        if (info.status !== 'success') return;
        if (dom.workspacePathText) {
            dom.workspacePathText.textContent = info.media_dir;
            dom.workspacePathText.title = `media_source: ${info.media_dir}\nYOLO_detect: ${info.yolo_dir}`;
        }
        if (dom.btnWorkspace) {
            dom.btnWorkspace.disabled = !info.can_change_dir;
            if (!info.can_change_dir) {
                dom.btnWorkspace.title = 'Changing media_source is only allowed from localhost';
            }
        }
        if (wsDirInput) wsDirInput.value = info.media_dir;
        if (wsYoloDirText) wsYoloDirText.textContent = info.yolo_dir;
        if (wsRecentSelect) {
            wsRecentSelect.innerHTML = '';
            (info.recent_media_dirs || []).forEach(p => {
                const opt = document.createElement('option');
                opt.value = p;
                opt.textContent = p;
                wsRecentSelect.appendChild(opt);
            });
            wsRecentSelect.value = info.media_dir;
        }
        return info;
    } catch (e) {
        console.error('Failed to load workspace info:', e);
    }
}

async function browseWorkspace(path = '') {
    if (!wsBrowseList) return;
    wsBrowseList.innerHTML = '<div class="waiting-text" style="padding:10px;">Loading...</div>';
    try {
        const res = await api.fetchWorkspaceBrowse(path);
        wsBrowseParent = res.parent_path || '';
        if (wsBrowseCurrent) wsBrowseCurrent.textContent = res.current_path || 'Drives & Quick Paths';
        if (res.current_path && wsDirInput) wsDirInput.value = res.current_path;
        wsBrowseList.innerHTML = '';

        if (!res.current_path) {
            (res.quick_paths || []).forEach(q => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'ws-browse-item';
                btn.innerHTML = `<span><i class="fa-solid fa-star" style="color:#f1c40f; margin-right:6px;"></i>${q.label}</span><span class="ws-browse-tag" style="background:#333;color:#aaa;">Quick</span>`;
                btn.addEventListener('click', () => browseWorkspace(q.path));
                wsBrowseList.appendChild(btn);
            });
            (res.drives || []).forEach(d => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'ws-browse-item';
                btn.innerHTML = `<span><i class="fa-solid fa-hard-drive" style="color:#3498db; margin-right:6px;"></i>${d.path}</span><span class="ws-browse-tag" style="background:#333;color:#aaa;">${d.type || 'Drive'}</span>`;
                btn.addEventListener('click', () => browseWorkspace(d.path));
                wsBrowseList.appendChild(btn);
            });
            return;
        }

        if (!res.dirs || res.dirs.length === 0) {
            wsBrowseList.innerHTML = '<div class="waiting-text" style="padding:12px;">No subdirectories</div>';
            return;
        }

        res.dirs.forEach(d => {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'ws-browse-item';
            const left = document.createElement('span');
            left.innerHTML = `<i class="fa-regular fa-folder" style="color:#e6b800; margin-right:6px;"></i>`;
            left.appendChild(document.createTextNode(d.name));
            btn.appendChild(left);
            if (d.has_images) {
                const tag = document.createElement('span');
                tag.className = 'ws-browse-tag';
                tag.textContent = 'images';
                btn.appendChild(tag);
            }
            btn.addEventListener('click', () => browseWorkspace(d.path));
            wsBrowseList.appendChild(btn);
        });
    } catch (e) {
        wsBrowseList.innerHTML = `<div class="waiting-text" style="color:#e74c3c; padding:10px;">${e.message}</div>`;
    }
}

window.closeWorkspaceModal = function () {
    if (wsModal) wsModal.style.display = 'none';
};

if (dom.btnWorkspace) {
    dom.btnWorkspace.addEventListener('click', async () => {
        if (!wsModal) return;
        const info = await loadWorkspaceInfo();
        wsModal.style.display = 'flex';
        browseWorkspace(info?.media_dir || '');
    });
}
if (btnWsBrowseGo) btnWsBrowseGo.addEventListener('click', () => browseWorkspace(wsDirInput?.value.trim() || ''));
if (btnWsUp) btnWsUp.addEventListener('click', () => browseWorkspace(wsBrowseParent));
if (btnWsRoots) btnWsRoots.addEventListener('click', () => browseWorkspace(''));
if (wsRecentSelect) {
    wsRecentSelect.addEventListener('change', () => {
        if (wsDirInput && wsRecentSelect.value) {
            wsDirInput.value = wsRecentSelect.value;
            browseWorkspace(wsRecentSelect.value);
        }
    });
}
if (btnWsApply) {
    btnWsApply.addEventListener('click', async () => {
        const target = wsDirInput?.value.trim();
        if (!target) return alert('Please enter a directory path');
        try {
            stopPlayback();
            btnWsApply.disabled = true;
            btnWsApply.textContent = 'Switching...';
            await api.fetchSetMediaDir(target, true);
            await loadWorkspaceInfo();
            await loadDetectionLabels();
            await refreshMediaSourceList();
            window.closeWorkspaceModal();
        } catch (e) {
            alert('Failed to switch media_source: ' + e.message);
        } finally {
            btnWsApply.disabled = false;
            btnWsApply.textContent = 'Use This Folder';
        }
    });
}

// --- Upload Modal Logic ---
const uploadModal = document.getElementById('upload-modal');
const uploadDropzone = document.getElementById('upload-dropzone');
const inpUploadImages = document.getElementById('inp-upload-images');
const inpUploadFolder = document.getElementById('inp-upload-folder');
const inpUploadVideo = document.getElementById('inp-upload-video');
const btnPickImages = document.getElementById('btn-pick-images');
const btnPickFolder = document.getElementById('btn-pick-folder');
const btnPickVideo = document.getElementById('btn-pick-video');
const uploadSummary = document.getElementById('upload-summary');
const uploadFolderGroup = document.getElementById('upload-folder-group');
const uploadTargetDir = document.getElementById('upload-target-dir');
const uploadExistingDirs = document.getElementById('upload-existing-dirs');
const uploadConflict = document.getElementById('upload-conflict');
const uploadProgressContainer = document.getElementById('upload-progress-container');
const uploadBar = document.getElementById('upload-bar');
const uploadStatusText = document.getElementById('upload-status-text');
const uploadPercent = document.getElementById('upload-percent');
const btnUploadStart = document.getElementById('btn-upload-start');

const IMAGE_EXTS = new Set(['.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff']);
const VIDEO_EXTS = new Set(['.mp4', '.avi', '.mkv', '.mov', '.wmv', '.m4v']);
let selectedUploadFiles = [];

function getExtLower(filename) {
    const idx = filename.lastIndexOf('.');
    return idx >= 0 ? filename.slice(idx).toLowerCase() : '';
}

function setSelectedUploadFiles(fileList) {
    const files = Array.from(fileList || []);
    selectedUploadFiles = files;

    let imgCount = 0;
    let vidCount = 0;
    let otherCount = 0;
    let inferredFolder = '';

    files.forEach(f => {
        const ext = getExtLower(f.name);
        if (IMAGE_EXTS.has(ext)) imgCount++;
        else if (VIDEO_EXTS.has(ext)) vidCount++;
        else otherCount++;

        if (!inferredFolder && f.webkitRelativePath) {
            const parts = f.webkitRelativePath.split('/');
            if (parts.length > 1 && parts[0]) inferredFolder = parts[0];
        }
    });

    if (files.length === 0) {
        if (uploadSummary) uploadSummary.textContent = 'No files selected';
        if (uploadFolderGroup) uploadFolderGroup.style.display = 'none';
        if (btnUploadStart) btnUploadStart.disabled = true;
        return;
    }

    const parts = [];
    if (imgCount > 0) parts.push(`${imgCount} image(s)`);
    if (vidCount > 0) parts.push(`${vidCount} video(s)`);
    if (otherCount > 0) parts.push(`${otherCount} unsupported`);
    if (uploadSummary) uploadSummary.textContent = `Selected: ${parts.join(', ')}`;

    if (uploadFolderGroup) {
        uploadFolderGroup.style.display = imgCount > 0 ? 'block' : 'none';
    }
    if (imgCount > 0 && uploadTargetDir) {
        if (inferredFolder) {
            uploadTargetDir.value = inferredFolder;
        } else if (!uploadTargetDir.value.trim()) {
            uploadTargetDir.value = (state.mediaType === 'dir' && state.source) ? state.source : 'images_01';
        }
    }
    if (btnUploadStart) {
        btnUploadStart.disabled = (imgCount + vidCount) === 0;
    }
}

window.closeUploadModal = function () {
    if (uploadModal) uploadModal.style.display = 'none';
};

if (dom.btnUpload) {
    dom.btnUpload.addEventListener('click', () => {
        if (!uploadModal) return;
        setSelectedUploadFiles([]);
        if (uploadProgressContainer) uploadProgressContainer.style.display = 'none';
        if (uploadExistingDirs) {
            uploadExistingDirs.innerHTML = '';
            Array.from(dom.select.options).forEach(opt => {
                if (opt.value && !VIDEO_EXTS.has(getExtLower(opt.value))) {
                    const o = document.createElement('option');
                    o.value = opt.value;
                    uploadExistingDirs.appendChild(o);
                }
            });
        }
        uploadModal.style.display = 'flex';
    });
}

if (btnPickImages) btnPickImages.addEventListener('click', () => inpUploadImages?.click());
if (btnPickFolder) btnPickFolder.addEventListener('click', () => inpUploadFolder?.click());
if (btnPickVideo) btnPickVideo.addEventListener('click', () => inpUploadVideo?.click());

if (inpUploadImages) inpUploadImages.addEventListener('change', (e) => setSelectedUploadFiles(e.target.files));
if (inpUploadFolder) inpUploadFolder.addEventListener('change', (e) => setSelectedUploadFiles(e.target.files));
if (inpUploadVideo) inpUploadVideo.addEventListener('change', (e) => setSelectedUploadFiles(e.target.files));

if (uploadDropzone) {
    uploadDropzone.addEventListener('dragover', (e) => {
        e.preventDefault();
        uploadDropzone.classList.add('dragover');
    });
    uploadDropzone.addEventListener('dragleave', () => uploadDropzone.classList.remove('dragover'));
    uploadDropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        uploadDropzone.classList.remove('dragover');
        if (e.dataTransfer?.files?.length) {
            setSelectedUploadFiles(e.dataTransfer.files);
        }
    });
}

if (btnUploadStart) {
    btnUploadStart.addEventListener('click', async () => {
        if (selectedUploadFiles.length === 0) return;
        const hasImages = selectedUploadFiles.some(f => IMAGE_EXTS.has(getExtLower(f.name)));
        const targetDir = uploadTargetDir?.value.trim() || '';
        if (hasImages && !targetDir) {
            alert('Please enter a Target Image Directory Name for image uploads.');
            return;
        }

        const formData = new FormData();
        selectedUploadFiles.forEach(f => formData.append('files', f, f.name));
        formData.append('mode', 'auto');
        formData.append('target_dir', targetDir);
        formData.append('conflict', uploadConflict?.value || 'rename');

        if (uploadProgressContainer) uploadProgressContainer.style.display = 'block';
        if (uploadBar) uploadBar.style.width = '0%';
        if (uploadPercent) uploadPercent.textContent = '0%';
        if (uploadStatusText) uploadStatusText.textContent = 'Uploading...';
        btnUploadStart.disabled = true;

        try {
            const res = await api.uploadMediaFiles(formData, (pct) => {
                if (uploadBar) uploadBar.style.width = `${pct}%`;
                if (uploadPercent) uploadPercent.textContent = `${pct}%`;
            });
            if (uploadStatusText) {
                uploadStatusText.textContent = `Uploaded ${res.saved?.length || 0} file(s)`;
            }
            if (res.errors?.length) {
                alert(`Uploaded ${res.saved?.length || 0} file(s), with warnings:\n${res.errors.slice(0, 5).join('\n')}`);
            }
            window.closeUploadModal();
            await refreshMediaSourceList(res.suggested_source || null);
        } catch (e) {
            alert('Upload failed: ' + e.message);
        } finally {
            btnUploadStart.disabled = false;
        }
    });
}

async function init() {
    if (dom.btnAutoFit) {
        dom.btnAutoFit.classList.toggle('active', state.autoFit);
    }
    updateHistoryButtons();
    updatePredictButtons();
    await loadWorkspaceInfo();
    await loadDetectionLabels();
    await loadPredictModels();
    await refreshMediaSourceList();
}

// Event Bindings
dom.select.addEventListener('change', (e) => {
    if (e.target.value) loadMedia(e.target.value);
    e.target.blur();
});
dom.select.addEventListener('mousedown', () => refreshMediaSourceList());

dom.slider.addEventListener('input', (e) => {
    stopPlayback();
    goToFrame(parseInt(e.target.value, 10));
});

dom.detectLabel.addEventListener('change', async function () {
    if (this.value === '__NEW_LABEL__') {
        await promptNewLabel();
    } else {
        selectDetectionLabel(this.value, false);
    }
});
dom.detectLabel.addEventListener('mousedown', loadDetectionLabels);
if (dom.btnAddLabel) dom.btnAddLabel.addEventListener('click', promptNewLabel);

if (dom.btnFit) dom.btnFit.addEventListener('click', () => canvas.fitImageToStage());
if (dom.btnAutoFit) {
    dom.btnAutoFit.addEventListener('click', () => {
        state.autoFit = !state.autoFit;
        dom.btnAutoFit.classList.toggle('active', state.autoFit);
        if (state.autoFit) canvas.fitImageToStage();
    });
}
if (dom.btnCopyPrev) dom.btnCopyPrev.addEventListener('click', copyFromPreviousFrame);
if (dom.btnUndo) dom.btnUndo.addEventListener('click', undo);
if (dom.btnRedo) dom.btnRedo.addEventListener('click', redo);

if (dom.btnFirst) dom.btnFirst.addEventListener('click', () => {
    stopPlayback();
    goToFrame(0);
});
if (dom.btnPrev) dom.btnPrev.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.targetIndex - 1);
});
if (dom.btnNext) dom.btnNext.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.targetIndex + 1);
});
if (dom.btnLast) dom.btnLast.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.frameKeys.length - 1);
});
if (dom.btnPlay) dom.btnPlay.addEventListener('click', togglePlayback);
if (dom.playSpeed) dom.playSpeed.addEventListener('change', () => {
    if (state.isPlaying) {
        stopPlayback();
        togglePlayback();
    }
});
if (dom.btnPrevUnlabeled) dom.btnPrevUnlabeled.addEventListener('click', () => {
    stopPlayback();
    jumpToUnlabeled(-1);
});
if (dom.btnNextUnlabeled) dom.btnNextUnlabeled.addEventListener('click', () => {
    stopPlayback();
    jumpToUnlabeled(1);
});
if (dom.btnToggleGrid) dom.btnToggleGrid.addEventListener('click', openFrameGridModal);

canvas.stage.on('click tap', (e) => {
    if (e.target === canvas.stage || e.target === canvas.konvaImage) {
        canvas.tr.nodes([]);
        canvas.layer.batchDraw();
    }
});

canvas.stage.on('contextmenu', (e) => {
    e.evt.preventDefault();
    if (e.target === canvas.stage || e.target === canvas.konvaImage) {
        ui.closeContextMenu();
        return;
    }
    const boxId = e.target.getAttr('boxId');
    if (boxId && state.annotations[boxId]) {
        const rect = canvas.findBoxRect(boxId);
        if (rect) {
            canvas.tr.nodes([rect]);
            canvas.layer.batchDraw();
        }
        ui.openContextMenu(e.evt.clientX, e.evt.clientY, boxId);
    }
});

window.addEventListener('click', (e) => {
    if (ui.ctxState.active && !dom.ctxMenu.contains(e.target)) ui.closeContextMenu();
});

// Panning & Drawing Handlers
canvas.stage.on('mousedown', (e) => {
    if (e.evt.button === 1 || (e.evt.button === 0 && state.spacePanning)) {
        state.isPanning = true;
        state.lastPointerPosition = canvas.stage.getPointerPosition();
        canvas.stage.container().style.cursor = 'grabbing';
        e.evt.preventDefault();
        return;
    }
    if (e.evt.button === 2) return;
    if (state.currentTool === 'rect') {
        if (!canvas.imageObj.width) return;
        canvas.tr.nodes([]);
        state.isDrawing = true;
        const pos = canvas.clampPointToImage(canvas.getRelativePointerPosition());
        state.startPos = {x: pos.x, y: pos.y};
        state.newRect = new Konva.Rect({
            x: pos.x, y: pos.y, width: 0, height: 0,
            stroke: CONFIG.newBoxColor,
            strokeWidth: CONFIG.strokeWidth / (canvas.stage.scaleX() || 1),
            name: 'temp'
        });
        canvas.boxGroup.add(state.newRect);
    }
});

canvas.stage.on('mousemove', () => {
    if (state.isPanning) {
        const current = canvas.stage.getPointerPosition();
        const dx = current.x - state.lastPointerPosition.x;
        const dy = current.y - state.lastPointerPosition.y;
        canvas.stage.move({x: dx, y: dy});
        state.lastPointerPosition = current;
        return;
    }
    if (state.currentTool === 'rect' && state.isDrawing && state.newRect) {
        const pos = canvas.clampPointToImage(canvas.getRelativePointerPosition());
        state.newRect.width(pos.x - state.startPos.x);
        state.newRect.height(pos.y - state.startPos.y);
        canvas.layer.batchDraw();
    }
});

function finishDrawing() {
    if (state.isPanning) {
        state.isPanning = false;
        canvas.stage.container().style.cursor = state.spacePanning
            ? 'grab'
            : (state.currentTool === 'rect' ? 'crosshair' : 'default');
    }
    if (state.currentTool === 'rect' && state.isDrawing) {
        state.isDrawing = false;
        if (state.newRect) {
            const w = state.newRect.width();
            const h = state.newRect.height();
            if (Math.abs(w) < 5 || Math.abs(h) < 5) {
                state.newRect.destroy();
            } else {
                const prevSnapshot = cloneBoxes(state.annotations);
                const rect = state.newRect;
                if (w < 0) {
                    rect.x(rect.x() + w);
                    rect.width(Math.abs(w));
                }
                if (h < 0) {
                    rect.y(rect.y() + h);
                    rect.height(Math.abs(h));
                }
                canvas.clampRectToImage(rect);

                const newId = nextBoxId();
                const lbl = getActiveLabel();
                const color = getColorForLabel(lbl, state.labelNames);

                rect.setAttr('kind', 'rect');
                rect.setAttr('boxId', newId);
                rect.name('');
                rect.stroke(color);

                const labelNode = canvas.createBoxLabelNode(newId, lbl, color);
                canvas.boxGroup.add(labelNode);

                state.annotations[newId] = {detection: {label: lbl}};
                canvas.updateLabelPosition(rect);
                attachBoxEvents(rect);
                updateLocalBoxState(rect);
                pushUndoSnapshot(prevSnapshot);
                saveAnnotation(rect);
            }
            state.newRect = null;
            canvas.layer.batchDraw();
        }
    }
}

canvas.stage.on('mouseup', finishDrawing);
window.addEventListener('mouseup', finishDrawing);

canvas.stage.on('wheel', (e) => {
    e.evt.preventDefault();
    const oldScale = canvas.stage.scaleX();
    const pointer = canvas.stage.getPointerPosition();
    const mousePointTo = {
        x: (pointer.x - canvas.stage.x()) / oldScale,
        y: (pointer.y - canvas.stage.y()) / oldScale
    };
    const direction = e.evt.deltaY > 0 ? -1 : 1;
    const newScale = Math.max(
        CONFIG.minZoom,
        Math.min(CONFIG.maxZoom, direction > 0 ? oldScale * CONFIG.zoomSpeed : oldScale / CONFIG.zoomSpeed)
    );
    canvas.stage.scale({x: newScale, y: newScale});
    canvas.stage.position({
        x: pointer.x - mousePointTo.x * newScale,
        y: pointer.y - mousePointTo.y * newScale
    });
    canvas.refreshZoomDependentStyles();
    canvas.layer.batchDraw();
});

window.addEventListener('resize', () => {
    canvas.stage.width(window.innerWidth);
    canvas.stage.height(window.innerHeight);
    if (state.autoFit) canvas.fitImageToStage();
    else canvas.layer.batchDraw();
});

document.addEventListener('keydown', (e) => {
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || e.target.tagName === 'SELECT') return;

    if (e.code === 'Space' && !state.spacePanning) {
        e.preventDefault();
        state.spacePanning = true;
        canvas.stage.container().style.cursor = 'grab';
        return;
    }

    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
        return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
        e.preventDefault();
        redo();
        return;
    }

    const lower = e.key.toLowerCase();
    if (lower === 'm') window.setTool('move');
    else if (lower === 'r') window.setTool('rect');
    else if (lower === 'f') canvas.fitImageToStage();
    else if (lower === 'c' && !e.ctrlKey && !e.metaKey) copyFromPreviousFrame();
    else if (lower === 'p') togglePlayback();
    else if (lower === 'q') startPredict('frame');
    else if (lower === 'g') openFrameGridModal();
    else if (e.key === 'Escape') {
        if (state.isDrawing && state.newRect) {
            state.newRect.destroy();
            state.newRect = null;
            state.isDrawing = false;
            canvas.layer.batchDraw();
        }
        canvas.tr.nodes([]);
        ui.closeContextMenu();
        closeFrameGridModal();
        window.closeWorkspaceModal();
        window.closeUploadModal();
        closeAugModal();
        canvas.layer.batchDraw();
    } else if (e.key === 'Delete' || e.key === 'Backspace') {
        const sel = canvas.tr.nodes();
        if (sel.length > 0) {
            sel.forEach(n => deleteBox(n.getAttr('boxId')));
            canvas.tr.nodes([]);
        }
    } else if (/^[1-9]$/.test(e.key)) {
        const idx = parseInt(e.key, 10) - 1;
        if (idx < state.labelNames.length) {
            selectDetectionLabel(state.labelNames[idx], true);
        }
    } else if (!dom.slider.disabled) {
        if (e.key === 'ArrowRight' || lower === 'd') {
            e.preventDefault();
            stopPlayback();
            if (e.shiftKey) jumpToUnlabeled(1);
            else goToFrame(state.targetIndex + 1);
        } else if (e.key === 'ArrowLeft' || lower === 'a') {
            e.preventDefault();
            stopPlayback();
            if (e.shiftKey) jumpToUnlabeled(-1);
            else goToFrame(state.targetIndex - 1);
        }
    }
});

document.addEventListener('keyup', (e) => {
    if (e.code === 'Space') {
        state.spacePanning = false;
        if (!state.isPanning) {
            canvas.stage.container().style.cursor = state.currentTool === 'rect' ? 'crosshair' : 'default';
        }
    }
});

init();
