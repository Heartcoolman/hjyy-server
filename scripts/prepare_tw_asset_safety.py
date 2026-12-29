"""Build the TW 63.1.1.79 resource decisions offline. No client execution or writes to the archive.

python3 -B scripts/prepare_tw_asset_safety.py [--check]
Only the repository JSON is written. Review the diff and pin its SHA-256 in
asset_safety.py. The scanner never reads that JSON or calls a resource veto.
"""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from hjyy.services import outfits
from hjyy.services.tables import BUILD, unique
from hjyy.services.tw_data import TwData
from scripts import client_in_audit as audit
from scripts.inspect_tw_archive import BinTableReader, reader, standard
from scripts.preflight_client import bodies, instructions

OUTPUT = ROOT / 'data/tw_asset_safety.json'


def _eligible(catalog, no, bases):
    # owned_sources includes upgraded views and headwear but intentionally
    # does not consult the resource policy. Never derive a veto from itself.
    owned = {no: -1}
    if parent := catalog.tw.get('equip_views', no).get('update_id'):
        owned[parent] = -1
    for base in bases:
        try:
            catalog.owned_sources(base, no, owned)
        except outfits.OutfitError:
            continue
        return True
    return False


def _views(tw, aux, assets, listed):
    rows = tw.rows
    catalog = outfits.Outfits(tw)
    level = max(rows['player_exp_level'])
    bases = [dict(school=n, body_type=b, level=level) for n, s in rows['school_show'].items()
             for b in s['bodytype']]
    # face_service:356 uses a mesh-keyed white hair map, not view IDs.
    if audit._shader_issues(assets, aux['part_info_white'][1]['mesh_dict']):
        raise ValueError('unresolved white hair shader')
    hazards = defaultdict(list)
    excluded = []
    for no, row in sorted(rows['equip_views'].items()):
        parts = [row, rows['part_info'].get(no, {}), aux['part_info_earrings'].get(no, {})]
        paths = set()
        refs = {v for k in ('model', 'models_id', 'foot_duck_model', 'foot_duck_model_faster',
                            'empty_seat_model', 'follow_model', 'other_model_no', 'depth_model')
                for v in audit._leaves(row.get(k))}
        files, issues = set(), {}
        # attach_view (both states), view_effect_handler and anim_cue_handler.
        audit._view_refs(rows, aux, row, refs, files, issues)
        if row.get('theme_iworld'):
            scene = row['theme_iworld'] + '.bin'
            if scene not in listed or scene not in assets.files:
                issues['missing_theme'] = True
        for mid in refs:
            model = rows['model'].get(mid)
            if not model:
                issues['missing_model'] = True
                continue
            parts.append(model)
            paths.update(p.split(':')[0] for p in model.get('attach_effect_list', ()))
            files.update(p for k, v in model.items() if 'graph' in k or 'skeleton' in k
                         for p in audit.values(v) if isinstance(p, str) and p.endswith(('.graph', '.skeleton')))
        if files - listed or files - assets.files.keys():
            issues['missing_files'] = True
        # Collision handles are not render meshes. Optional attach_effect_list
        # roots are checked for shaders when present, independently of meshes.
        for part in parts:
            for key, field in part.items():
                if not key.startswith(('meshes', 'shaders', 'lod_mesh')) or key.endswith('_collide'):
                    continue
                for path in audit._leaves(field):
                    if not isinstance(path, str):
                        continue
                    paths.add(path)
                    if path not in assets.assets and path.removesuffix('_orig') not in assets.assets:
                        issues['missing_material' if key.startswith('shaders') else 'missing_mesh'] = True
        issues.update(audit._shader_issues(assets, paths))
        if not issues:
            continue
        if not _eligible(catalog, no, bases):
            excluded.append(no)
            continue
        for cause in issues:
            hazards[cause].append(no)
    return dict(hazards), excluded


