"""
Tests for file_manager_server/app.py   (run:  python -m pytest test_app.py -q)
วางไฟล์นี้ไว้ข้าง app.py ; ถ้าไม่มี hexss จะใช้ stub แทน
"""
import base64
import importlib.util
import io
import os
import stat
import sys
import types
import zipfile
from pathlib import Path

import pytest


def _load_app():
    try:
        import hexss  # noqa: F401
    except ImportError:
        def mod(name, **kw):
            m = types.ModuleType(name)
            m.__dict__.update(kw)
            sys.modules[name] = m

        mod('hexss', check_packages=lambda *a, **k: None, Config=object)
        mod('hexss.pyconfig', Config=object)
        mod('hexss.constants', CYAN='', END='')
        mod('hexss.network', get_local_ipv4_hosts=lambda: [], kill_process_on_port=lambda *a: None)
        mod('hexss.path', iterdir=lambda p: sorted(Path(p).iterdir()), list_drives=lambda: [],
            last_component=lambda p: Path(p).name, get_hexss_dir=lambda: Path('.'))
    spec = importlib.util.spec_from_file_location('fm_app', Path(__file__).with_name('app.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


A = _load_app()
H = {'X-Requested-With': 'XMLHttpRequest'}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """โฟลเดอร์ทดลอง + ค่า global ของ app กลับเป็นค่าเริ่มต้นทุกเทสต์"""
    monkeypatch.setattr(A, 'AUDIT_DIR', tmp_path / 'audit')
    monkeypatch.setattr(A, '_audit_logger', None)
    for h in list(__import__('logging').getLogger('file_manager_audit').handlers):
        __import__('logging').getLogger('file_manager_audit').removeHandler(h)
    monkeypatch.setattr(A, 'PASSWORD', '')
    monkeypatch.setattr(A, 'DELETE_MODE', 'trash')
    monkeypatch.setattr(A, 'ALLOWED_NETS', [])
    monkeypatch.setattr(A, '_auth_fails', {})
    monkeypatch.setattr(A, '_purge_checked', {})
    monkeypatch.setattr(A, 'trash_dir_for', lambda p: str(tmp_path / 'trash'))   # ไม่ยุ่ง root ของไดร์ฟจริง
    monkeypatch.setitem(sys.modules, 'send2trash', None)   # บังคับใช้ถังขยะสำรองของโปรแกรม (ไม่แตะ Recycle Bin จริง)
    root = tmp_path / 'data'
    root.mkdir()
    return types.SimpleNamespace(tmp=tmp_path, root=root, c=A.app.test_client())


def post(env, url, **data):
    return env.c.post(url, data=data, headers=H)


def mk(root, rel, text=None):
    p = Path(root) / rel
    if text is None:
        p.mkdir(parents=True, exist_ok=True)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding='utf-8', newline='')
    return str(p)


# ------------------------------------------------------------------ move
def test_move_conflict_overwrite_and_guards(env):
    a = mk(env.root, 'A/f1.txt', 'one')
    mk(env.root, 'B/f1.txt', 'old')
    r = post(env, '/move', src=a, dest_dir=str(env.root / 'B'))
    assert r.status_code == 409 and r.get_json()['exists'] == ['f1.txt']
    assert Path(a).read_text() == 'one'
    r = post(env, '/move', src=a, dest_dir=str(env.root / 'B'), overwrite='1')
    assert r.status_code == 200 and not Path(a).exists()
    assert (env.root / 'B/f1.txt').read_text() == 'one'


def test_move_folder_into_itself_or_child_rejected(env):
    mk(env.root, 'A/sub/x.txt', 'x')
    for dest in (env.root / 'A', env.root / 'A/sub'):
        r = post(env, '/move', src=str(env.root / 'A'), dest_dir=str(dest))
        assert r.status_code == 400 and 'into itself' in r.get_json()['errors'][0]['error']


def test_move_partial_207(env):
    mk(env.root, 'B')
    g = mk(env.root, 'A/g.txt', 'g')
    r = env.c.post('/move', data={'src': [g, str(env.root / 'A/nope.txt')], 'dest_dir': str(env.root / 'B')}, headers=H)
    assert r.status_code == 207 and (env.root / 'B/g.txt').exists()


def test_csrf_header_required(env):
    r = env.c.post('/move', data={'src': 'x', 'dest_dir': str(env.root)})
    assert r.status_code == 403


# ------------------------------------------------------------------ delete / trash
def test_delete_goes_to_trash_and_is_recoverable(env):
    f = mk(env.root, 'f.txt', 'hello')
    d = mk(env.root, 'dir/inner.txt', 'in')
    r = env.c.post('/delete', data={'path': [f, str(env.root / 'dir')]}, headers=H)
    j = r.get_json()
    assert r.status_code == 200 and j['mode'] == 'trash' and len(j['deleted']) == 2
    assert not Path(f).exists() and not (env.root / 'dir').exists()
    names = os.listdir(env.tmp / 'trash')
    assert any(n.endswith('_f.txt') for n in names) and any(n.endswith('_dir') for n in names)
    trashed = next(n for n in names if n.endswith('_f.txt'))
    assert (env.tmp / 'trash' / trashed).read_text() == 'hello'


def test_delete_permanent_flag_and_readonly(env):
    f = mk(env.root, 'ro.txt', 'x')
    os.chmod(f, stat.S_IREAD)
    d = mk(env.root, 'd/ro2.txt', 'y')
    os.chmod(d, stat.S_IREAD)
    r = env.c.post('/delete', data={'path': [f, str(env.root / 'd')], 'permanent': '1'}, headers=H)
    assert r.status_code == 200 and r.get_json()['mode'] == 'permanent'
    assert not Path(f).exists() and not (env.root / 'd').exists()
    assert not (env.tmp / 'trash').exists()


def test_delete_needs_permanent_when_trash_unavailable(env, monkeypatch):
    f = mk(env.root, 'f.txt', 'x')

    def boom(path):
        raise OSError(18, 'Invalid cross-device link')

    monkeypatch.setattr(A, 'move_to_trash', boom)
    r = env.c.post('/delete', data={'path': f}, headers=H)
    j = r.get_json()
    assert r.status_code == 409 and j['needs_permanent'] == [f] and Path(f).exists()
    r = env.c.post('/delete', data={'path': f, 'permanent': '1'}, headers=H)   # ผู้ใช้ยืนยัน
    assert r.status_code == 200 and not Path(f).exists()


def test_delete_inside_trash_is_permanent_and_root_refused(env):
    f = mk(env.tmp, 'x/' + A.TRASH_DIRNAME + '/20200101-000000_old.txt', 'x')
    r = env.c.post('/delete', data={'path': f}, headers=H)
    assert r.status_code == 200 and not Path(f).exists()
    r = env.c.post('/delete', data={'path': os.path.splitdrive(str(env.root))[0] + os.sep}, headers=H)
    assert r.status_code == 400


def test_purge_old_trash_only_touches_our_names(env, monkeypatch):
    t = env.tmp / 'trash'
    t.mkdir()
    old = t / '20000101-000000_old.txt'
    keep = t / 'mine.txt'
    new = t / (A.time.strftime('%Y%m%d-%H%M%S') + '_new.txt')
    for p in (old, keep, new):
        p.write_text('x')
    monkeypatch.setattr(A, 'TRASH_KEEP_DAYS', 30)
    A.purge_old_trash(str(t))
    assert not old.exists() and keep.exists() and new.exists()


# ------------------------------------------------------------------ password
def basic(pw, user='u'):
    return {'Authorization': 'Basic ' + base64.b64encode(f'{user}:{pw}'.encode()).decode()}


def test_password_protects_everything_but_status(env, monkeypatch):
    monkeypatch.setattr(A, 'PASSWORD', 's3cret')
    assert env.c.get('/api/status').status_code == 200                       # ตัวเช็ก server รันอยู่ ต้องผ่าน
    r = env.c.get('/api/iterdir', query_string={'p': str(env.root)})
    assert r.status_code == 401 and 'Basic' in r.headers['WWW-Authenticate']
    assert env.c.get('/api/iterdir', query_string={'p': str(env.root)}, headers=basic('wrong')).status_code == 401
    ok = env.c.get('/api/iterdir', query_string={'p': str(env.root)}, headers=basic('s3cret'))
    assert ok.status_code == 200 and ok.get_json()['success']


def test_password_rate_limit(env, monkeypatch):
    monkeypatch.setattr(A, 'PASSWORD', 's3cret')
    for _ in range(A.AUTH_MAX_FAILS):
        assert env.c.get('/api/iterdir', headers=basic('bad')).status_code == 401
    assert env.c.get('/api/iterdir', headers=basic('bad')).status_code == 429
    assert env.c.get('/api/iterdir', headers=basic('s3cret')).status_code == 429   # ถูกล็อกช่วงหนึ่ง แม้รหัสถูก


def test_unicode_password(env, monkeypatch):
    monkeypatch.setattr(A, 'PASSWORD', 'รหัสลับ123')
    r = env.c.get('/api/iterdir', query_string={'p': str(env.root)}, headers=basic('รหัสลับ123'))
    assert r.status_code == 200


# ------------------------------------------------------------------ edit
def test_edit_preserves_line_endings(env):
    crlf = mk(env.root, 'crlf.txt', 'a\r\nb\r\n')
    lf = mk(env.root, 'lf.txt', 'a\nb\n')
    for path, expect in ((crlf, 'crlf'), (lf, 'lf')):
        j = env.c.get('/edit', query_string={'path': path}).get_json()
        assert j['newline'] == expect and '\r' not in j['content']
        r = post(env, '/edit?path=' + path, content=j['content'] + 'c\n', newline=j['newline'], mtime=j['mtime'])
        assert r.status_code == 200
        raw = Path(path).read_bytes()
        assert raw.count(b'\r\n') == (3 if expect == 'crlf' else 0)
        assert raw.count(b'\n') == 3


def test_edit_detects_concurrent_change(env):
    f = mk(env.root, 'f.txt', 'v1\n')
    j = env.c.get('/edit', query_string={'path': f}).get_json()
    Path(f).write_text('someone else\n')
    os.utime(f, ns=(1, 1))                                                    # mtime เปลี่ยนแน่นอน
    r = post(env, '/edit?path=' + f, content='mine\n', newline='lf', mtime=j['mtime'])
    assert r.status_code == 409 and r.get_json().get('changed') is True
    assert Path(f).read_text() == 'someone else\n'
    r = post(env, '/edit?path=' + f, content='mine\n', newline='lf', mtime=j['mtime'], overwrite='1')
    assert r.status_code == 200 and Path(f).read_text() == 'mine\n'


def test_edit_new_file_conflict_and_atomic_leaves_no_temp(env):
    f = mk(env.root, 'f.txt', 'x')
    assert post(env, '/edit?path=' + f, content='y', mode='new').status_code == 409
    assert post(env, '/edit?path=' + f, content='y', mode='new', overwrite='1').status_code == 200
    assert not [n for n in os.listdir(env.root) if n.startswith('.fm_')]
    nf = str(env.root / 'sub/new.txt')                                         # ไฟล์ใหม่ในโฟลเดอร์ที่ยังไม่มี
    assert post(env, '/edit?path=' + nf, content='hello', newline='lf', mode='new').status_code == 200
    assert Path(nf).read_text() == 'hello'


def test_edit_non_utf8_rejected(env):
    f = Path(env.root) / 'bin.dat'
    f.write_bytes(b'\xff\xfe\x00\x01')
    assert env.c.get('/edit', query_string={'path': str(f)}).status_code == 415


# ------------------------------------------------------------------ download
def test_download_multiple_as_zip(env):
    a = mk(env.root, 'a.txt', 'A')
    mk(env.root, 'dir/in.txt', 'IN')
    mk(env.root, 'empty')
    r = env.c.get('/download', query_string=[('path', a), ('path', str(env.root / 'dir')), ('path', str(env.root / 'empty'))])
    assert r.status_code == 200 and r.mimetype == 'application/zip'
    names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
    assert 'a.txt' in names and 'dir/in.txt' in names and 'empty/' in names


def test_download_single_dir_keeps_old_layout_and_missing_404(env):
    mk(env.root, 'dir/in.txt', 'IN')
    r = env.c.get('/download', query_string={'path': str(env.root / 'dir')})
    assert zipfile.ZipFile(io.BytesIO(r.data)).namelist() == ['in.txt']
    assert env.c.get('/download', query_string={'path': str(env.root / 'nope')}).status_code == 404
    assert env.c.get('/download').status_code == 400


# ------------------------------------------------------------------ listing / audit
def test_iterdir_has_mtime_and_size(env):
    mk(env.root, 'f.txt', 'abc')
    mk(env.root, 'd')
    j = env.c.get('/api/iterdir', query_string={'p': str(env.root)}).get_json()
    by = {c['name']: c for c in j['children']}
    assert by['f.txt']['size'] == 3 and isinstance(by['f.txt']['mtime'], float)
    assert by['d']['type'] == 'dir' and by['d']['size'] is None


def test_audit_log_records_mutations(env):
    f = mk(env.root, 'f.txt', 'x')
    post(env, '/rename', old_path=f, new_path=str(env.root / 'g.txt'))
    post(env, '/delete', path=str(env.root / 'g.txt'))
    log = (env.tmp / 'audit' / 'logs' / 'file_manager_audit.log').read_text(encoding='utf-8')
    assert '| rename |' in log and '| delete |' in log and 'g.txt' in log


# ------------------------------------------------------------------ SQLite viewer (read-only)
import hashlib
import json
import sqlite3


def make_db(path, wal=False):
    con = sqlite3.connect(str(path))
    if wal:
        con.execute('PRAGMA journal_mode=WAL')
    con.executescript('''
        CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, qty INTEGER, note TEXT, blob BLOB, big INTEGER);
        CREATE INDEX idx_items_name ON items(name);
        CREATE TABLE "สินค้า" ("ชื่อ.สินค้า" TEXT, "ราคา" REAL);
        CREATE TABLE "we""ird" (a);
        CREATE VIEW v_dup AS SELECT i.id, j.id FROM items i JOIN items j ON j.id = i.id;
    ''')
    for i in range(1, 121):
        con.execute('INSERT INTO items VALUES (?,?,?,?,?,?)',
                    (i, f'item {i:03d}' if i != 7 else '100%_match', i % 5, 'x' * 3000 if i == 3 else None,
                     b'\x00\x01\x02' if i == 4 else None, 2 ** 60 if i == 5 else i))
    con.execute('INSERT INTO "สินค้า" VALUES (?,?)', ('ปากกา', 12.5))
    con.commit()
    if not wal:
        con.close()
    return con if wal else None


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.fixture
def dbfile(env):
    p = env.root / 'test.db'
    make_db(p)
    return str(p)


def rows(env, db, **kw):
    data = {'p': db, 'table': 'items', 'page': 1, 'size': 50, **kw}
    return env.c.post('/api/db/rows', data=data, headers=H)


def test_db_info_and_schema(env, dbfile):
    j = env.c.get('/api/db/info', query_string={'p': dbfile}).get_json()
    names = [(t['name'], t['type']) for t in j['tables']]
    assert ('items', 'table') in names and ('สินค้า', 'table') in names and ('v_dup', 'view') in names
    assert not any(n.startswith('sqlite_') for n, _ in names)
    s = env.c.get('/api/db/schema', query_string={'p': dbfile, 'table': 'items'}).get_json()
    assert [c['name'] for c in s['columns']] == ['id', 'name', 'qty', 'note', 'blob', 'big']
    assert s['columns'][0]['pk'] == 1 and 'CREATE TABLE items' in s['create_sql']
    assert s['indexes'] == [{'name': 'idx_items_name', 'unique': False, 'columns': ['name']}]
    assert env.c.get('/api/db/schema', query_string={'p': dbfile, 'table': 'nope'}).status_code == 404
    th = env.c.get('/api/db/schema', query_string={'p': dbfile, 'table': 'สินค้า'}).get_json()
    assert [c['name'] for c in th['columns']] == ['ชื่อ.สินค้า', 'ราคา']          # ชื่อไทย + มีจุด


def test_db_rows_paging_sort_filter_search(env, dbfile):
    j = rows(env, dbfile, page=1, size=50).get_json()
    assert len(j['rows']) == 50 and j['total'] == 120 and j['last_page'] == 3
    j3 = rows(env, dbfile, page=3, size=50).get_json()
    assert len(j3['rows']) == 20 and j3['rows'][0][0] == 101
    srt = rows(env, dbfile, sort=json.dumps([{'field': 'id', 'dir': 'desc'}]), size=5).get_json()
    assert [r[0] for r in srt['rows']] == [120, 119, 118, 117, 116]
    flt = rows(env, dbfile, filter=json.dumps([{'field': 'name', 'type': 'like', 'value': 'item 01'}])).get_json()
    assert flt['total'] == 10 and flt['last_page'] == 1
    assert rows(env, dbfile, q='100%_match').get_json()['total'] == 1           # % และ _ ถูก escape ไม่ใช่ wildcard
    assert rows(env, dbfile, q='zzzz').get_json()['rows'] == []
    assert len(rows(env, dbfile, size=100000).get_json()['rows']) == 120        # ถูกจำกัดที่ DB_PAGE_MAX (500) > 120 แถวจริง


def test_db_cell_serialization(env, dbfile):
    r = rows(env, dbfile, size=10).get_json()['rows']
    by = {x[0]: x for x in r}
    assert by[3][3]['n'] == 3000 and len(by[3][3]['t']) == A.DB_CELL_MAX      # ข้อความยาวถูกตัด
    assert by[4][4] == {'b': 3}                                                # BLOB ไม่ส่งเนื้อหา
    assert by[5][5] == str(2 ** 60)                                            # int ใหญ่เกิน JS -> string
    assert by[1][3] is None


def test_db_view_duplicate_columns_and_unicode_table(env, dbfile):
    j = env.c.post('/api/db/rows', data={'p': dbfile, 'table': 'v_dup', 'page': 1, 'size': 5}, headers=H).get_json()
    assert j['success'] and len(j['rows'][0]) == 2                              # คอลัมน์ id ซ้ำชื่อ แต่ตำแหน่งยังครบ
    t = env.c.post('/api/db/rows', data={'p': dbfile, 'table': 'สินค้า', 'page': 1, 'size': 5,
                                         'filter': json.dumps([{'field': 'ชื่อ.สินค้า', 'type': 'like', 'value': 'ปาก'}])},
                   headers=H).get_json()
    assert t['rows'] == [['ปากกา', 12.5]]


def test_db_identifier_injection_is_rejected(env, dbfile):
    before = sha(dbfile)
    evil = 'items"; DROP TABLE items; --'
    assert rows(env, dbfile, table=evil).status_code == 404
    r = rows(env, dbfile, sort=json.dumps([{'field': 'id"; DROP TABLE items; --', 'dir': 'asc'}]))
    assert r.status_code == 200 and len(r.get_json()['rows']) == 50              # ชื่อคอลัมน์ไม่อยู่ใน schema -> ข้ามเฉย ๆ
    r = rows(env, dbfile, sort=json.dumps([{'field': 'id', 'dir': 'asc; DROP TABLE items'}]))
    assert r.status_code == 200
    r = rows(env, dbfile, filter=json.dumps([{'field': 'name', 'value': "x' OR '1'='1"}]))
    assert r.get_json()['total'] == 0                                            # ค่าเป็น parameter ไม่ใช่ส่วนของ SQL
    assert rows(env, dbfile, sort='not json').status_code == 400
    assert rows(env, dbfile, sort='{"a":1}').status_code == 400
    assert sha(dbfile) == before and sqlite3.connect(dbfile).execute('SELECT COUNT(*) FROM items').fetchone()[0] == 120


def query(env, db, sql):
    return env.c.post('/api/db/query', data={'p': db, 'sql': sql}, headers=H)


def test_db_query_readonly_enforced(env, dbfile):
    before = sha(dbfile)
    ok = query(env, dbfile, 'SELECT id, name FROM items WHERE id <= 3 ORDER BY id').get_json()
    assert ok['columns'] == ['id', 'name'] and [r[0] for r in ok['rows']] == [1, 2, 3] and not ok['truncated']
    assert query(env, dbfile, 'PRAGMA table_info(items)').get_json()['rows'][0][1] == 'id'
    assert query(env, dbfile, 'SELECT count(*) FROM pragma_table_info("items")').status_code == 200
    for bad in ('DELETE FROM items', 'UPDATE items SET qty = 0', 'INSERT INTO items(id) VALUES (999)', 'DROP TABLE items',
                'CREATE TABLE z(a)', "ATTACH DATABASE 'x.db' AS x", 'PRAGMA journal_mode = DELETE', 'PRAGMA user_version = 5',
                'VACUUM', 'BEGIN', "SELECT 1; DELETE FROM items", 'REINDEX'):
        r = query(env, dbfile, bad)
        assert r.status_code == 400 and not r.get_json()['success'], bad
    assert sha(dbfile) == before
    assert not os.path.exists(os.path.join(os.path.dirname(dbfile), 'x.db'))
    assert query(env, dbfile, '   ').status_code == 400


def test_db_query_row_cap_and_timeout(env, dbfile, monkeypatch):
    monkeypatch.setattr(A, 'DB_QUERY_ROWS', 10)
    j = query(env, dbfile, 'SELECT * FROM items').get_json()
    assert len(j['rows']) == 10 and j['truncated'] is True
    monkeypatch.setattr(A, 'DB_QUERY_TIMEOUT', 0.3)
    r = query(env, dbfile, 'WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) FROM c')
    assert r.status_code == 400 and 'too long' in r.get_json()['error']


def test_db_rejects_non_sqlite_and_audits(env):
    fake = env.root / 'Thumbs.db'
    fake.write_bytes(b'not sqlite at all, just some bytes')
    assert env.c.get('/api/db/info', query_string={'p': str(fake)}).status_code == 415
    empty = env.root / 'empty.db'
    empty.write_bytes(b'')
    assert env.c.get('/api/db/info', query_string={'p': str(empty)}).status_code == 415
    assert env.c.get('/api/db/info', query_string={'p': str(env.root / 'missing.db')}).status_code == 404
    assert env.c.get('/api/db/info', query_string={'p': str(env.root)}).status_code == 404   # โฟลเดอร์
    good = env.root / 'g.db'
    make_db(good)
    query(env, str(good), 'SELECT 1')
    log = (env.tmp / 'audit' / 'logs' / 'file_manager_audit.log').read_text(encoding='utf-8')
    assert '| db_query |' in log and 'SELECT 1' in log


def test_db_wal_database_reads_latest_commits(env):
    p = env.root / 'wal.db'
    con = make_db(p, wal=True)                                   # connection ฝั่งโปรแกรมอื่นยังเปิดค้างอยู่
    con.execute("INSERT INTO items(id, name) VALUES (1000, 'only in wal')")
    con.commit()
    assert os.path.exists(str(p) + '-wal')
    j = rows(env, str(p), q='only in wal').get_json()
    assert j['success'] and j['total'] == 1                      # ข้อมูลที่ยังอยู่ใน -wal ต้องเห็นด้วย
    con.close()


def test_db_requires_csrf_header_and_password(env, dbfile, monkeypatch):
    assert env.c.post('/api/db/rows', data={'p': dbfile, 'table': 'items'}).status_code == 403
    monkeypatch.setattr(A, 'PASSWORD', 'pw')
    assert env.c.get('/api/db/info', query_string={'p': dbfile}).status_code == 401
    assert env.c.get('/api/db/info', query_string={'p': dbfile}, headers=basic('pw')).status_code == 200


def test_db_table_locked_by_writer_is_reported(env, dbfile):
    w = sqlite3.connect(dbfile, isolation_level=None)
    w.execute('BEGIN EXCLUSIVE')                                  # โปรแกรมอื่นล็อกไฟล์ไว้
    try:
        r = env.c.get('/api/db/info', query_string={'p': dbfile})
        assert r.status_code == 503 and 'locked' in r.get_json()['error'].lower()
    finally:
        w.execute('ROLLBACK')
        w.close()
    assert env.c.get('/api/db/info', query_string={'p': dbfile}).status_code == 200


# ------------------------------------------------------------------ SQLite editor (read/write)
def test_db_cell_get_and_update_and_coercion(env, dbfile):
    # GET full value of truncated cell (row id=3 has 3000 'x' chars)
    g = env.c.get('/api/db/cell', query_string={
        'p': dbfile, 'table': 'items', 'column': 'note', 'row_key': json.dumps(3)
    }).get_json()
    assert g['success'] and not g['is_blob'] and not g['is_null'] and g['value'] == 'x' * 3000

    # Update numeric & text cells + set NULL
    r1 = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'items', 'column': 'qty', 'row_key': json.dumps(1), 'value': '42', 'is_null': '0'
    }, headers=H).get_json()
    assert r1['success'] and r1['value'] == 42 and isinstance(r1['value'], int)

    r2 = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'items', 'column': 'name', 'row_key': json.dumps(1), 'value': '', 'is_null': '1'
    }, headers=H).get_json()
    assert r2['success'] and r2['value'] is None

    with sqlite3.connect(dbfile) as con:
        assert con.execute('SELECT name, qty, typeof(qty) FROM items WHERE id = 1').fetchone() == (None, 42, 'integer')

    log = (env.tmp / 'audit' / 'logs' / 'file_manager_audit.log').read_text(encoding='utf-8')
    assert '| db_update_cell |' in log


