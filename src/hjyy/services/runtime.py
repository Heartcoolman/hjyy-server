"""Local world runtime. One event-loop owner per character, a snapshot per viewer."""
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from itertools import count
from uuid import uuid4
import math
import time

from hjyy.config import Config
from hjyy.entities.base import Entity
from hjyy.protocol.area_props import assignments
from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import (CATALOG, LIVE, LIVE_VERSION, MIGRATIONS, NPC, FieldError, default_instance_data,
                           defaults, restore_p8, restore_p9p11, validate_live)
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import empty_plans, verify_catalog
from hjyy.sync.snapshot import creation_props
from hjyy.sync.teams import empty as empty_team
from hjyy.sync.store import Conflict, Receipt
from . import adventure, bath, entrance_npcs, friends, kill_rewards, task_collection
from . import dyeing, gifts, item_routing, secret_book, silver_bank, trade, welfare
from . import day_play, level_cap, p9_equip_deep, p9_jianghu_adventure, p9_jianghu_world, p9_zongpai
from . import p10_fuben_shop, p10_inventory, p10_scene, p11_dmj, tasks as story_tasks
from . import p11_battlefield as pvp, p11_treasure_guild_war as wars
from . import life_skills, mail, p8_achieve_book, p8_jieyi, replace_effects, xingshang_yabiao
from hjyy.sync import mall as mall_props, trade as trade_props, welfare as welfare_props, zongmen_draw
from . import (chapter, guild, guild_sit, guild_tasks, lunjian, lunjian_battle, piaomiaolu_instance,
               zongmen)
from hjyy.sync.live import P4_MODULES
from hjyy.sync import p7_pve, p7_xingdang, p7_life_craft, p7_fenxi
from hjyy.sync import daily, lunjian as duel_props
from . import equipment, growth, guides, item_settings, mounts, qinggong, recovery, task_receiver
from .airborne import Airborne
from .combat import Combat
from .diamonds import DiamondItems
from .dungeon import daily_reset_ts
from . import p12_combat_dungeon_gaps, p12_pvp_guild_gaps, p12_festival
from hjyy.sync import p12_festival as festival_props
from .chat import Chat, TariffRejected
from .catalog_world import catalog_world
from .chamber import refresh_chamber
from .chapter import SettlementInterrupted, StoryMovie, target as task_target, validate_offer
from .gameplay_catalog import GameplayCatalog
from .monsters import MonsterPoint, public_candidates, public_map, world_points
from .opening import Opening
from .outfits import OutfitError, Outfits, repair_unsafe_outfits
from .scene_catalog import SceneCatalog
from .p12_growth_trade_gaps import refresh_shop
from . import assassination, b1_bag_daily, b2_guild_force, b2_xingdang_jail, b2_pvp_social
from . import b3_jianghu_story, b3_scene_interact, b4_scenes_team_login
from .movement import Limits, MoveError, Travel, movement_delivery
from .tables import Tables, TableError
from .tw_data import ChatPrice, TwData
from .task_items import BAG, NORMAL_BAG, NormalItems, TaskItems
from .teams import Teams
from .visibility import Actor, Stationary, Visibility
from .visits import Visits
from .wardrobe import Wardrobe


BASE_CURRENCY_TOKENS = tuple((field, no) for no, field in mail.BASE_WALLETS.items())


def _new_equips(tw, prev_equip, curr_equip, prev_worn=(), *, include_life=True):
    """Return (instance_id, equip_no) for fresh equipment bag instances.

    Equipping moves an existing key from the bag to equips_data; unequipping puts
    that same key back into equip_stuffs_data. Running the same prev_worn filter
    as fast_use_events keeps both operations from looking like new rewards.
    """
    if not isinstance(curr_equip, Mapping):
        return []
    previous = prev_equip if isinstance(prev_equip, Mapping) else {}
    worn = set(prev_worn) if prev_worn else set()
    table = tw.rows.get('equips', {}) if tw is not None else {}
    result = []
    for key, entry in curr_equip.items():
        if key in ('capacity', 'count') or key in previous or key in worn:
            continue
        if not isinstance(entry, Mapping):
            continue
        item_no = entry.get('No')
        if type(item_no) is not int or item_no <= 0:
            continue
        row = table.get(item_no)
        if row is None or not (isinstance(row, Mapping) or hasattr(row, 'get')):
            continue
        if not include_life and row.get('is_life'):
            continue
        result.append((key, item_no))
    return result


def _normal_totals(bag):
    """Sum wrap_count per item No; sort/split/move never changes the totals."""
    totals = {}
    if not isinstance(bag, Mapping):
        return totals
    for key, entry in bag.items():
        if key in ('capacity', 'count') or not isinstance(entry, Mapping):
            continue
        item_no = entry.get('No')
        wrap_count = entry.get('wrap_count', 0)
        if (type(item_no) is not int or item_no <= 0
                or type(wrap_count) is not int or wrap_count <= 0):
            continue
        totals[item_no] = totals.get(item_no, 0) + wrap_count
    return totals


def _base_int(base, field):
    value = base.get(field, 0) if isinstance(base, Mapping) else 0
    return value if type(value) is int else 0


def _equip_bag(state):
    for key in ('equip_stuffs_data', 'equips_data'):
        if key in state:
            bag = state.get(key)
            return bag if isinstance(bag, Mapping) else {}
    return {}


def _reward_token_allowed(tw, token_no):
    rows = getattr(tw, 'rows', None)
    if rows is None or not hasattr(rows, 'get'):
        return True
    table = rows.get('wealth_token_definition')
    if table is None:
        return True
    row = table.get(token_no)
    if row is None:
        return False
    # GuiRewardHandler.handle_rewards:56 and show_other_tip:382 skip invalid_tip.
    return not (row.get('invalid_tip') if hasattr(row, 'get') else False)


def reward_toast_payload(tw, prev_state, curr_state, prev_worn=()):
    """Build TW rpc_reward_recieve(data) for positive runtime resource deltas.

    Client contract (TW 63.1.1.79):
    - imp_reward.py -> GuiRewardHandler.handle_rewards(event, data) with default
      _nt=0 (PERFORM_TIP): show_other_tip pops currency/exp tips immediately and
      show_stuff_fly_to_bag -> show_stuff_tips pops item tips.
    - RewardPack.unserialize expects tokens/stuffs/special_stuffs as bivectors
      (lists of [key, value]); show_stuff_tips reads reward.get('stuffs') without
      a default, so tokens/stuffs/special_stuffs are always present as lists.
    - Only positive deltas are emitted: fees, consumption, sort/move and exp
      wrap-to-zero stay silent. Equipment new to the bag (not in prev_equip or
      prev_worn) is written to special_stuffs as [equip_id, {'No', 'wc': 1}].
    - fast_use stays exclusively on rpc_stuff_fast_use to avoid dual popups.
    """
    prev_state = prev_state if isinstance(prev_state, Mapping) else {}
    curr_state = curr_state if isinstance(curr_state, Mapping) else {}
    prev_base = prev_state.get('base') or {}
    curr_base = curr_state.get('base') or {}
    tokens = []
    for field, token_no in BASE_CURRENCY_TOKENS:
        delta = _base_int(curr_base, field) - _base_int(prev_base, field)
        if delta > 0 and _reward_token_allowed(tw, token_no):
            tokens.append([token_no, delta])
    coins = curr_base.get('festival_coins') or {}
    for token_no in sorted(mail.FESTIVAL_TOKENS.intersection(coins)):
        delta = _base_int(coins, token_no) - _base_int(prev_base.get('festival_coins'), token_no)
        if delta > 0 and _reward_token_allowed(tw, token_no):
            tokens.append([token_no, delta])

    prev_totals = _normal_totals(prev_state.get(NORMAL_BAG) or {})
    curr_totals = _normal_totals(curr_state.get(NORMAL_BAG) or {})
    stuffs = []
    for item_no in sorted(set(prev_totals) | set(curr_totals)):
        delta = curr_totals.get(item_no, 0) - prev_totals.get(item_no, 0)
        if delta > 0:
            stuffs.append([item_no, delta])

    special_stuffs = [
        [key, {'No': item_no, 'wc': 1}]
        for key, item_no in _new_equips(
            tw, _equip_bag(prev_state), _equip_bag(curr_state), prev_worn)
    ]

    exp_delta = _base_int(curr_base, 'exp') - _base_int(prev_base, 'exp')
    if not (tokens or stuffs or special_stuffs or exp_delta > 0):
        return None
    reward = {'tokens': tokens, 'stuffs': stuffs, 'special_stuffs': special_stuffs}
    if exp_delta > 0:
        reward['exp'] = exp_delta
    return {'reward': reward}


