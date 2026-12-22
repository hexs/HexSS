$(document).ready(function () {
    let isNewFile = false;
    let editPath = '';                         // path ของไฟล์ที่กำลังแก้ (ว่างถ้าเป็นไฟล์ใหม่)
    let editOriginal = {name: '', content: ''};
    let editMtime = '';                        // mtime ตอนเปิดไฟล์ (ให้ server เช็กว่ามีคนแก้ไฟล์ซ้อน)
    let editNewline = '';                      // 'crlf' | 'lf' | '' ของไฟล์เดิม (เขียนกลับให้ตรง)
    let currentPath = '';                      // '' = หน้ารายชื่อไดร์ฟ
    let lastGoodPath = '';                     // path ล่าสุดที่โหลดสำเร็จ (ไว้ย้อนกลับเมื่อเปิดไม่ได้)
    let iconMap = {};
    let listReq = null;                        // request รายการไฟล์ที่กำลังรอ (ไว้ abort ตัวเก่า)

    let items = [];                            // รายการล่าสุดจาก server (ก่อน filter/sort)
    let homeSections = null;                   // รายการแบ่งหมวดสำหรับหน้า Home (Drives / Quick Access)
    let itemsByPath = new Map();
    let visiblePaths = [];                     // path ของแถวที่เลือกได้ ตามลำดับที่เห็น (หลัง filter/sort)
    let selected = new Set();                  // path ที่เลือกอยู่ (เป็น subset ของ visiblePaths เสมอ)
    let anchorPath = null;                     // จุดเริ่มของ Shift+click / Shift+ลูกศร
    let cursorPath = null;                     // แถวที่ลูกศรขึ้น/ลงอยู่ตอนนี้
    let filterText = '';
    let sortKey = 'name';
    let sortDir = 1;                           // 1 = น้อย->มาก, -1 = มาก->น้อย

    const TEXT_EXT = /\.(txt|md|js|ts|jsx|tsx|py|html|css|json|xml|csv|log|gitignore|ini|cfg|conf|yml|yaml|toml|sh|bat|c|h|cpp|java|go|rs|sql)$/i;
    const IMAGE_EXT = new Set(['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'ico', 'avif']);
    const DB_EXT = new Set(['db', 'sqlite', 'sqlite3', 'db3']);
    const NEWTAB_EXT = new Set(['pdf', 'mp4', 'webm', 'ogv', 'ogg', 'mp3', 'wav', 'm4a', 'flac']);   // ให้ตัวเล่นของเบราว์เซอร์จัดการ
    const MAX_DOWNLOAD_ITEMS = 100;            // ส่ง path ผ่าน URL จึงจำกัดจำนวนไว้ (server จำกัด 500)

    try {
        const s = JSON.parse(localStorage.getItem('fm-sort') || 'null');
        if (s && ['name', 'type', 'size', 'mtime'].includes(s.key)) {
            sortKey = s.key;
            sortDir = s.dir === -1 ? -1 : 1;
        }
    } catch (e) { /* localStorage ใช้ไม่ได้ก็ข้ามไป */ }

    // ------------------------------------------------------------ helpers
    function formatSize(n) {
        if (n === null || n === undefined) return '-';
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
        if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + ' MB';
        return (n / 1024 / 1024 / 1024).toFixed(1) + ' GB';
    }

    function formatDate(sec) {
        if (sec === null || sec === undefined) return '';
        const d = new Date(sec * 1000);
        if (isNaN(d.getTime())) return '';
        const p = n => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
    }

    function joinPath(base, name) {
        return base.endsWith('/') ? base + name : base + '/' + name;
    }

    function dirname(p) {
        return p.substring(0, p.lastIndexOf('/') + 1);
    }

    function baseName(p) {
        return p.split('/').filter(Boolean).pop() || p;
    }

    function extOf(name) {
        const i = name.lastIndexOf('.');
        return i > 0 ? name.slice(i + 1).toLowerCase() : '';
    }

    function pageUrl(p) {
        return p ? '/?p=' + encodeURIComponent(p) : '/';
    }

    function fileUrl(p) {
        return '/file?p=' + encodeURIComponent(p);
    }

    function errMsg(x, fallback) {
        return (x && x.responseJSON && x.responseJSON.error) || fallback || (x && x.statusText) || 'Unknown error';
    }

    function listNames(arr, max) {
        max = max || 5;
        const shown = arr.slice(0, max).join('\n');
        return arr.length > max ? `${shown}\n...and ${arr.length - max} more` : shown;
    }

    // อุปกรณ์สัมผัส (นิ้วเป็นตัวชี้หลัก): ดับเบิลแท็ปไม่เสถียร จึงให้แตะครั้งเดียวเปิดเลย
    function isCoarse() {
        return !!(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
    }

    function urlOfPath(path) {
        return itemType(path) === 'dir' ? pageUrl(path) : fileUrl(path);
    }

    function itemType(path) {
        const it = itemsByPath.get(path);
        return it ? it.type : null;
    }

    // แยก path เป็น breadcrumb: รองรับ C:/..., //host/share/..., /home/...
    function buildCrumbs(p) {
        if (!p) return [];
        let root, rest, label, m;
        if ((m = p.match(/^([A-Za-z]:)\/?(.*)$/))) {
            root = m[1] + '/'; rest = m[2]; label = m[1];
        } else if ((m = p.match(/^\/\/([^/]+)\/?(.*)$/))) {
            root = '//' + m[1]; rest = m[2]; label = '//' + m[1];
        } else {
            root = '/'; rest = p.replace(/^\/+/, ''); label = '/';
        }
        const crumbs = [{name: label, path: root}];
        let acc = root;
        rest.split('/').filter(Boolean).forEach(part => {
            acc = joinPath(acc, part);
            crumbs.push({name: part, path: acc});
        });
        return crumbs;
    }

    // ------------------------------------------------------------ dialogs + toast (แทน alert / confirm / prompt)
    let dialogQueue = Promise.resolve();       // ซ้อนหลาย dialog -> ขึ้นทีละอัน
    let dialogHandlers = null;                 // != null ระหว่างที่ dialog เปิดอยู่

    function showDialog(o, resolve) {
        const $d = $('#dialog');
        const $input = $('#dialog-input');
        $('#dialog-title').text(o.title || '');
        $('#dialog-message').text(o.message || '');
        $input.toggle(!!o.input).val(o.value || '');
        $('#dialog-ok').text(o.okText || 'OK').toggleClass('btn-danger', !!o.danger).toggleClass('btn-primary', !o.danger);
        $('#dialog-cancel').text(o.cancelText || 'Cancel').toggle(!o.hideCancel);

        const finish = value => {
            dialogHandlers = null;
            $d.hide();
            $('#dialog-ok, #dialog-cancel').off('.dlg');
            resolve(value);
        };
        const ok = () => finish(o.input ? $input.val() : true);
        const cancel = () => finish(o.input ? null : false);
        dialogHandlers = {ok: ok, cancel: cancel};
        $('#dialog-ok').off('.dlg').on('click.dlg', ok);
        $('#dialog-cancel').off('.dlg').on('click.dlg', cancel);
        $d.show();
        if (o.input) $input.trigger('focus').trigger('select');
        else $('#dialog-ok').trigger('focus');
    }

    function openDialog(o) {
        const p = dialogQueue.then(() => new Promise(resolve => showDialog(o, resolve)));
        dialogQueue = p.catch(() => {});
        return p;
    }

    const dialogAlert = (title, message) => openDialog({title: title, message: message, hideCancel: true});
    const dialogConfirm = (title, message, opts) => openDialog(Object.assign({title: title, message: message}, opts));
    const dialogPrompt = (title, message, value) => openDialog({title: title, message: message, input: true, value: value});

    function toast(msg, type, ms) {
        const $t = $('<div class="toast">').addClass(type || '').text(msg).appendTo('#toast-container');
        const kill = () => $t.fadeOut(150, () => $t.remove());
        $t.on('click', kill);
        setTimeout(kill, ms || (type === 'error' ? 6000 : 3000));
    }

    // ------------------------------------------------------------ selection
    function syncSelectionUI() {
        $('#file-list-body .file-row[data-path]').each(function () {
            const on = selected.has(this.getAttribute('data-path'));
            this.classList.toggle('selected', on);
            this.setAttribute('aria-selected', on ? 'true' : 'false');
            const cb = this.querySelector('.row-check');
            if (cb) cb.checked = on;
        });
        const total = visiblePaths.length;
        const n = selected.size;
        const all = document.getElementById('select-all');
        if (all) {
            all.checked = total > 0 && n === total;
            all.indeterminate = n > 0 && n < total;
        }
        $('#selection-count').text(n + ' selected');
        $('#selection-bar').toggleClass('visible', n > 0);
    }

    function setSelection(paths, anchor) {
        selected = new Set(paths);
        if (anchor !== undefined) {
            anchorPath = anchor;
            cursorPath = anchor;
        }
        syncSelectionUI();
    }

    function clearSelection() {
        selected = new Set();
        anchorPath = null;
        cursorPath = null;
        syncSelectionUI();
    }

    function toggleSelect(path) {
        if (selected.has(path)) selected.delete(path);
        else selected.add(path);
        anchorPath = path;
        cursorPath = path;
        syncSelectionUI();
    }

    function selectRange(from, to, additive) {
        const a = visiblePaths.indexOf(from);
        const b = visiblePaths.indexOf(to);
        if (a < 0 || b < 0) return setSelection([to], to);
        const range = visiblePaths.slice(Math.min(a, b), Math.max(a, b) + 1);
        selected = additive ? new Set([...selected, ...range]) : new Set(range);
        cursorPath = to;
        syncSelectionUI();
    }

    // คลิกแถว (นอกลิงก์): คลิกเฉย ๆ = เลือกอันเดียว, Ctrl = สลับ, Shift = เลือกช่วง ; checkbox = สลับ
    $('#file-list-body').on('click', '.file-row[data-path]', function (e) {
        if ($(e.target).closest('a').length) return;   // ลิงก์ = เปิด/นำทาง ตามเดิม
        const path = $(this).attr('data-path');
        const isCheck = $(e.target).is('.row-check');
        if (isCoarse() && !isCheck) {            // จอสัมผัส: แตะ = เปิด ; เลือกด้วย checkbox
            openItem(path);
            return;
        }
        if (e.shiftKey && anchorPath) selectRange(anchorPath, path, e.ctrlKey || e.metaKey);
        else if (isCheck || e.ctrlKey || e.metaKey) toggleSelect(path);
        else setSelection([path], path);
    });

    $('#select-all').on('change', function () {
        if (this.checked) setSelection(visiblePaths, anchorPath);
        else clearSelection();
    });

    $('#sel-download').click(() => downloadItems(Array.from(selected)));
    $('#sel-delete').click(() => deleteItems(Array.from(selected)));
    $('#sel-clear').click(clearSelection);

    // ------------------------------------------------------------ rendering
    function renderBreadcrumbs() {
        const $bc = $('#breadcrumbs').empty();
        $('<a class="crumb-link nav">').attr('href', pageUrl('')).attr('data-nav', '').text('Home').appendTo($bc);
        const crumbs = buildCrumbs(currentPath);
        const posixRoot = crumbs.length > 0 && crumbs[0].path === '/';
        crumbs.forEach((c, i) => {
            if (posixRoot && i === 0) {
                if (crumbs.length === 1) {
                    $('<span class="separator">').text('/').appendTo($bc);
                    $('<a class="crumb-link nav">').attr('href', pageUrl('/')).attr('data-nav', '/').text('Root').appendTo($bc);
                }
                return;   // ไม่แสดง '/' ซ้ำเป็น 'Home / / / home'
            }
            $('<span class="separator">').text('/').appendTo($bc);
            const $a = $('<a class="crumb-link nav">').attr('href', pageUrl(c.path)).attr('data-nav', c.path)
                .text(c.name);
            if (i < crumbs.length - 1) $a.attr('data-drop', c.path);   // เป้าหมายการ drop
            $a.appendTo($bc);
        });
    }

    function makeHomeRow(item, sectionId) {
        const $row = $('<div class="file-row item-directory" role="row">').attr('data-nav', item.path);
        $('<div class="col-check">').appendTo($row);
        const $name = $('<div class="col-name">').appendTo($row);
        $('<img class="item-icon">').attr('src', '/static/icon/folder.svg').attr('alt', '').attr('draggable', 'false').appendTo($name);
        $('<span class="name">').text(item.name).appendTo($name);
        const typeLabel = sectionId === 'drives' ? (item.drive_type || 'Drive') : 'Folder';
        $('<div class="col-type">').text(typeLabel).appendTo($row);
        $('<div class="col-size">').text('-').appendTo($row);
        $('<div class="col-mtime">').text('').appendTo($row);
        $('<div class="col-path">').attr('title', item.path).text(item.path).appendTo($row);
        return $row;
    }

    function makeRow(opts) {
        // opts: {kind: 'up'|'dir'|'file', name, path, size, mtime, href, nav}
        const selectable = opts.kind !== 'up' && !!currentPath;
        const $row = $('<div class="file-row" role="row">');
        const $chk = $('<div class="col-check">').appendTo($row);
        if (selectable) {
            $('<input type="checkbox" class="row-check" tabindex="-1" aria-label="Select">').appendTo($chk);
        }
        const $name = $('<div class="col-name">').appendTo($row);
        let icon = '/static/icon/folder.svg';

        if (opts.kind === 'file') {
            const lower = opts.name.toLowerCase();
            const suffix = lower.includes('.') ? lower.substring(lower.lastIndexOf('.')) : '';
            icon = '/static/icon/' + (iconMap[suffix] || 'file.svg');
        }

        $('<img class="item-icon">').attr('src', icon).attr('alt', '').attr('draggable', 'false').appendTo($name);
        $('<span class="name">').text(opts.name).appendTo($name);
        if (opts.nav !== undefined) $row.attr('data-nav', opts.nav);   // โฟลเดอร์/ไดร์ฟ/".." เปิดด้วยการดับเบิลคลิก
        if (opts.kind === 'up') $row.addClass('item-up');

        $('<div class="col-type">').text(opts.kind === 'up' ? 'Up' : opts.kind === 'dir' ? 'Folder' : 'File').appendTo($row);
        $('<div class="col-size">').text(opts.kind === 'file' ? formatSize(opts.size) : '-').appendTo($row);
        $('<div class="col-mtime">').text(selectable ? formatDate(opts.mtime) : '').appendTo($row);
        $('<div class="col-path">').text('').appendTo($row);

        if (opts.kind === 'dir') $row.addClass('item-directory');
        if (opts.kind === 'file') $row.addClass('item-file');
        if (selectable) {
            $row.attr('data-path', opts.path).attr('draggable', 'true');
            if (opts.kind === 'dir') $row.attr('data-drop', opts.path);
        }
        if (opts.kind === 'up' && opts.nav) $row.attr('data-drop', opts.nav);   // ".." = ย้ายขึ้นโฟลเดอร์แม่
        return $row;
    }

    function sortedFiltered() {
        const q = filterText.trim().toLowerCase();
        const list = q ? items.filter(c => c.name.toLowerCase().includes(q)) : items.slice();
        // numeric: file2 มาก่อน file10
        const cmpName = (a, b) => a.name.localeCompare(b.name, undefined, {numeric: true, sensitivity: 'base'});
        list.sort((a, b) => {
            if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;   // โฟลเดอร์มาก่อนเสมอ
            let r = 0;
            if (sortKey === 'mtime') r = (a.mtime || 0) - (b.mtime || 0);
            else if (sortKey === 'size' && a.type === 'file') r = (a.size || 0) - (b.size || 0);
            else if (sortKey === 'type' && a.type === 'file') r = extOf(a.name).localeCompare(extOf(b.name));
            else if (sortKey === 'name') r = cmpName(a, b);
            if (r !== 0) return r * sortDir;
            return cmpName(a, b);                                      // เท่ากัน -> ตามชื่อ (น้อย->มาก เสมอ)
        });
        return list;
    }

    function updateSortIndicators() {
        $('.file-list-header [data-sort]').each(function () {
            const on = $(this).attr('data-sort') === sortKey;
            $(this).find('.sort-ind').text(on ? (sortDir === 1 ? '▲' : '▼') : '');
        });
    }

    function renderList() {
        const $body = $('#file-list-body').empty();
        $('.file-list-container').toggleClass('is-home', !currentPath);

        if (!currentPath && homeSections) {
            visiblePaths = [];
            selected = new Set();
            anchorPath = null;
            cursorPath = null;
            let count = 0;
            homeSections.forEach(sec => {
                if (!sec.items || !sec.items.length) return;
                $('<div class="home-section-header">').text(sec.title).appendTo($body);
                sec.items.forEach(it => {
                    $body.append(makeHomeRow(it, sec.id));
                    count++;
                });
            });
            if (count === 0) {
                $body.append($('<div class="file-row">').append(
                    $('<div class="col-name empty-note">').text('(empty)')
                ));
            }
            updateSortIndicators();
            syncSelectionUI();
            return;
        }

        if (currentPath) {
            const crumbs = buildCrumbs(currentPath);
            const parent = crumbs.length > 1 ? crumbs[crumbs.length - 2].path : '';
            $body.append(makeRow({kind: 'up', name: '...', href: pageUrl(parent), nav: parent}));
        }

        const list = sortedFiltered();
        visiblePaths = currentPath ? list.map(c => c.path) : [];
        // ของที่ถูก filter ออกจากหน้าจอ ต้องไม่ค้างอยู่ใน selection (กันลบ/ย้ายของที่มองไม่เห็น)
        const vis = new Set(visiblePaths);
        selected = new Set(Array.from(selected).filter(p => vis.has(p)));
        if (anchorPath && !vis.has(anchorPath)) anchorPath = null;
        if (cursorPath && !vis.has(cursorPath)) cursorPath = null;

        const rows = list.map(c => (c.type === 'dir'
            ? makeRow({kind: 'dir', name: c.name, path: c.path, mtime: c.mtime, href: pageUrl(c.path), nav: c.path})
            : makeRow({kind: 'file', name: c.name, path: c.path, size: c.size, mtime: c.mtime, href: fileUrl(c.path)})
        )[0]);
        $body.append(rows);

        if (list.length === 0) {
            $body.append($('<div class="file-row">').append(
                $('<div class="col-name empty-note">').text(filterText.trim() ? '(no matches)' : '(empty)')
            ));
        }
        updateSortIndicators();
        syncSelectionUI();
    }

    function setItems(children) {
        items = children || [];
        itemsByPath = new Map(items.map(c => [c.path, c]));
        renderList();
    }

    function failLoad(msg) {
        dialogAlert('Cannot open', msg);
        if (currentPath !== lastGoodPath) {
            // เปิดโฟลเดอร์ไม่ได้ (เช่น ไม่มีสิทธิ์) -> กลับไปโฟลเดอร์ล่าสุดที่ใช้ได้
            currentPath = lastGoodPath;
            history.replaceState({p: currentPath}, '', pageUrl(currentPath));
            refresh();
        } else {
            setItems([]);
        }
    }

    function refresh(quiet) {
        quiet = (quiet === true);   // .done(refresh) ส่ง data เข้ามา ต้องเทียบ === true
        renderBreadcrumbs();
        $('#toolbar').toggle(!!currentPath);   // หน้า Home: ไม่ต้องมีปุ่มอัปโหลด/สร้าง
        $('#select-all').css('visibility', currentPath ? 'visible' : 'hidden');
        $('.file-list-container').toggleClass('is-home', !currentPath);
        document.title = currentPath ? currentPath : 'File Manager';
        // พื้นที่รายการทั้งก้อน = เป้าหมาย drop ของโฟลเดอร์ปัจจุบัน (ไว้ลากมาวางจากอีกหน้าต่าง)
        if (currentPath) $('.file-list-container').attr('data-drop', currentPath);
        else $('.file-list-container').removeAttr('data-drop');
        if (!quiet) {
            homeSections = null;
            $('#file-list-body').html('<div class="file-row"><div class="col-name empty-note">Loading...</div></div>');
        }

        if (listReq) listReq.abort();          // กันคำตอบเก่ามาทับโฟลเดอร์ใหม่
        const reqPath = currentPath;
        listReq = $.getJSON('/api/iterdir', {p: reqPath})
            .done(function (data) {
                if (data.success) {
                    lastGoodPath = reqPath;
                    homeSections = (!reqPath && Array.isArray(data.sections)) ? data.sections : null;
                    setItems(data.children);
                } else {
                    failLoad(data.error);
                }
            })
            .fail(function (x, status, err) {
                if (status === 'abort') return;
                failLoad(errMsg(x, err));
            });
    }

    function navigate(p, push = true) {
        currentPath = p || '';
        filterText = '';
        $('#filter-input').val('');
        clearSelection();
        if (push) history.pushState({p: currentPath}, '', pageUrl(currentPath));
        refresh();
    }

    // คลิกลิงก์โฟลเดอร์/breadcrumb -> โหลดผ่าน API โดยไม่รีเฟรชหน้า
    $(document).on('click', 'a.nav', function (e) {
        if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return; // ให้เปิดแท็บใหม่ได้ตามปกติ
        e.preventDefault();
        navigate($(this).attr('data-nav'));
    });

    window.addEventListener('popstate', function () {
        navigate(new URLSearchParams(location.search).get('p') || '', false);
    });

    // ---- เรียงตามคอลัมน์ + ช่องกรองชื่อ
    $('.file-list-header').on('click', '[data-sort]', function () {
        if (!currentPath) return;
        const key = $(this).attr('data-sort');
        if (sortKey === key) {
            sortDir = -sortDir;
        } else {
            sortKey = key;
            sortDir = (key === 'size' || key === 'mtime') ? -1 : 1;   // ขนาด/วันที่: เริ่มจากมาก/ใหม่สุดก่อน
        }
        try { localStorage.setItem('fm-sort', JSON.stringify({key: sortKey, dir: sortDir})); } catch (e) { /* ignore */ }
        renderList();
    });

    let filterTimer = null;
    $('#filter-input').on('input', function () {
        const v = this.value;
        clearTimeout(filterTimer);
        filterTimer = setTimeout(() => {   // debounce: โฟลเดอร์ใหญ่ ๆ จะไม่วาดใหม่ทุกตัวอักษร
            filterText = v;
            renderList();
        }, 120);
    });

    // ------------------------------------------------------------ context menu
    function updateContextMenu() {
        const paths = Array.from(selected);
        const single = paths.length === 1;
        const isFile = single && itemType(paths[0]) === 'file';
        $('#open-option, #newtab-option').toggle(single);
        $('#newwin-option').toggle(single && itemType(paths[0]) === 'dir');
        $('#rename-option').toggle(single);
        $('#edit-option').toggle(isFile && TEXT_EXT.test(paths[0]));
        $('#extract-option').toggle(isFile && /\.zip$/i.test(paths[0]));
        $('#download-option').text(paths.length > 1 ? `Download as zip (${paths.length})` : 'Download');
        $('#delete-option').text(paths.length > 1 ? `Delete (${paths.length})` : 'Delete');
    }

    $('#file-list-body').on('contextmenu', '.file-row[data-path]', function (e) {
        e.preventDefault();
        const path = $(this).attr('data-path');
        if (!selected.has(path)) setSelection([path], path);   // คลิกขวานอก selection = เลือกอันนั้นอันเดียว
        updateContextMenu();

        // วัดขนาดเมนูแล้วดันกลับเข้าจอ ไม่ให้ล้นขอบ
        const $m = $('#context-menu').css({display: 'block', left: 0, top: 0});
        const maxLeft = $(window).scrollLeft() + $(window).width() - $m.outerWidth() - 8;
        const maxTop = $(window).scrollTop() + $(window).height() - $m.outerHeight() - 8;
        $m.css({left: Math.max(0, Math.min(e.pageX, maxLeft)), top: Math.max(0, Math.min(e.pageY, maxTop))});
    });

    function hideContextMenu() {
        $('#context-menu').hide();
    }

    $(document).on('click', hideContextMenu);
    $(window).on('scroll resize', hideContextMenu);

    // ------------------------------------------------------------ change notifications
    // ทุกการแก้ไข: รีเฟรชหน้านี้แบบเงียบ ๆ + บอกหน้าต่างอื่น (origin เดียวกัน) ให้รีเฟรชตาม
    const channel = ('BroadcastChannel' in window) ? new BroadcastChannel('hexss-file-manager') : null;
    if (channel) channel.onmessage = () => refresh(true);

    function afterChange() {
        refresh(true);
        if (channel) channel.postMessage('changed');
    }

    // ------------------------------------------------------------ actions
    function goUp() {
        if (!currentPath) return;
        const crumbs = buildCrumbs(currentPath);
        navigate(crumbs.length > 1 ? crumbs[crumbs.length - 2].path : '');
    }

    // นามสกุลที่ไม่รู้จัก: ลองอ่านเป็นข้อความ (ต้องเป็น UTF-8 และไม่ใหญ่เกินกำหนด) ไม่ได้ก็ดาวน์โหลด
    function openUnknown(path) {
        $.get(`/edit?path=${encodeURIComponent(path)}`)
            .done(function (data) {
                if (data.success) editFile(path, data);
                else downloadItems([path]);
            })
            .fail(function (x) {
                if (x.status === 413 || x.status === 415) {
                    toast('Not a text file - downloading');
                    downloadItems([path]);
                } else {
                    dialogAlert('Failed to open', errMsg(x));
                }
            });
    }

    // ดับเบิลคลิก / Enter / (จอสัมผัส) แตะ  -> เปิดตามชนิดของรายการ
    function openItem(path) {
        if (itemType(path) === 'dir') return navigate(path);
        const ext = extOf(baseName(path));
        if (IMAGE_EXT.has(ext)) return openImageViewer(path);
        if (DB_EXT.has(ext)) return openDatabase(path);
        if (TEXT_EXT.test(path)) return editFile(path);
        if (NEWTAB_EXT.has(ext)) return void window.open(fileUrl(path), '_blank', 'noopener');
        if (ext === 'zip') return extractFile(path);
        openUnknown(path);
    }

    $('#file-list-body').on('dblclick', '.file-row', function (e) {
        if ($(e.target).is('.row-check') || e.ctrlKey || e.shiftKey || e.metaKey) return;
        const path = $(this).attr('data-path');
        const nav = $(this).attr('data-nav');
        if (path) openItem(path);
        else if (nav !== undefined) navigate(nav);   // ".." และรายชื่อไดร์ฟ
    });

    // แถว ".." กับไดร์ฟ (ไม่มี data-path): จอสัมผัสแตะครั้งเดียวเปิด
    $('#file-list-body').on('click', '.file-row[data-nav]:not([data-path])', function () {
        if (isCoarse()) navigate($(this).attr('data-nav'));
    });

    // คลิกกลางที่แถว = เปิดแท็บใหม่ (โฟลเดอร์/ไฟล์) ; กัน autoscroll ของปุ่มกลางด้วย
    $('#file-list-body').on('mousedown', '.file-row', function (e) {
        if (e.button === 1) e.preventDefault();
    });
    $('#file-list-body').on('auxclick', '.file-row', function (e) {
        if (e.button !== 1) return;
        e.preventDefault();
        const path = $(this).attr('data-path');
        const nav = $(this).attr('data-nav');
        if (path) window.open(urlOfPath(path), '_blank', 'noopener');
        else if (nav !== undefined) window.open(pageUrl(nav), '_blank', 'noopener');
    });

    // ลูกศรขึ้น/ลง เลื่อนแถวที่เลือก (Shift = ขยายช่วง)
    function moveCursor(dir, extend, e) {
        if (!currentPath || !visiblePaths.length) return;
        e.preventDefault();
        const idx = visiblePaths.indexOf(cursorPath);
        const next = idx < 0 ? (dir > 0 ? 0 : visiblePaths.length - 1)
            : Math.max(0, Math.min(visiblePaths.length - 1, idx + dir));
        const p = visiblePaths[next];
        if (extend && anchorPath) selectRange(anchorPath, p, false);
        else setSelection([p], p);
        const row = $('#file-list-body .file-row[data-path]').filter(function () {
            return this.getAttribute('data-path') === p;
        })[0];
        if (row && row.scrollIntoView) row.scrollIntoView({block: 'nearest'});
    }

    function downloadItems(paths) {
        if (!paths.length) return;
        if (paths.length > MAX_DOWNLOAD_ITEMS) {
            return toast(`Select at most ${MAX_DOWNLOAD_ITEMS} items to download at once`, 'error');
        }
        window.location.href = '/download?' + paths.map(p => 'path=' + encodeURIComponent(p)).join('&');
    }

    async function renameItem(path) {
        const oldName = baseName(path);
        const newName = ((await dialogPrompt('Rename', 'Enter new name:', oldName)) || '').trim();
        if (!newName || newName === oldName) return;
        if (/[\\/]/.test(newName)) return dialogAlert('Invalid name', 'Name cannot contain / or \\');

        $.post('/rename', {old_path: path, new_path: dirname(path) + newName})
            .done(function () {
                afterChange();
                toast('Renamed', 'success');
            })
            .fail(x => dialogAlert('Failed to rename', errMsg(x)));
    }

    async function deleteItems(paths) {
        if (!paths.length) return;
        const dirs = paths.filter(p => itemType(p) === 'dir').length;
        let msg = paths.length === 1
            ? `Delete "${baseName(paths[0])}"?`
            : `Delete ${paths.length} items?\n\n${listNames(paths.map(p => '• ' + baseName(p)), 6)}`;
        if (dirs) msg += '\n\nFolders are deleted together with everything inside them.';
        if (await dialogConfirm('Delete', msg, {danger: true, okText: 'Delete'})) sendDelete(paths, false);
    }

    function sendDelete(paths, permanent) {
        const data = {path: paths};
        if (permanent) data.permanent = '1';
        $.ajax({url: '/delete', type: 'POST', traditional: true, data: data})
            .done(res => handleDeleteResult(res))
            .fail(x => handleDeleteResult(x.responseJSON || {error: errMsg(x)}));
    }

    async function handleDeleteResult(res) {
        const deleted = (res.deleted || []).length;
        const errors = res.errors || [];
        const needPerm = res.needs_permanent || [];
        afterChange();

        if (errors.length) {
            await dialogAlert('Some items could not be deleted',
                listNames(errors.map(er => `${baseName(er.path)}: ${er.error}`)));
        } else if (res.error && !needPerm.length) {
            await dialogAlert('Failed to delete', res.error);
        }
        if (needPerm.length) {
            const why = res.trash_error ? ` (${res.trash_error})` : '';
            const ok = await dialogConfirm('Cannot move to trash',
                `${needPerm.length} item(s) cannot be moved to the trash${why}.\n\n` +
                `${listNames(needPerm.map(baseName))}\n\nDelete them permanently? This cannot be undone.`,
                {danger: true, okText: 'Delete permanently'});
            if (ok) sendDelete(needPerm, true);
        } else if (deleted && !errors.length) {
            toast(res.mode === 'trash' ? `Moved ${deleted} item(s) to trash` : `Deleted ${deleted} item(s)`, 'success');
        }
    }

    async function createFolder() {
        const folderName = ((await dialogPrompt('New Folder', 'Enter folder name:', '')) || '').trim();
        if (!folderName) return;
        $.post('/create_folder', {path: joinPath(currentPath, folderName)})
            .done(function (data) {
                if (data.success) afterChange();
                else dialogAlert('Failed to create folder', data.error || 'Unknown error');
            })
            .fail(x => dialogAlert('Failed to create folder', errMsg(x)));
    }

    // ------------------------------------------------------------ edit modal
    function openEditModal(title, name, content) {
        editOriginal = {name: name, content: content};
        $('#edit-title').text(title);
        $('#file-name').val(name);
        $('#edit-content').val(content);
        $('#edit-modal').show();
        (name ? $('#edit-content') : $('#file-name')).trigger('focus');
    }

    function isEditDirty() {
        return $('#file-name').val() !== editOriginal.name || $('#edit-content').val() !== editOriginal.content;
    }

    async function closeEditModal(force) {
        if (!force && isEditDirty() &&
            !(await dialogConfirm('Discard changes?', 'You have unsaved changes.', {danger: true, okText: 'Discard'}))) {
            return;
        }
        $('#edit-modal').hide();
    }

    function createFile() {
        isNewFile = true;
        editPath = '';
        editMtime = '';
        editNewline = '';
        openEditModal('New File', '', '');
    }

    function editFile(path, preloaded) {
        isNewFile = false;
        editPath = path;
        const loaded = function (data) {
            if (data.success) {
                editMtime = data.mtime || '';
                editNewline = data.newline || '';
                openEditModal('Edit File', baseName(path), data.content);
            } else {
                dialogAlert('Failed to load file', data.error || 'Unknown error');
            }
        };
        if (preloaded) return loaded(preloaded);   // เปิดจากการ "ลองอ่าน" ไฟล์นามสกุลแปลก ๆ ไม่ต้องโหลดซ้ำ
        $.get(`/edit?path=${encodeURIComponent(path)}`)
            .done(loaded)
            .fail(x => dialogAlert('Failed to load file', errMsg(x)));
    }

    function saveEdit(overwrite) {
        const fileName = $('#file-name').val().trim();
        const content = $('#edit-content').val();
        if (!fileName) return dialogAlert('File name required', 'Please enter a file name');
        if (/[\\/]/.test(fileName)) return dialogAlert('Invalid name', 'File name cannot contain / or \\');

        const path = isNewFile ? joinPath(currentPath, fileName) : dirname(editPath) + fileName;
        // ไฟล์ใหม่ หรือเปลี่ยนชื่อ (Save As) -> ให้ server เช็กว่าห้ามทับของเดิมเงียบ ๆ
        const asNew = isNewFile || path !== editPath;

        const payload = {content: content, newline: editNewline};
        if (asNew) payload.mode = 'new';
        else if (editMtime) payload.mtime = editMtime;   // แก้ไฟล์เดิม -> เช็กว่ายังไม่มีคนแก้ซ้อน
        if (overwrite === true) payload.overwrite = '1';

        $.post(`/edit?path=${encodeURIComponent(path)}`, payload)
            .done(function (data) {
                if (data.success) {
                    closeEditModal(true);
                    afterChange();
                    toast('Saved', 'success');
                } else {
                    dialogAlert('Failed to save file', data.error || 'Unknown error');
                }
            })
            .fail(async function (x) {
                if (x.status === 409) {
                    const changed = x.responseJSON && x.responseJSON.changed;
                    const ok = await dialogConfirm(
                        changed ? 'File changed on disk' : 'File already exists',
                        changed
                            ? `"${fileName}" was modified by someone else after you opened it.\n\nOverwrite their changes with yours?`
                            : `"${fileName}" already exists. Overwrite it?`,
                        {danger: true, okText: 'Overwrite'});
                    if (ok) saveEdit(true);
                } else {
                    dialogAlert('Failed to save file', errMsg(x));
                }
            });
    }

    // ------------------------------------------------------------ extract
    function doExtract(path, folderName, overwrite) {
        $.post('/extract_file', {path: path, folder_name: folderName, overwrite: overwrite ? '1' : ''})
            .done(function (data) {
                if (data.success) {
                    toast('File extracted', 'success');
                    afterChange();
                } else {
                    dialogAlert('Failed to extract file', data.error || 'Unknown error');
                }
            })
            .fail(async function (x) {
                if (x.status === 409) {
                    const ok = await dialogConfirm('Folder not empty',
                        `Folder "${folderName}" already exists and is not empty.\n\nExtract into it anyway? (files with the same name will be overwritten)`,
                        {danger: true, okText: 'Extract anyway'});
                    if (ok) doExtract(path, folderName, true);
                } else {
                    dialogAlert('Failed to extract file', errMsg(x));
                }
            });
    }

    async function extractFile(path) {
        const folderName = ((await dialogPrompt('Extract', 'Enter a folder name for extraction:',
            baseName(path).replace(/\.zip$/i, ''))) || '').trim();
        if (folderName) doExtract(path, folderName, false);
    }

    const firstSelected = () => Array.from(selected)[0];
    $('#open-option').click(() => selected.size === 1 && openItem(firstSelected()));
    $('#newtab-option').click(() => selected.size === 1 && window.open(urlOfPath(firstSelected()), '_blank', 'noopener'));
    $('#newwin-option').click(() => selected.size === 1 &&
        window.open(urlOfPath(firstSelected()), '_blank', 'noopener,popup=yes,width=1100,height=760'));
    $('#download-option').click(() => downloadItems(Array.from(selected)));
    $('#rename-option').click(() => selected.size === 1 && renameItem(firstSelected()));
    $('#delete-option').click(() => deleteItems(Array.from(selected)));
    $('#edit-option').click(() => selected.size === 1 && editFile(firstSelected()));
    $('#extract-option').click(() => selected.size === 1 && extractFile(firstSelected()));

    $('#create-folder-btn').click(createFolder);
    $('#create-file-btn').click(createFile);
    $('#save-edit').click(() => saveEdit(false));
    $('#cancel-edit, #cancel-edit-x').click(() => closeEditModal(false));

    // คลิกพื้นหลังเพื่อปิด (ต้อง mousedown และ mouseup บนพื้นหลังทั้งคู่ กันลากเลือกข้อความแล้วหลุดปิดโดยไม่ตั้งใจ)
    let downOnBackdrop = false;
    $('#edit-modal')
        .on('mousedown', function (e) { downOnBackdrop = (e.target === this); })
        .on('mouseup', function (e) {
            if (downOnBackdrop && e.target === this) closeEditModal(false);
            downOnBackdrop = false;
        });

    // ------------------------------------------------------------ image viewer
    const $iv = $('#image-modal');
    const ivImg = document.getElementById('iv-img');
    const ivStage = document.getElementById('iv-stage');
    const iv = {list: [], index: 0, nw: 1, nh: 1, scale: 1, fit: 1, x: 0, y: 0, fitMode: true, token: 0};
    let ivPan = null;

    const viewerOpen = () => $iv.hasClass('open');

    function ivApply() {
        ivImg.style.width = iv.nw + 'px';
        ivImg.style.height = iv.nh + 'px';
        ivImg.style.transform = `translate(${iv.x}px, ${iv.y}px) scale(${iv.scale})`;
    }

    function ivStageSize() {
        const r = ivStage.getBoundingClientRect();
        return {w: r.width, h: r.height};
    }

    function ivFit() {
        const s = ivStageSize();
        const k = (s.w > 0 && s.h > 0) ? Math.min(1, s.w / iv.nw, s.h / iv.nh) : 1;   // ใหญ่เกินจอ = ย่อ ; เล็ก = ไม่ขยาย
        iv.scale = iv.fit = k;
        iv.x = (s.w - iv.nw * k) / 2;
        iv.y = (s.h - iv.nh * k) / 2;
        iv.fitMode = true;
        ivApply();
    }

    function ivZoomAt(cx, cy, scale) {     // ซูมโดยให้จุด (cx, cy) บนจอไม่ขยับ
        scale = Math.max(0.05, Math.min(32, scale));
        const k = scale / iv.scale;
        iv.x = cx - (cx - iv.x) * k;
        iv.y = cy - (cy - iv.y) * k;
        iv.scale = scale;
        iv.fitMode = Math.abs(scale - iv.fit) < 0.001;
        ivApply();
    }

    function ivZoomCenter(scale) {
        const s = ivStageSize();
        ivZoomAt(s.w / 2, s.h / 2, scale);
    }

    function ivShow() {
        const path = iv.list[iv.index];
        const it = itemsByPath.get(path);
        const token = ++iv.token;                // กัน onload ของรูปเก่ามาทับรูปใหม่
        $('#iv-name').text(baseName(path));
        $('#iv-info').text(`${iv.index + 1} / ${iv.list.length}`);
        $('#iv-error').text('');
        $iv.removeClass('error');
        $('#iv-prev, #iv-next').prop('disabled', iv.list.length < 2);
        ivImg.style.visibility = 'hidden';
        ivImg.onload = function () {
            if (token !== iv.token) return;
            iv.nw = ivImg.naturalWidth || 300;
            iv.nh = ivImg.naturalHeight || 150;
            const dims = ivImg.naturalWidth ? ` · ${ivImg.naturalWidth}×${ivImg.naturalHeight}` : '';
            $('#iv-info').text(`${iv.index + 1} / ${iv.list.length}${dims} · ${formatSize(it ? it.size : null)}`);
            ivFit();
            ivImg.style.visibility = 'visible';
        };
        ivImg.onerror = function () {
            if (token !== iv.token) return;
            $('#iv-error').text('Cannot display this image');
            $iv.addClass('error');
        };
        ivImg.src = fileUrl(path);
        [-1, 1].forEach(d => {                   // โหลดรูปข้างเคียงรอไว้
            if (iv.list.length > 1) new Image().src = fileUrl(iv.list[(iv.index + d + iv.list.length) % iv.list.length]);
        });
    }

    function openImageViewer(path) {
        iv.list = visiblePaths.filter(p => itemType(p) === 'file' && IMAGE_EXT.has(extOf(baseName(p))));
        if (!iv.list.includes(path)) iv.list.push(path);
        iv.index = iv.list.indexOf(path);
        $iv.addClass('open');
        ivShow();
    }

    function ivClose() {
        iv.token++;
        $iv.removeClass('open error');
        ivImg.onload = ivImg.onerror = null;
        ivImg.removeAttribute('src');
        ivPan = null;
    }

    function ivMove(d) {
        if (iv.list.length < 2) return;
        iv.index = (iv.index + d + iv.list.length) % iv.list.length;
        ivShow();
    }

    function ivKey(e) {
        const k = e.key;
        if (k === 'Escape') ivClose();
        else if (k === 'ArrowLeft') ivMove(-1);
        else if (k === 'ArrowRight') ivMove(1);
        else if (k === '+' || k === '=') ivZoomCenter(iv.scale * 1.25);
        else if (k === '-' || k === '_') ivZoomCenter(iv.scale / 1.25);
        else if (k === '0') ivFit();
        else if (k === '1') ivZoomCenter(1);
        else return;
        e.preventDefault();
    }

    ivStage.addEventListener('wheel', function (e) {
        e.preventDefault();
        const r = ivStage.getBoundingClientRect();
        ivZoomAt(e.clientX - r.left, e.clientY - r.top, iv.scale * Math.exp(-e.deltaY * 0.0015));
    }, {passive: false});

    ivStage.addEventListener('pointerdown', function (e) {
        if (e.button !== 0) return;
        ivPan = {x: e.clientX, y: e.clientY, ox: iv.x, oy: iv.y};
        if (ivStage.setPointerCapture) ivStage.setPointerCapture(e.pointerId);
        ivStage.classList.add('panning');
    });
    ivStage.addEventListener('pointermove', function (e) {
        if (!ivPan) return;
        iv.x = ivPan.ox + e.clientX - ivPan.x;
        iv.y = ivPan.oy + e.clientY - ivPan.y;
        ivApply();
    });
    ['pointerup', 'pointercancel'].forEach(ev => ivStage.addEventListener(ev, function () {
        ivPan = null;
        ivStage.classList.remove('panning');
    }));

    ivStage.addEventListener('dblclick', function (e) {   // สลับ พอดีจอ <-> 100% ตรงจุดที่ดับเบิลคลิก
        const r = ivStage.getBoundingClientRect();
        if (iv.fitMode) ivZoomAt(e.clientX - r.left, e.clientY - r.top, 1);
        else ivFit();
    });

    $(window).on('resize', function () {
        if (viewerOpen() && iv.fitMode) ivFit();
    });

    $('#iv-close').click(ivClose);
    $('#iv-prev').click(() => ivMove(-1));
    $('#iv-next').click(() => ivMove(1));
    $('#iv-fit').click(ivFit);
    $('#iv-100').click(() => ivZoomCenter(1));
    $('#iv-download').click(() => downloadItems([iv.list[iv.index]]));

    // ------------------------------------------------------------ database viewer (SQLite, read-only)
    // ตารางข้อมูลใช้ Tabulator (โหลดตอนเปิดครั้งแรก) ; การอ่านฐานข้อมูลทำบน server ทีละหน้า ไม่โหลดไฟล์ทั้งก้อนเข้าเบราว์เซอร์
    const $db = $('#db-modal');
    const dbs = {path: '', tables: [], current: null, cols: [], grid: null, result: null, gridBuilt: false, resultBuilt: false, reqSeq: 0,
        search: '', total: null, token: 0, sqlTouched: false, writable: false, editMode: false, tableEditable: false,
        infoSize: 0, sqliteVer: '', journal: '', selectedKeys: new Map()};
    let dbEditSaveFn = null;
    let tabulatorPromise = null;

    const dbIsOpen = () => $db.hasClass('open');

    function loadTabulator() {
        if (window.Tabulator) return Promise.resolve();
        if (!tabulatorPromise) {
            tabulatorPromise = new Promise((resolve, reject) => {
                const css = document.createElement('link');
                css.rel = 'stylesheet';
                css.href = '/static/vendor/tabulator/tabulator_simple.min.css';
                document.head.appendChild(css);
                const s = document.createElement('script');
                s.src = '/static/vendor/tabulator/tabulator.min.js';
                s.onload = () => resolve();
                s.onerror = () => {
                    tabulatorPromise = null;
                    reject(new Error('Cannot load /static/vendor/tabulator/tabulator.min.js'));
                };
                document.head.appendChild(s);
            });
        }
        return tabulatorPromise;
    }

    function rowToObj(row, rk) {
        const o = {_rk: rk !== undefined ? rk : null};
        row.forEach((v, i) => { o['c' + i] = v; });
        return o;
    }

    const rkKey = rk => JSON.stringify(rk);

    // ค่าในเซลล์: NULL / BLOB / ข้อความยาวที่ถูกตัด / ตัวเลข  (สร้างเป็น DOM element ไม่ต่อ HTML จึงไม่มีช่อง XSS)
    function dbCellFormatter(cell) {
        const v = cell.getValue();
        const el = document.createElement('span');
        if (v === null || v === undefined) {
            el.className = 'db-null';
            el.textContent = 'NULL';
        } else if (typeof v === 'object' && v.b !== undefined) {
            el.className = 'db-blob';
            el.textContent = `<BLOB ${formatSize(v.b)}>`;
        } else if (typeof v === 'object' && v.t !== undefined) {
            el.textContent = v.t.replace(/\s+/g, ' ');
            const more = document.createElement('em');
            more.className = 'db-more';
            more.textContent = ` … +${v.n - v.t.length} chars`;
            el.appendChild(more);
        } else {
            el.textContent = String(v);
            if (typeof v === 'number') el.className = 'db-num';
        }
        return el;
    }

    function dbCellText(v) {
        if (v === null || v === undefined) return 'NULL';
        if (typeof v === 'object' && v.b !== undefined) return `<BLOB ${v.b} bytes>`;
        if (typeof v === 'object' && v.t !== undefined) return v.t + `\n\n… (${v.n - v.t.length} more characters not shown)`;
        return String(v);
    }

    const dbViewCellDblClick = (e, cell) => dialogAlert(cell.getColumn().getDefinition().title, dbCellText(cell.getValue()));

    function closeDbSubModal() {
        dbEditSaveFn = null;
        $('#db-edit-modal').hide();
        $('#db-edit-body').empty();
    }

    function syncDbEditUI() {
        const on = dbs.editMode && dbs.writable;
        $db.toggleClass('is-editable', on);
        $('#db-mode-toggle').prop('disabled', !dbs.writable).toggleClass('editable', on)
            .text(!dbs.writable ? 'Read-only (locked)' : (on ? 'Editable (Click to lock)' : 'Read-only (Click to edit)'))
            .attr('title', !dbs.writable ? 'Database file is read-only on disk'
                : (on ? 'Editing enabled: changes write directly to the .db file' : 'Opened read-only: click to enable editing'));
        const canEdit = on && dbs.tableEditable;
        $('.db-edit-only, #db-edit-hint').toggle(canEdit);
        const n = dbs.selectedKeys.size;
        $('#db-del-rows').prop('disabled', n === 0).text(n ? `Delete Selected (${n})` : 'Delete Selected');
        $('#db-sql').attr('placeholder', on
            ? 'SELECT / INSERT / UPDATE / DELETE / ALTER ... (one statement; writes directly to disk)'
            : 'SELECT * FROM ... (read-only; switch to Editable mode to run write queries)');
    }

    function saveCellValue(cell, colName, rk, val, isNull) {
        $.post('/api/db/cell', {
            p: dbs.path, table: dbs.current, column: colName,
            row_key: JSON.stringify(rk), value: val, is_null: isNull ? '1' : '0'
        }).done(function (res) {
            closeDbSubModal();
            if (res.row && Array.isArray(res.row)) {
                cell.getRow().update(rowToObj(res.row, res.row_key !== undefined ? res.row_key : rk));
                cell.getRow().reformat();
            } else if (dbs.grid && dbs.gridBuilt) {
                dbs.grid.replaceData();
            }
            afterChange();
            toast('Saved cell', 'success', 1800);
        }).fail(x => dialogAlert('Cannot update cell', errMsg(x)));
    }

    function openCellEditor(cell, colMeta) {
        const rk = cell.getRow().getData()._rk;
        if (rk === null || rk === undefined) return dbViewCellDblClick(null, cell);
        if (colMeta.generated) return void toast('Generated columns cannot be modified', 'error');
        const curVal = cell.getValue();

        const showEditor = (initVal, isNull, isBlob, blobSize) => {
            if (isBlob) {
                dialogConfirm(`${colMeta.name} (BLOB)`,
                    `Binary data (${formatSize(blobSize)}) cannot be edited as text.
Set this cell to NULL?`,
                    {danger: true, okText: 'Set NULL'}).then(ok => {
                    if (ok) saveCellValue(cell, colMeta.name, rk, '', true);
                });
                return;
            }
            const $body = $('#db-edit-body').empty();
            $('#db-edit-title').text(`Edit: ${colMeta.name}`);
            const meta = [colMeta.type || 'ANY', colMeta.pk ? 'PK' : '', colMeta.notnull ? 'NOT NULL' : 'NULLABLE'].filter(Boolean);
            $('<div class="db-field-meta">').text(meta.join(' · ')).appendTo($body);
            const $ta = $('<textarea class="db-cell-textarea" spellcheck="false">').val(isNull ? '' : initVal).appendTo($body);
            const $nullChk = $('<input type="checkbox">').prop('checked', !!isNull);
            $('<label class="db-null-toggle">').append($nullChk, $('<span>').text('NULL value')).appendTo($body);
            const syncNull = () => {
                $ta.prop('disabled', $nullChk.is(':checked'));
                if (!$nullChk.is(':checked')) $ta.trigger('focus');
            };
            $nullChk.on('change', syncNull);
            $ta.on('input', () => { if ($nullChk.is(':checked')) { $nullChk.prop('checked', false); syncNull(); } });
            $('#db-edit-null').toggle(!colMeta.notnull).off('click').on('click', () => saveCellValue(cell, colMeta.name, rk, '', true));
            dbEditSaveFn = () => saveCellValue(cell, colMeta.name, rk, $ta.val(), $nullChk.is(':checked'));
            $('#db-edit-modal').show();
            syncNull();
            if (!isNull) $ta.trigger('select');
        };

        if (curVal !== null && typeof curVal === 'object' && curVal.b !== undefined) {
            return showEditor('', false, true, curVal.b);
        }
        if (curVal !== null && typeof curVal === 'object' && curVal.t !== undefined) {
            $.get('/api/db/cell', {p: dbs.path, table: dbs.current, column: colMeta.name, row_key: JSON.stringify(rk)})
                .done(res => showEditor(res.value || '', res.is_null, res.is_blob, res.size))
                .fail(x => dialogAlert('Cannot load full cell value', errMsg(x)));
            return;
        }
        showEditor(curVal === null || curVal === undefined ? '' : String(curVal), curVal === null || curVal === undefined, false, 0);
    }

    function dbCellDblClick(e, cell) {
        const colMeta = dbs.cols[Number(String(cell.getField()).slice(1))];
        if (dbs.editMode && dbs.writable && dbs.tableEditable && colMeta) openCellEditor(cell, colMeta);
        else dbViewCellDblClick(e, cell);
    }

    function openAddRowModal() {
        if (!dbs.editMode || !dbs.tableEditable) return;
        const $body = $('#db-edit-body').empty();
        $('#db-edit-title').text(`Add Row to "${dbs.current}"`);
        $('#db-edit-null').hide();
        const $form = $('<div class="db-row-form">').appendTo($body);
        const controls = [];

        dbs.cols.forEach(c => {
            if (c.generated) return;
            const $f = $('<div class="db-row-field">').appendTo($form);
            const $head = $('<div class="db-row-head">').appendTo($f);
            const $lbl = $('<label class="col-label">').text(c.name).appendTo($head);
            const info = [c.type || '', c.pk ? 'PK' : '', c.notnull ? 'NOT NULL' : ''].filter(Boolean).join(' · ');
            if (info) $('<small>').text(info).appendTo($lbl);

            const $opts = $('<div class="db-row-opts">').appendTo($head);
            const autoPk = c.pk === 1 && (c.type || '').toUpperCase() === 'INTEGER';
            const hasDef = (c.default !== null && c.default !== undefined) || autoPk;
            const $defChk = $('<input type="checkbox">').prop('checked', hasDef);
            if (hasDef) $('<label>').append($defChk, $('<span>').text(autoPk ? 'Auto' : `Default (${c.default})`)).appendTo($opts);
            const $nullChk = $('<input type="checkbox">').prop('checked', !hasDef && !c.notnull);
            if (!c.notnull) $('<label>').append($nullChk, $('<span>').text('NULL')).appendTo($opts);

            const $inp = $('<input type="text" autocomplete="off" spellcheck="false">').appendTo($f);
            const sync = which => {
                if (which === 'def' && $defChk.is(':checked')) $nullChk.prop('checked', false);
                if (which === 'null' && $nullChk.is(':checked')) $defChk.prop('checked', false);
                const useDef = hasDef && $defChk.is(':checked');
                const useNull = !c.notnull && $nullChk.is(':checked');
                $inp.prop('disabled', useDef || useNull)
                    .attr('placeholder', useDef ? (autoPk ? '(auto increment)' : String(c.default)) : (useNull ? 'NULL' : ''));
            };
            $defChk.on('change', () => sync('def'));
            $nullChk.on('change', () => sync('null'));
            sync('');
            controls.push({name: c.name, inp: $inp, defChk: $defChk, hasDef: hasDef, nullChk: $nullChk, nullable: !c.notnull});
        });

        dbEditSaveFn = () => {
            const values = {};
            controls.forEach(ct => {
                const useDef = ct.hasDef && ct.defChk.is(':checked');
                values[ct.name] = {use_default: useDef, is_null: !useDef && ct.nullable && ct.nullChk.is(':checked'), value: ct.inp.val()};
            });
            $.post('/api/db/row/insert', {p: dbs.path, table: dbs.current, values: JSON.stringify(values)})
                .done(() => {
                    closeDbSubModal();
                    if (dbs.grid && dbs.gridBuilt) dbs.grid.replaceData();
                    afterChange();
                    toast('Row inserted', 'success');
                })
                .fail(x => dialogAlert('Cannot insert row', errMsg(x)));
        };
        $('#db-edit-modal').show();
        const first = controls.find(ct => !ct.inp.prop('disabled'));
        if (first) first.inp.trigger('focus');
    }

    async function deleteSelectedDbRows() {
        const keys = Array.from(dbs.selectedKeys.values());
        if (!keys.length) return;
        const ok = await dialogConfirm('Delete rows',
            `Delete ${keys.length} selected row(s) from "${dbs.current}"?
This writes directly to the database and cannot be undone.`,
            {danger: true, okText: 'Delete'});
        if (!ok) return;
        $.post('/api/db/row/delete', {p: dbs.path, table: dbs.current, row_keys: JSON.stringify(keys)})
            .done(res => {
                dbs.selectedKeys.clear();
                syncDbEditUI();
                if (dbs.grid && dbs.gridBuilt) dbs.grid.replaceData();
                afterChange();
                toast(`Deleted ${res.deleted} row(s)`, 'success');
            })
            .fail(x => dialogAlert('Cannot delete rows', errMsg(x)));
    }

    function destroyGrid() {
        if (dbs.grid) { dbs.grid.destroy(); dbs.grid = null; }
        dbs.gridBuilt = false;
    }

    function destroyResult() {
        if (dbs.result) { dbs.result.destroy(); dbs.result = null; }
        dbs.resultBuilt = false;
    }

    function updateDbStatus(res) {
        if (res.total === null) $('#db-status').text(`${dbs.current} · row count not available (table too large)`);
        else $('#db-status').text(`${dbs.current} · ${res.total.toLocaleString()} row${res.total === 1 ? '' : 's'}`);
    }

    // Tabulator เรียกฟังก์ชันนี้ทุกครั้งที่เปลี่ยนหน้า/เรียง/กรอง (params: page, size, sort, filter)
    function dbFetch(url, config, params) {
        const table = dbs.current;
        const seq = ++dbs.reqSeq;   // คำตอบเก่าที่มาถึงช้ากว่า (เซิร์ฟเวอร์ตอบไม่เรียงลำดับ) ต้องไม่ทับสถานะของคำขอล่าสุด
        const name = f => (dbs.cols[Number(String(f).slice(1))] || {}).name;
        const sort = (params.sort || []).map(s => ({field: name(s.field), dir: s.dir})).filter(s => s.field !== undefined);
        const filter = (params.filter || []).map(f => ({field: name(f.field), type: f.type, value: f.value})).filter(f => f.field !== undefined);
        return new Promise((resolve, reject) => {
            $.ajax({
                url: '/api/db/rows', type: 'POST', dataType: 'json',
                data: {
                    p: dbs.path, table: table, page: params.page || 1, size: params.size || 50,
                    sort: JSON.stringify(sort), filter: JSON.stringify(filter), q: dbs.search
                }
            }).done(function (res) {
                if (table !== dbs.current) return resolve({last_page: 1, data: []});   // สลับตารางไปแล้ว คำตอบเก่าไม่ต้องใช้
                if (seq === dbs.reqSeq) {
                    dbs.total = res.total;
                    updateDbStatus(res);
                }
                dbs.selectedKeys.clear();
                syncDbEditUI();
                const rks = Array.isArray(res.row_keys) ? res.row_keys : [];
                const out = {last_page: res.last_page, data: res.rows.map((r, idx) => rowToObj(r, rks[idx]))};
                if (res.total !== null) out.last_row = res.total;
                resolve(out);
            }).fail(x => reject(errMsg(x, 'Request failed')));
        });
    }

    function buildGrid() {
        destroyGrid();
        $('#db-grid').empty();
        dbs.total = null;
        dbs.selectedKeys.clear();
        syncDbEditUI();
        const columns = [];
        if (dbs.editMode && dbs.writable && dbs.tableEditable) {
            columns.push({
                title: '', field: '_sel', width: 38, minWidth: 38, hozAlign: 'center', headerHozAlign: 'center',
                headerSort: false, resizable: false, cssClass: 'db-col-sel',
                titleFormatter: function () {
                    const cb = document.createElement('input');
                    cb.type = 'checkbox';
                    cb.className = 'db-row-sel';
                    cb.title = 'Select all on page';
                    cb.addEventListener('change', function () {
                        if (!dbs.grid) return;
                        dbs.selectedKeys.clear();
                        dbs.grid.getRows().forEach(r => {
                            const rk = r.getData()._rk;
                            if (cb.checked && rk !== null && rk !== undefined) dbs.selectedKeys.set(rkKey(rk), rk);
                        });
                        $('#db-grid .db-row-cb').prop('checked', cb.checked);
                        syncDbEditUI();
                    });
                    return cb;
                },
                formatter: function (cell) {
                    const rk = cell.getRow().getData()._rk;
                    if (rk === null || rk === undefined) return '';
                    const cb = document.createElement('input');
                    cb.type = 'checkbox';
                    cb.className = 'db-row-sel db-row-cb';
                    cb.checked = dbs.selectedKeys.has(rkKey(rk));
                    cb.addEventListener('click', e => e.stopPropagation());
                    cb.addEventListener('change', function () {
                        const k = rkKey(rk);
                        if (cb.checked) dbs.selectedKeys.set(k, rk);
                        else dbs.selectedKeys.delete(k);
                        syncDbEditUI();
                    });
                    return cb;
                }
            });
        }
        dbs.cols.forEach((c, i) => {
            columns.push({
                title: c.name, field: 'c' + i, headerFilter: 'input', headerSort: true, minWidth: 70,
                headerTooltip: `${c.name}${c.type ? ' · ' + c.type : ''}${c.pk ? ' · PK' : ''}${c.generated ? ' · GENERATED' : ''}`,
                formatter: dbCellFormatter, cellDblClick: dbCellDblClick
            });
        });
        dbs.grid = new Tabulator('#db-grid', {
            height: '100%', layout: 'fitDataStretch', columns: columns, placeholder: 'No rows',
            ajaxURL: '/api/db/rows', ajaxRequestFunc: dbFetch,
            pagination: true, paginationMode: 'remote', paginationSize: 50,
            paginationSizeSelector: [25, 50, 100, 200, 500],
            paginationCounter: (size, first, page, total) => dbs.total === null
                ? `Showing from row ${first}` : `Showing ${first}-${Math.min(first + size - 1, dbs.total)} of ${dbs.total}`,
            sortMode: 'remote', filterMode: 'remote', headerFilterLiveFilterDelay: 400, selectable: false
        });
        dbs.grid.on('tableBuilt', () => { dbs.gridBuilt = true; });
        dbs.grid.on('dataLoadError', err => dialogAlert('Cannot load rows', String(err && err.message ? err.message : err)));
    }

    function renderStructure(res) {
        const $s = $('#db-structure').empty();
        $('<h4>').text(`${res.kind === 'view' ? 'View' : 'Table'} columns`).appendTo($s);
        const $t = $('<table class="db-struct">').appendTo($s);
        $('<tr>').append(['#', 'Name', 'Type', 'PK', 'Not null', 'Default'].map(h => $('<th>').text(h))).appendTo($t);
        res.columns.forEach((c, i) => {
            $('<tr>').append([i + 1, c.name, c.type, c.pk ? c.pk : '', c.notnull ? 'yes' : '',
                c.default === null || c.default === undefined ? '' : c.default].map(v => $('<td>').text(v))).appendTo($t);
        });
        if (res.indexes && res.indexes.length) {
            $('<h4>').text('Indexes').appendTo($s);
            const $i = $('<table class="db-struct">').appendTo($s);
            $('<tr>').append(['Name', 'Unique', 'Columns'].map(h => $('<th>').text(h))).appendTo($i);
            res.indexes.forEach(ix => $('<tr>').append([ix.name, ix.unique ? 'yes' : '', ix.columns.join(', ')]
                .map(v => $('<td>').text(v))).appendTo($i));
        }
        $('<h4>').text('SQL').appendTo($s);
        $('<pre>').text(res.create_sql || '(no SQL stored)').appendTo($s);
    }

    function selectDbTable(name) {
        const token = ++dbs.token;
        dbs.current = name;
        dbs.search = '';
        $('#db-search').val('');
        $('#db-tables li').each(function () { $(this).toggleClass('active', $(this).attr('data-name') === name); });
        $('#db-status').text(name);
        $.get('/api/db/schema', {p: dbs.path, table: name})
            .done(function (res) {
                if (token !== dbs.token) return;
                dbs.cols = res.columns;
                dbs.tableEditable = !!res.editable;
                syncDbEditUI();
                renderStructure(res);
                buildGrid();
                if (!dbs.sqlTouched) $('#db-sql').val(`SELECT * FROM "${name.replace(/"/g, '""')}" LIMIT 100;`);
            })
            .fail(x => dialogAlert('Cannot read table', errMsg(x)));
    }

    function renderDbTables() {
        const q = $('#db-table-filter').val().trim().toLowerCase();
        const $ul = $('#db-tables').empty();
        const list = dbs.tables.filter(t => t.name.toLowerCase().includes(q));
        list.forEach(t => {
            $('<li>').attr('data-name', t.name).toggleClass('active', t.name === dbs.current)
                .append($('<span>').text(t.name)).append($('<small>').text(t.type === 'view' ? 'view' : ''))
                .appendTo($ul);
        });
        if (!list.length) $('<li class="db-empty">').text(dbs.tables.length ? '(no match)' : '(no tables)').appendTo($ul);
    }

    function dbTab(tab) {
        dbs.tab = tab;
        $('.db-tab').each(function () { $(this).toggleClass('active', $(this).attr('data-tab') === tab); });
        $('.db-pane').removeClass('active');
        $('#db-pane-' + tab).addClass('active');
        $('#db-status').toggle(tab !== 'sql');
        // ตารางที่ซ่อนอยู่ไม่รู้ขนาด container: วาดใหม่ตอนแสดง
        if (tab === 'data' && dbs.grid && dbs.gridBuilt) dbs.grid.redraw(true);
        if (tab === 'sql' && dbs.result && dbs.resultBuilt) dbs.result.redraw(true);
    }

    function updateDbMetaText() {
        $('#db-meta').text(`${formatSize(dbs.infoSize)} · SQLite ${dbs.sqliteVer} · journal: ${dbs.journal}`);
    }

    function dbRun() {
        const sql = $('#db-sql').val().trim();
        const $msg = $('#db-sql-msg');
        if (!sql) return;
        const write = (dbs.editMode && dbs.writable) ? '1' : '0';
        $msg.removeClass('error').text('Running...');
        $.ajax({url: '/api/db/query', type: 'POST', dataType: 'json', data: {p: dbs.path, sql: sql, write: write}})
            .done(function (res) {
                destroyResult();
                $('#db-result').empty();
                if (res.columns && res.columns.length) {
                    dbs.result = new Tabulator('#db-result', {
                        height: '100%', layout: 'fitDataStretch', placeholder: 'No rows', data: res.rows.map(r => rowToObj(r)),
                        columns: res.columns.map((n, i) => ({
                            title: n, field: 'c' + i, sorter: 'alphanum', minWidth: 70,
                            formatter: dbCellFormatter, cellDblClick: dbViewCellDblClick
                        }))
                    });
                    dbs.result.on('tableBuilt', () => { dbs.resultBuilt = true; });
                    $msg.text(`${res.rows.length} row${res.rows.length === 1 ? '' : 's'}` +
                        `${res.truncated ? ' (more rows exist, showing the first ' + res.rows.length + ')' : ''} · ${res.ms} ms`);
                } else {
                    const rc = (res.rowcount !== null && res.rowcount !== undefined) ? `${res.rowcount} row(s) affected` : 'Statement executed';
                    $msg.text(`${rc} · ${res.ms} ms`);
                }
                if (write === '1') {
                    if (typeof res.size === 'number') { dbs.infoSize = res.size; updateDbMetaText(); }
                    if (Array.isArray(res.tables)) {
                        dbs.tables = res.tables;
                        renderDbTables();
                        if (dbs.current && !dbs.tables.some(t => t.name === dbs.current)) {
                            dbs.current = null;
                            if (dbs.tables.length) selectDbTable(dbs.tables[0].name);
                        } else if (dbs.current && /^\s*(alter|create|drop)\b/i.test(sql)) {
                            selectDbTable(dbs.current);
                        } else if (dbs.current && dbs.grid && dbs.gridBuilt) {
                            dbs.grid.replaceData();
                        }
                    }
                    afterChange();
                }
            })
            .fail(x => $msg.addClass('error').text(errMsg(x, 'Query failed')));
    }

    function dbClose() {
        dbs.token++;
        closeDbSubModal();
        dbs.editMode = false;
        dbs.selectedKeys.clear();
        $db.removeClass('open is-editable');
        destroyGrid();
        destroyResult();
        $('#db-grid, #db-result, #db-structure, #db-tables').empty();
    }

    function openDatabase(path) {
        $.get('/api/db/info', {p: path})
            .done(function (info) {
                loadTabulator().then(function () {
                    dbs.path = path;
                    dbs.tables = info.tables;
                    dbs.current = null;
                    dbs.cols = [];
                    dbs.sqlTouched = false;
                    dbs.tab = 'data';
                    dbs.writable = info.writable !== false;
                    dbs.editMode = false;
                    dbs.tableEditable = false;
                    dbs.selectedKeys.clear();
                    dbs.infoSize = info.size;
                    dbs.sqliteVer = info.sqlite_version;
                    dbs.journal = info.journal_mode;
                    $('#db-name').text(baseName(path));
                    updateDbMetaText();
                    syncDbEditUI();
                    $('#db-table-filter').val('');
                    $('#db-sql').val('');
                    $('#db-sql-msg').removeClass('error').text('');
                    $db.addClass('open');
                    dbTab('data');
                    renderDbTables();
                    if (info.tables.length) selectDbTable(info.tables[0].name);
                    else $('#db-status').text('This database has no tables');
                }, err => dialogAlert('Cannot load the table viewer', err.message));
            })
            .fail(function (x) {
                if (x.status === 415) {   // .db แต่ไม่ใช่ SQLite (เช่น Thumbs.db)
                    toast('Not a SQLite database - downloading');
                    downloadItems([path]);
                } else {
                    dialogAlert('Cannot open database', errMsg(x));
                }
            });
    }

    $('#db-tables').on('click', 'li[data-name]', function () {
        const name = $(this).attr('data-name');
        if (name !== dbs.current) selectDbTable(name);
    });
    $('#db-table-filter').on('input', renderDbTables);
    $('.db-tab').click(function () { dbTab($(this).attr('data-tab')); });
    $('#db-close').click(dbClose);
    $('#db-download').click(() => downloadItems([dbs.path]));
    $('#db-run').click(dbRun);
    $('#db-sql').on('input', () => { dbs.sqlTouched = true; });
    $('#db-refresh').click(() => { if (dbs.grid && dbs.gridBuilt) dbs.grid.replaceData(); });
    $('#db-mode-toggle').click(function () {
        if (!dbs.writable) return;
        dbs.editMode = !dbs.editMode;
        dbs.selectedKeys.clear();
        syncDbEditUI();
        if (dbs.current) buildGrid();
        toast(dbs.editMode ? 'Editable mode enabled' : 'Switched to Read-only mode', dbs.editMode ? '' : 'success', 2000);
    });
    $('#db-add-row').click(openAddRowModal);
    $('#db-del-rows').click(deleteSelectedDbRows);
    $('#db-edit-cancel, #db-edit-close').click(closeDbSubModal);
    $('#db-edit-save').click(() => { if (dbEditSaveFn) dbEditSaveFn(); });

    let dbSearchTimer = null;
    $('#db-search').on('input', function () {
        const v = this.value;
        clearTimeout(dbSearchTimer);
        dbSearchTimer = setTimeout(() => {
            dbs.search = v.trim();
            if (dbs.grid && dbs.gridBuilt) dbs.grid.setData();   // โหลดใหม่จากหน้าแรกด้วยคำค้นนี้
        }, 300);
    });

    // ------------------------------------------------------------ keyboard
    $(document).on('keydown', function (e) {
        // dialog เปิดอยู่: รับคีย์เองทั้งหมด (Enter ระหว่างพิมพ์ภาษาไทย/จีน = ยืนยันตัวอักษร ไม่ใช่ตกลง)
        if (dialogHandlers) {
            if (e.key === 'Escape') {
                e.preventDefault();
                dialogHandlers.cancel();
            } else if (e.key === 'Enter' && !e.isComposing && e.keyCode !== 229 && e.target.tagName !== 'BUTTON') {
                e.preventDefault();
                dialogHandlers.ok();
            }
            return;
        }

        if (dbIsOpen()) {                      // ตัวดูฐานข้อมูลเปิดอยู่: รับคีย์เอง
            if ($('#db-edit-modal').is(':visible')) {
                if (e.key === 'Escape') {
                    e.preventDefault();
                    closeDbSubModal();
                } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault();
                    if (dbEditSaveFn) dbEditSaveFn();
                }
                return;
            }
            if (e.key === 'Escape') {
                e.preventDefault();
                const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
                if (tag === 'input' || tag === 'textarea') document.activeElement.blur();   // Esc ครั้งแรก = ออกจากช่องพิมพ์
                else dbClose();
            } else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && e.target.id === 'db-sql') {
                e.preventDefault();
                dbRun();
            }
            return;
        }

        if (viewerOpen()) {                    // ตัวดูรูปเปิดอยู่: รับคีย์เอง ไม่ให้ชอร์ตคัตของรายการทำงานซ้อน
            ivKey(e);
            return;
        }

        const modalOpen = $('#edit-modal').is(':visible');
        if (e.key === 'Escape') {
            if (modalOpen) closeEditModal(false);
            else if ($('#context-menu').is(':visible')) hideContextMenu();
            else if (selected.size) clearSelection();
            return;
        }
        if (modalOpen) {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
                e.preventDefault();
                saveEdit(false);
            }
            return;
        }

        const tag = (e.target.tagName || '').toLowerCase();
        const typing = tag === 'textarea' || (tag === 'input' && e.target.type !== 'checkbox');
        if (typing) return;

        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') {
            if (!currentPath) return;
            e.preventDefault();
            setSelection(visiblePaths, anchorPath);
        } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            if (e.altKey) {
                if (e.key === 'ArrowUp' && currentPath) {   // Alt+↑ = ขึ้นหนึ่งชั้น
                    e.preventDefault();
                    goUp();
                }
            } else if (!e.ctrlKey && !e.metaKey) {
                moveCursor(e.key === 'ArrowDown' ? 1 : -1, e.shiftKey, e);
            }
        } else if (e.key === 'Backspace') {
            if (currentPath && !e.ctrlKey && !e.metaKey && !e.altKey) {
                e.preventDefault();
                goUp();
            }
        } else if (e.key === 'F2') {
            if (selected.size === 1) {
                e.preventDefault();
                renameItem(firstSelected());
            }
        } else if (e.key === 'Delete') {
            if (selected.size) {
                e.preventDefault();
                deleteItems(Array.from(selected));
            }
        } else if (e.key === 'Enter') {
            if (selected.size === 1) openItem(firstSelected());
        } else if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
            if (currentPath) {
                e.preventDefault();
                $('#filter-input').trigger('focus');
            }
        }
    });

    $('#filter-input').on('keydown', function (e) {
        if (e.key === 'Escape') {   // ล้างตัวกรอง
            e.stopPropagation();
            this.value = '';
            filterText = '';
            clearTimeout(filterTimer);
            renderList();
            this.blur();
        }
    });

    // ------------------------------------------------------------ drag & drop: move
    // ลากแถวที่เลือก (หรือแถวเดียว) ไปวางบน: แถวโฟลเดอร์, ".." , breadcrumb, หรือพื้นที่รายการ (ของหน้าต่างไหนก็ได้)
    // ข้อมูลที่ลากเป็น path เต็ม (JSON) ผ่านกลไกลากของเบราว์เซอร์ จึงข้ามหน้าต่าง/แท็บได้
    const DND_TYPE = 'application/x-hexss-fm';     // ต้องเป็นตัวพิมพ์เล็ก
    let dragActive = false;                        // กำลังลากแถวจากหน้านี้
    let droppedHere = false;                       // ลากแล้ว drop ลงในหน้าเดียวกัน
    let $dropHot = $();                            // เป้าหมายที่กำลังไฮไลต์

    function dtOf(e) {
        return e.originalEvent ? e.originalEvent.dataTransfer : e.dataTransfer;
    }

    function hasType(e, type) {
        const dt = dtOf(e);
        return !!dt && Array.from(dt.types || []).includes(type);
    }

    const hasFiles = e => hasType(e, 'Files');            // ไฟล์จาก OS -> อัปโหลด
    const isInternalDrag = e => hasType(e, DND_TYPE);     // ลากรายการภายในแอป -> ย้าย

    function setDropHighlight(el) {
        if ($dropHot[0] === el) return;
        $dropHot.removeClass('drop-target');
        $dropHot = $(el).addClass('drop-target');
    }

    function clearDropHighlight() {
        $dropHot.removeClass('drop-target');
        $dropHot = $();
    }

    async function showMoveErrors(errors) {
        await dialogAlert(`Could not move ${errors.length} item(s)`,
            listNames(errors.map(er => `${baseName(er.path)}: ${er.error}`)));
    }

    function moveItems(paths, dest, overwrite) {
        const data = {src: paths, dest_dir: dest};
        if (overwrite) data.overwrite = '1';
        $.ajax({url: '/move', type: 'POST', traditional: true, data: data})   // traditional: ส่ง src ซ้ำหลายตัว
            .done(async function (res) {
                afterChange();
                if (res.errors && res.errors.length) await showMoveErrors(res.errors);
            })
            .fail(async function (x) {
                const res = x.responseJSON || {};
                if (x.status === 409 && res.exists) {
                    const total = res.total || res.exists.length;
                    const ok = await dialogConfirm('Items already exist',
                        `${total} item(s) already exist in "${baseName(dest)}":\n\n${listNames(res.exists)}\n\n` +
                        'Overwrite them? (folders cannot be overwritten)',
                        {danger: true, okText: 'Overwrite'});
                    if (ok) moveItems(paths, dest, true);
                } else if (res.errors && res.errors.length) {
                    afterChange();
                    await showMoveErrors(res.errors);
                } else {
                    dialogAlert('Failed to move', errMsg(x));
                }
            });
    }

    // ---- ต้นทาง: เริ่มลาก
    $('#file-list-body').on('dragstart', '.file-row[data-path]', function (e) {
        const dt = dtOf(e);
        const path = $(this).attr('data-path');
        if (!selected.has(path)) setSelection([path], path);   // ลากแถวที่ยังไม่ได้เลือก = เลือกแถวนั้นอันเดียว
        const paths = Array.from(selected);

        dt.effectAllowed = 'move';
        dt.setData(DND_TYPE, JSON.stringify({paths: paths, from: currentPath}));
        if (paths.length === 1) {
            // แนบ URL เหมือนลากลิงก์: ลากไปขอบหน้าต่าง = มุมมองแบบแยก, ลงแถบแท็บ = แท็บใหม่
            const url = location.origin + urlOfPath(paths[0]);
            dt.setData('text/uri-list', url);
            dt.setData('text/plain', url);
        } else {
            dt.setData('text/plain', paths.join('\n'));
        }
        if (paths.length > 1 && dt.setDragImage) {
            const badge = document.createElement('div');
            badge.className = 'drag-badge';
            badge.textContent = `${paths.length} items`;
            document.body.appendChild(badge);
            dt.setDragImage(badge, 12, 12);
            setTimeout(() => badge.remove(), 0);
        }
        dragActive = true;
        droppedHere = false;
        $('#file-list-body .file-row.selected').addClass('dragging');
    });

    $(document).on('dragend', function (e) {
        $('.file-row.dragging').removeClass('dragging');
        clearDropHighlight();
        if (!dragActive) return;
        dragActive = false;
        // หน้าต่างปลายทางคนละ origin (เช่น 127.0.0.1 กับ IP วง LAN) BroadcastChannel จะส่งไม่ถึง
        // จึงรีเฟรชหน้าต้นทางเผื่อไว้อีกที (ย้ายของใหญ่ ๆ อาจยังไม่เสร็จ ให้รีเฟรชเองได้)
        const dt = dtOf(e);
        if (dt && dt.dropEffect !== 'none' && !droppedHere) setTimeout(() => refresh(true), 1000);
    });

    // ---- ปลายทาง: ทุก element ที่มี data-drop
    $(document).on('dragenter dragover', '[data-drop]', function (e) {
        if (!isInternalDrag(e)) return;                    // ไฟล์จาก OS ให้ handler อัปโหลดจัดการ
        if ($(this).hasClass('dragging')) {                // ลากแถวไปวางทับตัวเอง
            clearDropHighlight();
            return;
        }
        e.preventDefault();                                // ต้องมี ไม่งั้นวางไม่ได้
        e.stopPropagation();                               // แถวโฟลเดอร์ชนะพื้นที่รายการที่อยู่ข้างหลัง
        dtOf(e).dropEffect = 'move';
        setDropHighlight(this);
    });

    $(document).on('dragleave', function (e) {
        const rel = e.originalEvent.relatedTarget;
        if (!rel || !$(rel).closest('[data-drop]').length) clearDropHighlight();
    });

    $(document).on('drop', '[data-drop]', function (e) {
        if (!isInternalDrag(e)) return;
        e.preventDefault();
        e.stopPropagation();
        clearDropHighlight();
        droppedHere = true;

        let payload;
        try {
            payload = JSON.parse(dtOf(e).getData(DND_TYPE));   // อ่านได้เฉพาะตอน drop
        } catch (err) {
            return;
        }
        const dest = $(this).attr('data-drop');
        const strip = p => String(p).replace(/\/+$/, '');
        if (!dest || !Array.isArray(payload.paths) || !payload.paths.length) return;
        if (payload.paths.some(p => strip(p) === strip(dest))) return;     // โฟลเดอร์ลงตัวเอง
        if (payload.from && strip(payload.from) === strip(dest)) return;   // ที่เดิมอยู่แล้ว
        moveItems(payload.paths, dest, false);
    });

    // ------------------------------------------------------------ upload
    function setProgress(fraction) {
        const $p = $('#upload-progress');
        if (fraction === null) return $p.hide();
        const pct = Math.round(fraction * 100);
        $p.css('display', 'flex').attr('aria-valuenow', pct);
        $p.find('.upload-progress-bar').css('width', pct + '%');
        $p.find('.upload-progress-label').text(fraction >= 1 ? 'Processing...' : `Uploading ${pct}%`);
    }

    function uploadFiles(files, overwrite) {
        if (!currentPath) return toast('Open a drive/folder first', 'error');
        const formData = new FormData();
        formData.append('current_path', currentPath);
        if (overwrite) formData.append('overwrite', '1');

        files.forEach(file => {
            formData.append('file', file);
            formData.append('paths', file.customPath || file.webkitRelativePath || file.name);
        });

        setProgress(0);

        $.ajax({
            url: '/upload',
            type: 'POST',
            data: formData,
            processData: false,
            contentType: false,
            xhr: function () {
                const xhr = $.ajaxSettings.xhr();
                if (xhr.upload) {
                    xhr.upload.addEventListener('progress', ev => {
                        if (ev.lengthComputable) setProgress(ev.loaded / ev.total);
                    });
                }
                return xhr;
            },
            success: function (data) {
                setProgress(null);
                if (data.success) {
                    afterChange();
                    toast(`Uploaded ${files.length} file(s)`, 'success');
                } else {
                    dialogAlert('Upload failed', data.error || 'Unknown error');
                }
            },
            error: async function (x) {
                setProgress(null);
                if (x.status === 409 && x.responseJSON && x.responseJSON.exists) {
                    const names = x.responseJSON.exists;
                    const total = x.responseJSON.total || names.length;
                    const ok = await dialogConfirm('Files already exist',
                        `${total} file(s) already exist:\n\n${listNames(names)}\n\nOverwrite them?`,
                        {danger: true, okText: 'Overwrite'});
                    if (ok) uploadFiles(files, true);
                } else {
                    dialogAlert('Upload failed', errMsg(x));
                }
            }
        });
    }

    $('#file-upload, #folder-upload').change(function () {
        if (this.files.length > 0) {
            uploadFiles(Array.from(this.files), false);  // copy ไว้ก่อน เพราะข้างล่างจะ reset input
            this.value = '';
        }
    });

    // กันเบราว์เซอร์เปิดไฟล์ที่ลากมาจาก OS แต่ปล่อยการลากภายในแอป (ย้ายไฟล์) ให้ทำงานปกติ
    $(document).on('dragenter dragover', function (e) {
        if (hasFiles(e)) {
            e.preventDefault();
        } else if (isInternalDrag(e)) {
            // ลากรายการภายในแอปแล้วหลุดไปนอกเป้าหมาย: ห้ามเบราว์เซอร์ไปเปิด URL ที่แนบไปกับการลาก
            e.preventDefault();
            dtOf(e).dropEffect = 'none';
        }
    });

    $(document).on('drop', async function (e) {
        if (!hasFiles(e)) {         // การลากภายในแอปจัดการที่ส่วน move ด้านบนแล้ว
            if (isInternalDrag(e)) e.preventDefault();
            return;
        }
        e.preventDefault();
        const dtItems = e.originalEvent.dataTransfer.items;
        const filesToUpload = [];

        if (dtItems) {
            const promises = [];
            for (let i = 0; i < dtItems.length; i++) {
                const item = dtItems[i];
                if (item.kind === 'file') {
                    const entry = item.webkitGetAsEntry();
                    if (entry) promises.push(traverseFileTree(entry, '', filesToUpload));
                }
            }
            await Promise.all(promises);
            if (filesToUpload.length > 0) uploadFiles(filesToUpload, false);
        }
    });

    function traverseFileTree(item, path, filesArray) {
        return new Promise((resolve) => {
            path = path || '';
            if (item.isFile) {
                item.file(function (file) {
                    file.customPath = path + file.name;
                    filesArray.push(file);
                    resolve();
                }, () => resolve());
            } else if (item.isDirectory) {
                const dirReader = item.createReader();
                const readEntries = function () {
                    dirReader.readEntries(async function (entries) {
                        if (entries.length === 0) {
                            resolve();
                        } else {
                            const promises = [];
                            for (let i = 0; i < entries.length; i++) {
                                promises.push(traverseFileTree(entries[i], path + item.name + '/', filesArray));
                            }
                            await Promise.all(promises);
                            readEntries();
                        }
                    }, () => resolve());
                };
                readEntries();
            } else {
                resolve();
            }
        });
    }

    $.getJSON('/static/icon/icon.json')
        .done(map => { iconMap = map; })
        .fail(() => console.log('Failed to load icon.json'))
        .always(() => {
            currentPath = new URLSearchParams(location.search).get('p') || '';
            history.replaceState({p: currentPath}, '', pageUrl(currentPath));
            refresh();
        });
});