"""Wave P8-C achievement, book, yayun roots and chat cosmetic children. server-only draft.

TW 63.1.1.79 property declarations (hexm/common/property_define/):
- avatar/achievement.py: AchievementProp root flag 10; achievements/finish_achievements/
  achieve_point/showing_achievements/tag_achievements flag 10.
- avatar/stuffs.py: BookStuffsGot/BookRewardGot are empty subclasses; the roots carry flag 10.
- avatar/yayun.py: YayunAchieve root flag 10; achievements/charm_score/charm_level/
  new_achievements/part_score/show_ts/ver flag 10; d_dyeing_used flag 9 (SERVER_ONLY|PERSISTENT).
- avatar/yayun_shop.py: shopBag is a bag of {count}; the root carries flag 10.
- avatar/chat.py: custom_show_expire_ts/custom_show_extra flag 10.
- other_avatar/chat.py: custom_show flag 12 (ALL_CLIENTS|PERSISTENT).

Only roots and fields this branch writes are declared. `chat`, `book_stuffs_got` and
`book_reward_got` already exist in sync/live.R2_ROOTS and are not redeclared here;
CHAT_CHILDREN is what the Merger merges under the existing chat root. The R2 chat
root stays PRIVATE, so an observer never projects the custom_show child.
"""
import re

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import ItemBag, Rule

# yayun_custom_consts.CUSTOM_TYPE_TO_KEY_MAP, in type order 1..9.
CUSTOM_KEYS = ('touxiang', 'liaotiankuang', 'mingzi_diban', 'geren_huizhang',
               'chat_background', 'custom_bg', 'head_icon', 'custom_appellation',
               'custom_player_bg')
SYNC = PRIVATE | KEEP        # flag 10
PUBLIC_KEEP = PUBLIC | KEEP  # flag 12
HIDDEN = SERVER | KEEP       # flag 9


def _ints(flags=SYNC):
    return Rule(dict, flags, keys=(int,), item=Rule(int, flags))


# R2 live._UNLOCKS, same shape: int key -> int flag.
_UNLOCKS = _ints()
_ACHIEVEMENT_STATE = Rule(dict, SYNC, children={
    'finish': Rule(int, SYNC),
    'reward': Rule(int, SYNC),
    'time': Rule(int, SYNC),
})
# yayun_service:229-249 looks up str(it_or) on AchieveItem, or 'count'
# for dyes. The keys are collection requirements, not bag instances.
_YAYUN_ACHIEVEMENT = Rule(dict, SYNC, keys=(str,), string_key=re.compile(r'[0-9]+'),
                           item=Rule(int, SYNC), children={
                               'finish': Rule(int, SYNC), 'count': Rule(int, SYNC)})
# yayun_consts.get_new_achievements_group: 'is_group_init' selects the saved order;
# every other key is a group whose value keeps an 'index'.
_YAYUN_GROUP_KEY = re.compile(r'[0-9]+')

ROOTS = {
    'achievement': Rule(dict, SYNC, children={
        'achievements': Rule(dict, SYNC, keys=(str,), item=_ACHIEVEMENT_STATE),
        'finish_achievements': Rule(list, SYNC, item=Rule(int, SYNC)),
        'achieve_point': Rule(int, SYNC),
        # JieyiAchievementService:275,383 reads these through jieyi_data.
        # Neither is an avatar/achievement.py wire property. Keep the
        # per-character ledger even across changes of sworn team.
        'season_to_score': Rule(dict, HIDDEN, keys=(int,), item=_ints(HIDDEN)),
        'season_claims': Rule(dict, HIDDEN, keys=(int,), item=_ints(HIDDEN)),
        'showing_achievements': Rule(list, SYNC, item=Rule(int, SYNC)),
        'tag_achievements': Rule(list, SYNC, item=Rule(int, SYNC)),
    }),
    'fetch_book_reward_got': _UNLOCKS,
    'yayun_achieve': Rule(dict, SYNC, children={
        'achievements': Rule(dict, SYNC, keys=(str,), item=_YAYUN_ACHIEVEMENT),
        'charm_score': Rule(int, SYNC),
        'charm_level': Rule(int, SYNC),
        'new_achievements': Rule(
            dict, SYNC, keys=(str,), string_key=_YAYUN_GROUP_KEY,
            children={'is_init': Rule(int, SYNC), 'is_group_init': Rule(int, SYNC)},
            item=Rule(dict, SYNC, children={'index': Rule(int, SYNC)})),
        'part_score': Rule(dict, SYNC, keys=(str,), item=Rule(int, SYNC)),
        'show_ts': Rule(int, SYNC),
        'ver': Rule(int, SYNC),
        'd_dyeing_used': _ints(HIDDEN),
    }),
    # avatar/yayun_shop.shopBag inherits CommonShop's private refresh stamps.
    'yayun_shop_data': ItemBag(dict, SYNC, keys=(int,), children={
        'ts_refresh_week': Rule(int, SYNC), 'ts_refresh_month': Rule(int, SYNC),
    }, item=Rule(dict, SYNC, children={'count': Rule(int, SYNC)})),
    # Server-only reading progress for rpc_finish_read_book. The reward flag stays in
    # the R2 book_reward_got root; neither is read by the client.
    'book_read_got': _ints(HIDDEN),
}

