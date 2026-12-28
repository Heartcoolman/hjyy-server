"""TW 63.1.1.79 non-cross-server teams. See docs/tw_team.md."""
from enum import IntEnum


# hexm/common/consts/team.py, EVENT_NAME and get_event_notify_id:246.
class Event(IntEnum):
    LOGIN = 2
    LOGOUT = 3
    LEADER = 5
    CREATE = 6
    APPLY = 7
    DEAL_APPLY = 8
    APPLIED = 9
    LEAVE = 10
    KICK = 11
    ACCEPT = 12
    TARGET = 13
    AUTO = 14
    CLEAR = 16
    LIST = 17
    RECOMMEND = 22
    FIND = 30
    CAPACITY = 39
    SWAP = 40
    REORDER = 41
    REMOVE_REQUESTS = 43
    MEMBER = 44
    DETAIL = 49
    INVITE = 1001
    DEAL_INVITE = 1003

    @property
    def notify(self):
        return 2000 + self.value


OK = 1
NO_TEAM, HAS_TEAM, FULL, APPLY_OUT, NOT_LEADER = 2, 4, 5, 6, 7
LEVEL, NO_TARGET, OFFLINE, TARGET_ERROR, SELF_ERROR, DEAD = 9, 10, 11, 12, 13, 16
FORBIDDEN, INVALID_POS, INVALID_CAPACITY, TOO_MANY, INVALID_PIDS = 21, 25, 26, 27, 28
HAS_TASK, ALREADY_JOINED, NOT_MEMBER = 30, 34, 35
EXPIRED, NO_INVITE, APPLIED, LEAVE_IN_BATTLE = 1001, 1002, 1003, 104680
DUPLICATE, RECEIVER_FULL, GUILD_REQUIRED = 209929, 209930, 109333
ACCEPT, REJECT = 0, 1
SIZES = (5, 10, 15, 20)
PULL = 'team_pull_member_position'
POSITIONS = 'team_member_update_position'
EVENT = 'team_event'

# TeamHandler, TeamInviteHandler and SimpleAreaMap. Do not treat developer
# commands, cross-server merges or the homeland contract as ordinary invites.
CALLS = {
    'team_create': (1, Event.CREATE),
    'team_find_teams': (1, Event.LIST),
    'team_find_team_data': (1, Event.FIND),
    'rpc_fetch_team_detail': (2, Event.DETAIL),
    'team_find_recommend_players': (3, Event.RECOMMEND),
    'team_invite': ((2, 3), Event.INVITE),
    'team_deal_invite': (3, Event.DEAL_INVITE),
    'team_apply': ((2, 3), Event.APPLY),
    'team_apply_teams': (3, Event.APPLY),
    'team_deal_apply': (2, Event.DEAL_APPLY),
    'team_clear_applys': (0, Event.CLEAR),
    'team_change_leader': (1, Event.LEADER),
    'team_kick': (1, Event.KICK),
    'team_leave': (0, Event.LEAVE),
    'team_change_capacity': (1, Event.CAPACITY),
    'team_change_member_pos': (2, Event.SWAP),
    'team_set_member_pos': (1, Event.REORDER),
    'team_set_base_conf': (2, Event.TARGET),
    'team_set_auto_match': (1, Event.AUTO),
    PULL: (0, None),
}


class Denied(Exception):
    def __init__(self, error):
        super().__init__(error)
        self.error = error


def integer(value):
    # apply/deal_apply use str(), recommendation uses integers, and
    # TeamConfirm.on_cancel:1807 sends the byte string '1'.
    if type(value) is bytes and 0 < len(value) <= 10 and value.isdigit():
        value = int(value)
    if type(value) is not int or value < 0:
        raise Denied(TARGET_ERROR)
    return value


def operation(value):
    result = integer(value)
    if result not in (ACCEPT, REJECT):
        raise Denied(TARGET_ERROR)
    return result


def local(data, host):
    if data == {}:
        return
    if (type(data) is not dict or set(data) != {'leader_cross0_hostnum', 'is_cs_team'}
            or type(data['is_cs_team']) is not int or data['is_cs_team'] != 0
            or type(data['leader_cross0_hostnum']) is not int or data['leader_cross0_hostnum'] != host):
        raise Denied(TARGET_ERROR)


def target_limits(tw, target, capacity):
    minimum, maximum = tw.get('team_data', 1)['join_team_level']
    if not target:
        return minimum, maximum
    row = tw.rows['team_task'].get(target)
    if not row:
        raise Denied(NO_TARGET)
    if row.get('condition_id'):
        condition = tw.get('team_target_require', row['condition_id'])
        if condition.get('team_one_guild'):
            raise Denied(GUILD_REQUIRED)
    if 5 * (1 + row.get('need_team_type', 0)) != capacity:
        raise Denied(INVALID_CAPACITY)
    # TeamHandler.get_lev_range:834 uses ordinary-server limits with a
    # separate lower bound when the task links to a gameplay entry.
    lower, upper = row.get('level_range', (1, 160))
    if link := row.get('link_gameplay'):
        lower = max(lower, tw.get('play_index', link).get('require_level', lower))
    return max(minimum, lower), min(maximum, upper, 160)
