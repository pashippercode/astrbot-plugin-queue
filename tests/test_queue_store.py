"""queue_store 纯逻辑自测：python tests/test_queue_store.py"""

from __future__ import annotations

import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from queue_store import (  # noqa: E402
    ALIAS_RE,
    CARD_CMD_RE,
    CLEAR_TIME_RE,
    CREATE_RE,
    DELETE_RE,
    HELP_RE,
    LIST_RE,
    MUTATION_FILTER,
    QUERY_FILTER,
    ROAD_USER_ID,
    QueueStore,
    as_filter,
    parse_card,
    parse_leave,
    parse_mutation,
    parse_query,
)

SCOPE = "group:751321267"
FAILURES = []


def check(name: str, actual, expected) -> None:
    if actual != expected:
        FAILURES.append(f"{name}: 期望 {expected!r}，实际 {actual!r}")
        print(f"[FAIL] {name}: 期望 {expected!r}，实际 {actual!r}")
    else:
        print(f"[ok] {name}")


def expect_true(name: str, value) -> None:
    check(name, bool(value), True)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def test_parse() -> None:
    mutation = parse_mutation("mj+1")
    check("parse +1 key", mutation.key, "mj")
    check("parse +1 num", mutation.num, 1)
    check("parse +1 pure", mutation.pure, False)
    expect_true("parse +1 explicit", mutation.explicit_op)

    mutation = parse_mutation("mj-2 -p")
    check("parse -2 -p num", mutation.num, 2)
    check("parse -2 -p pure", mutation.pure, True)

    mutation = parse_mutation("mj＝5")
    check("parse 全角等号 op", mutation.op, "=")
    check("parse 全角等号 num", mutation.num, 5)

    mutation = parse_mutation("mj５")
    check("parse 全角数字 num", mutation.num, 5)
    check("parse 无运算符 explicit", mutation.explicit_op, False)

    mutation = parse_mutation("mj5")
    check("parse 无运算符 key", mutation.key, "mj")

    mutation = parse_mutation("窝2+1")
    check("parse 带数字队名 key", mutation.key, "窝2")
    check("parse 带数字队名 num", mutation.num, 1)

    check("纯数字不算变更", parse_mutation("123"), None)
    check("无数字不算变更", parse_mutation("mj"), None)
    check("普通聊天不算变更", parse_mutation("今天天气不错"), None)

    check("query mj", parse_query("mj"), "m")
    check("query 光窝j", parse_query("光窝j"), "光窝")
    check("query 光窝几人", parse_query("光窝几人"), "光窝")
    check("query 光窝多少人", parse_query("光窝多少人"), "光窝")
    check("query /查队列 光窝", parse_query("/查队列 光窝"), "光窝")
    check("query 非队列词", parse_query("今天天气"), None)

    check("card 报名 3", parse_card("报名 3"), ("报名", None, 3))
    check("card /报名 莉窝 2", parse_card("/报名 莉窝 2"), ("报名", "莉窝", 2))
    check("card 擦卡 光窝 1", parse_card("擦卡 光窝 1"), ("擦卡", "光窝", 1))
    check("leave 退队", parse_leave("退队"), ("退队", None))
    check("leave 退卡 光窝", parse_leave("退卡 光窝"), ("退卡", "光窝"))


# ---------------------------------------------------------------------------
# 队列行为
# ---------------------------------------------------------------------------


def fresh_store() -> QueueStore:
    store = QueueStore(clear_time="02:00")
    return store


def test_crud() -> None:
    store = fresh_store()
    check("创建队列", store.create_queue(SCOPE, "光窝"), "创建队列成功 光窝")
    check("重名创建", store.create_queue(SCOPE, "光窝"), "光窝 已存在")
    check("空名创建", store.create_queue(SCOPE, "  "), "队列名不能为空")
    check("添加别名", store.add_alias(SCOPE, "光窝", "g"), "给队列 光窝 添加别名 g 成功")
    check("别名占用", store.add_alias(SCOPE, "光窝", "g"), "g 已被占用")
    check("别名解析", store.resolve(store.scope(SCOPE), "g").name, "光窝")
    check("删除队列", store.delete_queue(SCOPE, "g"), "删除队列成功 光窝")
    check("删除不存在的队列", store.delete_queue(SCOPE, "光窝"), "光窝 不存在")
    check("空查询", store.query(SCOPE, "光窝"), "光窝 不存在")


