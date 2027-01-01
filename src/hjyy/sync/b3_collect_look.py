"""TW 63.1.1.79, server-only draft. See M3_WAVE_B3_B4_SPEC.

The avatar's OWN_CLIENT roots limit even public-looking children (notably
collection_progress and face_expression). Only the selected colour and offset
on other_avatar/equip_views.EquipView are public and transient. face_info is
already a transient owner field restored from the private creation record.
"""
from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC, SERVER
from .schema import ItemBag, Rule

LOCAL = 'b3_collect_look'
OWN = PRIVATE | KEEP
HIDDEN = SERVER | KEEP
_INT = Rule(int, OWN)
_STR = Rule(str, OWN)
_LIST = Rule(list, OWN, item=_INT)
_MAP = Rule(dict, OWN, keys=(int,), item=_INT)
_OFFSET = Rule(list, HIDDEN, item=Rule(float, HIDDEN))
_PER_ITEM = Rule(dict, OWN, children={'collected': _INT, 'viewed': _INT})
_BOOK = ItemBag(dict, OWN, keys=(int,), item=_PER_ITEM, children={
    'book_no': _INT, 'collection_count': _INT, 'fetched_index': _LIST,
    'closed': _INT, 'fetched': _INT,
})

ROOTS = {
    'collection_progress': Rule(dict, OWN, children={
        key: Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={count: _INT}))
        for key, count in (('unlocked_items', 'unlocked_times'), ('progress_items', 'item_count'))
    }),
    'collection_book': Rule(dict, OWN, keys=(int,), item=_BOOK),
    'renwuzhi_fuben': Rule(dict, OWN, children={
        'fuben_finish_times': _INT, 'last_fuben_refresh_ts': _INT, 'fuben_enter_times': _INT,
    }),
    'face_expression': Rule(dict, OWN, children={'eid': _STR, 'use_flag': _INT, 'change_ts': _INT}),
    # SERVER_DRAFT_POLICY: no client fields for interaction counters, disguise
    # authority, gift quotas or visual overrides.
    LOCAL: Rule(dict, HIDDEN, children={
        'interactions': Rule(dict, HIDDEN, keys=(int,), item=Rule(int, HIDDEN)),
        'disguise_choices': Rule(list, HIDDEN, item=Rule(int, HIDDEN)),
        'disguise': Rule(int, HIDDEN), 'disguise_space': Rule(int, HIDDEN),
        'disguise_buff': Rule(int, HIDDEN), 'disguise_ts': Rule(int, HIDDEN),
        'training_id': Rule(str, HIDDEN), 'training_serial': Rule(int, HIDDEN),
        'training_done': Rule(bool, HIDDEN), 'training_origin': Rule(int, HIDDEN),
        'training_pose': Rule(list, HIDDEN, item=Rule(float, HIDDEN)),
        'attached': Rule(dict, HIDDEN, keys=(int,), item=Rule(str, HIDDEN)),
        'animations': Rule(dict, HIDDEN, keys=(int,), item=Rule(str, HIDDEN)),
        'clue_day': Rule(int, HIDDEN), 'gift_count': Rule(int, HIDDEN),
        'gift_times': Rule(dict, HIDDEN, keys=(int,), item=Rule(int, HIDDEN)),
    }),
}
PERMISSIONS_GROUPS = {
    'collection_progress': ('other_avatar/collection_progress.CollectionProgressProp',),
    'renwuzhi_fuben': ('avatar/renwuzhi_fuben.RenWuZhiFubenProp',),
    'face_expression': ('other_avatar/face_expression.FaceExpressionData',
                        'avatar/face_expression.FaceExpressionData'),
    'tianjimilu': ('avatar/tianjimilu.TianjimiluProp',),
}


def _extend(rule, **fields):
    return replace(rule, children={**rule.children, **fields})


def extend(schema):
    roots = dict(schema.children, **ROOTS)
    roots['base'] = _extend(roots['base'], next_change_name_ts=_INT)
    roots['appearance'] = _extend(
        roots['appearance'], expand_plan=_INT, cur_plan=_INT, cur_version=_INT,
        makeup=Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN)))
    roots['chat'] = _extend(roots['chat'], hide_sf_msg=Rule(dict, OWN, keys=(str,), item=_LIST))
    views = roots['equip_views']
    worn = views.children['dress_views']
    item = _extend(worn.item, hair_cur_plan=Rule(int, PUBLIC),
                   attach_offset=Rule(list, PUBLIC, item=Rule(float, PUBLIC)))
    # avatar/equip_views:162 attach_offset mask 0, never expose the history.
    roots['equip_views'] = _extend(
        views, dress_views=replace(worn, item=item),
        standing_version=Rule(int, PUBLIC | KEEP), dress_view_show_type=_INT,
        dress_plan=_INT, collect_reward=_MAP, hair_cut_view=_MAP, level_views=_MAP,
        attach_offset=Rule(dict, HIDDEN, keys=(int,), item=_OFFSET),
        hair_dyeing=Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={
            'dyeing_plans': _LIST, 'used_dyeing_plan': _INT,
        })))
    roots['tianjimilu'] = _extend(
        roots['tianjimilu'], collection_reward=Rule(dict, OWN, keys=(str,), item=_INT),
        point=_INT, collected_num=_MAP,
        secret_dialog_ids=_MAP, clues=_MAP, ming_sheng_clues=_MAP,
        ming_sheng_clues_give=_MAP, ming_sheng_clues_give_total=_INT,
        ming_sheng_clues_get=_INT,
        scenery=Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={
            'url': _STR, 'weather': _INT, 'action_id': _INT,
        })),
        ming_sheng=Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={
            'url': _STR, 'reward': Rule(bool, OWN),
        })),
        ming_sheng_mingxinpian=Rule(dict, OWN, keys=(str,), item=Rule(dict, OWN, children={
            'url': _STR, 'ts': _INT,
        })))
    return replace(schema, children=roots)


def restore(data):
    # Existing saves omit these maps. Avoid changing unrelated public snapshots.
    for key in ROOTS:
        data.setdefault(key, {})
