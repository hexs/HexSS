export const state = {
    source: null,
    mediaType: null, // 'dir' | 'video'
    fps: 0,
    frameKeys: [],
    annotatedKeys: new Set(),
    labelNames: [],
    currentIndex: -1,
    targetIndex: 0,
    currentTool: 'move',
    isDrawing: false,
    isPanning: false,
    spacePanning: false,
    lastPointerPosition: null,
    newRect: null,
    startPos: null,
    annotations: {},
    predictions: [],
    predictionsByModel: {},
    showOtherModels: true,
    autoFit: true,
    isPlaying: false,
    playTimer: null,
    undoStack: [],
    redoStack: []
};

export let isFetching = false;
export function setFetching(val) { isFetching = val; }

export let abortController = null;
export function newAbortController() {
    if (abortController) abortController.abort();
    abortController = new AbortController();
    return abortController;
}
export function abortPendingFetch() {
    if (abortController) {
        abortController.abort();
        abortController = null;
    }
}

export const dom = {
    select: document.getElementById('mediaSelect'),
    mediaTypeBadge: document.getElementById('mediaTypeBadge'),
    workspacePathText: document.getElementById('workspacePathText'),
    btnWorkspace: document.getElementById('btn-workspace'),
    btnUpload: document.getElementById('btn-upload'),
    detectLabel: document.getElementById('detectLabel'),
    btnAddLabel: document.getElementById('btn-add-label'),
    labelChips: document.getElementById('labelChips'),
    slider: document.getElementById('frameSlider'),
    timelineTicks: document.getElementById('timelineTicks'),
    status: document.getElementById('frameStatus'),
    annotatedCounter: document.getElementById('annotatedCounter'),
    infoDisplay: document.getElementById('infoDisplay'),
    btnMove: document.getElementById('btn-move'),
    btnRect: document.getElementById('btn-rect'),
    btnFit: document.getElementById('btn-fit'),
    btnAutoFit: document.getElementById('btn-autofit'),
    btnCopyPrev: document.getElementById('btn-copy-prev'),
    btnUndo: document.getElementById('btn-undo'),
    btnRedo: document.getElementById('btn-redo'),
    btnFirst: document.getElementById('btn-first'),
    btnPrev: document.getElementById('btn-prev'),
    btnPlay: document.getElementById('btn-play'),
    playSpeed: document.getElementById('playSpeed'),
    frameStep: document.getElementById('frameStep'),
    btnNext: document.getElementById('btn-next'),
    btnLast: document.getElementById('btn-last'),
    btnPrevLabeled: document.getElementById('btn-prev-labeled'),
    btnNextLabeled: document.getElementById('btn-next-labeled'),
    btnPrevUnlabeled: document.getElementById('btn-prev-unlabeled'),
    btnNextUnlabeled: document.getElementById('btn-next-unlabeled'),
    btnToggleGrid: document.getElementById('btn-toggle-grid'),
    frameGridModal: document.getElementById('frame-grid-modal'),
    frameGridTitle: document.getElementById('frame-grid-title'),
    frameGridBody: document.getElementById('frame-grid-body'),
    // Context Menu
    ctxMenu: document.getElementById('context-menu'),
    ctxInputId: document.getElementById('ctx-box-id'),
    ctxSelectLabel: document.getElementById('ctx-label-select')
};
