"""Read the user's typed export in place. No access to packages or client code."""
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
from types import MappingProxyType

from hjyy.config import ROOT
from .tables import BUILD, TableError, unique
from .tw_contracts import EXPORT, M2DE, read_reviewed, research_lock
from .tw_table_loader import load_table_with_meta

EXTRA = EXPORT / 'supplements/tw-typed-extra'
OPENING = EXPORT / 'supplements/tw-typed-opening'
STUFFS = EXPORT / 'supplements/tw-typed-stuffs'
ATTACHMENTS = EXPORT / 'supplements/tw-typed-attachments'
SHOP = EXPORT / 'supplements/tw-typed-shop'
GROWTH = EXPORT / 'supplements/tw-typed-growth'
JUEXUE = EXPORT / 'supplements/tw-typed-juexue'
BATTLE = EXPORT / 'supplements/tw-typed-battle'
JIANGNAN = EXPORT / 'supplements/tw-typed-jiangnan'
SCHOOL = EXPORT / 'supplements/tw-typed-school'
RIDING = EXPORT / 'supplements/tw-typed-riding'
DYES = EXPORT / 'supplements/tw-typed-dyes'
CHAPTER = EXPORT / 'supplements/tw-typed-chapter'
DIALOGS = EXPORT / 'supplements/tw-typed-dialogs'
LOCAL_NPC = EXPORT / 'supplements/tw-typed-local-npc'
CORE_ATTRS = EXPORT / 'supplements/tw-typed-core-attrs'
ADVENTURE = EXPORT / 'supplements/tw-typed-adventure'
ADVENTURE_LINKS = EXPORT / 'supplements/tw-typed-adventure-links'
COLLISION = EXPORT / 'supplements/tw-typed-collision'
CHAMBER = EXPORT / 'supplements/tw-typed-chamber'
STUFF_TYPES = EXPORT / 'supplements/tw-typed-stuff-types'
EQUIPMENT_TEAM = EXPORT / 'supplements/tw-typed-equipment-team'
STUFF_SUBTYPES = EXPORT / 'supplements/tw-typed-stuff-subtypes'
REFINE_LIMITS = EXPORT / 'supplements/tw-typed-refine-limits'
TEAM_TARGETS = EXPORT / 'supplements/tw-typed-team-targets'
EQUIP_TEAM_LINKS = EXPORT / 'supplements/tw-typed-equip-team-links'
MIWEN = EXPORT / 'supplements/tw-typed-miwen'
MIWEN_SCENE = EXPORT / 'supplements/tw-typed-miwen-scene'
JUEXUE_ITEMS = EXPORT / 'supplements/tw-typed-juexue-items'
CANGHAI = EXPORT / 'supplements/tw-typed-canghai'
POTENTIAL = EXPORT / 'supplements/tw-typed-potential'
SECRET_BOOK = EXPORT / 'supplements/tw-typed-secret-book'
SECRET_BOOK_EXP = EXPORT / 'supplements/tw-typed-secret-book-exp'
JINGMAI = EXPORT / 'supplements/tw-typed-jingmai'
STORY_DEBATE = EXPORT / 'supplements/tw-typed-story-debate'
STORY_SPACES = EXPORT / 'supplements/tw-typed-story-spaces'
EQUIP_GROWTH = EXPORT / 'supplements/tw-typed-equip-growth'
MAIL = EXPORT / 'supplements/tw-typed-mail'
DUNGEON_69 = EXPORT / 'supplements/tw-typed-dungeon-69'
P3_BOSS = EXPORT / 'supplements/tw-typed-p3-boss'
P3_STORY_WORLD = EXPORT / 'supplements/tw-typed-p3-story-world'
P3_EQUIP_OPS = EXPORT / 'supplements/tw-typed-p3-equip-ops'
P3_TITLE = EXPORT / 'supplements/tw-typed-p3-title'
P4_ZONGMEN = EXPORT / 'supplements/tw-typed-p4-zongmen'
P4_DAILY = EXPORT / 'supplements/tw-typed-p4-daily'
P4_BINDINGS = EXPORT / 'supplements/tw-typed-p4-bindings'
P4_GUILD = EXPORT / 'supplements/tw-typed-p4-guild'
P4_PIAOMIAOLU = EXPORT / 'supplements/tw-typed-p4-piaomiaolu'
P4_FORCES = EXPORT / 'supplements/tw-typed-p4-forces'
P4_SCHOOL = EXPORT / 'supplements/tw-typed-p4-school'
P4_RANK = EXPORT / 'supplements/tw-typed-p4-rank'
P4_LUNJIAN = EXPORT / 'supplements/tw-typed-p4-lunjian'
P5_TRANSPORT = EXPORT / 'supplements/tw-typed-p5-transport'
P5_XINGDANG = EXPORT / 'supplements/tw-typed-p5-xingdang'
P5_REWARDS = EXPORT / 'supplements/tw-typed-p5-rewards'
GIFTS = EXPORT / 'supplements/tw-typed-gifts'
CHARGE = EXPORT / 'supplements/tw-typed-charge'
P6_MALL = EXPORT / 'supplements/tw-typed-p6-mall'
P6_TRADE_AUCTION = EXPORT / 'supplements/tw-typed-p6-trade-auction'
P6_WELFARE_GROW = EXPORT / 'supplements/tw-typed-p6-welfare-grow'
P6_ZONGMEN = EXPORT / 'supplements/tw-typed-p6-zongmen'
P6_WELFARE_CLAIMS = EXPORT / 'supplements/tw-typed-p6-welfare-claims'
P6_DISCIPLE = EXPORT / 'supplements/tw-typed-p6-disciple'
P7_PVE = EXPORT / 'supplements/tw-typed-p7-pve'
P7_XINGDANG = EXPORT / 'supplements/tw-typed-p7-xingdang'
P7_LIFE_CRAFT = EXPORT / 'supplements/tw-typed-p7-life-craft'
P7_FENXI = EXPORT / 'supplements/tw-typed-p7-fenxi'
MONEY_EXCHANGE = EXPORT / 'supplements/tw-typed-money-exchange'
P8_MINGGE = EXPORT / 'supplements/tw-typed-p8-mingge'
P8_XINGZHEN = EXPORT / 'supplements/tw-typed-p8-xingzhen'
P8_ACHIEVE_BOOK = EXPORT / 'supplements/tw-typed-p8-achieve-book'
P8_SOCIAL = EXPORT / 'supplements/tw-typed-p8-social'
DUNGEON_FLOW = EXPORT / 'supplements/tw-typed-dungeon-flow'
R3_MISC = EXPORT / 'supplements/tw-typed-r3-misc'
P9_EQUIP_DEEP = EXPORT / 'supplements/tw-typed-p9-equip-deep'
P9_ZONGPAI_CAP = EXPORT / 'supplements/tw-typed-p9-zongpai-cap'
P9_ZONGPAI_PYC = EXPORT / 'supplements/tw-typed-p9-zongpai-pyc'
P9_GUANSHAN = EXPORT / 'supplements/tw-typed-p9-guanshan'
P9_STORY_129 = EXPORT / 'supplements/tw-typed-p9-story-129'
P10_SHENBING = EXPORT / 'supplements/tw-typed-p10-shenbing'
P10_DUNGEONS_129 = EXPORT / 'supplements/tw-typed-p10-dungeons-129'
P11_DMJ_PVE = EXPORT / 'supplements/tw-typed-p11-dmj-pve'
P11_DMJ_PYC = EXPORT / 'supplements/tw-typed-p11-dmj-pyc'
P11_PVP_GUILD = EXPORT / 'supplements/tw-typed-p11-pvp-guild'
P9_ADVENTURE_ENTRANCES = EXPORT / 'supplements/tw-typed-p9-adventure-entrances'
P9_WORLD_BUTTONS = EXPORT / 'supplements/tw-typed-p9-world-buttons'
P9_WORLD_TRIGGERS = EXPORT / 'supplements/tw-typed-p9-world-triggers'
P9_CORE_DEPENDENCIES = EXPORT / 'supplements/tw-typed-p9-core-dependencies'
P9_CORE_PYC = EXPORT / 'supplements/tw-typed-p9-core-pyc'
P10_CORE_DEPENDENCIES = EXPORT / 'supplements/tw-typed-p10-core-dependencies'
P10_SHENBING_CORE = EXPORT / 'supplements/tw-typed-p10-shenbing-core'
P10_P11_ENTRANCES = EXPORT / 'supplements/tw-typed-p10-p11-entrances'
P11_LOCAL_PLAY = EXPORT / 'supplements/tw-typed-p11-local-play'
P11_FORCE_VAULT = EXPORT / 'supplements/tw-typed-p11-force-vault'
P11_LOCAL_PYC = EXPORT / 'supplements/tw-typed-p11-local-pyc'
P12_FESTIVAL = EXPORT / 'supplements/tw-typed-p12-festival'
P12_CORE_GAPS = EXPORT / 'supplements/tw-typed-p12-core-gaps'
P12_CORE_PYC = EXPORT / 'supplements/tw-typed-p12-core-pyc'
B1_SKILLS_WUXUE = EXPORT / 'supplements/tw-typed-b1-skills-wuxue'
B1_EQUIP_COMBAT = EXPORT / 'supplements/tw-typed-b1-equip-combat'
B1_BAG_DAILY = EXPORT / 'supplements/tw-typed-b1-bag-daily'
B1_PYC = EXPORT / 'supplements/tw-typed-b1-pyc'
B2_GUILD_FORCE = EXPORT / 'supplements/tw-typed-b2-guild-force'
B2_XINGDANG_JAIL = EXPORT / 'supplements/tw-typed-b2-xingdang-jail'
B2_ZONGMEN = EXPORT / 'supplements/tw-typed-b2-zongmen'
B2_PVP_SOCIAL = EXPORT / 'supplements/tw-typed-b2-pvp-social'
B2_PYC = EXPORT / 'supplements/tw-typed-b2-pyc'
B3_JIANGHU_STORY = EXPORT / 'supplements/tw-typed-b3-jianghu-story'
B3_COLLECT_LOOK = EXPORT / 'supplements/tw-typed-b3-collect-look'
B3_SCENE_INTERACT = EXPORT / 'supplements/tw-typed-b3-scene-interact'
B3_PYC = EXPORT / 'supplements/tw-typed-b3-pyc'
B4_DUMMY_TEAM = EXPORT / 'supplements/tw-typed-b4-dummy-team'
B4_STORY_SCENES = EXPORT / 'supplements/tw-typed-b4-story-scenes'
WILD_MOUNTS = EXPORT / 'supplements/tw-typed-wave2d1-wild-mounts'
WAVE3E = EXPORT / 'supplements/tw-typed-wave3e'
WAVE3A1_PIAOMIAOLU = EXPORT / 'supplements/tw-typed-wave3a1-piaomiaolu'
WAVE3B_BATTLEFIELDS = EXPORT / 'supplements/tw-typed-wave3b-battlefields'
WAVE3D1_LIFE_XINGDANG = EXPORT / 'supplements/tw-typed-wave3d1-life-xingdang'
WAVE3D2_JAIL = EXPORT / 'supplements/tw-typed-wave3d2-jail'
WAVE2D2_RENWUZHI = EXPORT / 'supplements/tw-typed-wave2d2-renwuzhi'
FLIGHT = EXPORT / 'supplements/tw-typed-flight'
DUNGEON_DIALOG = EXPORT / 'supplements/tw-typed-dungeon-dialog'
WAVE5C_MINGGE_BRIDGE = EXPORT / 'supplements/tw-typed-wave5c-mingge-bridge'
WAVE6B_BIND_MALL = EXPORT / 'supplements/tw-typed-wave6b-bind-mall'
WAVE7D_SHOPS_EFFECTS = EXPORT / 'supplements/tw-typed-wave7d-shops-effects'
WAVE9A_SENSITIVE = EXPORT / 'supplements/tw-typed-wave9a-sensitive'
EW10C_SCLETTER = EXPORT / 'supplements/tw-typed-ew10c-scletter'
EW9C_BATH = EXPORT / 'supplements/tw-typed-ew9c-bath'
EW9C_WATER = EXPORT / 'supplements/tw-typed-ew9c-bath-pyc'
WAVE9C_FISHPOINT = EXPORT / 'supplements/tw-typed-wave9c-fishpoint'
EW3D_SMALLGIFT = EXPORT / 'supplements/tw-typed-ew3d-smallgift'
EW4A_LOOK_PLAN = EXPORT / 'supplements/tw-typed-ew4a-look-plan'
EW5D_P2TABLES = EXPORT / 'supplements/tw-typed-ew5d-p2tables'
EW5D_P2TABLES_PYC = EXPORT / 'supplements/tw-typed-ew5d-p2tables-pyc'
GROUP_SIZES = {EXTRA: 4, OPENING: 5, STUFFS: 6, ATTACHMENTS: 1, SHOP: 2,
               GROWTH: 6, JUEXUE: 1, BATTLE: 2, JIANGNAN: 2,
               SCHOOL: 2,
               RIDING: 1,
               DYES: 4,
               CHAPTER: 4,
               DIALOGS: 4,
               LOCAL_NPC: 4,
               CORE_ATTRS: 1,
               ADVENTURE: 4, ADVENTURE_LINKS: 3,
               COLLISION: 1,
               CHAMBER: 6,
               STUFF_TYPES: 1,
               EQUIPMENT_TEAM: 14,
               STUFF_SUBTYPES: 1,
               REFINE_LIMITS: 3,
               TEAM_TARGETS: 2,
               EQUIP_TEAM_LINKS: 3,
               MIWEN: 3,
               MIWEN_SCENE: 1,
               JUEXUE_ITEMS: 1,
               CANGHAI: 5,
               POTENTIAL: 4,
               SECRET_BOOK: 11, SECRET_BOOK_EXP: 1,
               JINGMAI: 7, STORY_DEBATE: 2, STORY_SPACES: 45,
               EQUIP_GROWTH: 7, MAIL: 3, DUNGEON_69: 15,
               P3_BOSS: 5, P3_STORY_WORLD: 44, P3_EQUIP_OPS: 2, P3_TITLE: 4,
               P4_ZONGMEN: 45, P4_DAILY: 20, P4_BINDINGS: 1, P4_GUILD: 44, P4_FORCES: 2, P4_SCHOOL: 1,
               P4_PIAOMIAOLU: 26, P4_RANK: 5, P4_LUNJIAN: 17,
               P5_TRANSPORT: 47, P5_XINGDANG: 7, GIFTS: 2, CHARGE: 2, P5_REWARDS: 3,
               P6_MALL: 9, P6_TRADE_AUCTION: 22, P6_WELFARE_GROW: 26, P6_ZONGMEN: 26,
               P6_WELFARE_CLAIMS: 5, P6_DISCIPLE: 3,
               P7_PVE: 14, P7_XINGDANG: 76, P7_LIFE_CRAFT: 33, P7_FENXI: 4,
               MONEY_EXCHANGE: 1,
               P8_MINGGE: 6, P8_XINGZHEN: 42, P8_ACHIEVE_BOOK: 22, P8_SOCIAL: 37,
               DUNGEON_FLOW: 16, R3_MISC: 1,
               P9_EQUIP_DEEP: 27, P9_ZONGPAI_CAP: 11, P9_ZONGPAI_PYC: 13,
               P9_GUANSHAN: 3, P9_STORY_129: 110,
               P10_SHENBING: 34, P10_DUNGEONS_129: 134,
               P11_DMJ_PVE: 152, P11_DMJ_PYC: 2, P11_PVP_GUILD: 46,
               P9_CORE_DEPENDENCIES: 16, P9_CORE_PYC: 2, P10_CORE_DEPENDENCIES: 24,
               P11_LOCAL_PLAY: 54, P11_LOCAL_PYC: 4, P9_WORLD_TRIGGERS: 2, P11_FORCE_VAULT: 3,
               P9_ADVENTURE_ENTRANCES: 2, P10_SHENBING_CORE: 5, P10_P11_ENTRANCES: 2,
               P9_WORLD_BUTTONS: 1, P12_FESTIVAL: 42, P12_CORE_GAPS: 52, P12_CORE_PYC: 4,
               B1_SKILLS_WUXUE: 32, B1_EQUIP_COMBAT: 36, B1_BAG_DAILY: 59, B1_PYC: 11,
               B2_GUILD_FORCE: 45, B2_XINGDANG_JAIL: 32, B2_ZONGMEN: 28,
               B2_PVP_SOCIAL: 34, B2_PYC: 1,
               B3_JIANGHU_STORY: 66, B3_COLLECT_LOOK: 42, B3_SCENE_INTERACT: 24, B3_PYC: 5,
               B4_STORY_SCENES: 107, B4_DUMMY_TEAM: 36,
               FLIGHT: 289, DUNGEON_DIALOG: 1, WILD_MOUNTS: 3,
               WAVE3E: 11, WAVE3A1_PIAOMIAOLU: 42, WAVE3B_BATTLEFIELDS: 9, WAVE3D1_LIFE_XINGDANG: 7,
               WAVE3D2_JAIL: 4, WAVE2D2_RENWUZHI: 17, WAVE5C_MINGGE_BRIDGE: 6,
               WAVE6B_BIND_MALL: 2, WAVE7D_SHOPS_EFFECTS: 8, WAVE9A_SENSITIVE: 2,
               WAVE9C_FISHPOINT: 1, EW3D_SMALLGIFT: 1, EW4A_LOOK_PLAN: 4,
               EW5D_P2TABLES: 17, EW5D_P2TABLES_PYC: 1, EW9C_BATH: 2, EW9C_WATER: 1,
               EW10C_SCLETTER: 1}
