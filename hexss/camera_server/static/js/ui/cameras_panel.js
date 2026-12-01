window.App = window.App || {};

App.camerasPanel = {
    getCameraConfig(camId) {
        const key = String(camId);
        const cams = App.state.profileData.cameras || (App.state.profileData.cameras = {});
        if (!cams[key]) {
            const dev = (App.state.camerasList || []).find(c => String(c.id) === key);
            cams[key] = {
                device: {
                    index: Number(camId),
                    name: dev ? dev.name : `Camera ${camId}`,
                    path: dev ? (dev.path || '') : ''
                },
                auto_connect: false,
                settings: {
                    fourcc: App.state.serverOS === 'Linux' ? 'MJPG' : '',
                    width: 1920,
                    height: 1080,
                    fps: ''
                },
                props: {}
            };
        }
        return cams[key];
    },

    renderLists() {
        const camerasList = App.state.camerasList || [];

        const camPalette = document.getElementById('camera-palette');
        if (camPalette) {
            camPalette.innerHTML = '';
            if (camerasList.length === 0) {
                const div = document.createElement('div');
                div.className = 'drag-item cam';
                div.draggable = true;
                div.dataset.type = 'Camera';
                div.dataset.camId = '0';
                div.dataset.camName = 'Camera 0';
                div.textContent = 'Camera [ID: 0]';
                camPalette.appendChild(div);
            } else {
                camerasList.forEach(cam => {
                    const div = document.createElement('div');
                    div.className = 'drag-item cam';
                    div.draggable = true;
                    div.dataset.type = 'Camera';
                    div.dataset.camId = String(cam.id);
                    div.dataset.camName = cam.name;
                    div.textContent = `${cam.connected ? '🟢 ' : ''}${cam.name} [ID: ${cam.id}]`;
                    camPalette.appendChild(div);
                });
            }
        }

        const previewSel = document.getElementById('preview-cam-select');
        if (previewSel) {
            const prevVal = previewSel.value;
            previewSel.innerHTML = '';
            camerasList.forEach(cam => {
                const opt = document.createElement('option');
                opt.value = String(cam.id);
                opt.textContent = `Cam ${cam.id}: ${cam.name}`;
                previewSel.appendChild(opt);
            });
            if (prevVal && camerasList.some(c => String(c.id) === prevVal)) {
                previewSel.value = prevVal;
            }
        }

        const listEl = document.getElementById('cameras-tab-list');
        if (listEl) {
            listEl.innerHTML = '';
            if (App.state.selectedCamTabId === null && camerasList.length > 0) {
                App.state.selectedCamTabId = camerasList[0].id;
            }
            camerasList.forEach(cam => {
                const cfg = (App.state.profileData.cameras || {})[String(cam.id)];
                const item = document.createElement('div');
                item.className = `cam-list-item ${String(cam.id) === String(App.state.selectedCamTabId) ? 'selected' : ''}`;
                item.onclick = () => this.selectCamera(cam.id);

                const top = document.createElement('div');
                top.className = 'cam-item-top';
                const left = document.createElement('span');
                const dot = document.createElement('span');
                dot.className = `status-dot ${cam.connected ? 'on' : 'off'}`;
                left.appendChild(dot);
                left.appendChild(document.createTextNode(`${cam.name} [${cam.id}]`));

                const right = document.createElement('span');
                right.style.fontSize = '11px';
                right.style.color = cam.connected ? '#16a34a' : '#94a3b8';
                right.textContent = cam.connected ? 'ON' : 'off';

                top.appendChild(left);
                top.appendChild(right);
                item.appendChild(top);

                const subParts = [];
                if (cam.path) subParts.push(cam.path);
                if (cfg && cfg.auto_connect) subParts.push('auto-connect');
                if (subParts.length) {
                    const sub = document.createElement('div');
                    sub.className = 'sub-text';
                    sub.textContent = subParts.join(' · ');
                    item.appendChild(sub);
                }
                listEl.appendChild(item);
            });
        }

        this.updateSelectedUI();
        App.preview.updateStatsUI();
    },

    selectCamera(camId) {
        if (App.state.camTabPreviewActive) this.stopPreview();
        App.state.selectedCamTabId = camId;
        this.renderLists();
        this.loadFormFromProfile();
    },

    loadFormFromProfile() {
        if (App.state.selectedCamTabId === null) return;
        const cfg = this.getCameraConfig(App.state.selectedCamTabId);
        const s = cfg.settings || {};
        const props = cfg.props || {};

        const autoEl = document.getElementById('cam-auto-connect');
        if (autoEl) autoEl.checked = Boolean(cfg.auto_connect);

        const w = s.width || 1920;
        const h = s.height || 1080;
        document.getElementById('cam-width').value = w;
        document.getElementById('cam-height').value = h;
        const key = `${w}x${h}`;
        document.getElementById('cam-preset').value = App.RESOLUTION_PRESETS[key] ? key : 'custom';
        document.getElementById('cam-fourcc').value = s.fourcc !== undefined ? s.fourcc : '';
        document.getElementById('cam-fps').value = s.fps !== undefined ? s.fps : '';

        document.getElementById('cam-auto-exposure').value = props.CAP_PROP_AUTO_EXPOSURE ?? '';
        document.getElementById('cam-exposure-val').value = props.CAP_PROP_EXPOSURE ?? '';

        document.querySelectorAll('.extra-prop-input').forEach(inp => {
            const pname = inp.dataset.propName;
            inp.value = props[pname] !== undefined ? props[pname] : '';
        });

        const probeBox = document.getElementById('cam-probe-results');
        if (probeBox) probeBox.style.display = 'none';
    },

    syncFormToProfile(saveNow = true) {
        if (App.state.selectedCamTabId === null) return;
        const cfg = this.getCameraConfig(App.state.selectedCamTabId);
        const dev = (App.state.camerasList || []).find(c => String(c.id) === String(App.state.selectedCamTabId));
        if (dev) {
            cfg.device = {index: dev.id, name: dev.name, path: dev.path || ''};
        }
        cfg.auto_connect = Boolean(document.getElementById('cam-auto-connect')?.checked);

        const w = parseInt(document.getElementById('cam-width').value, 10);
        const h = parseInt(document.getElementById('cam-height').value, 10);
        const fourcc = document.getElementById('cam-fourcc').value;
        const fpsRaw = document.getElementById('cam-fps').value;
        cfg.settings = {
            fourcc,
            width: Number.isNaN(w) ? 1920 : w,
            height: Number.isNaN(h) ? 1080 : h,
            fps: fpsRaw === '' ? '' : parseFloat(fpsRaw)
        };

        const props = {};
        const autoExp = document.getElementById('cam-auto-exposure').value;
        const expVal = document.getElementById('cam-exposure-val').value;
        if (autoExp !== '') props.CAP_PROP_AUTO_EXPOSURE = parseFloat(autoExp);
        if (expVal !== '') props.CAP_PROP_EXPOSURE = parseFloat(expVal);

        document.querySelectorAll('.extra-prop-input').forEach(inp => {
            const pname = inp.dataset.propName;
            if (inp.value !== '') {
                const v = parseFloat(inp.value);
                if (!Number.isNaN(v)) props[pname] = v;
            }
        });
        cfg.props = props;

        if (saveNow) App.profiles.autoSaveGraph();
        return cfg;
    },

    updateSelectedUI() {
        const cam = (App.state.camerasList || []).find(c => String(c.id) === String(App.state.selectedCamTabId));
        const titleEl = document.getElementById('cam-form-title');
        const pathEl = document.getElementById('cam-form-path');
        const btnEl = document.getElementById('cam-form-connect-btn');
        const statsEl = document.getElementById('cam-tab-stats');
        const mismatchEl = document.getElementById('cam-tab-mismatch');
        if (!titleEl) return;

        if (!cam) {
            titleEl.textContent = 'No camera detected';
            pathEl.textContent = '';
            return;
        }

        titleEl.textContent = `Camera ${cam.id} — ${cam.name}`;
        pathEl.textContent = cam.path || `OS Backend: ${App.state.serverOS}`;
        btnEl.textContent = cam.connected ? 'Disconnect' : 'Connect';
        btnEl.style.background = cam.connected ? '#ef4444' : '#10b981';

        if (cam.connected && cam.state) {
            const s = cam.state;
            statsEl.textContent = `${s.width}×${s.height} @ ${s.fps} fps · ${s.fourcc || '-'}`;
            if (s.mismatches && s.mismatches.length > 0) {
                mismatchEl.textContent = `⚠ Mismatch: ${s.mismatches.join(', ')}`;
                mismatchEl.style.display = 'block';
            } else {
                mismatchEl.style.display = 'none';
            }
        } else {
            statsEl.textContent = 'Disconnected';
            mismatchEl.style.display = 'none';
            if (App.state.camTabPreviewActive) this.stopPreview();
        }
    },

    onPresetChange(val) {
        if (App.RESOLUTION_PRESETS[val]) {
            document.getElementById('cam-width').value = App.RESOLUTION_PRESETS[val][0];
            document.getElementById('cam-height').value = App.RESOLUTION_PRESETS[val][1];
            this.syncFormToProfile();
        }
    },

    async toggleConnect() {
        if (App.state.selectedCamTabId === null) return;
        const cam = (App.state.camerasList || []).find(c => String(c.id) === String(App.state.selectedCamTabId));
        try {
            if (cam && cam.connected) {
                await App.api.disconnectCamera(App.state.selectedCamTabId);
            } else {
                const cfg = this.syncFormToProfile(false);
                await App.api.connectCamera(App.state.selectedCamTabId, {
                    settings: cfg ? cfg.settings : null,
                    props: cfg ? cfg.props : null
                });
            }
        } catch (e) {
            App.showToast(`Camera connect/disconnect failed: ${e.message}`, 'error');
        }
        await this.pollStates();
    },

    async applySettings(reconnect = false) {
        if (App.state.selectedCamTabId === null) return;
        const cfg = this.syncFormToProfile(false);
        const payload = {
            width: cfg.settings.width,
            height: cfg.settings.height,
            fourcc: cfg.settings.fourcc,
            fps: cfg.settings.fps,
            reconnect
        };
        const resEl = document.getElementById('cam-apply-result');
        resEl.style.display = 'block';
        resEl.className = 'apply-result';
        resEl.textContent = 'Applying...';

        try {
            const data = await App.api.applyCameraSettings(App.state.selectedCamTabId, payload);
            const propNotes = [];
            let propWarn = false;
            for (const [pname, pval] of Object.entries(cfg.props || {})) {
                const pr = await App.api.setCameraProp(App.state.selectedCamTabId, pname, pval);
                if (!pr.ok) {
                    propWarn = true;
                    propNotes.push(`${pname}: ${pr.message}`);
                }
            }

            if (data.ok && !propWarn) {
                resEl.className = 'apply-result ok';
                resEl.textContent = `✓ ${data.message}`;
            } else {
                resEl.className = 'apply-result warn';
                const extra = propNotes.length ? ` | ${propNotes.join('; ')}` : '';
                resEl.textContent = `⚠ ${data.message}${extra}`;
            }
            await App.profiles.autoSaveGraph(true);
            await this.pollStates();
            if (App.state.camTabPreviewActive) this.startPreview();
        } catch (e) {
            resEl.className = 'apply-result error';
            resEl.textContent = `✗ ${e.message}`;
        }
    },

    async refreshCurrentState() {
        if (App.state.selectedCamTabId === null) return;
        try {
            const s = await App.api.getCameraState(App.state.selectedCamTabId);
            if (!s.connected) {
                App.showToast('Camera is disconnected', 'warn');
                await this.pollStates();
                return;
            }
            document.getElementById('cam-width').value = s.width;
            document.getElementById('cam-height').value = s.height;
            const key = `${s.width}x${s.height}`;
            document.getElementById('cam-preset').value = App.RESOLUTION_PRESETS[key] ? key : 'custom';
            if (s.fourcc === 'MJPG' || s.fourcc === 'YUYV') {
                document.getElementById('cam-fourcc').value = s.fourcc;
            }
            if (s.fps > 0) document.getElementById('cam-fps').value = s.fps;

            const propRes = await App.api.getCameraProps(App.state.selectedCamTabId);
            const props = propRes.props || {};
            if (props.CAP_PROP_AUTO_EXPOSURE !== undefined) {
                document.getElementById('cam-auto-exposure').value = props.CAP_PROP_AUTO_EXPOSURE;
            }
            if (props.CAP_PROP_EXPOSURE !== undefined) {
                document.getElementById('cam-exposure-val').value = props.CAP_PROP_EXPOSURE;
            }
            document.querySelectorAll('.extra-prop-input').forEach(inp => {
                const pname = inp.dataset.propName;
                if (props[pname] !== undefined) inp.value = props[pname];
            });

            App.showToast(`Current: ${s.width}×${s.height} @ ${s.fps} (${s.fourcc || '-'})`, 'info');
            await this.pollStates();
        } catch (e) {
            App.showToast(`Read current failed: ${e.message}`, 'error');
        }
    },

    async probeResolutions() {
        if (App.state.selectedCamTabId === null) return;
        const box = document.getElementById('cam-probe-results');
        box.style.display = 'block';
        box.innerHTML = '<div class="empty-hint">Probing supported resolutions (original settings will be restored)...</div>';
        try {
            const data = await App.api.probeCamera(App.state.selectedCamTabId);
            box.innerHTML = '';
            const grid = document.createElement('div');
            grid.className = 'probe-grid';
            (data.results || []).forEach(r => {
                const chip = document.createElement('div');
                chip.className = `probe-chip ${r.supported ? 'ok' : 'unsupported'}`;
                const req = r.requested;
                const act = r.actual;
                chip.textContent = r.supported
                    ? `✓ ${req.fourcc || '-'} ${req.width}×${req.height}`
                    : `✗ ${req.fourcc || '-'} ${req.width}×${req.height} → ${act.width}×${act.height}`;
                if (r.supported) {
                    chip.title = 'Click to fill form with this resolution';
                    chip.onclick = () => {
                        document.getElementById('cam-width').value = req.width;
                        document.getElementById('cam-height').value = req.height;
                        if (req.fourcc) document.getElementById('cam-fourcc').value = req.fourcc;
                        const k = `${req.width}x${req.height}`;
                        document.getElementById('cam-preset').value = App.RESOLUTION_PRESETS[k] ? k : 'custom';
                        this.syncFormToProfile();
                    };
                }
                grid.appendChild(chip);
            });
            box.appendChild(grid);
            await this.pollStates();
        } catch (e) {
            box.innerHTML = '';
            const err = document.createElement('div');
            err.className = 'apply-result error';
            err.textContent = `✗ Probe failed: ${e.message}`;
            box.appendChild(err);
        }
    },

    async applySingleProp() {
        if (App.state.selectedCamTabId === null) return;
        const prop_name = document.getElementById('cam-single-prop-name').value;
        const prop_val = document.getElementById('cam-single-prop-val').value;
        const resEl = document.getElementById('cam-apply-result');
        resEl.style.display = 'block';

        try {
            const data = await App.api.setCameraProp(App.state.selectedCamTabId, prop_name, prop_val);
            if (data.ok) {
                resEl.className = 'apply-result ok';
                resEl.textContent = `✓ ${prop_name}: ${data.message} (actual: ${data.actual})`;
            } else if ('actual' in data) {
                resEl.className = 'apply-result warn';
                resEl.textContent = `⚠ ${prop_name}: ${data.message}`;
            } else {
                resEl.className = 'apply-result error';
                resEl.textContent = `✗ ${prop_name}: ${data.message}`;
            }
            await this.pollStates();
        } catch (e) {
            resEl.className = 'apply-result error';
            resEl.textContent = `✗ ${prop_name}: ${e.message}`;
        }
    },

    async startPreview() {
        if (App.state.selectedCamTabId === null) return;
        const cam = (App.state.camerasList || []).find(c => String(c.id) === String(App.state.selectedCamTabId));
        if (!cam || !cam.connected) {
            await this.toggleConnect();
        }
        App.state.camTabPreviewActive = true;
        const img = document.getElementById('cam-tab-preview-img');
        const ph = document.getElementById('cam-tab-preview-placeholder');
        const btn = document.getElementById('cam-tab-preview-btn');
        img.src = App.preview.getStreamUrl(App.state.selectedCamTabId, 'med');
        img.style.display = 'block';
        ph.style.display = 'none';
        btn.textContent = '⏸ Stop';
        btn.className = 'btn-mini btn-stop';
    },

    stopPreview() {
        App.state.camTabPreviewActive = false;
        const img = document.getElementById('cam-tab-preview-img');
        const ph = document.getElementById('cam-tab-preview-placeholder');
        const btn = document.getElementById('cam-tab-preview-btn');
        if (img) {
            img.src = '';
            img.style.display = 'none';
        }
        if (ph) ph.style.display = 'block';
        if (btn) {
            btn.textContent = '▶ Live';
            btn.className = 'btn-mini btn-success';
        }
    },

    togglePreview() {
        if (App.state.camTabPreviewActive) this.stopPreview();
        else this.startPreview();
    },

    async pollStates() {
        try {
            const data = await App.api.getSystemInfo();
            App.state.serverOS = data.os || App.state.serverOS;
            App.state.camerasList = data.cameras || [];
            App.state.startupProfile = data.startup_profile || App.state.startupProfile;
            this.renderLists();
            window.dispatchEvent(new CustomEvent('camera-states-updated'));
        } catch (_) {
            // ignore transient polling error
        }
    },

    async rescan() {
        try {
            const data = await App.api.getCameras(true);
            App.state.camerasList = data.cameras || [];
            this.renderLists();
            window.dispatchEvent(new CustomEvent('camera-states-updated'));
            App.showToast(`Found ${App.state.camerasList.length} camera(s)`, 'info');
        } catch (e) {
            App.showToast(`Rescan failed: ${e.message}`, 'error');
        }
    }
};
