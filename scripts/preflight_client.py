"""Read TW 63.1.1.79 code objects as data. No client imports or execution.

A symbol is a tuple (origin, root/argument, ...path). '?' means a runtime
index. Unknown branches, methods and defaults require review, never grants.
"""
from collections import Counter, defaultdict
import json
from dataclasses import dataclass
from pathlib import Path

from scripts.inspect_tw_archive import pyc_tool, reader, standard

AVATAR = ('avatar',)
ATTR = ('G', 'service', 'attr')
METHODS = {'get', 'iteritems', 'itervalues', 'iterkeys', 'items', 'values', 'keys',
           'has_key', 'copy', 'get_item_by_ID', 'get_item_by_no', 'get_item_by_index'}


def text(value):
    if isinstance(value, pyc_tool.Py2Str):
        return value.data.decode('utf8', 'replace')
    if isinstance(value, pyc_tool.Py2Unicode):
        return value.text
    return value if isinstance(value, (str, int)) else None


def bodies(code):
    yield code
    for child in code.consts:
        if isinstance(child, pyc_tool.Py2Code):
            yield from bodies(child)


def instructions(code):
    lines = pyc_tool.parse_lnotab(code.firstlineno, code.lnotab)
    line = code.firstlineno
    for offset, _, op, arg, _ in pyc_tool.decode_instructions(code.code):
        line = lines.get(offset, line)
        if op == 'LOAD_FAST_0_LOAD_CONST':
            yield line, 'LOAD_FAST', 0
            op = 'LOAD_CONST'
        if op == 'LOAD_CONST':
            arg = text(code.consts[arg])
        elif op in ('LOAD_ATTR', 'LOAD_GLOBAL', 'LOAD_NAME', 'STORE_ATTR'):
            arg = text(code.names[arg])
        yield line, op, arg


@dataclass(frozen=True)
class Read:
    module: str
    function: str
    line: int
    operation: str
    path: tuple
    conditional: bool


def trace(module, code, roots, params):
    """Track straight-line stack values and local aliases. Mark branch-dependent reads."""
    name = text(code.name.decode('utf8', 'replace'))
    local = {i: symbol for i, symbol in params.items()}
    stack = []
    guarded = set()
    branched = False
    reads, forwards = [], []

    def pop():
        return stack.pop() if stack else ()

    def record(path, op):
        if path and path[0] in ('root', 'arg') and len(path) >= 2:
            reads.append(Read(module, name, line, op, path,
                              (branched and path[0] == 'arg') or path[:2] in guarded))

    for line, op, arg in instructions(code):
        if op in ('LOAD_FAST', 'LOAD_DEREF'):
            names = code.varnames if op == 'LOAD_FAST' else code.cellvars + code.freevars
            var = text(names[arg])
            key = arg if op == 'LOAD_FAST' else ('cell', arg)
            stack.append(local.get(key, AVATAR if var in ('avatar', 'player_avatar') else ()))
        elif op in ('STORE_FAST', 'STORE_DEREF'):
            local[arg if op == 'STORE_FAST' else ('cell', arg)] = pop()
        elif op in ('LOAD_GLOBAL', 'LOAD_NAME'):
            stack.append((arg,))
        elif op == 'LOAD_CONST':
            stack.append(('const', arg))
        elif op == 'LOAD_ATTR':
            value = pop()
            if (value and value[-1] in ('avatar', 'player_avatar')
                    and value[0] not in ('root', 'arg', 'const') and arg in roots):
                value = ('root', arg)
            elif value and value[0] in ('root', 'arg'):
                value = value + (arg,)
                if arg not in METHODS:
                    record(value, 'attribute')
            elif value:
                value = value + (arg,)
            elif arg in ('avatar', 'player_avatar'):
                value = AVATAR
            else:
                value = ('method', arg)
            stack.append(value)
        elif op == 'BINARY_SUBSCR':
            key, value = pop(), pop()
            if value and value[0] in ('root', 'arg'):
                value += (key[1] if key[:1] == ('const',) else '?',)
                record(value, 'index')
            else:
                value = ()
            stack.append(value)
        elif op == 'CALL_FUNCTION':
            count = (arg & 255) + 2 * (arg >> 8)
            args = [pop() for _ in range(count)][::-1]
            func = pop()
            value = ()
            if func and func[-1] == 'get' and args and args[0][:1] == ('const',):
                key = args[0][1]
                if (func[:-1] in (ATTR, AVATAR, ('G', 'avatar')) and isinstance(key, str)
                        and key.split('.')[0] in roots):
                    value = ('root', *key.split('.'))
                    record(value, 'get')
                elif func[0] in ('root', 'arg'):
                    value = func[:-1] + (key,)
                    record(value, 'get')
            elif func in (('float',), ('int',), ('iter',), ('len',), ('list',)) and len(args) == 1:
                if func[0] in ('float', 'int'):
                    value = args[0]
                record(args[0], func[0])
            elif func and func[-1] == 'get' and func[0] in ('root', 'arg'):
                value = func[:-1] + ('?',)
                record(value, 'get')
            elif func and func[-1] in METHODS:
                record(func[:-1], 'iterate')
            elif func:
                for pos, item in enumerate(args):
                    if item[:1] == ('arg',):
                        forwards.append((func[-1], pos, item))
            stack.append(value)
        elif op == 'GET_ITER':
            record(pop(), 'iterate')
            stack.append(())
        elif op.startswith(('BINARY_', 'INPLACE_')) or op == 'COMPARE_OP':
            right, left = pop(), pop()
            if op.endswith('DIVIDE'):
                record(right, 'divide')
            stack.append(())
        elif op.startswith(('POP_JUMP', 'JUMP_IF')):
            branched = True
            value = pop()
            if value:
                guarded.add(value[:2])
        elif op == 'DUP_TOP' and stack:
            stack.append(stack[-1])
        elif op in ('BUILD_LIST', 'BUILD_TUPLE', 'BUILD_SET', 'BUILD_MAP'):
            if arg and op != 'BUILD_MAP':
                del stack[-arg:]
            stack.append(())
        elif op in ('POP_TOP', 'RETURN_VALUE'):
            pop()
        elif op == 'STORE_MAP':
            pop()
            pop()
        elif op == 'FOR_ITER':
            stack.append(())
        elif op != 'NOP':
            stack.clear()
    return reads, forwards


