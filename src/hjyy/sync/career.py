"""TW 63.1.1.79 career rank inputs, server-only draft.

avatar/__init__.py:1219 declares career (4106). avatar/career.py:23,105,173
declares ScoreDetail.ID/score, ScoreBag.old_rank_score and CareerProp.score_data
(10). CareerService.score_data:82 reads career.score_data even when unranked.
Only the score projection is supported. Trial and season writers are separate.
"""
from .avatar import KEEP, PRIVATE
from .schema import Flag, Rule

_OWN = PRIVATE | KEEP
_DETAIL = Rule(dict, _OWN, children={'ID': Rule(int, _OWN), 'score': Rule(int, _OWN)})
ROOTS = {'career': Rule(dict, _OWN | Flag.SOUL_NEED, children={
    'score_data': Rule(dict, _OWN, keys=(int,), item=_DETAIL,
                       children={'old_rank_score': Rule(int, _OWN)}),
})}


def initialize(data, tw):
    data.setdefault('career', {}).setdefault('score_data', {})
