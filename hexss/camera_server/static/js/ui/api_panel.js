window.App = window.App || {};

App.apiPanel = {
    render() {
        const st = App.state;
        const nameEl = document.getElementById('api-profile-name');
        if (nameEl) nameEl.textContent = st.currentProfile;
        const container = document.getElementById('api-content');
        if (!container) return;
        container.innerHTML = '';
        const origin = window.location.origin;

        const triggers = st.editor ? st.editor.nodes.filter(n => n.name === 'Trigger') : [];
        const reads = st.editor
            ? st.editor.nodes.filter(n => n.name === 'Read' || n.name === 'Merge Mertens' || n.name === 'Crop')
            : [];

        const makeCard = (title, rows) => {
            const card = document.createElement('div');
            card.className = 'api-card';
            const h4 = document.createElement('h4');
            h4.textContent = title;
            card.appendChild(h4);

            if (rows.length === 0) {
                const p = document.createElement('div');
                p.className = 'empty-hint';
                p.textContent = 'None configured yet';
                card.appendChild(p);
            } else {
                rows.forEach(({method, url, curl}) => {
                    const row = document.createElement('div');
                    row.className = 'api-row';

                    const m = document.createElement('span');
                    m.className = `api-method ${method}`;
                    m.textContent = method;

                    const u = document.createElement('code');
                    u.className = 'api-url';
                    u.textContent = url;

                    const btnUrl = document.createElement('button');
                    btnUrl.className = 'btn-mini';
                    btnUrl.textContent = 'Copy URL';
                    btnUrl.onclick = () => App.copyText(url);

                    const btnCurl = document.createElement('button');
                    btnCurl.className = 'btn-mini';
                    btnCurl.textContent = 'Copy curl';
                    btnCurl.onclick = () => App.copyText(curl);

                    row.append(m, u, btnUrl, btnCurl);
                    card.appendChild(row);
                });
            }
            container.appendChild(card);
        };

        makeCard('Triggers', triggers.map(n => {
            const name = n.data.trigger_name || 'trigger1';
            const url = `${origin}/api/execute_trigger/${encodeURIComponent(st.currentProfile)}/${encodeURIComponent(name)}`;
            return {method: 'POST', url, curl: `curl -X POST "${url}"`};
        }));

        makeCard('Outputs (Full Resolution JPEG)', reads.map(n => {
            const name = n.data.output_name || `img_${n.id}`;
            const url = `${origin}/api/output/${encodeURIComponent(name)}?quality=95`;
            return {method: 'GET', url, curl: `curl -o "${name}.jpg" "${url}"`};
        }));

        makeCard('Cameras (Image / MJPEG Stream / State)', (st.camerasList || []).flatMap(c => {
            const imgUrl = `${origin}/api/image/${c.id}?quality=90`;
            const vidUrl = `${origin}/api/video/${c.id}?w=640&fps=15&quality=80`;
            const stateUrl = `${origin}/api/camera/${c.id}/state`;
            return [
                {method: 'GET', url: imgUrl, curl: `curl -o cam${c.id}.jpg "${imgUrl}"`},
                {method: 'GET', url: vidUrl, curl: `curl "${vidUrl}"`},
                {method: 'GET', url: stateUrl, curl: `curl "${stateUrl}"`}
            ];
        }));
    }
};
