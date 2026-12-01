window.App = window.App || {};

App.switchTab = function switchTab(tab) {
    const st = App.state;
    if (st.activeTab === tab) return;
    if (st.activeTab === 'flows' && st.previewActive) App.preview.stop();
    if (st.activeTab === 'cameras' && st.camTabPreviewActive) App.camerasPanel.stopPreview();

    st.activeTab = tab;
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === tab);
    });
    document.querySelectorAll('.tab-view').forEach(view => {
        view.classList.toggle('active', view.id === `view-${tab}`);
    });

    if (tab === 'flows' && st.editor) {
        setTimeout(() => st.editor.view.resize(), 50);
    } else if (tab === 'cameras') {
        App.camerasPanel.renderLists();
        App.camerasPanel.loadFormFromProfile();
    } else if (tab === 'api') {
        App.apiPanel.render();
    }
};

App.filterProperties = function filterProperties(query) {
    const q = (query || '').trim().toLowerCase();
    document.querySelectorAll('#prop-palette .drag-item').forEach(el => {
        el.style.display = el.textContent.toLowerCase().includes(q) ? '' : 'none';
    });
};

// --- Canvas Utilities: Undo/Redo, Auto-Arrange, Zoom-to-Fit ---
App.canvasTools = {
    pushSnapshot() {
        const st = App.state;
        if (!st.editor || st.isLoading || st.isHistoryApplying) return;
        const snap = JSON.stringify(st.editor.toJSON());
        if (st.undoStack.length > 0 && st.undoStack[st.undoStack.length - 1] === snap) return;
        st.undoStack.push(snap);
        if (st.undoStack.length > 40) st.undoStack.shift();
        st.redoStack = [];
    },

    scheduleSnapshot() {
        const st = App.state;
        clearTimeout(st.historyTimer);
        st.historyTimer = setTimeout(() => this.pushSnapshot(), 250);
    },

    async _applySnapshot(snapStr) {
        const st = App.state;
        if (!st.editor || !snapStr) return;
        st.isHistoryApplying = true;
        try {
            const parsed = JSON.parse(snapStr);
            st.editor.clear();
            await st.editor.fromJSON(parsed);
            App.profiles.autoSaveGraph();
        } finally {
            st.isHistoryApplying = false;
        }
    },

    async undo() {
        const st = App.state;
        if (st.undoStack.length <= 1) {
            App.showToast('Nothing to undo', 'info');
            return;
        }
        const current = st.undoStack.pop();
        st.redoStack.push(current);
        await this._applySnapshot(st.undoStack[st.undoStack.length - 1]);
    },

    async redo() {
        const st = App.state;
        if (st.redoStack.length === 0) {
            App.showToast('Nothing to redo', 'info');
            return;
        }
        const next = st.redoStack.pop();
        st.undoStack.push(next);
        await this._applySnapshot(next);
    },

    autoArrange() {
        const editor = App.state.editor;
        if (!editor || editor.nodes.length === 0) return;

        const nodeMap = new Map(editor.nodes.map(n => [String(n.id), n]));
        const indegree = new Map(editor.nodes.map(n => [String(n.id), 0]));
        const children = new Map(editor.nodes.map(n => [String(n.id), []]));

        editor.nodes.forEach(n => {
            n.outputs.forEach(out => {
                out.connections.forEach(conn => {
                    const targetId = String(conn.input.node.id);
                    if (targetId !== String(n.id)) {
                        children.get(String(n.id)).push(targetId);
                        indegree.set(targetId, (indegree.get(targetId) || 0) + 1);
                    }
                });
            });
        });

        const roots = editor.nodes
            .filter(n => indegree.get(String(n.id)) === 0)
            .map(n => String(n.id));
        if (roots.length === 0) roots.push(String(editor.nodes[0].id));

        const level = new Map();
        const queue = [];
        roots.forEach(r => {
            level.set(r, 0);
            queue.push(r);
        });

        while (queue.length > 0) {
            const curr = queue.shift();
            const d = level.get(curr) || 0;
            for (const nxt of children.get(curr) || []) {
                if (!level.has(nxt) || level.get(nxt) < d + 1) {
                    level.set(nxt, d + 1);
                    queue.push(nxt);
                }
            }
        }
        editor.nodes.forEach(n => {
            const id = String(n.id);
            if (!level.has(id)) level.set(id, 0);
        });

        const cols = new Map();
        for (const [id, col] of level.entries()) {
            if (!cols.has(col)) cols.set(col, []);
            cols.get(col).push(nodeMap.get(id));
        }

        const X_GAP = 310;
        const Y_GAP = 270;
        for (const [col, nodes] of cols.entries()) {
            nodes.forEach((n, rowIdx) => {
                n.position = [80 + col * X_GAP, 80 + rowIdx * Y_GAP];
                const view = editor.view.nodes.get(n);
                if (view) view.update();
            });
        }
        editor.view.updateConnections({node: editor.nodes[0]});
        editor.nodes.forEach(n => editor.view.updateConnections({node: n}));
        this.zoomToFit();
        App.profiles.autoSaveGraph();
    },

    zoomToFit() {
        const editor = App.state.editor;
        if (!editor || editor.nodes.length === 0) return;
        const container = document.querySelector('#rete');
        if (!container) return;

        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        editor.nodes.forEach(n => {
            const view = editor.view.nodes.get(n);
            const w = view?.el?.offsetWidth || 230;
            const h = view?.el?.offsetHeight || 180;
            minX = Math.min(minX, n.position[0]);
            minY = Math.min(minY, n.position[1]);
            maxX = Math.max(maxX, n.position[0] + w);
            maxY = Math.max(maxY, n.position[1] + h);
        });

        const pad = 60;
        const rect = container.getBoundingClientRect();
        const spanW = Math.max(100, maxX - minX + pad * 2);
        const spanH = Math.max(100, maxY - minY + pad * 2);
        const k = Math.min(1.1, Math.max(0.35, Math.min(rect.width / spanW, rect.height / spanH)));
        const tx = (rect.width - (minX + maxX) * k) / 2;
        const ty = (rect.height - (minY + maxY) * k) / 2;

        editor.view.area.zoom(k, 0, 0);
        editor.view.area.translate(tx, ty);
    },

    deleteSelected() {
        const editor = App.state.editor;
        if (!editor) return;
        [...editor.selected.list].forEach(node => editor.removeNode(node));
    },

    toggleCamWires() {
        const reteEl = document.getElementById('rete');
        const btn = document.getElementById('btn-dim-cam-wires');
        if (!reteEl) return;
        const dimmed = reteEl.classList.toggle('dim-cam-wires');
        if (btn) {
            btn.textContent = dimmed ? '👁 Cam Wires: Dim' : '👁 Cam Wires';
            btn.classList.toggle('btn-stop', dimmed);
        }
    },

    async splitConnectionWithReroute(connection, mouseEvent) {
        const editor = App.state.editor;
        const comp = editor && editor.components.get('Reroute');
        if (!editor || !comp || !connection || !connection.output || !connection.input) return;

        const sockName = connection.output.socket.name;
        const kind = sockName === 'Camera Instance'
            ? 'camera'
            : sockName === 'Image'
                ? 'image'
                : 'trigger';

        const container = document.querySelector('#rete');
        const rect = container.getBoundingClientRect();
        const {x: tx, y: ty, k: zoom} = editor.view.area.transform;
        const cx = (mouseEvent.clientX - rect.left - tx) / zoom;
        const cy = (mouseEvent.clientY - rect.top - ty) / zoom;

        const oldOutput = connection.output;
        const oldInput = connection.input;
        editor.removeConnection(connection);

        const reroute = await comp.createNode({kind});
        reroute.position = [cx - 24, cy - 13];
        editor.addNode(reroute);

        editor.connect(oldOutput, reroute.inputs.get('in'));
        editor.connect(reroute.outputs.get('out'), oldInput);
    },

    dissolveReroute(node) {
        const editor = App.state.editor;
        if (!editor || !node || node.name !== 'Reroute') return;
        const inConns = [...(node.inputs.get('in')?.connections || [])];
        const outConns = [...(node.outputs.get('out')?.connections || [])];
        const pairs = [];
        inConns.forEach(ic => {
            outConns.forEach(oc => {
                if (ic.output && oc.input) pairs.push([ic.output, oc.input]);
            });
        });
        editor.removeNode(node);
        pairs.forEach(([outPort, inPort]) => {
            try {
                editor.connect(outPort, inPort);
            } catch (_) {}
        });
    },

    refreshWireHighlights() {
        const editor = App.state.editor;
        if (!editor || !editor.view || !editor.view.connections) return;
        const selectedSet = new Set(editor.selected.list);
        editor.view.connections.forEach((connView, conn) => {
            if (!connView || !connView.el) return;
            const active = selectedSet.has(conn.output?.node) || selectedSet.has(conn.input?.node);
            connView.el.setAttribute('data-highlight', active ? '1' : '0');
        });
    }
};

