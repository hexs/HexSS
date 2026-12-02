window.App = window.App || {};
App.nodes = App.nodes || {};

App.nodes.DelayComponent = class DelayComponent extends Rete.Component {
    constructor() {
        super("Delay");
    }

    builder(node) {
        node.data.delay_ms = node.data.delay_ms !== undefined && node.data.delay_ms !== null
            ? node.data.delay_ms
            : 100;

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <b>Delay (ms)</b>
                    <input type="number" min="0" :value="dVal" @input="changeVal" :class="{'input-invalid': isInvalid}" />
                    <div v-if="runMessage" :class="['node-status-pill', runStatus]">{{ runMessage }}</div>
                </div>
            `,
            data() {
                return {dVal: node.data.delay_ms, isInvalid: false, runStatus: '', runMessage: ''};
            },
            methods: {
                changeVal(e) {
                    const raw = e.target.value;
                    const num = parseFloat(raw);
                    if (raw === '' || Number.isNaN(num) || num < 0) {
                        this.isInvalid = true;
                        return;
                    }
                    this.isInvalid = false;
                    this.dVal = num;
                    this.putData('delay_ms', num);
                    App.profiles.autoSaveGraph();
                }
            },
            props: ['putData']
        };

        return node
            .addInput(new Rete.Input('trigger_in', "Trigger In", App.triggerSocket, true))
            .addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket, false))
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl));
    }

    worker() {}
};
