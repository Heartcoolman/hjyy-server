"""Read-only Client-in preflight for the local TW 63.1.1.79 export (server-only draft).

Run python3 -B scripts/client_in_audit.py [--json]. No client execution, network,
save, generated report or new archive cache. Exit 1 on an unguarded hazardous
view, special dye or effect. Missing local backups are reported as skipped.
"""
import argparse
import ast
from collections import Counter, defaultdict
import ctypes
from ctypes.util import find_library
from functools import cache, partial
from importlib import import_module
import inspect
import json
from pathlib import Path
import struct
import sys
import tarfile
import textwrap
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import FROZEN_OWNER
from hjyy.entities.avatar_members.imp_outfits import permanent_mount
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import (b1_bag_daily, consumables, dyeing, growth, item_routing,
                           mounts, outfits, recovery, replace_effects, title)
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import CATALOG
from scripts.preflight_server import accesses, name

try:
    from scripts import preflight_client as client
    from scripts.inspect_tw_archive import BinTableReader, tw_archive
except ModuleNotFoundError as exc:
    if exc.name not in ('pyc_tool', 'tw_archive', 'export_tw_tables'):
        raise
    client = tw_archive = None

UI = 'hexm/client/gui/controller/'
STATUS = {'implemented': '已实装（静态路由）', 'p13_frozen_fallback': '冻结拒返',
          'fixed_stub': '固定拒返桩', 'unknown_rpc': '未注册'}
SHORTCUTS = ('multi', 'quick', 'batch', 'onekey')


def _u16(data, at):
    return struct.unpack_from('<H', data, at)[0]


def repository(data):
    """Version 3 directory and type dictionaries, followed by GUID dependency records."""
    version, count = struct.unpack_from('<II', data)
    if version != 3:
        raise ValueError('unexpected repository version')
    end = 12 + _u16(data, 10)
    types = data[12:end].decode().split(';')
    if _u16(data, end) != 0xffff:
        raise ValueError('expected extended directory length')
    pos = end + 6 + struct.unpack_from('<I', data, end + 2)[0]
    folders = data[end+6:pos].decode().split(';')
    for _ in range(count):
        pos += 5
        guid, length = struct.unpack_from('<16sH', data, pos)
        pos += 18
        name = data[pos:pos+length].decode()
        pos += length
        folder, kind, refs = struct.unpack_from('<HHH', data, pos)
        pos += 6
        yield guid, folders[folder] + '/' + name, types[kind], struct.unpack_from('<' + '16s' * refs, data, pos)
        pos += refs * 16
    if pos != len(data):
        raise ValueError('repository record length mismatch')


# The eight TW 63.1.1.79 hair materials below each have one byte after
# both complete PBR_Hair records. Do not ignore general trailing garbage.
_HAIR_TAILS = {
    'C/F/zhz_L/PBR_zhz_L_hair_mat': b'\x10',
    'C/F/zhz_W/PBR_zhz_W_hair_mat': b'\x10',
    'C/F/xmg_W/PBR_xmg_W_hair_matnew1': b'\x70',
    'C/F/xmg_L/PBR_xmg_L_hair_matnew1': b'\x70',
    'C/F/taishan_L/PBR_taishan_L_hair_mat': b'\xd0',
    'C/F/taishan_W/PBR_taishan_W_hair_mat': b'\x50',
    'C/M/taishan_Z/PBR_taishan_Z_hair_mat': b'\x10',
    'C/M/taishan_M/PBR_taishan_M_hair_mat': b'\xe0',
}


def material_shaders(data, path=None):
    """MESSIAH material name followed by count and (submaterial, shader, flags, settings)."""
    if not data.startswith(b'.MESSIAH'):
        raise ValueError('unexpected material format')
    pos = 14 + _u16(data, 12)
    count = data[pos]
    hair = path in _HAIR_TAILS
    if hair and count != 2:
        raise ValueError('unexpected hair material count')
    pos += 1
    for _ in range(count):
        pos += 2 + _u16(data, pos)
        size = _u16(data, pos)
        pos += 2
        shader = data[pos:pos+size]
        if hair and shader != b'PBR_Hair':
            raise ValueError('unexpected hair material shader')
        yield shader
        pos += size
        pos += 6 + _u16(data, pos + 4)
    if pos > len(data) or data[pos:] != _HAIR_TAILS.get(path, b''):
        raise ValueError('material record length mismatch')


def shader_cache(data):
    library = find_library('lzo2') or next((p for p in (
        Path('/opt/homebrew/opt/lzo/lib/liblzo2.dylib'), Path('/usr/local/opt/lzo/lib/liblzo2.dylib')
    ) if p.is_file()), None)
    if not library:
        raise RuntimeError('liblzo2 is required for the offline shader audit')
    if data[:4] != b'ZZZZ':
        raise ValueError('unexpected shader cache')
    size = ctypes.c_size_t(struct.unpack_from('<I', data, 4)[0])
    buf = ctypes.create_string_buffer(size.value)
    decompress = ctypes.CDLL(library).lzo1x_decompress_safe
    decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p]
    if decompress(data[8:], len(data)-8, buf, ctypes.byref(size), None) or size.value != len(buf):
        raise ValueError('invalid LZO shader cache')
    return buf.raw