INT_KEY_GROUPS = {EW10C_SCLETTER, EW9C_BATH, EQUIP_GROWTH, MAIL, DUNGEON_69, P3_BOSS, P3_STORY_WORLD, P3_EQUIP_OPS,
                  P4_SCHOOL, P4_FORCES, P4_DAILY, P4_PIAOMIAOLU, P4_LUNJIAN, P5_TRANSPORT, P5_XINGDANG,
                  GIFTS, P5_REWARDS, P6_MALL, P6_TRADE_AUCTION, P6_WELFARE_GROW, P6_WELFARE_CLAIMS,
                  P7_PVE, P7_FENXI, MONEY_EXCHANGE,
                  P8_MINGGE, P8_ACHIEVE_BOOK, DUNGEON_FLOW, R3_MISC,
                  P9_ZONGPAI_CAP, P9_STORY_129, P10_DUNGEONS_129, P11_DMJ_PVE, P11_PVP_GUILD,
                  P9_CORE_DEPENDENCIES, P11_LOCAL_PLAY, P9_WORLD_TRIGGERS, P9_ADVENTURE_ENTRANCES,
                  P10_SHENBING_CORE, P10_P11_ENTRANCES, P9_WORLD_BUTTONS, B4_STORY_SCENES,
                  FLIGHT, DUNGEON_DIALOG, WILD_MOUNTS,
                  WAVE3E, WAVE3A1_PIAOMIAOLU, WAVE3B_BATTLEFIELDS, WAVE3D1_LIFE_XINGDANG,
                  WAVE3D2_JAIL, WAVE2D2_RENWUZHI, WAVE6B_BIND_MALL, WAVE9A_SENSITIVE, EW3D_SMALLGIFT,
                  EW4A_LOOK_PLAN, EW5D_P2TABLES}
