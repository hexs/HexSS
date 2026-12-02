window.App = window.App || {};
App.nodes = App.nodes || {};

// Legacy v1 components kept registered so old profiles open and run seamlessly.
App.nodes.StartComponent = class StartComponent extends Rete.Component {
    constructor() {
        super("Start");
    }

    builder(node) {
        return node.addOutput(new Rete.Output('trigger_out', "Trigger Out", App.triggerSocket, false));
    }

    worker() {}
};

App.nodes.CameraComponent = class CameraComponent extends Rete.Component {
    constructor() {
        super("Camera");
    }

    builder(node) {
        node.data.cam_id = node.data.cam_id ?? App.getDefaultCamId();
        node.data.cam_name = node.data.cam_name || `Camera ${node.data.cam_id}`;
        const ctrl = {
            template: `
                <div class="node-ctrl" style="text-align:center;" @pointerdown.stop @mousedown.stop>
                    <select :value="String(id)" @change="changeCam" title="Select Camera">
                        <option v-for="c in cameras" :key="c.id" :value="String(c.id)">
                            Cam {{ c.id }}: {{ c.name }}{{ c.connected ? ' 🟢' : '' }}
                        </option>
                        <option v-if="!hasCurrentInList" :value="String(id)">
                            Cam {{ id }}: {{ name }}
                        </option>
                    </select>
                    <div :style="{ color: isConnected ? '#bbf7d0' : '#fecaca', background: 'rgba(0,0,0,0.2)', padding: '4px 6px', borderRadius: '4px', fontSize: '11px', margin: '8px 0', fontWeight: 'bold' }">
                        {{ isConnected ? '🟢 Connected' : '🔴 Disconnected' }}
                        <div v-if="isConnected && stateText" style="font-weight:normal; margin-top:2px;">{{ stateText }}</div>
                    </div>
                    <button class="node-btn" @click="toggleConnect"
                            :style="{ backgroundColor: isConnected ? '#ef4444' : '#047857', color: '#fff' }">
                        {{ isConnected ? 'Disconnect' : 'Connect' }}
                    </button>
                </div>
            `,
            data() {
                return {
                    id: node.data.cam_id,
                    name: node.data.cam_name,
                    cameras: App.state.camerasList || [],
                    isConnected: false,
                    stateText: ''
                };
            },
            computed: {
                hasCurrentInList() {
                    return this.cameras.some(c => String(c.id) === String(this.id));
                }
            },
            mounted() {
                this.syncState();
                window.addEventListener('camera-states-updated', this.syncState);
            },
            beforeDestroy() {
                window.removeEventListener('camera-states-updated', this.syncState);
            },
            methods: {
                syncState() {
                    this.cameras = App.state.camerasList || [];
                    const cam = this.cameras.find(c => String(c.id) === String(this.id));
                    if (cam) {
                        this.name = cam.name;
                        this.isConnected = Boolean(cam.connected);
                        if (cam.state) {
                            this.stateText = `${cam.state.width}×${cam.state.height} · ${cam.state.fourcc || '-'}`;
                        } else {
                            this.stateText = '';
                        }
                    } else {
                        this.isConnected = false;
                        this.stateText = '';
                    }
                },
                changeCam(e) {
                    const newId = parseInt(e.target.value, 10);
                    const cam = this.cameras.find(c => String(c.id) === String(newId));
                    this.id = newId;
                    this.name = cam ? cam.name : `Camera ${newId}`;
                    this.putData('cam_id', this.id);
                    this.putData('cam_name', this.name);
                    this.syncState();
                    App.profiles.autoSaveGraph();
                },
                async toggleConnect() {
                    try {
                        if (this.isConnected) {
                            await App.api.disconnectCamera(this.id);
                        } else {
                            await App.api.connectCamera(this.id);
                        }
                        await App.camerasPanel.pollStates();
                    } catch (e) {
                        App.showToast(`Camera ${this.id}: ${e.message}`, 'error');
                    }
                }
            },
            props: ['putData']
        };
        return node
            .addControl(new App.MyControl(this.editor, 'ctrl', ctrl))
            .addOutput(new Rete.Output('cam', "Cam Out", App.cameraSocket));
    }

    worker() {}
};