class TWResources:
    """Read-only index for physical files and virtual Messiah paths. Never extract the tar."""

    def __init__(self, backup, stream):
        self.stream = stream
        prefix = 'LocalData/Patch/'
        with (backup / 'resources.list').open('rb') as listing:
            listed = {s.rstrip().decode().removeprefix(prefix) for s in listing}
        with tarfile.open(fileobj=stream, mode='r:', stream=True) as archive:
            self.files = {m.name.removeprefix(prefix): (m.offset_data, m.size) for m in archive
                          if m.isfile() and m.size and m.name.startswith(prefix)}
        self.anims = {Path(p).stem.lower() for p in self.files if p.endswith('.anim')}
        self.assets, self.by_id = {}, {}
        for guid, path, kind, refs in repository(self.read('resource.repository')):
            uid = str(UUID(bytes=guid))
            key = uid[:2] + '/' + uid
            candidates = (key + '.4', key + '.1') if kind == 'Texture2D' else (key,)
            physical = next((k for k in candidates if k in self.files and k in listed), None)
            if physical is None:
                raise ValueError(f'{path}: missing {candidates}')
            self.assets[path] = kind, physical, refs
            self.by_id[guid] = path
        self.cache = shader_cache(self.read('ShaderCache/____.binx'))
        self.shaders = {}
        self.available = {}

    def read(self, name):
        from compression import zstd
        offset, size = self.files[name]
        self.stream.seek(offset)
        raw = self.stream.read(size).removeprefix(b'CCCC')
        if raw.startswith(b'ZSTD'):
            # resource.repository has additional bytes following the first frame.
            expected = struct.unpack_from('<I', raw, 4)[0]
            raw = zstd.ZstdDecompressor().decompress(raw[8:])
            if len(raw) != expected:
                raise ValueError(f'{name}: truncated Zstd frame')
        return raw

    def missing_shaders(self, roots):
        pending, seen = set(roots), set()
        while pending:
            path = pending.pop()
            seen.add(path)
            kind, physical, refs = self.assets[path]
            pending.update(self.by_id[g] for g in refs if self.by_id[g] not in seen)
            if kind == 'Material':
                if path not in self.shaders:
                    self.shaders[path] = tuple(material_shaders(self.read(physical), path))
                for shader in self.shaders[path]:
                    if shader not in self.available:
                        self.available[shader] = struct.pack('<H', len(shader)) + shader in self.cache
                    if not self.available[shader]:
                        yield path, shader


def resource_paths(path):
    # Only explicit, named files can be checked. Mesh handles and icon IDs
    # cannot be compared with the hashed entries in resources.list.
    found = set()
    with path.open('rb') as stream:
        for raw in stream:
            line = raw.strip().decode()
            if line.endswith(('.skeleton', '.graph', '.iworld.bin')):
                found.add(line.removeprefix('LocalData/Patch/').removeprefix('LocalData/Package/'))
    if not all(any(f.endswith(ext) for f in found) for ext in ('.skeleton', '.graph')):
        raise ValueError('resources.list 缺少可核对的骨骼或动画图路径')
    return found


def values(value):
    return value if isinstance(value, (tuple, list)) else (value,)


def _view_tables(tables):
    # 63.1.1.79 HD/bin_table index125#88, 7#0, 94#124, 155#138, 203#18, 100#96.
    # Read full tables in memory only. Never supplement the runtime lock.
    names = ('model_effect', 'effects', 'part_info_white', 'part_info_earrings',
             'replace_model_effects', 'magic_model')
    result = {k: tables[k] for k in names if k in tables}
    if len(result) < len(names):
        with client.reader() as archive:
            reader = BinTableReader(archive)
            for key in names:
                if key not in result:
                    result[key] = dict(reader.read_table(key)['rows'])
    return result


def _leaves(value):
    # anim_cue_handler:836-856 includes nested effect_*_collection tuples.
    if isinstance(value, (tuple, list)):
        for child in value:
            yield from _leaves(child)
    elif value:
        yield value


def _view_refs(tables, aux, row, refs, files_seen, issues):
    # attach_view._get_attach_equip:172, _insert_attach_view:389-390.
    # "accesscory" is the spelling in the TW table.
    links = set(row.get('jewelry_id', ()))
    if row.get('accessory_id'):
        links.add(row['accessory_id'])
    attachments = tables['attach_info']
    for key in tuple(links):
        if other := attachments.get(key, {}).get('multi_state_id'):
            links.add(other)
    for key in sorted(links):
        attach = attachments.get(key)
        if not attach:
            issues.setdefault('missing_attachment', []).append(key)
            continue
        refs.update(v for k in ('accesscory_model_id', 'body_type_accesscory_model_id')
                    for v in _leaves(attach.get(k)))
    if links and not refs:
        issues['no_model'] = True
    if not aux:
        return
    effect_ids = {v for key in ('model_effect_id', *(f'model_effect_id_{i}' for i in range(4)))
                  for v in _leaves(row.get(key))}
    for effect_id in sorted(effect_ids):
        effect = aux['model_effect'].get(effect_id)
        if not effect:
            issues.setdefault('missing_model_effect', []).append(effect_id)
            continue
        refs.update(effect[k] for k in ('model_id', 'zs_model_id') if effect.get(k))
        if effect.get('trigger_graph'):
            files_seen.add(effect['trigger_graph'])
    foot = {v for k, val in row.items() if k.startswith(('effect_jy', 'effect_yg'))
            and not k.endswith('_delay') for v in _leaves(val)}
    if missing := sorted(v for v in foot if v not in aux['effects']):
        issues['missing_effects'] = missing


def _meshes(row):
    # Include all body keys, normal/cut/white hair and material overrides.
    return {v for key, field in row.items() if key.startswith(('meshes', 'shaders', 'lod_mesh'))
            for v in _leaves(field) if isinstance(v, str)}


def _shader_issues(assets, paths):
    # equip_function_handler._hide_fx_set:760-762 appends _orig and
    # checks the batch. Inspect the base as well when the variant is
    # absent, without claiming that the client can load the variant.
    roots = {p if p in assets.assets else p.removesuffix('_orig') for p in paths}
    materials = defaultdict(set)
    for path, shader in assets.missing_shaders(roots & assets.assets.keys()):
        materials[shader.decode()].add(path)
    return {k: sorted(materials[k]) for k in sorted(materials)}


def _wearable(catalog, no, bases):
    # Exercise the actual single/suit planner, including the ownership path
    # used by old saves. No real player or unlock transaction is involved.
    owned = {no: -1}
    if parent := catalog.tw.get('equip_views', no).get('update_id'):
        owned[parent] = -1
    for base in bases:
        try:
            catalog.plan(base, owned, {}, [no])
        except outfits.OutfitError:
            continue
        return True
    return False


def _special_materials(tw, assets):
    """part_info index54#0, view_part_material_handler:191–203, white/black columns."""
    rows = tw.rows['part_info']
    missing = []
    checked = 0
    for no, row in sorted(rows.items()):
        for body in range(4):
            for mesh, pair in enumerate(row.get(f'special_color_{body}', ())):
                for column, path in enumerate(pair):
                    if not path:
                        continue
                    checked += 1
                    if assets.assets.get(path, (None,))[0] != 'Material':
                        palette = tw.rows['cloth_color'].get(no, {})
                        colors = palette.get(('rgb_w', 'rgb_b')[column])
                        blocked = (not outfits.view_safe(tw, no) or bool(colors)
                                   and not dyeing.special_color_safe(palette, body, colors[0]))
                        missing.append(dict(no=no, body=body, mesh=mesh, column=column,
                                            path=path, blocked=blocked))
    return dict(total=len(rows), findings=missing, counts=dict(
        checked=checked, missing_materials=len(missing),
        unblocked=sum(not r['blocked'] for r in missing)))