SCRIPT_KEYS = {JUEXUE: ('tuple',), LOCAL_NPC: ('int',), ADVENTURE_LINKS: ('int',),
               STUFF_TYPES: ('int',), STUFF_SUBTYPES: ('int',), SECRET_BOOK_EXP: ('int',),
               P4_BINDINGS: ('int',), P9_ZONGPAI_PYC: ('tuple',), P11_DMJ_PYC: ('int', 'tuple'),
               P9_CORE_PYC: ('int', 'str'), P11_LOCAL_PYC: ('int', 'tuple'),
               P12_CORE_PYC: ('int', 'str'), B1_PYC: ('int', 'str', 'tuple'),
               B2_PYC: ('tuple',),
               B3_PYC: ('int', 'str', 'tuple'), WAVE9C_FISHPOINT: ('int',),
               EW5D_P2TABLES_PYC: ('tuple',), EW9C_WATER: ('int',)}
# Both 18-row tables have nine scalar keys and nine tuple keys. A mixed
# group does not ordinarily grant mixed keys within any individual table.
MIXED_KEY_TABLES = {(P11_LOCAL_PYC, name): ('int', 'tuple') for name in
                    ('fair_lunjian_equip', 'fair_lunjian_diamond')}
MIXED_KEY_TABLES[B1_PYC, 'character_core_attr2prop'] = ('int', 'str')
SCRIPT_FORMATS = {(B3_PYC, 'collect_main_task_story_npc_dialogs'): 'pyc_static:dict_data',
                  (B3_PYC, 'connected_spaces'): 'pyc_static:columns_index_table',
                  (ADVENTURE_LINKS, 'adventure_finish'): 'pyc_static:columns_index_table',
                  (SECRET_BOOK_EXP, 'secret_book_exp'): 'pyc_static:columns_index_table',
                  (P12_CORE_PYC, 'main_task_chains'): 'pyc_static:dict_data',
                  (P12_CORE_PYC, 'rewards_switch_index'): 'pyc_static:module_vars',
                  (P12_CORE_PYC, 'world_common_new_status_state'): 'pyc_static:dict_table'}
