"""Run with PYTHONPATH=src python3 -m tests.simulator against the local test server."""

import argparse
import asyncio
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_public_key

from .client import SimulatedClient

ROOT = Path(__file__).resolve().parents[2]


async def play(args):
    key = load_pem_public_key(args.public_key.read_bytes())
    async with SimulatedClient(args.port, key, args.id_format) as client:
        rows = await client.login(args.uid)
        await client.account_heartbeat()
        if rows:
            pid = rows[0]['id']
            print(f"选择已有角色 {rows[0]['nickname']}")
        else:
            nickname = f'少侠{args.uid[-3:]}'
            pid = await client.create(nickname)
            print(f'创建角色 {nickname}')
        await client.enter(pid)
        await client.time_sync()
        await client.heartbeat()
        await client.send(client.movement(*client.xyz, yaw=client.yaw))
        await client.time_sync()
        print(f'模拟进入场景 {client.map_no}，位置 {client.xyz}，已发送心跳和位置，收到对时应答。')


def main():
    parser = argparse.ArgumentParser(description='连接本机 M0 服务端并验证一次登录进图流程')
    parser.add_argument('--port', type=int, default=19001)
    parser.add_argument('--id-format', choices=('raw', 'base64'), default='raw')
    parser.add_argument('--public-key', type=Path, default=ROOT / 'runtime/keys/public.pem')
    parser.add_argument('--uid', choices=('test_user_001', 'test_user_002'), default='test_user_001')
    args = parser.parse_args()
    try:
        asyncio.run(play(args))
    except (OSError, EOFError, TimeoutError, AssertionError) as exc:
        parser.exit(1, f'模拟登录未完成，检查本地服务、端口、公钥和 ID 格式。{exc}\n')


if __name__ == '__main__':
    main()
