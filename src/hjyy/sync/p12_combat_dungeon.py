"""TW 63.1.1.79. P12-B2 private properties and MagicFieldEntity. server-only draft.

common/property_define/avatar/__init__:539,653, skill_runtime:9–30,73 and
player_setting:11,52 define the owner bag and persisted friend_invite_only.
avatar/instance:67 declares rescued_week PERSISTENT only. instance_reward_consts:
19–20, instance_new_mode_select:226–229 and conduct_panel:316–321 read the
transient team task_data. SERVER_DRAFT_POLICY: marker values are the leader's
server X/Y/Z list. The panel checks key presence. No guessed public fields.
net/net:116, net/entities/magic_field:31–37, property_define/magic_field/
__init__:34–55, arbiter:15–16 and common_prop/owner_info:19–20,49–52 define
the spell entity. Exclude the server-only skill_seq_id, name and aoi_data.
"""

from dataclasses import replace

from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Flag, Rule

PERMISSIONS_GROUPS = {'skill_runtime_data': ('avatar/skill_runtime.SkillRuntimeProp',)}
ROOTS = {
    'skill_runtime_data': Rule(dict, PRIVATE | Flag.SOUL_NEED, children={
        'skill2mf': Rule(dict, PRIVATE, keys=(int,), item=Rule(dict, PRIVATE, children={
            'ID': Rule(int, PRIVATE), 'ts': Rule(int, PRIVATE),
            'ids': Rule(list, PRIVATE, item=Rule(bytes, PRIVATE)),
        })),
    }),
}
TEAM_TASK_CHILDREN = {
    'notify_position': Rule(dict, PRIVATE, keys=(int,), item=Rule(
        list, PRIVATE, item=Rule(float, PRIVATE))),
    'inst_rw_md': Rule(dict, PRIVATE, children={
        'mode': Rule(int, PRIVATE), 'spaceno': Rule(int, PRIVATE),
        'pids': Rule(list, PRIVATE, item=Rule(bytes, PRIVATE)),
    }),
}


def extend(schema):
    def add(rule, **fields):
        return replace(rule, children={**rule.children, **fields})

    team = schema.children['team']
    return add(schema, **ROOTS,
               team=add(team, task_data=add(team.children['task_data'], **TEAM_TASK_CHILDREN)),
               player_setting_data=add(schema.children['player_setting_data'],
                                       friend_invite_only=Rule(int, PRIVATE | KEEP | Flag.SOUL_NEED)),
               instance_data=add(schema.children['instance_data'], rescued_week=Rule(int, KEEP)))


def restore(data):
    # PlayerSetting:52 defaults to 0. Keep this optional group absent until
    # the player actually saves a preference, as with food and run mode.
    data.setdefault('instance_data', {}).setdefault('rescued_week', 0)
    data['skill_runtime_data'] = {'skill2mf': {}}
    return data


# A separate non-persistent scene entity. The position comes from the simulation.
# property_define/magic_field/__init__:47–48 publishes seq_id only.
MAGIC = Rule(dict, PUBLIC, children={
    **{key: Rule(int, PUBLIC) for key in ('No', 'level', 'zongpai_no', 'skill_id', 'seq_id', 'owner_tag')},
    **{key: Rule(bytes, PUBLIC) for key in ('owner_id', 'creator_id', 'target_id')},
    # property_define/magic_field/__init__: circle_ids is a public CustomListType.
    'circle_ids': Rule(list, PUBLIC, item=Rule(bytes, PUBLIC)),
    'lifetime': Rule(float, PUBLIC), 'create_time': Rule(float, PUBLIC),
    'owner_data': Rule(dict, PUBLIC, children={
        'id': Rule(bytes, PUBLIC), 'tag_value': Rule(int, PUBLIC)}),
    'arbiter': Rule(dict, PUBLIC, children={
        'arbiters': Rule(list, PUBLIC, item=Rule(bytes, PUBLIC)),
        'curr_id_manager': Rule(dict, PUBLIC, keys=(str,), item=Rule(int, PUBLIC)),
    }),
})


def field_projection(pid, zone, *, main=True):
    # common/consts/tag_consts:16,24 MAIN_PLAYER / OTHER_PLAYER.
    tag = 2 if main else 8
    data = dict(No=zone.row['no'], level=zone.row['level'], owner_id=pid,
                creator_id=zone.creator_id or pid, target_id=zone.target_id, create_time=float(zone.start),
                lifetime=float(zone.row['lifetime']), owner_data={'id': pid, 'tag_value': tag},
                owner_tag=tag, arbiter={'arbiters': [pid], 'curr_id_manager': {}})
    if zone.circle_ids:
        data['circle_ids'] = list(zone.circle_ids)
    if zone.cast:
        data.update(zongpai_no=zone.cast.zongpai_no, skill_id=zone.cast.row['id'])
    return data
