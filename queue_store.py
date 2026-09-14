"""排队/队列核心逻辑（不依赖 AstrBot，可单独单测）。

队列语义移植自 qqbot 服务器上 ``koishi-plugin-nearcade`` 的本地队列补丁
（``arcadeQueues`` 模型 + ``getOrCreateQueue`` / ``formatQueueMessage`` /
``modifyQueue``，见 lib/index.js L381-L983），并剥离全部 nearcade 联动：

* 不涉及机厅绑定（arcades）、在勤上报（reportAttendance）、附近机厅搜索
  （discoverArcades）、机台别名与默认机台；
* 队列主键从 ``(arcadeId, channelId)`` 改为 ``(scope, 队列名)``，
  ``scope`` 由调用方给出（通常是一个群）。

刻意保留的两处差异（相对于 Koishi 版）：

* ``-N``：先移除自己，再依次移除路人、其余报名者（FIFO）；
  Koishi 版是"先路人，再 FIFO"。按用户 2026-09-14 的决定保留本品行为。
* ``=N``：非 ``-p`` 时先把操作者从队列里摘掉，调整人数后再把自己放到队尾。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

ROAD_USER_ID = "road"
ROAD_NAME = "路人"

TIME_FMT = "%H:%M"
DATE_FMT = "%Y-%m-%d"

DEFAULT_CLEAR_TIME = "02:00"

#: 人数运算符（含全角与 emoji，对齐 Koishi 版 attendanceOperators）
PLUS_OPS = "+＋➕"
MINUS_OPS = "-－➖"
EQUAL_OPS = "=＝🟰"
OPERATORS = PLUS_OPS + MINUS_OPS + EQUAL_OPS

COMMAND_PREFIX = "/／"

#: 查询后缀，对齐 Koishi 版 attendanceQuerySuffix（L173-L194）
QUERY_SUFFIXES = (
    "j",
    "jk",
    "jr",
    "jgr",
    "dsr",
    "yjk",
    "yjr",
    "yjgr",
    "ydsk",
    "ydsr",
    "几",
    "几卡",
    "几人",
    "几个人",
    "多少人",
    "有几卡",
    "有几人",
    "有几个人",
    "有多少卡",
    "有多少人",
)
QUERY_SUFFIXES_SORTED = tuple(sorted(set(QUERY_SUFFIXES), key=len, reverse=True))

_QUERY_COMMAND_RE = re.compile(
    "[" + re.escape(COMMAND_PREFIX) + "]?(?:查队列|队列|查队)\\s+(?P<key>\\S+)",
)

_TRANSLATE = {ord("０") + i: str(i) for i in range(10)}
_TRANSLATE.update(
    {
        ord("："): ":",
        ord("／"): "/",
        ord("\u3000"): " ",
        # 全角/emoji 运算符统一成半角，后续解析只看半角
        ord("＋"): "+",
        ord("➕"): "+",
        ord("－"): "-",
        ord("➖"): "-",
        ord("＝"): "=",
        ord("🟰"): "=",
    },
)

_OP_CLASS = re.escape(OPERATORS)

#: ``<队列名><运算符><人数> [-p]`` 或 ``<队列名><人数>``（后者等价于 ``=N``）
_MUTATION_RE = re.compile(
    "(?P<key>[^\\s" + _OP_CLASS + "]{1,64}?)"
    "(?:(?P<op>[" + _OP_CLASS + "])\\s*(?P<num1>\\d{1,3})|(?P<num2>\\d{1,3}))"
    "(?:\\s*(?P<pure>[-－][pP]))?",
)

_CARD_RE = re.compile(
    "[" + re.escape(COMMAND_PREFIX) + "]?"
    "(?P<action>报名|擦卡|踢卡)(?:\\s+(?P<key>\\S+))?\\s+(?P<pos>\\d+)",
)

_LEAVE_RE = re.compile(
    "[" + re.escape(COMMAND_PREFIX) + "]?"
    "(?P<action>退队|退勤|退卡)(?:\\s+(?P<key>\\S+))?",
)

# ---------------------------------------------------------------------------
#  指令模式（解析与 main.py 的 filter.regex 共用同一份定义）
# ---------------------------------------------------------------------------

_PREFIX = "[" + re.escape(COMMAND_PREFIX) + "]?"

CREATE_RE = _PREFIX + r"(?:创建队列|新建队列)\s+(?P<name>\S+)"
ALIAS_RE = _PREFIX + r"(?:添加别名|追加别名)\s+(?P<name>\S+)\s+(?P<alias>\S+)"
DELETE_RE = _PREFIX + r"(?:删除队列|移除队列)\s+(?P<name>\S+)"
CLEAR_TIME_RE = _PREFIX + r"修改清空队列时间\s+(?P<value>\S+)"
LIST_RE = _PREFIX + r"(?:队列列表|所有队列|查所有队列)"
HELP_RE = _PREFIX + r"(?:队列帮助|排队帮助|查队列帮助)"
CARD_CMD_RE = _PREFIX + r"(?:报名|擦卡|踢卡|退队|退勤|退卡)(?:\s+\S+){0,2}"

#: 单行人数上报：``<队列名><运算符><人数> [-p]`` 或 ``<队列名><人数> [-p]``
MUTATION_LINE = (
    _PREFIX + r"[^\s" + _OP_CLASS + r"]{1,64}"
    r"(?:[" + _OP_CLASS + r"]\s*\d{1,3}|\d{1,3})"
    r"(?:\s*[-－][pP])?"
)
#: 允许一条消息里贴多行人数上报
MUTATION_FILTER = r"^\s*" + MUTATION_LINE + r"(?:\s*\n\s*" + MUTATION_LINE + r")*\s*$"

_SUFFIX_ALT = "|".join(re.escape(suffix) for suffix in QUERY_SUFFIXES_SORTED)
#: ``/查队列 <名>`` 或 ``<名><后缀>``
QUERY_FILTER = (
    r"^(?:" + _PREFIX + r"(?:查队列|队列|查队)\s+\S+"
    r"|" + _PREFIX + r"[^\s]{1,64}(?:" + _SUFFIX_ALT + r"))$"
)


def as_filter(pattern: str) -> str:
    """把「整串匹配」模式包装成 ``filter.regex`` 用的过滤器（正则 search 语义）。"""
    return "^" + pattern + "$"


def now_hm() -> str:
    """当前 ``HH:mm``。"""
    return datetime.now().strftime(TIME_FMT)


def today() -> str:
    """当前 ``YYYY-MM-DD``。"""
    return datetime.now().strftime(DATE_FMT)


def normalize(text: str) -> str:
    """全角数字/斜杠/冒号/空格归一化并 strip。"""
    return (text or "").translate(_TRANSLATE).strip()


def normalize_clear_time(value: str) -> Optional[str]:
    """校验并归一化 ``HH:mm``，非法时返回 ``None``。"""
    if not value:
        return None
    value = normalize(str(value))
    if not re.fullmatch(r"\d{1,2}:\d{2}", value):
        return None
    hh, mm = value.split(":")
    if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
        return None
    return f"{int(hh):02d}:{int(mm):02d}"


# ---------------------------------------------------------------------------
#  解析
# ---------------------------------------------------------------------------


@dataclass
class Mutation:
    """一次人数变更请求。"""

    key: str
    op: str
    num: int
    pure: bool
    explicit_op: bool


def parse_query(text: str) -> Optional[str]:
    """解析 ``/查队列 <名>`` 或 ``<名><后缀>``，返回队列键；不匹配返回 None。"""
    s = normalize(text).lstrip("/").strip()
    if not s or "\n" in s:
        return None
    m = _QUERY_COMMAND_RE.fullmatch(s)
    if m:
        return m.group("key").strip() or None
    low = s.lower()
    for suffix in QUERY_SUFFIXES_SORTED:
        if len(s) > len(suffix) and low.endswith(suffix.lower()):
            key = s[: len(s) - len(suffix)].strip()
            if key and not re.search(r"\s", key):
                return key
    return None


def parse_mutation(text: str) -> Optional[Mutation]:
    """解析 ``<名><运算符><人数>`` / ``<名><人数>``，不匹配返回 None。"""
    s = normalize(text).lstrip("/").strip()
    if not s:
        return None
    m = _MUTATION_RE.fullmatch(s)
    if not m:
        return None
    key = (m.group("key") or "").strip()
    if not key or key.isdigit():
        return None
    op = m.group("op")
    num_text = m.group("num1") if op else m.group("num2")
    if num_text is None:
        return None
    return Mutation(
        key=key,
        op=op or "=",
        num=int(num_text),
        pure=bool(m.group("pure")),
        explicit_op=bool(op),
    )


def parse_card(text: str) -> Optional[tuple]:
    """解析 ``报名/擦卡/踢卡 [队列] <序号>``，返回 (action, key, pos)。"""
    m = _CARD_RE.fullmatch(normalize(text))
    if not m:
        return None
    key = (m.group("key") or "").strip() or None
    return m.group("action"), key, int(m.group("pos"))


def parse_leave(text: str) -> Optional[tuple]:
    """解析 ``退队/退勤/退卡 [队列]``。"""
    m = _LEAVE_RE.fullmatch(normalize(text))
    if not m:
        return None
    key = (m.group("key") or "").strip() or None
    return m.group("action"), key


# ---------------------------------------------------------------------------
#  数据模型
# ---------------------------------------------------------------------------


@dataclass
class QueueMember:
    user_id: str
    display_name: str
    joined_at: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "joined_at": self.joined_at,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "QueueMember":
        return QueueMember(
            user_id=str(data.get("user_id", "")),
            display_name=str(data.get("display_name", "")),
            joined_at=str(data.get("joined_at", "")),
        )


@dataclass
class QueueState:
    name: str
    aliases: List[str] = field(default_factory=list)
    members: List[QueueMember] = field(default_factory=list)
    last_updated: str = ""
    last_updater: str = ""
    last_reset: str = ""
    last_reset_date: str = ""

    @property
    def road_count(self) -> int:
        return sum(1 for m in self.members if m.user_id == ROAD_USER_ID)

    def updater_name(self) -> str:
        if self.last_updater:
            return self.last_updater
        for member in reversed(self.members):
            if member.user_id != ROAD_USER_ID:
                return member.display_name
        if self.members:
            return self.members[-1].display_name
        return ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "aliases": list(self.aliases),
            "members": [m.to_dict() for m in self.members],
            "last_updated": self.last_updated,
            "last_updater": self.last_updater,
            "last_reset": self.last_reset,
            "last_reset_date": self.last_reset_date,
        }

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> "QueueState":
        return QueueState(
            name=str(data.get("name", "")),
            aliases=[str(a) for a in data.get("aliases") or []],
            members=[
                QueueMember.from_dict(m) for m in (data.get("members") or [])
            ],
            last_updated=str(data.get("last_updated", "")),
            last_updater=str(data.get("last_updater", "")),
            last_reset=str(data.get("last_reset", "")),
            last_reset_date=str(data.get("last_reset_date", "")),
        )


@dataclass
class ScopeState:
    """一个 scope（通常是一个群）下的全部队列。"""

    scope: str
    clear_time: str = DEFAULT_CLEAR_TIME
    queues: Dict[str, QueueState] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "clear_time": self.clear_time,
            "queues": {name: q.to_dict() for name, q in self.queues.items()},
        }

    @staticmethod
    def from_dict(scope: str, data: Dict[str, Any], fallback_clear_time: str) -> "ScopeState":
        state = ScopeState(
            scope=scope,
            clear_time=normalize_clear_time(data.get("clear_time")) or fallback_clear_time,
        )
        for name, payload in (data.get("queues") or {}).items():
            try:
                state.queues[str(name)] = QueueState.from_dict(payload)
            except Exception:  # 容错：单条坏数据不影响整体
                continue
        return state


# ---------------------------------------------------------------------------
#  队列存储
# ---------------------------------------------------------------------------


class QueueStore:
    """多 scope 队列存储。所有方法均为同步纯逻辑，持久化由调用方负责。"""

    def __init__(self, clear_time: str = DEFAULT_CLEAR_TIME, default_queue: str = "") -> None:
        self.default_clear_time = normalize_clear_time(clear_time) or DEFAULT_CLEAR_TIME
        self.default_queue = (default_queue or "").strip()
        self.scopes: Dict[str, ScopeState] = {}

    # ---- 序列化 ----------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": 2,
            "scopes": {sid: st.to_dict() for sid, st in self.scopes.items()},
        }

    def load_dict(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        scopes = data.get("scopes")
        if not isinstance(scopes, dict):
            return
        for sid, payload in scopes.items():
            if isinstance(payload, dict):
                self.scopes[str(sid)] = ScopeState.from_dict(
                    str(sid), payload, self.default_clear_time
                )

    # ---- scope / 定时清空 ------------------------------------------------

    def scope(self, scope_id: str) -> ScopeState:
        state = self.scopes.get(scope_id)
        if state is None:
            state = ScopeState(scope=scope_id, clear_time=self.default_clear_time)
            self.scopes[scope_id] = state
        self.maybe_reset(state)
        return state

    def maybe_reset(self, state: ScopeState, moment: Optional[datetime] = None) -> bool:
        """到达清空时间且今天还没清过时清空该 scope 的全部队列。

        与 Koishi 版一致：每条操作路径都会调用（惰性清空），
        因此不依赖定时器也能保证"过了清空时间后第一条指令"落在干净队列上。
        """
        moment = moment or datetime.now()
        hm = moment.strftime(TIME_FMT)
        day = moment.strftime(DATE_FMT)
        if hm < state.clear_time:
            return False
        changed = False
        for q in state.queues.values():
            if q.last_reset_date != day:
                q.members.clear()
                q.last_reset = state.clear_time
                q.last_reset_date = day
                q.last_updated = state.clear_time
                q.last_updater = ""
                changed = True
        return changed

    def resolve(self, state: ScopeState, key: str) -> Optional[QueueState]:
        key = (key or "").strip()
        if not key:
            return None
        queue = state.queues.get(key)
        if queue is not None:
            return queue
        for queue in state.queues.values():
            if key in queue.aliases:
                return queue
        return None

    def get_or_create(self, state: ScopeState, name: str) -> QueueState:
        queue = self.resolve(state, name)
        if queue is not None:
            return queue
        queue = QueueState(
            name=name,
            last_updated=now_hm(),
            last_reset=state.clear_time,
            last_reset_date=today(),
        )
        state.queues[name] = queue
        return queue

    # ---- 队列 CRUD -------------------------------------------------------

    def create_queue(self, scope_id: str, name: str) -> str:
        state = self.scope(scope_id)
        name = (name or "").strip()
        if not name:
            return "队列名不能为空"
        if self.resolve(state, name) is not None:
            return f"{name} 已存在"
        self.get_or_create(state, name)
        return f"创建队列成功 {name}"

    def add_alias(self, scope_id: str, name: str, alias: str) -> str:
        state = self.scope(scope_id)
        queue = self.resolve(state, name)
        if queue is None:
            return f"{name} 不存在"
        alias = (alias or "").strip()
        if not alias:
            return "别名不能为空"
        if self.resolve(state, alias) is not None:
            return f"{alias} 已被占用"
        queue.aliases.append(alias)
        return f"给队列 {queue.name} 添加别名 {alias} 成功"

    def delete_queue(self, scope_id: str, key: str) -> str:
        state = self.scope(scope_id)
        queue = self.resolve(state, key)
        if queue is None:
            return f"{key} 不存在"
        state.queues.pop(queue.name, None)
        return f"删除队列成功 {queue.name}"

    def set_clear_time(self, scope_id: str, value: str) -> str:
        state = self.scope(scope_id)
        normalized = normalize_clear_time(value)
        if normalized is None:
            return "时间格式不对 只能是 HH:mm"
        state.clear_time = normalized
        return f"清空时间已修改为 {normalized}"

    def list_queues(self, scope_id: str) -> str:
        state = self.scope(scope_id)
        if not state.queues:
            return "当前还没有任何队列，使用 /创建队列 <队列名> 创建"
        lines = [f"共 {len(state.queues)} 个队列（清空时间 {state.clear_time}）："]
        for name in sorted(state.queues):
            queue = state.queues[name]
            alias = f"（别名：{'、'.join(queue.aliases)}）" if queue.aliases else ""
            lines.append(f"- {name}{alias}：{len(queue.members)} 人")
        return "\n".join(lines)

    # ---- 查询 ------------------------------------------------------------

    def format_queue(self, queue: QueueState, display_name: Optional[str] = None) -> str:
        name = display_name or queue.name
        total = len(queue.members)
        if total == 0:
            if queue.last_reset:
                return f"{name} 队列今日尚未有人上传，上次清空时间（{queue.last_reset}）"
            return f"{name} 现在有 0 人（0 名路人）"
        lines = [
            f"{name} 现在有 {total} 人（{queue.road_count} 名路人），"
            f"由 {queue.updater_name() or '未知'} 最后更新于（{queue.last_updated}）"
        ]
        for index, member in enumerate(queue.members, 1):
            lines.append(f"{index}. {member.display_name}（{member.joined_at}）")
        return "\n".join(lines)

    def query(self, scope_id: str, key: str) -> str:
        state = self.scope(scope_id)
        queue = self.resolve(state, key)
        if queue is None:
            return f"{key} 不存在"
        return self.format_queue(queue)

    # ---- 人数变更 --------------------------------------------------------

    def modify(
        self,
        scope_id: str,
        key: str,
        op: str,
        num: int,
        user_id: str,
        display_name: str,
        pure: bool,
    ) -> str:
        state = self.scope(scope_id)
        queue = self.resolve(state, key)
        if queue is None:
            return f"{key} 不存在"
        if op in PLUS_OPS:
            if num <= 0:
                return "人数变化不能为 0"
            self._add(queue, num, user_id, display_name, pure)
        elif op in MINUS_OPS:
            if num <= 0:
                return "人数变化不能为 0"
            self._sub(queue, num, user_id, pure)
        else:
            self._set(queue, num, user_id, display_name, pure)
        self._touch(queue, display_name)
        return self.format_queue(queue)

    def _add(
        self, queue: QueueState, num: int, user_id: str, display_name: str, pure: bool
    ) -> None:
        """加人。

        ``-p`` 或本人已在队中时，全部按路人人头补齐（避免同一个人重复占位，
        对齐 Koishi 版 modifyQueue 的 alreadyIn 判重）；否则留一个位置给自己。
        """
        stamp = now_hm()
        already_in = any(m.user_id == user_id for m in queue.members)
        if pure or already_in:
            for _ in range(num):
                queue.members.append(QueueMember(ROAD_USER_ID, ROAD_NAME, stamp))
            return
        for _ in range(max(0, num - 1)):
            queue.members.append(QueueMember(ROAD_USER_ID, ROAD_NAME, stamp))
        queue.members.append(QueueMember(user_id, display_name, stamp))

    def _sub(self, queue: QueueState, num: int, user_id: str, pure: bool) -> None:
        """减人：先自己，再路人，最后其余报名者（FIFO）。"""
        remaining = num
        if not pure:
            for index, member in enumerate(queue.members):
                if member.user_id == user_id:
                    del queue.members[index]
                    remaining -= 1
                    break
            if remaining <= 0:
                return

        kept: List[QueueMember] = []
        for member in queue.members:
            if remaining > 0 and member.user_id == ROAD_USER_ID:
                remaining -= 1
                continue
            kept.append(member)
        queue.members = kept[remaining:] if remaining > 0 else kept

    def _set(
        self, queue: QueueState, target: int, user_id: str, display_name: str, pure: bool
    ) -> None:
        """``=N``：把队列人数最终设为 N（非 ``-p`` 时本人算其中一个，且排在队尾）。"""
        stamp = now_hm()
        target = max(0, target)
        if pure:
            inner = target
        else:
            queue.members = [m for m in queue.members if m.user_id != user_id]
            inner = target - 1 if target > 0 else 0
        if inner > len(queue.members):
            for _ in range(inner - len(queue.members)):
                queue.members.append(QueueMember(ROAD_USER_ID, ROAD_NAME, stamp))
        else:
            queue.members = queue.members[:inner]
        if not pure and target > 0:
            queue.members.append(QueueMember(user_id, display_name, stamp))

    @staticmethod
    def _touch(queue: QueueState, display_name: str) -> None:
        queue.last_updated = now_hm()
        queue.last_updater = display_name or ""

    # ---- 报名 / 擦卡 / 踢卡 / 退队 ---------------------------------------

    def resolve_target(self, state: ScopeState, key: Optional[str]) -> tuple:
        """定位目标队列：显式给出 > 配置默认 > scope 内唯一队列。"""
        if key:
            queue = self.resolve(state, key)
            return queue, (None if queue is not None else f"{key} 不存在")
        if self.default_queue:
            queue = self.resolve(state, self.default_queue)
            if queue is not None:
                return queue, None
        if len(state.queues) == 1:
            return next(iter(state.queues.values())), None
        if not state.queues:
            return None, "当前还没有任何队列，请先使用 /创建队列 <队列名> 创建"
        return None, "本群有多个队列，请指定队列名：" + "、".join(sorted(state.queues))

    def sign(self, scope_id: str, key: Optional[str], pos: int, user_id: str, display_name: str) -> str:
        state = self.scope(scope_id)
        queue, error = self.resolve_target(state, key)
        if queue is None:
            return error or "队列不存在"
        if pos < 1 or pos > len(queue.members):
            return f"位置不对，当前队列共 {len(queue.members)} 人。"
        queue.members[pos - 1] = QueueMember(user_id, display_name, now_hm())
        self._touch(queue, display_name)
        return f"报名成功！\n{self.format_queue(queue)}"

    def clear_card(self, scope_id: str, key: Optional[str], pos: int, operator: str = "") -> str:
        state = self.scope(scope_id)
        queue, error = self.resolve_target(state, key)
        if queue is None:
            return error or "队列不存在"
        if pos < 1 or pos > len(queue.members):
            return f"位置不对，当前队列共 {len(queue.members)} 人。"
        queue.members[pos - 1] = QueueMember(ROAD_USER_ID, ROAD_NAME, now_hm())
        self._touch(queue, operator)
        return f"擦卡成功！\n{self.format_queue(queue)}"

    def kick_card(self, scope_id: str, key: Optional[str], pos: int, operator: str = "") -> str:
        state = self.scope(scope_id)
        queue, error = self.resolve_target(state, key)
        if queue is None:
            return error or "队列不存在"
        if pos < 1 or pos > len(queue.members):
            return f"位置不对，当前队列共 {len(queue.members)} 人。"
        del queue.members[pos - 1]
        self._touch(queue, operator)
        return f"踢卡成功！\n{self.format_queue(queue)}"

    def leave(self, scope_id: str, user_id: str, key: Optional[str] = None, operator: str = "") -> str:
        state = self.scope(scope_id)
        if key:
            queue = self.resolve(state, key)
            if queue is None:
                return f"{key} 不存在"
            targets = [queue]
        else:
            targets = list(state.queues.values())
        changed = 0
        for queue in targets:
            before = len(queue.members)
            queue.members = [m for m in queue.members if m.user_id != user_id]
            if len(queue.members) != before:
                changed += 1
                self._touch(queue, operator)
        return "已成功退出排队队列。" if changed else "你当前不在任何排队队列中。"
