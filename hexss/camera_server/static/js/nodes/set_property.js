window.App = window.App || {};
App.nodes = App.nodes || {};

App.nodes.PropComponent = class PropComponent extends Rete.Component {
    constructor() {
        super("Prop");
    }

    builder(node) {
        node.data.prop_name = node.data.prop_name || 'CAP_PROP_FRAME_WIDTH';
        if (node.data.prop_val === undefined || node.data.prop_val === null) {
            node.data.prop_val = node.data.prop_name === 'CAP_PROP_FOURCC' ? 'MJPG' : 0;
        }
        const hasCamWire = (node.inputs.get('cam')?.connections.length || 0) > 0;
        if (node.data.cam_id === undefined || hasCamWire) {
            node.data.cam_id = node.data.cam_id ?? null;
        }

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <select :value="propName" @change="changePropName" :title="propName">
                        <option v-for="p in propOptions" :key="p" :value="p">{{ p.replace('CAP_PROP_', '') }}</option>
                    </select>
                    <select :value="camId" @change="changeCam" title="Camera (Wire takes priority if connected)">
                        <option value="">From Wire</option>
                        <option v-for="c in cameras" :key="c.id" :value="String(c.id)">Cam {{ c.id }}: {{ c.name }}</option>
                    </select>
                    <input :type="isStringProp ? 'text' : 'number'"
                           :maxlength="isStringProp ? 4 : undefined"
                           :value="pVal"
                           @input="changeVal"
                           :placeholder="isStringProp ? 'MJPG' : 'Value'"
                           :class="{'input-invalid': isInvalid}"
                           style="text-align:center;" />
                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                const opts = App.COMMON_PROPS.includes(node.data.prop_name)
                    ? App.COMMON_PROPS
                    : [node.data.prop_name, ...App.COMMON_PROPS];
                return {
                    propName: node.data.prop_name,
                    propOptions: opts,
                    pVal: node.data.prop_val,
                    camId: node.data.cam_id !== undefined && node.data.cam_id !== null ? String(node.data.cam_id) : '',
                    cameras: App.state.camerasList,
                    isInvalid: false,
                    runStatus: '',
                    runMessage: ''
                };
            },
            computed: {
                isStringProp() {
                    return this.propName === 'CAP_PROP_FOURCC';
                }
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
                changePropName(e) {
                    this.propName = e.target.value;
                    this.putData('prop_name', this.propName);
                    if (this.propName === 'CAP_PROP_FOURCC' && typeof this.pVal !== 'string') {
                        this.pVal = 'MJPG';
                        this.putData('prop_val', 'MJPG');
                    }
                    App.profiles.autoSaveGraph();
                },
                changeCam(e) {
                    this.camId = e.target.value;
                    this.putData('cam_id', this.camId === '' ? null : parseInt(this.camId, 10));
                    App.profiles.autoSaveGraph();
                },
                changeVal(e) {
                    const raw = e.target.value;
                    if (this.isStringProp) {
                        const code = raw.trim();
                        this.pVal = raw;
                        if (code.length !== 4) {
                            this.isInvalid = true;
                            return;
                        }
                        this.isInvalid = false;
                        this.putData('prop_val', code);
                        App.profiles.autoSaveGraph();
                    } else {
                        const num = parseFloat(raw);
                        if (raw === '' || Number.isNaN(num)) {
                            this.isInvalid = true;
                            return;
                        }
                        this.isInvalid = false;
                        this.pVal = num;
                        this.putData('prop_val', num);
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
