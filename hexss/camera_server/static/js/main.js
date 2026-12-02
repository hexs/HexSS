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

        const isFixedNode = (n) => (
            n.name === 'Camera' ||
            (n.name === 'Reroute' && n.data?.kind === 'camera')
        );
        const movableNodes = editor.nodes.filter(n => !isFixedNode(n));
        if (movableNodes.length === 0) {
            this.zoomToFit();
            return;
        }

        this.pushSnapshot();

        const movableSet = new Set(movableNodes.map(n => String(n.id)));
        const nodeMap = new Map(movableNodes.map(n => [String(n.id), n]));
        const trigOut = new Map(movableNodes.map(n => [String(n.id), []]));
        const trigIn = new Map(movableNodes.map(n => [String(n.id), []]));
        const allOut = new Map(movableNodes.map(n => [String(n.id), []]));
        const allIn = new Map(movableNodes.map(n => [String(n.id), []]));

        const byPos = (a, b) => {
            const na = nodeMap.get(a);
            const nb = nodeMap.get(b);
            return (na.position[1] - nb.position[1]) || (na.position[0] - nb.position[0]);
        };

        movableNodes.forEach(n => {
            const fromId = String(n.id);
            n.outputs.forEach(out => {
                const isTrig = out.socket?.name === 'Trigger';
                out.connections.forEach(conn => {
                    const toId = String(conn.input.node.id);
                    if (toId === fromId || !movableSet.has(toId)) return;
                    if (!allOut.get(fromId).includes(toId)) {
                        allOut.get(fromId).push(toId);
                        allIn.get(toId).push(fromId);
                    }
                    if (isTrig && !trigOut.get(fromId).includes(toId)) {
                        trigOut.get(fromId).push(toId);
                        trigIn.get(toId).push(fromId);
                    }
                });
            });
        });

        trigOut.forEach(list => list.sort(byPos));
        allOut.forEach(list => list.sort(byPos));

        // Longest remaining Trigger path length (cycle-safe memoized DFS)
        const trigDepthMemo = new Map();
        const getTrigDepth = (id, visiting = new Set()) => {
            if (trigDepthMemo.has(id)) return trigDepthMemo.get(id);
            if (visiting.has(id)) return 0;
            visiting.add(id);
            let best = 0;
            for (const nxt of trigOut.get(id) || []) {
                best = Math.max(best, 1 + getTrigDepth(nxt, visiting));
            }
            visiting.delete(id);
            trigDepthMemo.set(id, best);
            return best;
        };

        // Group Trigger-participating nodes into weakly connected components sorted top-to-bottom
        const trigParticipants = movableNodes
            .map(n => String(n.id))
            .filter(id => {
                const n = nodeMap.get(id);
                return n.name === 'Trigger' || n.name === 'Start' ||
                    trigOut.get(id).length > 0 || trigIn.get(id).length > 0;
            });

        const compVisited = new Set();
        const trigComponents = [];
        for (const startId of trigParticipants) {
            if (compVisited.has(startId)) continue;
            const comp = [];
            const q = [startId];
            compVisited.add(startId);
            while (q.length > 0) {
                const cur = q.shift();
                comp.push(cur);
                for (const nb of [...(trigOut.get(cur) || []), ...(trigIn.get(cur) || [])]) {
                    if (!compVisited.has(nb)) {
                        compVisited.add(nb);
                        q.push(nb);
                    }
                }
            }
            let minY = Infinity, minX = Infinity;
            comp.forEach(id => {
                const n = nodeMap.get(id);
                minY = Math.min(minY, n.position[1]);
                minX = Math.min(minX, n.position[0]);
            });
            trigComponents.push({comp, minY, minX});
        }
        trigComponents.sort((a, b) => (a.minY - b.minY) || (a.minX - b.minX));

        // 1) Assign horizontal rows anchored on Trigger chains (longest Spine per component gets continuous row)
        const rowOf = new Map();
        let nextRow = 0;
        const placed = new Set();

        for (const {comp} of trigComponents) {
            while (true) {
                const remaining = comp.filter(id => !placed.has(id));
                if (remaining.length === 0) break;

                const zeroIn = remaining.filter(id =>
                    (trigIn.get(id) || []).every(p => !remaining.includes(p))
                );
                const pool = zeroIn.length > 0 ? zeroIn : remaining;
                pool.sort((a, b) => {
                    const na = nodeMap.get(a);
                    const nb = nodeMap.get(b);
                    const aEntry = (na.name === 'Trigger' || na.name === 'Start') ? 1 : 0;
                    const bEntry = (nb.name === 'Trigger' || nb.name === 'Start') ? 1 : 0;
                    if (aEntry !== bEntry) return bEntry - aEntry;
                    const diff = getTrigDepth(b) - getTrigDepth(a);
                    if (diff !== 0) return diff;
                    return byPos(a, b);
                });

                let cur = pool[0];
                const lane = [];
                const inLane = new Set();
                while (cur && !placed.has(cur) && !inLane.has(cur)) {
                    lane.push(cur);
                    inLane.add(cur);
                    const cands = (trigOut.get(cur) || []).filter(nxt => !placed.has(nxt) && !inLane.has(nxt));
                    if (cands.length === 0) break;
                    cands.sort((a, b) => (getTrigDepth(b) - getTrigDepth(a)) || byPos(a, b));
                    cur = cands[0];
                }

                const r = nextRow++;
                lane.forEach(id => {
                    rowOf.set(id, r);
                    placed.add(id);
                });
            }
        }

        // 2) Compute acyclic topological columns prioritizing Trigger flow while keeping Image wires left-to-right
        const dagEdges = [];
        const dfsState = new Map(); // 0=unvisited, 1=visiting, 2=done
        const orderedIds = [
            ...Array.from(placed),
            ...movableNodes.map(n => String(n.id)).filter(id => !placed.has(id)).sort(byPos)
        ];
        const visitCycleCheck = (u) => {
            dfsState.set(u, 1);
            // Visit Trigger edges first so back-edges are cut on non-trigger wires if mixed cycles exist
            const trigSet = new Set(trigOut.get(u) || []);
            const sortedTargets = [
                ...(trigOut.get(u) || []),
                ...(allOut.get(u) || []).filter(v => !trigSet.has(v))
            ];
            for (const v of sortedTargets) {
                const st = dfsState.get(v) || 0;
                if (st === 1) continue; // skip cycle back-edge
                dagEdges.push([u, v]);
                if (st === 0) visitCycleCheck(v);
            }
            dfsState.set(u, 2);
        };
        for (const id of orderedIds) {
            if ((dfsState.get(id) || 0) === 0) visitCycleCheck(id);
        }

        const colOf = new Map(movableNodes.map(n => [String(n.id), 0]));
        for (let iter = 0; iter < movableNodes.length; iter++) {
            let changed = false;
            for (const [u, v] of dagEdges) {
                const nextCol = colOf.get(u) + 1;
                if (colOf.get(v) < nextCol) {
                    colOf.set(v, nextCol);
                    changed = true;
                }
            }
            if (!changed) break;
        }

        // Pull merging Trigger secondary lanes right so they sit close to their merge point
        const maxColAll = Math.max(0, ...Array.from(colOf.values()));
        for (let r = 1; r < nextRow; r++) {
            const rowNodes = Array.from(rowOf.entries())
                .filter(([, rv]) => rv === r)
                .map(([id]) => id)
                .sort((a, b) => colOf.get(b) - colOf.get(a));
            if (rowNodes.length === 0) continue;
            const tail = rowNodes[0];
            const outTargets = trigOut.get(tail) || [];
            if (outTargets.length > 0) {
                const minTargetCol = Math.min(...outTargets.map(t => colOf.get(t) ?? maxColAll));
                const shift = minTargetCol - 1 - colOf.get(tail);
                if (shift > 0) {
                    rowNodes.forEach(id => {
                        const candidate = colOf.get(id) + shift;
                        const maxAllowed = Math.min(
                            ...(allOut.get(id) || []).map(v => (colOf.get(v) ?? maxColAll) - 1),
                            candidate
                        );
                        colOf.set(id, Math.max(colOf.get(id), maxAllowed));
                    });
                }
            }
        }

        // 3) Place remaining movable non-Trigger nodes (Image consumers / standalones)
        const remainingMovable = movableNodes
            .map(n => String(n.id))
            .filter(id => !placed.has(id))
            .sort((a, b) => (colOf.get(a) - colOf.get(b)) || byPos(a, b));

        const occupied = new Set();
        rowOf.forEach((r, id) => occupied.add(`${r}:${colOf.get(id)}`));

        for (const id of remainingMovable) {
            const c = colOf.get(id);
            const preds = allIn.get(id) || [];
            let chosenRow = null;
            for (const p of preds) {
                if (rowOf.has(p)) {
                    const candidateR = rowOf.get(p);
                    if (!occupied.has(`${candidateR}:${c}`)) {
                        chosenRow = candidateR;
                        break;
                    }
                }
            }
            if (chosenRow === null) chosenRow = nextRow++;
            while (occupied.has(`${chosenRow}:${c}`)) chosenRow++;
            nextRow = Math.max(nextRow, chosenRow + 1);
            rowOf.set(id, chosenRow);
            occupied.add(`${chosenRow}:${c}`);
            placed.add(id);
        }

        // Ensure strict uniqueness of (row, col) even on edge-case overlaps
        const seenCells = new Set();
        for (const n of movableNodes) {
            const id = String(n.id);
            let r = rowOf.get(id) ?? 0;
            const c = colOf.get(id) ?? 0;
            while (seenCells.has(`${r}:${c}`)) r++;
            seenCells.add(`${r}:${c}`);
            rowOf.set(id, r);
        }

        // 4) Compute dynamic column X and row Y positions with generous vertical spacing for expanded nodes
        const viewMetrics = new Map();
        let triggerSocketOffset = null;
        const zoom = editor.view?.area?.transform?.k || 1;
        movableNodes.forEach(n => {
            const id = String(n.id);
            const view = editor.view.nodes.get(n);
            const el = view?.el;
            const w = el?.offsetWidth || (n.name === 'Reroute' ? 48 : 215);
            const rawH = el?.offsetHeight || (n.name === 'Reroute' ? 26 : 210);
            const hasPill = Boolean(el?.querySelector('.node-status-pill'));
            const pillReserve = (n.name !== 'Reroute' && n.name !== 'Start' && !hasPill) ? 46 : 0;
            const repeatReserve = (n.name === 'Trigger' && !n.data?.repeat) ? 24 : 0;
            viewMetrics.set(id, {w, rawH, projectedH: rawH + pillReserve + repeatReserve});

            if (triggerSocketOffset === null && n.name !== 'Reroute' && el) {
                const sockEl = el.querySelector('.input .socket.trigger') || el.querySelector('.output .socket.trigger');
                if (sockEl) {
                    const nr = el.getBoundingClientRect();
                    const sr = sockEl.getBoundingClientRect();
                    if (nr.height > 0 && sr.height > 0) {
                        triggerSocketOffset = (sr.top + sr.height / 2 - nr.top) / zoom;
                    }
                }
            }
        });
        if (triggerSocketOffset === null || !Number.isFinite(triggerSocketOffset)) {
            triggerSocketOffset = 52;
        }

        const fixedRects = editor.nodes
            .filter(isFixedNode)
            .map(n => {
                const el = editor.view.nodes.get(n)?.el;
                const w = el?.offsetWidth || (n.name === 'Reroute' ? 48 : 215);
                const h = el?.offsetHeight || (n.name === 'Reroute' ? 26 : 225);
                return {
                    left: n.position[0],
                    top: n.position[1],
                    right: n.position[0] + w,
                    bottom: n.position[1] + h
                };
            });

        const maxCol = Math.max(0, ...Array.from(colOf.values()));
        const maxRow = Math.max(0, ...Array.from(rowOf.values()));

        const colWidth = [];
        for (let c = 0; c <= maxCol; c++) {
            let maxW = 48;
            colOf.forEach((cv, id) => {
                if (cv === c) maxW = Math.max(maxW, viewMetrics.get(id)?.w || 215);
            });
            colWidth.push(maxW);
        }
        const colX = [80];
        for (let c = 0; c < maxCol; c++) {
            const gap = colWidth[c] <= 60 ? 60 : 95;
            colX.push(colX[c] + colWidth[c] + gap);
        }

        const ROW_GAP = 85;
        const rowHeight = [];
        for (let r = 0; r <= maxRow; r++) {
            let maxH = 0;
            rowOf.forEach((rv, id) => {
                if (rv === r) maxH = Math.max(maxH, viewMetrics.get(id)?.projectedH || 210);
            });
            rowHeight.push(Math.max(120, maxH));
        }

        const rowTop = [];
        for (let r = 0; r <= maxRow; r++) {
            let candidateY = r === 0 ? 80 : rowTop[r - 1] + rowHeight[r - 1] + ROW_GAP;
            const rowNodes = Array.from(rowOf.entries()).filter(([, rv]) => rv === r).map(([id]) => id);
            // Push row down only if a node on this row would actually overlap a stationary Camera node
            let adjusted = true;
            while (adjusted) {
                adjusted = false;
                for (const id of rowNodes) {
                    const c = colOf.get(id) ?? 0;
                    const m = viewMetrics.get(id);
                    const nLeft = colX[c];
                    const nRight = nLeft + (m?.w || 215);
                    const nBottom = candidateY + (rowHeight[r]);
                    for (const fr of fixedRects) {
                        const xOverlap = nLeft < fr.right + 25 && nRight > fr.left - 25;
                        const yOverlap = candidateY < fr.bottom + 40 && nBottom > fr.top - 40;
                        if (xOverlap && yOverlap) {
                            candidateY = Math.round(fr.bottom + 55);
                            adjusted = true;
                            break;
                        }
                    }
                    if (adjusted) break;
                }
            }
            rowTop.push(candidateY);
        }

        movableNodes.forEach(n => {
            const id = String(n.id);
            const c = colOf.get(id) ?? 0;
            const r = rowOf.get(id) ?? 0;
            const m = viewMetrics.get(id);
            const x = n.name === 'Reroute'
                ? Math.round(colX[c] + Math.max(0, (colWidth[c] - (m?.w || 48)) / 2))
                : colX[c];
            const y = n.name === 'Reroute'
                ? Math.round(rowTop[r] + triggerSocketOffset - (m?.rawH || 26) / 2)
                : rowTop[r];
            n.position = [x, y];
            const view = editor.view.nodes.get(n);
            if (view) view.update();
        });

        editor.nodes.forEach(n => editor.view.updateConnections({node: n}));
        editor.view.connections.forEach((connView, conn) => {
            App.wires.updateConnectionView(editor, conn, true);
        });
        this.refreshWireHighlights();
        this.zoomToFit();
        App.profiles.autoSaveGraph();
        this.pushSnapshot();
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
        "Crop": new App.nodes.CropComponent(),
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