def test_add_and_dedupe() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")

    message = store.modify(SCOPE, "光窝", "+", 1, "u1", "甲", False)
    state = store.scope(SCOPE)
    queue = store.resolve(state, "光窝")
    check("+1 人数", len(queue.members), 1)
    check("+1 是自己", queue.members[0].user_id, "u1")
    expect_true("+1 文案含人数", "光窝 现在有 1 人（0 名路人）" in message)

    store.modify(SCOPE, "光窝", "+", 1, "u1", "甲", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("已在队 +1 不重复占位", len(queue.members), 2)
    check("已在队 +1 补充路人", queue.members[1].user_id, ROAD_USER_ID)

    store.modify(SCOPE, "光窝", "+", 2, "u2", "乙", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("新人 +2 总人数", len(queue.members), 4)
    check("新人 +2 占一个路人位", queue.members[2].user_id, ROAD_USER_ID)
    check("新人 +2 排在队尾", queue.members[3].user_id, "u2")

    store.modify(SCOPE, "光窝", "+", 2, "u3", "丙", True)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("-p 加人不算自己", len(queue.members), 6)
    check("-p 加人全是路人", queue.members[5].user_id, ROAD_USER_ID)

    state = store.scope(SCOPE)
    check("最后更新人", store.resolve(state, "光窝").last_updater, "丙")


def test_sub_keeps_self_first() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.modify(SCOPE, "光窝", "+", 3, "u1", "甲", False)  # 2 路人 + 甲
    store.modify(SCOPE, "光窝", "-", 1, "u1", "甲", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("-1 先退自己", [m.user_id for m in queue.members], [ROAD_USER_ID, ROAD_USER_ID])

    store.modify(SCOPE, "光窝", "+", 1, "u1", "甲", False)
    store.modify(SCOPE, "光窝", "-", 1, "u2", "乙", False)  # 乙不在队里，减掉一个路人
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("-1 无自己时减路人", len(queue.members), 2)

    store.modify(SCOPE, "光窝", "-", 1, "u1", "甲", True)  # -p：先路人
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("-p 减人先路人", [m.user_id for m in queue.members], ["u1"])

    check("减 0 被拒", store.modify(SCOPE, "光窝", "-", 0, "u1", "甲", False), "人数变化不能为 0")
    check("加 0 被拒", store.modify(SCOPE, "光窝", "+", 0, "u1", "甲", False), "人数变化不能为 0")


def test_set() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.modify(SCOPE, "光窝", "=", 3, "u1", "甲", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("=3 总人数", len(queue.members), 3)
    check("=3 两路人加自己", [m.user_id for m in queue.members], [ROAD_USER_ID, ROAD_USER_ID, "u1"])

    store.modify(SCOPE, "光窝", "=", 1, "u1", "甲", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("=1 缩到 1 人且是自己", [m.user_id for m in queue.members], ["u1"])

    # -p 的 =N 只调人数，不动已在队的人
    store2 = fresh_store()
    store2.create_queue(SCOPE, "光窝")
    store2.modify(SCOPE, "光窝", "=", 2, "u2", "乙", True)
    queue = store2.resolve(store2.scope(SCOPE), "光窝")
    check("-p =2 全是路人", [m.user_id for m in queue.members], [ROAD_USER_ID, ROAD_USER_ID])


def test_card_and_leave() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.modify(SCOPE, "光窝", "=", 3, "u9", "丁", True)
    message = store.sign(SCOPE, None, 2, "u1", "甲")
    expect_true("报名文案前缀", message.startswith("报名成功！\n光窝 现在有 3 人（2 名路人）"))
    check(
        "报名后位置 2 是自己",
        store.resolve(store.scope(SCOPE), "光窝").members[1].user_id,
        "u1",
    )
    check("报名越界", store.sign(SCOPE, None, 9, "u1", "甲"), "位置不对，当前队列共 3 人。")
    check("擦卡成功前缀", store.clear_card(SCOPE, None, 2).startswith("擦卡成功！"), True)
    check("踢卡成功前缀", store.kick_card(SCOPE, None, 1).startswith("踢卡成功！"), True)
    check("退队未在队", store.leave(SCOPE, "u404"), "你当前不在任何排队队列中。")
    store.sign(SCOPE, None, 1, "u5", "戊")
    check("退队成功", store.leave(SCOPE, "u5"), "已成功退出排队队列。")
    check("退不存在队列", store.leave(SCOPE, "u5", "莉窝"), "莉窝 不存在")


def test_default_target_hint() -> None:
    store = fresh_store()
    check("无队列时提示", store.sign(SCOPE, None, 1, "u1", "甲"), "当前还没有任何队列，请先使用 /创建队列 <队列名> 创建")
    store.create_queue(SCOPE, "光窝")
    check("唯一队列自动选中", store.sign(SCOPE, None, 1, "u1", "甲").startswith("位置不对"), True)
    store.create_queue(SCOPE, "莉窝")
    check(
        "多队列要求指定",
        store.sign(SCOPE, None, 1, "u1", "甲"),
        "本群有多个队列，请指定队列名：光窝、莉窝",
    )


def test_lazy_reset() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.modify(SCOPE, "光窝", "+", 2, "u1", "甲", False)
    state = store.scope(SCOPE)
    state.clear_time = "00:00"  # 一定已经过了清空时间
    queue = store.resolve(state, "光窝")
    queue.last_reset_date = "2000-01-01"

    message = store.query(SCOPE, "光窝")
    check("清空后队列为空", len(store.resolve(store.scope(SCOPE), "光窝").members), 0)
    check("清空文案", message, "光窝 队列今日尚未有人上传，上次清空时间（00:00）")

    # 清空发生在"所有路径"：modify 也会先清空
    store.modify(SCOPE, "光窝", "+", 1, "u1", "甲", False)
    queue = store.resolve(store.scope(SCOPE), "光窝")
    check("清空后 +1 只有 1 人", len(queue.members), 1)
    check("清空后 +1 是自己", queue.members[0].user_id, "u1")

    # 同一天不重复清空
    before = store.resolve(store.scope(SCOPE), "光窝").last_reset_date
    store.modify(SCOPE, "光窝", "+", 1, "u1", "甲", False)
    check("同日不重复清空", store.resolve(store.scope(SCOPE), "光窝").last_reset_date, before)


def test_clear_time_validation() -> None:
    store = fresh_store()
    check("改清空时间", store.set_clear_time(SCOPE, "3:5"), "时间格式不对 只能是 HH:mm")
    check("改清空时间 ok", store.set_clear_time(SCOPE, "3:05"), "清空时间已修改为 03:05")
    check("改清空时间全角", store.set_clear_time(SCOPE, "２３：５９"), "清空时间已修改为 23:59")
    check("非法小时", store.set_clear_time(SCOPE, "24:00"), "时间格式不对 只能是 HH:mm")


def test_persistence_round_trip() -> None:
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.add_alias(SCOPE, "光窝", "g")
    store.modify(SCOPE, "光窝", "+", 2, "u1", "甲", False)
    store.create_queue("group:1", "莉窝")

    payload = store.to_dict()
    restored = QueueStore()
    restored.load_dict(payload)
    check("持久化往返", restored.to_dict(), payload)
    check("往返后仍可解析别名", restored.resolve(restored.scope(SCOPE), "g").name, "光窝")

    broken = QueueStore()
    broken.load_dict({"version": 2, "scopes": {SCOPE: {"queues": {"坏数据": "not-a-dict"}}}})
    check("坏数据容错", broken.scope(SCOPE).queues, {})


def _matches(pattern: str, text: str) -> bool:
    """模拟 AstrBot 的 RegexFilter：对 strip 后的整条消息做 re.search。"""
    return bool(re.search(pattern, text.strip()))


def test_filters() -> None:
    for text in ("mj+1", "mj-1 -p", "mj=5", "mj5", "光窝+2", "/mj+1", "mj＋1", "mj＝5", "mj+1\n莉窝+2"):
        expect_true(f"人数上报过滤器命中 {text!r}", _matches(MUTATION_FILTER, text))
    for text in ("今天天气不错", "我打到 12 了", "hello world", "mj", "mj+1\n今晚吃什么", "报名 3"):
        check(f"人数上报过滤器放行 {text!r}", _matches(MUTATION_FILTER, text), False)

    for text in ("mj", "光窝j", "光窝几人", "光窝多少人", "/查队列 光窝", "查队列 光窝"):
        expect_true(f"查询过滤器命中 {text!r}", _matches(QUERY_FILTER, text))
    for text in ("今天天气", "hello", "mj+1", "队列", "光窝+2"):
        check(f"查询过滤器放行 {text!r}", _matches(QUERY_FILTER, text), False)

    card_filter = as_filter(CARD_CMD_RE)
    for text in ("报名 3", "/报名 光窝 2", "擦卡 1", "踢卡 光窝 3", "退队", "退勤", "退卡 光窝"):
        expect_true(f"排队操作过滤器命中 {text!r}", _matches(card_filter, text))
    for text in ("小团体报名", "报名费 3 元", "退退退"):
        check(f"排队操作过滤器放行 {text!r}", _matches(card_filter, text), False)

    for pattern, text in (
        (as_filter(CREATE_RE), "创建队列 光窝"),
        (as_filter(ALIAS_RE), "添加别名 光窝 g"),
        (as_filter(DELETE_RE), "删除队列 光窝"),
        (as_filter(CLEAR_TIME_RE), "修改清空队列时间 02:00"),
        (as_filter(LIST_RE), "队列列表"),
        (as_filter(HELP_RE), "队列帮助"),
    ):
        expect_true(f"管理指令过滤器命中 {text!r}", _matches(pattern, text))

    # 普通聊天里出现这些词不应被整串匹配
    check("管理指令不吞普通句", _matches(as_filter(CREATE_RE), "帮我创建队列"), False)
    check("队列列表不吞普通句", _matches(as_filter(LIST_RE), "看看队列列表吧"), False)

    # 过滤器命中但解析不出东西时必须静默（不能误伤聊天）
    for text in ("123", "2026", "12"):
        check(f"{text!r} 不产生人数变更", parse_mutation(text), None)
    # abc1 会按"无运算符 =N"解析（与 Koishi 一致），是否响应取决于队列是否存在
    mutation = parse_mutation("abc1")
    check("abc1 走隐式 =1", (mutation.key, mutation.num, mutation.op), ("abc", 1, "="))


def test_chat_corpus_is_silent() -> None:
    """群里已有队列时，普通聊天也不应被解析成人数变更。"""
    store = fresh_store()
    store.create_queue(SCOPE, "光窝")
    store.add_alias(SCOPE, "光窝", "g")
    state = store.scope(SCOPE)
    chat = [
        "今晚吃什么",
        "我打到 12 了",
        "hello world",
        "123",
        "2026 年了",
        "abc1",
        "草+1",
        "这也太草了吧+1",
        "mtc1",
        "+1",
        "j",
        "算了",
        "gkd",
    ]
    for text in chat:
        mutation = parse_mutation(text)
        if mutation is None:
            continue
        expect_true(
            f"聊天语料 {text!r} 不指向已有队列",
            store.resolve(state, mutation.key) is None,
        )


def main() -> int:
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            print(f"\n=== {name} ===")
            func()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for item in FAILURES:
            print(" -", item)
        return 1
    print(f"全部通过（{datetime.now():%Y-%m-%d %H:%M:%S}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