def _replacement_resources(tw, aux, assets):
    """TW 63.1.1.79 index96#8 -> index7#0 and index203#18 -> model/magic_model."""
    rows = tw.rows['replace_effects']
    # E/C school folders in effects.effect_path, in school_show.id order.
    # The virtual ParticleSystem path has no .eff suffix in resource.repository.
    folders = ('HS', 'SL', 'YM', 'WD', 'AX', 'CH', 'TY', 'QL', 'LY', 'GY')
    groups = {(folders[r['school'] - 1], r['name']): sid for sid, r in rows.items()
              if r.get('display') and r.get('name') and r['category_sub'] == 3}
    paths, models = defaultdict(set), defaultdict(set)
    checked = set()
    for effect in aux['effects'].values():
        path = effect['effect_path'].split(':', 1)[0]
        parts = path.split('/')
        if len(parts) < 5 or parts[:2] != ['E', 'C']:
            continue
        if sid := groups.get((parts[2], parts[3])):
            checked.add(path)
            if assets.assets.get(path, (None,))[0] != 'ParticleSystem':
                paths[sid].add(path)
    # model[7152/7153] are the two Guanshan ultimate models. A magic_model
    # entry does not provide a matching model row for the replacement.
    for row in aux['replace_model_effects'].values():
        target = row.get('change_model_id')
        if (row['original_model_id'] in (7152, 7153) and target is not None
                and target not in tw.rows['model']):
            models[f"10_{row['id']}"].add(target)
    findings = []
    for sid in sorted(paths.keys() | models.keys()):
        school, no = rows[sid]['school'], rows[sid]['id']
        findings.append(dict(sid=sid, school=school, no=no, missing_paths=sorted(paths[sid]),
                             missing_models=sorted(models[sid]),
                             magic_only=sorted(models[sid] & aux['magic_model'].keys()),
                             blocked=replace_effects._slot(tw, school, no) is None))
    return dict(total=len(rows), findings=findings, counts=dict(
        checked=len(checked), missing_paths=sum(len(r['missing_paths']) for r in findings),
        missing_model_pairs=sum(bool(r['missing_models']) for r in findings),
        unblocked=sum(not r['blocked'] for r in findings)))


def scan_resources(tw, files, *, assets=None):
    """Join all TW model, part and attachment references before applying policy."""
    tables = tw.rows
    aux = _view_tables(tables) if files is not None else {}
    # face_service.white_hairs:356 indexes mesh_dict by mesh path, not view ID.
    white = aux['part_info_white'][1]['mesh_dict'] if aux else {}
    earrings = aux.get('part_info_earrings', {})
    styles = outfits.Outfits(tw)
    level = max(tables['player_exp_level'])
    bases = [dict(school=school, body_type=b, level=level)
             for school, r in tables['school_show'].items() for b in r['bodytype']]
    report = {}
    for table in ('ride_data', 'equip_views'):
        rides = table == 'ride_data'
        findings = []
        unresolved = []
        counts = Counter(missing_files=0, no_model=0, missing_model=0, no_skeleton_field=0,
                         missing_model_effect=0, missing_attachment=0, missing_effects=0,
                         missing_theme=0, missing_shaders=0, high_risk_wearable=0,
                         resource_blocked=0, blocked_shaders=0, blocked_model_effect=0)
        for no, row in sorted(tables[table].items()):
            issues = {}
            files_seen = set()
            paths = _meshes(row)
            refs = {v for key in ('model', 'models_id', 'foot_duck_model', 'foot_duck_model_faster',
                                  'empty_seat_model', 'follow_model', 'other_model_no', 'depth_model')
                    for v in values(row.get(key)) if v}
            if rides:
                if not row.get('model'):
                    issues['no_model'] = True
                if row.get('show') == 0:
                    issues['hidden'] = True
                if row.get('riding_mode') and row['riding_mode'] != (mounts.DEFAULT_MODE,):
                    issues['special_mode'] = row['riding_mode']
            else:
                _view_refs(tables, aux, row, refs, files_seen, issues)
                if row.get('theme_iworld') and files is not None:
                    scene = row['theme_iworld'] + '.bin'
                    if scene not in files or (assets is not None and scene not in assets.files):
                        issues['missing_theme'] = scene
                # equip_function_handler:722, view_change_color_handler:227-229.
                paths.update(_meshes(tables['part_info'].get(no, {})))
                paths.update(_meshes(earrings.get(no, {})))
                counts['part_info'] += no in tables['part_info']
                counts['earrings'] += no in earrings
                counts['white_hair'] += any(p in white for p in paths)
                counts['jewelry'] += bool(row.get('jewelry_id'))
                if not refs:
                    unresolved.append(no)
            for mid in sorted(refs):
                model = tables['model'].get(mid)
                if not model:
                    issues.setdefault('missing_model', []).append(mid)
                    continue
                if not model.get('skeleton'):
                    issues.setdefault('no_skeleton_field', []).append(mid)
                paths.update(_meshes(model))
                paths.update(p.split(':')[0] for p in model.get('attach_effect_list', ()))
                for key, field in model.items():
                    if 'graph' in key or 'skeleton' in key:
                        files_seen.update(v for v in values(field)
                                          if isinstance(v, str) and v.endswith(('.skeleton', '.graph')))
            if files_seen and files is not None:
                counts['checked_files_rows'] += 1
                if missing := sorted(files_seen - files):
                    issues['missing_files'] = missing
            if assets is not None and paths:
                counts['shader_rows'] += 1
                if shaders := _shader_issues(assets, paths):
                    issues['missing_shaders'] = shaders
            if issues:
                counts.update(issues.keys())
                if rides:
                    issues['ride_available'] = mounts.ride_available(tw, no)
                elif issues.keys() - {'no_skeleton_field'}:
                    issues['resource_blocked'] = not outfits.view_safe(tw, no)
                    issues['wearable'] = _wearable(styles, no, bases)
                    counts['high_risk_wearable'] += issues['wearable']
                    if issues['resource_blocked']:
                        counts['resource_blocked'] += 1
                        counts['blocked_shaders'] += 'missing_shaders' in issues
                        counts['blocked_model_effect'] += 'missing_model_effect' in issues
                findings.append(dict(no=no, name=row.get('name') or row.get('view_name'),
                                     models=sorted(refs), **issues))
        counts['no_direct_model_reference'] = len(unresolved)
        report[table] = dict(total=len(tables[table]), counts=counts, findings=findings,
                             no_direct_model_reference=unresolved)
    if assets is not None:
        report['part_info'] = _special_materials(tw, assets)
        report['replace_effects'] = _replacement_resources(tw, aux, assets)
        report['equip_views']['native'] = dict(
            repository=len(assets.assets), shader_cache_bytes=len(assets.cache),
            white_meshes=len(white), white_missing_shaders=_shader_issues(assets, white))
    return report


