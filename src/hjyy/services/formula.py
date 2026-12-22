"""Evaluate only requested nodes of the reviewed TW calculation graphs."""
from functools import cache
from hashlib import sha256
import json
import math
import operator
import random

from hjyy.config import ROOT
from .tables import BUILD, TableError, _freeze, unique

FILE = ROOT / 'runtime/HJYY-Dev/tw-formulas.json'
DIGEST = '954c504970bc6a40d3417ddfac167b5892f751f553fe209cb4f208e1c799cd00'
COUNTS = {'player': (767, 1126, 3311), 'monster': (425, 202, 1104)}
_BINARY = {
    '+': operator.add, '-': operator.sub, '/': operator.truediv, '*': operator.mul,
    '>': operator.gt, '>=': operator.ge, '<': operator.lt, '<=': operator.le,
    '==': operator.eq, '!=': operator.ne, '||': lambda a, b: bool(a or b),
}
_FUNCTION = {
    'abs': abs, 'exp': math.exp, 'min': min, 'max': max, 'floor': math.floor,
    'clamp': lambda x, lo, hi: min(max(x, lo), hi),
}


@cache
def graphs():
    if FILE.resolve() != FILE:
        raise TableError('formula', reason='redirected_source')
    raw = FILE.read_bytes()
    if sha256(raw).hexdigest() != DIGEST:
        raise TableError('formula', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc['build'] != BUILD or doc['graphs'].keys() != COUNTS.keys():
        raise TableError('formula', reason='build')
    return _freeze(doc['graphs'])


def evaluate(tw, kind, targets, leaves, *, random_float=None):
    """Server-owned inputs only. AA./BB. names may reuse prior combat projections."""
    graph = graphs()[kind]
    nodes = graph['nodes']
    roll = random.random if random_float is None else random_float
    memo = {}

    def node(index):
        if index in memo:
            return memo[index]
        descr = nodes[index]
        match descr:
            case ('NumberExpr' | 'StringExpr', value):
                pass
            case ('NameExpr', name, ref):
                if name in leaves:
                    value = leaves[name]
                else:
                    value = 0 if ref == -1 else node(ref)
            case ('UnaryopExpr', sign, child):
                value = node(child) if sign == '+' else -node(child)
            case ('BinopListExpr', first, *_):
                value = node(first)
                for j in range(2, len(descr), 2):
                    value = _BINARY[descr[j]](value, node(descr[j + 1]))
            case ('FunctionExpr', 'config', table, field, key):
                name, column, row = node(table), node(field), node(key)
                record = tw.get(name, row)
                if column not in record:
                    raise TableError(name, row, column, 'missing_formula_field')
                value = record[column]
            case ('FunctionExpr', 'random' | 'rand_or_fix', start, end, *_):
                if descr[1] == 'rand_or_fix' and node(descr[4]) != 0:
                    raise TableError(kind, index, reason='unknown_fixed_range')
                sample = roll()
                if type(sample) not in (int, float) or not 0 <= sample <= 1:
                    raise TableError(kind, index, reason='invalid_sample')
                low, high = node(start), node(end)
                value = low + (high - low) * sample
            case ('FunctionExpr', function, *args):
                value = _FUNCTION[function](*(node(i) for i in args))
            case _:
                raise TableError(kind, index, reason='unknown_expression')
        if type(value) is float and not math.isfinite(value):
            raise TableError(kind, index, reason='non_finite_formula')
        memo[index] = value
        return value

    try:
        return {name: node(graph['targets'][name]) for name in targets}
    except (ArithmeticError, KeyError, TypeError) as exc:
        raise TableError(kind, reason='invalid_formula_input') from exc