SUPPLEMENTS = tuple(GROUP_SIZES)
SUPPLEMENT_LOCK = ROOT / 'data/tw_supplements.json'
TABLE_NAME = re.compile(r'[a-z][a-zA-Z0-9_]*(?:\.[a-z][a-zA-Z0-9_]*)*')


class MissingTwData(FileNotFoundError):
    """An absent runtime dependency, distinct from an invalid table or checksum."""


def require_runtime_data(*, server=False):
    """Check paths before opening a lab database. ExportRows still validates every file."""
    for folder in (EXPORT, M2DE, *SUPPLEMENTS):
        kind = '研究数据' if folder in (EXPORT, M2DE) else '补表'
        for directory in (folder, folder / 'tables'):
            if not directory.is_dir():
                raise MissingTwData(f'缺少台服 {BUILD} {kind}目录 {directory}')
        manifest = folder / 'exported_tables_manifest.json'
        if not manifest.is_file():
            raise MissingTwData(f'缺少台服 {BUILD} {kind}清单 {manifest}')
    if server:
        for name in ('rpc_catalog_full.json', 'tw_sync_events.json', 'tw_property_schema_full.json'):
            path = EXPORT / name
            if not path.is_file():
                raise MissingTwData(f'缺少台服 {BUILD} 客户端协议文件 {path}')


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    path: Path
    rows: int
    source: str
    digest: str
    size: int
    stamp: tuple
    source_ref: str | None = None
    key_type: str | tuple[str, ...] | None = None
    col_count: int | None = None