def item_routes(tw, registered):
    """Index the same static predicates as imp_outfits and the bag handlers.

    A group can have several routes, or cover only some items. Never assume
    that a whole subtype works based on one sample or a button caption.
    """
    rows = tw.rows
    styles = outfits.Outfits(tw)
    bodies = [(school, body) for school, s in rows['school_show'].items()
              for body in s.get('bodytype', ())]
    faces = {r['face_character'] for r in rows['character_yushe_data'].values()
             if r.get('type') == 1 and r.get('face_character')}
    exchange = {r['parts_id'] for r in rows['view_exchange_data'].values()
                if len(r.get('cloth_id', ())) == 1}
    new_attr = rows['new_attr_unlock'].get(1, {}).get('item')

    def has_outfit(no, row):
        # Try real school/body variants and the row's level threshold. No character is loaded.
        for school, body in bodies:
            view = outfits.item_view(row, school, body)
            if not view or view not in rows['equip_views']:
                continue
            base = dict(school=school, body_type=body, level=row.get('level_require', 1))
            try:
                if no in styles.eligible_items(base, view):
                    return True
            except outfits.OutfitError:
                continue
        return False

    def routes(no, row, button):
        kind, sub = row.get('type'), row.get('subtype')
        if 'rpc_use_stuff' in registered:
            if no in rows['juexue_enhance_items']:
                yield 'imp_outfits.use_ultimate_locked'
            if (kind, sub) == (3, 45) and row.get('face_id') in faces:
                yield 'imp_outfits.learn_face'
            if row.get('recipe_id'):
                yield 'imp_outfits.learn_formula'
            if no in rows['tianjimilu_miwen_stuff']:
                yield 'imp_outfits.miwen'
            if recovery.supports(tw, row):
                yield 'imp_outfits.recovery'
            if no == new_attr:
                yield 'consumables.use_new_attr_locked'
            if action := consumables.playtest_kind(row):
                yield 'consumables.' + action
            elif row.get('effect_change'):
                yield 'replace_effects.use_item_locked'
            elif kind == 3 and sub in (title.CUSTOM_SLOT_ITEM, title.EQUIP_SLOT_ITEM):
                yield 'imp_outfits.title'
            if row.get('item_box'):
                if consumables._box_row(tw, no)[1]:
                    yield 'consumables.item_box'
            elif row.get('related_box_num') and consumables._related_boxes(tw, row)[0]:
                yield 'consumables.related_box_num'
            if row.get('saddle') and mounts.saddle_deadline(tw, row, 0) is not None:
                yield 'mounts.saddle_deadline'
            # mounts.unlock_mount_locked / bag_new/stuff_func.activate_mount:1293.
            if permanent_mount(tw, row) is not None:
                yield 'imp_outfits.permanent_mount'
            elif ride := row.get('horse_change'):
                link = rows['mount_stuffs'].get(ride, {})
                hours = row.get('effect_time', 0)
                if (no != 206116 and button.get('button1_function') == 65
                        and link.get('mount_no') == ride and no in link.get('stuff_nos', ())
                        and mounts.ride_available(tw, ride)
                        and type(hours) is int and hours >= 0):
                    yield 'mounts.unlock_mount_locked'
            if outfits.is_outfit_item(row) and has_outfit(no, row):
                yield 'outfits.eligible_items'
        # These are secondary actions, not proof of activation or equipping.
        if ('rpc_upgrade_stuff' in registered and row.get('upgraded_stuff_no') in rows['stuff_items']
                and len(row.get('catalyst_no', ())) == 1):
            yield 'b1_bag_daily.upgrade'
        if 'rpc_edit_engrave_word' in registered and row.get('if_engrave'):
            yield 'b1_bag_daily.engrave'
        if 'rpc_swap_stuff' in registered and no in rows.get('fashion_stuff_change_data', {}):
            yield 'b1_bag_daily.swap'
        if 'rpc_use_stuff_specific' in registered and no in exchange:
            yield 'b1_bag_daily.exchange'
        if ('rpc_change_body_type_by_stuff' in registered and no in (376001, 376002)
                and row.get('click_button_config') == 101):
            yield 'b1_bag_daily.change_body'
    return routes


def panel(row):
    kind, sub = row.get('type'), row.get('subtype')
    if row.get('horse_change') or row.get('saddle') or kind == 2 and sub in (6, 9):
        return '坐骑'
    if kind == 2:
        return '特效和主题' if sub in (4, 11, 15, 16) else '外观'
    if kind == 5 or row.get('item_box') or row.get('related_box_num'):
        return '宝箱'
    # stuff_subtype_name[324,389,392,394], stuff_items[320001] and the
    # eleven class skill books (3,107). secret_id is a story, not a manual.
    if item_routing.is_secret(row) or (kind == 3 and sub in (24, 89, 92, 94, 107)):
        return '技能书和武学'


