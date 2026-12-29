"""Read-only TW 63.1.1.79 bag, usable-item and rank contract audit."""
import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from hjyy.services import consumables, item_routing, outfits, recovery, xiuwei_rank
from hjyy.services.task_items import NORMAL_BAG
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG
from hjyy.sync.schema import View


def client_tabs():
    """Extract literal branches of stuff_consts.get_bag_name_by_type without executing it."""
    from scripts.inspect_tw_archive import pyc_tool, reader, standard

    path = 'hexm/common/consts/stuff_consts.py'
    key = json.loads(standard.INDEX.read_bytes())['path_to_key'][path]
    with reader() as source:
        module = source.load_pyc_by_key(key)
    if module.filename.decode() != path:
        raise ValueError('wrong stuff_consts module')
    values = {}
    ops = pyc_tool.decode_instructions(module.code)
    for (_, _, op, value, _), (_, _, target, name, _) in zip(ops, ops[1:]):
        if op == 'LOAD_CONST' and target == 'STORE_NAME':
            item = module.consts[value]
            values[module.names[name].data] = item.data.decode() if isinstance(item, pyc_tool.Py2Str) else item
    func, = [c for c in module.consts if isinstance(c, pyc_tool.Py2Code)
             and c.name == b'get_bag_name_by_type']
    tabs, branch = {}, []
    for _, _, opcode, arg, _ in pyc_tool.decode_instructions(func.code):
        if opcode == 'LOAD_GLOBAL':
            branch.append(values[func.names[arg].data])
        elif opcode == 'RETURN_VALUE' and branch:
            *types, root = branch
            if not types or type(root) is not str or not all(type(t) is int for t in types):
                raise ValueError('unsupported bag dispatch shape')
            tabs.update(dict.fromkeys(types, root))
            branch.clear()
    if tabs.get(3) != NORMAL_BAG or tabs.get(3154) != 'renwuzhi_stuffs_data':
        raise ValueError('incomplete bag dispatch')
    return tabs


def direct_writes(src):
    """Find direct grants or stack construction via a normal bag subscript or local alias."""
    def normal(node):
        return (isinstance(node, ast.Name) and node.id == 'NORMAL_BAG'
                or isinstance(node, ast.Constant) and node.value == NORMAL_BAG)

    def bag(node):
        return (isinstance(node, ast.Subscript) and normal(node.slice)
                or isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('get', 'setdefault') and node.args and normal(node.args[0]))

    for path in src.rglob('*.py'):
        module = ast.parse(path.read_bytes())
        for body in ast.walk(module):
            if not isinstance(body, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            aliases = {t.id for assignment in ast.walk(body)
                       if isinstance(assignment, ast.Assign) and bag(assignment.value)
                       for t in assignment.targets if isinstance(t, ast.Name)}
            for node in ast.walk(body):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    fn = node.func
                    if (fn.attr == 'grant' and isinstance(fn.value, ast.Name)
                            and fn.value.id == '_Items' and path.name != 'item_routing.py'):
                        yield f'{path.relative_to(src)}:{node.lineno}: _Items.grant'
                if not isinstance(node, ast.Assign):
                    continue
                for target in node.targets:
                    if not isinstance(target, ast.Subscript):
                        continue
                    obj = target.value
                    if (bag(obj) or isinstance(obj, ast.Name) and obj.id in aliases):
                        val = node.value
                        if (isinstance(val, ast.Dict) and any(isinstance(k, ast.Constant)
                                and k.value == 'No' for k in val.keys)
                                or isinstance(val, ast.Call) and any(k.arg == 'No' for k in val.keywords)):
                            yield f'{path.relative_to(src)}:{target.lineno}: direct stack'


def audit(tw, *, detail=False):
    tabs = client_tabs()
    # gameplay/training.add_item exclusively serves the M0 items fixture.
    # services/console routes every catalog grant through NormalItems instead.
    writes = list(direct_writes(ROOT / 'src/hjyy'))
    violations = [w for w in writes if not w.startswith('gameplay/training.py:')]
    by_root, items, buttons, functions, view_gaps = Counter(), Counter(), Counter(), Counter(), []
    groups = Counter()
    for no, row in tw.rows['stuff_items'].items():
        route = tw.get('stuff_item_no_to_type', no)
        root = item_routing.destination(tw, no)
        expected = tabs.get(route.get('stuff_type'))
        # 320000 is the experience placeholder (type 3), not a type 32 book.
        if no == 320000 and row['type'] == 3:
            expected = NORMAL_BAG
        if root != expected or route['stuff_no'] != no:
            violations.append(f'{no}: {root} != {expected}')
        by_root[root] += 1
        if row.get('level_require', 1) > 129:
            continue
        button = tw.rows['stuff_button_config'].get(row.get('click_button_config'), {})
        action = button.get('button1_function')
        if not (row.get('use_func') or row.get('fast_use_flag')
                or button.get('button1_words') in ('使用', '激活')):
            continue
        items[row.get('type'), row.get('subtype'), row.get('use_func')] += 1
        buttons[str(action)] += 1
        if 'use_func' in row:
            functions[str(row['use_func'])] += 1
        if row.get('horse_change'):
            groups['mount'] += 1
        elif row.get('item_box') or row.get('related_box_num'):
            groups['box'] += 1
        elif row.get('type') == 2 and row.get('subtype') in outfits.ITEM_SUBTYPES:
            views = {v for k in ('shape_meshes_list', 'meshes_list') for _, v in row.get(k, ())}
            if row.get('meshes'):
                views.add(row['meshes'])
            if not views.intersection(tw.rows['equip_views']):
                view_gaps.append(no)
            groups['fashion'] += 1
        elif recovery.supports(tw, row):
            groups['recovery'] += 1
        else:
            groups[consumables.playtest_kind(row) or 'other'] += 1
    for root in item_routing.GRANT_BAGS:
        rule = CATALOG.children.get(root)
        if (rule is None or not rule.allows(View.STORE) or not rule.allows(View.OWNER)
                or rule.allows(View.OBSERVER)):
            violations.append(f'{root}: invalid grant visibility')

    boards, board_names = Counter(), {}
    for name, row in tw.rows['rank_name_to_config'].items():
        scope = 'local' if row['hostnum_type'] == 0 else 'other'
        try:
            xiuwei_rank._board(tw, name)
            status = 'ranked'
        except xiuwei_rank.Rejected as exc:
            if exc.reason != 'unavailable_board':
                violations.append(f'{name}: {exc.reason}')
            status = 'closed'
        boards[f'{scope}_{status}'] += 1
        board_names[name] = (scope, status)
    result = dict(boards=boards, routes=by_root, blocked_grants=sum(
        count for name, count in by_root.items() if name not in item_routing.GRANT_BAGS),
        items=dict(total=sum(by_root.values()), candidates=sum(items.values()),
                   groups=groups, use_func=functions, combinations=len(items), missing_view=view_gaps),
        violations=violations)
    if detail:
        result.update(direct_writes=writes, board_names=board_names, button1_function=buttons,
                      item_groups=[dict(type=t, subtype=st, use_func=f, count=n)
                                   for (t, st, f), n in items.most_common()])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--detail', action='store_true')
    report = audit(TwData.load(), detail=parser.parse_args().detail)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(bool(report['violations']))