def _stamp(file):
    st = file.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _integer(n):
    return type(n) is int and n >= 0


def _key_labels(value):
    return list(value) if isinstance(value, (tuple, list)) else [value]


WALLETS = ROOT / 'data/tw_wallets.json'
WALLET_DIGEST = 'c26a165992399fa2c05641932ceb0ad6e28bc1b02394e3ba0dd454ae19da3621'


def wallet_catalog():
    if WALLETS.resolve() != WALLETS:
        raise TableError('wallets', reason='redirected_lock')
    raw = WALLETS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != WALLET_DIGEST:
        raise TableError('wallets', reason='file_checksum')
    doc = json.loads(raw, object_pairs_hook=unique)
    if doc.get('build') != BUILD:
        raise TableError('wallets', reason='build')
    return {int(k): v for k, v in doc['base'].items()}, frozenset(doc['festival'])


def supplement_lock():
    """Read only the reviewed metadata. Store neither table contents nor archive paths."""
    if SUPPLEMENT_LOCK.resolve() != SUPPLEMENT_LOCK:
        raise TableError('supplements', reason='redirected_lock')
    doc = json.loads(SUPPLEMENT_LOCK.read_bytes(), object_pairs_hook=unique)
    groups = doc.get('groups') if type(doc) is dict else None
    if (type(groups) is not dict or doc.get('build') != BUILD or doc.get('encoding') != 'typed'
            or doc.get('source') != 'bin_table' or set(groups) != {p.name for p in SUPPLEMENTS}):
        raise TableError('supplements', reason='invalid_lock')
    seen = set()
    for folder, count in GROUP_SIZES.items():
        members = groups[folder.name]
        if type(members) is not dict or len(members) != count:
            raise TableError(folder.name, reason='invalid_group')
        key_types = ('int',) if folder in INT_KEY_GROUPS else SCRIPT_KEYS.get(folder, ('str', 'int'))
        for name, item in members.items():
            if name in seen:
                raise TableError(name, reason='duplicate_table_source')
            script = folder in SCRIPT_KEYS
            mixed = MIXED_KEY_TABLES.get((folder, name))
            source = SCRIPT_FORMATS.get((folder, name), 'pyc_static:tagged' if script else 'bin_table')
            location = (r'hexm/client/data/' + re.escape(name.replace('.', '/')) + r'\.py \([0-9a-f]{2}/[0-9a-f]{32}\)'
                        if script else r'HD/bin_table/index[0-9]+#[0-9]+')
            if (not TABLE_NAME.fullmatch(name) or type(item) is not dict
                    or item.get('source', 'bin_table') != source
                    or (item.get('key_type') != list(mixed) if mixed
                        else item.get('key_type') not in key_types)
                    or type(item.get('source_ref')) is not str
                    or not re.fullmatch(location, item['source_ref'])
                    or not all(_integer(item.get(k)) for k in ('bytes', 'row_count', 'col_count'))
                    or not all(type(item.get(k)) is str and re.fullmatch('[0-9a-f]{64}', item[k])
                               for k in ('sha256', 'file_sha256'))):
                raise TableError(name, reason='invalid_lock')
            seen.add(name)
    return groups


