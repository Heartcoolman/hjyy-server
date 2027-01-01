"""TW school_change_service.py:73,89,101. Replies use the same method names."""
from hjyy.services.scletter import request
from .registry import Method

ROUTES = {name: Method(request, (arity,), 'catalog') for name, arity in (
    ('rpc_scletter_post', 2), ('rpc_scletter_reply', 2), ('rpc_scletter_refresh', 1))}
