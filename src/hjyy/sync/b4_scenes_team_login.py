"""63.1.1.79 avatar/team:130, match:21, conduct:14–16. No observer fields."""
from dataclasses import replace

from .avatar import KEEP, PRIVATE
from .schema import Flag, Rule

OWN = PRIVATE | KEEP
ROOTS = {
    'team_tag': Rule(dict, OWN | Flag.SOUL_NEED, children={
        'like_list': Rule(list, OWN, item=Rule(int, OWN)),
    }),
    # SERVER_DRAFT_POLICY: marks refer to live entity IDs in one local team.
    # Rebuild this owner's projection on roster changes, never restore stale IDs.
    'conduct': Rule(dict, PRIVATE | Flag.SOUL_NEED, children={
        'team_time': Rule(int, PRIVATE), 'target_time': Rule(int, PRIVATE),
        'target_id': Rule(dict, PRIVATE, keys=(bytes,), item=Rule(str, PRIVATE)),
    }),
}
PERMISSIONS_GROUPS = {
    'team_tag': ('avatar/team.TeamTag',),
    'conduct': ('avatar/conduct.ConductProp',),
}


def extend(schema):
    match = schema.children['match']
    waiting = Rule(dict, PRIVATE, keys=(int,), item=Rule(int, PRIVATE))
    match = replace(match, children={**match.children, 'match_waiting_scene': waiting})
    return replace(schema, children={**schema.children, **ROOTS, 'match': match})


def restore(data):
    data.setdefault('team_tag', {}).setdefault('like_list', [])
    data['conduct'] = dict(team_time=0, target_time=0, target_id={})
    # Like the existing match_dict, this map is backed by live waiting rooms.
    data.setdefault('match', {}).setdefault('match_waiting_scene', {})
