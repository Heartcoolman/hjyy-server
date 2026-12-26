"""TW 63.1.1.79 avatar/adventure.py:17 and collect_entity/__init__.py:16."""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Rule

ADVENTURE = Rule(dict, PRIVATE | KEEP, children={
    key: Rule(dict, PRIVATE | KEEP, keys=(int,), item=Rule(int, PRIVATE | KEEP))
    for key in ('happened', 'finished', 'first_trig_time', 'waiting_adventure')
})

# Permission 4 is scoped to this entity's viewers. Only the task owner's
# Visibility ever includes the entity. Neither the instance nor its timer saves.
COLLECTED = Rule(dict, PUBLIC, children={
    'No': Rule(int, PUBLIC), 'collect_tag': Rule(int, PUBLIC),
    'VPlayer': Rule(bytes, PUBLIC), 'collector_num': Rule(int, PUBLIC),
    'extra_data': Rule(dict, PUBLIC, children={'task_id': Rule(str, PUBLIC)}),
})
