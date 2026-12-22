"""Lazy read-only search index over verified TW 63.1.1.79 tables and RPC catalog."""
from collections.abc import Mapping
from dataclasses import asdict, dataclass
import math
import re
from typing import Any

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.services.gameplay_catalog import GameplayCatalog
from hjyy.services.opening import Opening
from hjyy.services.outfits import OutfitError, Outfits
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import TableError
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT


CATEGORIES = (
    ('stuff_items', '普通物品', '物品与材料'),
    ('task_stuffs', '任务物品', '物品与材料'),
    ('ride_data', '坐骑', '衣柜与外观'),
    ('team_task', '组队目标', '世界与任务'),
    ('equips', '装备', '物品与材料'),
    ('equip_views', '外观单件', '衣柜与外观'),
    ('equip_view_suits', '外观套装', '衣柜与外观'),
    ('scene_info', '场景地图', '世界与任务'),
    ('npcs', 'NPC 模板', '世界与任务'),
    ('monsters', '怪物模板', '世界与任务'),
    ('tasks', '任务', '世界与任务'),
    ('skill', '技能明细', '战斗与数值'),
    ('skill_panel', '门派技能栏', '战斗与数值'),
    ('buffs', 'Buff 状态', '战斗与数值'),
    ('npcshop_items', '商店商品', '经济与门派'),
    ('wealth_token_definition', '货币定义', '经济与门派'),
    ('school_show', '门派与体型', '经济与门派'),
    ('rpc', 'RPC 目录', '协议与诊断'),
)
CATEGORY_IDS = frozenset(c[0] for c in CATEGORIES)


def to_jsonable(value: Any, *, depth: int = 0) -> Any:
    """Convert read-only MappingProxyType/tuple/bytes/float values cleanly to JSON."""
    if depth > 6:
        return f'<{type(value).__name__}>'
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (bytes, bytearray)):
        if len(value) <= 64:
            return {'$bytes_hex': value.hex(), 'len': len(value)}
        return {'$bytes_len': len(value), 'preview': value[:24].hex() + '...'}
    if isinstance(value, (list, tuple)):
        items = [to_jsonable(v, depth=depth + 1) for v in value[:120]]
        if len(value) > 120:
            items.append(f'...+{len(value) - 120}')
        return items
    if isinstance(value, Mapping):
        out = {}
        pairs = list(value.items())
        for k, v in pairs[:160]:
            out[str(k)] = to_jsonable(v, depth=depth + 1)
        if len(pairs) > 160:
            out['...'] = f'+{len(pairs) - 160} keys'
        return out
    return str(value)


_RICHTEXT_TAG = re.compile(r'#[0-9a-fA-F]{6}|#[A-Za-z]|#r|#n')


def _str(value: Any) -> str:
    return value.strip() if type(value) is str else ''


def _clean_preview(value: Any) -> str:
    """Strip inline TW color tags for list previews only; raw JSON stays untouched."""
    text = _str(value)
    if '#' in text:
        text = _RICHTEXT_TAG.sub('', text)
    return ' '.join(text.split())


def _join_names(value: Any) -> str:
    if type(value) is str:
        return value.strip()
    if type(value) is tuple:
        return ' / '.join(s.strip() for s in value if type(s) is str and s.strip())
    return ''


def _key_text(key: Any) -> str:
    if type(key) is tuple:
        return ','.join(str(x) for x in key)
    return str(key)


@dataclass(frozen=True, slots=True)
class SearchRow:
    key: Any
    key_text: str
    name: str
    subtitle: str
    meta: str
    haystack: str