function setupSSE() {
    if (typeof EventSource === 'undefined') return;
    try {
        const es = new EventSource('/api/events');
        es.addEventListener('camera_state', (ev) => {
            try {
                const payload = JSON.parse(ev.data);
                const cid = payload.cam_id;
                const existing = App.state.camerasList.find(c => String(c.id) === String(cid));
                if (existing) {
                    existing.connected = Boolean(payload.connected);
                    existing.state = payload.connected ? payload : null;
                    App.camerasPanel.renderLists();
                    window.dispatchEvent(new CustomEvent('camera-states-updated'));
                } else {
                    App.camerasPanel.pollStates();
                }
            } catch (_) {}
        });
        es.addEventListener('run_start', (ev) => {
            try {
                const p = JSON.parse(ev.data);
                if (App.state.localRunIds.has(p.run_id)) return;
                App.log.beginLiveRun(p.run_id, p.trigger_executed, p.profile);
            } catch (_) {}
        });
        es.addEventListener('step_start', (ev) => {
            try {
                const p = JSON.parse(ev.data);
                if (App.state.localRunIds.has(p.run_id)) return;
                App.log.handleStepStart(p);
            } catch (_) {}
        });
        es.addEventListener('step_done', (ev) => {
            try {
                const p = JSON.parse(ev.data);
                if (App.state.localRunIds.has(p.run_id)) return;
                App.log.handleStepDone(p.run_id, p);
            } catch (_) {}
        });
        es.addEventListener('flow_executed', (ev) => {
            try {
                const p = JSON.parse(ev.data);
                if (App.state.localRunIds.has(p.run_id)) return;
                if (p.run_id) {
                    App.log.finishLiveRun(p.run_id, p);
                } else {
                    App.log.appendExecutionLog(p.trigger_executed, p);
                }
            } catch (_) {}
        });
        es.addEventListener('outputs_cleared', () => App.log.renderOutputsEmpty());
        es.addEventListener('output_deleted', (ev) => {
            try {
                const p = JSON.parse(ev.data);
                if (p.name) App.log.removeOutputItem(p.name);
            } catch (_) {}
        });
        es.addEventListener('logs_cleared', () => App.log.renderLogsEmpty());
    } catch (_) {
        // fallback polling remains active
    }
}