def files(root, *, locked=None):
    if (locked is not None or root == M2DE) and Path(root).resolve() != Path(root).absolute():
        raise TableError('supplements', reason='redirected_directory')
    root = Path(root).resolve(strict=True)
    manifest = root / 'exported_tables_manifest.json'
    if locked is not None and manifest.is_symlink():
        raise TableError('supplements', reason='redirected_manifest')
    reviewed = root == M2DE
    if reviewed:
        catalog = read_reviewed('m2de_supplement/exported_tables_manifest.json')
    else:
        catalog = json.loads(manifest.read_bytes(), object_pairs_hook=unique)
    if (not isinstance(catalog, dict) or catalog.get('build') != BUILD
            or catalog.get('encoding') != 'typed' or catalog.get('failed_count') != 0
            or not isinstance(catalog.get('exported'), list) or not catalog['exported']):
        raise TableError('manifest', reason='build')
    entries = {}
    for item in catalog['exported']:
        name = item.get('table') if type(item) is dict else None
        if (type(name) is not str or not TABLE_NAME.fullmatch(name) or name in entries
                or item.get('file') != f'tables/{name}.json'
                or not _integer(item.get('row_count')) or not _integer(item.get('bytes'))
                or type(item.get('source')) is not str or type(item.get('sha256')) is not str
                or not re.fullmatch('[0-9a-f]{64}', item['sha256'])):
            raise TableError('manifest', reason='invalid_entry')
        file = root / item['file']
        if file.resolve() != file or not file.is_file() or file.stat().st_size != item['bytes']:
            raise TableError(name, reason='file_mismatch')
        stamp = _stamp(file)
        if reviewed:
            expected_sha = research_lock()['tables'].get(name)
            if (hashlib.sha256(file.read_bytes()).hexdigest() != expected_sha
                    or _stamp(file) != stamp):
                raise TableError(name, reason='file_checksum')
        expected = {}
        if locked is not None:
            expected = locked.get(name)
            if (expected is None or item['source'] != expected.get('source', 'bin_table')
                    or not _integer(item.get('col_count'))
                    or item.get('key_types') != _key_labels(expected['key_type'])
                    or any(item.get(k) != expected[k]
                           for k in ('bytes', 'row_count', 'col_count', 'sha256'))):
                raise TableError(name, reason='supplement_mismatch')
            if (hashlib.sha256(file.read_bytes()).hexdigest() != expected['file_sha256']
                    or _stamp(file) != stamp):
                raise TableError(name, reason='file_checksum')
        key_type = expected.get('key_type')
        entries[name] = Entry(name, file, item['row_count'], item['source'], item['sha256'],
                              item['bytes'], stamp, expected.get('source_ref'),
                              tuple(key_type) if type(key_type) is list else key_type,
                              expected.get('col_count'))
    if reviewed and entries.keys() != research_lock()['tables'].keys():
        raise TableError(root.name, reason='incomplete_group')
    if locked is not None and entries.keys() != locked.keys():
        raise TableError(root.name, reason='incomplete_group')
    if (len(entries) != catalog.get('exported_count')
            or sum(e.rows for e in entries.values()) != catalog.get('total_rows')
            or sum(e.size for e in entries.values()) != catalog.get('total_bytes')):
        raise TableError('manifest', reason='totals')
    return MappingProxyType(entries)


