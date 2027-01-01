"""TW 63.1.1.79 mentor (师徒) and jieyi (结义) property roots. server-only draft.

Client contract (hexm/common/property_define, TW archive 63.1.1.79):

* ``avatar/mentor.py`` MentorProp (mask 10 OWN_CLIENT|PERSISTENT): every
  persistent field is declared here with its client flag mask. Fields that are
  OWN_CLIENT only (mask 2: new_master/new_student/personal_student/
  personal_master/mentor_tasks/chuangong_time) are transient and never stored.
  ``other_avatar/mentor.py`` MentorProp supplies the public view fields
  (is_qualified/flags 4, my_master/mentor_title/equip_effect flags 12,
  chuangonging flag 4100).
* ``avatar/mentor_skill.py`` MentorSkillProp: slot and skills_cd (mask 10).
  has_effect/team_pss/team_buffs are SERVER_ONLY and stay server-side state.
* ``avatar/stuffs.py`` MentorStuffs/NormalStuffs/StuffsBagBase: capacity (10),
  initialized (-1, 10), migrate_from_normal_stuffs (False, 10). The bag uses
  24-hex instance ids like normal_stuffs_data (live.py INSTANCE_ID).
* ``avatar/jieyi.py`` Jieyi (mask 10) and ``other_avatar/jieyi.py`` jid
  (flag 4108 ALL_CLIENTS|PERSISTENT|SOUL_NEED). ``tree_info`` is JieyiTree
  (pos OWN_CLIENT|PERSISTENT, spaceno OWN_CLIENT|PERSISTENT, is_rank_top
  mask 2 transient). refresh_time is PERSISTENT only (mask 8).
* Every root is OWN_CLIENT|PERSISTENT in avatar/__init__.rb: no root allows
  OBSERVER, so the public-looking children (my_master, mentor_title,
  chuangonging, jieyi_data.jid) stay inside the owner root and an observer
  projection is still ``{}`` until main control adds peer roots.
* ``PERMISSIONS_GROUPS`` maps each root to the TW property_define classes
  checked by tw_permissions._members; main control merges it into
  tw_permissions._GROUPS (shared file, not edited on this branch).

SERVER_DRAFT_POLICY (server-only draft):
- The client root containers are CustomMapType/CustomListType in TW. Their
  element shapes are inferred from the service reads (mentor_service.py,
  jieyi_service.py, mentor_task_handler.py, jieyi_achievement_service.py) and
  documented per field below. Unknown extra keys are not stored.
- Dynamic container keys: mentor maps keyed by pid use 12-byte wire ids
  (bytes); caches keyed by int (skill/effect/reward/achievement/task ids).
- restore() fills every declared field from the client defaults so a fresh or
  migrated checkpoint validates against the composed live schema.
"""
import copy
import re

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule, View

_OWN = PRIVATE | KEEP
_PRIVATE = PRIVATE
_PUBLIC = PUBLIC | KEEP
INSTANCE_ID = re.compile(r'[0-9a-f]{24}')

# ---------------------------------------------------------------------------
# mentor (avatar/mentor.py MentorProp + other_avatar/mentor.py MentorProp)
# ---------------------------------------------------------------------------

_MAP_PID_INT = Rule(dict, _OWN, keys=(bytes,), item=Rule(int, _OWN))
_MAP_INT_INT = Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN))

