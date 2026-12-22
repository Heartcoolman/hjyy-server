"""Start only the isolated HJYY-Dev world, with an optional local terminal console."""
import argparse
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'runtime/HJYY-Dev'
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.app import Server
from hjyy.config import Config
from hjyy.gateway.handshake import local_pair
from hjyy.services.console import Console
from hjyy.services.movement import MoveError


def seed(source, target):
    if target.is_symlink() or target.exists() and (
            not target.is_file() or source.exists() and target.samefile(source)):
        raise ValueError('M1 实验库必须是独立文件')
    if target.exists():
        return
    if not source.is_file():
        raise ValueError('找不到模拟器原实验库')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staging = Path(tmp) / 'initial.sqlite3'
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as old:
            with closing(sqlite3.connect(staging)) as new:
                old.backup(new)
                if new.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise ValueError('实验库副本检查失败')
        os.link(staging, target)


async def interact(console, done):
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    try:
        while raw := await reader.readline():
            line = raw.decode('utf8').strip()
            if line == '@quit':
                done.set()
                return
            try:
                result = await console.execute(line)
                print(json.dumps(result, ensure_ascii=False), flush=True)
            except MoveError as exc:
                print('定位未执行', str(exc), flush=True)
            except Exception as exc:
                print('命令未执行', type(exc).__name__, flush=True)
    finally:
        pipe.close()
        done.set()


def lab_config(lab, pair, *, travel=False, tour=False, catalog=False, catalog_copy=False):
    catalog = catalog or catalog_copy
    if sum((pair, travel, tour, catalog)) > 1:
        raise ValueError('同时只能选择一个实验库')
    template = Config.load(lab / 'emulator.toml', lab / 'server')
    if (template.host, template.port, template.server_id, template.spaceno) != ('127.0.0.1', 19001, 1001, 74):
        raise ValueError('实验服配置不匹配')
    keys = template.runtime / 'keys'
    if not all((keys / f).is_file() for f in ('private.pem', 'public.pem')):
        raise ValueError('缺少实验服现有测试密钥')
    single = replace(template, runtime=lab / 'm1-server', framework=True,
                     share_avatars=False, travel_checks=False, chat_tariff=False, catalog_items=False)
    dual = replace(single, runtime=lab / 'm1c-server', share_avatars=True)
    movement = replace(dual, runtime=lab / 'm1d-server', travel_checks=True)
    combined = replace(movement, runtime=lab / 'm1g-server', chat_tariff=True,
                       users=(*template.users, 'test_tour_helper'))
    trial = replace(combined, runtime=lab / 'catalog-server', catalog_items=True)
    cfg, source = ((trial, combined.database) if catalog else
                   (combined, movement.database) if tour else
                   (movement, dual.database) if travel else
                   (dual, single.database) if pair else (single, template.database))
    if catalog_copy:
        if not trial.database.is_file() or trial.database.resolve() != trial.database:
            raise ValueError('缺少独立的实表实验库')
        source = trial.database
        cfg = replace(trial, runtime=Path(tempfile.mkdtemp(dir=lab, prefix='catalog-copy-')))
    protected = {lab.parent / 'data/hjyy.sqlite3', template.database,
                 single.database, dual.database, movement.database, combined.database,
                 trial.database} - {cfg.database}
    if (cfg.database.resolve() != cfg.database or source.resolve() != source
            or cfg.database.exists() and any(f.exists() and cfg.database.samefile(f) for f in protected)):
        raise ValueError('实验库路径与既有存档冲突')
    seed(source, cfg.database)
    return cfg, keys


async def main(pair=False, *, travel=False, tour=False, catalog=False, catalog_copy=False):
    os.umask(0o077)
    cfg, keys = lab_config(LAB, pair, travel=travel, tour=tour, catalog=catalog,
                           catalog_copy=catalog_copy)
    if catalog_copy:
        print('本轮独立实验目录', cfg.runtime, flush=True)
        catalog = True
    done = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, done.set)
    async with Server(cfg, local_pair(keys)) as app:
        label = ('台服数据核对' if catalog else 'M1g 连续游玩' if tour else
                 'M1d 定位' if travel else 'M1c 双人' if pair else 'M1')
        print('HJYY-Dev', label, '已启动，监听 127.0.0.1 端口', app.port, flush=True)
        task = None
        if sys.stdin.isatty():
            print('本地控制台已启用。输入 @status 查看场景，@quit 退出。', flush=True)
            console = Console(app.world, test_balances=tour or catalog, chat_controls=tour or catalog)
            task = asyncio.create_task(interact(console, done))
        await done.wait()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--pair', action='store_true', help='使用独立的双人实验库，开启玩家互见')
    mode.add_argument('--travel', action='store_true', help='在独立数据库里验证同图定位和移动速度')
    mode.add_argument('--tour', action='store_true', help='从定位服复制独立存档，整批验证双人游玩')
    mode.add_argument('--catalog', action='store_true', help='独立双人实验库，使用台服实表验证物品、聊天、场景和任务')
    mode.add_argument('--catalog-copy', action='store_true', help='从实表实验库建立新副本，存档和日志均独立保留')
    options = parser.parse_args()
    asyncio.run(main(options.pair, travel=options.travel, tour=options.tour, catalog=options.catalog,
                     catalog_copy=options.catalog_copy))
