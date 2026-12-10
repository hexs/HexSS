export const CONFIG = {
    strokeColor: '#00ff00',
    strokeWidth: 2,
    newBoxColor: '#00ffff',
    labelColor: '#ffffff',
    labelBgColor: '#00aa00',
    fontSize: 13,
    minZoom: 0.1,
    maxZoom: 12,
    zoomSpeed: 1.12,
    predictionColor: '#ff00ff',
    predictionOpacity: 0.72,
    predictionOtherOpacity: 0.48,
    predictionDash: [10, 5],
    predictionOtherDash: [6, 5],
    otherModelPalette: [
        '#00e5ff', '#ffc107', '#ff9100', '#1de9b6',
        '#76ff03', '#40c4ff', '#ffd740', '#b388ff',
        '#64ffda', '#ffab40'
    ],
    classPalette: [
        '#2ecc71', '#3498db', '#e67e22', '#e74c3c', '#9b59b6',
        '#1abc9c', '#f1c40f', '#ff6b81', '#00d2d3', '#ff9f43',
        '#54a0ff', '#5f27cd'
    ]
};

export function getColorForLabel(label, labelNames = []) {
    if (!label) return CONFIG.strokeColor;
    const idx = labelNames.indexOf(label);
    if (idx >= 0) {
        return CONFIG.classPalette[idx % CONFIG.classPalette.length];
    }
    let hash = 0;
    for (let i = 0; i < label.length; i++) {
        hash = ((hash << 5) - hash) + label.charCodeAt(i);
        hash |= 0;
    }
    return CONFIG.classPalette[Math.abs(hash) % CONFIG.classPalette.length];
}

export function getColorForModel(modelName, activeModel = null) {
    const norm = String(modelName || '').trim().replace(/\\/g, '/');
    const activeNorm = String(activeModel || '').trim().replace(/\\/g, '/');
    if (norm && activeNorm && norm === activeNorm) {
        return CONFIG.predictionColor;
    }
    const palette = CONFIG.otherModelPalette || ['#00e5ff', '#ffc107', '#ff9100', '#1de9b6'];
    let hash = 0;
    for (let i = 0; i < norm.length; i++) {
        hash = ((hash << 5) - hash) + norm.charCodeAt(i);
        hash |= 0;
    }
    return palette[Math.abs(hash) % palette.length];
}

export function formatModelShortName(modelName) {
    const norm = String(modelName || '').trim().replace(/\\/g, '/');
    if (!norm || norm === 'legacy/unknown') return 'legacy';
    const parts = norm.split('/').filter(Boolean);
    if (parts.length >= 3 && parts[parts.length - 2] === 'weights') {
        const runName = parts[parts.length - 3];
        const weightStem = parts[parts.length - 1].replace(/\.pt$/i, '');
        return `${runName} (${weightStem})`;
    }
    return parts[parts.length - 1].replace(/\.pt$/i, '');
}
