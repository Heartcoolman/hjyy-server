"""Compare statically decidable server call shapes with TW declarations and readers."""
import ast
from collections import Counter, defaultdict
from pathlib import Path

from hjyy.config import ROOT
from hjyy.services.tw_contracts import sync_events

SOURCE = ROOT / 'src/hjyy'
FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
UNKNOWN = object()


def name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ''


def literal(node):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Dict) and all(isinstance(k, ast.Constant) for k in node.keys):
        return {k.value: literal(v) for k, v in zip(node.keys, node.values)}
    if isinstance(node, (ast.List, ast.Tuple)):
        return [literal(n) for n in node.elts]
    if isinstance(node, ast.Call) and name(node.func) == 'dict' and not node.args:
        if all(k.arg for k in node.keywords):
            return {k.arg: literal(k.value) for k in node.keywords}
    return UNKNOWN


def snapshot(node, aliases):
    if isinstance(node, ast.IfExp):
        return snapshot(node.body, aliases) or snapshot(node.orelse, aliases)
    if isinstance(node, ast.Call) and name(node.func) == 'snapshot_root' and node.args:
        return ast.unparse(node.args[0])
    if isinstance(node, ast.Name):
        return aliases.get(node.id)


def accesses(fn, symbols):
    """Roots directly read from each parameter, including get and setdefault."""
    params = {v.arg: i for i, v in enumerate(fn.args.args)}
    fields = defaultdict(set)
    for node in ast.walk(fn):
        if isinstance(node, ast.Subscript):
            obj, key = node.value, node.slice
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and name(node.func) in ('get', 'setdefault') and node.args):
            obj, key = node.func.value, node.args[0]
        else:
            continue
        if isinstance(obj, ast.Name) and obj.id in params:
            key = symbols.get(name(key), literal(key))
            if type(key) is str:
                fields[params[obj.id]].add(key)
    return fields


def index(trees):
    expected, assignments = {}, {}
    for path, tree in trees.items():
        symbols = {n.targets[0].id: literal(n.value) for n in tree.body
                   if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}
        assignments[path] = symbols
        for fn in tree.body:
            if isinstance(fn, FUNCTION):
                expected[path.stem, fn.name] = accesses(fn, symbols)
    return expected, assignments


def boundary_checks(path, fn, expected, available, symbols):
    aliases = {}
    imports = {alias.asname or alias.name: alias.name
               for node in ast.walk(fn) if isinstance(node, ast.ImportFrom) for alias in node.names}
    guarded = set()
    inputs = set()
    for node in sorted(ast.walk(fn), key=lambda n: getattr(n, 'lineno', 0)):
        at = f'{path.name}:{getattr(node, "lineno", 0)}'
        if isinstance(node, ast.Assign):
            target = node.targets[0]
            if isinstance(target, ast.Name):
                aliases[target.id] = snapshot(node.value, aliases)
            if name(node.value) == 'args' and isinstance(target, ast.Tuple):
                inputs.update(k.id for k in target.elts if isinstance(k, ast.Name))
            if isinstance(node.value, ast.Subscript) and name(node.value.value) == 'args':
                if isinstance(target, ast.Name):
                    inputs.add(target.id)
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            if name(node.value) in ('draft', 'state'):
                key = symbols.get(name(node.slice), literal(node.slice))
                if type(key) is str and key not in available and not key.isupper():
                    yield ('root_review', at, key)
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Name):
            if node.slice.id in inputs - guarded and name(node.value) != 'args':
                yield ('lookup_review', at, ast.unparse(node))
        if not isinstance(node, ast.Call):
            continue
        method = name(node.func)
        if method in ('type', 'isinstance') and node.args:
            guarded.add(ast.unparse(node.args[0]))
        if method == 'get' and node.args and isinstance(node.args[0], ast.Name):
            if node.args[0].id in inputs - guarded:
                yield ('lookup_review', at, ast.unparse(node))
        if method in ('int', 'float', 'len', 'bytes', 'list', 'dict') and node.args:
            arg = node.args[0]
            if (name(arg) in inputs or isinstance(arg, ast.Subscript) and name(arg.value) == 'args'
                    and isinstance(arg.slice, ast.Constant)):
                if ast.unparse(arg) not in guarded:
                    yield ('input_review', at, ast.unparse(node))
        owner = name(node.func.value) if isinstance(node.func, ast.Attribute) else path.stem
        owner = imports.get(owner, symbols.get(owner, owner))
        if not isinstance(owner, str):
            continue
        fields = expected.get((owner, method), {})
        for pos, arg in enumerate(node.args):
            root = snapshot(arg, aliases)
            if root:
                needed = fields.get(pos, set())
                if root.strip("'") in needed or len(needed & available) >= 2:
                    yield ('snapshot_review', at, method, root, sorted(needed))


WIRE = {'Int': (int, bool), 'Bool': (bool, int), 'Str': (str, bytes), 'EntityID': (str, bytes),
        'Float': (float, int), 'List': (list,), 'Tuple': (list,), 'Dict': (dict,)}


def compare(at, method, args, declarations, required):
    choices = [d for d in declarations if len(args) == len(d.arg_types)]
    if not choices:
        yield ('arity', at, method, len(args), sorted({len(d.arg_types) for d in declarations}))
        return
    for i, arg in enumerate(args):
        if arg is UNKNOWN:
            continue
        types = {d.arg_types[i] for d in choices}
        # imp_sync:12 declares Dict but SyncBase.__do_sync:259 consumes data[0].
        if method in ('sync_by_id', 'rpc_sync') and i == len(args)-1 and type(arg) is list:
            if len(arg) not in (1, 2) or arg[0] is None:
                yield ('sync_envelope', at, method)
            continue
        if method == 'rpc_show_client_tip' and i == 0 and isinstance(arg, dict):
            seconds = arg.get('hint_time')
            if type(seconds) is not float or not 0 < seconds < float('inf'):
                yield ('duration', at, method)
        if arg is None or all(t in WIRE and type(arg) not in WIRE[t] for t in types):
            yield ('scalar', at, method, i, type(arg).__name__, sorted(types))
        if isinstance(arg, dict):
            for key, source in required.get((method, i), {}).items():
                if key not in arg:
                    yield ('key_review', at, method, key, source)


