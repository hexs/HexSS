window.App = window.App || {};

App.wires = {
    COLORS: {
        'Trigger': '#8b5cf6',
        'Camera Instance': '#10b981',
        'Image': '#f97316'
    },

    DRAG_THRESHOLD_PX: 5,

    getKindAndColor(connection) {
        const sock = connection?.output?.socket || connection?.input?.socket;
        const name = sock?.name || '';
        if (name === 'Camera Instance') return {kind: 'camera', color: this.COLORS['Camera Instance']};
        if (name === 'Image') return {kind: 'image', color: this.COLORS['Image']};
        return {kind: 'trigger', color: this.COLORS['Trigger']};
    },

    clientToCanvas(editor, clientX, clientY) {
        const container = document.querySelector('#rete');
        const rect = container.getBoundingClientRect();
        const {x: tx, y: ty, k: zoom} = editor.view.area.transform;
        return [
            Math.round((clientX - rect.left - tx) / zoom),
            Math.round((clientY - rect.top - ty) / zoom)
        ];
    },

    distToSegmentSq(px, py, ax, ay, bx, by) {
        const dx = bx - ax;
        const dy = by - ay;
        const lenSq = dx * dx + dy * dy;
        if (lenSq === 0) return (px - ax) * (px - ax) + (py - ay) * (py - ay);
        let t = ((px - ax) * dx + (py - ay) * dy) / lenSq;
        t = Math.max(0, Math.min(1, t));
        const cx = ax + t * dx;
        const cy = ay + t * dy;
        return (px - cx) * (px - cx) + (py - cy) * (py - cy);
    },

    findInsertIndex(startPt, waypoints, endPt, wx, wy) {
        const pts = [startPt, ...waypoints, endPt];
        let bestIdx = 0;
        let bestDist = Infinity;
        for (let i = 0; i < pts.length - 1; i++) {
            const d = this.distToSegmentSq(wx, wy, pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]);
            if (d < bestDist) {
                bestDist = d;
                bestIdx = i;
            }
        }
        return bestIdx;
    },

    buildWaypointPath(startPt, waypoints, endPt) {
        const pts = [startPt, ...waypoints, endPt];
        if (pts.length < 2) return '';
        const first = pts[0];
        const last = pts[pts.length - 1];
        const ext = [
            [first[0] - 80, first[1]],
            ...pts,
            [last[0] + 80, last[1]]
        ];

        let d = `M ${first[0]} ${first[1]}`;
        for (let i = 1; i < ext.length - 2; i++) {
            const p0 = ext[i - 1];
            const p1 = ext[i];
            const p2 = ext[i + 1];
            const p3 = ext[i + 2];

            const cp1x = p1[0] + (p2[0] - p0[0]) / 6;
            const cp1y = p1[1] + (p2[1] - p0[1]) / 6;
            const cp2x = p2[0] - (p3[0] - p1[0]) / 6;
            const cp2y = p2[1] - (p3[1] - p1[1]) / 6;
            d += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)} ${cp2x.toFixed(1)} ${cp2y.toFixed(1)} ${p2[0]} ${p2[1]}`;
        }
        return d;
    },

    _getSvg(el) {
        if (!el) return null;
        return el.tagName?.toLowerCase() === 'svg' ? el : el.querySelector('svg');
    },

    syncHitPath(el) {
        const svg = this._getSvg(el);
        if (!svg) return;
        const mainPath = svg.querySelector('.main-path') || svg.querySelector('path:not(.wire-hit-path)');
        const hitPath = svg.querySelector('path.wire-hit-path');
        if (mainPath && hitPath) {
            const d = mainPath.getAttribute('d');
            if (d) hitPath.setAttribute('d', d);
        }
    },

    updateConnectionView(editor, connection, rebuildDots = true) {
        const connView = editor.view.connections.get(connection);
        if (!connView) return;
        if (typeof connView.update === 'function') {
            connView.update();
        }
        if (connView.el) {
            this.syncHitPath(connView.el);
            if (rebuildDots) {
                const {color} = this.getKindAndColor(connection);
                this.renderWaypointsOverlay(editor, connView.el, connection, color);
            }
        }
    },

    _ensureHitPath(editor, el, connection, fallbackPoints) {
        const svg = this._getSvg(el);
        const mainPath = svg && (svg.querySelector('.main-path') || svg.querySelector('path:not(.wire-hit-path)'));
        if (!svg || !mainPath) return null;

        let hitPath = svg.querySelector('path.wire-hit-path');
        if (!hitPath) {
            hitPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            hitPath.setAttribute('class', 'wire-hit-path');
            hitPath.setAttribute('fill', 'none');
            hitPath.setAttribute('stroke', 'transparent');
            hitPath.setAttribute('stroke-width', '14');
            hitPath.style.pointerEvents = 'stroke';
            hitPath.style.cursor = 'grab';
            // Place before waypoints group so circles stay on top of hit-path
            const wpGroup = svg.querySelector('g.wire-waypoints');
            if (wpGroup) svg.insertBefore(hitPath, wpGroup);
            else svg.appendChild(hitPath);
        }

        const d = mainPath.getAttribute('d');
        if (d) hitPath.setAttribute('d', d);

        if (connection && !hitPath.dataset.dragBound) {
            hitPath.dataset.dragBound = '1';
            const stopOnly = (e) => {
                if (e.button === 0) e.stopPropagation();
            };
            hitPath.addEventListener('mousedown', stopOnly);
            hitPath.addEventListener('pointerdown', (e) => {
                if (e.button !== 0) return;
                e.stopPropagation();
                e.preventDefault();

                const startX = e.clientX;
                const startY = e.clientY;
                let insertedIdx = null;
                let dragCircle = null;
                hitPath.style.cursor = 'grabbing';

                const onMove = (me) => {
                    const dist = Math.hypot(me.clientX - startX, me.clientY - startY);
                    const [wx, wy] = this.clientToCanvas(editor, me.clientX, me.clientY);

                    if (insertedIdx === null) {
                        if (dist < this.DRAG_THRESHOLD_PX) return;
                        const pts = connection._latestPoints || fallbackPoints;
                        if (!pts || pts.length < 4) return;
                        const [sx, sy, ex, ey] = pts;
                        const [startCx, startCy] = this.clientToCanvas(editor, startX, startY);

                        connection.data = connection.data || {};
                        if (!Array.isArray(connection.data.waypoints)) {
                            connection.data.waypoints = [];
                        }
                        insertedIdx = this.findInsertIndex(
                            [sx, sy],
                            connection.data.waypoints,
                            [ex, ey],
                            startCx,
                            startCy
                        );
                        connection.data.waypoints.splice(insertedIdx, 0, [wx, wy]);
                        this.updateConnectionView(editor, connection, true);
                        const group = this._getSvg(el)?.querySelector('g.wire-waypoints');
                        dragCircle = group?.children?.[insertedIdx] || null;
                    } else {
                        connection.data.waypoints[insertedIdx] = [wx, wy];
                        if (dragCircle) {
                            dragCircle.setAttribute('cx', wx);
                            dragCircle.setAttribute('cy', wy);
                        }
                        this.updateConnectionView(editor, connection, false);
                    }
                };

                const onUp = () => {
                    window.removeEventListener('pointermove', onMove);
                    window.removeEventListener('pointerup', onUp);
                    hitPath.style.cursor = 'grab';
                    if (insertedIdx !== null) {
                        App.profiles.autoSaveGraph();
                        App.canvasTools.scheduleSnapshot();
                    } else {
                        const connView = editor.view.connections.get(connection);
                        if (connView && connView.el) {
                            const cur = connView.el.getAttribute('data-highlight') === '1';
                            connView.el.setAttribute('data-highlight', cur ? '0' : '1');
                        }
                    }
                };

                window.addEventListener('pointermove', onMove);
                window.addEventListener('pointerup', onUp);
            });
        }
        return hitPath;
    },

    renderWaypointsOverlay(editor, el, connection, color) {
        const svg = this._getSvg(el);
        if (!svg) return;

        let group = svg.querySelector('g.wire-waypoints');
        if (!group) {
            group = document.createElementNS('http://www.w3.org/2000/svg', 'g');
            group.setAttribute('class', 'wire-waypoints');
            svg.appendChild(group);
        }
        group.innerHTML = '';

        const waypoints = connection?.data?.waypoints;
        if (!Array.isArray(waypoints) || waypoints.length === 0) return;

        waypoints.forEach((wp, idx) => {
            const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
            circle.setAttribute('class', 'wire-waypoint');
            circle.setAttribute('cx', wp[0]);
            circle.setAttribute('cy', wp[1]);
            circle.setAttribute('r', '6');
            circle.style.stroke = color;
            circle.style.fill = '#ffffff';
            circle.style.pointerEvents = 'all';
            circle.style.cursor = 'grab';

            const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
            title.textContent = 'Drag to adjust wire · Double-click or right-click to remove';
            circle.appendChild(title);

            circle.addEventListener('mousedown', (e) => {
                if (e.button === 0) e.stopPropagation();
            });
            circle.addEventListener('pointerdown', (e) => {
                if (e.button !== 0) return;
                e.stopPropagation();
                e.preventDefault();
                circle.style.cursor = 'grabbing';

                const onMove = (me) => {
                    const [nx, ny] = this.clientToCanvas(editor, me.clientX, me.clientY);
                    connection.data.waypoints[idx] = [nx, ny];
                    circle.setAttribute('cx', nx);
                    circle.setAttribute('cy', ny);
                    this.updateConnectionView(editor, connection, false);
                };
                const onUp = () => {
                    window.removeEventListener('pointermove', onMove);
                    window.removeEventListener('pointerup', onUp);
                    circle.style.cursor = 'grab';
                    App.profiles.autoSaveGraph();
                    App.canvasTools.scheduleSnapshot();
                };
                window.addEventListener('pointermove', onMove);
                window.addEventListener('pointerup', onUp);
            });

            const removeWaypoint = (e) => {
                e.stopPropagation();
                e.preventDefault();
                connection.data.waypoints.splice(idx, 1);
                this.updateConnectionView(editor, connection, true);
                App.profiles.autoSaveGraph();
                App.canvasTools.scheduleSnapshot();
            };

            circle.addEventListener('dblclick', removeWaypoint);
            circle.addEventListener('contextmenu', removeWaypoint);
            group.appendChild(circle);
        });
    },

    attach(editor) {
        editor.on('connectionpath', (data) => {
            if (data?.connection && data.points && data.points.length >= 4) {
                data.connection._latestPoints = [...data.points];
            }
            const wps = data?.connection?.data?.waypoints;
            if (Array.isArray(wps) && wps.length > 0 && data.points && data.points.length >= 4) {
                const [x1, y1, x2, y2] = data.points;
                data.d = this.buildWaypointPath([x1, y1], wps, [x2, y2]);
            }
            if (data?.connection) {
                requestAnimationFrame(() => {
                    const connView = editor.view.connections.get(data.connection);
                    if (connView && connView.el) this.syncHitPath(connView.el);
                });
            }
        });

        editor.on('renderconnection', ({el, connection, points}) => {
            if (!el) return;
            if (connection && points && points.length >= 4) {
                connection._latestPoints = [...points];
            }
            const {color} = this.getKindAndColor(connection);
            const path = el.querySelector('.main-path') || el.querySelector('path:not(.wire-hit-path)');
            if (path) {
                path.style.setProperty('stroke', color, 'important');
                path.style.setProperty('pointer-events', 'none', 'important');

                const wps = connection?.data?.waypoints;
                if (Array.isArray(wps) && wps.length > 0 && points && points.length >= 4) {
                    path.setAttribute('d', this.buildWaypointPath([points[0], points[1]], wps, [points[2], points[3]]));
                }
            }

            if (connection) {
                this._ensureHitPath(editor, el, connection, points);
                this.renderWaypointsOverlay(editor, el, connection, color);
            }
        });
    }
};