_MENTOR = Rule(dict, _OWN | Flag.SOUL_NEED, children={
    'my_students': _MAP_PID_INT,              # pid -> 0 apprentice / 1 graduated
    # MentorApplyEditPopup.on_loaded:64 reads my_poster.get('msg'). Keep prior typed posts.
    'my_poster': Rule(dict, _OWN, children={'msg': Rule(str, _OWN)}, keys=(int,), item=Rule(dict, _OWN, children={
        'content': Rule(str, _OWN), 'ts': Rule(int, _OWN)})),
    'recruit_request': _MAP_PID_INT,          # pid -> start timestamp
    'apply_request': _MAP_PID_INT,
    'delete_request': _MAP_PID_INT,           # pid -> delete request timestamp
    'mentor_level': Rule(int, _OWN),
    'taolizhi': Rule(int, _OWN),
    'refresh_ts': Rule(int, _OWN),
    'today_add_taolizhi': Rule(int, _OWN),
    'mentor_point': Rule(int, _OWN),
    'today_add_point': Rule(int, _OWN),
    'delete_relation_ts': Rule(int, _OWN),
    'refresh_week_ts': Rule(int, _OWN),
    'taoli_week_add': _MAP_PID_INT,
    'student_ts': _MAP_PID_INT,
    'next_poster_ts': Rule(int, _OWN),
    'brothers': _MAP_PID_INT,
    'attention_brothers': _MAP_PID_INT,
    'attention_students': _MAP_PID_INT,
    'level_reward_checked': Rule(int, _OWN),
    'level_reward_checked_115': Rule(int, _OWN),
    'self_mentor_nick': Rule(str, _OWN),
    'master_mentor_level': Rule(int, _OWN),
    'chuangong_info': _MAP_PID_INT,           # pid -> chuangong count / ts
    'my_student_ts': Rule(int, _OWN),
    'outing_student': Rule(bytes, _OWN),
    'unlock_effects': _MAP_INT_INT,           # effect id -> 1 unlocked
    'out_time': Rule(int, _OWN),
    'init_tasks': Rule(list, _OWN, item=Rule(int, _OWN)),
    'out_tasks': Rule(list, _OWN, item=Rule(int, _OWN)),
    'disable_tongmen': Rule(int, _OWN),
    'del_members_this_week': Rule(list, _OWN, item=Rule(bytes, _OWN)),
    'student_hostnum': _MAP_PID_INT,
    'mentor_reward_times_high_remain': Rule(int, _OWN),
    'mentor_reward_times_low_remain': Rule(int, _OWN),
    # mask 2 (OWN_CLIENT only): transient relationship hints.
    'chuangong_time': Rule(int, _PRIVATE),
    'new_student': Rule(bytes, _PRIVATE),
    'new_master': Rule(bytes, _PRIVATE),
    'personal_student': Rule(bytes, _PRIVATE),
    'personal_master': Rule(bytes, _PRIVATE),
    'brother_personal_pid': Rule(bytes, _PRIVATE),
    # MentorTaskBag: outer key 0 common / 1 personal, inner key task id.
    'mentor_tasks': Rule(dict, _PRIVATE, keys=(int,), item=Rule(
        dict, _PRIVATE, keys=(int,), item=Rule(dict, _PRIVATE, children={
            'task_done_num': Rule(int, _PRIVATE),
            'personal': Rule(int, _PRIVATE),
        }))),
    # other_avatar/mentor.py MentorProp fields.
    'my_master': Rule(bytes, _PUBLIC),
    'is_qualified': Rule(int, PUBLIC),
    'is_personal_qualified': Rule(int, PUBLIC),
    'is_graduated': Rule(int, PUBLIC),
    'active_student_count': Rule(int, PUBLIC),
    'mentor_title': Rule(dict, _PUBLIC, keys=(bytes,), item=Rule(int, _PUBLIC)),
    'chuangonging': Rule(bool, PUBLIC | Flag.SOUL_NEED),
    'chuangong_other_id': Rule(bytes, PUBLIC),
    'equip_effect': Rule(int, _PUBLIC),
    'effect_ts': Rule(int, _PUBLIC),
    'student_reward_times_remain': Rule(int, _PUBLIC),
})

_MENTOR_SKILL = Rule(dict, _OWN | Flag.SOUL_NEED, children={
    'slot': Rule(list, _OWN, item=Rule(int, _OWN)),
    'skills_cd': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
})

_STUFF = Rule(dict, _OWN, children={
    'No': Rule(int, _OWN),
    'index': Rule(int, _OWN),
    'wrap_count': Rule(int, _OWN),
    'bind': Rule(int, _OWN),
    'stuff_add_ts': Rule(int, _OWN),
    'ts_got': Rule(int, Flag.SERVER_ONLY),
})

_MENTOR_STUFFS = Rule(dict, _OWN, keys=(int, str, bytes), string_key=INSTANCE_ID,
                      children={
    'capacity': Rule(int, _OWN),
    'initialized': Rule(int, _OWN),
    'migrate_from_normal_stuffs': Rule(bool, _OWN),
}, item=_STUFF)

# ---------------------------------------------------------------------------
# jieyi (avatar/jieyi.py Jieyi + other_avatar/jieyi.py jid)
# ---------------------------------------------------------------------------

# jieyi_achievement_service.py:275,383 indexes both maps by season first.
_SEASON_MAP = Rule(dict, _OWN, keys=(int,), item=Rule(
    dict, _OWN, keys=(int,), item=Rule(int, _OWN)))


