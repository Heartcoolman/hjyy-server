"""Read-only method evidence for one local build. No dispatch or handler registration."""
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
from types import MappingProxyType
from typing import Mapping

from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services.tables import BUILD, unique
from .gaps import load_rpc_names


SYMBOL = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,99}')


def _check(ok, field):
    if not ok:
        raise ValueError(f'Invalid RPC catalog {field}')


def _number(value, minimum=0):
    _check(type(value) is int and value >= minimum, 'count')
    return value


def _text(value):
    _check(type(value) is str and value and value.isprintable(), 'label')
    return value


def _names(items):
    _check(type(items) is list and all(type(s) is str and SYMBOL.fullmatch(s) for s in items),
           'argument list')
    return tuple(items)


def _module(row):
    module = _text(row.get('module'))
    path = PurePosixPath(module)
    _check(not path.is_absolute() and '..' not in path.parts and '\\' not in module
           and path.suffix == '.py', 'module')
    return module


@dataclass(frozen=True, slots=True)
class Declaration:
    rpc_type: str
    arg_types: tuple[str, ...]
    arg_names: tuple[str, ...]
    module: str
    class_name: str
    lineno: int

    @classmethod
    def parse(cls, row):
        _check(type(row) is dict, 'declaration')
        return cls(_text(row.get('rpc_type')), _names(row.get('arg_types')),
                   _names(row.get('arg_names')), _module(row), _text(row.get('class_name')),
                   _number(row.get('lineno'), 1))


@dataclass(frozen=True, slots=True)
class CallSite:
    module: str
    scope: str
    lineno: int
    pattern: str
    n_pos: int
    n_kw: int

    @classmethod
    def parse(cls, row):
        _check(type(row) is dict, 'caller')
        return cls(_module(row), _text(row.get('scope')), _number(row.get('lineno'), 1),
                   _text(row.get('pattern')), _number(row.get('n_pos')), _number(row.get('n_kw')))


@dataclass(frozen=True, slots=True)
class RpcMethod:
    name: str
    index: int
    directions: tuple[str, ...]
    s2c_decls: tuple[Declaration, ...]
    c2s_call_count: int
    c2s_patterns: tuple[str, ...]
    c2s_sample_callers: tuple[CallSite, ...]

    @property
    def sampled_arities(self):
        return tuple(sorted({(c.n_pos, c.n_kw) for c in self.c2s_sample_callers}))

    @classmethod
    def parse(cls, name, row, reverse):
        _check(type(name) is str and SYMBOL.fullmatch(name)
               and type(row) is dict and row.get('name') == name, 'name')
        index = _number(row.get('index'))
        _check(index == calculate_rpc_index(name), 'index')
        _check(all(type(row.get(key)) is list for key in (
            's2c_decls', 'c2s_patterns', 'c2s_sample_callers')), 'evidence')
        declarations = tuple(Declaration.parse(d) for d in row['s2c_decls'])
        samples = tuple(CallSite.parse(c) for c in row['c2s_sample_callers'])
        count = _number(row.get('c2s_call_count'))
        patterns = tuple(map(_text, row['c2s_patterns']))
        _check(len(samples) <= count and bool(samples) == bool(count), 'sample count')
        _check(len(set(patterns)) == len(patterns) and all(c.pattern in patterns for c in samples)
               and bool(patterns) == bool(count), 'sample patterns')
        directions = (['C2S'] if count else []) + (['S2C'] if declarations else [])
        _check(directions and row.get('directions') == directions, 'directions')
        back = reverse.get(str(index))
        _check(type(back) is dict and back.get('name') == name
               and back.get('directions') == directions
               and _number(back.get('c2s_call_count')) == count
               and _number(back.get('s2c_decl_count')) == len(declarations), 'reverse index')
        # TW 63.1.1.79. Only ten callers were sampled per method. These
        # bytecode-verified shapes already count towards c2s_call_count.
        if len(samples) < count and 'call_server' in patterns:
            extra = _OMITTED.get(name)
            if extra and extra not in samples:
                samples += (extra,)
        return cls(name, index, tuple(directions), declarations, count, patterns, samples)


_OMITTED = {
    'common_play_do_event': CallSite(
        'hexm/client/gui/controller/persona_play_poker/persona_poker_extract_chip.py',
        'PersonaPokerExtractChip._on_click_confirm', 85, 'call_server', 3, 0),
    'rpc_shop_buy': CallSite('hexm/client/service/sale/common_shop_service.py',
                             'CommonShopService.try_buy_stuff', 86, 'call_server', 2, 0),
    'navigate_set_to_pos': CallSite('hexm/client/service/main_player/main_player.py',
                                    'MainPlayerService._out_of_stuck', 423, 'call_server', 0, 0),
}


def _summary(methods):
    return dict(total_unique_rpc_names=len(methods),
                c2s_only=sum(r.directions == ('C2S',) for r in methods),
                s2c_only=sum(r.directions == ('S2C',) for r in methods),
                both_directions=sum(len(r.directions) == 2 for r in methods),
                total_s2c_decls=sum(len(r.s2c_decls) for r in methods),
                total_c2s_call_sites=sum(r.c2s_call_count for r in methods),
                hash_collisions=0)


