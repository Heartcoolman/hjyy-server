"""Create the local simulator key pair once. Never overwrite an existing key."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.gateway.handshake import local_pair

if __name__ == '__main__':
    directory = ROOT / 'runtime' / 'keys'
    local_pair(directory)
    print('Local simulator public key:', (directory / 'public.pem').relative_to(ROOT))
