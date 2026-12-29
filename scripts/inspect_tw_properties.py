"""Inventory indexed TW property modules and supplied standard Python 2.7 bodies."""
import argparse
from collections import Counter
import json
from pathlib import Path
import struct
import sys
from typing import NamedTuple


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT.parent / 'hjyy-server-research'
INDEX = RESEARCH / 'exported_tw_data/tw_module_index.json'
STANDARD = RESEARCH / 'decoded/std27_pyc'
REPORT = ROOT / 'runtime' / 'HJYY-Dev/checks/tw-live/property-inventory.json'
PROPERTIES = 'hexm/common/property_define/'
BUILD = '63.1.1.79'

# Import the existing standard marshal reader, never a module from the input directory.
_old_no_cache = sys.dont_write_bytecode
sys.dont_write_bytecode = True
sys.path.insert(0, str(RESEARCH / 'tools'))
try:
    from pyc_tool import Marshal2Reader, Py2Code, Py2Str, Py2Unicode
finally:
    sys.path.pop(0)
    sys.dont_write_bytecode = _old_no_cache


# Search locations only. Observed declarations and group calls come from instructions.
TOPICS = {
    'tasks': ('net/entities/avatar_members/imp_tasks.py', 'service/task/task_service.py'),
    'stuffs': ('net/entities/avatar_members/imp_stuffs.py', 'service/stuff/stuff_service.py'),
    'equip_views': ('net/entities/player_avatar.py',),
    'gameplay_opening_service': ('service/wanfa/gameplay_opening_service.py',
                                 'service/wanfa/gameplay_opening_config.py'),
}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate key in module index')
    return obj


def module_paths():
    index = json.loads(INDEX.read_bytes(), object_pairs_hook=_unique)
    paths, reverse = index['path_to_key'], index['key_to_meta']
    if (index['build'] != BUILD or len(paths) != 62405 or len(reverse) != len(paths)
            or index['stats']['unique_module_paths'] != len(paths)
            or index['stats']['pyc_modules'] != len(paths)
            or any(not p.endswith('.py') or k not in reverse or reverse[k][0] != p
                   for p, k in paths.items())):
        raise ValueError('inconsistent TW module index')
    return sorted(paths)


def _text(value):
    if isinstance(value, Py2Str):
        return value.data.decode('utf-8', errors='replace')
    if isinstance(value, Py2Unicode):
        return value.text
    return None


class Instruction(NamedTuple):
    offset: int
    line: int
    op: int
    arg: object


# Only standard Python 2.7 operations are interpreted. Argument-less opcodes occupy
# one byte. The rest occupy three, including EXTENDED_ARG prefixes.
NAME_OPS = {90, 91, 95, 96, 97, 98, 101, 106, 108, 109, 116}
REFERENCE = {100: 'LOAD_CONST', 106: 'LOAD_ATTR', 95: 'STORE_ATTR'}


def _instructions(code):
    data = code.code
    tab = code.lnotab
    if len(tab) % 2:
        raise ValueError('incomplete line table')
    line, pos, address, cursor, extended = code.firstlineno, 0, 0, 0, 0
    while pos < len(data):
        while cursor < len(tab) and address + tab[cursor] <= pos:
            # Python 2.7 stores line deltas as unsigned bytes.
            address += tab[cursor]
            line += tab[cursor + 1]
            cursor += 2
        start, op, arg = pos, data[pos], None
        pos += 1
        if op >= 90:
            arg = extended | struct.unpack_from('<H', data, pos)[0]
            pos += 2
            if op == 145:  # EXTENDED_ARG
                extended = arg << 16
                continue
            extended = 0
            if op == 100:  # LOAD_CONST
                obj = code.consts[arg]
                arg = obj if isinstance(obj, Py2Code) else _text(obj)
            elif op in NAME_OPS:
                arg = _text(code.names[arg])
        elif extended:
            raise ValueError('invalid argument prefix')
        yield Instruction(start, line, op, arg)
    if extended:
        raise ValueError('dangling argument prefix')


def _imported(ops, i):
    """Match IMPORT_NAME followed by one or more IMPORT_FROM / STORE_NAME pairs."""
    if i < 2 or ops[i - 1].op != 109 or ops[i - 1].arg != ops[i].arg:
        return None
    j = i - 2
    while j >= 1 and ops[j].op == 90 and ops[j - 1].op == 109:
        j -= 2
    return ops[j].arg if ops[j].op == 108 else None


