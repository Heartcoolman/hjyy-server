"""TW 63.1.1.79, server-only draft. See M3_WAVE_B3_B4_SPEC.

avatar/npc_token:16–29, npc_favor:121–131, npc_album:18–19, chat:73–77,
118–121, npc_alarm_clock:23–27,105–109,144–147, npc_recycle:17–18,
equip_views:44–60, story_collect:22–23, adventure:35 and xiayi.Clue.
adventure_tips:300–322 consumes the current roster's transient vote map.
SERVER_DRAFT_POLICY: gallery times and dialog history live only in the
checkpoint. Chat.dialog_ts and loaded_state have no persistent flag.
"""
from dataclasses import replace
import re

from .avatar import PRIVATE, SERVER, KEEP
from .schema import ItemBag, Rule

LOCAL = 'b3_jianghu_story'
OWN = PRIVATE | KEEP
HIDDEN = SERVER | KEEP
NUM = Rule(int, OWN)
LIMIT = Rule(int, HIDDEN)
STAMP = Rule(dict, OWN, keys=(int,), item=NUM)
MARKS = Rule(dict, HIDDEN, keys=(int,), item=LIMIT)
LIST = Rule(list, OWN, item=NUM)
CHOICE = Rule(dict, PRIVATE, keys=(bytes,), item=Rule(int, PRIVATE), children={
    'member_ids': Rule(list, PRIVATE, item=Rule(bytes, PRIVATE)),
    'adventure_no': Rule(int, PRIVATE), 'expire_ts': Rule(int, PRIVATE)})
CLOCK = Rule(dict, OWN, children={
    'is_repeat': NUM, 'auto_delete': NUM, 'time': NUM, 'dates': LIST, 'content': Rule(str, OWN)})
CHAT = Rule(dict, OWN, children={
    'topic_avail': STAMP, 'cur_topic': NUM, 'topic_finished': STAMP,
    'dialog_ts': Rule(dict, PRIVATE, keys=(int,), item=Rule(int, PRIVATE)),
    'loaded_state': Rule(int, PRIVATE)})
DYE = Rule(dict, OWN, children={
    'used_dyeing_plan': NUM, 'dyeing_plans': Rule(list, OWN, item=Rule(
        list, OWN, item=Rule(float, OWN)))})
ROOTS = {
    'npc_token_bag': Rule(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={
        'token_No': NUM, 'token_star': NUM, 'token_level': NUM})),
    'npc_album': Rule(dict, OWN, children={key: Rule(dict, OWN, keys=(int,), item=STAMP)
                                          for key in ('npc_photo_unlocked', 'npc_photo_notify')}),
    'npc_recycle': ItemBag(dict, OWN, keys=(int,), item=Rule(dict, OWN, children={
        'recycle_num': NUM, 'refresh_time': LIMIT})),
    'npc_views': Rule(dict, OWN, children={
        'has_views': Rule(dict, OWN, keys=(str,), item=Rule(dict, OWN, children={
            'dressed': NUM, 'valid': NUM})),
        'dress_views': Rule(dict, OWN, keys=(int,), item=STAMP),
        'dyeing': Rule(dict, OWN, keys=(int,), item=DYE)}),
    'xiayi': Rule(dict, OWN, keys=(str,), item=Rule(dict, OWN, children={
        'ID': Rule(str, OWN), 'No': NUM, 'is_finish': NUM, 'npc_id': NUM})),
    LOCAL: Rule(dict, HIDDEN, children={
        'gallery': Rule(dict, HIDDEN, keys=(str,), item=Rule(
            dict, HIDDEN, keys=(int,), item=MARKS)),
        'history': Rule(dict, HIDDEN, keys=(int,), item=MARKS),
        'dialog': MARKS, 'mail_tasks': Rule(dict, HIDDEN, keys=(str,), item=LIMIT),
        'reader': MARKS, 'exchange': MARKS, 'click': MARKS}),
}
PERMISSIONS_GROUPS = {
    'npc_token_bag': ('avatar/npc_token.NpcTokenBag',),
    'npc_album': ('avatar/npc_album.NpcAlbumProp',),
    'npc_views': ('avatar/equip_views.NPCViews',),
    'story_collect': ('avatar/story_collect.StoryCollectProp',),
}


def _plus(rule, **fields):
    return replace(rule, children={**rule.children, **fields})


def extend(schema):
    fields = dict(schema.children, **ROOTS)
    favors = fields['npc_favor_data'].children['favors']
    fields['npc_favor_data'] = _plus(fields['npc_favor_data'], favors=replace(
        favors, item=_plus(favors.item, qingyi=NUM, qingyi_level=NUM)))
    alarm = fields['npc_alarm_clock']
    fields['npc_alarm_clock'] = _plus(
        alarm, unlock_npcs=LIST, alarm_clock_info=_plus(
            alarm.children['alarm_clock_info'], npc_nos=LIST, select_act_tags=LIST,
            custom_count=NUM, custom_alarm_clocks=Rule(list, OWN, item=CLOCK)))
    fields['base'] = _plus(fields['base'], tianji_point=NUM, retrospection_chapter_no=NUM)
    fields['chat'] = _plus(fields['chat'], npc_chat_info=Rule(dict, OWN, keys=(int,), item=CHAT),
                           npc_topic_pending=STAMP)
    fields['adventure'] = _plus(fields['adventure'], tianji_add=STAMP)
    fields['story_collect'] = _plus(fields['story_collect'], biography_notify=STAMP,
                                    biography_title_notify=STAMP)
    task = fields['team'].children['task_data']
    fields['team'] = _plus(fields['team'], task_data=replace(
        _plus(task, exchange_adventure=CHOICE), keys=(str,),
        string_key=re.compile('adventure_team_[1-9][0-9]*'), item=CHOICE))
    return replace(schema, children=fields)


def restore(data):
    history = data.get(LOCAL, {}).get('history', {})
    for npc, entry in data.get('chat', {}).get('npc_chat_info', {}).items():
        entry.update(dialog_ts=dict(history.get(npc, {})), loaded_state=1)
    return data
