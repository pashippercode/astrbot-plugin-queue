"""astrbot-plugin-queue · 排队管理插件（本地队列，无 nearcade 联动）。

队列语义移植自 qqbot 服务器上 ``koishi-plugin-nearcade`` 的本地队列补丁，
只保留队列本体：创建/删除/别名、人数上报（``+N`` / ``-N`` / ``=N`` / ``-p``）、
报名 / 擦卡 / 踢卡 / 退队、``j`` 类后缀查询、每日定时清空、按群隔离。

用到的指令（``/`` 可省略，全角 ``／``、全角数字与运算符均可）：

    队列管理 : /创建队列 <名> | /添加别名 <名> <别名> | /删除队列 <名>
               /修改清空队列时间 <HH:mm> | /队列列表
    查询     : /查队列 <名> | /队列 <名> | <别名>j（也支持 jk/jr/几/几人/多少人…）
    人数上报 : <别名>+N | <别名>-N | <别名>=N | <别名>N（等价 =N）
               末尾加 -p 表示"纯人数调整"：加人时占位为路人、减人时不动自己
    排队操作 : /报名 [队列] <序号> | /擦卡 [队列] <序号> | /踢卡 [队列] <序号>
    退队     : 退队 | 退勤 | 退卡 [队列]
    帮助     : /队列帮助
"""

from __future__ import annotations

import asyncio
import re
from typing import Optional

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .queue_store import (
    ALIAS_RE,
    CARD_CMD_RE,
    CLEAR_TIME_RE,
    CREATE_RE,
    DELETE_RE,
    HELP_RE,
    LIST_RE,
    MUTATION_FILTER,
    QUERY_FILTER,
    QueueStore,
    as_filter,
    normalize,
    parse_card,
    parse_leave,
    parse_mutation,
    parse_query,
)

DEFAULT_CLEAR_TIME = "02:00"
DEFAULT_MAX_LINES = 8

_HELP_TEXT = """排队管理插件（本地队列，不含 nearcade 联动）
/创建队列 <队列名>
/添加别名 <队列名> <别名>
/删除队列 <队列名>
/修改清空队列时间 <HH:mm>
/队列列表
/查队列 <队列名>  或  <别名>j / <别名>几人 / <别名>多少人 …
<别名>+N  加 N 人（自己入队）
<别名>-N  减 N 人（先退自己，再路人，最后按先来后到）
<别名>=N  直接把队列人数设成 N
<别名>N   同 <别名>=N
上面三行末尾加 -p：只调人数，不把自己算进去
/报名 [队列名] <序号>
/擦卡 [队列名] <序号>
/踢卡 [队列名] <序号>
退队 / 退勤 / 退卡 [队列名]"""


