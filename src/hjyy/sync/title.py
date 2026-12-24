"""TW 63.1.1.79 title root.

hexm/common/property_define/avatar/title.py extends other_avatar/title.py.
equip_title, auto and speed are ALL_CLIENTS|PERSISTENT. The other ten fields
are OWN_CLIENT|PERSISTENT. title.title is keyed by str: the title table uses
str keys and TagService.get_all_tags tests `tid in titles.keys()`.
"""
from .avatar import KEEP, PRIVATE, PUBLIC
from .schema import Rule

_OWNER = PRIVATE | KEEP
_ALL = PUBLIC | KEEP


def _entry(flags):
    # TitleHandler._refresh_title reads tid and type, then title_msg or name.
    names = ('tid', 'type', 'name', 'title_msg')
    return Rule(dict, flags, children={k: Rule(str, flags) for k in names})


TITLE = Rule(dict, _ALL, children={
    'equip_title': Rule(list, _ALL, item=_entry(_ALL)),
    'auto': Rule(int, _ALL),
    'speed': Rule(int, _ALL),
    'title': Rule(dict, _OWNER, keys=(str,), item=Rule(
        dict, _OWNER, children={'remove_time': Rule(int, _OWNER)})),
    'custom_title': Rule(dict, _OWNER, keys=(str,), item=Rule(
        dict, _OWNER, children={'idx': Rule(int, _OWNER), 'name': Rule(str, _OWNER)})),
    'target_title': Rule(dict, _OWNER, keys=(str,), item=Rule(str, _OWNER)),
    'equip_buff_tid': Rule(str, _OWNER),
    'custom_title_grid_num': Rule(int, _OWNER),
    'equip_title_grid_num': Rule(int, _OWNER),
    'before_get_buff': Rule(dict, _OWNER),
    'before_equip_buff_tid': Rule(str, _OWNER),
    'before_equip_title': Rule(list, _OWNER, item=_entry(_OWNER)),
    'custom_title_tag': Rule(int, _OWNER),
})


def blank():
    """Property-define defaults. The client reads these containers without guarding None."""
    return {'equip_title': [], 'auto': 0, 'speed': 0, 'title': {}, 'custom_title': {},
            'target_title': {}, 'equip_buff_tid': '', 'custom_title_grid_num': 1,
            'equip_title_grid_num': 1, 'before_get_buff': {}, 'before_equip_buff_tid': '',
            'before_equip_title': [], 'custom_title_tag': 0}
