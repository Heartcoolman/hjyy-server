"""TW team.TeamProp. The owner roster is transient, unlike a role's inventory."""
from .avatar import PRIVATE, PUBLIC
from .schema import Rule


def _fields(kind, names, visibility=PRIVATE):
    return {name: Rule(kind, visibility) for name in names.split()}


MEMBER = Rule(dict, PRIVATE, children={
    **_fields(bytes, 'pid space_id'),
    **_fields(str, 'nickname'),
    **_fields(int, 'school old_school level body_type hostnum server_hostnum online space_no XIUWEI'),
})
REQUEST = Rule(dict, PRIVATE, children={
    **{k: MEMBER.children[k] for k in ('pid', 'nickname', 'level', 'school', 'body_type',
                                       'hostnum', 'server_hostnum', 'online')},
    'time': Rule(int, PRIVATE),
})
IDS = Rule(list, PRIVATE, item=Rule(bytes, PRIVATE))
TEAM = Rule(dict, PUBLIC, children={
    **_fields(bytes, 'team_id leader_id', PUBLIC),
    **_fields(int, 'capacity cs_team_tag cs_team_members', PUBLIC),
    **_fields(int, 'is_ready is_leaving cross_team_tag'),
    'members': IDS,
    'players_base': Rule(dict, PRIVATE, keys=(bytes,), item=MEMBER),
    'apply_data': Rule(dict, PRIVATE, children={'ids': IDS}, keys=(bytes,), item=REQUEST),
    'task_data': Rule(dict, PRIVATE),
    'base': Rule(dict, PRIVATE, children=_fields(int, 'target min_lv max_lv auto')),
})


def empty():
    return dict(team_id=b'', leader_id=b'', capacity=5, cs_team_tag=0, cs_team_members=0,
                is_ready=1, is_leaving=0, cross_team_tag=0, base={}, members=[],
                players_base={}, apply_data={'ids': []}, task_data={})
