"""TW 63.1.1.79. Direct call sites in docs/M3_WAVE_B3_B4_SPEC.md."""
from hjyy.services import b3_jianghu_story as story
from .registry import Method

ROUTES = {
    name: Method(story.request, (arity,), 'catalog') for name, arity in {
        'biography_clear_notify': 2, 'npc_pause_patrol': 1, 'npc_photo_clear_notify': 2,
        story.RECYCLE: 2, 'npc_restart_patrol': 1, 'qingyi_level_up': 1,
        story.ALARM_ADD: 1, story.ALARM_UPDATE: 2, story.ALARM_TAGS: 1, story.ALARM_NPCS: 1,
        'rpc_bigjianghu_collision_happen': 1, 'rpc_bigjianghu_curr_state_name_sync': 1,
        'rpc_bigjianghu_play_animation': 2, 'rpc_bigjianghu_play_skill': 1,
        story.QUERY: 1, story.CHAT: 2, 'rpc_dress_npc_view': 2, 'rpc_npc_collide_by_no': 4,
        'rpc_npc_equip_view_dyeing': 4, 'rpc_npc_unlock_dyeing_plan': 3,
        'rpc_npc_use_dyeing_plan': 3, 'rpc_sew_npc_view': 1, 'rpc_take_off_npc_view': 2,
        **dict.fromkeys(story.TOKENS, 1), 'rpc_xiayi_delete_clue': 1, 'rpc_xiayi_select_clue': 2,
        'try_get_npc_mapping': 1, story.CONFIRM: 1, story.REQUEST: 1, story.TIANJI: 1,
        story.OPTIONS: 0, story.VOTE: 2, story.TRICK: 1, story.READ: 1, story.MAIL_TASK: 2,
        story.REVIEW: 1, 'rpc_finish_template_photo_task': 0,
        'rpc_qiyu_miehuo_collide_interactcom': 1, 'rpc_qiyu_miehuo_game_end': 1,
        'rpc_qiyu_miehuo_game_start': 0, 'rpc_storyline_event': 1, 'zhuxian_jieyu_leave': 0,
        'zhuxian_jieyu_start_collect': 1,
    }.items()
}
ROUTES['rpc_stop_prologue'] = Method(story.request, (0,), 'catalog', ('prologue_id',))


async def confirm_snapshot(session, entity_id, revision):
    for receipt in await session.app.db.pending(entity_id):
        if receipt.operation.startswith('b3story.') and receipt.revision <= revision:
            await session.app.db.delivered(receipt)