def _checked(entry):
    if _stamp(entry.path) != entry.stamp:
        raise TableError(entry.name, reason='export_changed')
    # The manifest hashes the sorted, compact UTF-8 rows, not the JSON file.
    doc = json.loads(entry.path.read_bytes(), object_pairs_hook=unique)
    if type(doc) is not dict or type(doc.get('rows')) is not list:
        raise TableError(entry.name, reason='rows')
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                               allow_nan=False)
    digest = hashlib.sha256(encoder.encode(doc['rows']).encode('utf8')).hexdigest()
    del doc
    if digest != entry.digest:
        raise TableError(entry.name, reason='row_checksum')
    meta, rows = load_table_with_meta(entry.path, expected_build=BUILD)
    if entry.source_ref is not None and (meta.get('source_ref') != entry.source_ref
                                         or meta.get('key_types') != _key_labels(entry.key_type)
                                         or sorted({type(k).__name__ for k in rows}) != meta['key_types']
                                         or len(meta.get('columns', ())) != entry.col_count):
        raise TableError(entry.name, reason='source_metadata')
    if (meta.get('encoding') != 'typed' or meta.get('table') != entry.name
            or meta.get('row_count') != entry.rows or len(rows) != entry.rows
            or meta.get('sha256') != digest or meta.get('source') != entry.source
            or _stamp(entry.path) != entry.stamp):
        raise TableError(entry.name, reason='metadata')
    return rows


