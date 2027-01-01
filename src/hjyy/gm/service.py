"""Unified GM service facade supporting live same-process control and offline read-only mode."""
import asyncio
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time
from typing import Any
from uuid import uuid4

from hjyy.config import ROOT
from hjyy.services import diamonds, mail as mail_service
from hjyy.services.console import CommandContext
from hjyy.storage import emails as email_store
from hjyy.sync.equipment import BAG as EQUIP_BAG, WORN as EQUIP_WORN
from hjyy.sync.p9_equip_deep import iter_items
from hjyy.services.chapter import CURRENT, instances
from hjyy.services.movement import MoveError
from hjyy.services.tables import TableError
from hjyy.services.task_items import BAG, NORMAL_BAG, item_entries
from hjyy.sync.schema import View
from . import debug_presets
from .audit import AUDIT_WARNING, AuditLog
from .catalog import GmCatalog, to_jsonable
from . import db_view


def _pose(position, yaw):
    """Keep missing TW marker components null, including a missing orientation."""
    return {
        'position': None if position is None else [None if v is None else round(float(v), 3) for v in position],
        'yaw': None if yaw is None else round(float(yaw), 4),
    }


def _int_arg(payload: dict, key: str, *, minimum: int | None = None, maximum: int | None = None) -> int:
    val = payload.get(key)
    if type(val) is bool:
        raise ValueError(f'{key} 必须是整数')
    if type(val) is str and val.strip().lstrip('-').isdecimal():
        val = int(val.strip())
    if type(val) is not int:
        raise ValueError(f'{key} 必须是整数')
    if minimum is not None and val < minimum:
        raise ValueError(f'{key} 不能小于 {minimum}')
    if maximum is not None and val > maximum:
        raise ValueError(f'{key} 不能大于 {maximum}')
    return val


def _safe_str(payload: dict, key: str, *, max_len: int = 64) -> str:
    val = payload.get(key)
    if type(val) is not str:
        raise ValueError(f'{key} 必须是字符串')
    val = val.strip()
    if not val or len(val) > max_len or any(ch.isspace() for ch in val):
        raise ValueError(f'{key} 格式无效')
    return val


ATTR_SUMMARY_FIELDS = (
    'XIUWEI', 'HP', 'HP_MAX', 'MP', 'MP_MAX', 'QINGGONG_VALUE',
    'P_ATK_MIN', 'P_ATK_MAX', 'M_ATK_MIN', 'M_ATK_MAX', 'P_DEF', 'M_DEF', 'CRI', 'HIT',
)


def _attr_summary(raw: dict) -> dict:
    attr = raw.get('attr') if isinstance(raw, dict) else None
    attr = attr if isinstance(attr, dict) else {}
    summary = {'XIUWEI': attr.get('XIUWEI'), 'max_xiuwei': raw.get('max_xiuwei')}
    for key in ATTR_SUMMARY_FIELDS:
        if key != 'XIUWEI':
            summary[key] = attr.get(key)
    return summary


POTENTIAL_FIELDS = (
    'total_potential_point', 'used_potential_plan', 'last_potential_plan', 'wash_time',
    'exp_potential', 'open_potential_plan', 'potential_plan', 'potential_point',
    'diamond', 'free_diamond',
)
POTENTIAL_DEFAULTS = {
    'total_potential_point': 0, 'used_potential_plan': 0, 'last_potential_plan': -1,
    'wash_time': 0, 'exp_potential': 0, 'open_potential_plan': {}, 'potential_plan': {},
    'potential_point': {}, 'diamond': 0, 'free_diamond': 0,
}


def _gem_entries(item: Mapping, cat: GmCatalog) -> list[dict]:
    info = item.get('diamond_info')
    if not isinstance(info, Mapping):
        return []
    pairs = []
    for slot, no in info.items():
        key = (0, slot) if type(slot) is int else (1, str(slot))
        pairs.append((key, slot, no))
    pairs.sort(key=lambda entry: entry[0])
    rows = []
    for _, slot, no in pairs:
        name = cat.item_name(no)[0] if type(no) is int else None
        rows.append({'slot': slot, 'no': no, 'name': name})
    return rows


def _equipment_detail(state: Mapping, cat: GmCatalog) -> list[dict]:
    templates = cat.tw.rows.get('equips', {})
    result = []
    for root, worn in ((EQUIP_WORN, True), (EQUIP_BAG, False)):
        container = state.get(root)
        if not isinstance(container, Mapping):
            continue
        rows = []
        for raw_id, item in iter_items(container):
            if not isinstance(item, Mapping):
                continue
            no = item.get('No')
            name = cat.item_name(no)[0] if type(no) is int else None
            subtype = None
            if type(no) is int:
                template = templates.get(no)
                if isinstance(template, Mapping):
                    subtype = template.get('subtype')
            slot = subtype if worn else item.get('index')
            refine = item.get('refine_info')
            enhance = item.get('enhance_level', 0)
            power = item.get('power', 0)
            rows.append({
                'id': raw_id if isinstance(raw_id, str) else str(raw_id),
                'no': no,
                'name': name,
                'worn': worn,
                'slot': slot,
                'enhance_level': enhance if type(enhance) is int else 0,
                'refine_count': len(refine) if isinstance(refine, Mapping) else 0,
                'diamonds': _gem_entries(item, cat),
                'power': power if type(power) is int else 0,
            })
        rows.sort(key=lambda row: (0, row['slot']) if type(row['slot']) is int else (1, 0))
        result.extend(rows)
    return result


def _skills_detail(state: Mapping, cat: GmCatalog) -> list[dict]:
    skills = state.get('skills')
    if not isinstance(skills, Mapping):
        return []
    hotbar = skills.get('slot')
    hotbar = list(hotbar) if isinstance(hotbar, (list, tuple)) else []
    hotbar_pos = {no: index for index, no in enumerate(hotbar) if type(no) is int}
    base = state.get('base')
    school = base.get('school') if isinstance(base, Mapping) else None
    panel_order = {}
    if type(school) is int:
        for (sid, slot), row in cat.tw.rows.get('skill_panel', {}).items():
            if sid != school or type(slot) is not int or not isinstance(row, Mapping):
                continue
            no = row.get('default_skill')
            if type(no) is int and no not in panel_order:
                panel_order[no] = slot
    bases = cat.tw.rows.get('avatar_skill_base', {})
    result = []
    for key, item in skills.items():
        if key == 'slot' or not isinstance(item, Mapping):
            continue
        no = key if type(key) is int else item.get('skill_id')
        row = bases.get(no) if type(no) is int else None
        name = row.get('name') if isinstance(row, Mapping) else None
        result.append({
            'no': no,
            'name': name,
            'level': item.get('_level'),
            'exp': item.get('exp'),
            'in_slot': no in hotbar_pos,
        })

    def order(entry):
        no = entry['no']
        if no in hotbar_pos:
            return (0, hotbar_pos[no], str(no))
        if no in panel_order:
            return (1, panel_order[no], str(no))
        return (2, 0, str(no))

    result.sort(key=order)
    return result