def scan(roots, catalog, paths=None):
    """Visit every indexed body. Resolve direct callbacks only when unambiguous."""
    declarations = {(d.module, name): d for name, method in catalog.by_name.items()
                    for d in method.s2c_decls}
    reads, signatures, calls = [], {}, []
    functions, counts = defaultdict(list), Counter()
    keys = json.loads(standard.INDEX.read_bytes())["path_to_key"]
    with reader() as archive:
        for path in standard.module_paths() if paths is None else paths:
            module = archive.load_pyc_by_key(keys[path])
            if not module or module.filename.decode('utf8', 'replace') != path:
                raise ValueError(f'Unexpected code source: {path}')
            counts['modules'] += 1
            client = path.startswith('hexm/client/')
            sync = '/component/sync/' in path and '/sync_' in path
            for code in bodies(module):
                counts['bodies'] += 1
                name = code.name.decode('utf8', 'replace')
                decl = declarations.get((path, name))
                params = {}
                if client and code.argcount and name.isidentifier():
                    functions[name].append((path, code.firstlineno))
                if decl:
                    counts['declarations'] += 1
                    # CO_VARARGS callbacks accept more than the fixed arguments.
                    signatures[path, name, code.firstlineno] = (code.argcount - 1, bool(code.flags & 4))
                    params = {i+1: ('arg', name, i) for i in range(len(decl.arg_names))}
                elif sync:
                    params = {i: ('arg', Path(path).stem, i-1) for i in range(1, code.argcount)}
                elif not client or not any(text(v) in ('attr', 'avatar', 'player_avatar')
                                            for v in (*code.names, *code.varnames, *code.freevars)):
                    continue
                hits, edges = trace(path, code, roots, params)
                reads.extend(hits)
                if params:
                    calls.extend(edges)
                counts['traced'] += 1
        follow = defaultdict(dict)
        for name, pos, value in calls:
            if len(functions.get(name, ())) == 1:
                follow.setdefault(functions[name][0], {}).setdefault(pos+1, set()).add(value)
        for path in sorted({p for p, _ in follow}):
            for code in bodies(archive.load_pyc_by_key(keys[path])):
                params = follow.get((path, code.firstlineno))
                if params and text(code.varnames[0]) == 'self':
                    for i, values in params.items():
                        for value in sorted(values, key=repr):
                            hits, _ = trace(path, code, roots, {i: value})
                            reads.extend(hit for hit in hits if hit.path[0] == 'arg')
                    counts['callbacks'] += 1
    return counts, reads, signatures
