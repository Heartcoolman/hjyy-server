"""Movement notifications for the local travel experiment."""
from hjyy.services import actions, qinggong
from .registry import Method

ROUTES = {
    qinggong.WATER: Method(actions.notice, (2,), 'catalog'),
    actions.JUMP: Method(actions.notice, (3,), 'travel'),
    actions.GROUND: Method(actions.notice, (1,), 'travel'),
    actions.ROLL_COST: Method(actions.notice, (0,), 'travel'),
}