def _special(tw, assets):
    # view_part_material_handler:191-203, column 0/1 = BEST_WHITE/BEST_BLACK.
    return sorted({(no, body, column) for no, row in tw.rows['part_info'].items()
                   for body in range(4) for pair in row.get(f'special_color_{body}', ())
                   for column, path in enumerate(pair) if path and
                   assets.assets.get(path, (None,))[0] != 'Material'})


def _school_folders(rows, effects):
    # magic_fields.with_effect.No -> effects.effect_path. Use the direct
    # hit effect only for a school without a linked E/C particle directory.
    linked, direct = defaultdict(set), defaultdict(set)
    for row in rows['magic_fields'].values():
        school = row.get('school')
        if school not in rows['school_show']:
            continue
        for fx in row.get('with_effect', ()):
            path = effects.get(fx['No'], {}).get('effect_path', '')
            if match := re.match(r'^E/C/([A-Z]+)/', path):
                linked[school].add(match[1])
        if match := re.match(r'^E/C/([A-Z]+)/', row.get('hit_effect_normal', '')):
            direct[school].add(match[1])
    folders = {}
    for school in rows['school_show']:
        folder, = linked[school] or direct[school]
        folders[school] = folder
    if len(set(folders.values())) != len(folders):
        raise ValueError('ambiguous school effect directory')
    return folders


def _replacements(rows, aux, assets):
    folders = _school_folders(rows, aux['effects'])
    groups = {(folders[r['school']], r['name']): (r['school'], r['id'])
              for r in rows['replace_effects'].values()
              if r.get('display') and r.get('name') and r['category_sub'] == 3}
    missing, models = set(), set()
    paths = set()
    for r in aux['effects'].values():
        path = r['effect_path'].split(':', 1)[0]
        parts = path.split('/')
        if len(parts) < 5 or parts[:2] != ['E', 'C']:
            continue
        pair = groups.get((parts[2], parts[3]))
        if pair and assets.assets.get(path, (None,))[0] != 'ParticleSystem':
            paths.add(path)
            missing.add(pair)
    # The original skill and its school character share the base_graph directory.
    # A row in magic_model cannot satisfy a lookup in model.
    schools = {Path(rows['model'][r['model_id']]['base_graph']).parent: n
               for n, r in rows['school_show'].items()}
    for r in aux['replace_model_effects'].values():
        target = r.get('change_model_id')
        if target is None or target in rows['model']:
            continue
        original = rows['model'][r['original_model_id']]
        school = schools[Path(original['base_graph']).parent]
        pair = groups[folders[school], r['name']]
        if pair != (school, r['id']):
            raise ValueError('replacement name/ID mismatch')
        models.add(pair)
    return dict(missing_paths=sorted(missing), missing_models=sorted(models), path_count=len(paths))


def _mount_items(archive, rows):
    # bag_new/stuff_func.activate_mount:1295-1298 compares get('No') to
    # a constant before fake_activate_mount. Do not infer this from show.
    index = json.loads(standard.INDEX.read_bytes(), object_pairs_hook=unique)
    if index['build'] != BUILD:
        raise ValueError('module index build')
    path = 'hexm/client/gui/controller/bag_new/stuff_func.py'
    module = archive.load_pyc_by_key(index['path_to_key'][path])
    method, = (body for body in bodies(module) if body.name == b'activate_mount')
    ops = [(op, arg) for _, op, arg in instructions(method)]
    excluded = set()
    for i, op in enumerate(ops):
        if op != ('LOAD_GLOBAL', 'fake_activate_mount'):
            continue
        if (ops[i-6:i-3] != [('LOAD_ATTR', 'get'), ('LOAD_CONST', 'No'), ('CALL_FUNCTION', 1)]
                or ops[i-3][0] != 'LOAD_CONST' or ops[i-2] != ('COMPARE_OP', 2)
                or ops[i-1][0] != 'POP_JUMP_IF_FALSE'):
            raise ValueError('unrecognized mount exception')
        number = ops[i-3][1]
        ride = rows['stuff_items'][number]['horse_change']
        if rows['ride_data'][ride]['stuff_no'] != number:
            raise ValueError('mount source mismatch')
        excluded.add(number)
    if not excluded:
        raise ValueError('missing fake activation branch')
    return sorted(excluded)


