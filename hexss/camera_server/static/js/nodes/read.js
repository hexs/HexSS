window.App = window.App || {};
App.nodes = App.nodes || {};

App.countOutputName = function countOutputName(name) {
    const editor = App.state.editor;
    if (!editor) return 0;
    return editor.nodes.filter(n => n.name === 'Read' && (n.data.output_name || '').trim() === name).length;
};

App.nodes.ReadComponent = class ReadComponent extends Rete.Component {
    constructor() {
        super("Read");
    }

    builder(node) {
        node.data.output_name = node.data.output_name || 'img1';
        node.data.fresh = node.data.fresh !== undefined ? Boolean(node.data.fresh) : true;
        node.data.timeout_ms = node.data.timeout_ms ?? 2000;
        if (node.data.cam_id === undefined) {
            node.data.cam_id = null;
        }

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <b>Output Name</b>
                    <input type="text" placeholder="Output Name" @input="change" :value="val"
                           :class="{'input-invalid': !val.trim() || isDuplicate}" style="text-align:center;">
                    <div v-if="isDuplicate" class="dup-warn">⚠ Duplicate output name</div>
                    <select :value="camId" @change="changeCam" title="Camera (Wire takes priority if connected)">
                        <option value="">From Wire</option>
                        <option v-for="c in cameras" :key="c.id" :value="String(c.id)">Cam {{ c.id }}: {{ c.name }}</option>
                    </select>
                    <div class="node-row">
                        <label class="node-check" title="Wait for a fresh frame captured after latest settings change">
                            <input type="checkbox" :checked="fresh" @change="toggleFresh"> Fresh
                        </label>
                        <input v-if="fresh" type="number" min="100" step="100" :value="timeoutMs" @input="changeTimeout"
                               style="width:58px; margin-top:0;" title="Fresh frame timeout (ms)">
                        <span v-if="fresh" style="font-size:10px;">ms</span>
                    </div>
                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                return {
                    val: node.data.output_name,
                    fresh: node.data.fresh,
                    timeoutMs: node.data.timeout_ms,
                    camId: node.data.cam_id !== undefined && node.data.cam_id !== null ? String(node.data.cam_id) : '',
                    cameras: App.state.camerasList,
                    isDuplicate: false,
                    runStatus: '',
                    runMessage: ''
                };
            },
            mounted() {
                this.checkDuplicate();
                window.addEventListener('camera-states-updated', this.syncCams);
            },
            beforeDestroy() {
                window.removeEventListener('camera-states-updated', this.syncCams);
            },
            methods: {
                checkDuplicate() {
                    this.isDuplicate = this.val.trim() !== '' && App.countOutputName(this.val.trim()) > 1;
                },
                syncCams() {
                    this.cameras = App.state.camerasList;
                },
                change(e) {
                    this.val = e.target.value;
                    this.putData('output_name', this.val);
                    this.checkDuplicate();
                    window.dispatchEvent(new CustomEvent('image-wires-updated'));
                    App.profiles.autoSaveGraph();
                },
                changeCam(e) {
                    this.camId = e.target.value;
                    this.putData('cam_id', this.camId === '' ? null : parseInt(this.camId, 10));
                    App.profiles.autoSaveGraph();
                },
                toggleFresh(e) {
                    this.fresh = e.target.checked;
                    this.putData('fresh', this.fresh);
                    App.profiles.autoSaveGraph();
                },
                changeTimeout(e) {
                    const v = parseInt(e.target.value, 10);
                    if (!Number.isNaN(v) && v >= 100) {
                        this.timeoutMs = v;
                        this.putData('timeout_ms', v);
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
            .addOutput(new Rete.Output('img_out', "Img Out", App.imageSocket))
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl));
    }

    worker() {}
};
