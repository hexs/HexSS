window.App = window.App || {};

App.preview = {
    getStreamUrl(camId, presetKey) {
        const p = App.PREVIEW_PRESETS[presetKey] || App.PREVIEW_PRESETS.med;
        return `/api/video/${encodeURIComponent(camId)}?w=${p.w}&fps=${p.fps}&quality=${p.quality}&t=${Date.now()}`;
    },

    async start() {
        const camId = document.getElementById('preview-cam-select')?.value;
        if (camId === undefined || camId === '') {
            App.showToast('No camera selected', 'warn');
            return;
        }
        const cam = (App.state.camerasList || []).find(c => String(c.id) === String(camId));
        if (!cam || !cam.connected) {
            try {
                await App.api.connectCamera(camId);
                await App.camerasPanel.pollStates();
            } catch (e) {
                App.showToast(`Cannot connect camera ${camId}: ${e.message}`, 'error');
                return;
            }
        }
        App.state.previewActive = true;
        const preset = document.getElementById('preview-quality-select').value;
        const img = document.getElementById('live-preview-img');
        const ph = document.getElementById('live-preview-placeholder');
        const btn = document.getElementById('preview-toggle-btn');

        img.src = this.getStreamUrl(camId, preset);
        img.style.display = 'block';
        ph.style.display = 'none';
        btn.textContent = '⏸ Stop';
        btn.className = 'btn-mini btn-stop';
    },

    stop() {
        App.state.previewActive = false;
        const img = document.getElementById('live-preview-img');
        const ph = document.getElementById('live-preview-placeholder');
        const btn = document.getElementById('preview-toggle-btn');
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

    toggle() {
        if (App.state.previewActive) this.stop();
        else this.start();
    },

    onConfigChange() {
        this.updateStatsUI();
        if (App.state.previewActive) this.start();
    },

    updateStatsUI() {
        const camId = document.getElementById('preview-cam-select')?.value;
        const statsEl = document.getElementById('preview-stats');
        const mismatchEl = document.getElementById('preview-mismatch');
        if (!statsEl || camId === undefined || camId === '') return;

        const cam = (App.state.camerasList || []).find(c => String(c.id) === String(camId));
        if (!cam || !cam.connected || !cam.state) {
            statsEl.textContent = 'Disconnected';
            mismatchEl.style.display = 'none';
            if (App.state.previewActive) this.stop();
            return;
        }
        const s = cam.state;
        statsEl.textContent = `${s.width}×${s.height} @ ${s.fps} fps · ${s.fourcc || '-'}`;
        if (s.mismatches && s.mismatches.length > 0) {
            mismatchEl.textContent = `⚠ Mismatch: ${s.mismatches.join(', ')}`;
            mismatchEl.style.display = 'block';
        } else {
            mismatchEl.style.display = 'none';
        }
    }
};
