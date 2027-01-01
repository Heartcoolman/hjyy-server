from dataclasses import dataclass
import math
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class Config:
    runtime: Path
    users: tuple[str, ...]
    host: str = '127.0.0.1'
    port: int = 0
    id_format: str = 'raw'
    server_id: int = 1001
    revision: int = 1
    handshake_timeout: float = 10.0
    idle_timeout: float = 180.0
    max_frame: int = 4 * 1024 * 1024
    max_buffer: int = 16 * 1024 * 1024
    queue_limit: int = 256
    save_interval: float = 30.0
    spaceno: int = 1
    spawn: tuple[float, float, float] = (0.0, 0.0, 0.0)
    yaw: float = 0.0
    framework: bool = False
    share_avatars: bool = False
    travel_checks: bool = False
    chat_tariff: bool = False
    catalog_items: bool = False
    auto_chapter: bool = False
    jinling_trial: bool = False
    skip_intro_rewards: bool = False
    level_cap: int | None = None
    server_open_ts: int | None = None
    server_level_mode: int | None = None
    # An explicit test fixture is only used by isolated historical regression tests.
    world_table: Path | None = None
    tick_seconds: float = 0.1
    # jinling_trial selects the chapter. Only legacy configs without an
    # explicit billing switch inherit its local trial credit permission.
    trial_charge_enabled: bool | None = None
    draft_kill_rewards: bool = True
    runtime_mode: str = 'debug'
    ignore_pvp_schedule: bool = False

    def __post_init__(self):
        if any(type(v) is not bool for v in (self.framework, self.share_avatars,
                                             self.travel_checks, self.chat_tariff, self.catalog_items,
                                             self.auto_chapter, self.draft_kill_rewards)):
            raise ValueError('Invalid framework switches')
        if type(self.jinling_trial) is not bool or self.jinling_trial and (
                self.spaceno != 7 or not self.auto_chapter or not self.runtime.name.startswith('catalog-fresh-')):
            raise ValueError('Jinling trial requires an isolated catalog realm')
        if type(self.skip_intro_rewards) is not bool or (self.skip_intro_rewards and not self.jinling_trial):
            raise ValueError('skip_intro_rewards requires jinling_trial')
        if self.trial_charge_enabled is not None and type(self.trial_charge_enabled) is not bool:
            raise ValueError('Invalid trial charge switch')
        if self.runtime_mode not in ('pure', 'trial', 'debug'):
            raise ValueError('Invalid runtime mode')
        if type(self.ignore_pvp_schedule) is not bool or (
                self.ignore_pvp_schedule and self.runtime_mode != 'debug'):
            raise ValueError('ignore_pvp_schedule requires debug mode and a boolean value')
        if self.runtime_mode == 'pure':
            if self.jinling_trial or self.trial_charge_enabled:
                raise ValueError('Pure mode cannot enable trial features')
            object.__setattr__(self, 'trial_charge_enabled', False)
            object.__setattr__(self, 'draft_kill_rewards', False)
        if self.trial_charge_enabled and not (
                self.auto_chapter and self.runtime.name.startswith('catalog-fresh-')):
            raise ValueError('Trial charge requires an isolated catalog realm')
        if self.auto_chapter and not self.catalog_items:
            raise ValueError('Automatic chapters require a TW catalog')
        if self.level_cap is not None and (type(self.level_cap) is not int or not 1 <= self.level_cap <= 129):
            raise ValueError('level_cap must be in 1..129 or None')
        if self.server_open_ts is not None and (type(self.server_open_ts) is not int or self.server_open_ts < 0):
            raise ValueError('server_open_ts must be a nonnegative timestamp')
        if self.server_level_mode is not None and (
                type(self.server_level_mode) is not int or self.server_level_mode <= 0 or self.server_open_ts is None):
            raise ValueError('server_level_mode requires a positive mode and server_open_ts')
        if (self.share_avatars or self.travel_checks or self.chat_tariff
                or self.catalog_items) and not self.framework:
            raise ValueError('World features require the world framework')
        if type(self.tick_seconds) not in (int, float) or not 0.01 <= self.tick_seconds <= 1:
            raise ValueError('Invalid world tick')
        if self.world_table is not None:
            object.__setattr__(self, 'world_table', ROOT / self.world_table)
        if self.host != '127.0.0.1' or type(self.port) is not int or not 0 <= self.port <= 65535:
            raise ValueError('M0 only accepts IPv4 loopback')
        if self.id_format not in ('raw', 'base64'):
            raise ValueError('Unknown ID format')
        if (not isinstance(self.users, tuple) or not self.users or
                not all(isinstance(u, str) and u for u in self.users)):
            raise ValueError('Provide local test identities')
        if any(type(n) is not int or n <= 0 for n in (self.server_id, self.revision, self.spaceno)):
            raise ValueError('Invalid server, revision or map')
        if len(self.spawn) != 3 or not all(type(v) in (float, int) and abs(v) <= 3.4e38
                                           for v in (*self.spawn, self.yaw)):
            raise ValueError('Invalid spawn')
        object.__setattr__(self, 'spawn', tuple(float(n) for n in self.spawn))
        object.__setattr__(self, 'yaw', float(self.yaw))
        if not (2 <= self.max_frame <= self.max_buffer - 4) or self.queue_limit < 4:
            raise ValueError('Invalid transport limits')
        for seconds in (self.handshake_timeout, self.idle_timeout, self.save_interval):
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError('Invalid timeout')

    @classmethod
    def load(cls, path: Path, runtime: Path):
        values = tomllib.loads(path.read_text(encoding='utf8'))
        for key in ('users', 'spawn'):
            if key in values:
                if not isinstance(values[key], list):
                    raise ValueError(f'{key} must be an array')
                values[key] = tuple(values[key])
        return cls(runtime=Path(runtime), **values)

    @classmethod
    def for_test(cls, tmpdir: Path):
        return cls.load(ROOT / 'config/test.toml', tmpdir)

    @property
    def debug_writes(self):
        return self.runtime_mode != 'pure'

    @property
    def trial_charge(self):
        return self.jinling_trial if self.trial_charge_enabled is None else self.trial_charge_enabled

    @property
    def exported_world(self):
        return self.framework and (self.catalog_items or self.world_table is None)

    @property
    def database(self) -> Path:
        return self.runtime / 'data/hjyy.sqlite3'
