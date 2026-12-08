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
    predictionOpacity: 0.45,
    predictionDash: [10, 5],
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
