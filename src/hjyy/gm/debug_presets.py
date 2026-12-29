"""Local operator fixtures only. Never consulted by gameplay or TW table loading."""

OFFLINE_SCENES = (74, 2104, 5, 7, 11, 2001)
OFFLINE_HOME = OFFLINE_SCENES[0]
CHAPTER_OFFER = 19080
CHAPTER_ACTION = f'chapter_side_{CHAPTER_OFFER}'

GROWTH_LAB = (
    ('@lv 68', '68 级测试环境：设置等级 → 68'),
    ('@fixture gold 100000', '68 级测试环境：调试余额覆写 gold → 100000'),
    ('@add 306001 5', '68 级测试环境：发放玉珀 306001 × 5'),
    ('@add 324001 10', '68 级测试环境：发放绝学心得丹 324001 × 10'),
)
