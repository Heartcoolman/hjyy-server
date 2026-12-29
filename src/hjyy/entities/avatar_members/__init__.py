"""Local server handlers for PlayerAvatar, installed independently per server."""


from types import MappingProxyType

# Only these exact owner/name/wire tuples bypass the direct diagnostic list.
# Client evidence and the spellings of all 20 indirect calls are frozen in
# docs/M3_WAVE_P12_P13_SPEC.md. Reloaded modules cannot approve themselves.
P12_INDIRECT = MappingProxyType({
    # camera_setting/custom_setting_config.py:129 passes 0 if enabled else 1.
    ('imp_p13_panel_queries', 'rpc_couple_jump_set_auto_forbid'): (1, ()),
    **{('imp_p12_growth_trade', f'{prefix}_{action}'): (arity, ())
       for prefix in ('market', 'peddler')
       for action, arity in (('pub_purchase', 4), ('pub_sell', 6),
                             ('end_pub_purchase', 2), ('get_pub_reward', 1))},
    **{('imp_p12_growth_trade', name): (1, ()) for name in (
        'rpc_set_npc_alarm_clock_switch', 'rpc_set_npc_alarm_clock_custom_switch',
        'rpc_enter_sea_dive')},
    ('imp_p12_growth_trade', 'rpc_exchange_silver_to'): (3, ()),
    ('imp_p12_combat_dungeon', 'combat_avatar_hit'): (0, ('d',)),
    ('imp_p12_combat_dungeon', 'combat_monster_hit'): (0, ('d',)),
    ('imp_p12_combat_dungeon', 'mf_finish'): (0, ('data',)),
    ('imp_p12_combat_dungeon', 'mf_hit_none'): (2, ()),
    ('imp_p12_combat_dungeon', 'bot_fellow_leave_from_pause'): (0, ()),
    ('imp_p12_combat_dungeon', 'bot_leader_leave_from_pause'): (0, ()),
    ('imp_p12_pvp_guild', 'friend_add_enemy'): (2, ()),
    ('imp_p12_pvp_guild', 'rpc_guild_sit_set_aoi_num'): (1, ()),
})
FROZEN_OWNER = 'imp_p13_frozen_fallback'

# login_service:883-932 and face_service:509-523,706. Use the same catalog
# signatures in the temporary Account state. No client can swap entity kinds.
ACCOUNT_ONLY = frozenset(('fetch_used_names', 'get_chat_face_info', 'get_chat_nickname',
                          'set_chat_nickname', 'account_reset_face_info'))
ACCOUNT_CATALOG = ACCOUNT_ONLY | {'face_info_share', 'face_info_fetch_data'}
