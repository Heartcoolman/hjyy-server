"""TW MountService:100,110,227,254."""
from hjyy.services.mounts import request
from .registry import Method

ROUTES = {
    'rpc_dress_mount_by_No': Method(request, (2,), 'catalog'),
    'rpc_mount_ride': Method(request, (0,), 'catalog'),
    'rpc_mount_down': Method(request, (1,), 'catalog'),
    'rpc_change_riding_mode': Method(request, (1,), 'catalog'),
}
