"""TW 63.1.1.79 大秘境、帮派试炼属性。server-only draft.

avatar/__init__.py:798/1245/1247/1442, avatar/{trial,trial_single,dmj_single_skills}
and avatar/guild.GuildProperty:6242..6244. team_task_data.TeamTaskData is a dynamic
map. team_service.py:524..603 reads member ids from team_nostub_data, while
damijing_count_down.py:32 reads team.task_data.trial_select_level.trial_level.
The single continue/countdown screens read trial.envs as well as trial_single.

SERVER_DRAFT_POLICY: _week_start, _earned_level and _earned_tier distinguish a
carried entry floor from a real clear. They stay server-side across checkpoints.
"""
from .avatar import KEEP, PRIVATE
from .schema import Flag, Rule

TEAM = 'trial'
SOLO = 'trial_single'
SKILLS = 'dmj_s_skills'
ROSTER = 'team_nostub_data'
OWN = PRIVATE | KEEP
INT = Rule(int, OWN)
LIST = Rule(list, OWN, item=INT)
MAP = Rule(dict, OWN, keys=(int,), item=INT)
RECORDS = Rule(dict, OWN, keys=(int,), item=MAP)
HIDDEN = Rule(int, Flag.SERVER_ONLY | KEEP)
_COMMON = {
    'trial_week_max_level': INT, 'reward_week_cnt': INT, 'join_week_cnt': INT,
    'last_pass_max_level_ts': INT, 'is_resume_reward': Rule(bool, OWN),
    'trial_next_increase_level': Rule(int, PRIVATE), 'trial_state': Rule(str, PRIVATE),
    'trial_finish_duration': Rule(int, PRIVATE), 'trial_state_time': Rule(int, PRIVATE),
    'envs': Rule(list, PRIVATE, item=Rule(int, PRIVATE)),
    '_week_start': HIDDEN, '_earned_level': HIDDEN, '_earned_tier': HIDDEN,
}
ROOTS = {
    TEAM: Rule(dict, OWN, children={
        **_COMMON, 'trial_max_level_data': LIST, 'first_pass_reward_max_level': INT,
        'vip_add_entry_times': INT,
    }),
    SOLO: Rule(dict, OWN, children={
        **_COMMON, 'old_trial_max_level_data': RECORDS, 'trial_max_level_data': RECORDS,
        'last_week_max_level': INT, 'first_pass_reward_max_level': MAP, 'duanwei': INT,
        'duanwei_up_ts': INT, 'duanwei_down_ts': INT, 'pre_level': INT,
        'pre_week_max_levels': LIST, 'pre_week_max_rank': Rule(list, OWN, item=LIST),
    }),
    SKILLS: Rule(dict, OWN | Flag.SOUL_NEED, children={'week_reset_times': INT},
                 keys=(int,), item=Rule(dict, OWN, children={'level': INT})),
    ROSTER: Rule(dict, PRIVATE | Flag.SOUL_NEED, keys=(str,), item=Rule(
        dict, PRIVATE, keys=(bytes,), item=Rule(int, PRIVATE))),
}

# Merge these into guild and team.task_data respectively, preserving other games.
GUILD_CHILDREN = {
    'guild_fuben_refresh_time': Rule(int, KEEP),
    'guild_fuben_join_no': LIST,
    'guild_fuben_times': Rule(dict, OWN, keys=(int,), item=Rule(
        dict, OWN, children={'fuben_times': INT}, keys=(int,), item=INT)),
}
TEAM_TASK_CHILDREN = {'trial_select_level': Rule(
    dict, PRIVATE, children={'trial_level': Rule(int, PRIVATE)})}

PERMISSIONS_GROUPS = {
    TEAM: ('avatar/trial.TrialProp',),
    SOLO: ('avatar/trial_single.TrialSingleProp',),
    SKILLS: ('avatar/dmj_single_skills.DmjSingleSkills',),
    ROSTER: ('avatar/team_task_data.TeamTaskData',),
}


def restore(data):
    """Fill only absent fields. The checkpoint drops the transient timer and votes."""
    for name, rule in ROOTS.items():
        root = data.setdefault(name, {})
        for key, child in rule.children.items():
            if key not in root:
                root[key] = {'trial_next_increase_level': 1, 'trial_state': 'trial_enter',
                             'is_resume_reward': True}.get(key, child.kind())
    if 'guild' in data:
        for key, child in GUILD_CHILDREN.items():
            data['guild'].setdefault(key, child.kind())
    return data
