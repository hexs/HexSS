window.App = window.App || {};
App.nodes = App.nodes || {};

App.countTriggerName = function countTriggerName(name) {
    const editor = App.state.editor;
    if (!editor) return 0;
    return editor.nodes.filter(n => n.name === 'Trigger' && (n.data.trigger_name || '') === name).length;
};

App.nodes.TriggerComponent = class TriggerComponent extends Rete.Component {
    constructor() {
        super("Trigger");
    }

    builder(node) {
        node.data.trigger_name = node.data.trigger_name || 'trigger1';
        node.data.repeat = Boolean(node.data.repeat);
        node.data.interval_ms = node.data.interval_ms ?? 100;
        node.data.run_on_startup = Boolean(node.data.run_on_startup);

        const ctrl = {
            template: `
                <div class="node-ctrl" @pointerdown.stop @mousedown.stop>
                    <input type="text" placeholder="Trigger Name" @input="changeName" :value="tName"
                           :class="{'input-invalid': !tName.trim() || isDuplicate}" style="text-align:center;">
                    <div v-if="isDuplicate" class="dup-warn">⚠ Duplicate trigger name</div>

                    <div class="node-row">
                        <label class="node-check">
                            <input type="checkbox" :checked="repeat" @change="toggleRepeat"> Repeat
                        </label>
                        <input v-if="repeat" type="number" min="0" :value="intervalMs" @input="changeInterval"
                               :class="{'input-invalid': intervalInvalid}" style="width:72px; margin-top:0;" title="Interval (ms)">
                        <span v-if="repeat" style="font-size:11px;">ms</span>
                    </div>

                    <div class="node-row">
                        <label class="node-check">
                            <input type="checkbox" :checked="runOnStartup" @change="toggleStartup"> Run on startup
                        </label>
                    </div>

                    <div class="node-row">
                        <button class="node-btn" @click="runTrigger"
                                :style="{ backgroundColor: isRunning ? '#fbbf24' : '#2563eb', color: isRunning ? '#111' : '#fff', flex: 1 }">
                            {{ isRunning ? '⏹ Stop' : '▶ Run' }}
                        </button>
                        <button class="node-btn" @click="copyUrl" title="Copy Trigger API URL"
                                style="backgroundColor: rgba(255,255,255,0.2); color: #fff; width: auto; padding: 7px 9px;">
                            📋
                        </button>
                    </div>

                    <div v-if="lastSummary" :class="['node-status-pill', lastStatus]">{{ lastSummary }}</div>
                </div>
            `,
            data() {
                return {
                    tName: node.data.trigger_name,
                    nodeId: node.id,
                    repeat: node.data.repeat,
                    intervalMs: node.data.interval_ms,
                    intervalInvalid: false,
                    runOnStartup: node.data.run_on_startup,
                    isRunning: false,
                    activeRunId: null,
                    abortController: null,
                    lastSummary: '',
                    lastStatus: '',
                    isDuplicate: false
                };
            },
            mounted() {
                const trigIn = node.inputs.get('trigger_in');
                if (trigIn && trigIn.connections.length > 0 && !this.repeat) {
                    this.repeat = true;
                    this.putData('repeat', true);
                }
                this.checkDuplicate();
            },
            beforeDestroy() {
                this.isRunning = false;
            },
            methods: {
                checkDuplicate() {
                    this.isDuplicate = this.tName.trim() !== '' && App.countTriggerName(this.tName.trim()) > 1;
                },
                changeName(e) {
                    this.tName = e.target.value;
                    this.putData('trigger_name', this.tName);
                    this.checkDuplicate();
                    App.profiles.autoSaveGraph();
                },
                toggleRepeat(e) {
                    this.repeat = e.target.checked;
                    this.putData('repeat', this.repeat);
                    App.profiles.autoSaveGraph();
                },
                toggleStartup(e) {
                    this.runOnStartup = e.target.checked;
                    this.putData('run_on_startup', this.runOnStartup);
                    App.profiles.autoSaveGraph();
                },
                changeInterval(e) {
                    const v = parseFloat(e.target.value);
                    if (e.target.value === '' || Number.isNaN(v) || v < 0) {
                        this.intervalInvalid = true;
                        return;
                    }
                    this.intervalInvalid = false;
                    this.intervalMs = v;
                    this.putData('interval_ms', v);
                    App.profiles.autoSaveGraph();
                },
                copyUrl() {
                    const url = `${window.location.origin}/api/execute_trigger/${encodeURIComponent(App.state.currentProfile)}/${encodeURIComponent(this.tName)}`;
                    App.copyText(url);
                },
                async runTrigger() {
                    if (this.isRunning) {
                        this.isRunning = false;
                        if (this.activeRunId) {
                            App.api.stopTrigger(this.activeRunId).catch(() => {});
                        }
                        if (this.abortController) {
                            this.abortController.abort();
                        }
                        return;
                    }
                    if (!this.tName.trim()) {
                        App.showToast('Trigger name cannot be empty', 'warn');
                        return;
                    }
                    await App.profiles.autoSaveGraph(true);
                    const hasLegacyLoop = (node.inputs.get('trigger_in')?.connections.length || 0) > 0;
                    this.isRunning = true;
                    if (this.repeat || hasLegacyLoop) {
                        await this.loopExecute();
                    } else {
                        try {
                            await this.executeOnce();
                        } finally {
                            this.isRunning = false;
                        }
                    }
                },
                async loopExecute() {
                    while (this.isRunning) {
                        const ok = await this.executeOnce();
                        if (!ok || !this.isRunning) {
                            this.isRunning = false;
                            break;
                        }
                        await new Promise(r => setTimeout(r, Math.max(0, this.intervalMs || 0)));
                    }
                },
                async executeOnce() {
                    const runId = `ui_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
                    this.activeRunId = runId;
                    this.abortController = new AbortController();
                    App.state.localRunIds.add(runId);
                    this.lastStatus = 'active';
                    this.lastSummary = '⏳ Running...';

                    try {
                        let finalData = null;
                        await App.api.executeTriggerStream(
                            App.state.currentProfile,
                            this.tName,
                            runId,
                            (ev) => {
                                if (ev.event === 'run_start') {
                                    App.log.beginLiveRun(runId, this.tName);
                                } else if (ev.event === 'step_start') {
                                    App.log.handleStepStart(ev);
                                    this.lastSummary = `⏳ ${ev.type}...`;
                                } else if (ev.event === 'step_done') {
                                    App.log.handleStepDone(runId, ev);
                                } else if (ev.event === 'run_done') {
                                    finalData = ev;
                                }
                            },
                            this.abortController.signal
                        );

                        if (finalData) {
                            const summary = App.log.finishLiveRun(runId, finalData);
                            this.lastStatus = summary.status;
                            this.lastSummary = summary.label;
                            App.camerasPanel.pollStates();
                            return !finalData.has_error && !finalData.cancelled;
                        }
                        return true;
                    } catch (e) {
                        if (e.name === 'AbortError') {
                            this.lastStatus = 'warn';
                            this.lastSummary = '⏹ Stopped';
                            return false;
                        }
                        this.lastStatus = 'error';
                        this.lastSummary = `✗ ${e.message}`;
                        App.showToast(`Trigger failed: ${e.message}`, 'error');
                        return false;
                    } finally {
                        this.activeRunId = null;
                        this.abortController = null;
                        setTimeout(() => App.state.localRunIds.delete(runId), 3000);
                    }
                }
            },
            props: ['putData']
        };

        return node
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl))
            .addInput(new Rete.Input('trigger_in', "Loop In", App.triggerSocket))
            .addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket));
    }

    worker() {}
};
