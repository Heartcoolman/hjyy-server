"""Start the local catalog server, with optional loopback administration."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import os
import signal
import sys

from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.gateway.handshake import local_pair


async def serve(cfg, gm_port):
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.platform != 'win32':
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, done.set)
    print('正在加载台服 63.1.1.79 的数据表…', flush=True)
    async with AsyncExitStack() as stack:
        key = local_pair(cfg.runtime / 'keys')
        app = await stack.enter_async_context(Server(cfg, key))
        count = len(app.world.tw.rows)
        if count != 2210:
            raise ValueError(f'需要 2210 张表，实际找到 {count} 张。请检查 data/tw。')
        if gm_port is not None:
            from hjyy.gm import GmServer, GmService
            from hjyy.services.console import Console
            console = Console(app.world, test_balances=True, chat_controls=True)
            gm = await stack.enter_async_context(GmServer(
                GmService(app=app, console=console, mode='local'), port=gm_port))
            print(f'本机管理页面（链接含令牌，请勿分享） {gm.url}', flush=True)
        print(f'本机服已启动，监听 127.0.0.1:{app.port}，已索引 {count} 张表。'
              '按 Ctrl+C 保存退出。', flush=True)
        await done.wait()


def cli():
    parser = argparse.ArgumentParser(description='本机离线服务端，仅监听 127.0.0.1')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--gm', type=int, nargs='?', const=19080, metavar='PORT',
                      help='同时启动本机管理页面，默认端口 19080')
    mode.add_argument('--client', action='store_true', help='用 Python 测试客户端登录已有本机服')
    mode.add_argument('--check', action='store_true', help='在临时目录验证首次登录、保存和重启')
    parser.add_argument('--port', type=int, help='覆盖 config/local.toml 中的游戏端口')
    parser.add_argument('--uid', help='测试客户端的本机身份，默认为配置中的第一个')
    args = parser.parse_args()
    if any(port is not None and not 1 <= port <= 65535 for port in (args.gm, args.port)):
        parser.error('端口范围为 1 至 65535')
    if args.uid is not None and not args.client:
        parser.error('--uid 需搭配 --client')
    os.umask(0o077)
    if args.check:
        if args.port is not None:
            parser.error('自检会自动分配空闲端口')
        import unittest
        from tests.integration.test_local_start import LocalStart
        from scripts.run_e2e import only_loopback
        sys.addaudithook(only_loopback)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(LocalStart)
        result = unittest.TextTestRunner().run(suite)
        sys.exit(0 if result.wasSuccessful() and not result.skipped else 1)
    try:
        cfg = Config.load(ROOT / 'config/local.toml', ROOT / 'runtime')
        if args.port is not None:
            cfg = replace(cfg, port=args.port)
        if args.client:
            from cryptography.hazmat.primitives.serialization import load_pem_public_key
            from tests.simulator.__main__ import visit
            uid = args.uid or cfg.users[0]
            if uid not in cfg.users:
                parser.error('请使用本机测试身份')
            key = load_pem_public_key((cfg.runtime / 'keys/public.pem').read_bytes())
            asyncio.run(visit(cfg.port, key, cfg.id_format, uid))
        else:
            if not (cfg.catalog_items and cfg.auto_chapter):
                parser.error('启动此服务需要启用 catalog_items 和 auto_chapter')
            asyncio.run(serve(cfg, args.gm))
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, EOFError, AssertionError) as exc:
        hint = '请先启动本机服并检查连接端口' if args.client else '请检查端口、数据表和运行目录'
        parser.exit(1, f'{hint}。{exc}\n')


if __name__ == '__main__':
    cli()