def scan_items(tw, registered):
    rows = tw.rows['stuff_items']
    routes = item_routes(tw, registered)
    groups, panels = {}, defaultdict(Counter)
    counts = Counter()
    for no, row in sorted(rows.items()):
        button_id = row.get('click_button_config')
        if not button_id:
            counts['no_button'] += 1
            if not (row.get('use_func') or row.get('fast_use_flag')):
                continue
            counts['quick_only'] += 1
        else:
            counts['with_button'] += 1
        button = tw.rows['stuff_button_config'].get(button_id, {})
        if button_id and not button:
            counts['missing_button_config'] += 1
        key = row.get('type'), row.get('subtype'), button_id
        if key not in groups:
            groups[key] = dict(type=key[0], subtype=key[1], click_button_config=button_id,
                               button=button.get('button1_words'), function=button.get('button1_function'),
                               missing_button_config=bool(button_id and not button), count=0,
                               handlers=Counter(), gaps=[], resource_blocked=[],
                               example=[no, row['name']], panels=[])
        group = groups[key]
        handlers = list(routes(no, row, button))
        group['count'] += 1
        group['handlers'].update(handlers)
        # Static ownership links remain useful diagnostics even when the
        # locked RPC must reject the item before consumption.
        if (('imp_outfits.permanent_mount' in handlers and not mounts.ride_available(tw, row['horse_change']))
                or ('mounts.saddle_deadline' in handlers and not mounts.saddle_available(tw, row['saddle']))):
            group['resource_blocked'].append(no)
        if not handlers:
            group['gaps'].append(no)
        counts['handled' if handlers else 'gap'] += 1
        if label := panel(row):
            if label not in group['panels']:
                group['panels'].append(label)
            panels[label]['total'] += 1
            if not handlers:
                panels[label]['gap'] += 1
    for group in groups.values():
        missing = len(group['gaps'])
        group['status'] = 'gap' if missing == group['count'] else 'partial' if missing else 'handled'
    return dict(total=len(rows), counts=counts, panels=panels, groups=list(groups.values()),
                missing_runtime_tables=[k for k in ('fashion_stuff_change_data',) if k not in tw.rows],
                button_group_counts=Counter(g['status'] for g in groups.values() if g['click_button_config']),
                group_counts=Counter(g['status'] for g in groups.values()))


@cache
def fixed_branches(fn):
    """Recognize direct, name-specific closed branches, not normal validation errors."""
    found = {}
    for branch in ast.walk(source_function(fn)):
        if not isinstance(branch, ast.If):
            continue
        test = branch.test
        if not (isinstance(test, ast.Compare) and name(test.left) == 'name'
                and len(test.ops) == 1 and isinstance(test.ops[0], ast.Eq)
                and isinstance(test.comparators[0], ast.Constant)):
            continue
        rpc = test.comparators[0].value
        for node in branch.body:
            value = getattr(node, 'value', None)
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                if any(name(arg) in ('CLOSED', 'FORBIDDEN') for arg in node.exc.args):
                    found[rpc] = node.lineno
            if isinstance(value, ast.Await) and isinstance(value.value, ast.Call):
                call = value.value
                if name(call.func) == 'reply' and any(name(a) == 'CLOSED' for a in call.args):
                    found[rpc] = node.lineno
            if isinstance(node, ast.If) and any(isinstance(n, ast.Constant)
                                                and n.value == 'frozen_feature_rejected'
                                                for n in ast.walk(node)):
                found[rpc] = node.lineno
    return found


@cache
def _reply_delegate(fn):
    """Follow a named service result passed unchanged to session.reply(*result)."""
    tree = source_function(fn)
    forwarded = {name(arg.value) for call in ast.walk(tree)
                 if isinstance(call, ast.Call) and name(call.func) == 'reply'
                 for arg in call.args if isinstance(arg, ast.Starred)}
    if not forwarded:
        return
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1
                and name(node.targets[0]) in forwarded and isinstance(node.value, ast.Call)
                and any(name(arg) == 'name' for arg in node.value.args)):
            continue
        call = node.value.func
        if isinstance(call, ast.Attribute) and isinstance(call.value, ast.Name):
            module = fn.__globals__.get(call.value.id)
            if inspect.ismodule(module) and module.__name__.startswith('hjyy.services.'):
                target = vars(module).get(call.attr)
                if inspect.isfunction(target):
                    return target


def _branch_rpcs(fn, test):
    if not (isinstance(test, ast.Compare) and name(test.left) == 'name' and len(test.ops) == 1):
        return ()
    value = test.comparators[0]
    if isinstance(test.ops[0], ast.Eq) and isinstance(value, ast.Constant):
        return (value.value,)
    if isinstance(test.ops[0], ast.In):
        if isinstance(value, ast.Tuple):
            return tuple(item.value for item in value.elts if isinstance(item, ast.Constant))
        group = fn.__globals__.get(name(value))
        if isinstance(group, (dict, tuple, frozenset)):
            return group
    return ()


def _constant_failure(node):
    if isinstance(node, ast.IfExp):
        return _constant_failure(node.body) and _constant_failure(node.orelse)
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value != 0


def _fixed_response(value, rpc, catalog):
    # face_deal_confirm_page:214 receives an error dictionary from this helper.
    if isinstance(value, ast.Call):
        return name(value.func) == 'received_deal_failure'
    if not isinstance(value, ast.Tuple) or not value.elts:
        return False
    reply, *args = value.elts
    if any(name(arg) in ('NOT_OPEN', 'MOLD_CLOSED', 'CLOSED', 'FORBIDDEN') for arg in args):
        return True
    # TW imp_jingmai:41, imp_formation:28 and imp_equip_attr:261 put the
    # error in different slots. An event/action constant alone proves nothing.
    target = rpc if name(reply) == 'name' else getattr(reply, 'value', None)
    method = catalog.get(target)
    return bool(method and any(
        len(decl.arg_names) == len(args) and any(
            field in ('err', 'e_c', 'errcode', 'errorcode') and _constant_failure(arg)
            for field, arg in zip(decl.arg_names, args))
        for decl in method.s2c_decls))


def _delegated_stubs(fn, catalog):
    found = {}
    for branch in source_function(fn).body:
        if not isinstance(branch, ast.If) or not isinstance(branch.body[-1], ast.Return):
            continue
        returns = [n for stmt in branch.body for n in ast.walk(stmt) if isinstance(n, ast.Return)]
        for rpc in _branch_rpcs(fn, branch.test):
            if all(_fixed_response(n.value, rpc, catalog) for n in returns):
                # A grouped branch may choose a different rejection per name.
                result = next((node.body[-1] for node in branch.body if isinstance(node, ast.If)
                               and rpc in _branch_rpcs(fn, node.test)
                               and isinstance(node.body[-1], ast.Return)), branch.body[-1])
                found[rpc] = result.lineno
    return found