# Retain the immutable bodies of one complete generation across local
# sessions. Entry still includes file stamps and digests. A reload cannot
# reuse a modified row, even if the relative file path did not change.
_cached = lru_cache(maxsize=sum(GROUP_SIZES.values()) + 95)(_checked)


def catalog_files(root=EXPORT, *, extra=None, m2=False):
    """Only the reviewed supplement directories may extend the original export."""
    entries = dict(files(root))
    folders = extra if isinstance(extra, (tuple, list)) else (() if extra is None else (extra,))
    groups = supplement_lock() if folders else {}
    for folder in folders:
        folder = Path(folder).absolute()
        if folder == Path(root).absolute():
            raise TableError(min(entries), reason='duplicate_table_source')
        if folder not in SUPPLEMENTS:
            raise TableError('supplements', reason='unexpected_directory')
        additional = files(folder, locked=groups[folder.name])
        duplicate = entries.keys() & additional.keys()
        if duplicate:
            raise TableError(min(duplicate), reason='duplicate_table_source')
        entries.update(additional)
    if m2:
        if Path(root) != EXPORT:
            raise TableError('m2de', reason='unexpected_directory')
        for name, entry in files(M2DE).items():
            if name in entries:
                prior = entries[name]
                if (name != 'move_speed' or prior.path.parent.parent != EXTRA
                        or prior.path.read_bytes() != entry.path.read_bytes()):
                    raise TableError(name, reason='duplicate_table_source')
                continue
            entries[name] = entry
    return MappingProxyType(entries)


class ExportRows(Mapping):
    """One generation of a manifest. Eager file checks, lazy immutable table bodies."""
    def __init__(self, root=EXPORT, *, extra=None, m2=False):
        self.entries = catalog_files(root, extra=extra, m2=m2)
        self._loaded = {}

    def __iter__(self):
        return iter(self.entries)

    def __len__(self):
        return len(self.entries)

    def __contains__(self, key):
        return key in self.entries

    def __getitem__(self, key):
        if key not in self._loaded:
            self._loaded[key] = _cached(self.entries[key])
        return self._loaded[key]

    def source(self, name):
        return self.entries[name].path.name
