"""Read supplied text only. Keep bytecode as file counts and never import a sample."""
import ast
from collections import Counter
import re
import warnings


SYMBOL = r'[a-zA-Z_][a-zA-Z0-9_]{0,99}'
OP = re.compile(r'^\s*(?:(?:\d+|>>)\s+)*([A-Z][A-Z_0-9]*)(?:\s+(\d+))?(.*)$')
ARG = re.compile(r"""\s*\([ub]?(['"])(""" + SYMBOL + r""")\1\)\s*""")
SKIP = frozenset(('raw', 'decoded_cn_ref', 'dev_client', 'runtime', '__pycache__'))
MAX_TEXT = 4 * 1024 * 1024


def _invoked(code, pos, *, literal=False):
    """Count arguments above one attribute in a straight-line Python 2 listing.

    Supplying the attribute as an argument to another function is not a call
    on it. Unknown instructions or branches leave the site unconfirmed.
    """
    depth = 0
    for op, arg, _ in code[pos + 1:pos + 129]:
        if op in ('LOAD_CONST', 'LOAD_GLOBAL', 'LOAD_FAST', 'LOAD_NAME', 'LOAD_DEREF',
                  'BUILD_MAP'):
            depth += 1
        elif op == 'LOAD_ATTR' and depth:
            continue
        elif op == 'STORE_MAP' and depth >= 3:
            depth -= 2
        elif op in ('BUILD_TUPLE', 'BUILD_LIST', 'BUILD_SET') and 0 <= arg <= depth:
            depth += 1 - arg
        elif op in ('CALL_FUNCTION', 'CALL_FUNCTION_VAR', 'CALL_FUNCTION_KW',
                    'CALL_FUNCTION_VAR_KW') and arg >= 0:
            positional = arg & 255
            size = positional + 2 * (arg >> 8) + ('VAR' in op) + ('KW' in op)
            if depth == size:
                return not literal or positional > 0
            if depth < size:
                return False
            depth -= size
        else:
            return False
    return False


def _block(code, misses, partial):
    decorator = False
    for i, (op, _, name) in enumerate(code):
        if op in ('LOAD_NAME', 'LOAD_ATTR', 'LOAD_GLOBAL') and name == 'rpc_method':
            decorator = True
        elif decorator and op.startswith(('STORE_', 'RETURN_', 'JUMP_', 'POP_')):
            if (op == 'STORE_NAME' and name and i >= 2
                    and code[i - 2][0] in ('MAKE_FUNCTION', 'MAKE_CLOSURE')
                    and code[i - 1][:2] == ('CALL_FUNCTION', 1)):
                yield name
            else:
                misses['unconfirmed_decorator'] += 1
            decorator = False
        if op not in ('LOAD_ATTR', 'LOAD_GLOBAL', 'LOAD_NAME'):
            continue
        next_op, _, symbol = code[i + 1] if i + 1 < len(code) else ('', 0, '')
        if op == 'LOAD_ATTR' and name == 'server' and next_op == 'LOAD_ATTR':
            if symbol == 'call_server':
                continue
            if symbol and _invoked(code, i + 1):
                yield symbol
            else:
                misses['unconfirmed_attribute'] += 1
        elif name == 'call_server':
            if (next_op == 'LOAD_CONST' and symbol and
                    (_invoked(code, i, literal=True) or partial and i + 2 == len(code))):
                yield symbol
            else:
                misses['unconfirmed_call_server'] += 1
    if decorator:
        misses['unconfirmed_decorator'] += 1


def from_listing(text, *, misses=None, partial=True):
    """The old snippet helper accepts a trailing literal. Full scans require a call."""
    misses = Counter() if misses is None else misses
    block = []
    for line in text.splitlines():
        match = OP.fullmatch(line)
        if not match:
            yield from _block(block, misses, partial)
            block.clear()
            continue
        op, number, rest = match.groups()
        name = ARG.fullmatch(rest)
        arg = int(number) if number and len(number) <= 8 else -1
        block.append((op, arg, name[2] if name else None))
    yield from _block(block, misses, partial)