async function initSystem() {
    const data = await App.api.getSystemInfo();
    App.state.serverOS = data.os || '';
    App.state.camerasList = data.cameras || [];
    App.state.startupProfile = data.startup_profile || 'default';

    // Populate camera-tab property dropdown and OS exposure hint
    const singlePropSel = document.getElementById('cam-single-prop-name');
    if (singlePropSel) {
        App.COMMON_PROPS.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p;
            opt.textContent = p;
            singlePropSel.appendChild(opt);
        });
    }
    const hintBox = document.getElementById('os-exposure-hint');
    if (hintBox) {
        hintBox.textContent = App.state.serverOS === 'Linux'
            ? 'Linux (V4L2): CAP_PROP_AUTO_EXPOSURE usually 1 = manual, 3 = auto (depends on camera driver)'
            : 'Windows (DirectShow): CAP_PROP_AUTO_EXPOSURE usually 0.25 = manual, 0.75 = auto; EXPOSURE is often negative (e.g. -6)';
    }

    const extraContainer = document.getElementById('cam-extra-props-grid');
    if (extraContainer) {
        App.EXTRA_CAMERA_PROPS.forEach(pname => {
            const field = document.createElement('div');
            field.className = 'form-field';
            const label = document.createElement('label');
            label.textContent = pname.replace('CAP_PROP_', '');
            const inp = document.createElement('input');
            inp.type = 'number';
            inp.step = 'any';
            inp.className = 'form-input extra-prop-input';
            inp.dataset.propName = pname;
            inp.placeholder = 'Unchanged';
            inp.addEventListener('change', () => App.camerasPanel.syncFormToProfile());
            field.append(label, inp);
            extraContainer.appendChild(field);
        });
    }

    const profiles = data.profiles || ['default'];
    const preferred = data.last_profile && profiles.includes(data.last_profile)
        ? data.last_profile
        : profiles[0];
    App.state.currentProfile = preferred;
    await App.profiles.updateDropdown();
    App.camerasPanel.renderLists();

    const components = {
        "Trigger": new App.nodes.TriggerComponent(),
        "Set Resolution": new App.nodes.SetResolutionComponent(),
        "Prop": new App.nodes.PropComponent(),
        "Read": new App.nodes.ReadComponent(),
        "Delay": new App.nodes.DelayComponent(),
        "Merge Mertens": new App.nodes.MergeMertensComponent(),
        "Reroute": new App.nodes.RerouteComponent(),
        "Start": new App.nodes.StartComponent(),
        "Camera": new App.nodes.CameraComponent()
    };

    const editor = new Rete.NodeEditor(App.FLOW_ID, document.querySelector('#rete'));
    App.state.editor = editor;
    editor.use(ConnectionPlugin.default || ConnectionPlugin);
    editor.use(VueRenderPlugin.default || VueRenderPlugin);
    Object.values(components).forEach(c => editor.register(c));

    App.wires.attach(editor);

    editor.on('nodeselected click connectioncreated connectionremoved', () => {
        requestAnimationFrame(() => App.canvasTools.refreshWireHighlights());
    });

    // Keep connection wires aligned whenever a node's height/width changes dynamically
    const resizeObserver = typeof ResizeObserver !== 'undefined'
        ? (() => {
            const nodeByEl = new WeakMap();
            const pendingRaf = new Set();
            const obs = new ResizeObserver((entries) => {
                for (const entry of entries) {
                    const node = nodeByEl.get(entry.target);
                    if (!node || pendingRaf.has(node.id)) continue;
                    pendingRaf.add(node.id);
                    requestAnimationFrame(() => {
                        pendingRaf.delete(node.id);
                        if (editor.nodes.includes(node)) {
                            editor.view.updateConnections({node});
                        }
                    });
                }
            });
            obs._nodeByEl = nodeByEl;
            return obs;
        })()
        : null;

    editor.on('rendernode', ({el, node}) => {
        if (resizeObserver) {
            resizeObserver._nodeByEl.set(el, node);
            resizeObserver.observe(el);
        }
        if (node.name === 'Reroute') {
            const applyRerouteStyle = () => {
                const nodeEl = el.querySelector('.node') || el;
                nodeEl.classList.add(`reroute-${node.data.kind || 'trigger'}`);
                nodeEl.title = 'Drag to arrange wire · Double-click to remove';
            };
            applyRerouteStyle();
            requestAnimationFrame(applyRerouteStyle);
            if (!el.dataset.rerouteDissolveBound) {
                el.dataset.rerouteDissolveBound = '1';
                el.addEventListener('dblclick', (e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    App.canvasTools.dissolveReroute(node);
                });
            }
        }
    });

    editor.on('noderemoved', (node) => {
        if (resizeObserver) {
            const view = editor.view.nodes.get(node);
            if (view && view.el) resizeObserver.unobserve(view.el);
        }
    });

    await App.profiles.loadProfileData(App.state.currentProfile);
    App.canvasTools.pushSnapshot();
    await Promise.all([App.log.loadExistingOutputs(), App.log.loadExistingLogs()]);

    // Drag & Drop from Sidebar
    document.addEventListener('dragstart', (e) => {
        if (e.target.classList.contains('drag-item')) {
            e.dataTransfer.setData('node_type', e.target.dataset.type);
            if (e.target.dataset.camId) e.dataTransfer.setData('cam_id', e.target.dataset.camId);
            if (e.target.dataset.camName) e.dataTransfer.setData('cam_name', e.target.dataset.camName);
            if (e.target.dataset.name) e.dataTransfer.setData('prop_name', e.target.dataset.name);
        }
    });

    const container = document.querySelector('#rete');
    container.addEventListener('dragover', e => e.preventDefault());
    container.addEventListener('drop', async e => {
        e.preventDefault();
        const nodeType = e.dataTransfer.getData('node_type');
        if (!nodeType || !components[nodeType]) return;

        let node;
        if (nodeType === 'Camera') {
            const rawId = e.dataTransfer.getData('cam_id');
            const camId = rawId !== '' ? parseInt(rawId, 10) : App.getDefaultCamId();
            node = await components[nodeType].createNode({
                cam_id: camId,
                cam_name: e.dataTransfer.getData('cam_name') || `Camera ${camId}`
            });
        } else if (nodeType === 'Prop') {
            const propName = e.dataTransfer.getData('prop_name') || 'CAP_PROP_FRAME_WIDTH';
            node = await components[nodeType].createNode({
                prop_name: propName,
                prop_val: propName === 'CAP_PROP_FOURCC' ? 'MJPG' : 0,
                cam_id: null
            });
        } else {
            node = await components[nodeType].createNode();
        }
        const rect = container.getBoundingClientRect();
        const {x: tx, y: ty, k: zoom} = editor.view.area.transform;
        node.position = [(e.clientX - rect.left - tx) / zoom, (e.clientY - rect.top - ty) / zoom];
        editor.addNode(node);
    });

    editor.on('nodecreated noderemoved connectioncreated connectionremoved nodetranslated', () => {
        App.profiles.autoSaveGraph();
        App.canvasTools.scheduleSnapshot();
    });
    editor.on('connectioncreated connectionremoved', () => {
        window.dispatchEvent(new CustomEvent('image-wires-updated'));
    });

    document.addEventListener('keydown', (e) => {
        if (App.state.activeTab !== 'flows') return;
        const tag = e.target.tagName;
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') {
            e.preventDefault();
            if (e.shiftKey) App.canvasTools.redo();
            else App.canvasTools.undo();
        } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') {
            e.preventDefault();
            App.canvasTools.redo();
        } else if (e.key === 'Delete' || e.key === 'Backspace') {
            App.canvasTools.deleteSelected();
        }
    });

    setupSSE();
    setInterval(() => {
        if (document.visibilityState === 'visible') {
            App.camerasPanel.pollStates();
        }
    }, 4000);

    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            if (App.state.previewActive) {
                App.state.previewPausedByVisibility = true;
                App.preview.stop();
            }
            if (App.state.camTabPreviewActive) App.camerasPanel.stopPreview();
        } else if (document.visibilityState === 'visible') {
            App.camerasPanel.pollStates();
            if (App.state.previewPausedByVisibility && App.state.activeTab === 'flows') {
                App.state.previewPausedByVisibility = false;
                App.preview.start();
            }
        }
    });
}

initSystem().catch((err) => {
    console.error('initSystem failed:', err);
    if (App && App.showToast) {
        App.showToast(`Init failed: ${err.message}`, 'error');
    }
});