def handler_info(snapshot, catalog=None):
    @cache
    def delegated(fn):
        return _delegated_stubs(fn, catalog or RpcCatalog.load(EXPORT))

    result = {}
    for owner, group in snapshot.modules.items():
        for rpc, method in group.items():
            fn = method.handler
            if isinstance(fn, partial):
                fn = fn.func
            result[rpc] = dict(owner=owner, handler=fn.__qualname__,
                               source=f'{Path(fn.__code__.co_filename).name}:{fn.__code__.co_firstlineno}',
                               signatures=method.wire_signatures,
                               status='p13_frozen_fallback' if owner == FROZEN_OWNER else 'implemented')
            if owner == FROZEN_OWNER:
                continue
            check = b1_bag_daily.item_change if owner == 'imp_b1_bag_daily' else fn
            if line := fixed_branches(check).get(rpc):
                result[rpc].update(status='fixed_stub',
                                   rejection=f'{Path(check.__code__.co_filename).name}:{line}')
            elif (service := _reply_delegate(fn)) and (line := delegated(service).get(rpc)):
                result[rpc].update(status='fixed_stub',
                                   rejection=f'{Path(service.__code__.co_filename).name}:{line}')
            # One shared RPC has a real dungeon-shop branch and a fixed
            # rejection in the other branch. Classify the UI's shop constant.
            if owner == 'imp_mall' and rpc == 'rpc_shop_buy':
                for node in ast.walk(source_function(fn)):
                    if isinstance(node, ast.Return) and name(node.value) == 'FORBIDDEN':
                        result[rpc].update(rejected_except='SHOP_TYPE_FUBEN',
                                           rejection=f'imp_mall.py:{node.lineno}')
    return result


def shortcut_routes(handlers):
    return [dict(rpc=rpc, **handlers[rpc]) for rpc in sorted(handlers)
            if any(word in rpc.lower() for word in SHORTCUTS)]


def controller_calls(code):
    """Match literal call_server first arguments, keeping dynamic names separate."""
    for body in client.bodies(code):
        if not any(client.text(v) == 'call_server' for v in body.names):
            continue
        ops = list(client.instructions(body))
        for i, (line, op, arg) in enumerate(ops):
            if op not in ('LOAD_ATTR', 'LOAD_GLOBAL', 'LOAD_NAME') or arg != 'call_server':
                continue
            for _, instr, _ in ops[i+1:]:
                if instr.startswith('CALL_FUNCTION'):
                    break
                if instr in ('RETURN_VALUE', 'POP_TOP', 'STORE_FAST', 'STORE_ATTR'):
                    break
            else:
                continue
            if not instr.startswith('CALL_FUNCTION'):
                continue
            _, load, value = ops[i+1]
            rpc = value if load == 'LOAD_CONST' and isinstance(value, str) else None
            first_arg = None
            if i+3 < len(ops) and ops[i+2][1:] == ('LOAD_GLOBAL', 'basic_shop_consts'):
                first_arg = ops[i+3][2]
            candidates = []
            if not rpc and load == 'LOAD_DEREF':
                # A confirm dialog can capture different RPC names on two
                # branches. Keep assignments as alternatives, not extra sites.
                variable = (body.cellvars + body.freevars)[value]
                for parent in client.bodies(code):
                    if variable not in parent.cellvars or not any(c is body for c in parent.consts):
                        continue
                    instructions = list(client.instructions(parent))
                    for previous, current in zip(instructions, instructions[1:]):
                        if (current[1:] == ('STORE_DEREF', parent.cellvars.index(variable))
                                and previous[1] == 'LOAD_CONST' and isinstance(previous[2], str)):
                            candidates.append((previous[2], current[0]))
            yield rpc, line, body.name.decode('utf8', 'replace'), first_arg, candidates


def scan_ui(catalog, handlers, paths=None):
    # rpc_catalog_full keeps only ten examples per RPC. Visit every controller,
    # including those whose calls did not make the diagnostic sample.
    index = json.loads(client.standard.INDEX.read_bytes())
    if index['build'] != catalog.build:
        raise ValueError('客户端模块与 RPC 版本不符')
    keys = index['path_to_key']
    directories = defaultdict(Counter)
    calls, dynamic, names = [], [], defaultdict(set)
    with client.reader() as archive:
        for path in client.standard.module_paths() if paths is None else paths:
            if not path.startswith(UI):
                continue
            code = archive.load_pyc_by_key(keys[path])
            if not code or code.filename.decode() != path:
                raise ValueError(f'客户端控制器归档不匹配 {path}')
            relative = path.removeprefix(UI)
            group = relative.split('/')[0] if '/' in relative else '.'
            counts = directories[group]
            counts['modules'] += 1
            for rpc, line, scope, first, candidates in controller_calls(code):
                site = dict(module=relative, line=line, scope=scope)
                if not rpc:
                    site['alternatives'] = [dict(rpc=n, assigned_at=at,
                                                 status=handlers.get(n, {}).get('status', 'unknown_rpc'))
                                            for n, at in candidates]
                    dynamic.append(site)
                    counts['dynamic'] += 1
                    continue
                evidence = catalog.by_name.get(rpc)
                if not evidence or 'C2S' not in evidence.directions:
                    # A literal call remains evidence even when a conditional
                    # argument defeated the original catalog's stack tracer.
                    site['missing_from_catalog'] = True
                    counts['missing_from_catalog'] += 1
                route = handlers.get(rpc, {})
                status = route.get('status', 'unknown_rpc')
                if first:
                    site['first_argument'] = first
                if route.get('rejected_except') and first and first != route['rejected_except']:
                    status = 'fixed_stub'
                if status == 'fixed_stub':
                    site['rejection'] = route['rejection']
                calls.append(dict(site, rpc=rpc, status=status, owner=route.get('owner')))
                names[rpc].add(status)
                counts[status] += 1
    return dict(modules=sum(c['modules'] for c in directories.values()), directories=directories,
                missing_from_catalog=sorted({s['rpc'] for s in calls if s.get('missing_from_catalog')}),
                unique_names=len(names), counts=Counter(c['status'] for c in calls),
                names={s: sorted(n for n in names if s in names[n]) for s in STATUS},
                calls=calls, unresolved=dynamic)


@cache
def source_function(fn):
    lines, offset = inspect.getsourcelines(fn)
    tree = ast.parse(textwrap.dedent(''.join(lines))).body[0]
    return ast.increment_lineno(tree, offset - 1)