def test_db_blob_and_generated_and_view_guards(env, dbfile):
    # BLOB (row id=4) cannot be overwritten with text, but can be cleared to NULL
    bad_blob = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'items', 'column': 'blob', 'row_key': json.dumps(4), 'value': 'abc', 'is_null': '0'
    }, headers=H)
    assert bad_blob.status_code == 400 and 'blob' in bad_blob.get_json()['error'].lower()

    ok_null = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'items', 'column': 'blob', 'row_key': json.dumps(4), 'value': '', 'is_null': '1'
    }, headers=H)
    assert ok_null.status_code == 200 and ok_null.get_json()['value'] is None

    # Views cannot be edited directly
    v_bad = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'v_dup', 'column': 'id', 'row_key': json.dumps(1), 'value': '9', 'is_null': '0'
    }, headers=H)
    assert v_bad.status_code == 400 and 'view' in v_bad.get_json()['error'].lower()

    # Generated columns cannot be modified, and updating base column recalculates generated value
    with sqlite3.connect(dbfile) as con:
        con.execute('CREATE TABLE gen_t (id INTEGER PRIMARY KEY, a INT, g INT GENERATED ALWAYS AS (a * 10) STORED)')
        con.execute('INSERT INTO gen_t (id, a) VALUES (1, 5)')
    s = env.c.get('/api/db/schema', query_string={'p': dbfile, 'table': 'gen_t'}).get_json()
    assert s['editable'] is True and [c['generated'] for c in s['columns']] == [False, False, True]
    g_bad = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'gen_t', 'column': 'g', 'row_key': json.dumps(1), 'value': '99', 'is_null': '0'
    }, headers=H)
    assert g_bad.status_code == 400 and 'generated' in g_bad.get_json()['error'].lower()
    g_ok = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'gen_t', 'column': 'a', 'row_key': json.dumps(1), 'value': '7', 'is_null': '0'
    }, headers=H).get_json()
    assert g_ok['success'] and g_ok['row'] == [1, 7, 70]