# ActionNode: label, optional empty field, editor coordinates, AnimName.
_ACTION = re.compile(rb'ActionNode\x00\x00\x01[^\x00]*\x00\x00\x01(?:\x00\x00\x01)?'
                     rb'-?\d+ -?\d+\x00\x00\x01([^\x00]*)\x00')
_PARTICLE = re.compile(rb'(?<![A-Za-z0-9_])E/[A-Za-z0-9_./-]+')


def _mount_ok(model, assets):
    # Ride:334-351,395-404 and SaddleHorse:34-84 load graphs and effects
    # at login even when the UI hides a mount.
    if not all(model.get(k) for k in ('meshes', 'skeleton', 'base_graph', 'char_riding_graph')):
        return False
    paths = {p for k in ('meshes', 'saddle_meshes', 'mane_meshes', 'meshes_ku')
             for p in audit._leaves(model.get(k))}
    for k, field in model.items():
        if 'effect' in k and isinstance(field, (str, tuple)):
            paths.update(p.split(':')[0] for p in audit._leaves(field))
        if 'graph' not in k and k not in ('skeleton', 'anim_list'):
            continue
        for path in audit._leaves(field):
            if path not in assets.files:
                return False
            if 'graph' not in k:
                continue
            graph = assets.read(path)
            names = _ACTION.findall(graph)
            if len(names) != graph.count(b'ActionNode\x00'):
                raise ValueError(f'unknown animation node in {path}')
            if any(name and name.decode().lower() not in assets.anims for name in names):
                return False
            paths.update(p.decode() for p in _PARTICLE.findall(graph))
    return paths <= assets.assets.keys() and not any(assets.missing_shaders(paths))


def _mounts(rows, assets, excluded):
    models = {r['model'] for no, r in rows['ride_data'].items() if no in rows['mount_stuffs']
              and r.get('stuff_no') not in excluded and _mount_ok(rows['model'].get(r['model'], {}), assets)}
    saddles = []
    for no, row in sorted(rows['saddle_items'].items()):
        paths = set(row.get('meshes', ()))
        paths.update(p.split(':')[0] for p in audit._leaves(row.get('effect_path')))
        if (row.get('graph_path') and row['graph_path'] not in assets.files
                or paths - assets.assets.keys() or any(assets.missing_shaders(paths))):
            saddles.append(no)
    return dict(models=sorted(models), unavailable_saddles=saddles, unavailable_items=excluded)


def _toys(rows, assets):
    # components.model -> model.take_graph contains a path per body.
    # stuff_func:1163-1184. Home components have a separate placement path.
    components = set()
    for item in rows['stuff_items'].values():
        pair = item.get('interact_stuff_no', ())
        button = rows['stuff_button_config'].get(item.get('click_button_config'), {})
        if (item.get('type') == 9 and len(pair) == 2 and button.get('button1_function') == 59
                and not item.get('home_component_id') and not item.get('random_interact_stuff_no')):
            components.add(pair[0])
    components.update(no for action in rows['action_infos'].values()
                      for no in action.get('create_interact_stuff', ()))
    # com_change can switch state_id without changing stuff_id. Inspect every
    # state of the component, including those absent from the item index.
    models = {r['model'] for r in rows['components'].values() if r['stuff_id'] in components and r.get('model')}
    return sorted(mid for mid in models if mid not in rows['model'] or
                  any(path not in assets.files for path in audit._leaves(rows['model'][mid].get('take_graph'))))


