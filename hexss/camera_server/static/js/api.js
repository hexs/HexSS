window.App = window.App || {};

App.api = {
    async request(url, options = {}) {
        const res = await fetch(url, options);
        let data = null;
        const ct = res.headers.get('content-type') || '';
        if (ct.includes('application/json')) {
            data = await res.json();
        } else {
            const text = await res.text();
            if (!res.ok) throw new Error(text || `HTTP ${res.status}`);
            return text;
        }
        if (!res.ok || (data && data.success === false)) {
            const msg = (data && data.message) || `HTTP ${res.status}`;
            const err = new Error(msg);
            err.code = data && data.code;
            err.status = res.status;
            err.data = data;
            throw err;
        }
        return data;
    },

    getSystemInfo() {
        return this.request('/api/system_info');
    },

    getCameras(refresh = false) {
        return this.request(refresh ? '/api/cameras?refresh=1' : '/api/cameras');
    },

    connectCamera(camId, body = null) {
        return this.request(`/api/connect/${encodeURIComponent(camId)}`, {
            method: 'POST',
            headers: body ? {'Content-Type': 'application/json'} : undefined,
            body: body ? JSON.stringify(body) : undefined
        });
    },

    disconnectCamera(camId) {
        return this.request(`/api/disconnect/${encodeURIComponent(camId)}`, {method: 'POST'});
    },

    getCameraState(camId) {
        return this.request(`/api/camera/${encodeURIComponent(camId)}/state`);
    },

    getCameraProps(camId, names = null) {
        const qs = names && names.length ? `?names=${encodeURIComponent(names.join(','))}` : '';
        return this.request(`/api/camera/${encodeURIComponent(camId)}/props${qs}`);
    },

    applyCameraSettings(camId, payload) {
        return this.request(`/api/camera/${encodeURIComponent(camId)}/settings`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
    },

    setCameraProp(camId, prop_name, prop_val) {
        return this.request(`/api/camera/${encodeURIComponent(camId)}/prop`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({prop_name, prop_val})
        });
    },

    probeCamera(camId, payload = {}) {
        return this.request(`/api/camera/${encodeURIComponent(camId)}/probe`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
    },

    async getProfile(name) {
        const res = await fetch(`/api/profile/${encodeURIComponent(name)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        return {
            data,
            migratedFromV1: res.headers.get('X-Migrated-From-V1') === '1'
        };
    },

    saveProfile(name, payload) {
        return this.request(`/api/profile/${encodeURIComponent(name)}`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload)
        });
    },

    renameProfile(name, to) {
        return this.request(`/api/profile/${encodeURIComponent(name)}/rename`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({to})
        });
    },

    duplicateProfile(name, to) {
        return this.request(`/api/profile/${encodeURIComponent(name)}/duplicate`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({to})
        });
    },

    deleteProfile(name) {
        return this.request(`/api/profile/${encodeURIComponent(name)}`, {method: 'DELETE'});
    },

    importProfile(name, profileObj) {
        return this.request(`/api/profile/import`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({name, profile: profileObj})
        });
    },

    setStartupConfig(updates) {
        return this.request('/api/config/startup', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(updates)
        });
    },

    executeTrigger(profileName, triggerName) {
        return this.request(`/api/execute_trigger/${encodeURIComponent(profileName)}/${encodeURIComponent(triggerName)}`, {
            method: 'POST'
        });
    },

    async executeTriggerStream(profileName, triggerName, runId, onEvent, signal = undefined) {
        const url = `/api/execute_trigger/${encodeURIComponent(profileName)}/${encodeURIComponent(triggerName)}?stream=1&run_id=${encodeURIComponent(runId)}`;
        const res = await fetch(url, {method: 'POST', signal});
        if (!res.ok) {
            let msg = `HTTP ${res.status}`;
            try {
                const errJson = await res.json();
                msg = errJson.message || msg;
            } catch (_) {}
            throw new Error(msg);
        }
        if (!res.body || !res.body.getReader) {
            const text = await res.text();
            let finalEvent = null;
            for (const line of text.split('\n')) {
                if (!line.trim()) continue;
                const ev = JSON.parse(line);
                onEvent(ev);
                if (ev.event === 'run_done') finalEvent = ev;
            }
            return finalEvent;
        }
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let finalEvent = null;
        while (true) {
            const {value, done} = await reader.read();
            if (value) {
                buffer += decoder.decode(value, {stream: !done});
                const lines = buffer.split('\n');
                buffer = lines.pop() || '';
                for (const line of lines) {
                    if (!line.trim()) continue;
                    const ev = JSON.parse(line);
                    onEvent(ev);
                    if (ev.event === 'run_done') finalEvent = ev;
                }
            }
            if (done) break;
        }
        if (buffer.trim()) {
            const ev = JSON.parse(buffer.trim());
            onEvent(ev);
            if (ev.event === 'run_done') finalEvent = ev;
        }
        return finalEvent;
    },

    stopTrigger(runId = null) {
        const url = runId ? `/api/stop_trigger/${encodeURIComponent(runId)}` : '/api/stop_trigger';
        return this.request(url, {method: 'POST'});
    },

    executeStartup(profileName) {
        return this.request(`/api/execute_startup/${encodeURIComponent(profileName)}`, {method: 'POST'});
    },

    getOutputs() {
        return this.request('/api/outputs');
    },

    clearOutputs() {
        return this.request('/api/outputs', {method: 'DELETE'});
    },

    deleteOutput(name) {
        return this.request(`/api/output/${encodeURIComponent(name)}`, {method: 'DELETE'});
    },

    getLogs() {
        return this.request('/api/logs');
    },

    clearLogs() {
        return this.request('/api/logs', {method: 'DELETE'});
    }
};
