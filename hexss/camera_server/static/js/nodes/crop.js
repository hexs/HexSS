window.App = window.App || {};
App.nodes = App.nodes || {};

App.CROP_FORMATS = [
    {value: 'xyxy', label: 'xyxy (x1, y1, x2, y2)'},
    {value: 'xywh', label: 'xywh (xc, yc, w, h)'},
    {value: 'x1y1wh', label: 'x1y1wh (x1, y1, w, h)'},
    {value: 'xyxyn', label: 'xyxyn (x1, y1, x2, y2 norm)'},
    {value: 'xywhn', label: 'xywhn (xc, yc, w, h norm)'},
    {value: 'x1y1whn', label: 'x1y1whn (x1, y1, w, h norm)'}
];

App.parseCropBoxText = function parseCropBoxText(raw) {
    const cleaned = String(raw || '').trim().replace(/^\[|\]$/g, '').replace(/^\(|\)$/g, '');
    const parts = cleaned.split(/[\s,;]+/).filter(Boolean);
    if (parts.length !== 4) return null;
    const nums = parts.map(Number);
    if (nums.some(n => !Number.isFinite(n))) return null;
    return nums;
};

App.nodes.CropComponent = class CropComponent extends Rete.Component {
    constructor() {
        super("Crop");
    }

    builder(node) {
        node.data.output_name = node.data.output_name || 'crop1';
        node.data.input_name = node.data.input_name ?? 'img1';
        node.data.crop_format = node.data.crop_format || 'xywhn';
        node.data.crop_box = node.data.crop_box ?? '[0.5, 0.5, 0.5, 0.5]';

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <b>Output Name</b>
                    <input type="text" placeholder="Output Name" :value="outName" @input="changeOutName"
                           :class="{'input-invalid': !outName.trim()}" style="text-align:center;">

                    <b style="display:block; margin-top:6px;">Input Image</b>
                    <div v-if="wiredName" class="node-status-pill" style="color:#fed7aa; margin-top:4px;">
                        🔗 Wired: {{ wiredName }}
                    </div>
                    <input v-else type="text" placeholder="e.g. img1" :value="inName" @input="changeInName"
                           :class="{'input-invalid': !inName.trim()}" style="text-align:center;">

                    <b style="display:block; margin-top:6px;">Format</b>
                    <select :value="cropFormat" @change="changeFormat">
                        <option v-for="f in formats" :key="f.value" :value="f.value">{{ f.label }}</option>
                    </select>

                    <b style="display:block; margin-top:6px;">Box</b>
                    <input type="text" :value="cropBox" @input="changeBox"
                           :placeholder="boxPlaceholder"
                           :class="{'input-invalid': boxInvalid}"
                           title="Enter 4 numbers, e.g. [0.4, 0.6, 0.25, 0.25]">

                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                return {
                    outName: node.data.output_name,
                    inName: node.data.input_name,
                    cropFormat: node.data.crop_format,
                    cropBox: typeof node.data.crop_box === 'string'
                        ? node.data.crop_box
                        : JSON.stringify(node.data.crop_box),
                    formats: App.CROP_FORMATS,
                    wiredName: '',
                    boxInvalid: false,
                    runStatus: '',
                    runMessage: ''
                };
            },
            computed: {
                boxPlaceholder() {
                    return this.cropFormat.endsWith('n')
                        ? '[0.4, 0.6, 0.25, 0.25]'
                        : '[100, 100, 400, 400]';
                }
            },
            mounted() {
                this.syncWired();
                window.addEventListener('image-wires-updated', this.syncWired);
            },
            beforeDestroy() {
                window.removeEventListener('image-wires-updated', this.syncWired);
            },
            methods: {
                syncWired() {
                    const imgIn = node.inputs.get('img_in');
                    if (!imgIn || imgIn.connections.length === 0) {
                        this.wiredName = '';
                        return;
                    }
                    let curr = imgIn.connections[0].output?.node;
                    const visited = new Set();
                    while (curr && curr.name === 'Reroute' && !visited.has(curr.id)) {
                        visited.add(curr.id);
                        curr = curr.inputs.get('in')?.connections?.[0]?.output?.node;
                    }
                    if (!curr) {
                        this.wiredName = '';
                        return;
                    }
                    const prefix = curr.name === 'Merge Mertens' ? 'merged' : (curr.name === 'Crop' ? 'crop' : 'img');
                    this.wiredName = (curr.data?.output_name || `${prefix}_${curr.id}`).trim();
                },
                changeOutName(e) {
                    this.outName = e.target.value;
                    this.putData('output_name', this.outName);
                    window.dispatchEvent(new CustomEvent('image-wires-updated'));
                    App.profiles.autoSaveGraph();
                },
                changeInName(e) {
                    this.inName = e.target.value;
                    this.putData('input_name', this.inName);
                    App.profiles.autoSaveGraph();
                },
                changeFormat(e) {
                    this.cropFormat = e.target.value;
                    this.putData('crop_format', this.cropFormat);
                    App.profiles.autoSaveGraph();
                },
                changeBox(e) {
                    this.cropBox = e.target.value;
                    const parsed = App.parseCropBoxText(this.cropBox);
                    if (!parsed) {
                        this.boxInvalid = true;
                        return;
                    }
                    this.boxInvalid = false;
                    this.putData('crop_box', this.cropBox);
                    App.profiles.autoSaveGraph();
                }
            },
            props: ['putData']
        };

        return node
            .addInput(new Rete.Input('trigger_in', "Trigger In", App.triggerSocket, true))
            .addInput(new Rete.Input('img_in', "Img In", App.imageSocket))
            .addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket, false))
            .addOutput(new Rete.Output('img_out', "Img Out", App.imageSocket))
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl));
    }

    worker() {}
};