def test_db_insert_and_delete_rows_and_without_rowid(env, dbfile):
    # Insert into regular rowid table (auto PK + explicit values + NULL)
    ins = env.c.post('/api/db/row/insert', data={
        'p': dbfile, 'table': 'items',
        'values': json.dumps({
            'id': {'use_default': True, 'is_null': False, 'value': ''},
            'name': {'use_default': False, 'is_null': False, 'value': 'added_item'},
            'qty': {'use_default': False, 'is_null': False, 'value': '99'},
            'note': {'use_default': False, 'is_null': True, 'value': ''},
        })
    }, headers=H).get_json()
    assert ins['success'] and ins['lastrowid'] == 121

    # Delete multiple rows
    dl = env.c.post('/api/db/row/delete', data={
        'p': dbfile, 'table': 'items', 'row_keys': json.dumps([120, 121])
    }, headers=H).get_json()
    assert dl['success'] and dl['deleted'] == 2
    with sqlite3.connect(dbfile) as con:
        assert con.execute('SELECT COUNT(*) FROM items').fetchone()[0] == 119

    # WITHOUT ROWID composite PK table
    with sqlite3.connect(dbfile) as con:
        con.execute('CREATE TABLE kv_wr (ns TEXT, k TEXT, v REAL, PRIMARY KEY (ns, k)) WITHOUT ROWID')
        con.execute("INSERT INTO kv_wr VALUES ('cfg', 'rate', 1.5)")
    sc = env.c.get('/api/db/schema', query_string={'p': dbfile, 'table': 'kv_wr'}).get_json()
    assert sc['editable'] is True and sc['row_key_mode'] == 'pk'
    rw = env.c.post('/api/db/rows', data={'p': dbfile, 'table': 'kv_wr', 'page': 1, 'size': 10}, headers=H).get_json()
    assert rw['row_keys'] == [['cfg', 'rate']]

    up = env.c.post('/api/db/cell', data={
        'p': dbfile, 'table': 'kv_wr', 'column': 'k', 'row_key': json.dumps(['cfg', 'rate']),
        'value': 'speed', 'is_null': '0'
    }, headers=H).get_json()
    assert up['success'] and up['row_key'] == ['cfg', 'speed']
    dl_wr = env.c.post('/api/db/row/delete', data={
        'p': dbfile, 'table': 'kv_wr', 'row_keys': json.dumps([['cfg', 'speed']])
    }, headers=H).get_json()
    assert dl_wr['success'] and dl_wr['deleted'] == 1

    log = (env.tmp / 'audit' / 'logs' / 'file_manager_audit.log').read_text(encoding='utf-8')
    assert '| db_insert_row |' in log and '| db_delete_rows |' in log