def _declaration(ops, i):
    """Recognize a direct class-body call without evaluating any of its arguments."""
    if i + 1 >= len(ops) or ops[i + 1].op != 100:
        return None
    name = ops[i + 1].arg
    if not isinstance(name, str) or not name.isidentifier():
        return None
    depth = 1
    for j in range(i + 2, len(ops) - 1):
        op, arg = ops[j].op, ops[j].arg
        if op in (100, 101, 116):  # LOAD_CONST / LOAD_NAME / LOAD_GLOBAL
            depth += 1
        elif op == 106 and depth >= 2:  # LOAD_ATTR on an argument after the name
            continue
        elif op == 66 and depth >= 3:  # BINARY_OR
            depth -= 1
        elif op == 131 and arg == depth <= 4 and ops[j + 1].op == 1:
            return dict(name=name, nargs=depth)
        else:
            break
    return None


def _scope_kind(ops, i, owner):
    if i + 1 == len(ops) or ops[i + 1].op not in (132, 134):  # MAKE_FUNCTION, MAKE_CLOSURE
        return 'unknown'
    if (i + 3 < len(ops) and ops[i + 2].op == 131 and ops[i + 2].arg == 0
            and ops[i + 3].op == 89):  # BUILD_CLASS
        return 'class'
    if ops[i].arg.name == b'<lambda>':
        return 'lambda'
    if ops[i].arg.name in (b'<genexpr>', b'<dictcomp>', b'<setcomp>'):
        return 'expression'
    return 'method' if owner == 'class' else 'function'


def _walk(code, focus, result, *, kind='module', scope='<module>', imports=None):
    bindings = dict(imports or {})
    ops = list(_instructions(code))
    declaration_arguments = set()
    for i, ins in enumerate(ops):
        op, key = ins.op, ins.arg
        if op == 100 and isinstance(key, Py2Code):
            child = key.name.decode()
            name = child if kind == 'module' else f'{scope}.{child}'
            role = _scope_kind(ops, i, kind)
            result['objects'].append(dict(kind=role, name=name, line=key.firstlineno))
            _walk(key, focus, result, kind=role, scope=name, imports=bindings)
            continue
        if op in (90, 91, 97, 98):  # A new store or deletion shadows a previous import.
            bindings[key] = _imported(ops, i) if op == 90 else None
            continue
        if op != 101 and op not in REFERENCE:
            continue
        where = dict(scope=scope, line=ins.line, offset=ins.offset)
        if op in REFERENCE and key in focus and i not in declaration_arguments:
            ref = dict(**where, op=REFERENCE[op], name=key)
            if (op == 100 and i and ops[i - 1].op == 106 and i + 1 < len(ops)
                    and ops[i + 1].op == 131 and ops[i + 1].arg == 1):
                ref['method'] = ops[i - 1].arg
            result['references'].append(ref)
        if (kind == 'class' and op == 101 and key == 'Property'
                and bindings.get(key) == 'common.classutils'
                and i + 1 < len(ops) and ops[i + 1].op != 106):
            declaration = _declaration(ops, i)
            if declaration is None:
                result['unresolved_calls'].append(where)
            else:
                result['declarations'].append(dict(**where, **declaration))
                declaration_arguments.add(i + 1)
        if (kind == 'module' and op == 101 and key == 'property_define'
                and bindings.get(key) == 'hexm.common' and i + 3 < len(ops)):
            attr, group, call = ops[i + 1:i + 4]
            if (attr.op == 106 and attr.arg == 'Properties' and group.op == 100
                    and isinstance(group.arg, str) and group.arg.isidentifier()
                    and call.op == 131 and call.arg == 1):
                result['group_calls'].append(dict(**where, group=group.arg))


def _path_mismatches(code, path):
    return int(code.filename != path) + sum(_path_mismatches(c, path)
                                             for c in code.consts if isinstance(c, Py2Code))


def inspect_body(filename, path, focus):
    """Read only an indexed regular file in the supplied standard directory."""
    if (filename.parent != STANDARD or filename.is_symlink() or not filename.is_file()
            or filename.name != _flat_name(path)):
        raise ValueError('not a matching standard file')
    with filename.open('rb') as stream:
        header = stream.read(9)
        if header[:4] != b'\x03\xf3\r\n' or header[8:] != b'c':
            raise ValueError('not a standard Python 2.7 code object')
        data = header + stream.read()
    reader = Marshal2Reader(data, 8)
    code = reader.read()
    if (not isinstance(code, Py2Code) or code.name != b'<module>'
            or reader.pos != len(data)):
        raise ValueError('incomplete standard module')
    mismatches = _path_mismatches(code, path.encode())
    if mismatches:
        return dict(status='source_mismatch', mismatched_objects=mismatches)
    result = dict(status='parsed', objects=[], declarations=[], group_calls=[], references=[],
                  unresolved_calls=[])
    _walk(code, focus, result)
    return result


