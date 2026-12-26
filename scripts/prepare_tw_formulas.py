"""Extract declarative TW calculation graphs without executing any client code."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from scripts.inspect_tw_archive import reader, pyc_tool
from hjyy.services.tables import BUILD
from hjyy.services.formula import FILE, DIGEST, COUNTS


def extract(source, kind):
    path = f'hexm/client/data/attr_formula_data/formula_{kind}.py'
    code = source.load_module_code(path)
    if code.filename.decode() != path or code.name != b'<module>':
        raise ValueError('incorrect module')
    # Only literal scalar constants, tuples and lists occur in these two modules.
    stack, env = [], {'True': True}
    names = [name.data.decode() for name in code.names]
    for _, _, op, arg, _ in pyc_tool.decode_instructions(code.code):
        if op == 'LOAD_NAME' and names[arg] == 'True':
            stack.append(True)
        elif op == 'LOAD_CONST':
            value = code.consts[arg]
            if isinstance(value, pyc_tool.Py2Str):
                value = value.data.decode()
            if value is not None and type(value) not in (int, float, str):
                raise ValueError('non-literal in calculation graph')
            stack.append(value)
        elif op in ('BUILD_TUPLE', 'BUILD_LIST') and len(stack) >= arg:
            start = len(stack) - arg
            stack[start:] = [stack[start:]]
        elif op == 'STORE_NAME' and names[arg] not in env:
            env[names[arg]] = stack.pop()
        elif op == 'RETURN_VALUE' and stack == [None]:
            stack.clear()
        else:
            raise ValueError(f'unexpected operation {op}')
    targets, leaves, exprs = env['Targets'], env['Leaves'], env['Exprs']
    if stack or (len(targets), len(leaves), len(exprs)) != COUNTS[kind]:
        raise ValueError('unexpected graph size')
    named = dict(targets)
    inputs = {name: i for name, i, _ in leaves}
    if len(named) != len(targets) or len(inputs) != len(leaves) or named.keys() & inputs.keys():
        raise ValueError('ambiguous target or leaf')
    nodes = []
    for i, _, node, default in exprs:
        if i != len(nodes):
            raise ValueError('unexpected graph order')
        match node:
            case ['NameExpr', name, -1]:
                if inputs.get(name) != i or default != 0:
                    raise ValueError('unexpected leaf')
                refs = ()
            case ['NameExpr', name, ref]:
                if named.get(name.removeprefix('AA.')) != ref:
                    raise ValueError('unexpected name reference')
                refs = [ref]
            case ['StringExpr' | 'NumberExpr', _]:
                refs = ()
            case ['BinopListExpr', *_]:
                refs = node[1::2]
            case ['UnaryopExpr' | 'FunctionExpr', _, *refs]:
                pass
            case _:
                raise ValueError('unsupported node')
        if any(type(j) is not int or not 0 <= j < i for j in refs):
            raise ValueError('cycle or invalid graph edge')
        nodes.append(node)
    return dict(targets=named, nodes=nodes)


def generate():
    with reader() as source:
        graphs = {kind: extract(source, kind) for kind in COUNTS}
    return json.dumps(dict(build=BUILD, graphs=graphs), sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode()


def prepare(check=False):
    raw = generate()
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError('unexpected formula data')
    if FILE.resolve() != FILE:
        raise ValueError('redirected formula data')
    if not check and not FILE.exists():
        FILE.parent.mkdir(exist_ok=True, mode=0o700, parents=True)
        with tempfile.NamedTemporaryFile(dir=FILE.parent) as fp:
            fp.write(raw)
            fp.flush()
            os.link(fp.name, FILE)
    if FILE.read_bytes() != raw:
        raise ValueError('installed formula data differs')
    print(json.dumps(dict(build=BUILD, sha256=DIGEST, graphs=COUNTS)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    prepare(parser.parse_args().check)
