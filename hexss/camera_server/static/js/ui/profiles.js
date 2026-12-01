window.App = window.App || {};

App.profiles = {
    buildPayload() {
        return {
            version: 2,
            cameras: App.state.profileData.cameras || {},
            flow: App.state.editor ? App.state.editor.toJSON() : (App.state.profileData.flow || {id: App.FLOW_ID, nodes: {}})
        };
    },

    async autoSaveGraph(force = false) {
        const st = App.state;
        if (!st.editor || st.isLoading || !st.loadedProfile) return;
        clearTimeout(st.autoSaveTimeout);
        const profile = st.loadedProfile;
        App.setSaveStatus('saving');

        const save = async () => {
            if (st.isLoading || st.loadedProfile !== profile) return;
            try {
                await App.api.saveProfile(profile, this.buildPayload());
                App.setSaveStatus('saved');
                this.checkMigrationBanner();
            } catch (err) {
                App.setSaveStatus('error');
                App.showToast(`Auto-save failed: ${err.message}`, 'error');
            }
        };

        if (force) {
            await save();
        } else {
            st.autoSaveTimeout = setTimeout(save, 800);
        }
    },

    async loadProfileData(profileName) {
        const st = App.state;
        await this.autoSaveGraph(true);
        st.isLoading = true;
        st.loadedProfile = null;
        clearTimeout(st.autoSaveTimeout);

        try {
            const {data, migratedFromV1} = await App.api.getProfile(profileName);
            let flowData = null;
            if (data && data.version === 2) {
                st.profileData = {
                    version: 2,
                    cameras: data.cameras || {},
                    flow: data.flow || {id: App.FLOW_ID, nodes: {}}
                };
                flowData = st.profileData.flow;
            } else if (data && Object.keys(data).length > 0) {
                st.profileData = {
                    version: 2,
                    cameras: {},
                    flow: data
                };
                flowData = data;
            } else {
                st.profileData = {
                    version: 2,
                    cameras: {},
                    flow: {id: App.FLOW_ID, nodes: {}}
                };
            }

            st.editor.clear();
            if (flowData && flowData.nodes && Object.keys(flowData.nodes).length > 0) {
                const ok = await st.editor.fromJSON(flowData);
                if (ok === false) throw new Error('editor.fromJSON failed (incompatible graph)');
            }

            st.currentProfile = profileName;
            st.loadedProfile = profileName;
            st.undoStack = [];
            st.redoStack = [];
            App.setSaveStatus('saved');
            App.camerasPanel.loadFormFromProfile();
            App.camerasPanel.renderLists();
            this.checkMigrationBanner();
            if (st.activeTab === 'api') App.apiPanel.render();
            if (migratedFromV1) {
                App.showToast(`Loaded v1 profile "${profileName}" in memory (will save as v2 on edit)`, 'info');
            }
        } catch (err) {
            App.setSaveStatus('error');
            App.showToast(`Cannot load profile "${profileName}": ${err.message}`, 'error');
        } finally {
            clearTimeout(st.autoSaveTimeout);
            st.isLoading = false;
        }
    },

    async switchProfile(name) {
        await this.loadProfileData(name);
        await this.updateDropdown();
    },

    async createNewProfile() {
        const raw = prompt("Enter new profile name:");
        if (!raw || !raw.trim()) return;
        const st = App.state;
        await this.autoSaveGraph(true);
        st.isLoading = true;
        st.loadedProfile = null;
        clearTimeout(st.autoSaveTimeout);
        try {
            st.editor.clear();
            st.profileData = {version: 2, cameras: {}, flow: st.editor.toJSON()};
            const result = await App.api.saveProfile(raw.trim(), st.profileData);
            st.currentProfile = result.profile;
            st.loadedProfile = result.profile;
            await this.updateDropdown();
            App.camerasPanel.loadFormFromProfile();
            App.setSaveStatus('saved');
            App.showToast(`Created profile "${result.profile}"`, 'success');
        } catch (err) {
            App.showToast(`Create failed: ${err.message}`, 'error');
        } finally {
            st.isLoading = false;
        }
    },

    async renameCurrentProfile() {
        const st = App.state;
        const raw = prompt(`Rename profile "${st.currentProfile}" to:`, st.currentProfile);
        if (!raw || !raw.trim() || raw.trim() === st.currentProfile) return;
        await this.autoSaveGraph(true);
        try {
            const data = await App.api.renameProfile(st.currentProfile, raw.trim());
            st.currentProfile = data.profile;
            st.loadedProfile = data.profile;
            await this.updateDropdown();
            App.showToast(`Renamed to "${data.profile}"`, 'success');
        } catch (err) {
            App.showToast(`Rename failed: ${err.message}`, 'error');
        }
    },

    async duplicateCurrentProfile() {
        const st = App.state;
        const raw = prompt(`Duplicate "${st.currentProfile}" as:`, `${st.currentProfile}_copy`);
        if (!raw || !raw.trim()) return;
        await this.autoSaveGraph(true);
        try {
            const data = await App.api.duplicateProfile(st.currentProfile, raw.trim());
            await this.loadProfileData(data.profile);
            await this.updateDropdown();
            App.showToast(`Duplicated as "${data.profile}"`, 'success');
        } catch (err) {
            App.showToast(`Duplicate failed: ${err.message}`, 'error');
        }
    },

    async deleteCurrentProfile() {
        const st = App.state;
        if (!confirm(`Delete profile "${st.currentProfile}"? (A .bak backup will be kept)`)) return;
        try {
            await App.api.deleteProfile(st.currentProfile);
            st.loadedProfile = null;
            const info = await App.api.getSystemInfo();
            st.currentProfile = info.profiles[0] || 'default';
            await this.loadProfileData(st.currentProfile);
            await this.updateDropdown();
            App.showToast('Profile deleted', 'info');
        } catch (err) {
            App.showToast(`Delete failed: ${err.message}`, 'error');
        }
    },

    exportCurrentProfile() {
        window.open(`/api/profile/${encodeURIComponent(App.state.currentProfile)}/export`, '_blank');
    },

    triggerImport() {
        const inp = document.getElementById('profile-import-input');
        if (inp) {
            inp.value = '';
            inp.click();
        }
    },

    async handleImportFile(event) {
        const file = event.target.files && event.target.files[0];
        if (!file) return;
        try {
            const text = await file.text();
            const parsed = JSON.parse(text);
            const defaultName = file.name.replace(/\.json$/i, '');
            const name = prompt('Import profile as:', defaultName);
            if (!name || !name.trim()) return;
            const res = await App.api.importProfile(name.trim(), parsed);
            await this.loadProfileData(res.profile);
            await this.updateDropdown();
            App.showToast(`Imported "${res.profile}"`, 'success');
        } catch (err) {
            App.showToast(`Import failed: ${err.message}`, 'error');
        }
    },

    async setAsStartup() {
        try {
            const res = await App.api.setStartupConfig({startup_profile: App.state.currentProfile});
            App.state.startupProfile = res.startup_profile;
            this.updateStartupBadge();
            App.showToast(`Startup profile set to "${res.startup_profile}"`, 'success');
        } catch (err) {
            App.showToast(`Failed: ${err.message}`, 'error');
        }
    },

    async testStartup() {
        try {
            await this.autoSaveGraph(true);
            const res = await App.api.executeStartup(App.state.currentProfile);
            const runs = res.runs || [];
            if (runs.length === 0) {
                App.showToast('No Start or "Run on startup" Trigger nodes in this profile', 'info');
            } else {
                runs.forEach(r => App.log.applyExecutionResult(`${r.trigger_executed} (startup)`, r));
                App.showToast(`Executed ${runs.length} startup flow(s)`, 'success');
            }
            await App.camerasPanel.pollStates();
        } catch (err) {
            App.showToast(`Startup test failed: ${err.message}`, 'error');
        }
    },

    updateStartupBadge() {
        const btn = document.getElementById('btn-set-startup');
        if (!btn) return;
        const isStartup = App.state.startupProfile === App.state.currentProfile;
        btn.textContent = isStartup ? '★ Startup' : 'Set Startup';
        btn.title = isStartup
            ? `Current startup profile (${App.state.startupProfile})`
            : `Set "${App.state.currentProfile}" as startup profile (currently: ${App.state.startupProfile})`;
    },

    async updateDropdown() {
        const data = await App.api.getSystemInfo();
        App.state.startupProfile = data.startup_profile || App.state.startupProfile;
        const select = document.getElementById('profile-select');
        select.innerHTML = '';
        data.profiles.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p;
            opt.textContent = p === App.state.startupProfile ? `${p} ★` : p;
            if (p === App.state.currentProfile) opt.selected = true;
            select.appendChild(opt);
        });
        this.updateStartupBadge();
    },

    _findStartPropsToMigrate() {
        const editor = App.state.editor;
        if (!editor) return [];
        const flow = editor.toJSON();
        const nodes = flow.nodes || {};
        const startIds = Object.keys(nodes).filter(nid => nodes[nid].name === 'Start');
        const settingsProps = new Set(['CAP_PROP_FRAME_WIDTH', 'CAP_PROP_FRAME_HEIGHT', 'CAP_PROP_FOURCC', 'CAP_PROP_FPS']);
        const found = [];

        const walk = (nid, visited) => {
            const node = nodes[nid];
            if (!node) return;
            const conns = node.outputs?.trigger_out?.connections || node.outputs?.trigger?.connections || [];
            for (const c of conns) {
                const nextId = String(c.node);
                if (visited.has(nextId)) continue;
                visited.add(nextId);
                const nextNode = nodes[nextId];
                if (nextNode && nextNode.name === 'Prop' && settingsProps.has(nextNode.data?.prop_name)) {
                    let camId = nextNode.data?.cam_id;
                    if (camId === undefined || camId === null) {
                        const camConn = nextNode.inputs?.cam?.connections?.[0];
                        if (camConn) camId = nodes[String(camConn.node)]?.data?.cam_id;
                    }
                    if (camId !== undefined && camId !== null) {
                        found.push({
                            nodeId: nextId,
                            camId: Number(camId),
                            propName: nextNode.data.prop_name,
                            propVal: nextNode.data.prop_val
                        });
                    }
                }
                walk(nextId, visited);
            }
        };
        startIds.forEach(sid => walk(sid, new Set([sid])));
        return found;
    },

    checkMigrationBanner() {
        const banner = document.getElementById('migration-banner');
        if (!banner) return;
        const found = this._findStartPropsToMigrate();
        banner.style.display = found.length > 0 ? 'flex' : 'none';
    },

    async migrateStartSettingsToCameras() {
        const found = this._findStartPropsToMigrate();
        if (found.length === 0) return;
        const propKeyMap = {
            CAP_PROP_FRAME_WIDTH: 'width',
            CAP_PROP_FRAME_HEIGHT: 'height',
            CAP_PROP_FOURCC: 'fourcc',
            CAP_PROP_FPS: 'fps'
        };
        for (const item of found) {
            const cfg = App.camerasPanel.getCameraConfig(item.camId);
            cfg.auto_connect = true;
            cfg.settings = cfg.settings || {};
            cfg.settings[propKeyMap[item.propName]] = item.propVal;
        }
        App.camerasPanel.loadFormFromProfile();
        App.camerasPanel.renderLists();
        await this.autoSaveGraph(true);
        const banner = document.getElementById('migration-banner');
        if (banner) banner.style.display = 'none';
        App.showToast(`Copied ${found.length} startup setting(s) into Cameras config`, 'success');
    }
};