def _flat_name(path):
    return path.removesuffix('.py').replace('/', '__') + '.pyc'


def _topics(paths, properties, modules):
    topics = {}
    for topic, searches in TOPICS.items():
        stem = topic.removesuffix('_service')
        names = {stem, topic}
        definitions = {p: status for p, status in properties.items() if Path(p).stem == stem}
        candidates = {}
        for relative in searches:
            path = 'hexm/client/' + relative
            if path not in paths:
                candidates[path] = 'not_indexed'
            else:
                candidates[path] = modules.get(path, {}).get('status', 'missing_body')
        item = dict(definition_paths=definitions, candidate_paths=candidates)
        for kind in ('declarations', 'references'):
            item[kind] = [dict(module=p, **site) for p, module in modules.items()
                          for site in module.get(kind, ()) if site['name'] in names]
        topics[topic] = item
    return topics


def inventory():
    paths = module_paths()
    sources = {_flat_name(path): path for path in paths}
    if len(sources) != len(paths):
        raise ValueError('ambiguous standard filename')
    if STANDARD.resolve() != STANDARD or not STANDARD.is_dir():
        raise ValueError('standard directory is missing or redirected')
    definitions = [path for path in paths if path.startswith(PROPERTIES)]
    focus = {Path(p).stem for p in definitions} - {'__init__'} | set(TOPICS)
    modules = {}
    unmatched = 0
    for file in sorted(STANDARD.glob('*.pyc')):
        path = sources.get(file.name)
        if path is None:
            unmatched += 1
            continue
        try:
            modules[path] = inspect_body(file, path, focus)
        except (ValueError, OSError, TypeError, IndexError, struct.error, RecursionError,
                OverflowError, AttributeError):
            # Do not leak a client value or partial declarations on a failed read.
            modules[path] = dict(status='invalid_standard')

    parsed = {p: m for p, m in modules.items() if m['status'] == 'parsed'}
    properties = {p: modules.get(p, {}).get('status', 'missing_body') for p in definitions}
    groups = {}
    for p, status in properties.items():
        group = p.removeprefix(PROPERTIES).rpartition('/')[0] or '.'
        counts = groups.setdefault(group, dict(indexed=0, parsed=0))
        counts['indexed'] += 1
        counts['parsed'] += status == 'parsed'
    declarations = [dict(module=p, **site) for p, m in parsed.items()
                    for site in m['declarations']]
    consumers = [dict(module=p, **site) for p, m in parsed.items() for site in m['group_calls']]
    objects = Counter(o['kind'] for m in parsed.values() for o in m['objects'])
    summary = dict(
        indexed_modules=len(paths), indexed_property_modules=len(definitions),
        matched_files=len(modules), unindexed_files=unmatched, parsed_modules=len(parsed),
        excluded_modules=len(modules) - len(parsed),
        source_mismatches=sum(m['status'] == 'source_mismatch' for m in modules.values()),
        parsed_property_modules=sum(p in properties for p in parsed),
        missing_property_bodies=sum(s == 'missing_body' for s in properties.values()),
        property_declarations=sum(d['module'] in properties for d in declarations),
        external_declarations=sum(d['module'] not in properties for d in declarations),
        group_calls=len(consumers), objects=dict(objects),
        unresolved_calls=sum(len(m['unresolved_calls']) for m in parsed.values()),
        references=sum(len(m['references']) for m in parsed.values()),
    )
    return dict(build=BUILD, status='server-only draft', summary=summary, property_groups=groups,
                property_modules=properties, declarations=declarations, consumers=consumers,
                topics=_topics(set(paths), properties, modules), modules=modules)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', action='store_true', help='Write the local evidence report')
    args = parser.parse_args()
    result = inventory()
    if args.report:
        if REPORT.resolve() != REPORT:
            raise ValueError('report path is redirected')
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2)
                          + '\n', encoding='utf-8')
    print(json.dumps(result['summary'], sort_keys=True))


if __name__ == '__main__':
    main()
