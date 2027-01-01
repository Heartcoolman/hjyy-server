"""Start only the isolated HJYY-Dev world, with an optional local terminal console."""
import argparse
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / 'runtime' / 'HJYY-Dev'
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'src'))
from hjyy.app import Server
from hjyy.config import Config
from hjyy.gateway.handshake import local_pair
from hjyy.gm import GmServer, GmService
from hjyy.services.console import Console
from hjyy.services.movement import MoveError
from hjyy.services.tw_export import MissingTwData, require_runtime_data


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


def _with_jinling_skip(cfg):
    from hjyy.services.tw_data import TwData
    scene = TwData.load().rows['scene_info'][7]
    return replace(cfg, spaceno=7, spawn=tuple(float(v) for v in scene['entrance']),
                   yaw=float(scene.get('orientation', 0.0)),
                   jinling_trial=True, skip_intro_rewards=True)


def add_trial_options(parser):
    parser.add_argument('--pure', action='store_true', help='纯净开荒，禁用调试写入、跳章、试玩充值和草稿击杀补偿')
    parser.add_argument('--ignore-pvp-schedule', action='store_true',
                        help='仅 debug 模式本次启动忽略 PVP 开放时间')
    for flag, label in (('skip-intro', '从金陵开始并补历史任务奖励'),
                        ('trial-charge', '允许本地试玩充值'),
                        ('draft-kill-rewards', '启用无实表掉落的野怪击杀补偿')):
        parser.add_argument('--' + flag, action=argparse.BooleanOptionalAction, help=label)


def trial_options(args):
    return dict(pure=args.pure, skip_intro=args.skip_intro, trial_charge=args.trial_charge,
                draft_kill_rewards=args.draft_kill_rewards, ignore_pvp_schedule=args.ignore_pvp_schedule)


def trial_settings(cfg):
    return dict(skip_intro=cfg.jinling_trial, trial_charge=cfg.trial_charge,
                draft_kill_rewards=cfg.draft_kill_rewards)


def _lab_settings(cfg, explicit, *, resume, pure):
    path = cfg.runtime / '.lab-switches.json'
    fresh = cfg.runtime.name.startswith('catalog-fresh-')
    settings = dict(skip_intro=fresh, trial_charge=fresh and cfg.trial_charge_enabled is not False,
                    draft_kill_rewards=cfg.draft_kill_rewards)
    mode = 'pure' if pure else 'trial' if fresh else 'debug'
    if resume:
        if path.is_symlink():
            raise ValueError('实验开关文件不能是链接')
        legacy = any((cfg.runtime / name).exists() for name in (
            '.banquet-trial.json', '.banquet-debug.json', '.jinling-trial.json'))
        if path.exists():
            saved = json.loads(path.read_text())
            if not isinstance(saved, dict) or saved.pop('realm', None) != cfg.runtime.name:
                raise ValueError('实验开关与副本不匹配')
            # Earlier --pure files recorded three false switches without a mode.
            mode = saved.pop('mode', 'trial' if any(saved.values()) else 'pure')
            if (saved.keys() != settings.keys() or any(type(v) is not bool for v in saved.values())
                    or mode not in ('pure', 'trial' if fresh else 'debug')
                    or mode == 'pure' and any(saved.values())
                    or not fresh and (saved['skip_intro'] or saved['trial_charge'])):
                raise ValueError('实验开关与副本不匹配')
            settings = saved
        else:
            # No evidence of opt-in. Never inherit defaults for a new trial.
            mode, settings = 'pure', dict.fromkeys(settings, False)
        if (pure and mode != 'pure' or any(settings[key] != value for key, value in explicit.items())):
            raise ValueError('续档开关与建档时不一致，请重新建立独立空库')
        if legacy:
            # Dedicated tools add their own identity-bound marker after
            # creating a default trial. Do not grant that exception to pure runs.
            if mode != 'trial' or explicit or not all(settings.values()):
                raise ValueError('专用试玩副本不能改作开荒验收')
            return replace(cfg, runtime_mode='trial' if cfg.jinling_trial else 'debug')
    else:
        settings.update(explicit)
    if settings['skip_intro']:
        cfg = _with_jinling_skip(cfg)
    cfg = replace(cfg, runtime_mode=mode, trial_charge_enabled=settings['trial_charge'],
                  draft_kill_rewards=settings['draft_kill_rewards'])
    if not resume:
        with path.open('x') as stream:
            json.dump(dict(realm=cfg.runtime.name, mode=mode, **settings), stream)
    return cfg


