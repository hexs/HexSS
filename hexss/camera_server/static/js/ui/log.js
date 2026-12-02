window.App = window.App || {};

App.log = {
    clearAllNodeRunStatus() {
        const editor = App.state.editor;
        if (!editor) return;
        editor.nodes.forEach(node => this.setNodeRunStatus(node.id, '', ''));
    },

    setNodeRunStatus(nodeId, status, tooltip) {
        const editor = App.state.editor;
        if (!editor) return;
        const node = editor.nodes.find(n => String(n.id) === String(nodeId));
        if (!node) return;
        const view = editor.view.nodes.get(node);
        if (view && view.el) {
            const el = view.el.querySelector('.node') || view.el;
            el.classList.remove('run-active', 'run-ok', 'run-warn', 'run-error');
            if (status) {
                el.classList.add(`run-${status}`);
                el.title = tooltip || '';
            } else {
                el.title = '';
            }
        }
        const ctrl = node.controls.get('ctrl');
        if (ctrl && ctrl.vueContext && 'runStatus' in ctrl.vueContext) {
            ctrl.vueContext.runStatus = status || '';
            ctrl.vueContext.runMessage = tooltip || '';
            if (typeof ctrl.vueContext.$nextTick === 'function') {
                ctrl.vueContext.$nextTick(() => {
                    requestAnimationFrame(() => {
                        if (editor.nodes.includes(node)) {
                            editor.view.updateConnections({node});
                        }
                    });
                });
            }
        }
    },

    updateOutputsPanel(images, imagesMeta) {
        const resultDiv = document.getElementById('image-results');
        if (!resultDiv || !images) return;
        const entries = Object.entries(images);
        if (entries.length === 0) return;

        const emptyHint = resultDiv.querySelector('.empty-hint');
        if (emptyHint) emptyHint.remove();

        for (const [name, src] of entries) {
            const meta = (imagesMeta && imagesMeta[name]) || {};
            const safeSelector = CSS.escape(name);
            let item = resultDiv.querySelector(`.output-item[data-output-name="${safeSelector}"]`);
            if (!item) {
                item = document.createElement('div');
                item.className = 'output-item';
                item.dataset.outputName = name;

                const head = document.createElement('div');
                head.className = 'output-item-head';

                const title = document.createElement('h4');
                title.textContent = name;

                const right = document.createElement('div');
                right.className = 'output-head-right';

                const metaEl = document.createElement('span');
                metaEl.className = 'output-meta';

                const delBtn = document.createElement('button');
                delBtn.className = 'output-del-btn';
                delBtn.title = `Remove ${name}`;
                delBtn.textContent = '✕';
                delBtn.addEventListener('click', () => this.deleteSingleOutput(name));

                right.appendChild(metaEl);
                right.appendChild(delBtn);

                head.appendChild(title);
                head.appendChild(right);

                const img = document.createElement('img');
                img.className = 'output-img';
                img.title = 'Click to open full resolution';
                img.addEventListener('click', () => {
                    window.open(`/api/output/${encodeURIComponent(name)}?t=${Date.now()}`, '_blank');
                });

                item.appendChild(head);
                item.appendChild(img);
                resultDiv.appendChild(item);
            }

            const img = item.querySelector('img.output-img');
            img.src = src;
            const metaEl = item.querySelector('.output-meta');
            const ts = meta.time ? new Date(meta.time * 1000).toLocaleTimeString() : new Date().toLocaleTimeString();
            const dim = meta.width && meta.height ? `${meta.width}×${meta.height} · ` : '';
            metaEl.textContent = `${dim}${ts}`;
        }
    },

    removeOutputItem(name) {
        const resultDiv = document.getElementById('image-results');
        if (!resultDiv) return;
        const item = resultDiv.querySelector(`.output-item[data-output-name="${CSS.escape(name)}"]`);
        if (item) item.remove();
        if (!resultDiv.querySelector('.output-item')) {
            resultDiv.innerHTML = '<div class="empty-hint">Run a trigger with Read node to view images</div>';
        }
    },

    renderOutputsEmpty() {
        const resultDiv = document.getElementById('image-results');
        if (resultDiv) {
            resultDiv.innerHTML = '<div class="empty-hint">Run a trigger with Read node to view images</div>';
        }
    },

    async deleteSingleOutput(name) {
        try {
            await App.api.deleteOutput(name);
            this.removeOutputItem(name);
        } catch (e) {
            App.showToast(`Delete output failed: ${e.message}`, 'error');
        }
    },

    async clearOutputs() {
        try {
            await App.api.clearOutputs();
            this.renderOutputsEmpty();
        } catch (e) {
            App.showToast(`Clear outputs failed: ${e.message}`, 'error');
        }
    },

    async loadExistingOutputs() {
        try {
            const data = await App.api.getOutputs();
            const outputs = data.outputs || {};
            const names = Object.keys(outputs);
            if (names.length === 0) return;

            const images = {};
            for (const name of names) {
                const meta = outputs[name] || {};
                const ts = Math.floor((meta.time || Date.now() / 1000) * 1000);
                images[name] = `/api/output/${encodeURIComponent(name)}?w=480&quality=80&t=${ts}`;
            }
            this.updateOutputsPanel(images, outputs);
        } catch (_) {
            // ignore initial load errors
        }
    },

    _buildLogEntry(triggerName, durationLabel, options = {}) {
        const {runId = null, time = null, profile = null} = options;
        const entry = document.createElement('div');
        entry.className = 'log-entry';
        if (runId) entry.dataset.runId = runId;

        const head = document.createElement('div');
        head.className = 'log-entry-head';
        const timeStr = time ? new Date(time * 1000).toLocaleTimeString() : new Date().toLocaleTimeString();
        const profPrefix = profile && profile !== App.state.currentProfile ? `[${profile}] ` : '';
        const left = document.createElement('span');
        left.textContent = `[${timeStr}] ${profPrefix}${triggerName}`;
        const right = document.createElement('span');
        right.className = 'log-entry-dur';
        right.textContent = durationLabel;
        head.appendChild(left);
        head.appendChild(right);
        entry.appendChild(head);
        return entry;
    },

    _createLogEntry(triggerName, durationLabel, options = {}) {
        const logEl = document.getElementById('execution-log');
        if (!logEl) return null;
        const emptyHint = logEl.querySelector('.empty-hint');
        if (emptyHint) emptyHint.remove();

        const entry = this._buildLogEntry(triggerName, durationLabel, options);
        logEl.prepend(entry);
        while (logEl.children.length > 50) {
            logEl.lastChild.remove();
        }
        return entry;
    },

    _appendStepLine(entry, s) {
        if (!entry) return;
        const line = document.createElement('div');
        line.className = `log-step ${s.status}`;
        const icon = s.status === 'ok' ? '✓' : s.status === 'warn' ? '⚠' : '✗';
        line.textContent = `${icon} [${s.type}#${s.node_id}] ${s.message} (${s.ms}ms)`;
        entry.appendChild(line);
    },

    beginLiveRun(runId, triggerName, profile = null) {
        if (!profile || profile === App.state.currentProfile) {
            this.clearAllNodeRunStatus();
        }
        this._createLogEntry(triggerName, '⏳ Running...', {runId, profile});
    },

    handleStepStart(ev) {
        if (ev.profile && ev.profile !== App.state.currentProfile) return;
        const d = ev.data || {};
        let label = '⏳ Running...';
        if (ev.type === 'Delay') {
            label = `⏳ Delay ${d.delay_ms ?? 100} ms...`;
        } else if (ev.type === 'Read') {
            label = `⏳ Reading ${d.output_name || 'frame'}...`;
        } else if (ev.type === 'Prop') {
            label = `⏳ Setting ${(d.prop_name || '').replace('CAP_PROP_', '')}...`;
        } else if (ev.type === 'Set Resolution') {
            label = `⏳ Setting ${d.width || ''}×${d.height || ''}...`;
        } else if (ev.type === 'Merge Mertens') {
            label = `⏳ Merging ${d.output_name || 'HDR'}...`;
        } else if (ev.type === 'Crop') {
            label = `⏳ Cropping ${d.output_name || 'crop'}...`;
        }
        this.setNodeRunStatus(ev.node_id, 'active', label);
    },

    handleStepDone(runId, ev) {
        const s = ev.step;
        if (!s) return;
        if (!ev.profile || ev.profile === App.state.currentProfile) {
            const icon = s.status === 'ok' ? '✓' : s.status === 'warn' ? '⚠' : '✗';
            this.setNodeRunStatus(s.node_id, s.status, `${icon} ${s.message} (${s.ms}ms)`);
        }

        if (ev.output_name && ev.image) {
            this.updateOutputsPanel(
                {[ev.output_name]: ev.image},
                ev.image_meta ? {[ev.output_name]: ev.image_meta} : undefined
            );
        }

        const logEl = document.getElementById('execution-log');
        const entry = logEl && runId
            ? logEl.querySelector(`.log-entry[data-run-id="${CSS.escape(runId)}"]`)
            : null;
        if (entry) {
            this._appendStepLine(entry, s);
        }
    },

    finishLiveRun(runId, data) {
        const logEl = document.getElementById('execution-log');
        const entry = logEl && runId
            ? logEl.querySelector(`.log-entry[data-run-id="${CSS.escape(runId)}"]`)
            : null;
        if (entry) {
            const durEl = entry.querySelector('.log-entry-dur');
            if (durEl) {
                durEl.textContent = data.cancelled
                    ? `${data.duration_ms ?? 0} ms (stopped)`
                    : `${data.duration_ms ?? 0} ms`;
            }
        }

        const steps = data.steps || [];
        const hasWarn = steps.some(s => s.status === 'warn');
        let status = 'ok';
        let label = `✓ OK (${data.duration_ms ?? 0}ms)`;
        if (data.has_error) {
            status = 'error';
            label = `✗ Error (${data.duration_ms ?? 0}ms)`;
        } else if (data.cancelled) {
            status = 'warn';
            label = `⏹ Stopped (${data.duration_ms ?? 0}ms)`;
        } else if (hasWarn) {
            status = 'warn';
            label = `⚠ Warn (${data.duration_ms ?? 0}ms)`;
        }
        return {status, label};
    },

    appendExecutionLog(triggerName, data) {
        const entry = this._createLogEntry(triggerName, `${data.duration_ms ?? 0} ms`, {
            time: data.time || null,
            profile: data.profile || null
        });
        (data.steps || []).forEach(s => this._appendStepLine(entry, s));
    },

    async loadExistingLogs() {
        try {
            const data = await App.api.getLogs();
            const logs = data.logs || [];
            const logEl = document.getElementById('execution-log');
            if (!logEl) return;
            if (logs.length === 0) {
                this.renderLogsEmpty();
                return;
            }
            logEl.innerHTML = '';
            // Server returns newest-first; append in order so newest stays at top.
            logs.forEach(item => {
                const durLabel = item.cancelled
                    ? `${item.duration_ms ?? 0} ms (stopped)`
                    : `${item.duration_ms ?? 0} ms`;
                const entry = this._buildLogEntry(item.trigger_executed || 'trigger', durLabel, {
                    runId: item.run_id || null,
                    time: item.time || null,
                    profile: item.profile || null
                });
                (item.steps || []).forEach(s => this._appendStepLine(entry, s));
                logEl.appendChild(entry);
            });
        } catch (_) {
            // ignore initial load errors
        }
    },

    renderLogsEmpty() {
        const logEl = document.getElementById('execution-log');
        if (logEl) logEl.innerHTML = '<div class="empty-hint">No runs yet</div>';
    },

    applyExecutionResult(triggerName, data) {
        this.clearAllNodeRunStatus();
        let hasWarn = false;
        (data.steps || []).forEach(s => {
            if (s.status === 'warn') hasWarn = true;
            const icon = s.status === 'ok' ? '✓' : s.status === 'warn' ? '⚠' : '✗';
            this.setNodeRunStatus(s.node_id, s.status, `${icon} ${s.message}`);
        });

        let status = 'ok';
        let label = `✓ OK (${data.duration_ms}ms)`;
        if (data.has_error) {
            status = 'error';
            label = `✗ Error (${data.duration_ms}ms)`;
        } else if (hasWarn) {
            status = 'warn';
            label = `⚠ Warn (${data.duration_ms}ms)`;
        }

        if (data.images) {
            this.updateOutputsPanel(data.images, data.images_meta);
        }
        this.appendExecutionLog(triggerName, data);
        return {status, label};
    },

    async clearExecutionLog() {
        try {
            await App.api.clearLogs();
        } catch (_) {}
        this.renderLogsEmpty();
    }
};