class QueuePlugin(Star):
    """排队管理插件：本地队列管理、人数上报、报名/擦卡/踢卡、按群隔离、每日定时清空。"""

    def __init__(self, context: Context, config: Optional[dict] = None):
        super().__init__(context)
        config = config or {}
        self.clear_time = str(config.get("clear_time") or DEFAULT_CLEAR_TIME)
        self.group_scoped = bool(config.get("group_scoped", True))
        self.default_queue = str(config.get("default_queue") or "").strip()
        try:
            self.max_lines = max(1, int(config.get("max_lines_per_message") or DEFAULT_MAX_LINES))
        except (TypeError, ValueError):
            self.max_lines = DEFAULT_MAX_LINES

        self.store = QueueStore(clear_time=self.clear_time, default_queue=self.default_queue)
        self._loaded = False
        self._load_lock = asyncio.Lock()

    # ---- 生命周期 --------------------------------------------------------

    async def initialize(self) -> None:
        await self._ensure_loaded()

    async def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        async with self._load_lock:
            if self._loaded:
                return
            try:
                data = await self.get_kv_data("state", None)
                self.store.load_dict(data)
            except Exception as exc:  # 读不到就当空队列，绝不因持久化问题拒绝服务
                self.logger.warning(f"queue: 读取队列数据失败：{exc}")
            self._loaded = True

    async def _save(self) -> None:
        try:
            await self.put_kv_data("state", self.store.to_dict())
        except Exception as exc:
            self.logger.error(f"queue: 保存队列数据失败：{exc}")

    # ---- 工具 ------------------------------------------------------------

    def _scope_id(self, event: AstrMessageEvent) -> str:
        if not self.group_scoped:
            return "global"
        try:
            group_id = event.get_group_id() or ""
        except Exception:
            group_id = ""
        if group_id:
            return f"group:{group_id}"
        return f"umo:{event.unified_msg_origin}"

    @staticmethod
    def _sender(event: AstrMessageEvent) -> tuple:
        user_id = str(event.get_sender_id() or "")
        display_name = str(event.get_sender_name() or user_id)
        return user_id, display_name

    @staticmethod
    def _match(pattern: str, text: str) -> Optional[re.Match]:
        return re.fullmatch(pattern, normalize(text))

    # ---- 队列管理 --------------------------------------------------------

    @filter.regex(as_filter(CREATE_RE))
    async def cmd_create_queue(self, event: AstrMessageEvent):
        match = self._match(CREATE_RE, event.message_str)
        if not match:
            return
        await self._ensure_loaded()
        message = self.store.create_queue(self._scope_id(event), match.group("name"))
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    @filter.regex(as_filter(ALIAS_RE))
    async def cmd_add_alias(self, event: AstrMessageEvent):
        match = self._match(ALIAS_RE, event.message_str)
        if not match:
            return
        await self._ensure_loaded()
        message = self.store.add_alias(
            self._scope_id(event), match.group("name"), match.group("alias")
        )
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    @filter.regex(as_filter(DELETE_RE))
    async def cmd_delete_queue(self, event: AstrMessageEvent):
        match = self._match(DELETE_RE, event.message_str)
        if not match:
            return
        await self._ensure_loaded()
        message = self.store.delete_queue(self._scope_id(event), match.group("name"))
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    @filter.regex(as_filter(CLEAR_TIME_RE))
    async def cmd_set_clear_time(self, event: AstrMessageEvent):
        match = self._match(CLEAR_TIME_RE, event.message_str)
        if not match:
            return
        await self._ensure_loaded()
        message = self.store.set_clear_time(self._scope_id(event), match.group("value"))
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    @filter.regex(as_filter(LIST_RE))
    async def cmd_list_queues(self, event: AstrMessageEvent):
        if not self._match(LIST_RE, event.message_str):
            return
        await self._ensure_loaded()
        message = self.store.list_queues(self._scope_id(event))
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    @filter.regex(as_filter(HELP_RE))
    async def cmd_help(self, event: AstrMessageEvent):
        if not self._match(HELP_RE, event.message_str):
            return
        yield event.plain_result(_HELP_TEXT)
        event.stop_event()

    # ---- 查询 ------------------------------------------------------------

    @filter.regex(QUERY_FILTER)
    async def cmd_query(self, event: AstrMessageEvent):
        key = parse_query(event.message_str)
        if not key:
            return
        await self._ensure_loaded()
        scope_id = self._scope_id(event)
        state = self.store.scope(scope_id)
        if self.store.resolve(state, key) is None:
            return  # 不是队列名，静默放行给其它插件
        message = self.store.query(scope_id, key)
        await self._save()
        yield event.plain_result(message)
        event.stop_event()

    # ---- 人数上报 --------------------------------------------------------

    @filter.regex(MUTATION_FILTER)
    async def cmd_modify(self, event: AstrMessageEvent):
        raw = normalize(event.message_str)
        if not raw:
            return
        lines = [line.strip() for line in raw.split("\n") if line.strip()]
        if not lines or len(lines) > self.max_lines:
            return

        await self._ensure_loaded()
        scope_id = self._scope_id(event)
        state = self.store.scope(scope_id)
        user_id, display_name = self._sender(event)

        replies = []
        for line in lines:
            mutation = parse_mutation(line)
            if mutation is None:
                continue
            if (
                not mutation.explicit_op
                and self.store.resolve(state, f"{mutation.key}{mutation.num}") is not None
            ):
                continue  # 整串本身就是一个队列名（如队列就叫 mj5），不按 =N 处理
            if self.store.resolve(state, mutation.key) is None:
                continue  # 未知队列静默跳过，避免误伤普通聊天
            replies.append(
                self.store.modify(
                    scope_id,
                    mutation.key,
                    mutation.op,
                    mutation.num,
                    user_id,
                    display_name,
                    mutation.pure,
                )
            )
        if not replies:
            return
        await self._save()
        yield event.plain_result("\n".join(replies))
        event.stop_event()

    # ---- 报名 / 擦卡 / 踢卡 / 退队 ---------------------------------------

    @filter.regex(as_filter(CARD_CMD_RE))
    async def cmd_card(self, event: AstrMessageEvent):
        raw = normalize(event.message_str)
        await self._ensure_loaded()
        scope_id = self._scope_id(event)
        user_id, display_name = self._sender(event)

        card = parse_card(raw)
        if card is not None:
            action, key, pos = card
            if action == "报名":
                message = self.store.sign(scope_id, key, pos, user_id, display_name)
            elif action == "擦卡":
                message = self.store.clear_card(scope_id, key, pos, display_name)
            else:
                message = self.store.kick_card(scope_id, key, pos, display_name)
            await self._save()
            yield event.plain_result(message)
            event.stop_event()
            return

        leave = parse_leave(raw)
        if leave is not None:
            _, key = leave
            message = self.store.leave(scope_id, user_id, key, display_name)
            await self._save()
            yield event.plain_result(message)
            event.stop_event()