def _potential_summary(state: Mapping) -> dict:
    base = state.get('base') if isinstance(state, Mapping) else None
    if not isinstance(base, Mapping) or 'total_potential_point' not in base:
        return {'available': False}
    result = {'available': True}
    for field in POTENTIAL_FIELDS:
        result[field] = to_jsonable(base.get(field, POTENTIAL_DEFAULTS[field]))
    return result


def _social_summary(world, player) -> dict:
    wire_id = player.actor.entity.wire_id
    teams = getattr(world, 'teams', None)
    by_member = getattr(teams, 'by_member', None)
    team = by_member.get(wire_id) if isinstance(by_member, Mapping) else None
    if team is None:
        return {'in_team': False}
    slots = getattr(team, 'slots', ())
    slots = slots if isinstance(slots, (list, tuple)) else ()
    base = getattr(team, 'base', {})
    target = base.get('target') if isinstance(base, Mapping) else None
    return {
        'in_team': True,
        'is_leader': getattr(team, 'leader', None) == wire_id,
        'capacity': len(slots),
        'member_count': sum(1 for member in slots if member),
        'target': target,
    }


def _outfit_items(raw: dict, cat: GmCatalog) -> tuple[list[dict], list[dict]]:
    """Flatten @outfit views into unique real single items with TW names."""
    views = raw.get('views') if isinstance(raw, dict) else None
    if type(views) is not list:
        return [], []
    items: list[dict] = []
    by_no: dict[int, dict] = {}
    duplicates: list[dict] = []
    for entry in views:
        if not isinstance(entry, dict):
            continue
        view_no = entry.get('view')
        numbers = entry.get('items')
        if type(numbers) is not list:
            continue
        for no in numbers:
            if type(no) is not int:
                continue
            if no in by_no:
                item = by_no[no]
                if view_no not in item['views']:
                    item['views'].append(view_no)
                duplicates.append({'no': no, 'view': view_no, 'reason': 'duplicate'})
                continue
            name, source = cat.item_name(no)
            item = {'no': no, 'name': name, 'source': source, 'views': [view_no]}
            by_no[no] = item
            items.append(item)
    return items, duplicates


def _batch_id(payload):
    if 'batch_id' not in payload:
        return uuid4().hex
    value = payload['batch_id']
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ValueError('batch_id 只允许 1 至 64 个字母、数字、下划线或短横线')
    return value


def _batch_receipts(db, batch_id, entity, plan, operations):
    """Pin a local GM request before any grant. sync_results is the commit record."""
    if db.in_transaction:
        raise RuntimeError('已有未结束的数据库事务')
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS gm_batches ('
                   'batch_id TEXT PRIMARY KEY, entity BLOB NOT NULL, plan TEXT NOT NULL)')
        db.execute('INSERT INTO gm_batches VALUES (?,?,?) ON CONFLICT(batch_id) DO NOTHING',
                   (batch_id, entity, plan))
        previous = db.execute('SELECT entity,plan FROM gm_batches WHERE batch_id=?',
                              (batch_id,)).fetchone()
        if tuple(previous) != (entity, plan):
            raise ValueError('此批次已绑定其他角色或发放内容，已拒绝执行')
        committed = {}
        for key in operations:
            row = db.execute('SELECT revision,result FROM sync_results WHERE entity=? AND operation=?',
                             (entity, key)).fetchone()
            if row is not None:
                committed[key] = dict(revision=row[0], command=row[1].decode('ascii'))
    return committed


def _write_offline_mail(path, fields):
    """Explicit standalone test database only. The offline browser cannot opt in via HTTP."""
    if (not path.is_file() or path.stat().st_nlink != 1
            or any((path.parent.parent / marker).exists()
                   for marker in ('.lab-session', '.lab-switches.json'))):
        raise PermissionError('离线发信仅允许独立测试库，实验副本需由运行中的服务端处理')
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        email_store.ensure_schema(conn)
        return email_store.insert_email(conn, **fields)