class _SeasonClaims(Rule):
    """Old checkpoints store reward_id -> flag, exclusively for season 1.

    Retain that namespace for pre-restore validation. New nested claims
    live under a separate key internally and project directly to the owner.
    """
    def _visible(self, value, view):
        if view is View.OWNER:
            return season_claims(value)
        return super()._visible(value, view)


_JIEYI = Rule(dict, _OWN | Flag.SOUL_NEED, children={
    'jid': Rule(str, _PUBLIC | Flag.SOUL_NEED), # flag 4108: ALL_CLIENTS|PERSISTENT|SOUL_NEED
    'hostnum': Rule(int, _OWN),
    'members': Rule(dict, _OWN, keys=(bytes,), item=Rule(dict, _OWN, children={
        'join_time': Rule(int, _OWN),
        'name': Rule(str, _OWN),
        'level': Rule(int, _OWN),
        'school': Rule(int, _OWN),
    })),
    'leader': Rule(bytes, _OWN),
    'team_name': Rule(str, _OWN),
    'name_modify_times': Rule(int, _OWN),
    'tree_info': Rule(dict, _OWN, children={
        'pos': Rule(list, _OWN, item=Rule(float, _OWN)),
        'spaceno': Rule(int, _OWN),
    }),
    'get_tree_back_time': Rule(int, _OWN),
    'jieyi_num': Rule(int, _OWN),
    'histroy_max_jieyi_num': Rule(int, _OWN),
    'today_jieyi_num': Rule(int, _OWN),
    'week_jieyi_num': Rule(int, _OWN),
    'frozen_jieyi_num': Rule(dict, _OWN, keys=(bytes,), item=Rule(int, _OWN)),
    'total_frozen_jieyi_num': Rule(int, _OWN),
    'skill_info': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'team_online_tags': Rule(list, _OWN, item=Rule(int, _OWN)),
    'achievement': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN),
                        children={'season_to_score': _SEASON_MAP}),
    'accelerate_tasks': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'chat_active_event': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'create_time': Rule(int, _OWN),
    'watering_num': Rule(int, _OWN),
    'next_watering_time': Rule(int, _OWN),
    'has_pick_letter': Rule(bool, _OWN),
    'lantern_riddles': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'self_lantern_riddles': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'jieyi_recruit_dot': Rule(bool, _OWN),
    'recruit_id': Rule(str, _OWN),
    'forbidden_comment_time': Rule(int, _OWN),
    'forbidden_jieyi_tree_comment': Rule(bool, _OWN),
    'refresh_time': Rule(int, KEEP),           # mask 8 (PERSISTENT only)
    'online_tags': Rule(list, _OWN, item=Rule(int, _OWN)),
    'weekly_online_info': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'meet_rec_id': Rule(str, _PRIVATE),        # mask 2
    'season_score_reward': _SeasonClaims(dict, _OWN, keys=(int,), item=Rule(int, _OWN),
                                        children={'by_season': _SEASON_MAP}),
    'season_achievement_reward': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
    'accelerate_reward': Rule(dict, _OWN, keys=(int,), item=Rule(int, _OWN)),
})

ROOTS = {
    'mentor': _MENTOR,
    'mentor_skill_data': _MENTOR_SKILL,
    'mentor_stuffs_data': _MENTOR_STUFFS,
    'jieyi_data': _JIEYI,
}

PERMISSIONS_GROUPS = {
    'mentor': ('other_avatar/mentor.MentorProp', 'avatar/mentor.MentorProp'),
    'mentor_skill_data': ('avatar/mentor_skill.MentorSkillProp',),
    'mentor_stuffs_data': ('avatar/stuffs.MentorStuffs', 'avatar/stuffs.NormalStuffs',
                           'avatar/stuffs.StuffsBagBase'),
    'jieyi_data': ('other_avatar/jieyi.Jieyi', 'avatar/jieyi.Jieyi'),
}


