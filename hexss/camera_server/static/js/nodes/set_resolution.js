window.App = window.App || {};
App.nodes = App.nodes || {};

App.nodes.SetResolutionComponent = class SetResolutionComponent extends Rete.Component {
    constructor() {
        super("Set Resolution");
    }

    builder(node) {
        node.data.width = node.data.width ?? 1920;
        node.data.height = node.data.height ?? 1080;
        node.data.fourcc = node.data.fourcc !== undefined
            ? node.data.fourcc
            : (App.state.serverOS === 'Linux' ? 'MJPG' : '');
        node.data.fps = node.data.fps !== undefined ? node.data.fps : '';
        if (node.data.cam_id === undefined) {
            node.data.cam_id = null;
        }

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <select :value="camId" @change="changeCam" title="Camera (Wire takes priority if connected)">
                        <option value="">From Wire</option>
                        <option v-for="c in cameras" :key="c.id" :value="String(c.id)">Cam {{ c.id }}: {{ c.name }}</option>
                    </select>
                    <select :value="preset" @change="changePreset">
                        <option value="320x240">320 × 240</option>
                        <option value="640x480">640 × 480</option>
                        <option value="1280x720">1280 × 720</option>
                        <option value="1920x1080">1920 × 1080</option>
                        <option value="2560x1440">2560 × 1440</option>
                        <option value="3840x2160">3840 × 2160</option>
                        <option value="custom">Custom</option>
                    </select>
                    <div class="node-row">
                        <input type="number" min="1" :value="width" @input="changeW" :class="{'input-invalid': wInvalid}" placeholder="W">
                        <span>×</span>
                        <input type="number" min="1" :value="height" @input="changeH" :class="{'input-invalid': hInvalid}" placeholder="H">
                    </div>
                    <div class="node-row">
                        <select :value="fourcc" @change="changeFourcc" title="FOURCC">
                            <option value="MJPG">MJPG</option>
                            <option value="YUYV">YUYV</option>
                            <option value="">FOURCC: Auto</option>
                        </select>
                        <input type="number" min="1" step="any" :value="fps" @input="changeFps" placeholder="FPS" style="width:72px;">
                    </div>
                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                const key = `${node.data.width}x${node.data.height}`;
                return {
                    camId: node.data.cam_id !== null && node.data.cam_id !== '' ? String(node.data.cam_id) : '',
                    cameras: App.state.camerasList,
                    preset: App.RESOLUTION_PRESETS[key] ? key : 'custom',
                    width: node.data.width,
                    height: node.data.height,
                    fourcc: node.data.fourcc,
                    fps: node.data.fps,
                    wInvalid: false,
                    hInvalid: false,
                    runStatus: '',
                    runMessage: ''
                };
            },
            mounted() {
                window.addEventListener('camera-states-updated', this.syncCams);
            },
            beforeDestroy() {
                window.removeEventListener('camera-states-updated', this.syncCams);
            },
            methods: {
                syncCams() {
                    this.cameras = App.state.camerasList;
                },
                changeCam(e) {
                    this.camId = e.target.value;
                    this.putData('cam_id', this.camId === '' ? null : parseInt(this.camId, 10));
                    App.profiles.autoSaveGraph();
                },
                changePreset(e) {
                    this.preset = e.target.value;
                    if (App.RESOLUTION_PRESETS[this.preset]) {
                        const [w, h] = App.RESOLUTION_PRESETS[this.preset];
                        this.width = w;
                        this.height = h;
                        this.wInvalid = false;
                        this.hInvalid = false;
                        this.putData('width', w);
                        this.putData('height', h);
                        App.profiles.autoSaveGraph();
                    }
                },
                changeW(e) {
                    const v = parseInt(e.target.value, 10);
                    if (!e.target.value || Number.isNaN(v) || v <= 0) {
                        this.wInvalid = true;
                        return;
                    }
                    this.wInvalid = false;
                    this.width = v;
                    this.preset = App.RESOLUTION_PRESETS[`${v}x${this.height}`] ? `${v}x${this.height}` : 'custom';
                    this.putData('width', v);
                    App.profiles.autoSaveGraph();
                },
                changeH(e) {
                    const v = parseInt(e.target.value, 10);
                    if (!e.target.value || Number.isNaN(v) || v <= 0) {
                        this.hInvalid = true;
                        return;
                    }
                    this.hInvalid = false;
                    this.height = v;
                    this.preset = App.RESOLUTION_PRESETS[`${this.width}x${v}`] ? `${this.width}x${v}` : 'custom';
                    this.putData('height', v);
                    App.profiles.autoSaveGraph();
                },
                changeFourcc(e) {
                    this.fourcc = e.target.value;
                    this.putData('fourcc', this.fourcc);
                    App.profiles.autoSaveGraph();
                },
                changeFps(e) {
                    const raw = e.target.value;
                    this.fps = raw;
                    if (raw === '') {
                        this.putData('fps', '');
                        App.profiles.autoSaveGraph();
                        return;
                    }
                    const v = parseFloat(raw);
                    if (!Number.isNaN(v) && v > 0) {
                        this.putData('fps', v);
                        App.profiles.autoSaveGraph();
                    }
                }
            },
            props: ['putData']
        };

        return node
            .addInput(new Rete.Input('trigger_in', "Trigger In", App.triggerSocket, true))
            .addInput(new Rete.Input('cam', "Camera", App.cameraSocket))
            .addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket, false))
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl));
    }

    worker() {}
};