def root_reads(entry):
    """Trace whole-state arguments only. Do not mix diagnostics with live inputs.

    For example formula_inputs passes only {ACU: active} to source_totals.
    Following that call as the whole state would falsely include memory_wuxue.
    """
    references = defaultdict(set)
    visited = set()

    def visit(fn, pos):
        if (fn, pos) in visited:
            return
        visited.add((fn, pos))
        tree = source_function(fn)
        if pos >= len(tree.args.args):
            return
        state = tree.args.args[pos].arg
        symbols = dict(fn.__globals__)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                # Resolve local service imports even when scan_growth runs
                # by itself, before Registry has imported the handlers.
                for alias in node.names:
                    scope = import_module('hjyy.services.' + (node.module or alias.name))
                    symbols[alias.asname or alias.name] = getattr(scope, alias.name) if node.module else scope

        def resolve(node):
            if isinstance(node, ast.Name):
                return symbols.get(node.id)
            if isinstance(node, ast.Attribute) and inspect.ismodule(owner := resolve(node.value)):
                return vars(owner).get(node.attr)

        constants = {k: v for k, v in symbols.items() if isinstance(v, str)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(value := resolve(node), str):
                constants[node.attr] = value
        reads = accesses(tree, constants)[pos]
        # Filtered projections such as {key: state[key] for key in (A, B) if key in state}
        # read the named roots only, not the entire dictionary accepted by their consumer.
        for node in ast.walk(tree):
            if not isinstance(node, ast.DictComp) or len(node.generators) != 1:
                continue
            gen = node.generators[0]
            if (isinstance(gen.iter, (ast.Tuple, ast.List)) and isinstance(gen.target, ast.Name)
                    and isinstance(node.value, ast.Subscript) and name(node.value.value) == state
                    and name(node.value.slice) == gen.target.id):
                for key in gen.iter.elts:
                    root = key.value if isinstance(key, ast.Constant) else resolve(key)
                    if isinstance(root, str):
                        reads.add(root)
        for root in reads:
            if root in CATALOG.children:
                references[root].add(f'{fn.__module__.split(".")[-1]}.{fn.__name__}:{tree.lineno}')
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            for i, arg in enumerate(call.args):
                if isinstance(arg, ast.Name) and arg.id == state:
                    target = resolve(call.func)
                    if inspect.isfunction(target) and target.__module__.startswith('hjyy.services.'):
                        visit(target, i)

    visit(entry, 0)
    return references


def progress_links():
    """Find completion writers, not shop/claim/display-only reads."""
    links = {'achievement': defaultdict(set), 'yayun': defaultdict(set)}
    extra = defaultdict(list)
    for folder in ('services', 'entities/avatar_members'):
        for path in sorted((ROOT / 'src/hjyy' / folder).glob('*.py')):
            source = path.read_bytes()
            if b'finish_achievement' not in source and b'yayun_achieve' not in source:
                continue
            module = import_module('hjyy.' + folder.replace('/', '.') + '.' + path.stem)
            for tree in ast.parse(source).body:
                if not isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                nodes = list(ast.walk(tree))
                writes = set()
                if any(isinstance(n, ast.Call) and name(n.func) == 'finish_achievement' for n in nodes):
                    writes.add('achievement')
                if any(isinstance(n, ast.Call) and name(n.func) == 'append'
                       and "'finish_achievements'" in ast.unparse(n.func) for n in nodes):
                    writes.add('achievement')
                if (any(isinstance(n, ast.Constant) and n.value == 'yayun_achieve' for n in nodes)
                        and any(isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
                                and isinstance(n.slice, ast.Constant)
                                and n.slice.value in ('charm_score', 'achievements') for n in nodes)):
                    writes.add('yayun')
                # ensure_yayun returns the private root. Count an actual score/progress
                # update on that alias, never a read, refresh timestamp or shop query.
                aliases = {target.id for n in nodes if isinstance(n, ast.Assign)
                           and isinstance(n.value, ast.Call) and name(n.value.func) == 'ensure_yayun'
                           for target in n.targets if isinstance(target, ast.Name)}
                if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                       and n.func.attr == 'update' and name(n.func.value) in aliases
                       and any(k.arg in ('charm_score', 'achievements') for k in n.keywords) for n in nodes):
                    writes.add('yayun')
                for kind in writes:
                    evidence = f'{path.stem}.{tree.name}:{tree.lineno}'
                    fn = getattr(module, tree.name, None)
                    roots = set(root_reads(fn)) if inspect.isfunction(fn) else set()
                    roots.discard('achievement')
                    roots.discard('yayun_achieve')
                    # These callbacks write via a plan or nested draft, not a state parameter.
                    if path.stem == 'imp_p9_equip_deep' and b'rpc_equip_mingzhui_unlock_slot' in source:
                        roots.add('equips_data')
                    if path.stem == 'p9_jianghu_world' and tree.name == '_effect':
                        roots.add('world_function')
                    if not roots:
                        extra[kind].append(evidence)
                    for root in roots:
                        links[kind][root].add(evidence)
    return links, extra


def formula_leaves():
    """Follow the reviewed player graph using services.formula.evaluate's node layout."""
    graph = growth.graphs()['player']

    @cache
    def walk(index):
        node = graph['nodes'][index]
        match node:
            case ('NameExpr', key, -1):
                return {key}
            case ('NameExpr' | 'UnaryopExpr', _, child):
                return walk(child)
            case ('BinopListExpr', *_):
                children = node[1::2]
            case ('FunctionExpr', _, *args):
                children = args
            case ('NumberExpr' | 'StringExpr', _):
                return set()
            case _:
                raise ValueError(f'未识别的公式节点 {index}')
        return set().union(*(walk(child) for child in children))

    targets = graph['targets']
    stats = set().union(*(walk(targets[k]) for k in (*growth.INTEGERS, *growth.STATS) if k != 'XIUWEI'))
    return dict(stats=sorted(stats), xiuwei=sorted(walk(targets['XIUWEI'])))


