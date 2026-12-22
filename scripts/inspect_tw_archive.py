"""Static inventory of TW property declarations and selected gameplay readers.

Uses only the supplied module reader and its existing in-memory instruction API.
Run under a read-only sandbox. A report, if requested, goes to stdout.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import inspect_tw_properties as standard

sys.path.insert(0, str(standard.RESEARCH / 'tools'))
try:
    import pyc_tool
    import tw_archive
    from export_tw_tables import BinTableReader, eval_pyc_table_module
finally:
    sys.path.pop(0)

BAG = 'hexm/client/gui/controller/bag_new/'
CLIENT = 'hexm/client/'
PROPERTIES = standard.PROPERTIES
TOPICS = frozenset((
    'No', 'ID', 'index', 'wc', 'wrap_count', 'wrap_size', 'count', 'capacity',
    'normal_stuffs_data', 'task_stuffs_data', 'equip_views', 'dress_views', 'dress_pos',
    'tasks_data', 'tasks_finish_map', 'current_task_id', 'finish_enter_trap',
    'task_trap_id', 'rpc_change_current_task', 'rpc_use_stuff',
    'query_player_info', 'chat_rpc_receive_chat_message',
))
REVIEW = (
    PROPERTIES, BAG, 'hexm/common/container/',
    *(CLIENT + 'service/' + d + '/' for d in
      ('chat', 'equip', 'stuff', 'task', 'wanfa', 'playersetting')),
    *(CLIENT + 'net/entities/avatar_members/imp_' + d + '.py' for d in
      ('chat', 'tasks', 'stuffs', 'equip', 'equip_views', 'player_setting')),
    CLIENT + 'net/entities/avatar.py', CLIENT + 'net/entities/player_avatar.py',
    CLIENT + 'net/entities/npc.py', 'hexm/common/consts/stuff_consts.py',
    'hexm/common/consts/task_const.py', 'hexm/common/consts/team.py',
)


def reader():
    """Refuse a missing or stale cache instead of asking the reader to build one."""
    backup = Path(tw_archive.DEFAULT_BACKUP_DIR)
    path = backup / 'resources.tar'
    cache = standard.INDEX.with_name('.tw_tar_index.json')
    if cache.resolve() != cache or path.resolve() != path:
        raise ValueError('redirected source')
    stat = path.stat()
    doc = json.loads(cache.read_bytes())
    if (doc.get('tar_path') != str(path)
            or doc.get('fingerprint') != dict(size=stat.st_size, mtime_ns=stat.st_mtime_ns)
            or not doc.get('entries') or not doc.get('named_entries')):
        raise ValueError('a verified, current archive index is required')
    return tw_archive.TWArchive(backup, cache)


def _has_bindings(code):
    names = {v.data for v in code.names if isinstance(v, pyc_tool.Py2Str)}
    return (b'Property' in names and b'common.classutils' in names
            or b'property_define' in names and b'hexm.common' in names)


def _flag_expr(ops, bindings):
    """Recognize a symbolic OR of Property flags. Do not evaluate Python expressions."""
    stack = []
    for ins in ops:
        if ins.op in (101, 116) and ins.arg == 'Property':
            stack.append(None)
        elif ins.op in (101, 116) and ins.arg in bindings:
            stack.append(bindings[ins.arg])
        elif ins.op == 106 and stack and stack[-1] is None and ins.arg.isupper():
            stack[-1] = (ins.arg,)
        elif ins.op == 66 and len(stack) > 1 and stack[-1] and stack[-2]:
            right = stack.pop()
            stack[-1] += right
        else:
            return None
    return stack[0] if len(stack) == 1 else None


def _details(code, declarations, bindings=None, scope='<module>'):
    """Attach direct symbolic annotations without exposing arbitrary constants."""
    aliases = dict(bindings or {})
    ops = list(standard._instructions(code))
    start = 0
    for i, ins in enumerate(ops):
        if ins.op == 100 and isinstance(ins.arg, pyc_tool.Py2Code):
            name = ins.arg.name.decode()
            sub = name if scope == '<module>' else scope + '.' + name
            if sub in declarations or any(key.startswith(sub + '.') for key in declarations):
                _details(ins.arg, declarations, aliases, sub)
        if ins.op == 90:
            flags = _flag_expr(ops[start:i], aliases)
            if flags:
                aliases[ins.arg] = flags
            else:
                aliases.pop(ins.arg, None)
        if ins.op in (1, 90, 91, 97, 98):
            start = i + 1
        if ins.op != 101 or ins.arg != 'Property':
            continue
        row = declarations.get(scope, {}).get(ins.offset)
        if row is None or row['nargs'] != 3:
            continue
        j = i + 2
        if ops[j].op in (101, 116):
            field = [ops[j].arg]
            j += 1
            while ops[j].op == 106:
                field.append(ops[j].arg)
                j += 1
            row['type_symbol'] = '.'.join(field)
        elif ops[j].op == 100:
            j += 1
        else:
            continue
        end = next(k for k in range(j, len(ops)) if ops[k].op == 131)
        flags = _flag_expr(ops[j:end], aliases)
        if flags:
            row['flags'] = list(flags)


def inspect(path, code):
    if not isinstance(code, pyc_tool.Py2Code) or code.name != b'<module>':
        return dict(status='invalid_module')
    if standard._path_mismatches(code, path.encode()):
        return dict(status='source_mismatch')
    if not path.startswith(REVIEW) and not _has_bindings(code):
        return dict(status='indexed')
    normalized = pyc_tool.convert_code_to_std27(code)
    result = defaultdict(list)
    standard._walk(normalized, TOPICS if path.startswith(REVIEW) else set(), result)
    result.pop('objects', None)
    positions = defaultdict(dict)
    for row in result.get('declarations', ()):
        positions[row['scope']][row['offset']] = row
    if positions:
        _details(normalized, positions)
    return dict(result, status='parsed')


def inventory(*, full=True):
    paths = standard.module_paths()
    counts = Counter()
    included, rejected = {}, {}
    totals = Counter()
    with reader() as source:
        for path in paths:
            if not full and not path.startswith(REVIEW):
                continue
            try:
                row = inspect(path, source.load_module_code(path))
            except (ValueError, TypeError, OSError, IndexError, KeyError, AttributeError,
                    RecursionError, OverflowError) as exc:
                row = dict(status=type(exc).__name__)
            status = row['status']
            counts[status] += 1
            if status == 'parsed':
                included[path] = row
                for key in ('group_calls', 'references', 'declarations', 'unresolved_calls'):
                    totals[key] += len(row.get(key, ()))
                totals['with_flags'] += sum('flags' in d for d in row.get('declarations', ()))
                totals['property_modules'] += int(path.startswith(PROPERTIES))
                totals['property_declarations'] += (
                    len(row.get('declarations', ())) if path.startswith(PROPERTIES) else 0)
                totals['bag_ui_modules'] += int(path.startswith(BAG))
            elif status != 'indexed':
                rejected[path] = status
    totals.update(indexed_paths=len(paths), visited=sum(counts.values()), rejected=len(rejected))
    complete = (totals['property_modules'] == sum(p.startswith(PROPERTIES) for p in paths)
                and totals['bag_ui_modules'] == sum(p.startswith(BAG) for p in paths)
                and not any(path.startswith(REVIEW) for path in rejected))
    return dict(build=standard.BUILD, status='server-only draft', full=full,
                reviewed_paths_complete=complete, summary=dict(totals), sources=dict(counts),
                rejected=rejected, modules=included)


def social_contract():
    """Collect indirect friend RPCs and tables read when opening a player card."""
    path = CLIENT + 'service/friend/friend_service.py'
    with reader() as source:
        module = pyc_tool.convert_code_to_std27(source.load_module_code(path))
        tables = BinTableReader(source)
        table = tables.read_table('friends')
        # CommonPopPlayerInfo:2229 -> JingmaiService:82-94,274 checks
        # the viewer's own plan before deciding which actions to display.
        graph = tables.read_table('jingmai_graph')
        plans = tables.read_table('jingmai_data')
        ids = {row['jingmai_plan_id'] for _, row in graph['rows']}
        if (not ids or ids != {k for k, _ in plans['rows']}
                or any(k != row['jingmai_id'] for k, row in plans['rows'])):
            raise ValueError('unverified jingmai plans')
    cls, = (c for c in module.consts if getattr(c, 'name', None) == b'FriendService')
    calls, forward = {}, None
    for method in cls.consts:
        if not isinstance(method, pyc_tool.Py2Code):
            continue
        ops = list(standard._instructions(method))
        for i, op in enumerate(ops):
            if method.name == b'call_server_with_hostnum' and op.arg == 'call_server':
                # G.net.call_server(rpc_name, pid, hostnum) drops the local from_s.
                if [(o.op, o.arg) for o in ops[i-2:i+5]] == [
                    (116, 'G'), (106, 'net'), (106, 'call_server'),
                    (124, 1), (124, 2), (124, 3), (131, 3)
                ]:
                    forward = op.line
            if op.op != 106 or op.arg != 'call_server_with_hostnum':
                continue
            if ([o.op for o in ops[i-1:i+6]] != [124, 106, 100, 124, 124, 124, 131]
                    or ops[i-1].arg != 0 or ops[i+5].arg != 4
                    or [method.varnames[o.arg].data for o in ops[i+2:i+5]]
                    != [b'pid', b'hostnum', b'from_s']):
                raise ValueError('unresolved friend call')
            calls[ops[i+1].arg] = dict(scope=method.name.decode(), line=op.line)
    if not forward or not calls or module.filename.decode() != path:
        raise ValueError('unverified friend RPC wrapper')
    fields = ('blacklist_limit', 'contact_limit', 'stranger_send_message_lv_limit',
              'stranger_send_message_cd', 'outline_send_message_cd')
    row = dict(table['rows'])[1]
    return dict(build=standard.BUILD, module=path, forward_line=forward, c2s=calls,
                jingmai=dict(plans=sorted(ids), sources=[plans['source_ref'], graph['source_ref']]),
                source=table['source_ref'], friends_1={k: row[k] for k in fields})


def stack_contract():
    """Review the list comprehension omitted by the direct-call catalog."""
    path = CLIENT + 'service/stuff/stuff_service.py'
    with reader() as source:
        module = pyc_tool.convert_code_to_std27(source.load_module_code(path))
    cls, = (c for c in module.consts if getattr(c, 'name', None) == b'StuffService')
    fn, = (c for c in cls.consts if getattr(c, 'name', None) == b'force_wrap_stuff')
    code = list(standard._instructions(fn))
    call, = (o for o in code if o.arg == 'call_server')
    line = [(o.op, o.arg) for o in code if o.line == call.line]
    if (module.filename.decode() != path or call.line != 1468
            or [v.data for v in fn.varnames] != [b'self', b'ID', b'itm', b'items', b'it']
            or line != [
                (116, 'G'), (106, 'net'), (106, 'call_server'), (100, 'rpc_force_wrap_stuffs'),
                (103, 0), (124, 3), (68, None), (93, 15), (125, 4), (124, 4), (106, 'ID'),
                (94, 2), (113, 62), (131, 2), (1, None), (100, None), (83, None)]):
        raise ValueError('unverified list-comprehension RPC')
    return dict(build=standard.BUILD, module=path, scope=cls.name.decode() + '.' + fn.name.decode(),
                line=call.line, method=line[3][1], n_pos=line[13][1] - 1, n_kw=0, item=line[10][1])


def item_setting_contract():
    """Trace the four static UI wrappers into the dynamic avatar.server getattr."""
    path = CLIENT + 'service/playersetting/player_setting_service.py'
    panel = CLIENT + 'gui/controller/bag/auto_food_setting.py'
    subtype = CLIENT + 'data/stuff_subtype_map.py'

    def require(condition):
        if not condition:
            raise ValueError('unverified TW item setting call')

    def child(code, name):
        result, = (c for c in code.consts if getattr(c, 'name', None) == name.encode())
        return result

    def ops(code, *lines):
        return [(o.op, o.arg) for o in standard._instructions(code)
                if not lines or o.line in lines]

    def constant(code, name):
        stream = list(standard._instructions(code))
        i, = (i for i, o in enumerate(stream) if o.op == 90 and o.arg == name)
        value = stream[i-1]
        require(value.op == 100)
        n = code.consts[struct.unpack_from('<H', code.code, value.offset+1)[0]]
        require(type(n) is int)
        return n

    with reader() as source:
        def load(file):
            mod = pyc_tool.convert_code_to_std27(source.load_module_code(file))
            require(mod.filename.decode() == file)
            return mod

        cls = child(load(path), 'PlayerSettingService')
        gui = load(panel)
        stuff = load('hexm/common/consts/stuff_consts.py')
        size = constant(load('hexm/common/consts/player_setting_consts.py'), 'STUFF_AUTO_USE_SIZE')
        key = json.loads(standard.INDEX.read_bytes())['path_to_key'][subtype]
        table = eval_pyc_table_module(source.load_module_code(subtype), 'stuff_subtype_map', key)
        normal = constant(stuff, 'Normal_Stuff_Type')
        lists = dict(table['rows'])[normal]['stuff_no_list']

    require(ops(child(cls, '_get_main_avatar')) == [
        (116, 'G'), (106, 'net'), (106, 'entitym'), (106, 'avatar'), (83, None)])
    forward = child(cls, 'set_stuff_setting')
    args = [v.data.decode() for v in forward.varnames[:forward.argcount]]
    require(args == ['self', 'firsttype', 'subtype', 'is_auto', 'rat', 'stuff_list'])
    require(ops(forward, 80, 84, 86) == [
        (124, 0), (106, '_get_main_avatar'), (131, 0), (125, 6),
        (100, 'rpc_set_%s'), (124, 0), (106, 'stuff_subtype_names'),
        (124, 1), (25, None), (124, 2), (25, None), (22, None), (125, 7),
        (116, 'getattr'), (124, 6), (106, 'server'), (124, 7), (131, 2),
        (124, 3), (124, 4), (124, 5), (131, 3), (125, 8), (100, None), (83, None)])
    recruit = child(cls, 'set_recruit_setting')
    require(recruit.argcount == 5 and ops(recruit) == [
        (124, 0), (106, 'set_stuff_setting'), (116, 'stuff_consts'), (106, 'Normal_Stuff_Type'),
        (124, 1), (124, 2), (124, 3), (124, 4), (131, 5), (1, None), (100, None), (83, None)])
    # Only the four UI callers with three forwarded arguments. The same dict
    # also holds elite_chef and anqi, which have different protocols.
    require(ops(cls, 15, 16) == [(105, 2), (105, 5)])
    require(ops(cls, 21)[-3:] == [(101, 'stuff_consts'), (106, 'Normal_Stuff_Type'), (54, None)]
            and ops(cls, 24)[-1] == (90, 'stuff_subtype_names'))
    calls = {}
    for i, line in enumerate((17, 18, 19, 20)):
        mapping = ops(cls, line)
        suffix, symbol = mapping[0][1], mapping[2][1]
        require(mapping == [(100, suffix), (101, 'stuff_consts'), (106, symbol), (54, None)])
        wrapper = child(cls, 'set_' + suffix)
        require(wrapper.argcount == 4 and ops(wrapper) == [
            (124, 0), (106, 'set_recruit_setting'), (116, 'stuff_consts'), (106, symbol),
            (124, 1), (124, 2), (124, 3), (131, 4), (1, None), (100, None), (83, None)])
        ui = child(gui, 'AutoMedicineSettingData' if i >= 2 else 'AutoFoodSettingData')
        setter = child(ui, 'set_mp_config' if i % 2 else 'set_hp_config')
        require(setter.argcount == 4 and ops(setter) == [
            (100, None), (100, None), (108, 'hexm.client'), (109, 'G'), (125, 4), (1, None),
            (124, 4), (106, 'service'), (106, 'player_setting'), (106, wrapper.name.decode()),
            (124, 1), (124, 2), (124, 3), (131, 3), (83, None)])
        kind = constant(stuff, symbol)
        line_no, = (o.line for o in standard._instructions(setter) if o.op == 131)
        row = dict(prefix=suffix, subtype=kind, map_line=line, wrapper=wrapper.name.decode(),
                   ui_scope=ui.name.decode() + '.' + setter.name.decode(),
                   ui_line=line_no)
        if i >= 2:
            row['medicine'] = sorted(lists[kind])
        calls['rpc_set_' + suffix] = row
    require(len(calls) == 4 and size == 4)
    return dict(build=standard.BUILD, module=path, panel=panel, scope='PlayerSettingService',
                format_line=84, call_line=86, args=args[3:], n_pos=len(args[3:]), n_kw=0,
                firsttype=normal, slots=size, c2s=calls, subtype_source=table['source_ref'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review', action='store_true', help='Limit the scan to reviewed groups')
    parser.add_argument('--json', action='store_true', help='Print locations and symbols to stdout')
    parser.add_argument('--social', action='store_true', help='Export social RPC and table evidence')
    parser.add_argument('--stack', action='store_true', help='Export the item ID list RPC evidence')
    parser.add_argument('--item-settings', action='store_true', help='Export item setting RPCs')
    args = parser.parse_args()
    if args.social or args.stack or args.item_settings:
        if args.item_settings:
            doc = item_setting_contract()
        else:
            doc = social_contract() if args.social else stack_contract()
        print(json.dumps(doc, sort_keys=True, separators=(',', ':')))
        return 0
    result = inventory(full=not args.review)
    if not args.json:
        del result['modules'], result['rejected']
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(',', ':')))
    return 0 if result['reviewed_paths_complete'] else 1


if __name__ == '__main__':
    sys.exit(main())
