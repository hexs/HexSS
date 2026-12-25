import {CONFIG, getColorForLabel, getColorForModel, formatModelShortName} from './config.js';
import {state, dom, isFetching, setFetching, newAbortController, abortPendingFetch} from './state.js';
import * as api from './api.js';
import * as canvas from './canvas.js';
import * as ui from './ui.js';

let lastSelectedLabel = '';
let boxSeq = 0;
let mediaLoadEpoch = 0;
let isMediaLoading = false;

function escapeHtml(text) {
    return String(text ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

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

function updateJumpButtonsState() {
    const hasFrames = state.frameKeys.length > 0;
    const hasLabeled = hasFrames && state.annotatedKeys.size > 0;
    const hasUnlabeled = hasFrames && state.annotatedKeys.size < state.frameKeys.length;
    if (dom.btnPrevLabeled) dom.btnPrevLabeled.disabled = !hasLabeled;
    if (dom.btnNextLabeled) dom.btnNextLabeled.disabled = !hasLabeled;
    if (dom.btnPrevUnlabeled) dom.btnPrevUnlabeled.disabled = !hasUnlabeled;
    if (dom.btnNextUnlabeled) dom.btnNextUnlabeled.disabled = !hasUnlabeled;
}

function syncAnnotatedKeyStatus(frameKey) {
    if (!frameKey) return;
    if (Object.keys(state.annotations || {}).length > 0) {
        state.annotatedKeys.add(frameKey);
    } else {
        state.annotatedKeys.delete(frameKey);
    }
    ui.renderTimelineTicks(state.frameKeys, state.annotatedKeys, state.currentIndex);
    updateJumpButtonsState();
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
    if (!isMediaLoading &&
        state.frameKeys.length > 0 &&
        state.targetIndex !== state.currentIndex &&
        !isFetching) {
        try {
            setFetching(true);
            await updateFrame(state.targetIndex, false);
        } catch (err) {
            console.error('Sync Loop Error:', err);
        } finally {
            if (!isMediaLoading) setFetching(false);
        }
    }
}, 80);

async function updateFrame(index, isNewMedia = false) {
    if (state.frameKeys.length === 0) return;
    const reqEpoch = mediaLoadEpoch;
    const signal = newAbortController().signal;
    const attemptIndex = Math.max(0, Math.min(parseInt(index, 10) || 0, state.frameKeys.length - 1));
    const frameKey = state.frameKeys[attemptIndex];

    dom.status.innerText = formatFrameStatus(attemptIndex, frameKey);
    if (parseInt(dom.slider.value, 10) !== attemptIndex) dom.slider.value = attemptIndex;

    try {
        const activeModel = getSelectedPredictModel();
        const data = await api.fetchUpdateFrame(frameKey, state.source, signal, activeModel);
        if (reqEpoch !== mediaLoadEpoch) return;

        state.currentIndex = attemptIndex;
        state.undoStack = [];
        state.redoStack = [];
        updateHistoryButtons();

        if (data && data.status === 'success') {
            state.annotations = data.annotation.boxes || {};
            ingestDetectionsPayload(data.annotation.detections);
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
                if (reqEpoch !== mediaLoadEpoch) {
                    resolve();
                    return;
                }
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
            state.currentIndex = attemptIndex;
        }
    }
}

function redrawCanvasBoxes() {
    const activeModel = getSelectedPredictModel();
    canvas.drawAnnotations(state.annotations);
    canvas.drawPredictions(state.predictionsByModel, activeModel, convertPredictionToBox, {
        showOtherModels: state.showOtherModels,
        confThreshold: getPredictConfThreshold()
    });
    canvas.boxGroup.getChildren().forEach(child => {
        if (child.getAttr('kind') === 'rect') attachBoxEvents(child);
    });
    updatePredictButtons();
    renderPredictModelLegend();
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

async function convertPredictionToBox(predData, predIdx = null, predModel = null) {
    const reqSource = state.source;
    const reqIndex = state.currentIndex;
    const prevSnapshot = cloneBoxes(state.annotations);
    const newId = nextBoxId();
    const label = predData.label || getActiveLabel();
    const fk = state.frameKeys[reqIndex];
    const sourceModel = predModel || predData.model || getSelectedPredictModel();
    state.annotations[newId] = {xywhn: predData.xywhn, detection: {label}};
    try {
        await api.postUpdateBox({
            source: reqSource,
            frame_key: fk,
            box_id: newId,
            xywhn: predData.xywhn,
            detection_label: label
        });
        await ensureLabelRegistered(label);
        if (predIdx !== null && predIdx >= 0) {
            const dismissRes = await api.fetchPredictDismiss({
                source: reqSource,
                frame_key: fk,
                model: sourceModel,
                index: predIdx
            });
            if (state.source !== reqSource || state.currentIndex !== reqIndex) return;
            if (dismissRes?.detections) {
                ingestDetectionsPayload(dismissRes.detections);
            } else if (state.predictionsByModel[sourceModel]?.boxes) {
                state.predictionsByModel[sourceModel].boxes =
                    state.predictionsByModel[sourceModel].boxes.filter((_, i) => i !== predIdx);
                syncActiveModelPredictions();
            }
        }
        if (state.source !== reqSource || state.currentIndex !== reqIndex) return;
        pushUndoSnapshot(prevSnapshot);
        syncAnnotatedKeyStatus(fk);
        ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
        redrawCanvasBoxes();
    } catch (e) {
        console.error(e);
        if (state.source === reqSource && state.currentIndex === reqIndex) {
            delete state.annotations[newId];
        }
    }
}

async function loadMedia(src) {
    mediaLoadEpoch += 1;
    const reqEpoch = mediaLoadEpoch;
    isMediaLoading = true;
    stopPlayback();
    dom.slider.disabled = true;
    abortPendingFetch();
    setFetching(true);
    try {
        const d = await api.fetchSetMedia(src);
        if (reqEpoch !== mediaLoadEpoch) return;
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
            updateJumpButtonsState();
            ui.updateInfoPanel('-', {});
            canvas.boxGroup.destroyChildren();
            canvas.predictionGroup.destroyChildren();
            canvas.layer.batchDraw();
            return;
        }

        dom.slider.min = 0;
        dom.slider.max = state.frameKeys.length - 1;
        dom.slider.value = 0;
        dom.slider.disabled = false;
        ui.renderTimelineTicks(state.frameKeys, state.annotatedKeys, 0);
        updateJumpButtonsState();
        canvas.stage.scale({x: 1, y: 1});
        canvas.stage.position({x: 0, y: 0});
        isMediaLoading = false;
        setFetching(false);
        await updateFrame(0, true);
    } catch (e) {
        console.error(e);
        alert(`Failed to load media "${src}": ${e.message}`);
    } finally {
        if (reqEpoch === mediaLoadEpoch) {
            isMediaLoading = false;
            setFetching(false);
        }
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

async function copyFromPreviousFrame(useStep = false) {
    const reqSource = state.source;
    const reqIndex = state.currentIndex;
    const offset = useStep ? getFrameStep() : 1;
    const srcIdx = reqIndex - offset;
    if (srcIdx < 0 || state.frameKeys.length === 0) return;
    const prevKey = state.frameKeys[srcIdx];
    try {
        const res = await api.fetchUpdateFrame(prevKey, reqSource);
        if (state.source !== reqSource || state.currentIndex !== reqIndex) return;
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
const STEP_OPTIONS = [1, 2, 3, 5, 10, 20];

function getFrameStep() {
    const val = parseInt(dom.frameStep?.value || '1', 10);
    return Number.isFinite(val) && val >= 1 ? val : 1;
}

function syncFrameStepUI() {
    if (!dom.frameStep) return;
    const step = getFrameStep();
    dom.frameStep.classList.toggle('step-active', step > 1);
    if (dom.btnPrev) {
        dom.btnPrev.title = step > 1
            ? `Previous ${step} Frames (Left / A)`
            : 'Previous Frame (Left / A)';
    }
    if (dom.btnNext) {
        dom.btnNext.title = step > 1
            ? `Next ${step} Frames (Right / D)`
            : 'Next Frame (Right / D)';
    }
}

function cycleFrameStep(delta) {
    if (!dom.frameStep) return;
    const cur = getFrameStep();
    let idx = STEP_OPTIONS.indexOf(cur);
    if (idx < 0) idx = 0;
    const nextIdx = Math.max(0, Math.min(STEP_OPTIONS.length - 1, idx + delta));
    dom.frameStep.value = String(STEP_OPTIONS[nextIdx]);
    syncFrameStepUI();
    saveLayoutPrefs();
}

function goToFrame(index) {
    if (state.frameKeys.length === 0) return;
    const clamped = Math.max(0, Math.min(index, state.frameKeys.length - 1));
    state.targetIndex = clamped;
    dom.slider.value = clamped;
    dom.status.innerText = `Seeking... ${clamped + 1} / ${state.frameKeys.length}`;
}

function jumpToLabeled(direction) {
    const total = state.frameKeys.length;
    if (total === 0 || state.annotatedKeys.size === 0) return;
    const step = direction >= 0 ? 1 : -1;
    let i = state.targetIndex + step;
    while (i >= 0 && i < total) {
        if (state.annotatedKeys.has(state.frameKeys[i])) {
            goToFrame(i);
            return;
        }
        i += step;
    }
    // Wrap around to opposite end if boundary reached
    i = step > 0 ? 0 : total - 1;
    while (i !== state.targetIndex && i >= 0 && i < total) {
        if (state.annotatedKeys.has(state.frameKeys[i])) {
            goToFrame(i);
            return;
        }
        i += step;
    }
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
        goToFrame(state.currentIndex + getFrameStep());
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
const exportPathHint = document.getElementById('export-path-hint');

const btnAugSettings = document.getElementById('btn-aug-settings');
const augSummaryText = document.getElementById('aug-summary-text');
const augModal = document.getElementById('aug-modal');
const preControlsCol = document.getElementById('pre-controls-col');
const preCardsWrap = document.getElementById('pre-cards-wrap');
const augControlsCol = document.getElementById('aug-controls-col');
const btnExpTabPre = document.getElementById('btn-exp-tab-pre');
const btnExpTabAug = document.getElementById('btn-exp-tab-aug');

const inpPreEnabled = document.getElementById('pre-enabled');
const inpPreScEnabled = document.getElementById('pre-sc-enabled');
const inpPreScXMin = document.getElementById('pre-sc-xmin');
const inpPreScXMax = document.getElementById('pre-sc-xmax');
const inpPreScYMin = document.getElementById('pre-sc-ymin');
const inpPreScYMax = document.getElementById('pre-sc-ymax');
const valPreSc = document.getElementById('val-pre-sc');

const preTileCard = document.getElementById('pre-tile-card');
const inpPreTileEnabled = document.getElementById('pre-tile-enabled');
const inpPreTileRows = document.getElementById('pre-tile-rows');
const inpPreTileCols = document.getElementById('pre-tile-cols');
const inpPreTileOverlap = document.getElementById('pre-tile-overlap');
const inpPreTileEmpty = document.getElementById('pre-tile-empty');

const inpPreIsoEnabled = document.getElementById('pre-iso-enabled');
const inpPreIsoPad = document.getElementById('pre-iso-pad');
const inpPreIsoSquare = document.getElementById('pre-iso-square');
const preIsoNotice = document.getElementById('pre-iso-notice');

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

const btnPreGridPreview = document.getElementById('btn-pre-grid-preview');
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
        preprocessing: {
            enabled: false,
            static_crop: {
                enabled: false,
                horizontal_range: [0, 100],
                vertical_range: [0, 100],
            },
            tile: {
                enabled: false,
                rows: 2,
                cols: 2,
                overlap_percent: 15,
                keep_empty_ratio: 0,
            },
            isolate_objects: {
                enabled: false,
                padding_percent: 10,
                square_crop: false,
            }
        },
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
            preprocessing: {
                ...fallback.preprocessing,
                ...(parsed.preprocessing || {}),
                static_crop: {...fallback.preprocessing.static_crop, ...(parsed.preprocessing?.static_crop || {})},
                tile: {...fallback.preprocessing.tile, ...(parsed.preprocessing?.tile || {})},
                isolate_objects: {...fallback.preprocessing.isolate_objects, ...(parsed.preprocessing?.isolate_objects || {})},
            },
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

function summarizePreprocessShort(pre) {
    if (!pre || !pre.enabled) return '';
    const tags = [];
    const sc = pre.static_crop;
    if (sc?.enabled) {
        const hr = sc.horizontal_range || [0, 100];
        const vr = sc.vertical_range || [0, 100];
        if (!(hr[0] <= 0 && hr[1] >= 100 && vr[0] <= 0 && vr[1] >= 100)) {
            tags.push('Crop');
        }
    }
    if (pre.isolate_objects?.enabled) {
        tags.push('Isolate(Cls)');
    } else if (pre.tile?.enabled && ((pre.tile.rows || 1) > 1 || (pre.tile.cols || 1) > 1)) {
        tags.push(`Tile ${pre.tile.rows}x${pre.tile.cols}`);
    }
    return tags.join('+');
}

function getActiveExportTask() {
    const pre = exportSettings?.preprocessing;
    return (pre?.enabled && pre?.isolate_objects?.enabled) ? 'classify' : 'detect';
}

function stripTaskPrefix(folderName) {
    return String(folderName || '').trim().replace(/\\/g, '/').replace(/^(detect|classify)\//, '');
}

function updateExportPathHint() {
    if (!exportPathHint) return;
    const task = getActiveExportTask();
    const leaf = stripTaskPrefix(folderNameInput?.value) || 'export_result';
    exportPathHint.textContent = `→ yolo/${task}/${leaf}/datasets`;
    exportPathHint.style.color = task === 'classify' ? '#c99cff' : '#8f9aa3';
}

function updateAugTriggerBadge() {
    if (!btnAugSettings || !augSummaryText) return;
    const pre = exportSettings.preprocessing;
    const aug = exportSettings.augmentation;
    const preLabel = summarizePreprocessShort(pre);
    const activeCount = countActiveAugTransforms(aug);
    const augOn = Boolean(aug?.enabled && activeCount > 0 && aug.outputs_per_example > 0);

    btnAugSettings.classList.toggle('pre-on', Boolean(preLabel));
    btnAugSettings.classList.toggle('aug-on', augOn);

    const prePart = preLabel ? `Pre: ${preLabel}` : 'Pre: OFF';
    const augPart = augOn ? `Aug: +${aug.outputs_per_example}x` : `Val ${Math.round(exportSettings.validRatio * 100)}%`;
    augSummaryText.textContent = `${prePart} | ${augPart}`;
    updateExportPathHint();
}

if (folderNameInput) {
    folderNameInput.addEventListener('input', updateExportPathHint);
}

function clampRangePair(aRaw, bRaw) {
    let a = Math.max(0, Math.min(100, parseFloat(aRaw) || 0));
    let b = Math.max(0, Math.min(100, parseFloat(bRaw) || 100));
    let lo = Math.min(a, b);
    let hi = Math.max(a, b);
    if (hi - lo < 5) {
        if (lo + 5 <= 100) hi = lo + 5;
        else {
            hi = 100;
            lo = 95;
        }
    }
    return [Math.round(lo), Math.round(hi)];
}

function readAugFormState() {
    const validPct = Math.max(0, Math.min(80, parseFloat(inpAugValidPct?.value || '20') || 0));
    const hr = clampRangePair(inpPreScXMin?.value ?? 0, inpPreScXMax?.value ?? 100);
    const vr = clampRangePair(inpPreScYMin?.value ?? 0, inpPreScYMax?.value ?? 100);
    const isoOn = Boolean(inpPreIsoEnabled?.checked);
    return {
        validRatio: validPct / 100.0,
        preprocessing: {
            enabled: Boolean(inpPreEnabled?.checked),
            static_crop: {
                enabled: Boolean(inpPreScEnabled?.checked),
                horizontal_range: hr,
                vertical_range: vr,
            },
            tile: {
                enabled: isoOn ? false : Boolean(inpPreTileEnabled?.checked),
                rows: Math.max(1, Math.min(8, parseInt(inpPreTileRows?.value || '2', 10) || 2)),
                cols: Math.max(1, Math.min(8, parseInt(inpPreTileCols?.value || '2', 10) || 2)),
                overlap_percent: Math.max(0, Math.min(50, parseFloat(inpPreTileOverlap?.value || '15') || 0)),
                keep_empty_ratio: Math.max(0, Math.min(100, parseFloat(inpPreTileEmpty?.value || '0') || 0)) / 100.0,
            },
            isolate_objects: {
                enabled: isoOn,
                padding_percent: Math.max(0, Math.min(100, parseFloat(inpPreIsoPad?.value || '10') || 0)),
                square_crop: Boolean(inpPreIsoSquare?.checked),
            },
        },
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
    const pre = s.preprocessing || getDefaultExportSettings().preprocessing;
    const aug = s.augmentation || getDefaultExportSettings().augmentation;

    if (inpPreEnabled) inpPreEnabled.checked = Boolean(pre.enabled);
    if (inpPreScEnabled) inpPreScEnabled.checked = Boolean(pre.static_crop?.enabled);
    const hr = pre.static_crop?.horizontal_range || [0, 100];
    const vr = pre.static_crop?.vertical_range || [0, 100];
    if (inpPreScXMin) inpPreScXMin.value = hr[0] ?? 0;
    if (inpPreScXMax) inpPreScXMax.value = hr[1] ?? 100;
    if (inpPreScYMin) inpPreScYMin.value = vr[0] ?? 0;
    if (inpPreScYMax) inpPreScYMax.value = vr[1] ?? 100;

    if (inpPreTileEnabled) inpPreTileEnabled.checked = Boolean(pre.tile?.enabled);
    if (inpPreTileRows) inpPreTileRows.value = pre.tile?.rows ?? 2;
    if (inpPreTileCols) inpPreTileCols.value = pre.tile?.cols ?? 2;
    if (inpPreTileOverlap) inpPreTileOverlap.value = pre.tile?.overlap_percent ?? 15;
    if (inpPreTileEmpty) inpPreTileEmpty.value = Math.round((pre.tile?.keep_empty_ratio ?? 0) * 100);

    if (inpPreIsoEnabled) inpPreIsoEnabled.checked = Boolean(pre.isolate_objects?.enabled);
    if (inpPreIsoPad) inpPreIsoPad.value = pre.isolate_objects?.padding_percent ?? 10;
    if (inpPreIsoSquare) inpPreIsoSquare.checked = Boolean(pre.isolate_objects?.square_crop);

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

function switchExportModalTab(tab) {
    const isPre = tab === 'pre';
    if (btnExpTabPre) btnExpTabPre.classList.toggle('active-tab', isPre);
    if (btnExpTabAug) btnExpTabAug.classList.toggle('active-tab', !isPre);
    if (preControlsCol) preControlsCol.style.display = isPre ? 'flex' : 'none';
    if (augControlsCol) augControlsCol.style.display = isPre ? 'none' : 'flex';
}

function refreshAugFormLabels() {
    if (valPreSc && inpPreScXMin && inpPreScXMax && inpPreScYMin && inpPreScYMax) {
        valPreSc.textContent = `H: ${inpPreScXMin.value}–${inpPreScXMax.value}% | V: ${inpPreScYMin.value}–${inpPreScYMax.value}%`;
    }
    const isoOn = Boolean(inpPreIsoEnabled?.checked);
    if (isoOn && inpPreTileEnabled?.checked) {
        inpPreTileEnabled.checked = false;
    }
    if (preTileCard) {
        preTileCard.classList.toggle('disabled-look', isoOn);
        preTileCard.style.opacity = isoOn ? '0.45' : '';
    }
    if (inpPreTileEnabled) inpPreTileEnabled.disabled = isoOn;
    if (preIsoNotice) preIsoNotice.style.display = isoOn ? 'block' : 'none';
    if (btnPreGridPreview) btnPreGridPreview.style.display = isoOn ? 'none' : 'inline-flex';
    if (preCardsWrap && inpPreEnabled) {
        preCardsWrap.classList.toggle('disabled-look', !inpPreEnabled.checked);
    }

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

if (btnExpTabPre) btnExpTabPre.addEventListener('click', () => switchExportModalTab('pre'));
if (btnExpTabAug) btnExpTabAug.addEventListener('click', () => switchExportModalTab('aug'));

[
    inpPreEnabled, inpPreScEnabled, inpPreScXMin, inpPreScXMax, inpPreScYMin, inpPreScYMax,
    inpPreTileEnabled, inpPreTileRows, inpPreTileCols, inpPreTileOverlap, inpPreTileEmpty,
    inpPreIsoEnabled, inpPreIsoPad, inpPreIsoSquare,
    inpAugEnabled, inpRotationDeg, inpShearH, inpShearV,
    inpSatPct, inpExpPct, inpBriPct, inpBrighten, inpDarken, inpHueDeg
].forEach(el => {
    if (el) el.addEventListener('input', refreshAugFormLabels);
    if (el) el.addEventListener('change', refreshAugFormLabels);
});

// Auto-enable Preprocessing master toggle when user turns on or edits any preprocessing card
[
    inpPreScEnabled, inpPreTileEnabled, inpPreIsoEnabled
].forEach(el => {
    if (!el) return;
    el.addEventListener('change', () => {
        if (el.checked && inpPreEnabled && !inpPreEnabled.checked) {
            inpPreEnabled.checked = true;
        }
        refreshAugFormLabels();
    });
});

document.querySelectorAll('.preset-chip[data-sc-preset]').forEach(chip => {
    chip.addEventListener('click', () => {
        const parts = (chip.getAttribute('data-sc-preset') || '0,100,0,100').split(',').map(Number);
        if (parts.length === 4) {
            if (inpPreScXMin) inpPreScXMin.value = parts[0];
            if (inpPreScXMax) inpPreScXMax.value = parts[1];
            if (inpPreScYMin) inpPreScYMin.value = parts[2];
            if (inpPreScYMax) inpPreScYMax.value = parts[3];
            const isFull = parts[0] === 0 && parts[1] === 100 && parts[2] === 0 && parts[3] === 100;
            if (inpPreScEnabled) inpPreScEnabled.checked = !isFull;
            if (!isFull && inpPreEnabled) inpPreEnabled.checked = true;
            refreshAugFormLabels();
        }
    });
});

document.querySelectorAll('.preset-chip[data-tile-preset]').forEach(chip => {
    chip.addEventListener('click', () => {
        const parts = (chip.getAttribute('data-tile-preset') || '2,2').split(',').map(Number);
        if (parts.length === 2 && !inpPreIsoEnabled?.checked) {
            if (inpPreTileRows) inpPreTileRows.value = parts[0];
            if (inpPreTileCols) inpPreTileCols.value = parts[1];
            if (inpPreTileEnabled) inpPreTileEnabled.checked = true;
            if (inpPreEnabled) inpPreEnabled.checked = true;
            refreshAugFormLabels();
        }
    });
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

async function requestPipelinePreview(mode = 'sample') {
    if (!state.source || state.frameKeys.length === 0) {
        alert('Please load a media source first to preview.');
        return;
    }
    const draft = readAugFormState();
    const fk = state.frameKeys[Math.max(0, state.currentIndex)] || state.frameKeys[0];
    if (btnAugPreview) btnAugPreview.disabled = true;
    if (btnPreGridPreview) btnPreGridPreview.disabled = true;
    if (augPreviewMeta) {
        augPreviewMeta.textContent = mode === 'overview'
            ? 'Rendering Static Crop / Tile Grid overlay...'
            : 'Generating preprocessed + augmented sample...';
    }
    try {
        const res = await api.fetchExportPreview({
            source: state.source,
            frame_key: fk,
            preview_mode: mode,
            preprocessing: draft.preprocessing,
            augmentation: draft.augmentation,
        });
        if (res.status === 'success' && res.image) {
            if (augPreviewImg) {
                augPreviewImg.src = res.image;
                augPreviewImg.style.display = 'block';
            }
            if (augPreviewEmpty) augPreviewEmpty.style.display = 'none';
            const [ow, oh] = res.orig_size || [0, 0];
            const [pw, ph] = res.output_size || [0, 0];
            const sizeInfo = (ow && pw) ? `${ow}x${oh} -> ${pw}x${ph}px` : '';
            if (mode === 'overview') {
                if (augPreviewMeta) {
                    augPreviewMeta.textContent =
                        `[Grid Overview] Frame: ${res.frame_key} (${ow}x${oh}px) | ` +
                        `Windows/Tiles: ${res.patch_count || 1} | Annotated Boxes: ${res.box_count}`;
                }
            } else if (res.task === 'classify') {
                if (augPreviewMeta) {
                    augPreviewMeta.textContent =
                        `[Isolate -> Classify] Class: "${res.class_label || '-'}" | ` +
                        `Objects in frame: ${res.patch_count || 0} | Crop Size: ${sizeInfo}`;
                }
            } else {
                const sp = res.sampled || {};
                const zoomBoost = (ow && pw && pw < ow) ? ` (${(ow / pw).toFixed(1)}x zoom)` : '';
                if (augPreviewMeta) {
                    augPreviewMeta.textContent =
                        `Patch${res.patch_suffix ? ' ' + res.patch_suffix : ''} (${res.patch_count || 1} total): ${sizeInfo}${zoomBoost} | ` +
                        `Boxes: ${res.box_count} | Rot:${Number(sp.angle_deg || 0).toFixed(1)}°`;
                }
            }
        } else {
            alert('Preview error: ' + (res.message || 'Unknown error'));
        }
    } catch (e) {
        console.error(e);
        if (augPreviewMeta) augPreviewMeta.textContent = 'Preview failed: ' + e.message;
    } finally {
        if (btnAugPreview) btnAugPreview.disabled = false;
        if (btnPreGridPreview) btnPreGridPreview.disabled = false;
    }
}

if (btnAugPreview) {
    btnAugPreview.addEventListener('click', () => requestPipelinePreview('sample'));
}
if (btnPreGridPreview) {
    btnPreGridPreview.addEventListener('click', () => requestPipelinePreview('overview'));
}

updateAugTriggerBadge();

let exportEventSource = null;

async function handleExport(isAll) {
    const label = isAll ? 'ALL media sources' : 'CURRENT media source';
    const pre = exportSettings.preprocessing;
    const task = getActiveExportTask();
    const preSummary = summarizePreprocessShort(pre);
    const taskLabel = task === 'classify'
        ? 'YOLO Classification dataset (Isolate Objects)'
        : 'YOLO Detection dataset';
    const folderName = stripTaskPrefix(folderNameInput.value) || 'export_result';
    const preNote = preSummary ? `\nPreprocessing: ${preSummary}` : '\nPreprocessing: OFF';
    const aug = exportSettings.augmentation;
    const activeCount = countActiveAugTransforms(aug);
    const augNote = (aug.enabled && activeCount > 0)
        ? `\nAugmentation: ON (+${aug.outputs_per_example}x per train patch, ${activeCount} transform groups)`
        : '\nAugmentation: OFF';
    if (!confirm(`Start converting ${label} to ${taskLabel}?\nTarget: yolo/${task}/${folderName}/datasets${preNote}${augNote}`)) return;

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

function startExportStream(isReconnect = false) {
    if (exportEventSource) exportEventSource.close();
    let sawRunning = false;
    exportEventSource = new EventSource(api.getExportStreamURL());

    exportEventSource.onmessage = (e) => {
        const data = JSON.parse(e.data);
        if (data.status === 'running') sawRunning = true;
        const pct = data.progress || 0;
        progressBar.style.width = pct + '%';
        progressPercent.innerText = Math.round(pct) + '%';
        statusText.innerText = data.message || data.status;

        if (['completed', 'error', 'stopped'].includes(data.status)) {
            exportEventSource.close();
            exportEventSource = null;

            if (data.status === 'completed') {
                progressBar.style.backgroundColor = '#2ecc71';
                if (!isReconnect || sawRunning) {
                    setTimeout(() => alert(data.message || 'Export Completed Successfully!'), 250);
                }
                setTimeout(() => setExportUIState('idle'), 1200);
            } else if (data.status === 'error') {
                progressBar.style.backgroundColor = '#e74c3c';
                if (!isReconnect || sawRunning) alert('Export Failed: ' + data.message);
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
const trainCfgSummary = document.getElementById('train-cfg-summary');
const btnSaveSettings = document.getElementById('btn-save-settings');
const btnSaveAndTrain = document.getElementById('btn-save-and-train');
const btnResetSettings = document.getElementById('btn-reset-settings');
const btnCfgRefresh = document.getElementById('btn-cfg-refresh');

const cfgHwBadge = document.getElementById('cfg-hw-badge');
const inpDatasetSelect = document.getElementById('cfg-dataset-select');
const cfgDatasetCard = document.getElementById('cfg-dataset-card');
const inpModel = document.getElementById('cfg-model');
const inpEpochs = document.getElementById('cfg-epochs');
const inpImgsz = document.getElementById('cfg-imgsz');
const inpBatch = document.getElementById('cfg-batch');
const inpPatience = document.getElementById('cfg-patience');
const inpDevice = document.getElementById('cfg-device');
const inpWorkers = document.getElementById('cfg-workers');
const inpRunName = document.getElementById('cfg-run-name');
const inpExistOk = document.getElementById('cfg-exist-ok');
const cfgCliPreview = document.getElementById('cfg-cli-preview');
const cfgOutputHint = document.getElementById('cfg-output-hint');

const STANDARD_MODEL_LABELS = {
    'yolo11n.pt': 'yolo11n.pt (Nano — Fastest)',
    'yolo11s.pt': 'yolo11s.pt (Small — Fast)',
    'yolo11m.pt': 'yolo11m.pt (Medium — Balanced)',
    'yolo11l.pt': 'yolo11l.pt (Large — Accurate)',
    'yolo11x.pt': 'yolo11x.pt (XLarge — Max Accuracy)',
};

let cachedExportDatasets = [];
let trainEventSource = null;

window.closeSettingsModal = function () {
    if (settingsModal) settingsModal.style.display = 'none';
};

function shortModelLabel(modelStr) {
    if (!modelStr) return 'yolo11m';
    const parts = String(modelStr).split('/');
    const fname = parts[parts.length - 1].replace(/\.pt$/i, '');
    if (parts.length >= 3 && (fname === 'best' || fname === 'last')) {
        return `${parts[0]}/${fname}`;
    }
    return fname;
}

function updateTrainSummaryBadge(cfgObj = null) {
    if (!trainCfgSummary) return;
    const modelVal = cfgObj?.model ?? inpModel?.value ?? 'yolo11m.pt';
    const epochsVal = cfgObj?.epochs ?? inpEpochs?.value ?? 100;
    const imgszVal = cfgObj?.imgsz ?? inpImgsz?.value ?? 640;
    trainCfgSummary.textContent = `${shortModelLabel(modelVal)} · ${epochsVal}ep · ${imgszVal}`;
}

function renderHardwareBadge(hw) {
    if (!cfgHwBadge) return;
    if (hw && hw.cuda && Array.isArray(hw.devices) && hw.devices.length > 0) {
        const d0 = hw.devices[0];
        const vram = d0.vram_gb ? ` (${d0.vram_gb} GB)` : '';
        cfgHwBadge.className = 'hw-badge cuda';
        cfgHwBadge.textContent = `GPU: ${d0.name}${vram}`;
    } else {
        cfgHwBadge.className = 'hw-badge cpu';
        cfgHwBadge.textContent = 'CPU Mode (CUDA not detected)';
    }

    if (inpDevice && hw) {
        const prev = inpDevice.value || 'auto';
        inpDevice.innerHTML = '';
        const optAuto = document.createElement('option');
        optAuto.value = 'auto';
        optAuto.textContent = hw.cuda ? 'Auto (Use CUDA GPU)' : 'Auto (CPU fallback)';
        inpDevice.appendChild(optAuto);

        (hw.devices || []).forEach(d => {
            const opt = document.createElement('option');
            opt.value = String(d.id);
            opt.textContent = `CUDA:${d.id} — ${d.name}${d.vram_gb ? ` (${d.vram_gb} GB)` : ''}`;
            inpDevice.appendChild(opt);
        });

        const optCpu = document.createElement('option');
        optCpu.value = 'cpu';
        optCpu.textContent = 'CPU Only';
        inpDevice.appendChild(optCpu);

        if (Array.from(inpDevice.options).some(o => o.value === prev)) {
            inpDevice.value = prev;
        }
    }
}

function populateTrainModelOptions(models, selectedModel) {
    if (!inpModel) return;
    const list = Array.isArray(models) && models.length > 0
        ? models
        : Object.keys(STANDARD_MODEL_LABELS);

    const trained = list.filter(m => !STANDARD_MODEL_LABELS[m]);
    const standard = list.filter(m => Boolean(STANDARD_MODEL_LABELS[m]));

    inpModel.innerHTML = '';
    if (trained.length > 0) {
        const grpTrained = document.createElement('optgroup');
        grpTrained.label = 'Trained Checkpoints (Fine-Tune)';
        trained.forEach(m => {
            const opt = document.createElement('option');
            opt.value = m;
            opt.textContent = m;
            grpTrained.appendChild(opt);
        });
        inpModel.appendChild(grpTrained);
    }

    const grpStd = document.createElement('optgroup');
    grpStd.label = 'YOLO11 Pretrained Weights';
    standard.forEach(m => {
        const opt = document.createElement('option');
        opt.value = m;
        opt.textContent = STANDARD_MODEL_LABELS[m] || m;
        grpStd.appendChild(opt);
    });
    inpModel.appendChild(grpStd);

    if (selectedModel && !list.includes(selectedModel)) {
        const customOpt = document.createElement('option');
        customOpt.value = selectedModel;
        customOpt.textContent = selectedModel;
        inpModel.appendChild(customOpt);
    }
    if (selectedModel) inpModel.value = selectedModel;
}

function populateDatasetSelector(datasets, preferredFolder) {
    cachedExportDatasets = Array.isArray(datasets) ? datasets : [];
    if (!inpDatasetSelect) return;

    const activeTask = getActiveExportTask();
    const rawPreferred = (preferredFolder || folderNameInput?.value || 'export_result').trim() || 'export_result';
    let currentTyped = rawPreferred;
    if (!/^(detect|classify)\//.test(rawPreferred)) {
        const preferredCandidate = `${activeTask}/${rawPreferred}`;
        if (cachedExportDatasets.some(d => d.name === preferredCandidate)) {
            currentTyped = preferredCandidate;
        } else {
            const fallbackMatch = cachedExportDatasets.find(d => d.leaf_name === rawPreferred || d.name.endsWith(`/${rawPreferred}`));
            currentTyped = fallbackMatch ? fallbackMatch.name : preferredCandidate;
        }
    }
    inpDatasetSelect.innerHTML = '';

    const seen = new Set();
    cachedExportDatasets.forEach(ds => {
        seen.add(ds.name);
        const opt = document.createElement('option');
        opt.value = ds.name;
        const taskTag = ds.task === 'classify' ? '[CLS] ' : '';
        opt.textContent = ds.ready
            ? `${taskTag}${ds.name} (${ds.total_images} imgs, ${ds.nc} classes)`
            : `${ds.name} (not exported yet)`;
        inpDatasetSelect.appendChild(opt);
    });

    if (!seen.has(currentTyped)) {
        const opt = document.createElement('option');
        opt.value = currentTyped;
        opt.textContent = `${currentTyped} (not exported yet)`;
        inpDatasetSelect.insertBefore(opt, inpDatasetSelect.firstChild);
    }

    inpDatasetSelect.value = currentTyped;
    renderDatasetInspectorCard();
}

function renderDatasetInspectorCard() {
    if (!cfgDatasetCard || !inpDatasetSelect) return;
    const chosen = inpDatasetSelect.value || 'export_result';
    const found = cachedExportDatasets.find(d => d.name === chosen);

    if (found && found.ready) {
        cfgDatasetCard.className = 'dataset-inspect-card ready';
        const clsPreview = found.names.length > 0
            ? escapeHtml(found.names.slice(0, 8).join(', ') + (found.names.length > 8 ? ` (+${found.names.length - 8} more)` : ''))
            : 'None';
        const augText = found.augmented_frames > 0
            ? ` (${found.base_frames} base + ${found.augmented_frames} aug)`
            : '';
        const taskBadge = found.task === 'classify'
            ? `<span style="background:#3b234a; color:#e0b0ff; padding:1px 6px; border-radius:3px; font-size:0.68rem; margin-right:5px;">CLASSIFY</span>`
            : `<span style="background:#1f4738; color:#7ef0c4; padding:1px 6px; border-radius:3px; font-size:0.68rem; margin-right:5px;">DETECT</span>`;
        cfgDatasetCard.innerHTML =
            `<div>${taskBadge}<strong style="color:#7ef0c4;">Ready:</strong> <b>${Number(found.total_images) || 0}</b> total images${augText} — ` +
            `Train: <b>${Number(found.train_images) || 0}</b> | Valid: <b>${Number(found.valid_images) || 0}</b></div>` +
            `<div style="color:#aaa; margin-top:2px;">Classes (${Number(found.nc) || 0}): <span style="color:#fff;">${clsPreview}</span></div>`;
    } else {
        cfgDatasetCard.className = 'dataset-inspect-card missing';
        cfgDatasetCard.innerHTML =
            `<i class="fa-solid fa-triangle-exclamation"></i> Dataset <b>"${escapeHtml(chosen)}"</b> has not been exported yet. ` +
            `Please run <b>Dataset Export</b> before starting training.`;
    }
}

function readTrainingFormPayload() {
    const folder = (inpDatasetSelect?.value || folderNameInput?.value || 'export_result').trim() || 'export_result';
    const runName = (inpRunName?.value || 'train').trim().replace(/[^A-Za-z0-9_.-]+/g, '_') || 'train';
    return {
        folder_name: folder,
        model: inpModel?.value || 'yolo11m.pt',
        epochs: Math.max(1, parseInt(inpEpochs?.value || '100', 10) || 100),
        imgsz: Math.max(32, parseInt(inpImgsz?.value || '640', 10) || 640),
        batch: parseInt(inpBatch?.value || '16', 10) || 16,
        patience: Math.max(0, parseInt(inpPatience?.value ?? '50', 10) || 0),
        device: inpDevice?.value || 'auto',
        workers: Math.max(0, Math.min(16, parseInt(inpWorkers?.value ?? '2', 10) || 0)),
        name: runName,
        exist_ok: Boolean(inpExistOk?.checked),
    };
}

function updateCliPreview() {
    if (!cfgCliPreview) return;
    const p = readTrainingFormPayload();
    const foundDs = cachedExportDatasets.find(d => d.name === p.folder_name);
    const isCls = foundDs?.task === 'classify';
    const previewModel = (isCls && STANDARD_MODEL_LABELS[p.model])
        ? p.model.replace(/\.pt$/i, '-cls.pt')
        : p.model;
    const parts = [
        isCls ? 'yolo classify train' : 'yolo detect train',
        `model=${previewModel}`,
        isCls ? `data=${p.folder_name}/datasets` : 'data=temp_data.yaml',
        `epochs=${p.epochs}`,
        `imgsz=${p.imgsz}`,
        `batch=${p.batch}`,
        `patience=${p.patience}`,
        `workers=${p.workers}`,
        `project=${p.folder_name}/model`,
        `name=${p.name}`,
    ];
    if (p.device && p.device !== 'auto') parts.push(`device=${p.device}`);
    if (p.exist_ok) parts.push('exist_ok=True');
    cfgCliPreview.textContent = parts.join(' ');
    if (cfgOutputHint) {
        cfgOutputHint.textContent = `weights -> ${p.folder_name}/model/${p.name}/weights/best.pt`;
    }
}

async function loadTrainingConfigFromServer(openModal = false) {
    try {
        const res = await api.fetchGetConfig();
        if (res.status !== 'success') return;
        const cfg = res.config || {};

        renderHardwareBadge(res.hardware || null);
        const modelVal = cfg.model?.value || 'yolo11m.pt';
        populateTrainModelOptions(res.models || [], modelVal);
        populateDatasetSelector(res.datasets || [], folderNameInput?.value);

        if (inpEpochs && cfg.epochs?.value !== undefined) inpEpochs.value = cfg.epochs.value;
        if (inpImgsz && cfg.imgsz?.value !== undefined) inpImgsz.value = cfg.imgsz.value;
        if (inpBatch && cfg.batch?.value !== undefined) {
            const bStr = String(cfg.batch.value);
            if (!Array.from(inpBatch.options).some(o => o.value === bStr)) {
                const extra = document.createElement('option');
                extra.value = bStr;
                extra.textContent = bStr;
                inpBatch.appendChild(extra);
            }
            inpBatch.value = bStr;
        }
        if (inpPatience && cfg.patience?.value !== undefined) inpPatience.value = cfg.patience.value;
        if (inpDevice && cfg.device?.value !== undefined) {
            const dStr = String(cfg.device.value);
            if (Array.from(inpDevice.options).some(o => o.value === dStr)) {
                inpDevice.value = dStr;
            }
        }
        if (inpWorkers && cfg.workers?.value !== undefined) inpWorkers.value = cfg.workers.value;
        if (inpRunName && cfg.name?.value !== undefined) inpRunName.value = cfg.name.value;
        if (inpExistOk && cfg.exist_ok?.value !== undefined) inpExistOk.checked = Boolean(cfg.exist_ok.value);

        updateTrainSummaryBadge({
            model: modelVal,
            epochs: cfg.epochs?.value ?? 100,
            imgsz: cfg.imgsz?.value ?? 640,
        });
        updateCliPreview();
        if (openModal && settingsModal) settingsModal.style.display = 'flex';
    } catch (e) {
        console.error('Failed to load training config', e);
        if (openModal) alert('Could not load current training configuration.');
    }
}

async function persistTrainingSettings() {
    const payload = readTrainingFormPayload();
    const res = await api.fetchSaveConfig(payload);
    if (res.status !== 'success') {
        throw new Error(res.message || 'Failed to save configuration');
    }
    if (folderNameInput && payload.folder_name) {
        folderNameInput.value = stripTaskPrefix(payload.folder_name);
        updateExportPathHint();
    }
    updateTrainSummaryBadge(payload);
    return payload;
}

async function triggerStartTraining(customPayload = null, skipConfirm = false) {
    const activeTask = getActiveExportTask();
    const leafFolder = stripTaskPrefix(folderNameInput?.value) || 'export_result';
    const payload = customPayload || {
        folder_name: leafFolder,
        task: activeTask,
    };
    const folderName = payload.folder_name || `${activeTask}/${leafFolder}`;
    if (!skipConfirm && !confirm(`Start YOLO Training using dataset "${folderName}"?`)) return;

    setTrainUIState('running');
    resetTrainMonitorForNewRun('Initializing training sequence...');
    trainBar.style.width = '0%';
    trainPercent.innerText = '0%';
    trainStatusText.innerText = 'Initializing...';
    trainBar.style.backgroundColor = '#9b59b6';

    try {
        const res = await api.fetchTrainStart(payload);
        if (res.status === 'success') {
            startTrainingStream();
        } else {
            alert(`Error: ${res.message}`);
            ingestTrainLogBatch([`Error: ${res.message}`]);
            setTrainUIState('idle');
        }
    } catch (e) {
        console.error(e);
        alert(`Connection Error: ${e.message}`);
        setTrainUIState('idle');
    }
}

if (btnSettings) {
    btnSettings.addEventListener('click', () => loadTrainingConfigFromServer(true));
}
if (btnCfgRefresh) {
    btnCfgRefresh.addEventListener('click', () => loadTrainingConfigFromServer(false));
}
if (inpDatasetSelect) {
    inpDatasetSelect.addEventListener('change', () => {
        if (folderNameInput && inpDatasetSelect.value) {
            folderNameInput.value = stripTaskPrefix(inpDatasetSelect.value);
            updateExportPathHint();
        }
        renderDatasetInspectorCard();
        updateCliPreview();
    });
}
[inpModel, inpEpochs, inpImgsz, inpBatch, inpPatience, inpDevice, inpWorkers, inpRunName, inpExistOk].forEach(el => {
    if (!el) return;
    el.addEventListener('input', updateCliPreview);
    el.addEventListener('change', updateCliPreview);
});

document.querySelectorAll('.preset-chip[data-imgsz]').forEach(chip => {
    chip.addEventListener('click', () => {
        if (inpImgsz) {
            inpImgsz.value = chip.getAttribute('data-imgsz') || '640';
            updateCliPreview();
        }
    });
});

if (btnResetSettings) {
    btnResetSettings.addEventListener('click', () => {
        if (inpModel) inpModel.value = 'yolo11m.pt';
        if (inpEpochs) inpEpochs.value = 100;
        if (inpImgsz) inpImgsz.value = 640;
        if (inpBatch) inpBatch.value = '16';
        if (inpPatience) inpPatience.value = 50;
        if (inpDevice) inpDevice.value = 'auto';
        if (inpWorkers) inpWorkers.value = 2;
        if (inpRunName) inpRunName.value = 'train';
        if (inpExistOk) inpExistOk.checked = false;
        updateCliPreview();
    });
}

if (btnSaveSettings) {
    btnSaveSettings.addEventListener('click', async () => {
        try {
            btnSaveSettings.disabled = true;
            await persistTrainingSettings();
            window.closeSettingsModal();
        } catch (e) {
            console.error(e);
            alert('Error saving config: ' + e.message);
        } finally {
            btnSaveSettings.disabled = false;
        }
    });
}

if (btnSaveAndTrain) {
    btnSaveAndTrain.addEventListener('click', async () => {
        try {
            btnSaveAndTrain.disabled = true;
            const savedPayload = await persistTrainingSettings();
            window.closeSettingsModal();
            await triggerStartTraining(savedPayload, false);
        } catch (e) {
            console.error(e);
            alert('Error starting training: ' + e.message);
        } finally {
            btnSaveAndTrain.disabled = false;
        }
    });
}

if (btnTrain) {
    btnTrain.addEventListener('click', () => triggerStartTraining(null, false));
}

const btnOpenLogsAlways = document.getElementById('btn-open-logs-always');
const trainModalStatusBadge = document.getElementById('train-modal-status-badge');
const trainModalEta = document.getElementById('train-modal-eta');
const trainModalBar = document.getElementById('train-modal-bar');
const tmEpoch = document.getElementById('tm-epoch');
const tmLosses = document.getElementById('tm-losses');
const tmPr = document.getElementById('tm-pr');
const tmMap = document.getElementById('tm-map');
const tmBestMap = document.getElementById('tm-best-map');

const btnTabConsole = document.getElementById('btn-tab-console');
const btnTabCharts = document.getElementById('btn-tab-charts');
const trainLogCountEl = document.getElementById('train-log-count');
const trainLogFilter = document.getElementById('train-log-filter');
const trainLogSearch = document.getElementById('train-log-search');
const btnLogWrap = document.getElementById('btn-log-wrap');
const btnLogAutoscroll = document.getElementById('btn-log-autoscroll');

const trainChartsArea = document.getElementById('train-charts-area');
const trainChartSelect = document.getElementById('train-chart-select');
const btnRefreshCharts = document.getElementById('btn-refresh-charts');
const trainChartRunLabel = document.getElementById('train-chart-run-label');
const trainChartImg = document.getElementById('train-chart-img');
const trainChartEmpty = document.getElementById('train-chart-empty');

const btnCopyLogs = document.getElementById('btn-copy-logs');
const btnDownloadLogs = document.getElementById('btn-download-logs');
const btnClearLogs = document.getElementById('btn-clear-logs');
const btnModalStopTrain = document.getElementById('btn-modal-stop-train');

const ANSI_STRIP_JS = /\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07/g;
let trainLogLines = [];
let logAutoScroll = true;
let logWrapLines = true;
let activeTrainSaveDir = '';
let cachedChartsList = [];

function stripAnsiJS(str) {
    return String(str || '').replace(ANSI_STRIP_JS, '');
}

function classifyLogLine(rawLine) {
    const clean = stripAnsiJS(rawLine);
    let ts = '';
    let body = clean;
    const mTs = clean.match(/^\[(\d{2}:\d{2}:\d{2})\]\s*(.*)$/);
    if (mTs) {
        ts = mTs[1];
        body = mTs[2];
    }

    let kind = 'normal';
    if (/error|exception|traceback|failed|out of memory/i.test(body)) {
        kind = 'err';
    } else if (/warning|warn:|corrupt/i.test(body)) {
        kind = 'warn';
    } else if (/^all\s+\d+\s+\d+\s+[0-9.]+|Results saved to|Training completed/i.test(body)) {
        kind = 'val';
    } else if (/^\d+\/\d+\s+\S+\s+[0-9.]+|^Epoch\s+GPU_mem|^\s*Class\s+Images\s+Instances/i.test(body)) {
        kind = 'epoch';
    } else if (/^Ultralytics|^optimizer:|^Model summary|Initializing training/i.test(body)) {
        kind = 'info';
    }
    return { raw: clean, ts, body, kind };
}

function matchesLogFilter(entry) {
    const mode = trainLogFilter?.value || 'all';
    if (mode === 'summary' && !['epoch', 'val', 'err', 'info'].includes(entry.kind)) {
        return false;
    }
    if (mode === 'warnings' && !['warn', 'err'].includes(entry.kind)) {
        return false;
    }
    const q = (trainLogSearch?.value || '').trim().toLowerCase();
    if (q && !entry.raw.toLowerCase().includes(q)) {
        return false;
    }
    return true;
}

function buildLogRowElement(entry) {
    const row = document.createElement('div');
    row.className = `log-line log-${entry.kind}`;
    if (entry.ts) {
        const tsSpan = document.createElement('span');
        tsSpan.className = 'log-ts';
        tsSpan.textContent = `[${entry.ts}]`;
        row.appendChild(tsSpan);
    }
    row.appendChild(document.createTextNode(entry.body));
    return row;
}

function renderAllTrainLogs() {
    if (!logsArea) return;
    logsArea.innerHTML = '';
    const filtered = trainLogLines.filter(matchesLogFilter);
    if (trainLogCountEl) trainLogCountEl.textContent = String(trainLogLines.length);

    if (filtered.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'log-empty';
        empty.textContent = trainLogLines.length === 0
            ? 'Waiting for training logs...'
            : 'No log lines match the current filter.';
        logsArea.appendChild(empty);
        return;
    }

    const frag = document.createDocumentFragment();
    filtered.forEach(entry => frag.appendChild(buildLogRowElement(entry)));
    logsArea.appendChild(frag);
    if (logAutoScroll) {
        logsArea.scrollTop = logsArea.scrollHeight;
    }
}

function ingestTrainLogBatch(newRawLines, { reset = false, replaceLast = false } = {}) {
    if (reset) {
        trainLogLines = [];
    }
    if (!Array.isArray(newRawLines) || newRawLines.length === 0) {
        if (reset) renderAllTrainLogs();
        return;
    }

    if (replaceLast && trainLogLines.length > 0 && newRawLines.length === 1) {
        trainLogLines[trainLogLines.length - 1] = classifyLogLine(newRawLines[0]);
        renderAllTrainLogs();
        return;
    }

    const parsed = newRawLines.map(classifyLogLine).filter(e => e.body.length > 0);
    if (parsed.length === 0) return;

    trainLogLines.push(...parsed);
    if (trainLogLines.length > 800) {
        trainLogLines.splice(0, trainLogLines.length - 800);
        renderAllTrainLogs();
        return;
    }

    if (trainLogCountEl) trainLogCountEl.textContent = String(trainLogLines.length);

    const hasEmptyPlaceholder = Boolean(logsArea?.querySelector('.log-empty'));
    if (hasEmptyPlaceholder) {
        renderAllTrainLogs();
        return;
    }

    const frag = document.createDocumentFragment();
    parsed.forEach(entry => {
        if (matchesLogFilter(entry)) {
            frag.appendChild(buildLogRowElement(entry));
        }
    });
    if (logsArea && frag.childNodes.length > 0) {
        logsArea.appendChild(frag);
        if (logAutoScroll) {
            logsArea.scrollTop = logsArea.scrollHeight;
        }
    }
}

function updateTrainModalMetrics(data) {
    const st = data?.status || 'idle';
    if (trainModalStatusBadge) {
        trainModalStatusBadge.className = `train-state-badge ${st}`;
        trainModalStatusBadge.textContent = st.toUpperCase();
    }

    const pct = Math.max(0, Math.min(100, Number(data?.progress || 0)));
    if (trainModalBar) trainModalBar.style.width = `${pct}%`;

    if (trainModalEta) {
        if (st === 'running' && data?.total_epochs > 0 && data?.remaining) {
            const r = data.remaining;
            trainModalEta.textContent = `ETA ${r.hours || 0}h ${r.minutes || 0}m ${r.seconds || 0}s (${Math.round(pct)}%)`;
        } else if (st === 'completed') {
            trainModalEta.textContent = '100% Completed';
        } else {
            trainModalEta.textContent = '';
        }
    }

    if (tmEpoch) {
        tmEpoch.textContent = (data?.total_epochs > 0)
            ? `${data.epoch || 0} / ${data.total_epochs}`
            : '- / -';
    }

    const m = data?.metrics || {};
    if (tmLosses) {
        tmLosses.textContent = (m.box_loss != null)
            ? `${Number(m.box_loss).toFixed(3)} / ${Number(m.cls_loss ?? 0).toFixed(3)} / ${Number(m.dfl_loss ?? 0).toFixed(3)}`
            : '-';
    }
    if (tmPr) {
        tmPr.textContent = (m.precision != null && m.recall != null)
            ? `${(Number(m.precision) * 100).toFixed(1)}% / ${(Number(m.recall) * 100).toFixed(1)}%`
            : '-';
    }
    if (tmMap) {
        tmMap.textContent = (m.map50 != null)
            ? `${(Number(m.map50) * 100).toFixed(1)}% / ${(Number(m.map50_95 ?? 0) * 100).toFixed(1)}%`
            : '-';
    }
    if (tmBestMap) {
        tmBestMap.textContent = (m.best_map50 != null)
            ? `${(Number(m.best_map50) * 100).toFixed(1)}%`
            : '-';
    }
    if (data?.save_dir) {
        activeTrainSaveDir = data.save_dir;
    }
}

function resetTrainMonitorForNewRun(initialMsg = 'Initializing training sequence...') {
    const now = new Date().toTimeString().slice(0, 8);
    ingestTrainLogBatch([`[${now}] ${initialMsg}`], { reset: true });
    updateTrainModalMetrics({
        status: 'running',
        progress: 0,
        epoch: 0,
        total_epochs: 0,
        metrics: {},
    });
    switchTrainModalTab('console');
}

function setLogAutoScroll(enabled) {
    logAutoScroll = Boolean(enabled);
    if (btnLogAutoscroll) btnLogAutoscroll.classList.toggle('active-toggle', logAutoScroll);
    if (logAutoScroll && logsArea) {
        logsArea.scrollTop = logsArea.scrollHeight;
    }
}

if (logsArea) {
    logsArea.addEventListener('scroll', () => {
        const distFromBottom = logsArea.scrollHeight - logsArea.scrollTop - logsArea.clientHeight;
        if (distFromBottom > 36 && logAutoScroll) {
            setLogAutoScroll(false);
        } else if (distFromBottom <= 10 && !logAutoScroll) {
            setLogAutoScroll(true);
        }
    });
}

if (btnLogAutoscroll) {
    btnLogAutoscroll.addEventListener('click', () => setLogAutoScroll(!logAutoScroll));
}
if (btnLogWrap) {
    btnLogWrap.addEventListener('click', () => {
        logWrapLines = !logWrapLines;
        btnLogWrap.classList.toggle('active-toggle', logWrapLines);
        if (logsArea) logsArea.classList.toggle('wrap-lines', logWrapLines);
    });
}
if (trainLogFilter) trainLogFilter.addEventListener('change', renderAllTrainLogs);
if (trainLogSearch) trainLogSearch.addEventListener('input', renderAllTrainLogs);

function switchTrainModalTab(tab) {
    const isCharts = tab === 'charts';
    if (btnTabConsole) btnTabConsole.classList.toggle('active-tab', !isCharts);
    if (btnTabCharts) btnTabCharts.classList.toggle('active-tab', isCharts);
    if (logsArea) logsArea.style.display = isCharts ? 'none' : 'block';
    if (trainChartsArea) trainChartsArea.style.display = isCharts ? 'flex' : 'none';
    if (isCharts) {
        loadTrainingCharts();
    } else if (logAutoScroll && logsArea) {
        logsArea.scrollTop = logsArea.scrollHeight;
    }
}

async function loadTrainingCharts() {
    if (!trainChartSelect) return;
    try {
        const folder = folderNameInput?.value.trim() || '';
        const res = await api.fetchTrainArtifacts(folder, activeTrainSaveDir);
        cachedChartsList = res?.charts || [];
        if (trainChartRunLabel) {
            trainChartRunLabel.textContent = res?.run_dir ? `Run: ${res.run_dir}` : '';
        }

        const prev = trainChartSelect.value;
        trainChartSelect.innerHTML = '';
        if (cachedChartsList.length === 0) {
            const opt = document.createElement('option');
            opt.value = '';
            opt.textContent = '(No chart images yet)';
            trainChartSelect.appendChild(opt);
            if (trainChartImg) trainChartImg.style.display = 'none';
            if (trainChartEmpty) trainChartEmpty.style.display = 'block';
            return;
        }

        cachedChartsList.forEach(c => {
            const opt = document.createElement('option');
            opt.value = c.rel_path;
            opt.textContent = `${c.title} (${c.name})`;
            opt.dataset.mtime = String(c.mtime || 0);
            trainChartSelect.appendChild(opt);
        });
        if (prev && cachedChartsList.some(c => c.rel_path === prev)) {
            trainChartSelect.value = prev;
        }
        renderSelectedChartImage();
    } catch (e) {
        console.error('Failed to load training charts:', e);
    }
}

function renderSelectedChartImage() {
    if (!trainChartSelect || !trainChartImg) return;
    const rel = trainChartSelect.value;
    if (!rel) {
        trainChartImg.style.display = 'none';
        if (trainChartEmpty) trainChartEmpty.style.display = 'block';
        return;
    }
    const found = cachedChartsList.find(c => c.rel_path === rel);
    trainChartImg.src = api.getTrainArtifactImageURL(rel, found?.mtime || Date.now());
    trainChartImg.style.display = 'block';
    if (trainChartEmpty) trainChartEmpty.style.display = 'none';
}

if (btnTabConsole) btnTabConsole.addEventListener('click', () => switchTrainModalTab('console'));
if (btnTabCharts) btnTabCharts.addEventListener('click', () => switchTrainModalTab('charts'));
if (trainChartSelect) trainChartSelect.addEventListener('change', renderSelectedChartImage);
if (btnRefreshCharts) btnRefreshCharts.addEventListener('click', loadTrainingCharts);

function openTrainLogsModal() {
    if (!modalTrain) return;
    modalTrain.style.display = 'flex';
    if (logAutoScroll && logsArea) {
        logsArea.scrollTop = logsArea.scrollHeight;
    }
}

if (btnOpenLogsAlways) btnOpenLogsAlways.addEventListener('click', openTrainLogsModal);
if (btnViewLogs) btnViewLogs.addEventListener('click', openTrainLogsModal);
window.closeTrainModal = function () {
    if (modalTrain) modalTrain.style.display = 'none';
};

if (btnCopyLogs) {
    btnCopyLogs.addEventListener('click', async () => {
        const text = trainLogLines.filter(matchesLogFilter).map(e => e.raw).join('\n');
        try {
            await navigator.clipboard.writeText(text);
            const orig = btnCopyLogs.innerHTML;
            btnCopyLogs.innerHTML = '<i class="fa-solid fa-check" style="color:#2ecc71;"></i> Copied';
            setTimeout(() => { btnCopyLogs.innerHTML = orig; }, 1200);
        } catch (e) {
            alert('Failed to copy logs: ' + e.message);
        }
    });
}

if (btnDownloadLogs) {
    btnDownloadLogs.addEventListener('click', () => {
        const text = trainLogLines.map(e => e.raw).join('\n') + '\n';
        const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
        a.href = url;
        a.download = `yolo_training_${stamp}.log`;
        a.click();
        URL.revokeObjectURL(url);
    });
}

if (btnClearLogs) {
    btnClearLogs.addEventListener('click', async () => {
        trainLogLines = [];
        renderAllTrainLogs();
        try {
            await api.fetchTrainLogsClear();
        } catch (_) {}
    });
}

function startTrainingStream(isReconnect = false) {
    if (trainEventSource) trainEventSource.close();
    let sawRunning = false;
    trainEventSource = new EventSource(api.getTrainStreamURL());

    trainEventSource.onmessage = (e) => {
        const data = JSON.parse(e.data);
        if (data.status === 'idle') return;
        if (data.status === 'running') sawRunning = true;

        const pct = data.progress || data.display_percent || data.percent || 0;
        trainBar.style.width = pct + '%';
        trainPercent.innerText = Math.round(pct) + '%';

        if (data.total_epochs > 0 && data.remaining) {
            const timeRem = `${data.remaining.hours}h ${data.remaining.minutes}m`;
            trainStatusText.innerText = `Ep: ${data.epoch}/${data.total_epochs} | ${timeRem}`;
        } else {
            trainStatusText.innerText = data.message || data.status;
        }

        if (Array.isArray(data.new_logs) && (data.new_logs.length > 0 || data.reset_logs)) {
            ingestTrainLogBatch(data.new_logs, {
                reset: Boolean(data.reset_logs),
                replaceLast: Boolean(data.replace_last),
            });
        } else if (data.message && !Array.isArray(data.new_logs)) {
            const timeStr = new Date().toTimeString().slice(0, 8);
            ingestTrainLogBatch([`[${timeStr}] ${data.message}`]);
        }

        updateTrainModalMetrics(data);

        if (['completed', 'error', 'stopped'].includes(data.status)) {
            trainEventSource.close();
            trainEventSource = null;

            if (data.status === 'completed') {
                trainBar.style.backgroundColor = '#2ecc71';
                trainStatusText.innerText = 'Completed!';
                loadPredictModels();
                loadTrainingCharts();
                if (!isReconnect || sawRunning) alert('Training Completed Successfully!');
            } else if (data.status === 'error') {
                trainBar.style.backgroundColor = '#e74c3c';
                trainStatusText.innerText = 'Error';
                if (!isReconnect || sawRunning) alert('Training Failed: ' + data.message);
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

async function requestStopTraining() {
    if (!confirm('Stop current training?')) return;
    try {
        trainStatusText.innerText = 'Stopping...';
        const now = new Date().toTimeString().slice(0, 8);
        ingestTrainLogBatch([`[${now}] --- Sending stop signal... ---`]);
        await api.fetchTrainStop();
    } catch (e) {
        console.error(e);
    }
}

if (btnStopTrain) btnStopTrain.addEventListener('click', requestStopTraining);
if (btnModalStopTrain) btnModalStopTrain.addEventListener('click', requestStopTraining);

function setTrainUIState(uiState) {
    const running = uiState === 'running';
    btnTrain.disabled = running;
    btnTrain.style.display = running ? 'none' : 'block';
    trainContainer.style.display = running ? 'block' : 'none';
    if (btnSettings) btnSettings.disabled = running;
    if (btnModalStopTrain) btnModalStopTrain.style.display = running ? 'inline-flex' : 'none';
}

// ========================================================
// 5B. AI AUTO-PREDICT LOGIC
// ========================================================
const predictModelSelect = document.getElementById('predictModel');
const btnRefreshModels = document.getElementById('btn-refresh-models');
const predictConfInput = document.getElementById('predictConf');
const chkShowOtherModels = document.getElementById('predictShowOtherModels');
const predictModelLegend = document.getElementById('predictModelLegend');
const btnPredictFrame = document.getElementById('btn-predict-frame');
const btnPredictAll = document.getElementById('btn-predict-all');
const btnAcceptAll = document.getElementById('btn-accept-all');
const btnClearPreds = document.getElementById('btn-clear-preds');
const predictProgressContainer = document.getElementById('predict-progress-container');
const predictBar = document.getElementById('predict-bar');
const predictStatusText = document.getElementById('predict-status-text');
const predictPercent = document.getElementById('predict-percent');
const btnPredictStop = document.getElementById('btn-predict-stop');
const btnQuickPredict = document.getElementById('btn-quick-predict');
const btnQuickAccept = document.getElementById('btn-quick-accept');
const quickAcceptCount = document.getElementById('quick-accept-count');

let predictEventSource = null;

function getSelectedPredictModel() {
    return (predictModelSelect?.value || 'yolo11m.pt').trim().replace(/\\/g, '/');
}

function getPredictConfThreshold() {
    const parsed = parseFloat(predictConfInput?.value);
    if (!Number.isFinite(parsed)) return 0.5;
    return Math.max(0, Math.min(1, parsed));
}

function isPredictionVisible(box, threshold = getPredictConfThreshold()) {
    if (!box || box.conf === undefined || box.conf === null) return true;
    return Number(box.conf) >= threshold;
}

function getFilteredActivePredictions() {
    const threshold = getPredictConfThreshold();
    const list = [];
    (state.predictions || []).forEach((box, idx) => {
        if (isPredictionVisible(box, threshold)) {
            list.push({box, index: idx});
        }
    });
    return list;
}

function syncActiveModelPredictions() {
    const active = getSelectedPredictModel();
    const entry = state.predictionsByModel?.[active];
    state.predictions = Array.isArray(entry?.boxes) ? entry.boxes : [];
}

function ingestDetectionsPayload(det) {
    if (!det || typeof det !== 'object') {
        state.predictionsByModel = {};
        state.predictions = [];
        return;
    }
    if (det.models && typeof det.models === 'object') {
        state.predictionsByModel = det.models;
    } else if (det.result && Array.isArray(det.result.boxes)) {
        const legacyKey = det.model || 'legacy/unknown';
        state.predictionsByModel = {
            [legacyKey]: {model: legacyKey, boxes: det.result.boxes}
        };
    } else {
        state.predictionsByModel = {};
    }
    syncActiveModelPredictions();
}

function renderPredictModelLegend() {
    if (!predictModelLegend) return;
    const active = getSelectedPredictModel();
    const entries = Object.entries(state.predictionsByModel || {});
    predictModelLegend.innerHTML = '';

    if (entries.length === 0) {
        predictModelLegend.style.display = 'none';
        return;
    }
    predictModelLegend.style.display = 'flex';

    // Put active model first if present
    entries.sort(([a], [b]) => (a === active ? -1 : b === active ? 1 : a.localeCompare(b)));

    const threshold = getPredictConfThreshold();
    entries.forEach(([modelName, entry]) => {
        const boxCount = Array.isArray(entry?.boxes)
            ? entry.boxes.filter(b => isPredictionVisible(b, threshold)).length
            : 0;
        const isActive = modelName === active;
        const color = getColorForModel(modelName, active);

        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'pred-model-chip' + (isActive ? ' active' : '');
        chip.style.setProperty('--pred-color', color);
        chip.title = `${modelName} (${boxCount} box${boxCount === 1 ? '' : 'es'}) — Click to select`;

        const dot = document.createElement('span');
        dot.className = 'pred-model-dot';
        dot.style.backgroundColor = color;

        const txt = document.createElement('span');
        txt.className = 'pred-model-name';
        txt.textContent = `${formatModelShortName(modelName)} (${boxCount})`;

        chip.append(dot, txt);
        chip.addEventListener('click', () => {
            if (!predictModelSelect) return;
            const hasOpt = Array.from(predictModelSelect.options).some(o => o.value === modelName);
            if (!hasOpt) {
                const extra = document.createElement('option');
                extra.value = modelName;
                extra.textContent = modelName;
                predictModelSelect.appendChild(extra);
            }
            predictModelSelect.value = modelName;
            syncActiveModelPredictions();
            redrawCanvasBoxes();
        });
        predictModelLegend.appendChild(chip);
    });
}

function updatePredictButtons() {
    const count = getFilteredActivePredictions().length;
    if (btnAcceptAll) {
        btnAcceptAll.disabled = count === 0;
        btnAcceptAll.innerHTML = `<i class="fa-solid fa-check-double"></i> Accept (${count})`;
    }
    if (btnQuickAccept) btnQuickAccept.disabled = count === 0;
    if (quickAcceptCount) quickAcceptCount.textContent = String(count);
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
    if (btnQuickPredict) btnQuickPredict.disabled = running;
    if (btnPredictAll) btnPredictAll.disabled = running;
    if (predictModelSelect) predictModelSelect.disabled = running;
    if (predictProgressContainer) {
        predictProgressContainer.style.display = running ? 'block' : 'none';
    }
}

async function refreshCurrentFramePredictions() {
    if (state.currentIndex < 0 || state.currentIndex >= state.frameKeys.length) return;
    const fk = state.frameKeys[state.currentIndex];
    try {
        const data = await api.fetchUpdateFrame(fk, state.source, undefined, getSelectedPredictModel());
        if (data?.status === 'success') {
            ingestDetectionsPayload(data.annotation?.detections);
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
    const filtered = getFilteredActivePredictions();
    if (filtered.length === 0 || state.currentIndex < 0) return;

    const fk = state.frameKeys[state.currentIndex];
    const prevSnapshot = cloneBoxes(state.annotations);
    const merged = cloneBoxes(state.annotations);
    const newLabels = new Set();

    filtered.forEach(({box: p}) => {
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
        const activeModel = getSelectedPredictModel();
        const allAccepted = filtered.length === (state.predictions || []).length;
        let dismissRes = null;
        if (allAccepted) {
            dismissRes = await api.fetchPredictDismiss({
                source: state.source,
                frame_key: fk,
                model: activeModel
            });
        } else {
            for (let i = filtered.length - 1; i >= 0; i--) {
                dismissRes = await api.fetchPredictDismiss({
                    source: state.source,
                    frame_key: fk,
                    model: activeModel,
                    index: filtered[i].index
                });
            }
        }
        if (dismissRes?.detections) {
            ingestDetectionsPayload(dismissRes.detections);
        } else if (allAccepted) {
            delete state.predictionsByModel[activeModel];
            syncActiveModelPredictions();
        } else {
            const acceptedSet = new Set(filtered.map(item => item.index));
            if (state.predictionsByModel[activeModel]?.boxes) {
                state.predictionsByModel[activeModel].boxes =
                    state.predictionsByModel[activeModel].boxes.filter((_, idx) => !acceptedSet.has(idx));
            }
            syncActiveModelPredictions();
        }
        redrawCanvasBoxes();
    } catch (e) {
        console.error('Accept all predictions failed:', e);
    }
}

async function clearPredictionsHandler(allFrames = false, allModels = false) {
    if (!state.source) return;
    const activeModel = getSelectedPredictModel();
    const scopeText = allModels ? 'ALL models' : `model "${activeModel}"`;
    if (allFrames && !confirm(`Clear cached AI predictions (${scopeText}) for ALL frames of "${state.source}"?`)) return;
    if (!allFrames && allModels && !confirm(`Clear cached AI predictions for ALL models on current frame?`)) return;
    const fk = allFrames ? null : state.frameKeys[state.currentIndex];
    try {
        const res = await api.fetchPredictClear({
            source: state.source,
            frame_key: fk,
            model: allModels ? null : activeModel,
            all_models: allModels
        });
        if (allModels || allFrames) {
            if (allModels) {
                state.predictionsByModel = {};
            } else {
                delete state.predictionsByModel[activeModel];
            }
            syncActiveModelPredictions();
        } else if (res?.detections) {
            ingestDetectionsPayload(res.detections);
        } else {
            delete state.predictionsByModel[activeModel];
            syncActiveModelPredictions();
        }
        redrawCanvasBoxes();
    } catch (e) {
        console.error('Clear predictions failed:', e);
    }
}

if (predictModelSelect) {
    predictModelSelect.addEventListener('change', () => {
        syncActiveModelPredictions();
        redrawCanvasBoxes();
    });
}
if (predictConfInput) {
    const onPredictConfChange = () => redrawCanvasBoxes();
    predictConfInput.addEventListener('input', onPredictConfChange);
    predictConfInput.addEventListener('change', onPredictConfChange);
}
if (chkShowOtherModels) {
    chkShowOtherModels.checked = Boolean(state.showOtherModels);
    chkShowOtherModels.addEventListener('change', () => {
        state.showOtherModels = Boolean(chkShowOtherModels.checked);
        redrawCanvasBoxes();
    });
}
if (btnRefreshModels) btnRefreshModels.addEventListener('click', loadPredictModels);
if (btnPredictFrame) btnPredictFrame.addEventListener('click', () => startPredict('frame'));
if (btnPredictAll) btnPredictAll.addEventListener('click', () => startPredict('all'));
if (btnAcceptAll) btnAcceptAll.addEventListener('click', acceptAllPredictions);
if (btnClearPreds) btnClearPreds.addEventListener('click', (e) => clearPredictionsHandler(e.shiftKey, e.altKey || e.ctrlKey));
if (btnPredictStop) btnPredictStop.addEventListener('click', () => api.fetchPredictStop());
if (btnQuickPredict) btnQuickPredict.addEventListener('click', () => startPredict('frame'));
if (btnQuickAccept) btnQuickAccept.addEventListener('click', acceptAllPredictions);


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
            let changed = false;
            selected.forEach((rect) => {
                const boxId = rect.getAttr('boxId');
                if (!boxId || !state.annotations[boxId]) return;
                if (!state.annotations[boxId].detection) state.annotations[boxId].detection = {};
                state.annotations[boxId].detection.label = labelName;
                canvas.updateBoxVisual(boxId, labelName);
                changed = true;
            });
            if (changed && fk) {
                pushUndoSnapshot(prevSnapshot);
                ui.updateInfoPanel(fk, state.annotations, {onDelete: deleteBox});
                canvas.layer.batchDraw();
                api.postSetFrameBoxes({
                    source: state.source,
                    frame_key: fk,
                    boxes: state.annotations
                }).catch((err) => console.error('Failed to update selected box labels:', err));
            }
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
            state.predictionsByModel = {};
            renderPredictModelLegend();
            updateMediaTypeBadge();
            dom.slider.disabled = true;
            dom.status.innerText = 'No media in folder';
            ui.renderTimelineTicks([], new Set(), 0);
            updateJumpButtonsState();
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
            dom.workspacePathText.title = `media_source: ${info.media_dir}\nyolo: ${info.yolo_dir}`;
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
                btn.innerHTML = `<span><i class="fa-solid fa-star" style="color:#f1c40f; margin-right:6px;"></i>${escapeHtml(q.label)}</span><span class="ws-browse-tag" style="background:#333;color:#aaa;">Quick</span>`;
                btn.addEventListener('click', () => browseWorkspace(q.path));
                wsBrowseList.appendChild(btn);
            });
            (res.drives || []).forEach(d => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'ws-browse-item';
                btn.innerHTML = `<span><i class="fa-solid fa-hard-drive" style="color:#3498db; margin-right:6px;"></i>${escapeHtml(d.path)}</span><span class="ws-browse-tag" style="background:#333;color:#aaa;">${escapeHtml(d.type || 'Drive')}</span>`;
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
        wsBrowseList.innerHTML = `<div class="waiting-text" style="color:#e74c3c; padding:10px;">${escapeHtml(e.message)}</div>`;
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

// ========================================================
// 6C. PANEL DOCK / DRAWER LAYOUT & BACKGROUND JOB RECOVERY
// ========================================================
const leftControlsEl = document.getElementById('left-controls');
const btnCollapseLeft = document.getElementById('btn-collapse-left');
const btnExpandLeft = document.getElementById('btn-expand-left');
const rightDrawerEl = document.getElementById('right-action-panel');
const btnToggleDrawer = document.getElementById('btn-toggle-drawer');
const btnCloseDrawer = document.getElementById('btn-close-drawer');
const drawerToggleLabel = document.getElementById('drawer-toggle-label');
const drawerLiveDot = document.getElementById('drawer-live-dot');

const LAYOUT_PREF_KEY = 'hexss_labeler_layout_v1';

function saveLayoutPrefs() {
    try {
        localStorage.setItem(LAYOUT_PREF_KEY, JSON.stringify({
            rightOpen: rightDrawerEl ? !rightDrawerEl.classList.contains('collapsed') : false,
            leftCollapsed: leftControlsEl ? leftControlsEl.classList.contains('collapsed') : false,
            frameStep: getFrameStep(),
            playSpeed: parseInt(dom.playSpeed?.value || '5', 10) || 5,
        }));
    } catch (_) {}
}

function setRightDrawerOpen(open, persist = true) {
    if (!rightDrawerEl) return;
    rightDrawerEl.classList.toggle('collapsed', !open);
    document.body.classList.toggle('right-open', open);
    if (btnToggleDrawer) btnToggleDrawer.classList.toggle('active', open);
    if (persist) saveLayoutPrefs();
    if (state.autoFit) setTimeout(() => canvas.fitImageToStage(), 220);
}

function toggleRightDrawer() {
    if (!rightDrawerEl) return;
    setRightDrawerOpen(rightDrawerEl.classList.contains('collapsed'));
}

function setLeftPanelCollapsed(collapsed, persist = true) {
    if (!leftControlsEl) return;
    leftControlsEl.classList.toggle('collapsed', collapsed);
    document.body.classList.toggle('left-collapsed', collapsed);
    if (btnExpandLeft) btnExpandLeft.style.display = collapsed ? 'flex' : 'none';
    if (persist) saveLayoutPrefs();
    if (state.autoFit) setTimeout(() => canvas.fitImageToStage(), 220);
}

if (btnToggleDrawer) btnToggleDrawer.addEventListener('click', toggleRightDrawer);
if (btnCloseDrawer) btnCloseDrawer.addEventListener('click', () => setRightDrawerOpen(false));
if (btnCollapseLeft) btnCollapseLeft.addEventListener('click', () => setLeftPanelCollapsed(true));
if (btnExpandLeft) btnExpandLeft.addEventListener('click', () => setLeftPanelCollapsed(false));

try {
    const savedLayout = JSON.parse(localStorage.getItem(LAYOUT_PREF_KEY) || '{}');
    if (typeof savedLayout.rightOpen === 'boolean') setRightDrawerOpen(savedLayout.rightOpen, false);
    if (typeof savedLayout.leftCollapsed === 'boolean') setLeftPanelCollapsed(savedLayout.leftCollapsed, false);
    if (dom.frameStep && STEP_OPTIONS.includes(Number(savedLayout.frameStep))) {
        dom.frameStep.value = String(savedLayout.frameStep);
    }
    if (dom.playSpeed && [2, 5, 10, 15].includes(Number(savedLayout.playSpeed))) {
        dom.playSpeed.value = String(savedLayout.playSpeed);
    }
    syncFrameStepUI();
} catch (_) {}

function refreshDrawerBadgeFromDOM() {
    if (!drawerToggleLabel || !btnToggleDrawer) return;
    const expRunning = progressContainer && progressContainer.style.display !== 'none';
    const trnRunning = trainContainer && trainContainer.style.display !== 'none';
    const prdRunning = predictProgressContainer && predictProgressContainer.style.display !== 'none';

    if (trnRunning) {
        btnToggleDrawer.classList.add('job-busy');
        if (drawerLiveDot) drawerLiveDot.style.display = 'inline-block';
        drawerToggleLabel.textContent = `Training ${trainPercent?.innerText || ''}`;
    } else if (expRunning) {
        btnToggleDrawer.classList.add('job-busy');
        if (drawerLiveDot) drawerLiveDot.style.display = 'inline-block';
        drawerToggleLabel.textContent = `Export ${progressPercent?.innerText || ''}`;
    } else if (prdRunning) {
        btnToggleDrawer.classList.add('job-busy');
        if (drawerLiveDot) drawerLiveDot.style.display = 'inline-block';
        drawerToggleLabel.textContent = `Predict ${predictPercent?.innerText || ''}`;
    } else {
        btnToggleDrawer.classList.remove('job-busy');
        if (drawerLiveDot) drawerLiveDot.style.display = 'none';
        drawerToggleLabel.textContent = 'Pipeline';
    }
}
setInterval(refreshDrawerBadgeFromDOM, 450);

async function syncBackgroundJobsOnLoad() {
    try {
        const snap = await api.fetchJobsStatus();
        if (!snap || snap.status !== 'success') return;

        let anyRunning = false;

        const exp = snap.export_dataset || {};
        if (exp.folder_name && folderNameInput) {
            folderNameInput.value = stripTaskPrefix(exp.folder_name);
            updateExportPathHint();
        }
        if (exp.status === 'running') {
            anyRunning = true;
            setExportUIState('running');
            progressBar.style.width = `${exp.progress || 0}%`;
            progressPercent.innerText = `${Math.round(exp.progress || 0)}%`;
            statusText.innerText = exp.message || 'Running...';
            startExportStream(true);
        }

        const trn = snap.training || {};
        if (Array.isArray(trn.logs) && trn.logs.length > 0) {
            ingestTrainLogBatch(trn.logs, { reset: true });
        }
        updateTrainModalMetrics(trn);
        if (trn.status === 'running') {
            anyRunning = true;
            setTrainUIState('running');
            trainBar.style.width = `${trn.progress || 0}%`;
            trainPercent.innerText = `${Math.round(trn.progress || 0)}%`;
            if (trn.total_epochs > 0 && trn.remaining) {
                trainStatusText.innerText = `Ep: ${trn.epoch}/${trn.total_epochs} | ${trn.remaining.hours || 0}h ${trn.remaining.minutes || 0}m`;
            } else {
                trainStatusText.innerText = trn.message || 'Training...';
            }
            startTrainingStream(true);
        }

        const prd = snap.predict || {};
        if (prd.status === 'running') {
            anyRunning = true;
            setPredictUIState('running');
            if (predictBar) predictBar.style.width = `${prd.progress || 0}%`;
            if (predictPercent) predictPercent.innerText = `${Math.round(prd.progress || 0)}%`;
            if (predictStatusText) predictStatusText.innerText = prd.message || 'Predicting...';
            startPredictStream(prd.mode || 'all');
        }

        if (anyRunning) setRightDrawerOpen(true, false);
        refreshDrawerBadgeFromDOM();
    } catch (e) {
        console.error('Failed to sync background jobs:', e);
    }
}

async function init() {
    if (dom.btnAutoFit) {
        dom.btnAutoFit.classList.toggle('active', state.autoFit);
    }
    updateHistoryButtons();
    updatePredictButtons();
    updateJumpButtonsState();
    await loadWorkspaceInfo();
    await loadDetectionLabels();
    await loadPredictModels();
    await loadTrainingConfigFromServer(false);
    await refreshMediaSourceList();
    await syncBackgroundJobsOnLoad();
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
if (dom.btnCopyPrev) dom.btnCopyPrev.addEventListener('click', (e) => copyFromPreviousFrame(Boolean(e.shiftKey)));
if (dom.btnUndo) dom.btnUndo.addEventListener('click', undo);
if (dom.btnRedo) dom.btnRedo.addEventListener('click', redo);

if (dom.btnFirst) dom.btnFirst.addEventListener('click', () => {
    stopPlayback();
    goToFrame(0);
});
if (dom.btnPrev) dom.btnPrev.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.targetIndex - getFrameStep());
});
if (dom.btnNext) dom.btnNext.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.targetIndex + getFrameStep());
});
if (dom.btnLast) dom.btnLast.addEventListener('click', () => {
    stopPlayback();
    goToFrame(state.frameKeys.length - 1);
});
if (dom.btnPlay) dom.btnPlay.addEventListener('click', togglePlayback);
if (dom.playSpeed) dom.playSpeed.addEventListener('change', () => {
    saveLayoutPrefs();
    dom.playSpeed.blur();
    if (state.isPlaying) {
        stopPlayback();
        togglePlayback();
    }
});
if (dom.frameStep) dom.frameStep.addEventListener('change', () => {
    syncFrameStepUI();
    saveLayoutPrefs();
    dom.frameStep.blur();
});
if (dom.btnPrevLabeled) dom.btnPrevLabeled.addEventListener('click', () => {
    stopPlayback();
    jumpToLabeled(-1);
});
if (dom.btnNextLabeled) dom.btnNextLabeled.addEventListener('click', () => {
    stopPlayback();
    jumpToLabeled(1);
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
        if (!current || !state.lastPointerPosition) return;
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

window.addEventListener('mouseup', finishDrawing);

canvas.stage.on('wheel', (e) => {
    e.evt.preventDefault();
    const oldScale = canvas.stage.scaleX();
    const pointer = canvas.stage.getPointerPosition();
    if (!pointer) return;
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
    const hasOpenModal = Array.from(document.querySelectorAll('.modal-overlay'))
        .some(el => getComputedStyle(el).display !== 'none');
    if (hasOpenModal && e.key !== 'Escape') return;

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

    if (e.key === 'Tab') {
        e.preventDefault();
        toggleRightDrawer();
        return;
    }

    const lower = e.key.toLowerCase();
    if (lower === 'm') window.setTool('move');
    else if (lower === 'r') window.setTool('rect');
    else if (lower === 'f') canvas.fitImageToStage();
    else if (lower === 'c' && !e.ctrlKey && !e.metaKey) copyFromPreviousFrame(Boolean(e.shiftKey));
    else if (e.key === '[') cycleFrameStep(-1);
    else if (e.key === ']') cycleFrameStep(1);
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
        window.closeSettingsModal();
        window.closeTrainModal();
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
            if (e.altKey) jumpToLabeled(1);
            else if (e.shiftKey) jumpToUnlabeled(1);
            else goToFrame(state.targetIndex + getFrameStep());
        } else if (e.key === 'ArrowLeft' || lower === 'a') {
            e.preventDefault();
            stopPlayback();
            if (e.altKey) jumpToLabeled(-1);
            else if (e.shiftKey) jumpToUnlabeled(-1);
            else goToFrame(state.targetIndex - getFrameStep());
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
