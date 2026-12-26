"""Only the reviewed TW C2S names may use the non-mutating rejection handler."""
from hjyy.services import p13_frozen_fallback as frozen
from .registry import Method


def routes(*, active=(), installed=None, catalog=None):
    return {name: Method(frozen.reject, (count,), 'catalog', keywords, tuple(others))
            for name, ((count, keywords), *others) in frozen.eligible(
                installed, active=active, catalog=catalog)}


ROUTES = routes()
