window.App = window.App || {};

App.FLOW_ID = 'demo@0.1.0';
App.triggerSocket = new Rete.Socket('Trigger');
App.cameraSocket = new Rete.Socket('Camera Instance');
App.imageSocket = new Rete.Socket('Image');

App.COMMON_PROPS = [
    'CAP_PROP_FRAME_WIDTH',
    'CAP_PROP_FRAME_HEIGHT',
    'CAP_PROP_FOURCC',
    'CAP_PROP_FPS',
    'CAP_PROP_AUTO_EXPOSURE',
    'CAP_PROP_EXPOSURE',
    'CAP_PROP_BRIGHTNESS',
    'CAP_PROP_CONTRAST',
    'CAP_PROP_SATURATION',
    'CAP_PROP_GAIN',
    'CAP_PROP_AUTOFOCUS',
    'CAP_PROP_FOCUS',
    'CAP_PROP_ZOOM',
    'CAP_PROP_AUTO_WB',
    'CAP_PROP_WB_TEMPERATURE',
    'CAP_PROP_BUFFERSIZE'
];

App.EXTRA_CAMERA_PROPS = [
    'CAP_PROP_BRIGHTNESS',
    'CAP_PROP_CONTRAST',
    'CAP_PROP_SATURATION',
    'CAP_PROP_GAIN',
    'CAP_PROP_AUTOFOCUS',
    'CAP_PROP_FOCUS',
    'CAP_PROP_ZOOM',
    'CAP_PROP_AUTO_WB',
    'CAP_PROP_WB_TEMPERATURE',
    'CAP_PROP_BUFFERSIZE'
];

App.RESOLUTION_PRESETS = {
    '320x240': [320, 240],
    '640x480': [640, 480],
    '1280x720': [1280, 720],
    '1920x1080': [1920, 1080],
    '2560x1440': [2560, 1440],
    '3840x2160': [3840, 2160]
};

App.PREVIEW_PRESETS = {
    low: {w: 320, fps: 10, quality: 70},
    med: {w: 640, fps: 15, quality: 80},
    high: {w: 1280, fps: 30, quality: 85}
};

App.state = {
    editor: null,
    currentProfile: 'default',
    loadedProfile: null,
    startupProfile: 'default',
    isLoading: false,
    autoSaveTimeout: null,
    profileData: {
        version: 2,
        cameras: {},
        flow: {id: App.FLOW_ID, nodes: {}}
    },
    serverOS: '',
    camerasList: [],
    activeTab: 'flows',
    previewActive: false,
    previewPausedByVisibility: false,
    selectedCamTabId: null,
    camTabPreviewActive: false,
    undoStack: [],
    redoStack: [],
    isHistoryApplying: false,
    historyTimer: null,
    localRunIds: new Set()
};

App.MyControl = class MyControl extends Rete.Control {
    constructor(emitter, key, vueOptions) {
        super(key);
        this.component = vueOptions;
        this.props = {
            emitter,
            ikey: key,
            putData: (k, v) => this.putData(k, v),
            getData: (k) => this.getData(k)
        };
    }
};

App.showToast = function showToast(message, type = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => el.remove(), 3500);
};

App.setSaveStatus = function setSaveStatus(status) {
    const badge = document.getElementById('save-status');
    if (!badge) return;
    badge.className = `save-badge ${status}`;
    badge.textContent = status === 'saved' ? 'Saved' : status === 'saving' ? 'Saving...' : 'Save Error';
};

App.copyText = function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => App.showToast('Copied to clipboard', 'success'));
    } else {
        const ta = document.createElement('textarea');
        ta.value = text;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
        App.showToast('Copied to clipboard', 'success');
    }
};

App.getDefaultCamId = function getDefaultCamId() {
    const list = App.state.camerasList || [];
    const connected = list.find(c => c.connected);
    if (connected) return connected.id;
    return list.length > 0 ? list[0].id : 0;
};
