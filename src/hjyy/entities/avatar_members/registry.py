"""Atomic routing snapshots for server-owned gameplay modules."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.util import module_from_spec, spec_from_file_location
from inspect import iscoroutinefunction, signature
from pathlib import Path
import re
from types import MappingProxyType

from hjyy.protocol import rpc_index

ROOT = Path(__file__).resolve().parent
_MODULE = re.compile(r'imp_[a-z][a-z0-9_]{0,47}')
_METHOD = re.compile(r'[a-zA-Z][a-zA-Z_0-9]{0,99}')
# The base protocol also knows outbound and account method names. Only the
# initial avatar bindings may use those reserved indices, in their own module.
_RESERVED = {
    'imp_session': {'avatar_heart_bit': ('base', 1), 'time_sync': ('base', 1)},
    'imp_movement': {'loading_completed': ('base', 1), 'space_force_enter_space': ('base', 0),
                     'rpc_stop_run': ('base', 0)},
    'imp_actions': {'rpc_jump_state_change': ('travel', 3), 'jump_change_land_state': ('travel', 1),
                    'rpc_server_jump_cost_by_roll': ('travel', 0)},
    'imp_chat': {'chat_send_message': ('world', 1), 'chat_get_personal_chat_history': ('simulator', 2),
                 'chat_dec_personal_unread_num': ('simulator', 2)},
}


@dataclass(frozen=True, slots=True)
class Method:
    handler: Callable
    arity: tuple[int, ...]
    requires: str = 'world'

    def enabled(self, *, world, travel, simulator, catalog=False):
        return self.requires == 'base' or world and (
            self.requires == 'world' or self.requires == 'travel' and travel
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
        if type(key) is not str or not _METHOD.fullmatch(key) or not isinstance(method, Method):
            raise ValueError('Invalid member declaration')
        if (method.requires not in ('base', 'world', 'travel', 'simulator', 'catalog')
                or type(method.arity) is not tuple or not method.arity
                or not all(type(n) is int and 0 <= n <= 64 for n in method.arity)
                or len(set(method.arity)) != len(method.arity)
                or not iscoroutinefunction(method.handler)):
            raise ValueError('Invalid member signature')
        try:
            signature(method.handler).bind(None, key, ())
        except TypeError as exc:
            raise ValueError('Member must accept session, name and args') from exc
    return MappingProxyType(dict(routes))


def _snapshot(modules, generation, diagnostics, catalog=None):
    methods, indices = {}, {}
    for owner, routes in modules.items():
        for key, (gate, count) in _RESERVED.get(owner, {}).items():
            if key not in routes or (routes[key].requires, routes[key].arity) != (gate, (count,)):
                raise ValueError('Missing or incompatible core method')
        for name, method in routes.items():
            index = rpc_index.calculate_rpc_index(name)
            known = rpc_index.lookup(index)
            if known and (known != name or name not in _RESERVED.get(owner, {})):
                raise ValueError('Reserved protocol method')
            if not known and method.requires == 'base':
                raise ValueError('New avatar methods require a world')
            if diagnostics.get(index, name) != name or name in methods or index in indices:
                raise ValueError('Ambiguous avatar method')
            if catalog is not None:
                evidence = catalog.get(index)
                if (evidence is None or evidence.name != name or 'C2S' not in evidence.directions
                        or not all((count, 0) in evidence.sampled_arities for count in method.arity)):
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

    def reload(self, name):
        previous = self.current
        modules = dict(previous.modules)
        modules[name] = _read(self._directory, name)
        candidate = _snapshot(modules, previous.generation + 1, self._diagnostics, self._catalog)
        self.current = candidate
        return candidate