CHAT_CHILDREN = {
    'custom_show': Rule(dict, PUBLIC_KEEP,
                        children={key: Rule(int, PUBLIC_KEEP) for key in CUSTOM_KEYS}),
    'custom_show_expire_ts': Rule(dict, SYNC,
                                  children={key: _UNLOCKS for key in CUSTOM_KEYS}),
    'custom_show_extra': Rule(dict, SYNC, children={
        'custom_player_bg': Rule(dict, SYNC,
                                 children={'invisible_to_self': Rule(bool, SYNC)}),
    }),
}

# Merged into the existing R2 activity_info root by the Merger; yayun_reback_avatar
# reads reward_theme/data_index from this child.
ACTIVITY_CHILDREN = {
    'yayun_reback_info': Rule(dict, SYNC, children={
        'data_index': Rule(int, SYNC),
        'reward_theme': Rule(list, SYNC, item=Rule(int, SYNC)),
    }),
}

# tw_permissions._GROUPS additions. chat needs both declarations: expire/extra live on
# avatar/chat.Chat (flag 10) while custom_show lives on other_avatar/chat.Chat (flag 12).
PERMISSIONS_GROUPS = {
    'chat': ('avatar/chat.Chat', 'other_avatar/chat.Chat'),
    'achievement': ('avatar/achievement.AchievementProp',),
    'yayun_achieve': ('avatar/yayun.YayunAchieve',),
    'yayun_shop_data': ('avatar/common_shop_item.CommonShop', 'avatar/yayun_shop.shopBag'),
}


def ensure_yayun(data):
    ya = data.setdefault('yayun_achieve', {})
    ya.setdefault('achievements', {})
    ya.setdefault('charm_score', 0)
    ya.setdefault('charm_level', 0)
    ya.setdefault('new_achievements', {})
    ya.setdefault('part_score', {})
    ya.setdefault('show_ts', 0)
    ya.setdefault('ver', 0)
    ya.setdefault('d_dyeing_used', {})
    return ya


def restore(data):
    """Add missing P8-C roots and chat cosmetic maps without replacing saved values."""
    ach = data.setdefault('achievement', {})
    ach.setdefault('achievements', {})
    ach.setdefault('finish_achievements', [])
    ach.setdefault('achieve_point', 0)
    ach.setdefault('season_to_score', {})
    ach.setdefault('season_claims', {})
    ach.setdefault('showing_achievements', [])
    ach.setdefault('tag_achievements', [])
    data.setdefault('fetch_book_reward_got', {})
    data.setdefault('book_read_got', {})
    ensure_yayun(data)
    data.setdefault('yayun_shop_data', {})
    # yayun_reback_open_index[1].data_index; the tab hides itself outside its window.
    reback = data.setdefault('activity_info', {}).setdefault('yayun_reback_info', {})
    reback.setdefault('data_index', 1)
    reback.setdefault('reward_theme', [])
    chat = data.get('chat')
    if isinstance(chat, dict):
        chat.setdefault('custom_show', {})
        expiry = chat.setdefault('custom_show_expire_ts', {})
        for key in CUSTOM_KEYS:
            expiry.setdefault(key, {})
        chat.setdefault('custom_show_extra', {})