@dataclass(frozen=True, slots=True)
class RpcCatalog:
    build: str
    by_name: Mapping[str, RpcMethod]
    by_index: Mapping[int, RpcMethod]
    summary: Mapping[str, int]
    observed: Mapping[int, int]
    observed_in: Mapping[str, frozenset[int]]

    @classmethod
    def load(cls, path, *, compat=None):
        path = Path(path)
        if path.is_dir():
            path = path / 'rpc_catalog_full.json'
        _check(path.is_file() and not path.is_symlink(), 'path')
        document = json.loads(path.read_text(encoding='utf8'), object_pairs_hook=unique)
        catalog = cls.from_document(document)
        if compat is not None:
            catalog.verify_names(load_rpc_names(Path(compat)))
        return catalog

    @classmethod
    def from_document(cls, document):
        _check(type(document) is dict and document.get('build') == BUILD
               and document.get('salt') == '0' and document.get('collisions') == {}, 'build')
        direct, reverse = document.get('by_name'), document.get('by_index')
        _check(type(direct) is dict and type(reverse) is dict and direct
               and len(direct) == len(reverse), 'index size')
        names = {k: RpcMethod.parse(k, v, reverse) for k, v in direct.items()}
        indices = {m.index: m for m in names.values()}
        _check(len(indices) == len(names), 'unique identifiers')
        summary = _summary(names.values())
        stats = document.get('stats')
        _check(type(stats) is dict and all(_number(stats.get(k)) == v for k, v in summary.items()),
               'totals')
        observed, by_lab = {}, {}
        checks = document.get('emulator_unknown_check', {})
        _check(type(checks) is dict, 'observations')
        for key, row in checks.items():
            _check(key in reverse and type(row) is dict and row.get('status') == 'verified'
                   and row.get('verified_names') == [reverse[key]['name']], 'observation')
            observed[int(key)] = _number(row.get('observed_count'), 1)
            sources = row.get('sources', [])
            _check(type(sources) is list, 'observation sources')
            for source in sources:
                _check(type(source) is str and re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', source),
                       'observation source')
                by_lab.setdefault(source, set()).add(int(key))
        for field in ('emulator_observed_unique_entity_indices', 'emulator_resolved_verified'):
            if field in stats:
                _check(_number(stats[field]) == len(observed), 'observation totals')
        for field in ('emulator_unresolved', 'emulator_resolved_dynamic'):
            _check(_number(stats.get(field, 0)) == 0, 'unverified observations')
        return cls(BUILD, MappingProxyType(names), MappingProxyType(indices),
                   MappingProxyType(summary), MappingProxyType(observed),
                   MappingProxyType({name: frozenset(ids) for name, ids in by_lab.items()}))

    def verify_names(self, names):
        _check(len(names) == len(self.by_index)
               and all(names.get(i) == m.name for i, m in self.by_index.items()), 'compatibility')

    def get(self, key):
        if type(key) is int:
            return self.by_index.get(key)
        if type(key) is str:
            return self.by_name.get(key)
        return None

    def callback_candidate(self, index):
        """Return an unverified naming hint only. Never augment either lookup index."""
        if type(index) is not int or not 0 <= index < 2**31 or index in self.by_index:
            return None
        # A partial catalog cannot establish uniqueness. These totals are specific to
        # the supplied 63.1.1.79 export, including methods with evidence both ways.
        s2c_names = self.summary['s2c_only'] + self.summary['both_directions']
        if (len(self.by_name), s2c_names, self.summary['total_s2c_decls']) != (6787, 2130, 2168):
            return None
        candidate = None
        for method in self.by_name.values():
            if not method.s2c_decls or not method.name.endswith('_back'):
                continue
            base = method.name.removesuffix('_back')
            if not base or calculate_rpc_index(base) != index:
                continue
            if candidate is not None or len(method.s2c_decls) != 1:
                return None
            decl, = method.s2c_decls
            callback = dict(name=method.name, index=method.index, module=decl.module,
                            class_name=decl.class_name, lineno=decl.lineno)
            candidate = dict(index=index, candidate_name=base, status='unverified',
                             callback=callback)
        return candidate

    def describe(self, key):
        """New JSON-safe metadata only. Never pair unequal name/type vectors by truncating."""
        method = self.get(key)
        if method is None:
            return None
        return dict(name=method.name, index=method.index, directions=list(method.directions),
                    c2s_call_count=method.c2s_call_count,
                    c2s_sample_count=len(method.c2s_sample_callers),
                    c2s_arities=[dict(n_pos=p, n_kw=k) for p, k in method.sampled_arities],
                    s2c_decls=[dict(arg_types=list(d.arg_types), arg_names=list(d.arg_names),
                                    type_count=len(d.arg_types), name_count=len(d.arg_names))
                               for d in method.s2c_decls])
