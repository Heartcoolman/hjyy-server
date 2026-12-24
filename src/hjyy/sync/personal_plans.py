"""Private TW plan fields. Opaque creation previews remain outside the checkpoint."""
from .avatar import KEEP, PRIVATE
from .schema import Rule

_FLAGS = PRIVATE | KEEP
_INT = Rule(int, _FLAGS)
_FACE = Rule(dict, _FLAGS, children={
    'face_info': Rule(bytes, _FLAGS), 'face_info_version': _INT,
    'hair': _INT, 'face': _INT,
})
_EQUIP = Rule(dict, _FLAGS, children={'refine_plan': _INT, 'teji_no': _INT})
_PLAN = Rule(dict, _FLAGS, children={
    'name': Rule(str, _FLAGS),
    'potential_no': _INT, 'secret_plan_no': _INT, 'zhenfa_no': _INT,
    'renwuzhi_no': _INT, 'diamond_fangan_no': _INT,
    'equip_plan': Rule(dict, _FLAGS, keys=(str,), item=_EQUIP),
    'dragon_diamond_plan': Rule(dict, _FLAGS, keys=(str,), item=_INT),
})

ROOTS = {
    'appearance': Rule(dict, _FLAGS, children={
        'makeup_plan': Rule(dict, _FLAGS, keys=(int,), item=_FACE),
    }),
    'numerical_plan': Rule(dict, _FLAGS, keys=(int,), item=_PLAN,
                           children={'current_plan_no': _INT}),
}
