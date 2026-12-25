async function parseJsonOrThrow(res) {
    const data = await res.json().catch(() => null);
    if (!res.ok) {
        throw new Error(data?.message || data?.error || `Server error: ${res.status}`);
    }
    return data ?? {};
}

export async function fetchMediaList() {
    const res = await fetch('/api/get_media_list');
    return await parseJsonOrThrow(res);
}

export async function fetchSetMedia(source) {
    const res = await fetch(`/api/set_media?source=${encodeURIComponent(source)}`);
    return await parseJsonOrThrow(res);
}

export async function fetchFrameKeys(source = null) {
    let url = '/api/get_frame_keys';
    if (source) url += `?source=${encodeURIComponent(source)}`;
    const res = await fetch(url);
    return await parseJsonOrThrow(res);
}

export async function fetchUpdateFrame(frameKey, source, signal, model = null) {
    const params = new URLSearchParams({ frame_key: frameKey });
    if (source) params.set('source', source);
    if (model) params.set('model', model);
    const res = await fetch(`/api/update_frame?${params.toString()}`, { signal });
    if (!res.ok) throw new Error(`Server error: ${res.status}`);
    return await res.json();
}

export function getImageURL(source, frameKey) {
    const params = new URLSearchParams({ frame_key: frameKey, t: String(Date.now()) });
    if (source) params.set('source', source);
    return `/api/get_image?${params.toString()}`;
}

export async function fetchLoadDetectionLabels(newLabel = null) {
    let url = '/api/load_detection_label';
    if (newLabel) url += `?new_label=${encodeURIComponent(newLabel)}`;
    const res = await fetch(url);
    return await parseJsonOrThrow(res);
}

export async function postUpdateBox(payload) {
    const res = await fetch('/api/update_box', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await parseJsonOrThrow(res);
}

export async function postSetFrameBoxes(payload) {
    const res = await fetch('/api/set_frame_boxes', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await parseJsonOrThrow(res);
}

export async function postRemoveBox(payload) {
    const res = await fetch('/api/remove_box', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await parseJsonOrThrow(res);
}

export async function postRenameBox(payload) {
    const res = await fetch('/api/rename_box', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `Rename failed: ${res.status}`);
    return data;
}

export async function fetchExportStart(isAll = false, folderName = 'export_result', source = null, options = {}) {
    const res = await fetch('/api/detect/export_dataset/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            folder_name: folderName,
            all: isAll,
            source: source,
            valid_ratio: options.validRatio ?? 0.2,
            preprocessing: options.preprocessing ?? null,
            augmentation: options.augmentation ?? null
        })
    });
    return await res.json();
}

export async function fetchExportPreview(payload) {
    const res = await fetch('/api/detect/export_dataset/preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchExportStop() {
    const res = await fetch('/api/detect/export_dataset/stop', {
        method: 'POST'
    });
    return await res.json();
}

export function getExportStreamURL() {
    return '/api/detect/export_dataset/stream';
}

export async function fetchTrainStart(folderOrOptions = 'export_result') {
    const payload = typeof folderOrOptions === 'string'
        ? { folder_name: folderOrOptions }
        : { folder_name: 'export_result', ...(folderOrOptions || {}) };
    const res = await fetch('/api/detect/training/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchTrainStop() {
    const res = await fetch('/api/detect/training/stop', {
        method: 'POST'
    });
    return await res.json();
}

export function getTrainStreamURL() {
    return '/api/detect/training/stream';
}

export async function fetchTrainLogsClear() {
    const res = await fetch('/api/detect/training/logs/clear', { method: 'POST' });
    return await res.json();
}

export async function fetchTrainArtifacts(folder = '', saveDir = '') {
    const params = new URLSearchParams();
    if (folder) params.set('folder', folder);
    if (saveDir) params.set('save_dir', saveDir);
    const qs = params.toString();
    const res = await fetch(`/api/detect/training/artifacts${qs ? '?' + qs : ''}`);
    return await res.json();
}

export function getTrainArtifactImageURL(relPath, mtime = 0) {
    const params = new URLSearchParams({ path: relPath, t: String(mtime || Date.now()) });
    return `/api/detect/training/artifact_image?${params.toString()}`;
}

export async function fetchGetConfig() {
    const res = await fetch('/api/detect/config');
    return await res.json();
}

export async function fetchSaveConfig(payload) {
    const res = await fetch('/api/detect/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchPredictModels() {
    const res = await fetch('/api/detect/predict/models');
    return await res.json();
}

export async function fetchPredictStart(payload) {
    const res = await fetch('/api/detect/predict/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchPredictStop() {
    const res = await fetch('/api/detect/predict/stop', {
        method: 'POST'
    });
    return await res.json();
}

export function getPredictStreamURL() {
    return '/api/detect/predict/stream';
}

export async function fetchPredictClear(payload) {
    const res = await fetch('/api/detect/predict/clear', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchPredictDismiss(payload) {
    const res = await fetch('/api/detect/predict/dismiss', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    return await res.json();
}

export async function fetchWorkspaceInfo() {
    const res = await fetch('/api/workspace/info');
    if (!res.ok) {
        const text = await res.text().catch(() => '');
        throw new Error(`HTTP ${res.status} from /api/workspace/info${text ? ': ' + text.slice(0, 120) : ''}`);
    }
    return await res.json();
}

export async function fetchSetMediaDir(mediaDir, createIfMissing = true) {
    const res = await fetch('/api/workspace/set_media_dir', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ media_dir: mediaDir, create_if_missing: createIfMissing })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || `Error: ${res.status}`);
    return data;
}

export async function fetchWorkspaceBrowse(path = '') {
    const url = path ? `/api/workspace/browse?path=${encodeURIComponent(path)}` : '/api/workspace/browse';
    const res = await fetch(url);
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || `Error: ${res.status}`);
    return data;
}

export function uploadMediaFiles(formData, onProgress = null) {
    return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/media/upload');
        xhr.upload.onprogress = (evt) => {
            if (evt.lengthComputable && onProgress) {
                onProgress(Math.round((evt.loaded / evt.total) * 100), evt.loaded, evt.total);
            }
        };
        xhr.onload = () => {
            try {
                const data = JSON.parse(xhr.responseText || '{}');
                if (xhr.status >= 200 && xhr.status < 300) resolve(data);
                else reject(new Error(data.message || `Upload failed (${xhr.status})`));
            } catch (e) {
                reject(new Error(`Upload failed (${xhr.status})`));
            }
        };
        xhr.onerror = () => reject(new Error('Network error during upload'));
        xhr.onabort = () => reject(new Error('Upload aborted'));
        xhr.send(formData);
    });
}

export async function fetchJobsStatus() {
    const res = await fetch('/api/jobs/status');
    if (!res.ok) throw new Error(`HTTP ${res.status} from /api/jobs/status`);
    return await res.json();
}