def new_equip_got_events(tw, prev_equip, curr_equip, prev_worn=()):
    """Build (equip_no, [instance_id, ...]) groups for rpc_stuff_got_new.

    Client contract: imp_stuffs.py rpc_stuff_got_new -> StuffService.rpc_stuff_got_new
    writes every ID into _new_equip_cache only when the table type is
    Equip_Stuff_Type. Unequipped gear (prev_worn) is not a new acquisition.
    """
    events, positions = [], {}
    for key, item_no in _new_equips(tw, prev_equip, curr_equip, prev_worn):
        position = positions.get(item_no)
        if position is None:
            position = positions[item_no] = len(events)
            events.append((item_no, []))
        events[position][1].append(key)
    return events


def fast_use_events(tw, prev_normal, curr_normal, prev_equip, curr_equip, prev_worn=()):
    """Build TW rpc_stuff_fast_use(fast_type, data) notices for runtime bag additions.

    Contract (TW 63.1.1.79):
    - imp_stuffs.py:18 -> StuffService.rpc_fast_use:346 -> E_NEW_STUFF_FAST_USE
      -> PickStuffHandler._push_stuff:50 / _show_one_stuff:96.
    - stuff_fast_consts.py: FAST_TYPE_USE = 1, FAST_TYPE_EQUIP = 2.
    - Non-life equips get FAST_TYPE_EQUIP (excluding items unequipped from equips_data).
      Normal bag items get FAST_TYPE_USE only when fast_use_flag == 1 or unlockable
      fashion (type=2, subtype in 1/2/3/4/21, unlock_mode in 1/2), avoiding popups
      for crafting materials.
    """
    events = [(2, {'ID': key, 'No': item_no, 'count': 1})
              for key, item_no in _new_equips(
                  tw, prev_equip, curr_equip, prev_worn, include_life=False)]
    if not isinstance(curr_normal, Mapping):
        curr_normal = {}
    if not isinstance(prev_normal, Mapping):
        prev_normal = {}
    stuff_table = tw.rows.get('stuff_items', {})
    for key, entry in curr_normal.items():
        if key == 'capacity' or not isinstance(entry, Mapping):
            continue
        item_no = entry.get('No')
        new_wc = entry.get('wrap_count', 0)
        if type(item_no) is not int or item_no <= 0 or type(new_wc) is not int or new_wc <= 0:
            continue
        old_entry = prev_normal.get(key)
        old_wc = (old_entry.get('wrap_count', 0)
                  if isinstance(old_entry, Mapping) and old_entry.get('No') == item_no else 0)
        delta = new_wc - old_wc
        if delta <= 0:
            continue
        row = stuff_table.get(item_no)
        if not (isinstance(row, Mapping) or hasattr(row, 'get')):
            continue
        fashion = (row.get('type') == 2 and row.get('subtype') in (1, 2, 3, 4, 21)
                   and row.get('unlock_mode') in (1, 2))
        if row.get('fast_use_flag') == 1 or fashion:
            events.append((1, {'ID': key, 'No': item_no, 'count': delta}))
    return events


@dataclass(slots=True)
class Player:
    session: object
    view: Visibility
    travel: Travel | None = None
    arrival_deadline: float = 0.0
    return_unconfirmed: bool = False
    retained_transfer: bool = False
    arrival_scope: tuple[str, bytes, int] | None = None
    transfer_started: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: asyncio.Task | None = None
    air: Airborne = field(default_factory=Airborne)
    combat: Combat = field(default_factory=Combat)
    watched_movies: set[int] = field(default_factory=set, repr=False)
    bath_session: bath.Session | None = None
    bath_exit_echo: bool = False
    check_task_completion: bool = True
    task_completion_epoch: int | None = None
    guild_effect_epoch: int | None = None
    perfume_expiry: int = 0
    b3_story: dict = field(default_factory=dict, repr=False)
    b3_scene_runtime: dict = field(default_factory=dict, repr=False)
    b1_skill_runtime: dict = field(default_factory=dict, repr=False)
    guide_progress: guides.Progress = field(default_factory=guides.Progress)
    story_movie: StoryMovie | None = None
    task_arrival: chapter.ArrivalRequest | None = None
    pending_finish: tuple[Receipt, str, int] | None = None
    space_id: bytes | None = None
    friends_ready: bool = False
    mail_login_task: asyncio.Task | None = field(default=None, repr=False)
    mail_watch_task: asyncio.Task | None = field(default=None, repr=False)
    announced_mail: set = field(default_factory=set, repr=False)
    pending_fast_use: list = field(default_factory=list, repr=False)
    pending_reward_toasts: list = field(default_factory=list, repr=False)
    pending_got_new: list = field(default_factory=list, repr=False)
    festival_stamp: tuple = field(default=(), repr=False)
    # Last instance to project space_data.fuben_info on this connection.
    dungeon_panel: bytes | None = None
    arrival_actions: dict[tuple[str, bytes, int, str], Callable[[], Awaitable[None]]] = field(
        default_factory=dict, repr=False)

    @property
    def actor(self):
        return self.view.owner.actor

    @property
    def pending(self):
        return bool(self.arrival_deadline) or self.return_unconfirmed


@dataclass(frozen=True, slots=True)
class _TableSet:
    """A generation built without reading players, NPCs or SQLite."""
    config: Config
    tables: Tables
    scenes: SceneCatalog
    tw: TwData
    tariff: ChatPrice | None
    chat_limits: tuple[int, int]
    task_items: TaskItems | None
    normal_items: NormalItems | None
    diamond_items: DiamondItems | None
    limits: Limits | None
    festivals: p12_festival.Catalog | None


