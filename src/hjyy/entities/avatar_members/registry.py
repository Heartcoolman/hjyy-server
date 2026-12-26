"""Atomic routing snapshots for server-owned gameplay modules."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from inspect import iscoroutinefunction, signature
import json
from pathlib import Path
import re
from types import MappingProxyType

from hjyy.config import ROOT as PROJECT
from hjyy.protocol import rpc_index
from hjyy.services.chat_contract import INDIRECT
from hjyy.services.item_settings import CALLS as SETTINGS, SIGNATURE as SETTING_SIGNATURE
from hjyy.sync.trade import SALE_SIGNATURES
from . import FROZEN_OWNER, P12_INDIRECT

ROOT = Path(__file__).resolve().parent
_MODULE = re.compile(r'imp_[a-z][a-z0-9_]{0,47}')
_METHOD = re.compile(r'[a-zA-Z][a-zA-Z_0-9]{0,99}')


def _indirect_calls():
    # inspect_tw_archive.py --stack checks the exact call, scope and one
    # list-comprehension parameter in the same reviewed TW archive as --social.
    raw = (PROJECT / 'data/tw_stack.json').read_bytes()
    if sha256(raw).hexdigest() != '78aba8be7cc90117b1e0d660c90221426dbf17d0ac3f6dc2112168fb3681e8d2':
        raise ValueError('Changed TW stack evidence')
    row = json.loads(raw)
    calls = {('imp_chat', name): (2, 0) for name in INDIRECT}
    calls['imp_stacks', row['method']] = row['n_pos'], row['n_kw']
    # --item-settings follows the UI dispatch, subtype mapping and getattr call.
    calls.update({('imp_player_setting', name): SETTING_SIGNATURE for name in SETTINGS})
    return MappingProxyType(calls)


INDIRECT_CALLS = _indirect_calls()


def reviewed_indirect(owner, name, method):
    """Validate a client-composed RPC only in the module that owns it."""
    if method.requires != 'catalog':
        return False
    if (owner, name) in P12_INDIRECT:
        return method.wire_signatures == (P12_INDIRECT[owner, name],)
    if owner == 'imp_trade' and name in SALE_SIGNATURES:
        # SaleServiceBase.find_by_no sends these three named arguments in this order.
        expected = {(n, ('skip', 'limit', 'sort') if kw else ())
                    for n, kw in SALE_SIGNATURES[name]}
        return set(method.wire_signatures) == expected
    indirect = INDIRECT_CALLS.get((owner, name))
    return indirect is not None and method.signatures == {indirect}


# The base protocol also knows outbound and account method names. Only the
# initial avatar bindings may use those reserved indices, in their own module.
_CATALOG_ONLY = {
    'rpc_sa_logger_fps': ((3, ()),),
    'call_other_clients': ((0, ('rpc_name', 'args', 'kwargs')),),
}
_RESERVED = {
    'imp_session': {'avatar_heart_bit': ('base', 1), 'time_sync': ('base', 1)},
    'imp_movement': {'loading_completed': ('base', 1), 'space_force_enter_space': ('base', 0),
                     'rpc_stop_run': ('base', 0)},
    'imp_actions': {'rpc_jump_state_change': ('travel', 3), 'jump_change_land_state': ('travel', 1),
                    'rpc_server_jump_cost_by_roll': ('travel', 0)},
    'imp_chat': {'chat_send_message': ('world', 1), 'chat_get_personal_chat_history': ('personal', 2),
                 'chat_dec_personal_unread_num': ('personal', 2)},
}


@dataclass(frozen=True, slots=True)
class Method:
    handler: Callable
    arity: tuple[int, ...]
    requires: str = 'world'
    keywords: tuple[str, ...] = ()
    alternatives: tuple[tuple[int, tuple[str, ...]], ...] = ()

    @property
    def wire_signatures(self):
        return tuple((n, self.keywords) for n in self.arity) + self.alternatives

    @property
    def signatures(self):
        return {(n, len(keys)) for n, keys in self.wire_signatures}

    def match_keywords(self, count, kwargs):
        # The wire dictionary may arrive in any order. The handler receives
        # keyword values in the order declared by the matching signature.
        for n, keys in self.wire_signatures:
            if n == count and kwargs.keys() == set(keys):
                return keys
        raise ValueError('Unexpected RPC signature')

    def enabled(self, *, world, travel, simulator, catalog=False):
        return self.requires == 'base' or world and (
            self.requires == 'world' or self.requires == 'travel' and travel
            or self.requires == 'personal' and (simulator or catalog)
            or self.requires == 'simulator' and simulator or self.requires == 'catalog' and catalog)


@dataclass(frozen=True, slots=True)
class Snapshot:
    generation: int
    modules: Mapping
    by_index: Mapping
    by_name: Mapping


def _read(path, name):
    if not _MODULE.fullmatch(name):
        raise ValueError('Expected an avatar member name')
    file = path / (name + '.py')
    if file.is_symlink() or not file.is_file() or file.resolve().parent != path:
        raise ValueError('Expected a local server member')
    module = module_from_spec(spec_from_file_location(__package__ + '.' + name, file))
    # Never import a name, path or source blob supplied by a client. Reading
    # the local file also avoids stale .pyc data after rapid same-size edits.
    exec(compile(file.read_bytes(), str(file), 'exec'), vars(module))
    routes = getattr(module, 'ROUTES', None)
    if type(routes) is not dict:
        raise ValueError('Member needs a ROUTES dictionary')
    for key, method in routes.items():
        boat_fee = (name == 'imp_p10_scene' and key == '_interactcom_boat_get_entrance_fee'
                    and isinstance(method, Method) and method.requires == 'catalog'
                    and method.wire_signatures == ((1, ()),))
        home_model = (name == FROZEN_OWNER and key == '_homeworld_apply_saved_model'
                      and isinstance(method, Method) and method.requires == 'catalog'
                      and method.wire_signatures == ((1, ()),))
        if (type(key) is not str or not (_METHOD.fullmatch(key) or boat_fee or home_model)
                or not isinstance(method, Method)):
            raise ValueError('Invalid member declaration')
        if (method.requires not in ('base', 'world', 'travel', 'simulator', 'catalog', 'personal')
                or type(method.arity) is not tuple or not method.arity
                or type(method.alternatives) is not tuple
                or not iscoroutinefunction(method.handler)):
            raise ValueError('Invalid member signature')
        seen = set()
        for shape in method.wire_signatures:
            if type(shape) is not tuple or len(shape) != 2:
                raise ValueError('Invalid member signature')
            n, keys = shape
            if (type(n) is not int or not 0 <= n <= 64 or type(keys) is not tuple
                    or not all(type(k) is str and _METHOD.fullmatch(k) for k in keys)
                    or len(set(keys)) != len(keys) or (n, frozenset(keys)) in seen):
                raise ValueError('Invalid member signature')
            seen.add((n, frozenset(keys)))
        try:
            signature(method.handler).bind(None, key, ())
        except TypeError as exc:
            raise ValueError('Member must accept session, name and args') from exc
    return MappingProxyType(dict(routes))


def _snapshot(modules, generation, diagnostics, catalog=None):
    # Always compose the rejection layer last. Recompute its scope on
    # hot reload, so adding or removing a real owner is order-independent.
    if FROZEN_OWNER in modules:
        from hjyy.services import p13_frozen_fallback as frozen
        active = {n for owner, group in modules.items() if owner != FROZEN_OWNER for n in group}
        declared = modules[FROZEN_OWNER]
        # Diagnostic snapshots can be partial. They only detect collisions.
        # The verified installation file and server-owned declarations decide
        # which names may handle requests, including after a hot reload.
        permitted = dict(frozen.eligible(active=active, catalog=catalog))
        fallback = {}
        for name, method in declared.items():
            if name in active:
                continue
            if name not in frozen.DECLARATIONS or method.requires != 'catalog':
                raise ValueError('Unexpected frozen member')
            if name in permitted:
                if method.wire_signatures != permitted[name] or method.handler is not frozen.reject:
                    raise ValueError('Invalid frozen rejection contract')
                fallback[name] = method
        modules = {**modules, FROZEN_OWNER: MappingProxyType(fallback)}
    methods, indices = {}, {}
    for owner, routes in modules.items():
        for key, (gate, count) in _RESERVED.get(owner, {}).items():
            if (key not in routes or routes[key].requires != gate
                    or routes[key].wire_signatures != ((count, ()),)):
                raise ValueError('Missing or incompatible core method')
        for name, method in routes.items():
            index = rpc_index.calculate_rpc_index(name)
            known = rpc_index.lookup(index)
            catalog_only = (owner == 'imp_local_queries' and method.requires == 'catalog'
                            and method.wire_signatures == _CATALOG_ONLY.get(name))
            if known and (known != name or not catalog_only and name not in _RESERVED.get(owner, {})):
                raise ValueError('Reserved protocol method')
            if not known and method.requires == 'base':
                raise ValueError('New avatar methods require a world')
            if diagnostics.get(index, name) != name or name in methods or index in indices:
                raise ValueError('Ambiguous avatar method')
            if catalog is not None:
                evidence = catalog.get(index)
                if evidence is None:
                    valid = reviewed_indirect(owner, name, method)
                else:
                    valid = (evidence is not None and evidence.name == name
                             and 'C2S' in evidence.directions
                             and method.signatures.issubset(evidence.sampled_arities))
                if not valid:
                    raise ValueError('No matching TW client call site')
            indices[index] = name
            methods[name] = method
    return Snapshot(generation, MappingProxyType(dict(modules)),
                    MappingProxyType(indices), MappingProxyType(methods))


class Registry:
    """A request captures one immutable generation before its first await."""
    def __init__(self, diagnostics=None, *, directory=ROOT, catalog=None):
        self._directory = directory.resolve(strict=True)
        self._diagnostics = dict(diagnostics or {})
        self._catalog = catalog
        modules = {name: _read(self._directory, name) for name in _RESERVED}
        for path in sorted(self._directory.glob('imp_*.py')):
            if path.stem not in modules:
                modules[path.stem] = _read(self._directory, path.stem)
        self.current = _snapshot(modules, 1, self._diagnostics, self._catalog)
        self._declared = modules

    def reload(self, name):
        previous = self.current
        modules = dict(self._declared)
        modules[name] = _read(self._directory, name)
        candidate = _snapshot(modules, previous.generation + 1, self._diagnostics, self._catalog)
        self._declared = modules
        self.current = candidate
        return candidate
