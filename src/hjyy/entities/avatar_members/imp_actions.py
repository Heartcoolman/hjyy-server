"""Movement notifications for the local travel experiment."""
from hjyy.services import actions
from .registry import Method

ROUTES = {
    actions.JUMP: Method(actions.notice, (3,), 'travel'),
    actions.GROUND: Method(actions.notice, (1,), 'travel'),
    actions.ROLL_COST: Method(actions.notice, (0,), 'travel'),
}
