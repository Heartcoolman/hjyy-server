"""Collect named RPC declarations from local, readable inputs. No client code is run."""
import argparse
import ast
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.protocol.rpc_index import build_index, lookup
from hjyy.services.tables import BUILD

SYMBOL = r'[a-zA-Z_][a-zA-Z0-9_]{0,99}'


def from_listing(text):
    """Only direct .server calls, named call_server and decorated functions."""
    decorated = False
    previous = ''
    for line in text.splitlines():
        if '=== code ' in line:
            decorated = False
            previous = ''
        found = re.search(r"(LOAD_ATTR|LOAD_CONST|STORE_NAME|LOAD_NAME)\s+\d+\s+\('(" + SYMBOL + r")'\)", line)
        if not found:
            previous = ''
            continue
        op, name = found.groups()
        if previous == 'server' and op == 'LOAD_ATTR':
            yield name
        if previous == 'call_server' and op == 'LOAD_CONST':
            yield name
        if op == 'LOAD_NAME' and name == 'rpc_method':
            decorated = True
        if op == 'STORE_NAME' and decorated:
            yield name
            decorated = False
        previous = name if op == 'LOAD_ATTR' else ''


def from_source(text):
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                fn = dec.func if isinstance(dec, ast.Call) else dec
                if getattr(fn, 'id', getattr(fn, 'attr', '')) == 'rpc_method':
                    yield node.name
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            fn = node.func
            if getattr(fn.value, 'attr', '') == 'server':
                yield fn.attr
            if fn.attr == 'call_server' and node.args and isinstance(node.args[0], ast.Constant):
                key = node.args[0].value
                if type(key) is str and re.fullmatch(SYMBOL, key):
                    yield key


def observed(trace, journal, session):
    """Accept method identifiers only when the same offline session logged the index."""
    if not re.fullmatch(r'[0-9a-f]{32}', session):
        raise ValueError('Expected a single laboratory session')
    with journal.open(encoding='utf8') as source:
        indices = {row['rpc_index'] for row in map(json.loads, source)
                   if row.get('channel') == 'entity' and row.get('session_id') == session}
    with trace.open(encoding='utf8') as source:
        symbols = {match[1] for line in source if
                   (match := re.fullmatch(r'[0-9]+\.[0-9]+ api (' + SYMBOL + r')', line.rstrip()))}
    return {name for index, name in build_index(symbols).items() if index in indices}


def collect(inputs, *, extra=()):
    names = set(extra)
    for path in inputs:
        text = path.read_text(encoding='utf8')
        if path.name.endswith('.dis.txt'):
            names.update(from_listing(text))
        elif path.suffix == '.py':
            names.update(from_source(text))
        elif path.suffix == '.md':
            for line in text.splitlines():
                if '上行' in line or '下行' in line or 'C → S' in line or 'S → C' in line:
                    names.update(re.findall(r'\x60(' + SYMBOL + r')\(', line))
                names.update(re.findall(r'\x60(rpc_[a-zA-Z0-9_]+)\b', line))
        else:
            raise ValueError('Use a listing, a Markdown specification or Python source')
    result = build_index(sorted(names))
    if any(lookup(i) not in (None, name) for i, name in result.items()):
        raise ValueError('Name conflicts with registered RPC')
    return sorted(n for i, n in result.items() if lookup(i) is None)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='只从本地可读资料收集诊断用的方法名')
    parser.add_argument('files', type=Path, nargs='+')
    parser.add_argument('--trace', type=Path, help='可选的本地开发方法名日志')
    parser.add_argument('--journal', type=Path, help='对应的 unknown_rpc.jsonl')
    parser.add_argument('--session', help='本次联调的完整会话编号')
    options = parser.parse_args()
    pairing = options.trace, options.journal, options.session
    if any(pairing) and not all(pairing):
        parser.error('--trace、--journal 和 --session 需要一起提供')
    extra = observed(*pairing) if all(pairing) else ()
    print(json.dumps(dict(build=BUILD, names=collect(options.files, extra=extra)), indent=2))
