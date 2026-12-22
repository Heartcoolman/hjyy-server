"""Local-only Web GM admin backend for hjyy-server (loopback only)."""
from .http import GmServer
from .service import GmService

__all__ = ['GmServer', 'GmService']