def lab_config(lab, pair, *, travel=False, tour=False, catalog=False, catalog_copy=False,
               catalog_fresh=False, catalog_resume=None, pure=False, skip_intro=None,
               trial_charge=None, draft_kill_rewards=None, ignore_pvp_schedule=False):
    if type(ignore_pvp_schedule) is not bool or (ignore_pvp_schedule and (
            pure or catalog_fresh or catalog_resume and catalog_resume.startswith('catalog-fresh-'))):
        raise ValueError('--ignore-pvp-schedule 仅适用于 debug 模式')
    requested = dict(skip_intro=skip_intro, trial_charge=trial_charge, draft_kill_rewards=draft_kill_rewards)
    if any(v is not None and type(v) is not bool for v in requested.values()) or type(pure) is not bool:
        raise ValueError('实验开关必须为布尔值')
    if pure:
        if any(requested.values()):
            raise ValueError('纯净开荒不能同时开启试玩选项')
        requested = dict.fromkeys(requested, False)
    explicit = {k: v for k, v in requested.items() if v is not None}
    if explicit and not (catalog_fresh or catalog_resume and catalog_resume.startswith('catalog-fresh-')):
        raise ValueError('开荒选项仅适用于独立新档或其续档')
    if sum((catalog_copy, catalog_fresh, catalog_resume is not None)) > 1:
        raise ValueError('一次只能选择一个新档或副本')
    isolated = catalog_copy or catalog_fresh or catalog_resume is not None
    catalog = catalog or isolated
    if sum((pair, travel, tour, catalog)) > 1:
        raise ValueError('同时只能选择一个实验库')
    # Fail before seeding a database or creating a fresh session directory.
    require_runtime_data(server=True)
    template = Config.load(lab / 'emulator.toml', lab / 'server')
    if ignore_pvp_schedule and template.runtime_mode != 'debug':
        raise ValueError('--ignore-pvp-schedule 仅适用于 debug 模式')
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
    if catalog_copy and (not trial.database.is_file() or trial.database.resolve() != trial.database):
        raise ValueError('缺少独立的实表实验库')
    if isolated:
        if lab.resolve() != lab:
            raise ValueError('实验目录不能是链接')
        if catalog_resume is not None:
            if not re.fullmatch(r'catalog-(copy|fresh)-[a-z0-9_]{8}', catalog_resume):
                raise ValueError('仅允许使用本机新建的实验副本目录名')
            run = lab / catalog_resume
            marker = run / '.lab-session'
            if (run.resolve() != run or not marker.is_file() or marker.is_symlink()
                    or marker.read_text() != run.name):
                raise ValueError('该目录不是本轮工具建立的实验副本')
        else:
            prefix = 'catalog-copy-' if catalog_copy else 'catalog-fresh-'
            run = Path(tempfile.mkdtemp(dir=lab, prefix=prefix))
        cfg = replace(trial, runtime=run, auto_chapter=True)
    if catalog_copy:
        source = trial.database
    protected = {lab.parent / 'data/hjyy.sqlite3', template.database,
                 single.database, dual.database, movement.database, combined.database,
                 trial.database} - {cfg.database}
    if (cfg.database.resolve() != cfg.database or source.resolve() != source
            or cfg.database.exists() and any(f.exists() and cfg.database.samefile(f) for f in protected)):
        raise ValueError('实验库路径与既有存档冲突')
    if catalog_resume is not None:
        if not cfg.database.is_file() or cfg.database.stat().st_nlink != 1:
            raise ValueError('实验副本存档不存在或与其他文件共用')
        for child in ('data', 'logs'):
            if (cfg.runtime / child).is_symlink():
                raise ValueError('禁止链接实验副本数据')
    elif not catalog_fresh:
        seed(source, cfg.database)
    if catalog_copy or catalog_fresh:
        (cfg.runtime / '.lab-session').write_text(cfg.runtime.name)
    if catalog_resume:
        from scripts.jinling_trial import configure
        cfg = configure(cfg)
    if isolated:
        cfg = _lab_settings(cfg, explicit, resume=catalog_resume is not None, pure=pure)
    # Check the resolved mode too (a resumed copy may be pure). This switch
    # applies to one launch only and never enters .lab-switches.json.
    if ignore_pvp_schedule:
        cfg = replace(cfg, ignore_pvp_schedule=True)
    return cfg, keys


