"""Read-only SQLite browser for hjyy-server databases. Never writes or creates DB files."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from hjyy.sync.store import _unpack


def _connect_ro(path: Path) -> sqlite3.Connection:
    if not path.is_file() or path.is_symlink():
        raise FileNotFoundError(f'数据库文件不存在: {path}')
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA query_only=ON')
    return conn


def _tables(conn: sqlite3.Connection) -> dict[str, int]:
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    counts = {}
    for name in names:
        quoted = '"' + name.replace('"', '""') + '"'
        counts[name] = conn.execute(f'SELECT COUNT(*) FROM {quoted}').fetchone()[0]
    return counts


def _summarize_value(value, depth: int = 0):
    if depth >= 3:
        return f'<{type(value).__name__}>'
    if isinstance(value, dict):
        items = list(value.items())
        out = {str(k): _summarize_value(v, depth + 1) for k, v in items[:40]}
        if len(items) > 40:
            out['...'] = f'+{len(items) - 40} keys'
        return out
    if isinstance(value, list):
        out = [_summarize_value(v, depth + 1) for v in value[:30]]
        if len(value) > 30:
            out.append(f'...+{len(value) - 30}')
        return out
    if isinstance(value, bytes):
        return f'<bytes len={len(value)}>'
    if isinstance(value, float) and not (value == value and abs(value) != float('inf')):
        return str(value)
    return value


def discover_databases(repo_root: Path) -> list[dict]:
    """Return existing local SQLite databases under the local runtime directory without opening secrets."""
    candidates = [
        ('daily', '日常库 (M0)', repo_root / 'runtime' / 'data/hjyy.sqlite3'),
        ('m1', 'M1 单人实验库', repo_root / 'runtime' / 'HJYY-Dev/m1-server/data/hjyy.sqlite3'),
        ('m1c', 'M1c 双人实验库', repo_root / 'runtime' / 'HJYY-Dev/m1c-server/data/hjyy.sqlite3'),
        ('m1d', 'M1d 定位实验库', repo_root / 'runtime' / 'HJYY-Dev/m1d-server/data/hjyy.sqlite3'),
        ('m1g', 'M1g 连续游玩实验库', repo_root / 'runtime' / 'HJYY-Dev/m1g-server/data/hjyy.sqlite3'),
        ('catalog', '台服实表实验库', repo_root / 'runtime' / 'HJYY-Dev/catalog-server/data/hjyy.sqlite3'),
    ]
    hjyy_dev = repo_root / 'runtime' / 'HJYY-Dev'
    if hjyy_dev.is_dir():
        for child in sorted((*hjyy_dev.glob('catalog-copy-*'), *hjyy_dev.glob('catalog-fresh-*'))):
            db = child / 'data/hjyy.sqlite3'
            if db.is_file() and not db.is_symlink():
                candidates.append((child.name, f'隔离副本 ({child.name})', db))
    found = []
    for key, label, path in candidates:
        if path.is_file() and path.resolve() == path:
            st = path.stat()
            found.append({
                'key': key,
                'label': label,
                'path': str(path.resolve()),
                'size_bytes': st.st_size,
                'mtime': int(st.st_mtime),
            })
    return found


def read_overview(path: Path | None) -> dict:
    if path is None:
        return {'exists': False, 'reason': '未选择数据库'}
    if not path.is_file() or path.is_symlink():
        return {'exists': False, 'path': str(path), 'reason': '数据库文件尚未创建'}
    with closing(_connect_ro(path)) as conn:
        tables = _tables(conn)
        versions = []
        if 'schema_versions' in tables:
            versions = [r[0] for r in conn.execute(
                'SELECT version FROM schema_versions ORDER BY version')]
        st = path.stat()
        return {
            'exists': True,
            'path': str(path.resolve()),
            'size_bytes': st.st_size,
            'mtime': int(st.st_mtime),
            'schema_versions': versions,
            'tables': tables,
        }


def read_accounts(path: Path | None) -> list[dict]:
    if path is None or not path.is_file() or path.is_symlink():
        return []
    with closing(_connect_ro(path)) as conn:
        tables = _tables(conn)
        if 'accounts' not in tables:
            return []
        has_avatars = 'avatars' in tables
        if has_avatars:
            rows = conn.execute('''
                SELECT a.id, a.local_uid, a.created_at, a.last_login_at, a.status,
                       COUNT(v.id) AS avatar_count
                FROM accounts a
                LEFT JOIN avatars v ON v.account_id = a.id AND v.remove_ts = 0
                GROUP BY a.id
                ORDER BY a.last_login_at DESC
            ''').fetchall()
        else:
            rows = conn.execute('''
                SELECT id, local_uid, created_at, last_login_at, status, 0 AS avatar_count
                FROM accounts ORDER BY last_login_at DESC
            ''').fetchall()
        return [{
            'id_hex': r['id'].hex(),
            'local_uid': r['local_uid'],
            'status': r['status'],
            'created_at': r['created_at'],
            'last_login_at': r['last_login_at'],
            'avatar_count': r['avatar_count'],
        } for r in rows]


def read_avatars(path: Path | None, catalog=None) -> list[dict]:
    if path is None or not path.is_file() or path.is_symlink():
        return []
    with closing(_connect_ro(path)) as conn:
        tables = _tables(conn)
        if 'avatars' not in tables:
            return []
        sync_cols = {}
        if 'sync_state' in tables:
            # Inspect actual column names because schema evolved across revisions.
            cols = {r[1] for r in conn.execute('PRAGMA table_info(sync_state)')}
            entity_col = 'entity_id' if 'entity_id' in cols else ('entity' if 'entity' in cols else None)
            if entity_col and 'revision' in cols:
                ver_expr = 'schema_version' if 'schema_version' in cols else ('version' if 'version' in cols else 'NULL')
                for srow in conn.execute(f'SELECT {entity_col} AS ent, revision, {ver_expr} AS ver FROM sync_state'):
                    if isinstance(srow['ent'], (bytes, bytearray)):
                        sync_cols[bytes(srow['ent']).hex()] = (srow['revision'], srow['ver'])
        join_accounts = 'accounts' in tables
        sql = ('''
            SELECT v.id, v.account_id, a.local_uid, v.server_id, v.nickname, v.level,
                   v.school, v.body_type, v.spaceno, v.pos_x, v.pos_y, v.pos_z, v.yaw,
                   v.created_at, v.last_login_at, v.remove_ts
            FROM avatars v
            LEFT JOIN accounts a ON a.id = v.account_id
            ORDER BY v.remove_ts ASC, v.last_login_at DESC
        ''' if join_accounts else '''
            SELECT id, account_id, NULL AS local_uid, server_id, nickname, level,
                   school, body_type, spaceno, pos_x, pos_y, pos_z, yaw,
                   created_at, last_login_at, remove_ts
            FROM avatars ORDER BY remove_ts ASC, last_login_at DESC
        ''')
        out = []
        for r in conn.execute(sql).fetchall():
            pid_hex = r['id'].hex()
            sync_info = sync_cols.get(pid_hex)
            school_name = catalog.school_name(r['school']) if catalog else None
            scene_name = catalog.scene_name(r['spaceno']) if catalog else None
            out.append({
                'id_hex': pid_hex,
                'account_id_hex': r['account_id'].hex(),
                'local_uid': r['local_uid'],
                'server_id': r['server_id'],
                'nickname': r['nickname'],
                'level': r['level'],
                'school': r['school'],
                'school_name': school_name,
                'body_type': r['body_type'],
                'spaceno': r['spaceno'],
                'scene_name': scene_name,
                'position': [round(r['pos_x'], 3), round(r['pos_y'], 3), round(r['pos_z'], 3)],
                'yaw': round(r['yaw'], 4),
                'created_at': r['created_at'],
                'last_login_at': r['last_login_at'],
                'removed': bool(r['remove_ts']),
                'sync_revision': sync_info[0] if sync_info else None,
                'sync_schema_version': sync_info[1] if sync_info else None,
            })
        return out


def read_avatar_detail(path: Path | None, pid_hex: str, catalog=None) -> dict | None:
    if path is None or not path.is_file() or path.is_symlink():
        return None
    if len(pid_hex) != 24:
        return None
    try:
        pid = bytes.fromhex(pid_hex)
    except ValueError:
        return None
    with closing(_connect_ro(path)) as conn:
        tables = _tables(conn)
        if 'avatars' not in tables:
            return None
        row = conn.execute('''
            SELECT v.id, v.account_id, v.server_id, v.nickname, v.level, v.school,
                   v.body_type, v.spaceno, v.pos_x, v.pos_y, v.pos_z, v.yaw,
                   v.created_at, v.last_login_at, v.remove_ts, a.local_uid
            FROM avatars v
            LEFT JOIN accounts a ON a.id = v.account_id
            WHERE v.id = ?
        ''', (pid,)).fetchone() if 'accounts' in tables else None
        if row is None:
            return None
        detail = {
            'id_hex': row['id'].hex(),
            'account_id_hex': row['account_id'].hex(),
            'local_uid': row['local_uid'],
            'server_id': row['server_id'],
            'nickname': row['nickname'],
            'level': row['level'],
            'school': row['school'],
            'school_name': catalog.school_name(row['school']) if catalog else None,
            'body_type': row['body_type'],
            'spaceno': row['spaceno'],
            'scene_name': catalog.scene_name(row['spaceno']) if catalog else None,
            'position': [round(row['pos_x'], 3), round(row['pos_y'], 3), round(row['pos_z'], 3)],
            'yaw': round(row['yaw'], 4),
            'created_at': row['created_at'],
            'last_login_at': row['last_login_at'],
            'removed': bool(row['remove_ts']),
            'checkpoint': None,
            'recent_results': [],
        }
        if 'sync_state' in tables:
            cols = {r[1] for r in conn.execute('PRAGMA table_info(sync_state)')}
            entity_col = 'entity_id' if 'entity_id' in cols else ('entity' if 'entity' in cols else None)
            if entity_col:
                srow = conn.execute(f'SELECT * FROM sync_state WHERE {entity_col} = ?', (pid,)).fetchone()
                if srow is not None:
                    sdict = dict(srow)
                    raw_state = sdict.get('document')
                    decoded = None
                    if isinstance(raw_state, str):
                        try:
                            decoded = _summarize_value(_unpack(json.loads(raw_state)))
                        except Exception:
                            decoded = {'error': 'checkpoint_decode_failed'}
                    detail['checkpoint'] = {
                        'revision': sdict.get('revision'),
                        'schema_version': sdict.get('schema_version'),
                        'state': decoded,
                    }
        if 'sync_results' in tables:
            cols = {r[1] for r in conn.execute('PRAGMA table_info(sync_results)')}
            if {'entity', 'operation', 'revision', 'delivered'}.issubset(cols):
                rows = conn.execute(
                    'SELECT operation, revision, delivered FROM sync_results '
                    'WHERE entity = ? ORDER BY revision DESC LIMIT 20',
                    (pid,)).fetchall()
                detail['recent_results'] = [{
                    'operation': r['operation'][:64],
                    'revision': r['revision'],
                    'delivered': bool(r['delivered']),
                } for r in rows]
        return detail
