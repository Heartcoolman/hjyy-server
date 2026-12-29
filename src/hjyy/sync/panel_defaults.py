"""TW 63.1.1.79 owner panel inputs. Do not create memberships or activate modes."""
from dataclasses import replace

from .avatar import KEEP, PRIVATE
from .schema import Flag, Rule

OWN = PRIVATE | KEEP
SOUL = Flag.SOUL_NEED
# Empty typed objects let the client invoke its own property methods. There is
# no evidence for individual dynamic records, so these maps accept no entries.
ROOTS = {
    # simple_chat_panel:242,2031 -> match_team.get_tag_team:140-143
    'match_team_data': Rule(dict, OWN | SOUL, children={'team_infos': Rule(dict, PRIVATE)}),
    # team_add_service:29-31 and jingmai_service:239 -> jingmai_enter:29
    'team_add': Rule(dict, OWN | SOUL, children={'add_info': Rule(dict, OWN)}),
    'jingmai_enter': Rule(dict, OWN, children={'jingmai_cd_dic': Rule(dict, OWN)}),
    # jieyuan_fund_service:73-76 -> avatar/jieyuan:127,138. No partner.
    'jieyuan_data': Rule(dict, OWN, children={
        'jid': Rule(str, OWN | SOUL), 'members': Rule(dict, OWN | SOUL),
    }),
    # skill_service:156,223 reads the neutral form before inspecting the slot.
    # Only the owner needs this projection. No public change or saved costume.
    'makeup_data': Rule(dict, PRIVATE, children={'No': Rule(int, PRIVATE)}),
}
PERMISSIONS_GROUPS = {
    'match_team_data': ('avatar/match_team.MatchTeamProp',),
    'team_add': ('avatar/team_add.TeamAddBag',),
    'jingmai_enter': ('avatar/jingmai_enter.JingMaiEnterProp',),
    'jieyuan_data': ('other_avatar/jieyuan.Jieyuan', 'avatar/jieyuan.Jieyuan'),
    'makeup_data': ('other_avatar/makeup.MakeupProp',),
}


def extend(schema):
    return replace(schema, children={**schema.children, **ROOTS})


def restore(data):
    for root, rule in ROOTS.items():
        group = data.setdefault(root, {})
        for name, field in rule.children.items():
            group.setdefault(name, field.kind())
    # plan_set:1325-1330,1343,1354. First slot is free, slots 2/3 are paid.
    data.setdefault('numerical_plan', {}).setdefault(1, {})