def test_db_query_write_mode_and_readonly_file_guard(env, dbfile):
    # Default mode (without write=1) still blocks mutations
    assert env.c.post('/api/db/query', data={'p': dbfile, 'sql': 'DELETE FROM items WHERE id = 1'}, headers=H).status_code == 400

    # With write=1: DML & DDL succeed and return rowcount + refreshed tables
    u = env.c.post('/api/db/query', data={
        'p': dbfile, 'sql': "UPDATE items SET name = 'updated_sql' WHERE id <= 2", 'write': '1'
    }, headers=H).get_json()
    assert u['success'] and u['rowcount'] == 2

    c = env.c.post('/api/db/query', data={
        'p': dbfile, 'sql': 'CREATE TABLE new_tbl (x INTEGER PRIMARY KEY, y TEXT)', 'write': '1'
    }, headers=H).get_json()
    assert c['success'] and any(t['name'] == 'new_tbl' for t in c['tables'])

    # ATTACH / DETACH and unsafe PRAGMAs remain strictly blocked even with write=1
    other = str(env.root / 'escaped.db')
    for forbidden in (f"ATTACH DATABASE '{other}' AS ext", 'DETACH DATABASE main', 'PRAGMA writable_schema = ON'):
        bad = env.c.post('/api/db/query', data={'p': dbfile, 'sql': forbidden, 'write': '1'}, headers=H)
        assert bad.status_code == 400 and not bad.get_json()['success'], forbidden
    assert not os.path.exists(other)

    # Read-only file on disk reports writable=False and rejects write operations with 403
    if not hasattr(os, 'geteuid') or os.geteuid() != 0:
        os.chmod(dbfile, stat.S_IREAD)
        try:
            info = env.c.get('/api/db/info', query_string={'p': dbfile}).get_json()
            assert info['writable'] is False
            ro_err = env.c.post('/api/db/cell', data={
                'p': dbfile, 'table': 'items', 'column': 'qty', 'row_key': json.dumps(1), 'value': '5', 'is_null': '0'
            }, headers=H)
            assert ro_err.status_code == 403
        finally:
            os.chmod(dbfile, stat.S_IWRITE | stat.S_IREAD)

    log = (env.tmp / 'audit' / 'logs' / 'file_manager_audit.log').read_text(encoding='utf-8')
    assert '| db_query_write |' in log