class GmService:
    def __init__(self, *, app=None, console=None, mode: str = 'offline',
                 db_path: Path | None = None, catalog: GmCatalog | None = None,
                 log_dir: Path | None = None, repo_root: Path = ROOT, allow_offline_mail=False):
        self.app = app
        self.console = console
        self.mode = mode
        self.repo_root = Path(repo_root)
        self.started_at = time.time()
        self.gm_host = '127.0.0.1'
        self.gm_port = 0
        self._explicit_db = Path(db_path).resolve() if db_path is not None else None
        self._offline_mail = allow_offline_mail is True and app is None and self._explicit_db is not None
        if log_dir is None and app is not None:
            log_dir = app.config.runtime / 'logs'
        self.audit = AuditLog(log_dir)
        self._batch_lock = asyncio.Lock()
        if catalog is not None:
            self._catalog = catalog
        elif app is not None and app.world is not None and app.config.exported_world:
            self._catalog = GmCatalog(tw=app.world.tw, rpc_catalog=app.rpc_catalog)
        else:
            self._catalog = None

    @property
    def live(self) -> bool:
        return self.app is not None and self.console is not None and self.app.world is not None

    def set_gm_endpoint(self, host: str, port: int) -> None:
        self.gm_host = host
        self.gm_port = port

    async def get_catalog(self) -> GmCatalog:
        if self._catalog is None:
            self._catalog = await asyncio.to_thread(GmCatalog)
        elif self.live and self.app.config.exported_world and self._catalog.tw is not self.app.world.tw:
            self._catalog = GmCatalog(tw=self.app.world.tw, rpc_catalog=self.app.rpc_catalog)
        return self._catalog

    def _active_db(self) -> Path | None:
        if self.live:
            return self.app.config.database
        return self._explicit_db

    def _resolve_db_key(self, db_key: str | None) -> Path | None:
        if self.live:
            if not db_key or db_key == 'active':
                return self.app.config.database
            raise PermissionError('实时模式只能查看当前隔离副本')
        available = db_view.discover_databases(self.repo_root)
        if not db_key:
            if self._explicit_db is not None:
                return self._explicit_db
            return Path(available[0]['path']) if available else None
        for entry in available:
            if entry['key'] == db_key:
                return Path(entry['path'])
        if self._explicit_db is not None and db_key == 'explicit':
            return self._explicit_db
        raise PermissionError('仅允许浏览本机已登记的 runtime 数据库')

    def default_scene_id(self) -> int:
        if self.live:
            return int(self.app.world.scene['id'])
        return debug_presets.OFFLINE_HOME

    async def _require_live(self):
        if not self.live:
            raise RuntimeError(
                '当前为离线只读模式，未连接运行中的游戏服务端。'
                '请使用 scripts/serve_lab.py --gm-port 19080 或 scripts/serve_gm.py --live 启动联调模式。'
            )

    def _require_write(self):
        if self.app is None or not self.app.config.debug_writes:
            raise ValueError('纯净模式或离线浏览不允许调试写入')

    def _available_scenes(self) -> list[dict]:
        catalog = self._catalog
        if not self.live:
            scenes = []
            for sid in debug_presets.OFFLINE_SCENES:
                scenes.append({
                    'id': sid,
                    'name': catalog.scene_name(sid) if catalog else None,
                    'is_home': sid == debug_presets.OFFLINE_HOME,
                })
            return scenes
        world = self.app.world
        home = int(world.scene['id'])
        ids = [home] + sorted(n for n in world.visits.destinations() if n != home)
        return [{
            'id': sid,
            'name': catalog.scene_name(sid) if catalog else None,
            'is_home': sid == home,
        } for sid in ids]

    async def _available_databases(self) -> list[dict]:
        if self.live:
            return []  # The live UI supplies the sole "active" option.
        databases = await asyncio.to_thread(db_view.discover_databases, self.repo_root)
        if self._explicit_db is not None and not self.live:
            explicit_str = str(self._explicit_db)
            if not any(d['path'] == explicit_str for d in databases) and self._explicit_db.is_file():
                st = self._explicit_db.stat()
                databases.insert(0, {
                    'key': 'explicit',
                    'label': f'指定库 ({self._explicit_db.name})',
                    'path': explicit_str,
                    'size_bytes': st.st_size,
                    'mtime': int(st.st_mtime),
                })
        return databases

    async def overview(self) -> dict:
        cat = await self.get_catalog()
        db_path = self._active_db()
        db_info = await asyncio.to_thread(db_view.read_overview, db_path)
        databases = await self._available_databases()
        if not self.live:
            return {
                'live': False,
                'mode': self.mode,
                'gm_host': self.gm_host,
                'gm_port': self.gm_port,
                'uptime_sec': int(time.time() - self.started_at),
                'build': '63.1.1.79',
                'db': db_info,
                'databases': databases,
                'scenes': self._available_scenes(),
                'catalog_table_count': len(cat.tw.rows),
                'rpc_count': len(cat.rpc_catalog.by_name) if cat.rpc_catalog else 0,
                'recent_audit': self.audit.recent(10),
            }
        app = self.app
        world = app.world
        cfg = app.config
        members = sorted(app.avatar_members.current.modules.keys())
        return {
            'live': True,
            'mode': self.mode,
            'gm_host': self.gm_host,
            'gm_port': self.gm_port,
            'server_host': cfg.host,
            'server_port': app.port,
            'server_id': cfg.server_id,
            'runtime_mode': cfg.runtime_mode,
            'writable': cfg.debug_writes,
            'timers': app.timer_status(),
            'uptime_sec': int(time.time() - self.started_at),
            'build': '63.1.1.79',
            'flags': {
                'framework': cfg.framework,
                'share_avatars': cfg.share_avatars,
                'travel_checks': cfg.travel_checks,
                'chat_tariff': cfg.chat_tariff,
                'catalog_items': cfg.catalog_items,
                'exported_world': cfg.exported_world,
                'auto_chapter': cfg.auto_chapter,
            },
            'console_flags': {
                'test_balances': self.console.test_balances,
                'chat_controls': self.console.chat_controls,
                'test_actions': self.console.test_actions,
                'test_inventory': self.console.test_inventory,
            },
            'counts': {
                'sessions': len(app._sessions),
                'online': len(world.players),
                'npcs': len(world.npcs),
                'monsters': len(world.monsters),
            },
            'counters': dict(app.counters),
            'home_scene': {
                'id': int(world.scene['id']),
                'name': cat.scene_name(int(world.scene['id'])),
            },
            'scenes': self._available_scenes(),
            'avatar_members': {
                'generation': app.avatar_members.current.generation,
                'modules': members,
            },
            'gaps': app.gaps.summary(30),
            'db': db_info,
            'databases': databases,
            'catalog_table_count': len(cat.tw.rows),
            'rpc_count': len(cat.rpc_catalog.by_name) if cat.rpc_catalog else 0,
            'recent_audit': self.audit.recent(10),
        }

    async def players(self) -> dict:
        await self._require_live()
        cat = await self.get_catalog()
        world = self.app.world
        now = time.monotonic()
        items = []
        for guid, player in sorted(world.players.items()):
            actor = player.actor
            data = actor.properties.snapshot(View.OWNER)
            base = data.get('base', {})
            attr = data.get('attr', {})
            normal = list(item_entries(data.get(NORMAL_BAG, {})))
            task_bag = list(item_entries(data.get(BAG, {})))
            tasks_root = data.get('tasks_data', {})
            char = player.session.char
            school_id = base.get('school', char.school if char else None)
            scene_id = int(actor.body.spaceno)
            muted_set = getattr(world.chat, '_muted', set()) if world.chat else set()
            speed = actor.motion(now)[4]  # Omitted while pathfinding, distinct from a stop frame.
            items.append({
                'guid': guid,
                'char_id_hex': actor.properties.entity_id.hex(),
                'local_uid': getattr(player.session, 'local_uid', None),
                'nickname': base.get('nickname', char.nickname if char else ''),
                'school': school_id,
                'school_name': cat.school_name(school_id),
                'body_type': base.get('body_type', char.body_type if char else None),
                'level': base.get('level'),
                'exp': base.get('exp'),
                'max_xiuwei': base.get('max_xiuwei'),
                'gold': base.get('gold', 0),
                'silver': base.get('silver', 0),
                'hp': attr.get('HP'),
                'hp_max': attr.get('HP_MAX'),
                'mp': attr.get('MP'),
                'mp_max': attr.get('MP_MAX'),
                'gp': attr.get('GP'),
                'gp_max': attr.get('GP_MAX'),
                'xiuwei': attr.get('XIUWEI'),
                'hide_weapon': data.get('equip_views', {}).get('hide_weapon', False),
                'map': scene_id,
                'scene_name': cat.scene_name(scene_id),
                **_pose(actor.pose[:3], actor.pose[3]),
                'speed': None if speed is None else round(float(speed), 3),
                'pending': bool(player.pending),
                'missing_maps': sorted(player.session.missing_maps),
                'revision': actor.properties.revision,
                'visible': sorted(player.view.members),
                'riding': bool(data.get('mount', {}).get('is_riding')),
                'team_size': sum(map(bool, data.get('team', {}).get('members', ()))),
                'gem_stacks': sum(1 for _ in item_entries(data.get(diamonds.BAG, {}))),
                'equipment_count': sum(isinstance(v, dict) for v in data.get(EQUIP_BAG, {}).values()),
                'normal_stacks': len(normal),
                'task_stacks': len(task_bag),
                'tasks': [{
                    'id': tid,
                    'no': row.get('No'),
                    'state': row.get('state'),
                    'entered': bool(row.get('finish_enter_trap', False)),
                } for tid, row in instances(tasks_root)],
                'tracking': CURRENT in tasks_root,
                'muted': bool(char and char.id in muted_set),
                'chat_gm': getattr(player.session, 'lab_console', None) is self.console,
                'is_simulator': bool(getattr(player.session, 'is_simulator', False)),
            })
        return {
            'players': items,
            'home_scene': int(world.scene['id']),
            'scenes': self._available_scenes(),
            'console_flags': {
                'test_balances': self.console.test_balances,
                'chat_controls': self.console.chat_controls,
                'catalog_items': self.app.config.catalog_items,
            },
        }

    async def player_dump(self, guid: int | None) -> dict:
        await self._require_live()
        cat = await self.get_catalog()
        raw = await self.console.execute('@dump', guid=guid)
        player = self.console._player(guid)
        state = player.actor.properties.snapshot(View.OWNER)
        # Enrich item numbers with real TW names only (leave unknown names None).
        def enrich_items(entries):
            out = []
            for item_no, count, index in entries:
                name, source = cat.item_name(item_no)
                out.append({
                    'no': item_no,
                    'name': name,
                    'source': source,
                    'count': count,
                    'index': index,
                })
            return out
        result = to_jsonable(raw)
        result['normal_items_named'] = enrich_items(raw.get('normal_items', ()))
        result['diamond_items_named'] = enrich_items(raw.get('diamond_items', ()))
        result['task_items_named'] = enrich_items(raw.get('task_items', ()))
        result['attr_summary'] = _attr_summary(raw)
        result['equipment_detail'] = _equipment_detail(state, cat)
        result['skills_detail'] = _skills_detail(state, cat)
        result['potential_summary'] = _potential_summary(state)
        result['social_summary'] = _social_summary(self.app.world, player)
        if self.app.config.catalog_items:
            from hjyy.services import p12_growth_trade_gaps as growth_trade
            # These are read-only quotes. They never grant XP, reroll a book
            # or charge an opening fee by virtue of visiting the GM panel.
            tw = self.app.world.tw
            engine = self.app.world.festivals
            result['festival_tokens'] = engine.catalog.token_inventory(
                item_entries(state.get(NORMAL_BAG, {})), engine.now())
            result['experience'] = growth_trade.experience_view(tw, state['base'], int(time.time()))
            result['plan_costs'] = {
                'diamond': {i: growth_trade.plan_cost(tw, 'diamond', i) for i in range(
                    1, tw.get('diamond_fangan', 1)['diamonds_config_num'] + 1)},
                'refine': {i: growth_trade.plan_cost(tw, 'refine', i)
                           for i in tw.rows['equip_refine_plan_cost']}}
            result['book_refine'] = {
                book['No']: growth_trade.book_refine_spec(tw, book['No'])
                for book in state.get('secret_book', {}).values()
                if isinstance(book, Mapping) and book.get('No') in tw.rows['secret_book']}
        if 'tasks' in raw:
            result['tasks_named'] = [{
                'no': no,
                'state': st,
                'name': (cat.tw.rows.get('tasks', {}).get(no) or {}).get('task_name'),
            } for no, st in raw['tasks']]
            if self.app.config.catalog_items:
                for task in result['tasks_named']:
                    task['presentation'] = to_jsonable(growth_trade.task_presentation(tw, task['no']))
                    task['chain'] = growth_trade.main_chain(tw, state['base']['school'], task['no'])
        return result

    async def scene_state(self, scene_id: int | None = None) -> dict:
        cat = await self.get_catalog()
        sid = scene_id if scene_id is not None else self.default_scene_id()
        scenes = self._available_scenes()
        if not self.live:
            return {
                'live': False,
                'scene_id': sid,
                'scene_name': cat.scene_name(sid),
                'home_scene': self.default_scene_id(),
                'scenes': scenes,
                'npcs': [],
                'monsters': [],
                'markers': [],
            }
        world = self.app.world
        npcs = [{
            'placement': placement,
            'guid': actor.guid,
            'template': actor.template,
            'name': cat.npc_name(actor.template),
            'title': cat.npc_title(actor.template),
            **_pose(actor.pose[:3], actor.pose[3]),
        } for placement, actor in sorted(world.npcs.items()) if sid == self.default_scene_id()]
        monsters = [{
            'scene': sc,
            'serial': serial,
            'guid': actor.guid,
            'template': actor.template,
            'name': cat.monster_name(actor.template),
            **_pose(actor.pose[:3], actor.pose[3]),
        } for (sc, serial), actor in sorted(
            world.monsters.items(), key=lambda item: (item[1].placement or 0, item[1].guid)) if sc == sid]
        markers = [{
            'id': k,
            'name': row['name'],
            **_pose(row.get('position'), row.get('yaw')),
        } for k, row in sorted(world.tables.rows.get('markers', {}).items())
            if row.get('scene') == sid]
        return {
            'live': True,
            'scene_id': sid,
            'scene_name': cat.scene_name(sid),
            'home_scene': int(world.scene['id']),
            'scenes': scenes,
            'npcs': npcs,
            'monsters': monsters,
            'markers': markers[:200],
            'markers_total': len(markers),
        }

    async def scene_npcs(self, scene_id: int, q: str = '', *, offset: int = 0, limit: int = 40,
                         only_spawnable: bool = False) -> dict:
        cat = await self.get_catalog()
        spawned = set(self.app.world.npcs.keys()) if self.live and scene_id == self.app.world.scene['id'] else set()
        return await asyncio.to_thread(
            cat.scene_npc_points, scene_id, q, offset=offset, limit=limit,
            only_spawnable=only_spawnable, spawned=spawned,
        )

    async def scene_monsters(self, scene_id: int, q: str = '', *, offset: int = 0, limit: int = 40) -> dict:
        cat = await self.get_catalog()
        spawned = set(self.app.world.monsters.keys()) if self.live else set()
        return await asyncio.to_thread(
            cat.scene_monster_points, scene_id, q, offset=offset, limit=limit, spawned=spawned,
        )

    async def db_overview(self, db_key: str | None = None) -> dict:
        cat = await self.get_catalog()
        path = self._resolve_db_key(db_key)
        databases = await self._available_databases()
        selected = db_key
        if not selected:
            if self.live:
                selected = 'active'
            elif path is not None:
                matched = next((d['key'] for d in databases if d['path'] == str(path)), None)
                selected = matched or ('explicit' if self._explicit_db is not None else None)
        overview = await asyncio.to_thread(db_view.read_overview, path)
        accounts = await asyncio.to_thread(db_view.read_accounts, path)
        avatars = await asyncio.to_thread(db_view.read_avatars, path, cat)
        return {
            'selected_key': selected,
            'databases': databases,
            'overview': overview,
            'accounts': accounts,
            'avatars': avatars,
        }

    async def db_avatar_detail(self, pid_hex: str, db_key: str | None = None) -> dict | None:
        cat = await self.get_catalog()
        path = self._resolve_db_key(db_key)
        return await asyncio.to_thread(db_view.read_avatar_detail, path, pid_hex, cat)

    async def catalog_categories(self) -> dict:
        cat = await self.get_catalog()
        return {'build': '63.1.1.79', 'categories': cat.categories()}

    async def catalog_search(self, category: str, q: str = '', *, offset: int = 0, limit: int = 30) -> dict:
        cat = await self.get_catalog()
        return await asyncio.to_thread(cat.search, category, q, offset=offset, limit=limit)

    async def catalog_detail(self, category: str, key: str) -> dict:
        cat = await self.get_catalog()
        if not key:
            raise ValueError('缺少主键')
        return await asyncio.to_thread(cat.detail, category, key)

    async def festivals(self, *, matrix=False, shop=None):
        """The offline panel may inspect the archive but cannot start an instance."""
        engine = self.app.world.festivals if self.live else None
        if engine is not None:
            if shop is not None:
                return engine.catalog.shop_items(shop)
            return dict(engine.status(matrix=matrix), writable=self.app.config.debug_writes)
        from hjyy.services.p12_festival_catalog import Catalog
        tw = (await self.get_catalog()).tw
        if shop is not None:
            return await asyncio.to_thread(lambda: Catalog(tw).shop_items(shop))
        report = await asyncio.to_thread(lambda: Catalog(tw).matrix(details=matrix))
        return dict(now=int(time.time()), instances={}, writable=False, matrix=report)

    async def festival_action(self, payload):
        await self._require_live()
        self._require_write()
        engine = self.app.world.festivals
        if engine is None:
            raise RuntimeError('请使用台服实表启动本机开发服')
        action = _safe_str(payload, 'action', max_len=16)
        instance = _safe_str(payload, 'instance')
        return await self._exec_audited(
            action='festival.' + action, line=None, guid=None,
            summary=f'节日实例 {instance}', execute=lambda: engine.administer(payload))

    def _record_result(self, response, **fields):
        # The business outcome is final. An unavailable sink must never trigger
        # another attempt to audit the same command as a business failure.
        try:
            audit = self.audit.record(ok=response['ok'], error=response.get('error'), **fields)
        except Exception:
            response.update(audit=None, audit_warning=AUDIT_WARNING)
        else:
            response['audit'] = audit
            if audit.get('audit_warning'):
                response['audit_warning'] = audit['audit_warning']
        return response

    def selection_error(self, guid, char_id_hex=None):
        """A wire GUID lasts one login. A matching persistent ID is a hint, never a redirect."""
        if guid is None:
            if char_id_hex is not None:
                raise ValueError('请同时指定在线角色 GUID')
            return None
        players = self.app.world.players
        player = players.get(guid)
        if player and (char_id_hex is None or player.actor.properties.entity_id.hex() == char_id_hex):
            return None
        current = next((key for key, p in players.items()
                        if p.actor.properties.entity_id.hex() == char_id_hex), None)
        if current is not None:
            reason = f'角色已重新登录，当前 GUID 为 {current}'
        elif player:
            reason = '当前 GUID 已不属于所选角色'
        else:
            reason = '所选角色已离线或登录已失效'
        message = reason + '，请刷新在线列表并重新确认角色。'
        if char_id_hex is None:
            message += ' Select one online character with @as <guid> <command>'
        return dict(ok=False, committed=False, guid=guid, current_guid=current,
                    code='player_session_expired' if current or player else 'player_offline',
                    type='PlayerSelectionError', error=message)

    def _check_selection(self, action, guid, char_id_hex, *, source='web', batch_id=None):
        error = self.selection_error(guid, char_id_hex)
        if error:
            return self._record_result(error, action=action, target_guid=guid, source=source,
                                       summary='在线角色选择已失效', elapsed_ms=0, batch_id=batch_id)

    async def _exec_audited(self, *, action: str, line: str | None, guid: int | None, summary: str,
                            source: str = 'web', execute=None, operation=None, batch_id=None,
                            char_id_hex=None) -> dict:
        stale = self._check_selection(action, guid, char_id_hex, source=source, batch_id=batch_id)
        if stale:
            return stale
        t0 = time.monotonic()
        context = CommandContext()
        try:
            raw = await execute() if execute else await self.console.execute(
                line, guid=guid, operation=operation, context=context)
        except Exception as exc:
            msg = str(exc) or type(exc).__name__
            if not isinstance(exc, (MoveError, TableError, ValueError)):
                msg = f'{type(exc).__name__}: {msg}'
            response = dict(ok=False, committed=False, error=msg, type=type(exc).__name__)
            rev = None
        else:
            rev = raw.get('revision') if isinstance(raw, dict) else None
            response = dict(ok=True, committed=not context.read_only, result=to_jsonable(raw))
        if source == 'console' and context.name:
            action = f'cmd:{context.name}'
        response['guid'] = context.target_guid
        return self._record_result(response, action=action, target_guid=context.target_guid,
                                   char_id_hex=context.char_id_hex, summary=summary,
                                   elapsed_ms=(time.monotonic() - t0) * 1000, revision=rev,
                                   source=source, batch_id=batch_id)

    async def _run_batch(self, action, batch_id, guid, plan, *, suit_id=None, inspect=None,
                         char_id_hex=None):
        """Retry only absent receipts, including after a lost HTTP response or restart."""
        self._require_write()
        stale = self._check_selection(action, guid, char_id_hex, batch_id=batch_id)
        if stale:
            return dict(stale, batch_id=batch_id, steps=[], failed=[stale], audits=[stale['audit']])
        player = self.console._player(guid)
        guid = player.actor.guid
        entity = player.actor.properties.entity_id
        signature = '\n'.join([action, str(suit_id), *(line for line, _ in plan)])
        keys = [f'gm:{batch_id}:{i}' for i in range(len(plan))]
        steps = []
        async with self._batch_lock:
            done = await self.app.db.chat(_batch_receipts, batch_id, entity, signature, keys)
            for key, (line, summary) in zip(keys, plan):
                if key in done:
                    step = dict(ok=True, committed=True, replayed=True, guid=guid,
                                result=done[key], audit=None)
                else:
                    step = await self._exec_audited(action=action, line=line, guid=guid,
                                                    char_id_hex=entity.hex(),
                                                    summary=summary, operation=key, batch_id=batch_id)
                steps.append(dict(step, summary=summary, operation=key))
                if step.get('code') in ('player_session_expired', 'player_offline'):
                    break
        failures = [step for step in steps if not step['ok']]
        attempts = ([inspect] if inspect else []) + steps
        audits = [step['audit'] for step in attempts if step.get('audit')]
        result = dict(ok=not failures, committed=any(step['committed'] for step in steps),
                      batch_id=batch_id, guid=guid, steps=steps, failed=failures,
                      audits=audits, audit=audits[-1] if audits else None)
        if failures:
            result.update(error='；'.join(dict.fromkeys(step['error'] for step in failures)),
                          type=failures[0]['type'])
            if 'code' in failures[-1]:
                result.update(code=failures[-1]['code'], current_guid=failures[-1]['current_guid'])
        if any(step.get('audit_warning') for step in attempts):
            result['audit_warning'] = AUDIT_WARNING
        return result

    async def run_command(self, line: str, *, guid: int | str | None = None, char_id_hex=None) -> dict:
        await self._require_live()
        if guid is not None and guid != '':
            guid = _int_arg({'guid': guid}, 'guid', minimum=1)
        else:
            guid = None
        if type(line) is not str:
            raise ValueError('命令必须是字符串')
        text = line.strip()
        if not text.startswith('@') or len(text) > 240:
            raise ValueError('请输入以 @ 开头的受控命令（不超过 240 字符）')
        head = text.split()[0][1:]
        if head == 'quit':
            raise ValueError('网页后台不允许退出服务端进程，请在终端按 Ctrl+C 或输入 @quit')
        if head == 'as' and guid is None and len(text.split()) > 2:
            guid = _int_arg({'guid': text.split()[1]}, 'guid', minimum=1)
        return await self._exec_audited(
            action=f'cmd:{head}', line=text, guid=guid, summary=text[:120], source='console',
            char_id_hex=char_id_hex,
        )

    async def run_action(self, payload: dict) -> dict:
        await self._require_live()
        action = payload.get('action')
        if type(action) is not str or not action:
            raise ValueError('缺少 action 字段')
        if action not in ('chapter_status', 'outfit_inspect'):
            self._require_write()
        guid_raw = payload.get('guid')
        guid = None
        if guid_raw is not None and guid_raw != '':
            guid = _int_arg({'guid': guid_raw}, 'guid', minimum=1)
        if payload.get('char_id_hex') is not None and action not in ('preset_growth_lab', 'outfit_grant_suit'):
            stale = self._check_selection(action, guid, payload['char_id_hex'])
            if stale:
                return stale

        if action == 'lv':
            level = _int_arg(payload, 'level', minimum=1, maximum=255)
            return await self._exec_audited(action='lv', line=f'@lv {level}', guid=guid,
                                            summary=f'设置等级 → {level}')
        if action == 'exp':
            amount = _int_arg(payload, 'amount', minimum=1)
            return await self._exec_audited(action='exp', line=f'@exp {amount}', guid=guid,
                                            summary=f'发放经验 +{amount}')
        if action == 'hp':
            hp = _int_arg(payload, 'hp', minimum=1)
            return await self._exec_audited(action='hp', line=f'@hp {hp}', guid=guid,
                                            summary=f'设置生命值 → {hp}')
        if action == 'weapon':
            hidden = _int_arg(payload, 'hidden', minimum=0, maximum=1)
            return await self._exec_audited(action='weapon', line=f'@weapon {hidden}', guid=guid,
                                            summary=f'武器显隐 → {"隐藏" if hidden else "显示"}')
        if action == 'fixture':
            currency = _safe_str(payload, 'currency', max_len=16)
            if currency not in ('gold', 'silver'):
                raise ValueError('currency 仅支持 gold 或 silver')
            amount = _int_arg(payload, 'amount', minimum=0, maximum=100000)
            return await self._exec_audited(action='fixture', line=f'@fixture {currency} {amount}',
                                            guid=guid, summary=f'调试余额覆写 {currency} → {amount}')
        if action == 'preset_growth_lab':
            if not self.console.test_balances:
                raise ValueError('preset_growth_lab 需要开启 test_balances 调试余额覆写')
            if not self.app.config.catalog_items:
                raise ValueError('preset_growth_lab 需要开启 catalog_items 模式')
            return await self._run_batch(action, _batch_id(payload), guid, debug_presets.GROWTH_LAB,
                                         char_id_hex=payload.get('char_id_hex'))
        if action == 'grant_money_cap':
            currency = _safe_str(payload, 'currency', max_len=16)
            if currency not in ('gold', 'silver'):
                raise ValueError('currency 仅支持 gold 或 silver')
            amount = _int_arg(payload, 'amount', minimum=0, maximum=100000)
            if not self.console.test_balances:
                raise ValueError('grant_money_cap 需要开启 test_balances 调试余额覆写')
            return await self._exec_audited(
                action='grant_money_cap', line=f'@fixture {currency} {amount}',
                guid=guid, summary=f'安全调整测试货币 {currency} → {amount}')
        if action == 'add':
            item_no = _int_arg(payload, 'item_no', minimum=1)
            qty = _int_arg(payload, 'qty', minimum=1, maximum=99999)
            return await self._exec_audited(action='add', line=f'@add {item_no} {qty}', guid=guid,
                                            summary=f'发放物品 {item_no} × {qty}')
        if action == 'equip':
            equip_no = _int_arg(payload, 'equip_no', minimum=1)
            return await self._exec_audited(action='equip', line=f'@equip {equip_no}', guid=guid,
                                            summary=f'发放装备 {equip_no}')
        if action == 'tp':
            target = _safe_str(payload, 'target', max_len=48)
            return await self._exec_audited(action='tp', line=f'@tp {target}', guid=guid,
                                            summary=f'同图传送 → {target}')
        if action == 'map':
            dest = str(payload.get('dest', '')).strip()
            if dest != 'home' and not dest.isdecimal():
                raise ValueError('dest 必须为 home 或正整数场景编号')
            return await self._exec_audited(action='map', line=f'@map {dest}', guid=guid,
                                            summary=f'跨图传送 → {dest}')
        if action == 'mute':
            enabled = _int_arg(payload, 'enabled', minimum=0, maximum=1)
            return await self._exec_audited(action='mute', line=f'@mute {enabled}', guid=guid,
                                            summary=f'聊天禁言 → {"开启" if enabled else "解除"}')
        if action == 'gm':
            enabled = _int_arg(payload, 'enabled', minimum=0, maximum=1)
            return await self._exec_audited(action='gm', line=f'@gm {enabled}', guid=guid,
                                            summary=f'游戏内聊天指令权限 → {"授予" if enabled else "收回"}')
        if action == 'block':
            target_guid = _int_arg(payload, 'target_guid', minimum=1)
            enabled = _int_arg(payload, 'enabled', minimum=0, maximum=1)
            return await self._exec_audited(action='block', line=f'@block {target_guid} {enabled}',
                                            guid=guid, summary=f'屏蔽目标 {target_guid} → {enabled}')
        if action in ('offer', 'accept', 'track'):
            button = _safe_str(payload, 'button', max_len=16)
            if button not in ('dress', 'bag'):
                raise ValueError('序章入口仅支持 dress 或 bag')
            return await self._exec_audited(action=action, line=f'@{action} {button}', guid=guid,
                                            summary=f'序章任务 {action} ({button})')
        if action == 'spawn':
            placement = _int_arg(payload, 'placement', minimum=1)
            front = bool(payload.get('front', False))
            line = f'@spawn {placement} front' if front else f'@spawn {placement}'
            return await self._exec_audited(action='spawn', line=line, guid=guid,
                                            summary=f'生成 NPC 点位 {placement}' + (' (前方)' if front else ''))
        if action == 'despawn':
            placement = _int_arg(payload, 'placement', minimum=1)
            return await self._exec_audited(action='despawn', line=f'@despawn {placement}', guid=None,
                                            summary=f'移除 NPC 点位 {placement}')
        if action == 'monster':
            scene = _int_arg(payload, 'scene', minimum=1)
            serial = _int_arg(payload, 'serial', minimum=1)
            return await self._exec_audited(action='monster', line=f'@monster {scene} {serial}', guid=None,
                                            summary=f'生成怪物 {scene}:{serial}')
        if action == 'unmonster':
            scene = _int_arg(payload, 'scene', minimum=1)
            serial = _int_arg(payload, 'serial', minimum=1)
            return await self._exec_audited(action='unmonster', line=f'@unmonster {scene} {serial}', guid=None,
                                            summary=f'移除怪物 {scene}:{serial}')
        if action == 'reload':
            target = _safe_str(payload, 'target', max_len=64)
            return await self._exec_audited(action='reload', line=f'@reload {target}', guid=None,
                                            summary=f'热重载模块 → {target}')
        if action in ('chapter_status', 'chapter_replay', debug_presets.CHAPTER_ACTION):
            if action == 'chapter_status':
                line, summary = '@chapter', '查看章节与任务状态'
            elif action == 'chapter_replay':
                line, summary = '@chapter replay', '回放当前任务通知 (@chapter replay)'
            else:
                task = debug_presets.CHAPTER_OFFER
                line, summary = f'@chapter offer {task}', f'提供支线任务 {task}'
            return await self._exec_audited(action=action, line=line, guid=guid, summary=summary)
        if action == 'outfit_inspect':
            suit_id = _int_arg(payload, 'suit_id', minimum=1)
            res = await self._exec_audited(
                action='outfit_inspect', line=f'@outfit {suit_id}', guid=guid,
                summary=f'查看套装 {suit_id} 适配单件')
            if res.get('ok') and isinstance(res.get('result'), dict):
                cat = await self.get_catalog()
                items, _ = _outfit_items(res['result'], cat)
                res['result']['items'] = items
            return res
        if action == 'outfit_grant_suit':
            suit_id = _int_arg(payload, 'suit_id', minimum=1)
            batch_id = _batch_id(payload)
            cat = await self.get_catalog()
            inspect = await self._exec_audited(
                action=action, line=f'@outfit {suit_id}', guid=guid, batch_id=batch_id,
                char_id_hex=payload.get('char_id_hex'),
                summary=f'套装 {suit_id} · 查询适配单件')
            guid = inspect['guid']
            items, duplicates = _outfit_items(inspect.get('result'), cat)
            if not items:
                failure = inspect
                if inspect['ok']:
                    failure = self._record_result(
                        dict(ok=False, committed=False, guid=guid, type='ValueError',
                             error='该套装没有适配当前角色的可发单件'),
                        action=action, target_guid=guid, batch_id=batch_id,
                        summary=f'套装 {suit_id} 无可发单件', elapsed_ms=0.0)
                audits = [inspect['audit']] if failure is inspect else [inspect['audit'], failure['audit']]
                return dict(failure, suit_id=suit_id, batch_id=batch_id, granted=[], skipped=[],
                            steps=[], failed=[dict(failure)], audits=audits)
            plan = [(f'@add {item["no"]} 1',
                     f'套装 {suit_id} 发放单件 {item["no"]} ({item.get("name") or "未命名"}) × 1')
                    for item in items]
            result = await self._run_batch(action, batch_id, guid, plan,
                                           suit_id=suit_id, inspect=inspect)
            result.update(suit_id=suit_id, granted=[], skipped=duplicates)
            for item, step in zip(items, result['steps']):
                step.update(item)
                if step['ok']:
                    result['granted'].append(step)
            return result
        if action in ('reservation', 'unreservation'):
            scene = _int_arg(payload, 'scene', minimum=1)
            serial = _int_arg(payload, 'serial', minimum=1)
            verb = '预留怪物' if action == 'reservation' else '取消预留怪物'
            return await self._exec_audited(action=action, line=f'@{action} {scene} {serial}',
                                            guid=None, summary=f'{verb} {scene}:{serial}')
        if action in ('stack_split', 'stack_move', 'stack_merge'):
            source = _int_arg(payload, 'source', minimum=1)
            target = _int_arg(payload, 'target', minimum=1)
            if action == 'stack_split':
                split = _int_arg(payload, 'split', minimum=1)
                line = f'@split {source} {split} {target}'
                summary = f'拆分背包格 {source} → {target}（数量 {split}）'
            elif action == 'stack_move':
                line = f'@move {source} {target}'
                summary = f'移动/交换背包格 {source} → {target}'
            else:
                line = f'@merge {source} {target}'
                summary = f'合并背包格 {source} → {target}'
            return await self._exec_audited(action=action, line=line, guid=guid, summary=summary)
        raise ValueError(f'不支持的操作: {action}')

    # ---- Wave 2B mail helpers (offline / online delivery, read-only listing) ----

    def _has_live_db(self) -> bool:
        return (self.app is not None and getattr(self.app, 'db', None) is not None
                and getattr(self.app.db, 'db', None) is not None)

    def _mail_offline_path(self, db_key: str | None = None) -> Path:
        path = self._resolve_db_key(db_key)
        if path is None:
            path = self._active_db()
        if path is None:
            raise ValueError('未指定邮件数据库路径')
        return Path(path)

    async def send_mail(self, character_id, title, content, reward=None, *,
                        etype: int = 3, sender: str = '系统管理员', sender_npc: int = 8007,
                        template_no: int = 0, expire_days: int = 30,
                        idempotency_key: str | None = None, source: str = 'gm',
                        db_key: str | None = None) -> dict:
        """Send a system/mailbox message to an online or offline character.

        Requires live debug permission, or allow_offline_mail=True and an
        explicit standalone test DB. Browsing a database grants no writes.
        """
        t0 = time.monotonic()
        summary = f'发信给 {str(character_id)[:24]}: {str(title)[:24]}'
        try:
            if self._has_live_db() and (db_key is None or db_key == 'active'):
                self._require_write()
                detail = await mail_service.send_mail_detail(
                    self.app, character_id, etype=etype, title=title, content=content,
                    sender=sender, sender_npc=sender_npc, template_no=template_no,
                    reward=reward, expire_days=expire_days, source=source,
                    idempotency_key=idempotency_key)
                eid, created = detail['eid'], detail['created']
            else:
                if not self._offline_mail or db_key not in (None, 'explicit'):
                    raise PermissionError('离线浏览没有发信权限')
                cat = await self.get_catalog()
                tw = cat.tw
                fields = mail_service.prepare_record(
                    tw, character_id, etype=etype, title=title, content=content,
                    sender=sender, sender_npc=sender_npc, template_no=template_no,
                    reward=reward, expire_days=expire_days, source=source,
                    idempotency_key=idempotency_key)
                row, created = await asyncio.to_thread(_write_offline_mail, self._explicit_db, fields)
                eid = row['eid']
        except Exception as exc:
            self._record_result(dict(ok=False, error=f'{type(exc).__name__}: {exc}'),
                                action='send_mail', target_guid=None, summary=summary,
                                elapsed_ms=(time.monotonic() - t0) * 1000, source='gm')
            raise
        return self._record_result(dict(ok=True, committed=True, eid=eid, created=bool(created)),
                                   action='send_mail', target_guid=None, summary=summary,
                                   elapsed_ms=(time.monotonic() - t0) * 1000, source='gm')

    async def list_emails(self, character_id, *, etype: int | None = None,
                          include_deleted: bool = False, limit: int = 50,
                          offset: int = 0, db_key: str | None = None) -> list[dict]:
        """Read-only listing of a character's stored mails (newest first)."""
        char_hex = mail_service.owner_key(character_id)
        limit = max(1, min(int(limit), 300))
        offset = max(0, int(offset))
        now = int(time.time())
        if etype is not None and type(etype) is not int:
            raise ValueError('etype 必须是整数')

        def decorate(rows):
            out = []
            for row in rows:
                item = dict(row)
                item['is_read'] = bool(item['is_read'])
                item['is_claimed'] = bool(item['is_claimed'])
                item['deleted'] = bool(item['deleted'])
                item['reward'] = email_store.reward_of(row)
                out.append(item)
            return out

        if self._has_live_db() and (db_key is None or db_key == 'active'):
            rows = await self.app.db.chat(
                lambda conn: email_store.admin_list(
                    conn, char_hex, etype=etype, include_deleted=include_deleted,
                    now=now, limit=limit, offset=offset))
            return decorate(rows)

        path = self._mail_offline_path(db_key)
        if not path.is_file():
            return []

        def read_rows():
            uri = path.resolve().as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
                conn.row_factory = sqlite3.Row
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                if 'character_emails' not in tables:
                    return []
                return email_store.admin_list(
                    conn, char_hex, etype=etype, include_deleted=include_deleted,
                    now=now, limit=limit, offset=offset)

        return decorate(await asyncio.to_thread(read_rows))