def defaults():
    return {
        'mentor': {
            'my_students': {}, 'my_poster': {}, 'recruit_request': {},
            'apply_request': {}, 'delete_request': {}, 'mentor_level': 0,
            'taolizhi': 0, 'refresh_ts': 0, 'today_add_taolizhi': 0,
            'mentor_point': 0, 'today_add_point': 0, 'delete_relation_ts': 0,
            'refresh_week_ts': 0, 'taoli_week_add': {}, 'student_ts': {},
            'next_poster_ts': 0, 'brothers': {}, 'attention_brothers': {},
            'attention_students': {}, 'level_reward_checked': 0,
            'level_reward_checked_115': 0, 'self_mentor_nick': '',
            'master_mentor_level': 0, 'chuangong_info': {}, 'my_student_ts': 0,
            'outing_student': b'', 'unlock_effects': {}, 'out_time': 0,
            'init_tasks': [], 'out_tasks': [], 'disable_tongmen': 0,
            'del_members_this_week': [], 'student_hostnum': {},
            'mentor_reward_times_high_remain': 0,
            'mentor_reward_times_low_remain': 0,
            'chuangong_time': 0, 'new_student': b'', 'new_master': b'',
            'personal_student': b'', 'personal_master': b'',
            'brother_personal_pid': b'', 'mentor_tasks': {},
            'my_master': b'', 'is_qualified': 0, 'is_personal_qualified': 0,
            'is_graduated': 0, 'active_student_count': 0, 'mentor_title': {},
            'chuangonging': False, 'chuangong_other_id': b'',
            'equip_effect': 0, 'effect_ts': 0, 'student_reward_times_remain': 0,
        },
        'mentor_skill_data': {'slot': [], 'skills_cd': {}},
        'mentor_stuffs_data': {
            'capacity': 0, 'initialized': -1, 'migrate_from_normal_stuffs': False,
        },
        'jieyi_data': {
            'jid': '', 'hostnum': 0, 'members': {}, 'leader': b'',
            'team_name': '', 'name_modify_times': 0,
            'tree_info': {'pos': [], 'spaceno': -1}, 'get_tree_back_time': 0,
            'jieyi_num': 0, 'histroy_max_jieyi_num': 0, 'today_jieyi_num': 0,
            'week_jieyi_num': 0, 'frozen_jieyi_num': {}, 'total_frozen_jieyi_num': 0,
            'skill_info': {}, 'team_online_tags': [], 'achievement': {},
            'accelerate_tasks': {}, 'chat_active_event': {}, 'create_time': 0,
            'watering_num': 0, 'next_watering_time': 0, 'has_pick_letter': False,
            'lantern_riddles': {}, 'self_lantern_riddles': {},
            'jieyi_recruit_dot': False, 'recruit_id': '',
            'forbidden_comment_time': 0, 'forbidden_jieyi_tree_comment': False,
            'refresh_time': 0, 'online_tags': [], 'weekly_online_info': {},
            'meet_rec_id': '', 'season_score_reward': {},
            'season_achievement_reward': {}, 'accelerate_reward': {},
        },
    }


def season_claims(saved):
    """The old flat reward IDs all belonged to TW's sole season, 1."""
    result = copy.deepcopy(saved.get('by_season', {}))
    for key, value in saved.items():
        if key == 'by_season':
            continue
        if type(value) is int:
            result.setdefault(1, {})[key] = value
        else:
            result.setdefault(key, {}).update(value)
    return result


def project_season(data):
    """Refresh only this member's maps after a team mirror or a relog."""
    person = data.get('achievement', {})
    view = data.get('jieyi_data')
    if not view or not view.get('jid'):
        return
    if person.get('season_to_score'):
        view['achievement']['season_to_score'] = copy.deepcopy(person['season_to_score'])
    flags = season_claims(view['season_score_reward'])
    for season, claims in person.get('season_claims', {}).items():
        flags.setdefault(season, {}).update(claims)
    view['season_score_reward'] = {'by_season': flags} if flags else {}


def restore(data):
    """Backfill missing roots and retain old claims in the season-aware maps."""
    for root, values in defaults().items():
        node = data.setdefault(root, {})
        for key, value in values.items():
            if key not in node:
                node[key] = copy.deepcopy(value)
        if root == 'jieyi_data' and isinstance(node.get('tree_info'), dict):
            node['tree_info'].setdefault('pos', [])
            node['tree_info'].setdefault('spaceno', -1)
    if 'achievement' in data:
        for season, claims in season_claims(data['jieyi_data']['season_score_reward']).items():
            ledger = data['achievement'].setdefault('season_claims', {}).setdefault(season, {})
            for key, value in claims.items():
                if value:
                    ledger[key] = value
    project_season(data)
    return data