class World:
    def __init__(self, app):
        self.app = app
        self.players = {}
        if getattr(app, 'space', None) is not None:
            app.space.players = self.players
        self.npcs = {}
        self.entrance_npcs = {}
        self.monsters = {}
        # Visits keeps one public instance per map across trips and relogs.
        # Loading is per instance, even after its last static actor has died.
        self._wild_instances = {}
        self.reward_encounters = {}
        self.reward_tasks = set()
        self.kill_writes = {}
        self._automatic = set()
        self.epochs = count(1)
        self.visits = Visits(self)
        self.teams = Teams(self)
        self.p11_team = p12_combat_dungeon_gaps.TeamManager(self)
        self.festivals = None
        self.p11_pve = p11_dmj.Instances(self)
        self._war_task = None
        self.dungeons = p12_combat_dungeon_gaps.DungeonManager(self)
        self.piaomiaolu = piaomiaolu_instance.Instances(self)
        if app.config.catalog_items:
            app.cycled_task_bridge = chapter.start_cycle
        self.chat = None
        self.friends_lock = asyncio.Lock()
        self._reload_lock = asyncio.Lock()
        self.tables = None
        self._wardrobe = None
        self.reload_tables()
        if app.config.catalog_items:
            b2_xingdang_jail.install(self)

    async def start_activities(self):
        """Schedules belong to the local realm, independent of individual sessions."""
        if self.app.config.catalog_items and self._war_task is None:
            await self.festivals.start()
            await self.p11_pve.start()
            self._war_task = asyncio.create_task(self._war_loop(), name='p11-guild-and-treasure')

    async def _war_loop(self):
        interval = self.app.config.tick_seconds
        async with asyncio.TaskGroup() as group:
            group.create_task(self.app.periodic('festivals', interval, lambda: self.festivals.tick(),
                                                immediate=True), name='festival-refresh')
            group.create_task(self.app.periodic('wars', interval, lambda: wars.tick(self, time.time()),
                                                immediate=True), name='guild-war-tick')
            group.create_task(self.app.periodic('guild-sit', interval, lambda: guild_sit.expire(self),
                                                immediate=True), name='guild-sit-tick')
            group.create_task(self.app.periodic('bounty-jail', interval,
                                                lambda: b2_xingdang_jail.tick(self, time.time()),
                                                immediate=True), name='bounty-jail-tick')

    async def stop_activities(self):
        async def stop_group(task):
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                raise result

        # Preserve individual exceptions for Server.__aexit__, even on cancellation.
        task, self._war_task = self._war_task, None
        if task:
            await self.app._stop_step(stop_group, task)
        await self.app._stop_step(pvp.close, self)
        if self.festivals is not None:
            await self.app._stop_step(self.festivals.close)
        await self.app._stop_step(self.p11_pve.shutdown)

    def _refresh_periods(self, data, now):
        p9_zongpai.refresh(data, self.tw, now)
        p10_fuben_shop.refresh(data, self.tw, now)
        p10_inventory.refresh_cart(data, self.tw, now)

    @property
    def wardrobe(self):
        """Only simulator sessions and explicit training commands need these fixtures."""
        if self.app.config.exported_world:
            raise TableError('wardrobe', reason='fixture_disabled')
        if self._wardrobe is None:
            self._wardrobe = Wardrobe.load(tables=self.tables)
        return self._wardrobe

    @staticmethod
    def _read_tables(config, number):
        tw = TwData.load()
        scenes = SceneCatalog(tw)
        if config.exported_world:
            tables = catalog_world(scenes, number, auto_chapter=config.auto_chapter)
        else:
            tables = replace(Tables.load(config.world_table), schools=tw.schools())
        scene = tables.get('scenes', number)
        config = replace(config, spawn=scene['spawn'], yaw=scene['yaw'])
        tariff = tw.chat_price() if config.chat_tariff else None
        task_items = TaskItems.load(tw) if config.catalog_items else None
        normal_items = NormalItems.load(tw) if config.catalog_items else None
        diamond_items = DiamondItems.load(tw) if config.catalog_items else None
        if config.catalog_items:
            from . import battle_hits
            verify_catalog(CATALOG, tw)
            growth.check_tables(tw)
            battle_hits.prepare(tw)
            if config.auto_chapter:
                for name in ('xinshou_info', 'npc_navigate', 'pre_task_dialogs',
                             'slide_task_dialogs', 'finish_task_dialogs', 'rewards'):
                    if not tw.rows.get(name):
                        raise TableError(name, reason='missing_chapter_table')
            # Do not reopen a bag or a wardrobe under a changed table generation.
            for name in ('task_stuffs', 'stuff_items', 'equip_views', 'equip_view_to_items',
                         'equip_view_suits', 'equip_views_keys', 'equip_view_change_data', 'attach_info',
                         'cloth_color', 'cloth_color_plan_cost', 'cloth2_color', 'cloth3_color', 'part_info',
                         'player_exp_level', 'stuff_mp_hp_food', 'stuff_classify_config',
                         'equips', 'equip_type_name', 'jump_resume', 'jump_cost', 'jump_operation',
                         'mount_stuffs', 'ride_data', 'riding_mode_data', 'stuff_button_config',
                         'skill_panel', 'skill', 'avatar_skill_base', 'operation_config', 'buffs',
                         'npcshop_items', 'npcshop_open_time', 'refresh_config',
                         'chamber_items', 'chamber_limit_modes', 'chamber_parent_types', 'chamber_setting',
                         'chamber_type_items', 'chamber_types_name', 'stuff_item_no_to_type',
                         'gameplay_opening_btn_rule', 'gameplay_opening_rule', 'guider_section',
                         'guider_task', 'team_data', 'team_task', 'team_target_require', 'play_index'):
                if not tw.rows.get(name):
                    raise TableError(name, reason='missing_catalog')
            if tw.rows['equip_views'].keys() != tw.rows['equip_views_keys'].keys():
                raise TableError('equip_views_keys', reason='view_ids')
        limits = Limits.from_row(tables.get('movement', number)) if config.travel_checks else None
        festivals = p12_festival.Catalog(tw) if config.catalog_items else None
        return _TableSet(config, tables, scenes, tw, tariff, tw.chat_limits(), task_items,
                         normal_items, diamond_items, limits, festivals)

    def reload_tables(self):
        """Synchronous startup or offline check. Live consoles use refresh_tables."""
        self._install_tables(self._read_tables(self.app.config, self.app.space.number))

    async def refresh_tables(self):
        async with self._reload_lock:
            config = self.app.config
            candidate = await asyncio.to_thread(self._read_tables, config, self.app.space.number)
            if self.app.config is not config:
                raise TableError('export', reason='stale_generation')
            self._install_tables(candidate)

    def _install_tables(self, candidate):
        # No await between checking the current occupants and the generation swap.
        config, tables, scenes = candidate.config, candidate.tables, candidate.scenes
        tw, tariff, limits = candidate.tw, candidate.tariff, candidate.limits
        task_items, normal_items = candidate.task_items, candidate.normal_items
        scene = tables.get('scenes', self.app.space.number)
        wardrobe = Wardrobe.load(tables=tables) if self._wardrobe is not None else None
        changed = self.tables is not None and tw.rows.entries != self.tw.rows.entries
        if self.monsters and changed:
            if self.app.space.occupants or any(
                    mob.body.point.world_space is None or mob.body.resolving
                    for mob in self.monsters.values()):
                raise TableError('monsters', reason='remove_before_reload')
        if self.app.space.occupants and self.tables:
            if self._wardrobe != wardrobe:
                raise TableError('items', reason='players_in_scene')
            if config.catalog_items and tw.rows.entries != self.tw.rows.entries:
                raise TableError('export', reason='players_in_scene')
            if (tariff != self.chat_tariff or tables.schools != self.tables.schools
                    or candidate.chat_limits != self.chat.limits
                    or task_items and (task_items.slots != self.task_items.slots
                                       or normal_items.slots != self.normal_items.slots
                                       or candidate.diamond_items.slots != self.diamond_items.slots)):
                raise TableError('facts', reason='players_in_scene')
            if limits != self.limits:
                raise TableError('movement', scene['id'], reason='players_in_scene')
            if config.travel_checks and self.visits.routes(self.tables) != self.visits.routes(tables):
                raise TableError('visits', reason='players_in_scene')
        # A table row can turn an automatic spawn off or replace it. A manual
        # placement belongs to the console until explicitly removed.
        planned = {}
        automatic = set()
        for key, actor in self.npcs.items():
            if key in self._automatic:
                continue
            row = tables.get('placements', key)
            if row != self.tables.get('placements', key):
                raise TableError('placements', key, reason='remove_before_reload')
            planned[key] = actor
        for row in tables.placements(scene['id']):
            key = row['id']
            if key in planned:
                continue
            automatic.add(key)
            if key in self._automatic and row == self.tables.get('placements', key):
                planned[key] = self.npcs[key]
            else:
                planned[key] = self._npc(tables, row, None)
        chat = self.chat or Chat(limits=candidate.chat_limits, hostnum=config.server_id)
        outfits, gameplay, opening = Outfits(tw), GameplayCatalog(tw), Opening(tw)
        receiver = npc = None
        if config.catalog_items and config.auto_chapter and task_receiver.SCENE in tables.rows['scenes']:
            receiver = (self.task_receiver if self.tables and tw.rows.entries == self.tw.rows.entries
                        else task_receiver.actor(self.app, scenes))
            npc = (self.adventure_npc if self.tables and tw.rows.entries == self.tw.rows.entries
                   else adventure.actor(self.app, scenes))
        scholar = None
        if config.catalog_items and piaomiaolu_instance.ENTRANCE_SCENE in tables.rows['scenes']:
            scholar = (self.piaomiaolu_npc if self.tables and tw.rows.entries == self.tw.rows.entries
                       else piaomiaolu_instance.entrance_actor(self.app, scenes))
        entrances = {}
        if config.catalog_items:
            entrances = (self.entrance_npcs if self.tables and tw.rows.entries == self.tw.rows.entries
                         else entrance_npcs.actors(self.app, scenes))
        if candidate.festivals is not None:
            if self.festivals is None:
                self.festivals = p12_festival.FestivalEngine(self, catalog=candidate.festivals)
            else:
                self.festivals.rebind(candidate.festivals)
        self.task_receiver, self.adventure_npc, self.piaomiaolu_npc = receiver, npc, scholar
        self.entrance_npcs = entrances
        self.app.config, self.tables, self.scene, self.npcs = config, tables, scene, planned
        self.chat = chat
        self.chat.limits = candidate.chat_limits
        self.chat.space_cooldown = tw.space_cooldown if config.catalog_items and tariff else None
        self.tw, self.chat_tariff = tw, tariff
        self.task_items, self.normal_items = task_items, normal_items
        self.diamond_items = candidate.diamond_items
        self.scenes, self.outfits, self.gameplay = scenes, outfits, gameplay
        self.opening = opening
        self.limits = limits
        self._wardrobe = wardrobe
        self._automatic = automatic
        if changed:
            # Only idle automatic populations can pass the checks above.
            self.monsters.clear()
            self._wild_instances.clear()

    def _npc(self, tables, row, anchor):
        if row['scene'] != self.app.space.number or row['source'] != 'server':
            raise TableError('placements', row['id'], 'source', 'not_owned_here')
        template = tables.get('npcs', row['npc'])
        position, yaw = row['position'], row['yaw']
        if anchor is not None:
            # Temporary lab placement. The source table is never edited.
            x, y, z, heading = anchor.pose
            position = (x + 3.5*math.sin(heading), y, z + 3.5*math.cos(heading))
            yaw = (heading + math.pi) % (2*math.pi)
        entity = self.app.entity(template['kind'], new_id())
        data = {'No': template['id'], 'serial_id': row['serial'], 'base': {'GraphParameters': {}}}
        state = Properties(entity.guid, NPC, LIVE_VERSION, data)
        return Actor(entity, state, Stationary(position, yaw), row['id'], template['id'])

    def spawn(self, placement, anchor=None):
        if self.app.config.exported_world:
            if anchor is not None:
                raise TableError('placements', placement, reason='archive_position_required')
            self.scenes.placement(self.scene['id'], placement)
        row = self.tables.get('placements', placement)
        if placement in self.npcs:
            return self.npcs[placement]
        actor = self._npc(self.tables, row, anchor)
        self.npcs[placement] = actor
        return actor

    def remove(self, placement):
        self._automatic.discard(placement)
        return self.npcs.pop(placement, None)

    async def _load_world_monsters(self, player):
        """Start a public population on confirmed arrival. server-only draft."""
        scene = player.actor.body.spaceno
        space = self.visits.instances.get(scene)
        if (not space or self._wild_instances.get(scene) == space or player.pending
                or (player.space_id or self.app.space.id) != space
                or not public_map(self.tw, scene) or self.visits.is_dungeon(scene)):
            return
        async with self._reload_lock:
            if self._wild_instances.get(scene) == space:
                return
            # A console placement made before entry is a single-actor
            # diagnostic. Timed boss/event pools use their own string keys.
            if any(s == scene and type(key) is int and mob.body.point.world_space is None
                   for (s, key), mob in self.monsters.items()):
                return
            points = await asyncio.to_thread(world_points, self.tw, scene, space)
            if (self.visits.instances.get(scene) != space
                    or self.players.get(player.actor.guid) is not player):
                return
            old = {key: mob for key, mob in self.monsters.items()
                   if key[0] == scene and mob.body.point.world_space is not None}
            if any(mob.body.resolving for mob in old.values()):
                return
            actors = {point.key: point.create(self.app) for point in points
                      if point.key in old or point.key not in self.monsters}
            for key, mob in old.items():
                mob.body.retired = True
                del self.monsters[key]
            self.monsters.update(actors)
            self._wild_instances[scene] = space

    async def spawn_monster(self, scene, serial, *, reservation=False):
        if not self.app.config.catalog_items:
            raise TableError('monsters', reason='catalog_required')
        self.tables.get('scenes', scene)
        tw = self.tw
        point = await asyncio.to_thread(MonsterPoint.load, tw, scene, serial, reservation)
        if tw is not self.tw:
            raise TableError('monsters', reason='stale_generation')
        if public_map(tw, scene) and not point.attackable:
            raise TableError('monsters', point.number, reason='not_attackable')
        key = point.key
        if key not in self.monsters:
            self.monsters[key] = point.create(self.app)
        return self.monsters[key]

    async def prepare(self, session, char, avatar):
        # Normal logout drains this before releasing the character. Never
        # load a stale document if the previous session's write failed.
        await kill_rewards.await_login_ready(self, char.id)
        if self.limits:
            if char.spaceno != self.scene['id']:
                raise MoveError('wrong_scene')
            self.limits.destination(char.position, char.yaw)
        actions = self.tables.rows.get('actions', {}).get(char.spaceno) if self.limits else None
        data = defaults(char, avatar.guid, self.app.config.server_id,
                        stamina=actions['stamina'] if actions else None)
        if self.app.config.jinling_trial:
            # Checkpoints replace persistent defaults, including completed tasks.
            from . import jinling_trial
            jinling_trial.initialize(data, self.tw)
            if self.app.config.skip_intro_rewards:
                data['base']['level'] = 1
                data['base']['exp'] = 0
                jinling_trial.grant_history_rewards(data, self)
        try:
            wardrobe = (self.wardrobe if session.is_simulator
                        and not self.app.config.exported_world else None)
            ordinary, tasks, tw = self.normal_items, self.task_items, self.tw
            diamonds = self.diamond_items

            schema = CATALOG if ordinary is not None else LIVE

            membership = (await self.app.db.chat(guild.mirror, self.app.codec, char.id)
                          if ordinary is not None and self.app.codec is not None else {})
            stalls = ({kind.root: await self.app.db.chat(trade.projection, kind, char.id)
                       for kind in (trade.PEDDLER, trade.MARKET)} if ordinary is not None else {})
            if schema is CATALOG:
                from . import p10_scene_actions, p11_fair_lunjian
                jieyi_view = await p8_jieyi.membership_view(self, char.id)
                roster = await self.app.db.chat(p11_fair_lunjian.roster, char.id)
                weather = p10_scene_actions.initial_weather(self, char.spaceno)
                festival_view = await self.festivals.login_view(char.id)

            combat = Combat()

            def restore(data):
                repaired = False
                if wardrobe is not None:
                    wardrobe.restore(data)
                if ordinary is not None:
                    base = data['base']
                    for key in ('school', 'body_type'):
                        value = getattr(char, key)
                        if base.setdefault(key, value) != value:
                            raise FieldError(('base', key), 'storage_conflict')
                    ordinary.initialize(data)
                    repaired = secret_book.restore(data, tw)
                    repaired = item_routing.restore_tabs(data, tw) or repaired
                    diamonds.initialize(data)
                    equipment.initialize(data, tw)
                    p9_equip_deep.refresh_view(data, tw)
                    repaired |= repair_unsafe_outfits(data, tw)
                    self.outfits.restore_live(data, int(time.time()))
                    refresh_shop(data, tw, int(time.time()))
                    repaired |= refresh_chamber(data, tw, int(time.time()))
                    tasks.initialize(data)
                    Combat.resolve_killer(tw, base)
                    if 'exp' not in base:
                        base['exp'] = tw.level_start(base['level'])
                    if 'jingmai_data' not in data:
                        data['jingmai_data'] = empty_plans()
                    for module in P4_MODULES:
                        if module is daily:
                            daily.initialize(data, tw, now=time.time())
                        else:
                            module.initialize(data, tw)
                    for module in (p7_pve, p7_xingdang, p7_life_craft, p7_fenxi):
                        module.initialize(data, tw)
                    guild.update_membership(data, membership)
                    guild_sit.refresh_day(data, tw, time.time())
                    duel_props.clear_stale_match(data)
                    lunjian.refresh_day(data[duel_props.ROOT], tw, time.time())
                    data['team'] = empty_team()
                    if schema is CATALOG:
                        repaired |= restore_p8(data, tw)
                        repaired |= p8_jieyi.restore_membership(data, jieyi_view)
                        # MoveProp listeners need an incremental run_mode change on the first tap.
                        data.setdefault('move_data', {'run_mode': 0})
                        data.setdefault('instance_data', default_instance_data())
                        drop = data.setdefault('drop_ascrip_data', {'refresh_ts': 0, 'num_map': {}})
                        drop.setdefault('refresh_ts', daily_reset_ts(time.time()))
                        drop.setdefault('num_map', {})
                        data.setdefault('votes', {})
                        data.setdefault('roll_votes', {})
                        restore_p9p11(data)
                        # Read the last persisted online time before gifts.login replaces it.
                        stamp = int(time.time())
                        b1_bag_daily.refresh(data, tw, stamp, login=True)
                        b2_guild_force.refresh(data, tw, stamp)
                        repaired |= bool(b2_xingdang_jail.login(data, tw, stamp))
                        b2_pvp_social.refresh(data, tw, stamp, login=True)
                        festival_props.install(data, festival_view)
                        # _weekly treats a zero epoch as first use, with no rewards
                        # or reset. Preserve real prior weeks for atomic settlement.
                        week = p11_dmj.week_start(tw, time.time())
                        for mode in p11_dmj.TRIALS:
                            if not data[mode]['_week_start']:
                                data[mode]['_week_start'] = week
                        # Include login projections in creation_props. The live watch
                        # still reconciles matches, roster changes and weather shifts.
                        p11_fair_lunjian.refresh(data, tw, int(time.time()))
                        p11_fair_lunjian.projection(self, data, char.id, roster)
                        if weather is not None:
                            data['weather']['current_weather'] = weather
                        xingshang_yabiao.project_goods(data)
                        self._refresh_periods(data, int(time.time()))
                    elif schema is not CATALOG:
                        for key in ('instance_data', 'drop_ascrip_data', 'votes', 'roll_votes'):
                            data.pop(key, None)
                    growth.initialize(data, tw, config=self.app.config)
                    recovery.advance(data, tw, recovery.wall_ms(), login=True)
                    repaired |= combat.restore_checkpoint(tw, data, char.spaceno, time.time())

                    now = time.time()
                    gifts.login(data, now)
                    mall_props.initialize(data, now, tw)
                    welfare_props.initialize(data, tw, now)
                    welfare.tick_login_fund(data, tw, now)
                    silver_bank.begin(data, tw, now)
                    trade_props.initialize(data, tw)
                    data.update(stalls)
                    zongmen_draw.initialize(data, tw)
                    qinggong.initialize(data, tw, now, schema=schema)
                    repaired |= mounts.initialize(data, tw, char.spaceno, int(now))
                    repaired |= replace_effects.initialize(data, tw, int(now))
                    repaired |= p8_achieve_book.repair_expired_chat_custom(data, tw, int(now))
                    repaired |= p8_achieve_book.restore_yayun(data, tw)
                    if self.app.config.auto_chapter:
                        data.setdefault('guides', guides.empty_bag())
                    if schema is CATALOG:
                        task_receiver.refresh(data, tw)
                        # avatar/misc.py:25; prevents bag_main from sending 31 clear_up RPCs per open.
                        data.setdefault('misc', {'init_clear_up_bag': True})

                # Keep a failed migration from committing a checkpoint that
                # can no longer be opened with the previous server.
                validate_live(data, schema)
                self._validate_inventory(data, session)
                if data['base']['level'] != char.level:
                    raise FieldError(('base', 'level'), 'storage_conflict')

                return repaired

            state = await self.app.db.load_properties(char.id, avatar.guid, schema, LIVE_VERSION,
                                                      data, post_restore=restore, migrations=MIGRATIONS)
        except Conflict as exc:
            raise FieldError((), 'storage_conflict') from exc
        restored = state.snapshot(View.OWNER)
        epoch = next(self.epochs)
        owner = state.join(session.session_id, epoch, avatar.guid)
        delivery = state.prepare(owner)
        peer = Entity('Avatar', avatar.wire_id, avatar.guid)
        actor = Actor(peer, state, char)
        view = Visibility(session, epoch, actor, owner)
        online = frozenset(p.session.char.id for p in self.players.values()) | {char.id}
        social = (await self.chat.restore(self.app.db, char.id, self.app.codec, online=online)
                  if self.app.config.catalog_items else None)
        props = creation_props(state, delivery, position=actor.transform(),
                               appearance=char.appearance, social=social)
        # WorldManager.get_nearest_transport:2517–2520 discards even active
        # rows without space_data. SpaceData:449 defaults activate_sres to an
        # empty map. Initialize on the owner at creation, before scene listeners.
        if self.app.config.catalog_items:
            props.props.extend(assignments({'reverse_aggro_table': {}}))
        props.props.extend(assignments({'space_data': {}}))
        travel = Travel.start(self.limits, time.monotonic()) if self.limits else None
        # Match the instance sent by PlayerAvatar.enter, including when a visitor returns home.
        player = Player(session, view, travel, combat=combat, space_id=self.app.space.id)
        if self.app.config.catalog_items:
            player.festival_stamp = festival_view['_stamp']
            if restored['base'].get('dead_client_info'):
                player.combat.restore_death(player)
            player.combat.enter_scene(self.tw, char.spaceno)
        return player, delivery, props

    async def relocate(self, player, args):
        """Local console only. Ordinary movement uses the same lock and scene."""
        actor, session = player.actor, player.session
        async with player.lock:
            if (self.players.get(actor.guid) is not player or session.state != 'IN_GAME'
                    or actor is not player.actor):
                raise MoveError('expired_player')
            if player.pending:
                raise MoveError('awaiting_arrival')
            scene_id = actor.body.spaceno
            if (len(args) == 1 and args[0].startswith(('monster:', 'reservation:', 'story:'))
                    and self.app.config.catalog_items):
                kind, _, value = args[0].partition(':')
                if not value.isdecimal() or not int(value):
                    raise MoveError('invalid_destination')
                if kind == 'story':
                    mob = next((m for m in player.view.private_monsters.values()
                                if m.template == int(value) and m.body.point.scene == scene_id), None)
                else:
                    key = -int(value) if kind == 'reservation' else int(value)
                    mob = self.monsters.get((scene_id, key))
                if mob is None or mob.body.retired or mob.body.died is not None:
                    raise MoveError('invalid_destination')
                xyz, yaw = mob.body.position, mob.body.yaw
            elif (self.adventure_npc and scene_id == adventure.SCENE
                  and args == [f'point{adventure.SERIAL}']):
                xyz, yaw = self.adventure_npc.body.position, self.adventure_npc.body.yaw
            elif args == ['task'] and self.app.config.catalog_items:
                xyz, yaw = task_target(self.tw, player)
            elif len(args) == 1:
                xyz, yaw = self.tables.marker(scene_id, args[0])
            elif len(args) in (3, 4) and player.travel and not self.app.config.exported_world:
                try:
                    xyz = tuple(map(float, args[:3]))
                    yaw = float(args[3]) if len(args) == 4 else actor.body.yaw
                except ValueError as exc:
                    raise MoveError('invalid_coordinates') from exc
            else:
                raise MoveError('invalid_destination')
            source = 'marker' if len(args) == 1 else 'coordinates'
            return await self.transform_locked(player, xyz, yaw, source=source)

    async def transform_locked(self, player, xyz, yaw, *, source):
        if not player.lock.locked() or player.pending:
            raise MoveError('awaiting_arrival')
        actor, session = player.actor, player.session
        scene_id = actor.body.spaceno
        if player.travel:
            player.travel.limits.destination(xyz, yaw)
        sent_at = time.monotonic()
        async with movement_delivery(session, reversible=True):
            await session.reply('on_transform_updated', list(map(float, xyz)), float(yaw))
        if self.players.get(actor.guid) is not player or session.state != 'IN_GAME':
            raise MoveError('expired_player')
        now = time.monotonic()
        before = tuple(actor.body.position)
        player.air.cancel(player, now, relocating=True)
        if self.app.config.catalog_items:
            await qinggong.tick_locked(self, player, now, interrupted=True, reset_water=True)
            await mounts.check_ground_locked(self, player)
        actor.activity.finish(cancelled=True)
        actor.body.position, actor.body.yaw = xyz, yaw
        if player.view.collection:
            player.view.collection.observe(actor)
        actor.stop_run(now, landing=True)
        if player.travel:
            player.travel.relocate(now, source=before, anchor=xyz, settle=True, sent_at=sent_at)
        session.log('protocol', event='local_relocation', scene=scene_id,
                    position=xyz, yaw=yaw, source=source)
        return dict(map=scene_id, position=xyz, yaw=yaw)

    def activate(self, player):
        if self.app.config.catalog_items:
            from . import story_monsters
            story_monsters.reconcile(self, player)
        key = player.actor.guid
        self.chat.remember(player.session.char.id)
        self.players[key] = player
        if self.app.config.catalog_items:
            self.teams.online(player)
        if player.actor.properties.has_root('bath'):
            player.perfume_expiry = player.actor.properties.snapshot_root(
                'bath', View.OWNER).get('perfume_expire_ts', 0)
        login_revision = player.actor.properties.revision
        player.task = asyncio.create_task(self._watch(player, login_revision), name=f'world-view-{key}')

    def _avatars(self, scene_id, viewer, simulator=None):
        if not self.app.config.share_avatars:
            return {}
        space_id = getattr(viewer, 'space_id', None)
        return {key: p.actor for key, p in self.players.items()
                if not p.pending and p.actor.body.spaceno == scene_id
                and (viewer is None or getattr(p, 'space_id', None) == space_id)
                and (simulator is not False or not p.actor.properties.has_root('wardrobe'))}

    def candidates(self, scene_id=None, *, simulator=None, viewer=None, radius=None):
        scene_id = self.scene['id'] if scene_id is None else scene_id
        if self.app.config.catalog_items:
            if scene_id == self.tw.get('jieyu_data', 1)['scene']:
                return b2_xingdang_jail.rescue_candidates(self, viewer, scene_id)
            if self.piaomiaolu.supported(scene_id):
                return (self.piaomiaolu.candidates_for(viewer) or {}) if viewer else {}
            for manager in (self.p11_pve, self.p11_team.dummy):
                if manager.supported(scene_id):
                    return (manager.candidates_for(viewer) or {}) if viewer else {}
            if scene_id == wars.CAVE_SPACE:
                return {}
            if scene_id == wars.FORCE_SPACE:
                if not getattr(viewer, 'space_id', None):
                    return {}
                actors = wars.force_candidates(self, viewer)
                actors.update(self._avatars(scene_id, viewer))
                return actors
            # The ordinary duel can use the same map as the fair mode.
            if pvp.battle_for(self, viewer) or scene_id not in lunjian.arenas(self.tw):
                scoped = pvp.candidates_for(self, scene_id, viewer)
                if scoped is not None:
                    return scoped
            if scene_id in lunjian.arenas(self.tw):
                return (lunjian_battle.candidates_for(self, viewer) or {}) if viewer else {}
            if scene_id == self.tw.get('guild_sit_config', 588)['map_id']:
                if not getattr(viewer, 'space_id', None):
                    return {}
                members = self._avatars(scene_id, viewer)
                members = p12_pvp_guild_gaps.limit_sit_visibility(viewer, members)
                return members | guild.steward_candidates(self, viewer)
            if scene_id == self.tw.rows['zongmen_scene_birth_conf'][1]['space_no']:
                return {}
        if (self.dungeons is not None and self.app.config.catalog_items
                and self.visits.is_dungeon(scene_id)):
            if viewer is None or viewer.actor.body.spaceno != scene_id:
                return {}
            # Dungeon scenes never expose global NPCs or monsters of another instance.
            return self.dungeons.candidates_for(viewer) or {}
        result = ({npc.guid: npc for npc in self.npcs.values()}
                  if scene_id == self.scene['id'] else {})
        if scene_id == task_receiver.SCENE and self.task_receiver:
            result[self.task_receiver.guid] = self.task_receiver
        if scene_id == adventure.SCENE and self.adventure_npc:
            result[self.adventure_npc.guid] = self.adventure_npc
        if scene_id == piaomiaolu_instance.ENTRANCE_SCENE and self.piaomiaolu_npc:
            result[self.piaomiaolu_npc.guid] = self.piaomiaolu_npc
        if self.app.config.catalog_items and viewer is not None:
            result.update(self.festivals.candidates(scene_id))
            result.update(p10_scene.candidates(self, scene_id))
            result.update(b3_scene_interact.candidates(self, viewer, scene_id))
            result.update(p9_jianghu_world.candidates(self, viewer, scene_id))
            result.update(life_skills.candidates(self, viewer, scene_id))
            result.update(xingshang_yabiao.scene_candidates(self, viewer, scene_id))
            result.update(assassination.candidates(self, viewer, scene_id))
            result.update(b2_xingdang_jail.bowl_candidates(self, viewer, scene_id))
            if point := wars.visible_treasure(self, viewer):
                result[point.guid] = point
            guide = self.piaomiaolu.task_entrance(viewer, scene_id)
            if guide is not None:
                result[guide.guid] = guide
        if self.app.config.catalog_items:
            residents = self.entrance_npcs.nearby(scene_id, viewer, radius)
            if residents:
                owned = {a.placement for a in result.values()
                         if a.entity.kind in ('Npc', 'BattleNpc') and a.placement is not None}
                result.update((g, a) for g, a in residents.items() if a.placement not in owned)
        if self.monsters:
            result.update(public_candidates(self.monsters, scene_id, viewer))
        result.update(self._avatars(scene_id, viewer, simulator))
        return result

    async def flush_owner(self, player):
        """Send pending scene properties and events while this viewer is locked."""
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        # Dismounting during departure can also request an owner update.
        if player.pending or player.pending_finish or self.players.get(player.actor.guid) is not player:
            return
        number = player.actor.body.spaceno
        scene = self.visits.scene(number)
        candidates = self.candidates(number, simulator=player.session.is_simulator, viewer=player,
                                     radius=scene['leave'])
        if self.app.config.catalog_items:
            candidates = candidates | self.p11_team.field_candidates(player)
        await player.view.flush(candidates, scene)
        if self.app.config.catalog_items:
            await pvp.flush_visible(self, player)
        # PickStuffHandler._show_one_stuff calls get_stuff_by_ID(ID), so emit only after flush.
        pending_fast_use = getattr(player, 'pending_fast_use', None)
        pending_reward_toasts = getattr(player, 'pending_reward_toasts', None)
        pending_got_new = getattr(player, 'pending_got_new', None)
        if ((pending_fast_use or pending_reward_toasts or pending_got_new)
                and not player.pending and not getattr(player, 'pending_finish', None)
                and self.players.get(player.actor.guid) is player
                and player.session.state == 'IN_GAME'):
            if pending_reward_toasts:
                toasts = pending_reward_toasts[:]
                pending_reward_toasts.clear()
                for payload in toasts:
                    await player.session.reply('rpc_reward_recieve', payload)
            if pending_got_new:
                got_new = pending_got_new[:]
                pending_got_new.clear()
                for equip_no, ids in got_new:
                    await player.session.reply('rpc_stuff_got_new', 0,
                                               {'No': equip_no, 'id_list': ids})
            if pending_fast_use:
                events = pending_fast_use[:]
                pending_fast_use.clear()
                for fast_type, payload in events:
                    await player.session.reply('rpc_stuff_fast_use', fast_type, payload)

    async def _watch(self, player, login_revision):
        session = player.session
        try:
            if self.app.config.catalog_items:
                await guild.reconcile(self, player)
                await self.p11_pve.on_relogin(player)
                # Escrow credits and stall projections use this character's lock.
                # Other players and mail are handled only after releasing it.
                async with player.lock:
                    if self.players.get(player.actor.guid) is not player or session.state != 'IN_GAME':
                        return
                    await kill_rewards.recover_locked(self, player, login_revision=login_revision)
                    receipts = [await trade.claim(self, player)]
                    for kind in (trade.PEDDLER, trade.MARKET):
                        receipts.append(await trade.refresh(self, player, kind))
                    if any(receipts):
                        await trade.deliver(session, player, [r for r in receipts if r], [])
                    stamp = int(time.time())
                    day = day_play.game_day(self.tw, stamp)
                    await day_play.settle_expired_locked(self, player, stamp)
                    await wars.recover_locked(self, player)
                    await wars.recover_force_locked(self, player)
                    await b2_guild_force.recover_locked(self, player)
                    await pvp.recover_locked(self, player)
                await trade.flush_mail(self.app)
            while session.state == 'IN_GAME':
                async with player.lock, asyncio.timeout(5):
                    if session.state != 'IN_GAME':
                        return
                    now = time.monotonic()
                    # Both deadlines release the same story gate. Only the
                    # chapter service can authorize a previously earned exit.
                    expired = (player.air.expire_pending_movie(player, now)
                               or player.air.expire_playback(player, now))
                    if expired is not None:
                        await chapter.movie_expired_locked(self, player, expired)
                    recovered = await player.air.tick(player, now)
                    player.actor.activity.tick(now)
                    if player.task_arrival:
                        await chapter.resolve_arrival_locked(self, player, now)
                    if player.arrival_deadline:
                        await self.visits.expire_locked(player)
                    if not player.pending:
                        if self.app.config.catalog_items:
                            stamp = int(time.time())
                            today = day_play.game_day(self.tw, stamp)
                            if today > day:
                                await self._rollover_locked(player, stamp, day, today)
                                day = today
                            await zongmen.tick_locked(self, player)
                            await b2_pvp_social.tick_locked(self, player, stamp)
                            await b2_xingdang_jail.tick_locked(self, player, stamp)
                            await self._load_world_monsters(player)
                            if player.guild_effect_epoch != player.view.epoch and not player.combat.dead:
                                await p12_pvp_guild_gaps.recover_effects_locked(self, player, stamp)
                            await player.combat.tick(player)
                            await qinggong.tick_locked(self, player, now, interrupted=recovered)
                            await mounts.expire_locked(self, player, int(time.time()))
                            await p10_scene.tick_locked(self, player, now)
                            await b3_scene_interact.tick_locked(self, player, now)
                            if player.bath_session or (player.perfume_expiry and player.perfume_expiry <= stamp):
                                await bath.tick_locked(self, player)
                            if (player.check_task_completion
                                    or player.task_completion_epoch != player.view.epoch):
                                await chapter.settle_ready_locked(self, player)
                            await recovery.tick(self, player)
                            if self.adventure_npc and player.actor.properties.has_root('adventure'):
                                await adventure.expire_locked(self, player)
                                await p9_jianghu_adventure.expire_locked(self, player)
                                await task_collection.tick_locked(self, player, time.monotonic())
                            await self.outfits.expire(self, player, int(time.time()))
                            await replace_effects.expire_locked(self, player, int(time.time()))
                            await self.teams.tick_locked(player)
                            await b3_jianghu_story.tick_locked(self, player)
                            await b4_scenes_team_login.project_locked(self, player)
                        await self.flush_owner(player)
                if (session.state == 'IN_GAME' and self.app.config.catalog_items
                        and not player.pending):
                    async with asyncio.timeout(5):
                        await player.combat.tick_unlocked(player)
                await asyncio.sleep(self.app.config.tick_seconds)
        except (ConnectionError, TimeoutError):
            await session.conn.close()
        except Exception as exc:
            self.app.gaps.error(exc, session)
            session.log('errors', event='world_delivery', reason=type(exc).__name__)
            await session.conn.close()

    async def _rollover_locked(self, player, stamp, previous, today):
        await day_play.settle_expired_locked(self, player, stamp)

        def refresh(data):
            self._refresh_periods(data, stamp)
            refresh_shop(data, self.tw, stamp)
            daily.initialize(data, self.tw, now=stamp)
            b1_bag_daily.refresh(data, self.tw, stamp)
            b2_guild_force.refresh(data, self.tw, stamp)
            b2_xingdang_jail.refresh(data, self.tw, stamp)
            b2_pvp_social.refresh(data, self.tw, stamp)
            return b'period_refresh'

        key = f'period:{player.session.char.id.hex()}:{today.toordinal()}'
        receipt = await self.change_locked(player, key, refresh)
        await self.app.db.delivered(receipt)
        if day_play.week_of(previous) != day_play.week_of(today):
            await self.dungeons.sync_times_locked(player)
        if not pvp.busy(self, player):
            await pvp.season_refresh_locked(self, player, stamp)

    async def leave(self, session):
        player = self.players.get(session.entity.guid)
        if player is None or player.session is not session:
            return
        del self.players[session.entity.guid]
        self.visits.cancel_arrival(player)
        failures = []

        @contextmanager
        def attempt():
            try:
                yield
            except Exception as exc:
                failures.append(exc)

        if self.app.config.catalog_items:
            for offline in (self.piaomiaolu.on_player_offline, self.p11_pve.on_player_offline):
                with attempt():
                    offline(player)
            for offline in (pvp.on_player_offline, b2_pvp_social.leave, p10_scene.leave,
                            lunjian_battle.on_player_offline):
                with attempt():
                    offline(self, player)
            with attempt():
                guild_sit.hall(self).seats.pop(session.char.id, None)
        if self.dungeons is not None:
            with attempt():
                self.dungeons.on_player_offline(player)
        if self.app.config.catalog_items:
            with attempt():
                self.teams.offline(player)
        ended = time.time()
        tasks = [t for t in (player.task, player.mail_login_task, player.mail_watch_task) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        with attempt():
            player.view.release()
        if self.app.config.catalog_items:
            with attempt():
                await friends.offline(self, player)
        # Keep the character reserved until any in-progress commit completes.
        async with player.lock:
            if session.char.id in getattr(self, 'kill_writes', ()):
                await p10_scene.finish_locked(kill_rewards.flush_checkpoints(self, player),
                                              'logout-kill-checkpoint')
            if self.app.config.catalog_items and not getattr(session, 'checkpoint_invalid', False):
                with attempt():
                    await self._logout_locked(player, ended)
        if self.app.config.catalog_items:
            with attempt():
                await lunjian_battle.settle_disconnect(self, player)
        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup('World logout failures', failures)

    async def _logout_locked(self, player, ended):
        changes = (qinggong.logout_change(player, ended), mounts.logout_change(player, self.tw),
                   gifts.logout_change(player, ended), b2_xingdang_jail.logout_change(player, ended),
                   player.combat.logout_change(player, ended))
        if any(changes):
            def save(state):
                return b'+'.join(change(state) for change in changes if change is not None)

            receipt = await self._commit_locked(player, uuid4().hex, save)
            await self.app.db.delivered(receipt)

    def _validate_inventory(self, state, session):
        validate_offer(state, self.tw if self.normal_items is not None else None)
        if self.app.config.catalog_items:
            guides.validate(state, self.tw)
            item_settings.validate(state, self.tw)
            self.diamond_items.validate_inventory(state)
            secret_book.validate_inventory(state, self.tw)
        if BAG in state:
            if self.task_items is None:
                raise FieldError((BAG,), 'catalog_required')
            self.task_items.validate(state)
        if self.app.config.exported_world:
            if 'wardrobe' in state:
                raise FieldError(('wardrobe',), 'fixture_disabled')
            if self.app.config.catalog_items:
                self.outfits.validate_live(state)
                equipment.validate(state, self.tw)
                mounts.validate(state, self.tw)
            if state[NORMAL_BAG]:
                if self.normal_items is None:
                    raise FieldError((NORMAL_BAG,), 'catalog_required')
                self.normal_items.validate(state)
        elif not session.is_simulator and ('wardrobe' in state or state[NORMAL_BAG]):
            raise FieldError(('wardrobe',), 'simulator_only')
        elif 'wardrobe' in state:
            self.wardrobe.validate(state)

    async def change(self, guid, operation, mutate):
        """A synchronous handler edits a plain dict on a detached transaction copy."""
        player = self.players.get(guid)
        if player is None:
            raise ValueError('Player is offline')
        async with player.lock:
            return await self.change_locked(player, operation, mutate)

    async def change_locked(self, player, operation, mutate, *, extra_commit=None, defer_kill=False):
        """Keep validation, debit and publication under the caller's character lock."""
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        guid = player.actor.guid
        if self.players.get(guid) is not player or player.session.state != 'IN_GAME':
            raise ValueError('Expired character session')
        if defer_kill and not operation.startswith('kill:'):
            raise ValueError('Expected a monster kill operation')

        return await self._commit_locked(player, operation, mutate, extra_commit=extra_commit,
                                         defer_kill=defer_kill)

    async def _commit_locked(self, player, operation, mutate, *, extra_commit=None, defer_kill=False):
        # Also used by leave() after the session is unpublished but before the
        # character reservation is released. No RPC can enter through this path.
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        guid = player.actor.guid

        def checked(state):
            old_school = state['base'].get('school')
            old_body_type = state['base'].get('body_type')
            old_level = state['base']['level']
            result = mutate(state)
            if self.app.config.catalog_items:
                base = state['base']
                if base['level'] > old_level and base['level'] > level_cap.realm_cap(self.tw, self.app.config):
                    raise FieldError(('base', 'level'), 'level_cap')
                if old_school != base['school']:
                    story_tasks.change_school(state, self.tw, old_school, int(time.time()))
                if base.get('body_type') != old_body_type:
                    repair_unsafe_outfits(state, self.tw)
                    dyeing.refresh(self.tw, state)
                p9_equip_deep.refresh_view(state, self.tw)
                xingshang_yabiao.project_goods(state)
                growth.recalculate(state, self.tw, config=self.app.config)
                recovery.cancel_on_death(state, self.tw)
                task_receiver.refresh(state, self.tw)
                guild_tasks.refresh_materials(state)
            validate_live(state, player.actor.properties.schema)
            self._validate_inventory(state, player.session)
            return result

        state = player.actor.properties
        track_fast_use = (self.app.config.catalog_items
                          and hasattr(player, 'pending_fast_use')
                          and self.players.get(guid) is player
                          and player.session.state == 'IN_GAME'
                          and not getattr(player, 'pending_finish', None))
        prev_base = (state.snapshot_root('base', View.OWNER)
                     if track_fast_use and state.has_root('base') else None)
        prev_normal = (state.snapshot_root(NORMAL_BAG, View.OWNER)
                       if track_fast_use and state.has_root(NORMAL_BAG) else None)
        prev_equip = (state.snapshot_root(equipment.BAG, View.OWNER)
                      if track_fast_use and state.has_root(equipment.BAG) else None)
        prev_worn = (state.snapshot_root(equipment.WORN, View.OWNER)
                     if track_fast_use and state.has_root(equipment.WORN) else None)

        async def commit():
            previous = player.actor.body.level
            try:
                if defer_kill:
                    receipt = kill_rewards.enqueue(self, player, operation, checked, extra_commit)
                else:
                    if getattr(self, 'kill_writes', None):
                        await kill_rewards.flush_checkpoints(self, player, peers=extra_commit is not None)
                    receipt = await self.app.db.commit_properties(state, operation, checked,
                                                                  extra_commit=extra_commit)
            except (TariffRejected, OutfitError, SettlementInterrupted, zongmen.Refused,
                    p8_jieyi.InsufficientSilver,
                    guild.GuildError, p12_festival.rules.Refused, p12_festival.InvalidPlan):
                raise
            except Exception as exc:
                self.app.gaps.error(exc, player.session)
                raise
            if self.app.config.catalog_items and hasattr(player, 'check_task_completion'):
                player.check_task_completion = True
            identity = state.snapshot_root('base', View.OWNER)
            for key in ('level', 'school', 'body_type'):
                if key in identity:
                    setattr(player.actor.body, key, identity[key])
                    setattr(player.session.char, key, identity[key])
            if self.app.config.catalog_items and player.actor.body.level > previous:
                growth.levelup(player.actor)
            if track_fast_use and self.players.get(guid) is player and player.session.state == 'IN_GAME':
                curr_base = state.snapshot_root('base', View.OWNER) if state.has_root('base') else {}
                curr_normal = state.snapshot_root(NORMAL_BAG, View.OWNER) if state.has_root(NORMAL_BAG) else {}
                curr_equip = state.snapshot_root(equipment.BAG, View.OWNER) if state.has_root(equipment.BAG) else {}
                prev_state = {'base': prev_base or {}, NORMAL_BAG: prev_normal or {},
                              'equip_stuffs_data': prev_equip or {}}
                curr_state = {'base': curr_base, NORMAL_BAG: curr_normal,
                              'equip_stuffs_data': curr_equip}
                toast = reward_toast_payload(self.tw, prev_state, curr_state, prev_worn or {})
                if toast is not None:
                    player.pending_reward_toasts.append(toast)
                got_new = new_equip_got_events(self.tw, prev_equip or {}, curr_equip, prev_worn or {})
                if got_new:
                    player.pending_got_new.extend(got_new)
                player.pending_fast_use.extend(
                    fast_use_events(self.tw, prev_normal or {}, curr_normal,
                                    prev_equip or {}, curr_equip, prev_worn or {}))
            return receipt

        if defer_kill:
            # This branch has no suspension point. Publish the owner fields
            # before the hit packet, leaving disk I/O to the ordered worker.
            return await commit()

        # SQLite may already have committed when the caller is cancelled.
        # Finish publishing under the same character lock before allowing a
        # new operation or reconnect. Repeated cancellation cannot skip this.
        return await p10_scene.finish_locked(commit(), f'world-commit-{guid}')