def required_keys(reads):
    required = defaultdict(dict)
    for r in reads:
        if (r.operation == 'index' and r.path[0] == 'arg' and len(r.path) == 4
                and r.path[-1] != '?' and not r.conditional):
            required[r.path[1:3]][r.path[3]] = f'{Path(r.module).name}:{r.line}'
    return required


def audit(catalog, reads, available, *, source=SOURCE):
    trees = {p: ast.parse(p.read_bytes(), filename=str(p)) for p in sorted(source.rglob('*.py'))}
    expected, assignments = index(trees)
    required = required_keys(reads)
    counts, issues, sites = Counter(files=len(trees)), [], []
    events = sync_events()
    for path, tree in trees.items():
        symbols = assignments[path]
        for imp in tree.body:
            if isinstance(imp, (ast.Import, ast.ImportFrom)):
                symbols.update({alias.asname or alias.name: alias.name.split('.')[-1] for alias in imp.names})
        def resolve(node):
            return symbols.get(name(node), literal(node)) if isinstance(node, ast.Name) else literal(node)
        selectors = {id(elt) for compare_node in ast.walk(tree) if isinstance(compare_node, ast.Compare)
                     for elt in compare_node.comparators}
        for node in ast.walk(tree):
            at = f'{path.name}:{getattr(node, "lineno", 0)}'
            if isinstance(node, FUNCTION) and (path.stem.startswith('imp_') or path.parent.name == 'services'):
                counts['functions'] += 1
                issues.extend(boundary_checks(path, node, expected, available, symbols))
            if (isinstance(node, ast.Call) and name(node.func) in ('sync', 'sync_event', 'reply', 'send')
                    and (name(node.func) == 'sync_event' or isinstance(node.func, ast.Attribute))):
                op, args = name(node.func), node.args
                if op != 'send':
                    counts[op] += 1
                    sites.append((at, op, ast.unparse(args[0]) if args else ''))
                if op == 'sync_event':
                    event = resolve(args[0])
                    if isinstance(event, str) and event not in events:
                        issues.append(('event', at, event))
                    continue
                if op == 'sync':
                    if args and isinstance(args[0], ast.Call) and name(args[0].func) == 'sync_event':
                        event = events.get(resolve(args[0].args[0]))
                        if event and len(args) > 1:
                            data = literal(args[1])
                            if isinstance(data, dict):
                                for key, loc in required.get(('sync_'+event['event'], 0), {}).items():
                                    if key not in data:
                                        issues.append(('sync_review', at, event['event'], key, loc))
                    continue
                if op == 'send':
                    args = args[1:]
            elif isinstance(node, ast.Tuple):
                args, op = node.elts, 'tuple'
                if len(args) == 2 and isinstance(args[1], ast.Lambda) and isinstance(args[1].body, ast.Tuple):
                    args = [args[0], *args[1].body.elts]
            else:
                continue
            if not args or any(isinstance(a, ast.Starred) for a in args):
                continue
            method = resolve(args[0])
            if type(method) is not str:
                continue
            entry = catalog.by_name.get(method)
            if not entry or not entry.s2c_decls:
                if op == 'reply' and isinstance(args[0], ast.Constant):
                    issues.append(('unresolved', at, method))
                continue
            if id(node) in selectors:
                continue
            if op == 'tuple' and len(args) > 1 and all(
                    isinstance(a, ast.Constant) and a.value in catalog.by_name for a in args):
                continue
            counts[op+'_checked'] += 1
            if op in ('send', 'tuple'):
                sites.append((at, op, repr(method)))
            findings = compare(at, method, [literal(a) for a in args[1:]], entry.s2c_decls, required)
            for finding in findings:
                issues.append(('tuple_review', *finding) if op == 'tuple' else finding)
    return counts, issues, sites


def task_writes(source=SOURCE):
    """Resolve history aliases separately from unrelated FINISHED/DONE enums."""
    def symbol(node):
        if isinstance(node, ast.Constant):
            return node.value == 'tasks_finish_map'
        if isinstance(node, ast.Attribute):
            return name(node.value) in modules and node.attr == 'FINISHED'
        return isinstance(node, ast.Name) and node.id in keys

    def target(node):
        return isinstance(node, ast.Subscript) and symbol(node.slice)

    sites = []
    for path in sorted(source.rglob('*.py')):
        tree = ast.parse(path.read_bytes())
        keys, modules = set(), {'chapter'}
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == 'chapter':
                        modules.add(alias.asname or alias.name)
                    if node.module == 'chapter' and alias.name == 'FINISHED':
                        keys.add(alias.asname or alias.name)
            if isinstance(node, ast.Assign):
                lhs = node.targets[0]
                pairs = (zip(lhs.elts, node.value.elts) if isinstance(lhs, ast.Tuple)
                         and isinstance(node.value, ast.Tuple) else [(lhs, node.value)])
                keys.update(name(k) for k, v in pairs if name(k) and symbol(v))
        for node in ast.walk(tree):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                if target(node) or target(node.value):
                    sites.append((path.name, node.lineno, ast.unparse(node)))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if target(node.func.value) and node.func.attr in ('update', 'pop', 'clear', 'setdefault'):
                    sites.append((path.name, node.lineno, ast.unparse(node.func)))
    return sorted(sites)
