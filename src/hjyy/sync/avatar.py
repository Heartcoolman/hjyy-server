"""Small, explicitly reviewed subset for offline tests. M2 §§2.2–2.4, M1 §3.3."""
from .schema import Flag, Rule

SCHEMA_VERSION = 1
PUBLIC = Flag.ALL_CLIENTS
PRIVATE = Flag.OWN_CLIENT
KEEP = Flag.PERSISTENT
SERVER = Flag.SERVER_ONLY

# Test equipment metadata belongs only to its owner. An unlocked style maps
# to a palette number here. Its transient RGB values live on the worn view.
WARDROBE = Rule(dict, PRIVATE | KEEP, children={
    'next_id': Rule(int, PRIVATE | KEEP),
    'original_hide_weapon': Rule(bool, PRIVATE | KEEP),
    'had_dress_views': Rule(bool, PRIVATE | KEEP),
    'unlocked': Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP)),
})

# The internal test shape is not a claim about unverified client container paths.
VIEW = Rule(dict, PUBLIC | KEEP, children={
    'index': Rule(int, PUBLIC | KEEP),
    'dyeing_color': Rule(list, PUBLIC, item=Rule(int, PUBLIC)),
})
ITEM = Rule(dict, PRIVATE | KEEP, children={
    'No': Rule(int, PRIVATE | KEEP),
    'index': Rule(int, PRIVATE | KEEP),
    'wrap_count': Rule(int, PRIVATE | KEEP),
    'stuff_add_ts': Rule(int, PRIVATE | KEEP),
    'ts_got': Rule(int, SERVER),
})
AVATAR = Rule(dict, PUBLIC | KEEP, children={
    'equip_views': Rule(dict, PUBLIC | KEEP, children={
        'hide_weapon': Rule(bool, PUBLIC | KEEP),
        'standing_version': Rule(int, PUBLIC | KEEP),
        'dress_views': Rule(dict, PUBLIC | KEEP, keys=(int,), item=VIEW),
    }),
    'jump': Rule(dict, PRIVATE | KEEP, children={'JP': Rule(int, PRIVATE | KEEP)}),
    'aoi_data': Rule(dict, SERVER, children={'tag': Rule(str, SERVER)}),
    'normal_stuffs_data': Rule(dict, PRIVATE | KEEP, keys=(int, str, bytes), item=ITEM),
    'skill_runtime': Rule(dict, PRIVATE, children={
        'skill2mf': Rule(dict, PRIVATE, keys=(int,), item=Rule(dict, PRIVATE, children={
            'ts': Rule(int, PRIVATE),
            'ids': Rule(list, PRIVATE, item=Rule(int, PRIVATE)),
        })),
        'skill_rec': Rule(dict, SERVER, keys=(int,), item=Rule(int, SERVER)),
    }),
    # This conservative root blocks even public-looking children. M0 builds its own
    # explicit identity snapshot, which must never be reused for another observer.
    'base': Rule(dict, SERVER, children={
        'nickname': Rule(str, PUBLIC), 'school': Rule(int, PUBLIC),
        'body_type': Rule(int, PUBLIC), 'level': Rule(int, PUBLIC),
        'gold': Rule(int, PRIVATE),
    }),
})


# A separate, owner-only M0 bootstrap contract. Deliberately not inherited by AVATAR.
LOGIN = Rule(dict, PRIVATE, children={
    'base': Rule(dict, PRIVATE, children={
        'nickname': Rule(str, PRIVATE), 'level': Rule(int, PRIVATE),
        'school': Rule(int, PRIVATE), 'body_type': Rule(int, PRIVATE),
        'server_hostnum': Rule(int, PRIVATE), 'face_info_version': Rule(int, PRIVATE),
        'face_info': Rule(bytes, PRIVATE),
        'GraphParameters': Rule(dict, PRIVATE),
    }),
    'hostnum': Rule(int, PRIVATE),
    'attr': Rule(dict, PRIVATE, children={
        'HP': Rule(int, PRIVATE), 'HP_MAX': Rule(int, PRIVATE),
    }),
    # Only empty task collections are supported until there is a task store.
    'tasks_data': Rule(dict, PRIVATE),
    'tasks_finish_map': Rule(dict, PRIVATE),
})


def initial_state():
    return {'equip_views': {'hide_weapon': False, 'standing_version': 0, 'dress_views': {}},
            'jump': {'JP': -1}, 'normal_stuffs_data': {}, 'aoi_data': {'tag': ''},
            'skill_runtime': {'skill2mf': {}, 'skill_rec': {}}}


def catalog_extensions():
    """Only the full TW avatar uses these extensions, never the M0/M1 fixtures."""
    from . import bath, panel_defaults
    from . import p12_combat_dungeon, p12_festival, p12_growth_trade, p12_pvp_guild
    from . import b1_skills_wuxue, b1_equip_combat, b1_bag_daily
    from . import b2_guild_force, b2_xingdang_jail, b2_zongmen, b2_pvp_social
    from . import b3_collect_look, b3_jianghu_story, b3_scene_interact, b4_scenes_team_login
    return (bath, panel_defaults, p12_festival, p12_growth_trade, p12_combat_dungeon, p12_pvp_guild,
            b1_skills_wuxue, b1_equip_combat, b1_bag_daily,
            b2_guild_force, b2_xingdang_jail, b2_zongmen, b2_pvp_social,
            b3_collect_look, b3_jianghu_story, b3_scene_interact, b4_scenes_team_login)
