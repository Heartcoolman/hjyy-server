"""Read-only Client-in preflight for the local TW 63.1.1.79 export.

Run python3 -B scripts/client_in_audit.py [--json]. No client execution, network,
save, generated report or new archive cache. A static route is a review lead,
not evidence of successful settlement, visibility or a playable feature.
"""
import argparse
import ast
from collections import Counter, defaultdict
from functools import cache, partial
from importlib import import_module
import inspect
import json
from pathlib import Path
import sys
import textwrap

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import FROZEN_OWNER
from hjyy.entities.avatar_members.imp_outfits import permanent_mount
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import b1_bag_daily, consumables, growth, item_routing, mounts, outfits, recovery, title
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import CATALOG
from scripts import preflight_client as client
from scripts.inspect_tw_archive import BinTableReader, tw_archive
from scripts.preflight_server import accesses, name

UI = 'hexm/client/gui/controller/'
STATUS = {'implemented': '已实装（静态路由）', 'p13_frozen_fallback': '冻结拒返',
          'fixed_stub': '固定拒返桩', 'unknown_rpc': '未注册'}
SHORTCUTS = ('multi', 'quick', 'batch', 'onekey')


def resource_paths(path):
    # Only explicit, named files can be checked. Mesh handles and icon IDs
    # cannot be compared with the hashed entries in resources.list.
    found = set()
    with path.open(encoding='utf8') as stream:
        for line in stream:
            line = line.strip()
            if line.endswith(('.skeleton', '.graph')):
                found.add(line.removeprefix('LocalData/Patch/').removeprefix('LocalData/Package/'))
    if not all(any(f.endswith(ext) for f in found) for ext in ('.skeleton', '.graph')):
        raise ValueError('resources.list 缺少可核对的骨骼或动画图路径')
    return found


def values(value):
    return value if isinstance(value, (tuple, list)) else (value,)


def scan_resources(tw, files):
    """ride_data.model and equip_views.accessory_id -> attach_info -> model."""
    tables = tw.rows
    # HD/bin_table/index125#88 is indexed but not part of the runtime lock.
    # Read the entire auxiliary table in memory, never supplement TwData.
    effects = tables.get('model_effect')
    if effects is None:
        with client.reader() as archive:
            effects = dict(BinTableReader(archive).read_table('model_effect')['rows'])
    report = {}
    for table in ('ride_data', 'equip_views'):
        rides = table == 'ride_data'
        findings = []
        unresolved = []
        counts = Counter(missing_files=0, no_model=0, missing_model=0, no_skeleton_field=0,
                         missing_model_effect=0, missing_attachment=0)
        for no, row in sorted(tables[table].items()):
            issues = {}
            files_seen = set()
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
            elif row.get('accessory_id'):
                # The misspelling accesscory_model_id is in the original table.
                attach = tables['attach_info'].get(row['accessory_id'])
                if not attach:
                    issues['missing_attachment'] = row['accessory_id']
                else:
                    refs.update(v for key in ('accesscory_model_id', 'body_type_accesscory_model_id')
                                for v in values(attach.get(key)) if v)
                    if not refs:
                        issues['no_model'] = True
            if not rides:
                effect_ids = {v for key in ('model_effect_id', *(f'model_effect_id_{i}' for i in range(4)))
                              for v in values(row.get(key)) if v}
                for effect_id in sorted(effect_ids):
                    effect = effects.get(effect_id)
                    if not effect:
                        issues.setdefault('missing_model_effect', []).append(effect_id)
                        continue
                    refs.update(effect[k] for k in ('model_id', 'zs_model_id') if effect.get(k))
                    if effect.get('trigger_graph'):
                        files_seen.add(effect['trigger_graph'])
                if not refs:
                    unresolved.append(no)
            for mid in sorted(refs):
                model = tables['model'].get(mid)
                if not model:
                    issues.setdefault('missing_model', []).append(mid)
                    continue
                if not model.get('skeleton'):
                    issues.setdefault('no_skeleton_field', []).append(mid)
                for key, field in model.items():
                    if 'graph' in key or 'skeleton' in key:
                        files_seen.update(v for v in values(field)
                                          if isinstance(v, str) and v.endswith(('.skeleton', '.graph')))
            if files_seen:
                counts['checked_files_rows'] += 1
            if missing := sorted(files_seen - files):
                issues['missing_files'] = missing
            if issues:
                counts.update(issues.keys())
                findings.append(dict(no=no, name=row.get('name') or row.get('view_name'),
                                     models=sorted(refs), **issues))
        counts['no_direct_model_reference'] = len(unresolved)
        report[table] = dict(total=len(tables[table]), counts=counts, findings=findings,
                             no_direct_model_reference=unresolved)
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
                               handlers=Counter(), gaps=[], example=[no, row['name']], panels=[])
        group = groups[key]
        handlers = list(routes(no, row, button))
        group['count'] += 1
        group['handlers'].update(handlers)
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


def handler_info(snapshot):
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


def audit():
    tw = TwData.load()
    catalog = RpcCatalog.load(EXPORT)
    handlers = handler_info(Registry(catalog=catalog).current)
    files = resource_paths(Path(tw_archive.DEFAULT_BACKUP_DIR) / 'resources.list')
    active = {rpc for rpc, route in handlers.items() if route['status'] == 'implemented'}
    return dict(build=catalog.build, registered=len(handlers), resources=scan_resources(tw, files),
                scope=dict(items='指定模块静态处理分支，含辅助操作。未验证按钮可用性、奖励结算或穿戴结果',
                           ui='按控制器直接调用点计数，动态候选单列。已注册且未识别为拒返的路径仍需实测',
                           growth='根属性是源码读取证据，属性与修为的公式输入另列，未验证实际数值变化'),
                items=scan_items(tw, active), ui=scan_ui(catalog, handlers),
                growth=scan_growth(), shortcuts=shortcut_routes(handlers))


def summary(report):
    print('Client-in 静态预检', report['build'], '· 仅统计源码与归档证据，未实机验证')
    for table, result in report['resources'].items():
        counts = result['counts']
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
    print(f"界面控制器 {ui['modules']} 个，直接调用 {len(ui['calls'])} 处，去重 {ui['unique_names']} 个，"
          f"动态调用 {len(ui['unresolved'])} 处，名录遗漏 {len(ui['missing_from_catalog'])} 个。按调用点统计　" +
          '　'.join(f"{v} {ui['counts'][s]}" for s, v in STATUS.items()))
    print('未注册调用点最多的目录　' + '　'.join(
        f"{k} {v['unknown_rpc']}" for k, v in sorted(ui['directories'].items(),
                                                  key=lambda item: -item[1]['unknown_rpc'])[:8]))
    roots = report['growth']
    print(f"目录根属性 {len(roots['roots'])}，公式输入路径读取 {roots['counts']['formula']}，"
          f"成就 {roots['counts']['achievement']}，雅韵计分 {roots['counts']['yayun']}，仅诊断出现　"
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