def _lookups(rows, table):
    """Project the other formerly handwritten wardrobe and interaction links."""
    # face_part:237-250 reads the plan counts and currency/price together.
    coefficient = table('hotface_coefficient')[1]
    makeup = {key: coefficient[key] for key in ('free_makeup', 'makeup_limit', 'unlock_makeup_money')}
    default_makeup = {}
    for version in (2, 3):
        defaults = [{k for k, r in table(f'{gender}_makeup_data{version}').items() if not r.get('unlock_id')}
                    for gender in ('female', 'male', 'girl', 'boy')]
        default_makeup[version] = sorted(set.intersection(*defaults))
    wardrobe = {n: [r['view_no'], r['mount_no'], r.get('harness_no'), r.get('effect_no'), r['award_no']]
                for n, r in table('cloth_jxhf').items()}
    transitions = {}
    for r in table('view_transition').values():
        accessories, = r['unlock_accessory']
        for target in r['change_to']:
            transitions[target] = [r['unlock_clothes'], accessories, r['unlock_riding']]
    books = {n: [r['festival_id'], r.get('reward', ()), []] for n, r in table('collection_book_conf').items()}
    for no, r in sorted(table('collection_item_conf').items()):
        books[r['collection_id']][2].append(no)
    actions = {}
    for no, r in table('npc_action_infos').items():
        if not (r.get('start_node') and r.get('end_node') and r.get('duration_limit')):
            continue
        icon = r.get('action_ui_icon', '').removesuffix('.png')
        target, = (key for key, act in rows['action_infos'].items() if act.get('if_couple')
                   and act.get('couple_accept') and (icon and act.get('icon_name') == icon
                   or act.get('action_name') == r['start_node']))
        nodes = [r[k] for k in ('start_node', 'idle_node', 'move_node', 'end_node') if r.get(k)]
        actions[no] = [target, r['duration_limit'], nodes, r['near_distance']]
    # The supported Tianxiang scroll fragments come from 江湖纪事.
    # Resolve the acquisition category from stuff_source.access_name.
    dungeon_sources = sorted(n for n, r in table('stuff_source').items() if r.get('access_name') == '江湖纪事')
    return dict(makeup=makeup, default_makeup=default_makeup, wardrobe=wardrobe, transitions=transitions,
                books=books, actions=actions, dungeon_sources=dungeon_sources)


def generate():
    tw = TwData.load()
    index = json.loads(standard.INDEX.with_name('tables_index.json').read_bytes(), object_pairs_hook=unique)
    if index['build'] != BUILD:
        raise ValueError('table index build')
    with reader() as archive, archive.tar_path.open('rb') as stream:
        binary = BinTableReader(archive)

        def table(name):
            source = index['tables'][name]
            found = binary.read_table(name)
            rows = dict(found['rows'])
            if len(rows) != source['row_count'] or found['source_ref'] != source['source_ref']:
                raise ValueError(f'unexpected table {name}')
            return rows

        aux = {name: table(name) for name in ('model_effect', 'effects', 'part_info_white',
                                              'part_info_earrings', 'replace_model_effects')}
        excluded = _mount_items(archive, tw.rows)
        lookups = _lookups(tw.rows, table)
        assets = audit.TWResources(archive.backup_dir, stream)
        listed = audit.resource_paths(archive.backup_dir / 'resources.list')
        views, ineligible = _views(tw, aux, assets, listed)
        data = dict(build=BUILD, repository=len(assets.assets), views=views, ineligible=ineligible,
                    special=_special(tw, assets), replacements=_replacements(tw.rows, aux, assets),
                    mounts=_mounts(tw.rows, assets, excluded), toys=_toys(tw.rows, assets), lookups=lookups)
    # JSON object keys become strings. Normalize before sorting so numeric
    # keys such as suit 10 are hashed in the same order as at load time.
    data = json.loads(json.dumps(data))
    payload = json.dumps(data, sort_keys=True, separators=(',', ':')).encode()
    data['sha256'] = sha256(payload).hexdigest()
    return (json.dumps(data, sort_keys=True, indent=2) + '\n').encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    if OUTPUT.resolve() != OUTPUT:
        parser.error('redirected asset safety file')
    raw = generate()
    if args.check:
        if OUTPUT.read_bytes() != raw:
            parser.error('asset safety file differs from the archive')
    else:
        OUTPUT.write_bytes(raw)
    print(BUILD, sha256(raw).hexdigest(), OUTPUT)


if __name__ == '__main__':
    main()
