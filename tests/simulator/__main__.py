"""Log into a local catalog realm and report the active character and quest."""
import argparse
import asyncio
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from generated import common_pb2 as pb
from .client import SimulatedClient
from .peer import NOTICES
from .protocol import INDEX, apply_area_updates, read_prop, require

ROOT = Path(__file__).resolve().parents[2]


class LocalClient(SimulatedClient):
    async def receive(self, allowed):
        if self.state != 'game' or set(allowed) != {11}:
            return await super().receive(allowed)
        # After the first position report, task deltas and animation notifications
        # can precede the clock reply. TW imp_tasks.py:378 and :359.
        while True:
            kind, msg = await super().receive({**NOTICES, 11: pb.AreaMessage})
            if kind == 10 and msg.guid == self.entity.guid:
                apply_area_updates(self.properties, msg.props)
            elif kind == 11:
                if msg.method.index == INDEX['client_sync']:
                    return kind, msg
                require(msg.id == self.entity.id, 'unexpected recipient')
                if msg.method.index == 1759975986:
                    require(len(read_prop(msg.param)) == 4, 'bad task event')
                elif msg.method.index == 2113005397:
                    data, = read_prop(msg.param)
                    require(isinstance(data, dict), 'bad task animation')
                else:
                    raise AssertionError(f'Unexpected RPC {msg.method.index}')


async def visit(port, key, id_format, uid):
    async with LocalClient(port, key, id_format) as client:
        rows = await client.login(uid)
        await client.account_heartbeat()
        if rows:
            pid = rows[0]['id']
            print(f"选择已有角色 {rows[0]['nickname']}")
        else:
            nickname = f'少侠{uid[-3:]}'
            pid = await client.create(nickname)
            print(f'创建角色 {nickname}')
        await client.enter(pid)
        await client.heartbeat()
        await client.send(client.movement(*client.xyz, yaw=client.yaw, speed=0))
        await client.time_sync()
        tasks = client.properties.get('tasks_data', {})
        current = tasks.get('current_task_id')
        task = tasks[current[1].decode()]['No'] if current and current[1] else None
        print(f'进入场景 {client.map_no}，位置 {tuple(round(x, 3) for x in client.xyz)}，'
              f'当前任务 {task}。已发送心跳和位置，收到对时应答。')
        return pid, client.map_no, task


def main():
    parser = argparse.ArgumentParser(description='连接本机服务端并验证一次登录进图流程')
    parser.add_argument('--port', type=int, default=19001)
    parser.add_argument('--id-format', choices=('raw', 'base64'), default='base64')
    parser.add_argument('--public-key', type=Path, default=ROOT / 'runtime' / 'keys/public.pem')
    parser.add_argument('--uid', choices=('test_user_001', 'test_user_002'), default='test_user_001')
    args = parser.parse_args()
    try:
        key = load_pem_public_key(args.public_key.read_bytes())
        asyncio.run(visit(args.port, key, args.id_format, args.uid))
    except (OSError, EOFError, TimeoutError, AssertionError) as exc:
        parser.exit(1, f'模拟登录未完成，检查本地服务、端口、公钥和 ID 格式。{exc}\n')


if __name__ == '__main__':
    main()
