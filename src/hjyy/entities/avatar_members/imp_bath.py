"""TW BathSpotService:275–319. Server-only draft."""
from hjyy.services.bath import request
from .registry import Method

ROUTES = {name: Method(request, (arity,), 'catalog') for name, arity in {
    'bath_enter': 1, 'bath_interrupt': 0, 'bath_perfume_request': 2,
    'bath_equip_perfume': 1, 'bath_request_use_coke': 1,
}.items()}