# ------------------------------------------------------------------ home page (Drives + Quick Access)
def test_root_serves_page_on_both_os(env, monkeypatch):
    monkeypatch.setattr(A, 'PAGE', Path(__file__).with_name('templates') / 'file_manager.html')
    for os_name in ('posix', 'nt'):
        monkeypatch.setattr(A.os, 'name', os_name)
        assert env.c.get('/').status_code == 200
        assert env.c.get('/?p=%2F').status_code == 200


def test_iterdir_home_linux_filters_mounts_and_quick_access(env, monkeypatch):
    fake_home = env.tmp / 'fake_home'
    (fake_home / 'Desktop').mkdir(parents=True)
    (fake_home / 'Downloads').mkdir(parents=True)

    monkeypatch.setattr(A, 'list_drives', lambda: [
        {'path': '/', 'type': 'Fixed'},
        {'path': '/boot', 'type': 'Fixed'},
        {'path': '/boot/efi', 'type': 'Fixed'},
        {'path': '/var/log', 'type': 'Fixed'},
        {'path': '/mnt/nas', 'type': 'Network'},
        {'path': '/media/usb', 'type': 'Removable'},
    ])
    monkeypatch.setattr(A.Path, 'home', classmethod(lambda cls: fake_home))
    monkeypatch.setattr(A.os, 'name', 'posix')

    j = env.c.get('/api/iterdir', query_string={'p': ''}).get_json()
    assert j['success'] and j['home'] is True
    by_id = {s['id']: s['items'] for s in j['sections']}
    assert [(x['name'], x['drive_type']) for x in by_id['drives']] == [
        ('/', 'Fixed'),
        ('/mnt/nas', 'Network'),
        ('/media/usb', 'Removable'),
    ]
    assert [x['name'] for x in by_id['quick_access']] == ['Home', 'Desktop', 'Downloads']
    assert len(j['children']) == len(by_id['drives']) + len(by_id['quick_access'])


def test_iterdir_home_windows_drives_and_quick_access(env, monkeypatch):
    fake_home = env.tmp / 'win_home'
    (fake_home / 'Documents').mkdir(parents=True)

    monkeypatch.setattr(A, 'list_drives', lambda: [
        {'path': 'C:\\', 'type': 'Fixed'},
        {'path': 'Y:\\', 'type': 'Network'},
    ])
    monkeypatch.setattr(A.Path, 'home', classmethod(lambda cls: fake_home))
    monkeypatch.setattr(A.os, 'name', 'nt')

    j = env.c.get('/api/iterdir', query_string={'p': ''}).get_json()
    assert j['success'] and j['home'] is True
    by_id = {s['id']: s['items'] for s in j['sections']}
    assert [(x['name'], x['drive_type']) for x in by_id['drives']] == [
        ('C:\\', 'Fixed'),
        ('Y:\\', 'Network'),
    ]
    assert [x['name'] for x in by_id['quick_access']] == ['Home', 'Documents']