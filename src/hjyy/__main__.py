import asyncio
import signal

from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.gateway.handshake import local_pair


async def main():
    cfg = Config.load(ROOT / 'config/local.toml', ROOT / 'runtime')
    key = local_pair(cfg.runtime / 'keys')
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with Server(cfg, key) as app:
        print(f'本机测试服已启动，监听 127.0.0.1:{app.port}。按 Ctrl+C 保存并退出。', flush=True)
        await stop.wait()


if __name__ == '__main__':
    asyncio.run(main())
