"""Owner-only GuideTask items inside avatar.guides (avatar/__init__.py:609)."""
import re

from .avatar import KEEP, PRIVATE
from .schema import Rule

# engine/common/IdManager.genid encodes 12 bytes. String keys are distinct
# from Bag.capacity/count and from the legacy 24-hex task instance namespace.
INSTANCE = re.compile(r'[A-Za-z0-9+/]{16}')
FIELDS = ('capacity', 'count')
FLAGS = PRIVATE | KEEP
GUIDES = Rule(dict, FLAGS, keys=(str,), string_key=INSTANCE,
              children={name: Rule(int, FLAGS) for name in FIELDS},
              item=Rule(dict, FLAGS, children={
                  'ID': Rule(str, FLAGS), 'No': Rule(int, FLAGS),
                  'is_finished': Rule(bool, FLAGS), 'begin_role_level': Rule(int, FLAGS),
                  'begin_time': Rule(float, FLAGS), 'finish_time': Rule(float, FLAGS),
              }))