def scan_growth():
    formula = root_reads(growth.formula_inputs)
    diagnostics = root_reads(growth.source_totals)
    links, unresolved = progress_links()
    # Keep every catalog root, including new roots whose purpose is not yet tagged.
    roots = {root: dict(formula=sorted(formula[root]), diagnostics=sorted(diagnostics[root]),
                        achievement=sorted(links['achievement'][root]), yayun=sorted(links['yayun'][root]))
             for root in sorted(CATALOG.children)}
    return dict(roots=roots, counts={key: sum(bool(r[key]) for r in roots.values())
                                   for key in ('formula', 'diagnostics', 'achievement', 'yayun')},
                diagnostics_only=[key for key, r in roots.items() if r['diagnostics'] and not r['formula']],
                leaves=formula_leaves(), unresolved=unresolved)


def resource_report(tw):
    """Allow table-only checks on isolated checkouts. A corrupt archive still fails."""
    if tw_archive is not None:
        backup = Path(tw_archive.DEFAULT_BACKUP_DIR)
        tar, listing = backup / 'resources.tar', backup / 'resources.list'
        index = client.standard.INDEX
        if all(p.is_file() for p in (tar, listing, index, index.with_name('.tw_tar_index.json'))):
            with tar.open('rb') as stream:
                assets = TWResources(backup, stream)
                return scan_resources(tw, resource_paths(listing), assets=assets)
    report = scan_resources(tw, None)
    report['equip_views']['native'] = dict(skipped='缺少本地台服备份、只读索引或归档读取工具')
    return report


def audit():
    tw = TwData.load()
    catalog = RpcCatalog.load(EXPORT)
    handlers = handler_info(Registry(catalog=catalog).current, catalog)
    resources = resource_report(tw)
    skipped = resources['equip_views']['native'].get('skipped')
    active = {rpc for rpc, route in handlers.items() if route['status'] == 'implemented'}
    return dict(build=catalog.build, registered=len(handlers), resources=resources,
                scope=dict(items='指定模块静态处理分支，含辅助操作。未验证按钮可用性、奖励结算或穿戴结果',
                           ui='按控制器直接调用点计数，动态候选单列。已注册且未识别为拒返的路径仍需实测',
                           growth='根属性是源码读取证据，属性与修为的公式输入另列，未验证实际数值变化'),
                items=scan_items(tw, active), ui=dict(skipped=skipped) if skipped else scan_ui(catalog, handlers),
                growth=scan_growth(), shortcuts=shortcut_routes(handlers))


def summary(report):
    print('Client-in 静态预检', report['build'], '· 仅统计源码与归档证据，未实机验证')
    views = report['resources']['equip_views']
    native, counts = views['native'], views['counts']
    if 'skipped' in native:
        print(f"已跳过原生资源和界面扫描，{native['skipped']}。以下只核对已导出的表和源码。")
    else:
        print(f"原生资源 {native['repository']} 条，全表缺着色器外观 {counts['missing_shaders']} 件，"
              f"其中 {counts['blocked_shaders']} 件由资源检查拦截。")
        print(f"资源拦截共 {counts['resource_blocked']} 件，含缺悠游特效 {counts['blocked_model_effect']} 件，"
              f"缺踏云特效 {counts['missing_effects']} 件，缺主题场景 {counts['missing_theme']} 个。"
              f"高危可穿戴外观={counts['high_risk_wearable']}")
        colors = report['resources']['part_info']['counts']
        effects = report['resources']['replace_effects']['counts']
        print(f"特殊染色材质缺 {colors['missing_materials']} 个，未拦截 {colors['unblocked']} 个。"
              f"技能特效缺 {effects['missing_paths']} 条路径，缺模型涉及 {effects['missing_model_pairs']} 个组合，"
              f"仍可装备 {effects['unblocked']} 个组合。")
    for table in ('ride_data', 'equip_views'):
        result = report['resources'][table]
        counts = result['counts']
        if 'skipped' in native:
            print(f"{table} 共 {result['total']} 行，模型表缺行 {counts['missing_model']}")
            continue
        print(f"{table} 共 {result['total']} 行，模型表缺行 {counts['missing_model']}，"
              f"骨骼字段空 {counts['no_skeleton_field']}，清单缺文件 {counts['missing_files']}，"
              + (f"show=0 有 {counts['hidden']} 行，特殊模式 {counts['special_mode']}" if table == 'ride_data'
                 else f"特效表缺行涉及 {counts['missing_model_effect']} 行，"
                      f"未解析到模型编号 {counts['no_direct_model_reference']}（不计模型缺失）"))
    items = report['items']
    counts, groups = items['counts'], items['button_group_counts']
    print(f"物品 {items['total']}，按钮引用 {counts['with_button']}，其中 {counts['missing_button_config']} 行缺按钮配置。"
          f"按钮共 {sum(groups.values())} 组，"
          f"全部命中 {groups['handled']}，部分命中 {groups['partial']}，未命中 {groups['gap']}")
    print(f"另有 {counts['quick_only']} 行仅有快捷或使用字段。含这些物品，指定模块未命中数 / 候选数　" + '　'.join(
        f"{k} {v['gap']}/{v['total']}" for k, v in items['panels'].items()))
    ui = report['ui']
    if 'skipped' not in ui:
        print(f"界面控制器 {ui['modules']} 个，直接调用 {len(ui['calls'])} 处，去重 {ui['unique_names']} 个，"
              f"动态调用 {len(ui['unresolved'])} 处，名录遗漏 {len(ui['missing_from_catalog'])} 个。按调用点统计　" +
              '　'.join(f"{v} {ui['counts'][s]}" for s, v in STATUS.items()))
        unknown = Counter({k: v.get('unknown_rpc', 0) for k, v in ui['directories'].items()})
        print('未注册调用点最多的目录　' + '　'.join(f"{k} {n}" for k, n in unknown.most_common(8)))
    roots = report['growth']
    print(f"目录根属性 {len(roots['roots'])}，公式输入路径读取 {roots['counts']['formula']}，"
          f"成就 {roots['counts']['achievement']}，雅韵计分 {roots['counts']['yayun']}，"
          f"仅诊断出现={len(roots['diagnostics_only'])} "
          + '、'.join(roots['diagnostics_only']))
    print(f"已注册请求 {report['registered']}，批量或快捷请求 {len(report['shortcuts'])} 个。--json 查看逐项证据。")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='向标准输出写入完整 JSON')
    args = parser.parse_args()
    result = audit()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')))
    else:
        summary(result)
    if (result['resources']['equip_views']['counts']['high_risk_wearable']
            or any(r['counts'].get('unblocked') for r in result['resources'].values())):
        raise SystemExit(1)