async def main(pair=False, *, travel=False, tour=False, catalog=False, catalog_copy=False,
               catalog_fresh=False, catalog_resume=None, gm_port=None, **options):
    isolated = catalog_copy or catalog_fresh or catalog_resume is not None
    if gm_port is not None and (not isolated or not 1 <= gm_port <= 65535):
        raise ValueError('Web GM 仅允许隔离实验副本，端口范围 1 至 65535')
    os.umask(0o077)
    cfg, keys = lab_config(LAB, pair, travel=travel, tour=tour, catalog=catalog,
                           catalog_copy=catalog_copy, catalog_fresh=catalog_fresh,
                           catalog_resume=catalog_resume, **options)
    if isolated:
        print('本轮独立实验目录', cfg.runtime, flush=True)
        print('开服配置', cfg.runtime_mode, trial_settings(cfg), flush=True)
        catalog = True
    if cfg.ignore_pvp_schedule:
        print('debug 模式本次启动忽略 PVP 开放时间', flush=True)
    done = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, done.set)
    async with Server(cfg, local_pair(keys)) as app:
        if catalog_resume:
            from scripts.banquet_trial import attach
            attach(app.world, cfg)
        label = ('台服数据核对' if catalog else 'M1g 连续游玩' if tour else
                 'M1d 定位' if travel else 'M1c 双人' if pair else 'M1')
        print('HJYY-Dev', label, '已启动，监听 127.0.0.1 端口', app.port, flush=True)
        task = None
        gm = None
        console = None
        if sys.stdin.isatty() or gm_port is not None:
            controls = cfg.debug_writes and (tour or catalog)
            console = Console(app.world, test_balances=controls, chat_controls=controls,
                              test_settlement=cfg.debug_writes and isolated)
        if gm_port is not None:
            mode_tag = 'catalog-resume' if catalog_resume else 'catalog-copy' if catalog_copy else 'catalog-fresh'
            service = GmService(app=app, console=console, mode=mode_tag, repo_root=ROOT)
            gm = await GmServer(service, port=gm_port).start()
            print('Web GM 后台已启动（仅本机回环）：', gm.url, flush=True)
        if sys.stdin.isatty():
            print('本地控制台已启用。输入 @status 查看场景，@quit 退出。', flush=True)
            task = asyncio.create_task(interact(console, done))
        try:
            await done.wait()
        finally:
            if gm is not None:
                await gm.close()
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
    mode.add_argument('--catalog-fresh', action='store_true', help='全新隔离的实表空库，从创建角色开始')
    mode.add_argument('--catalog-resume', metavar='DIRNAME', help='仅重开工具新建的实验副本，传入目录名')
    parser.add_argument('--gm-port', type=int, help='仅在独立副本上开启本机 Web GM')
    add_trial_options(parser)
    options = parser.parse_args()
    try:
        asyncio.run(main(options.pair, travel=options.travel, tour=options.tour, catalog=options.catalog,
                         catalog_copy=options.catalog_copy, catalog_fresh=options.catalog_fresh,
                         catalog_resume=options.catalog_resume, gm_port=options.gm_port, **trial_options(options)))
    except (MissingTwData, ValueError) as exc:
        raise SystemExit(str(exc)) from None
