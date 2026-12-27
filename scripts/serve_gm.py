"""Start the loopback-only Web GM panel in offline read-only mode or live lab mode."""
import argparse
import asyncio
import os
from pathlib import Path
import signal
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT))

from hjyy.gm import GmServer, GmService  # noqa: E402
from hjyy.services.tw_export import MissingTwData  # noqa: E402


async def run_offline(port: int, db_path: Path | None) -> None:
    os.umask(0o077)
    done = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, done.set)
    service = GmService(mode='offline', db_path=db_path, repo_root=ROOT)
    await service.get_catalog()
    async with GmServer(service, port=port) as gm:
        print('Web GM 后台（离线只读模式，仅本机回环）已启动：', gm.url, flush=True)
        await done.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gm-port', type=int, default=19080, help='网页后台端口（默认 19080，仅监听 127.0.0.1）')
    parser.add_argument('--db', type=Path, default=None, help='离线只读模式下默认查看的 SQLite 数据库路径')
    parser.add_argument('--live', action='store_true', help='同进程启动隔离实验服并挂载实时操控能力')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--catalog-copy', action='store_true', help='联调模式：从台服实表实验库建立独立副本（推荐）')
    mode.add_argument('--catalog-fresh', action='store_true', help='从全新实表空库开始')
    mode.add_argument('--catalog-resume', metavar='DIRNAME', help='续玩已标记的独立副本')
    args = parser.parse_args()
    if not 1 <= args.gm_port <= 65535 or args.live and args.db:
        parser.error('请检查端口，--db 仅限离线只读模式')
    if not args.live and (args.catalog_copy or args.catalog_fresh or args.catalog_resume is not None):
        parser.error('使用隔离实验库须加 --live')
    if args.live:
        from scripts import serve_lab
        asyncio.run(serve_lab.main(
            catalog_copy=args.catalog_copy or not (args.catalog_fresh or args.catalog_resume is not None),
            catalog_fresh=args.catalog_fresh, catalog_resume=args.catalog_resume, gm_port=args.gm_port,
        ))
        return
    asyncio.run(run_offline(args.gm_port, args.db))


if __name__ == '__main__':
    try:
        main()
    except MissingTwData as exc:
        raise SystemExit(str(exc)) from None