class GmCatalog:
    def __init__(self, tw: TwData | None = None, rpc_catalog: RpcCatalog | None = None, *,
                 load_rpc: bool = True):
        self.tw = tw if tw is not None else TwData.load()
        self.scenes = SceneCatalog(self.tw)
        self.gameplay = GameplayCatalog(self.tw)
        self.outfits = Outfits(self.tw)
        self.opening = Opening(self.tw)
        if rpc_catalog is None and load_rpc and (EXPORT / 'rpc_catalog_full.json').is_file():
            try:
                rpc_catalog = RpcCatalog.load(EXPORT)
            except Exception:
                rpc_catalog = None
        self.rpc_catalog = rpc_catalog
        self._index: dict[str, tuple[SearchRow, ...]] = {}

    def school_name(self, school_id: int | None) -> str | None:
        if type(school_id) is not int:
            return None
        row = self.tw.rows.get('school_show', {}).get(school_id)
        return _str(row.get('name')) if isinstance(row, Mapping) else None

    def scene_name(self, scene_id: int | None) -> str | None:
        if type(scene_id) is not int:
            return None
        row = self.tw.rows.get('scene_info', {}).get(scene_id)
        if not isinstance(row, Mapping):
            return None
        return _str(row.get('name')) or _str(row.get('fb_display_name')) or None

    def npc_name(self, npc_id: int | None) -> str | None:
        if type(npc_id) is not int:
            return None
        row = self.tw.rows.get('npcs', {}).get(npc_id)
        return _str(row.get('npc_name')) if isinstance(row, Mapping) else None

    def npc_title(self, npc_id: int | None) -> str | None:
        if type(npc_id) is not int:
            return None
        row = self.tw.rows.get('npcs', {}).get(npc_id)
        return _str(row.get('npc_title')) if isinstance(row, Mapping) else None

    def monster_name(self, monster_no: int | None) -> str | None:
        if type(monster_no) is not int:
            return None
        row = self.tw.rows.get('monsters_show', {}).get(monster_no)
        return _str(row.get('name')) if isinstance(row, Mapping) else None

    def item_name(self, item_no: int | None) -> tuple[str | None, str | None]:
        """Return (real TW name, source table) checking stuff_items, task_stuffs, equips."""
        if type(item_no) is not int:
            return None, None
        for table in ('stuff_items', 'task_stuffs', 'equips'):
            row = self.tw.rows.get(table, {}).get(item_no)
            if isinstance(row, Mapping):
                name = _str(row.get('name')) or None
                return name, table
        return None, None

    def mount_unlocks(self, mount_no: int | None) -> dict:
        """Reverse lookup real TW mount_stuffs.stuff_nos rows for one ride_data mount_no."""
        stuff_nos: list[int] = []
        if type(mount_no) is int:
            for row in self.tw.rows.get('mount_stuffs', {}).values():
                if not isinstance(row, Mapping) or row.get('mount_no') != mount_no:
                    continue
                values = row.get('stuff_nos')
                if type(values) is not tuple:
                    continue
                for no in values:
                    if type(no) is int and no > 0 and no not in stuff_nos:
                        stuff_nos.append(no)
        items = []
        for no in stuff_nos:
            name, source = self.item_name(no)
            items.append({'no': no, 'name': name, 'source': source})
        return {
            'mount_no': mount_no if type(mount_no) is int else None,
            'table': 'mount_stuffs',
            'found': bool(stuff_nos),
            'stuff_nos': stuff_nos,
            'items': items,
        }

    def token_name(self, token_id: int | None) -> str | None:
        if type(token_id) is not int:
            return None
        row = self.tw.rows.get('wealth_token_definition', {}).get(token_id)
        return _str(row.get('token_name')) if isinstance(row, Mapping) else None

    def equip_slot_name(self, subtype: int | None) -> str | None:
        if type(subtype) is not int:
            return None
        row = self.tw.rows.get('equip_type_name', {}).get(subtype)
        if not isinstance(row, Mapping):
            return None
        for field in ('equip_subtype_name', 'name', 'type_name'):
            val = _str(row.get(field))
            if val:
                return val
        return None

    def _category_count(self, cat: str) -> int:
        if cat == 'rpc':
            return len(self.rpc_catalog.by_name) if self.rpc_catalog else 0
        return len(self.tw.rows.get(cat, {}))

    def categories(self) -> list[dict]:
        return [{
            'id': cid,
            'label': label,
            'group': group,
            'count': self._category_count(cid),
        } for cid, label, group in CATEGORIES]

    def _build_index(self, cat: str) -> tuple[SearchRow, ...]:
        if cat in self._index:
            return self._index[cat]
        rows: list[SearchRow] = []
        if cat == 'rpc':
            if self.rpc_catalog:
                for m in sorted(self.rpc_catalog.by_name.values(), key=lambda x: x.name):
                    dirs = '/'.join(m.directions)
                    meta = f'idx={m.index} {dirs}'
                    sub = f'C2S 调用点 {m.c2s_call_count} · S2C 声明 {len(m.s2c_decls)}'
                    hay = f'{m.name} {m.index} {dirs}'.lower()
                    rows.append(SearchRow(m.name, m.name, m.name, sub, meta, hay))
        else:
            table = self.tw.rows.get(cat, {})
            for key, raw in table.items():
                if not isinstance(raw, Mapping):
                    continue
                ktext = _key_text(key)
                name = ''
                sub = ''
                meta = ''
                if cat == 'stuff_items':
                    name = _str(raw.get('name'))
                    sub = _clean_preview(raw.get('describe_str_short')) or _clean_preview(raw.get('describe_str'))
                    meta = f"堆叠 {raw.get('wraplimit', 1)} · 类 {raw.get('type', '-')}/{raw.get('subtype', '-')}"
                elif cat == 'task_stuffs':
                    name = _str(raw.get('name'))
                    sub = _clean_preview(raw.get('describe_str'))
                    meta = f"堆叠 {raw.get('wraplimit', '-')}"
                elif cat == 'ride_data':
                    name = _str(raw.get('name'))
                    meta = f"激活物品 {raw.get('stuff_no') or '未指定'}"
                elif cat == 'team_task':
                    name = _str(raw.get('task_name'))
                    sub = _clean_preview(raw.get('desc'))
                    meta = str(raw.get('level_range', ''))
                elif cat == 'equips':
                    name = _str(raw.get('name'))
                    slot = raw.get('subtype')
                    slot_label = self.equip_slot_name(slot) or f'部位 {slot}'
                    meta = f"{slot_label} · 等级 {raw.get('level_require', '-')}"
                    sub = _clean_preview(raw.get('describe_str'))
                elif cat == 'equip_views':
                    name = _str(raw.get('view_name'))
                    suit = _join_names(raw.get('view_suit_name'))
                    sub = _clean_preview(raw.get('view_describe')) or (f'套装：{suit}' if suit else '')
                    meta = f"类型 {raw.get('view_type', '-')}"
                elif cat == 'equip_view_suits':
                    name = _join_names(raw.get('view_suit_name'))
                    views = raw.get('view_no')
                    sub = f'部件数 {len(views)}' if type(views) is tuple else ''
                    meta = f"星级 {raw.get('view_star', '-')}"
                elif cat == 'scene_info':
                    name = _str(raw.get('name')) or _str(raw.get('fb_display_name'))
                    meta = f"map_no {raw.get('map_no', '-')}"
                    ent = raw.get('entrance')
                    if type(ent) is tuple and len(ent) == 3:
                        sub = f'入口 ({ent[0]:.1f}, {ent[1]:.1f}, {ent[2]:.1f})'
                elif cat == 'npcs':
                    name = _str(raw.get('npc_name'))
                    title = _str(raw.get('npc_title'))
                    sub = f'称号：{title}' if title else ''
                    meta = '战斗 NPC' if raw.get('is_battle_type') else '普通 NPC'
                elif cat == 'monsters':
                    name = self.monster_name(key) or ''
                    btype = _str(raw.get('base_type'))
                    sub = f"{btype} · Lv.{raw.get('level', '-')}" if btype else f"Lv.{raw.get('level', '-')}"
                    meta = f"HP_MAX {raw.get('HP_MAX', '-')}"
                elif cat == 'tasks':
                    name = _str(raw.get('task_name'))
                    scene_name = _str(raw.get('scene_name'))
                    sub = scene_name or _clean_preview(raw.get('task_desc_str'))
                    meta = f"开放等级 {raw.get('open_level', '-')}"
                elif cat == 'skill':
                    name = _str(raw.get('name'))
                    sub = _clean_preview(raw.get('description_short')) or _clean_preview(raw.get('description_min'))
                    meta = f"CD {raw.get('cd', '-')}s · 门派 {raw.get('school', '-')}"
                elif cat == 'skill_panel':
                    school = raw.get('school_id')
                    default_skill = raw.get('default_skill')
                    sname = self.school_name(school) or f'门派 {school}'
                    sk_row = self.tw.rows.get('skill', {}).get(f'{default_skill}_1')
                    sk_name = _str(sk_row.get('name')) if isinstance(sk_row, Mapping) else ''
                    name = f'{sname} 槽位 {raw.get("skill_slot", key[1] if type(key) is tuple else "-")}'
                    sub = f'默认技能 {default_skill} {sk_name}'.strip()
                    meta = f"解锁等级 {raw.get('level', '-')}"
                elif cat == 'buffs':
                    name = _str(raw.get('name'))
                    sub = _clean_preview(raw.get('description'))
                    meta = f"No {raw.get('No', '-')} · state {raw.get('state_type', '-')}"
                elif cat == 'npcshop_items':
                    prop_no = raw.get('prop_equip_no')
                    iname, itable = self.item_name(prop_no)
                    tname = self.token_name(raw.get('currency_type')) or f"币种 {raw.get('currency_type', '-')}"
                    name = iname or f'模板 {prop_no}'
                    sub = f'源表 {itable or "未匹配"} · 价格 {raw.get("price", "-")} {tname}'
                    meta = f"商店 {raw.get('npcshop_np', '-')}"
                elif cat == 'wealth_token_definition':
                    name = _str(raw.get('token_name'))
                    sub = _str(raw.get('token_tips'))
                    meta = f"token_id {raw.get('token_id', ktext)}"
                elif cat == 'school_show':
                    name = _str(raw.get('name'))
                    bt = raw.get('bodytype')
                    sub = f'体型编码 {list(bt)}' if type(bt) is tuple else ''
                    ml = raw.get('model_id_login')
                    meta = f'登录模型 {list(ml)}' if type(ml) is tuple else ''
                hay = f'{ktext} {name} {sub} {meta}'.lower()
                rows.append(SearchRow(key, ktext, name, sub[:120], meta[:80], hay))
        if cat != 'rpc':
            rows.sort(key=lambda r: (0 if type(r.key) is int else 1, r.key if type(r.key) is int else r.key_text))
        built = tuple(rows)
        self._index[cat] = built
        return built

    def search(self, category: str, q: str = '', *, offset: int = 0, limit: int = 30) -> dict:
        if category not in CATEGORY_IDS:
            raise ValueError(f'不支持的分类: {category}')
        offset = max(0, int(offset))
        limit = max(1, min(100, int(limit)))
        needle = q.strip().lower()
        entries = self._build_index(category)
        if not needle:
            matched = entries
        else:
            tokens = needle.split()
            matched = [r for r in entries if all(t in r.haystack for t in tokens)]
            if len(tokens) == 1:
                t = tokens[0]
                matched.sort(key=lambda r: (
                    0 if r.key_text.lower() == t else
                    1 if r.name.lower() == t else
                    2 if r.name.lower().startswith(t) else
                    3 if r.key_text.lower().startswith(t) else 4
                ))
        page = matched[offset:offset + limit]
        return {
            'category': category,
            'query': q.strip(),
            'total': len(matched),
            'offset': offset,
            'limit': limit,
            'items': [{
                'key': r.key_text,
                'name': r.name,
                'subtitle': r.subtitle,
                'meta': r.meta,
            } for r in page],
        }

    def _parse_key(self, category: str, key_text: str) -> Any:
        if category == 'rpc':
            return int(key_text) if key_text.isdecimal() else key_text
        if category == 'skill_panel':
            parts = key_text.split(',')
            if len(parts) != 2:
                raise ValueError('skill_panel 键格式为 school,slot')
            return (int(parts[0]), int(parts[1]))
        if category in ('skill', 'buffs'):
            return key_text
        try:
            return int(key_text)
        except ValueError:
            return key_text

    def detail(self, category: str, key_text: str) -> dict:
        if category not in CATEGORY_IDS:
            raise ValueError(f'不支持的分类: {category}')
        key = self._parse_key(category, key_text)
        if category == 'rpc':
            if not self.rpc_catalog:
                raise FileNotFoundError('未加载 RPC 目录')
            method = self.rpc_catalog.get(key)
            if method is None:
                raise KeyError(key_text)
            return {
                'category': 'rpc',
                'key': method.name,
                'source': 'rpc_catalog_full.json',
                'data': {
                    **self.rpc_catalog.describe(method.name),
                    'c2s_sample_callers': [to_jsonable({
                        'module': c.module, 'scope': c.scope, 'lineno': c.lineno,
                        'pattern': c.pattern, 'n_pos': c.n_pos, 'n_kw': c.n_kw,
                    }) for c in method.c2s_sample_callers[:30]],
                    's2c_decl_locations': [to_jsonable({
                        'rpc_type': d.rpc_type, 'module': d.module, 'class_name': d.class_name,
                        'lineno': d.lineno, 'arg_types': d.arg_types, 'arg_names': d.arg_names,
                    }) for d in method.s2c_decls[:20]],
                },
            }
        row = self.tw.get(category, key)
        extra: dict[str, Any] = {}
        try:
            if category == 'scene_info':
                extra['scene_summary'] = to_jsonable(self.scenes.scene(key))
            elif category == 'tasks':
                extra['task_links'] = to_jsonable(self.scenes.task(key))
            elif category == 'skill_panel':
                extra['gameplay'] = to_jsonable(self.gameplay.panel(key[0], key[1]))
            elif category == 'skill' and type(key) is str and '_' in key:
                no_s, _, lv_s = key.partition('_')
                if no_s.isdecimal() and lv_s.isdecimal():
                    extra['gameplay'] = to_jsonable(self.gameplay.skill(int(no_s), int(lv_s)))
            elif category == 'npcshop_items':
                extra['gameplay'] = to_jsonable(self.gameplay.goods(key))
            elif category == 'equip_views':
                extra['outfit_info'] = to_jsonable(asdict(self.outfits.info(key)))
            elif category == 'equip_view_suits':
                extra['suit_views'] = to_jsonable([
                    asdict(self.outfits.info(v)) for v in self.outfits.suit(key)
                ])
            elif category == 'monsters':
                extra['monsters_show'] = to_jsonable(self.tw.rows.get('monsters_show', {}).get(key))
            elif category == 'ride_data':
                extra['mount_unlocks'] = self.mount_unlocks(key)
        except OutfitError as exc:
            extra['link_error'] = exc.reason
        except TableError as exc:
            extra['link_error'] = f'{exc.table}:{exc.reason}'
        return {
            'category': category,
            'key': key_text,
            'source': self.tw.source(category, key),
            'data': to_jsonable(row),
            'links': extra,
        }

    def scene_npc_points(self, scene_id: int, q: str = '', *, offset: int = 0, limit: int = 50,
                         only_spawnable: bool = False, spawned: set[int] | None = None) -> dict:
        table_name = f'spaces.s{scene_id}.npc'
        if table_name not in self.tw.rows:
            return {'scene': scene_id, 'table': table_name, 'exists': False,
                    'total': 0, 'items': []}
        needle = q.strip().lower()
        spawned = spawned or set()
        items = []
        raw_rows = self.tw.rows[table_name]
        for serial in sorted(raw_rows):
            row = raw_rows[serial]
            npc_no = row.get('npc_no')
            name = self.npc_name(npc_no) or ''
            title = self.npc_title(npc_no) or ''
            try:
                info = self.scenes.point(scene_id, serial)
                blocked = list(info['blocked'])
                pos = [round(v, 3) for v in info['position']]
                yaw = round(info['yaw'], 4) if info['yaw'] is not None else None
                model_id = info['model_id']
                is_loaded = info['is_loaded']
            except TableError as exc:
                blocked = [exc.reason]
                raw_pos = row.get('position')
                pos = [round(v, 3) for v in raw_pos] if type(raw_pos) is tuple and len(raw_pos) == 3 else None
                yaw = row.get('orientation')
                model_id = None
                is_loaded = row.get('is_loaded')
            if only_spawnable and blocked:
                continue
            if needle:
                hay = f'{serial} {npc_no} {name} {title} {" ".join(blocked)}'.lower()
                if not all(t in hay for t in needle.split()):
                    continue
            items.append({
                'serial': serial,
                'npc_no': npc_no,
                'name': name,
                'title': title,
                'model_id': model_id,
                'position': pos,
                'yaw': yaw,
                'is_loaded': is_loaded,
                'blocked': blocked,
                'spawned': serial in spawned,
            })
        offset = max(0, int(offset))
        limit = max(1, min(100, int(limit)))
        return {
            'scene': scene_id,
            'table': table_name,
            'exists': True,
            'total': len(items),
            'offset': offset,
            'limit': limit,
            'items': items[offset:offset + limit],
        }

    def scene_monster_points(self, scene_id: int, q: str = '', *, offset: int = 0, limit: int = 50,
                             spawned: set[tuple[int, int]] | None = None) -> dict:
        table_name = f'spaces.s{scene_id}.monster'
        if table_name not in self.tw.rows:
            return {'scene': scene_id, 'table': table_name, 'exists': False,
                    'total': 0, 'items': []}
        needle = q.strip().lower()
        spawned = spawned or set()
        items = []
        raw_rows = self.tw.rows[table_name]
        for serial in sorted(raw_rows):
            row = raw_rows[serial]
            mno = row.get('monster_no')
            name = self.monster_name(mno) or ''
            tmpl = self.tw.rows.get('monsters', {}).get(mno)
            show = self.tw.rows.get('monsters_show', {}).get(mno)
            pos = row.get('position')
            pos_out = [round(v, 3) for v in pos] if type(pos) is tuple and len(pos) == 3 else None
            valid = (isinstance(tmpl, Mapping) and isinstance(show, Mapping)
                     and type(show.get('model_id')) is int and show.get('model_id') > 0
                     and pos_out is not None)
            if needle:
                hay = f'{serial} {mno} {name}'.lower()
                if not all(t in hay for t in needle.split()):
                    continue
            items.append({
                'scene': scene_id,
                'serial': serial,
                'monster_no': mno,
                'name': name,
                'level': tmpl.get('level') if isinstance(tmpl, Mapping) else None,
                'base_type': _str(tmpl.get('base_type')) if isinstance(tmpl, Mapping) else '',
                'hp_max': tmpl.get('HP_MAX') if isinstance(tmpl, Mapping) else None,
                'model_id': show.get('model_id') if isinstance(show, Mapping) else None,
                'position': pos_out,
                'yaw': round(row['orientation'], 4) if type(row.get('orientation')) in (int, float) else None,
                'is_loaded': row.get('is_loaded'),
                'valid': valid,
                'spawned': (scene_id, serial) in spawned,
            })
        offset = max(0, int(offset))
        limit = max(1, min(100, int(limit)))
        return {
            'scene': scene_id,
            'table': table_name,
            'exists': True,
            'total': len(items),
            'offset': offset,
            'limit': limit,
            'items': items[offset:offset + limit],
        }