def _name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def from_source(text, *, misses=None):
    misses = Counter() if misses is None else misses
    # Python can include source lines in parse warnings. Never echo input.
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', SyntaxWarning)
        tree = ast.parse(text)
    for node in ast.walk(tree):
        name = None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if any(_name(d.func if isinstance(d, ast.Call) else d) == 'rpc_method'
                   for d in node.decorator_list):
                name = node.name
        elif isinstance(node, ast.Call):
            fn = node.func
            if _name(fn) == 'call_server':
                if node.args and isinstance(node.args[0], ast.Constant):
                    name = node.args[0].value
                if not isinstance(name, str) or not re.fullmatch(SYMBOL, name):
                    misses['unconfirmed_call_server'] += 1
                    continue
            elif isinstance(fn, ast.Attribute) and getattr(fn.value, 'attr', '') == 'server':
                name = fn.attr
        if name:
            if re.fullmatch(SYMBOL, name):
                yield name
            else:
                misses['invalid_identifier'] += 1


def _mentions(text):
    """Documentation is for comparison only, even when it names an apparent call."""
    for line in text.splitlines():
        if 'decoded_cn_ref' in line:
            continue
        names = set(re.findall(r'\x60(rpc_[a-zA-Z0-9_]{1,96})\b', line))
        names.update(re.findall(r'\.server\.(' + SYMBOL + r')\(', line))
        if any(key in line for key in ('上行', '下行', 'C → S', 'S → C')):
            names.update(re.findall(r'\x60(' + SYMBOL + r')\(', line))
        yield from sorted(names)


def _paths(inputs):
    files = set()
    for path in inputs:
        if path.is_symlink() or SKIP.intersection(path.parts):
            raise ValueError('Use a local readable input tree')
        if path.is_file():
            files.add(path.resolve())
            continue
        if not path.is_dir():
            raise ValueError('Missing input')
        for folder, dirs, names in path.walk(follow_symlinks=False):
            dirs[:] = sorted(n for n in dirs if n not in SKIP and not n.startswith('.'))
            for name in names:
                item = folder / name
                if not name.startswith('.') and item.is_file(follow_symlinks=False):
                    files.add(item.resolve())
    return sorted(files)


def scan(inputs):
    """Report by source kind and sorted ordinal, never by path or sample contents."""
    files, failures, direct, docs = Counter(), Counter(), set(), set()
    sources, listings, bytecode = [], Counter(), Counter()
    for path in _paths(inputs):
        if path.name.endswith('.dis.txt'):
            kind = 'listing'
            listings[path.name.removesuffix('.dis.txt')] += 1
        elif path.suffix == '.pyc':
            bytecode[path.stem] += 1
            continue
        elif path.suffix in ('.md', '.py'):
            kind = 'spec' if path.suffix == '.md' else 'source'
        else:
            files['ignored'] += 1
            continue
        files[kind] += 1
        methods, misses = Counter(), Counter()
        try:
            if path.stat().st_size > MAX_TEXT:
                misses['oversized'] += 1
            else:
                text = path.read_text(encoding='utf8')
                if kind == 'listing':
                    methods.update(from_listing(text, misses=misses, partial=False))
                elif kind == 'source':
                    methods.update(from_source(text, misses=misses))
                else:
                    methods.update(_mentions(text))
        except (OSError, UnicodeError, SyntaxError, ValueError, RecursionError):
            methods.clear()
            misses['unreadable'] += 1
        (docs if kind == 'spec' else direct).update(methods)
        failures.update(misses)
        sources.append(dict(kind=kind, number=files[kind], methods=dict(methods),
                            unrecognized=dict(misses)))
    files['bytecode'] = bytecode.total()
    files['same_stem'] = (listings & bytecode).total()
    files['bytecode_without_listing'] = files['bytecode'] - files['same_stem']
    report = dict(files=dict(files), sources=sources, unrecognized=dict(failures))
    return direct, docs, report
