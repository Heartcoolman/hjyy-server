"""TW school_change_service.py:73,89,101. Replies use the same method names."""
from hjyy.services.scletter import request
from .registry import Method

ROUTES = {
    'rpc_scletter_post': Method(request, (2,), 'catalog'),
    'rpc_scletter_reply': Method(request, (2,), 'catalog'),
    'rpc_scletter_refresh': Method(request, (1,), 'catalog'),
}
