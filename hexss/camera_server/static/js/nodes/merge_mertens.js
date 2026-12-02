window.App = window.App || {};
App.nodes = App.nodes || {};

App.nodes.MergeMertensComponent = class MergeMertensComponent extends Rete.Component {
    constructor() {
        super("Merge Mertens");
    }

    builder(node) {
        node.data.output_name = node.data.output_name || 'merged1';
        node.data.input_names = node.data.input_names ?? '';
        node.data.align_images = Boolean(node.data.align_images);

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <b>Output Name</b>
                    <input type="text" placeholder="Output Name" :value="outName" @input="changeOutName"
                           :class="{'input-invalid': !outName.trim()}" style="text-align:center;">

                    <div class="node-row" style="justify-content:space-between; margin-top:6px;">
                        <b style="font-size:11px;">Input Images</b>
                        <button class="btn-mini" @click="fillFromReads" title="Auto-fill from all Read nodes in flow"
                                style="padding:2px 6px; font-size:10px;">
                            Use all Read
                        </button>
                    </div>

                    <div v-if="wiredNames.length > 0" class="node-status-pill" style="color:#fed7aa; margin-top:4px;">
                        🔗 {{ wiredNames.length }} wired: {{ wiredNames.join(', ') }}
                    </div>

                    <input type="text"
                           :value="inputNames"
                           @input="changeInputNames"
                           :placeholder="wiredNames.length ? 'Extra names (optional)' : 'img1, img2, ...'"
                           title="Comma-separated output names (optional when wired to Images In)">

                    <div class="node-row">
                        <label class="node-check" title="Run cv2.createAlignMTB() before MergeMertens">
                            <input type="checkbox" :checked="alignImages" @change="toggleAlign"> align_images (MTB)
                        </label>
                    </div>

                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                return {
                    outName: node.data.output_name,
                    inputNames: node.data.input_names,
                    alignImages: node.data.align_images,
                    wiredNames: [],
                    runStatus: '',
                    runMessage: ''
                };
            },
            mounted() {
                this.syncWiredNames();
                window.addEventListener('image-wires-updated', this.syncWiredNames);
            },
            beforeDestroy() {
                window.removeEventListener('image-wires-updated', this.syncWiredNames);
            },
            methods: {
                syncWiredNames() {
                    const imgIn = node.inputs.get('images');
                    if (!imgIn) {
                        this.wiredNames = [];
                        return;
                    }
                    const names = [];
                    const visited = new Set();
                    const walk = (srcNode) => {
                        if (!srcNode) return;
                        if (srcNode.name === 'Reroute') {
                            if (visited.has(srcNode.id)) return;
                            visited.add(srcNode.id);
                            const rIn = srcNode.inputs.get('in');
                            if (rIn) {
                                rIn.connections.forEach(rc => walk(rc.output?.node));
                            }
                            return;
                        }
                        const prefix = srcNode.name === 'Merge Mertens' ? 'merged' : 'img';
                        const n = (srcNode.data?.output_name || `${prefix}_${srcNode.id}`).trim();
                        if (n && !names.includes(n)) names.push(n);
                    };
                    imgIn.connections.forEach(c => walk(c.output?.node));
                    this.wiredNames = names;
                },
                changeOutName(e) {
                    this.outName = e.target.value;
                    this.putData('output_name', this.outName);
                    App.profiles.autoSaveGraph();
                },
                changeInputNames(e) {
                    this.inputNames = e.target.value;
                    this.putData('input_names', this.inputNames);
                    App.profiles.autoSaveGraph();
                },
                toggleAlign(e) {
                    this.alignImages = e.target.checked;
                    this.putData('align_images', this.alignImages);
                    App.profiles.autoSaveGraph();
                },
                fillFromReads() {
                    const editor = App.state.editor;
                    if (!editor) return;
                    const names = [];
                    editor.nodes
                        .filter(n => n.name === 'Read')
                        .forEach(n => {
                            const name = (n.data?.output_name || `img_${n.id}`).trim();
                            if (name && !names.includes(name)) names.push(name);
                        });
                    if (names.length === 0) {
                        App.showToast('No Read nodes found in flow', 'warn');
                        return;
                    }
                    this.inputNames = names.join(', ');
                    this.putData('input_names', this.inputNames);
                    App.profiles.autoSaveGraph();
                }
            },
            props: ['putData']
        };

        return node
            .addInput(new Rete.Input('trigger_in', "Trigger In", App.triggerSocket, true))
            .addInput(new Rete.Input('images', "Images In", App.imageSocket, true))
            .addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket, false))
            .addOutput(new Rete.Output('img_out', "Img Out", App.imageSocket))
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl));
    }

    worker() {}
};
