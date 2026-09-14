# astrbot-plugin-queue（排队管理插件）

AstrBot 的本地排队队列插件。队列本体移植自
`koishi-plugin-nearcade` 的本地队列补丁（`arcadeQueues` 模型 + `getOrCreateQueue` /
`formatQueueMessage` / `modifyQueue`）：

- 版本：0.2.0
- 依赖：无（仅用 AstrBot 自带 KV 存储，要求 AstrBot >= 4.9.2）
- 仓库：https://github.com/pashippercode/astrbot-plugin-queue

## 安装

1. 把本插件目录放进 AstrBot 的 `data/plugins/` 下，**目录名必须是 `astrbot_plugin_queue`**
   （AstrBot 用目录名拼模块路径 `data.plugins.<目录>.main`，横杠之类的字符会导致 import 失败；
   用面板的"从 GitHub 安装"时会自动把 `astrbot-plugin-queue` 归一化成 `astrbot_plugin_queue`）。
2. 在面板里启用插件、按需改配置，然后重载插件即可，无需重启 AstrBot。
3. 本插件无第三方依赖（`requirements.txt` 为空占位）。

## 指令

`/` 可省略；全角 `／`、全角数字、全角运算符（`＋ － ＝`）与 `🟰` 都支持。

| 功能 | 指令 |
|---|---|
| 建队列 | `/创建队列 <队列名>` |
| 加别名 | `/添加别名 <队列名> <别名>` |
| 删队列 | `/删除队列 <队列名>` |
| 改清空时间 | `/修改清空队列时间 <HH:mm>` |
| 队列一览 | `/队列列表` |
| 查队列 | `/查队列 <队列名>`、`/队列 <队列名>`、`<别名>j` |
| 查队列（长后缀） | `<别名>jk` / `jr` / `jgr` / `dsr` / `yjk` / `几人` / `几个人` / `多少人` / `有几卡` … |
| 人数上报 | `<别名>+N`、`<别名>-N`、`<别名>=N`、`<别名>N`（等价 `=N`） |
| 纯人数调整 | 上面三行末尾加 `-p`（加人只占路人位、减人不动自己） |
| 报名 | `/报名 [队列名] <序号>` |
| 擦卡 | `/擦卡 [队列名] <序号>` |
| 踢卡 | `/踢卡 [队列名] <序号>` |
| 退队 | `退队` / `退勤` / `退卡 [队列名]` |
| 帮助 | `/队列帮助` |

多行消息会逐行处理（例如一次贴 4 行 `光窝+1`、`莉窝+2`），上限由 `max_lines_per_message` 控制。

## 语义

- **队列展示**（与 Koishi 侧一致）：

  ```
  莉窝 现在有 3 人（1 名路人），由 某人 最后更新于（21:07）
  1. 甲（21:00）
  2. 路人（21:05）
  3. 某人（21:07）
  ```

  空队列：`莉窝 队列今日尚未有人上传，上次清空时间（02:00）`

- **`+N`**：自己不在队里时，占 `N-1` 个路人位、自己排在队尾；已在队里时只加 `N` 个路人（不重复占位）。
- **`-N`**：先退自己，再依次减路人、其余报名者（先来先走）。
- **`=N` / `N`**：直接把人数设成 N；非 `-p` 时自己会被重新放到队尾。
- **`-p`**：纯人数调整，完全不碰自己。
- **`/报名` / `/擦卡` / `/踢卡`**：按序号操作；`/报名` 会把自己的位置替换成本人，`/擦卡` 把该位置换回路人，`/踢卡` 直接删除该位置。
- **定时清空**：到达清空时间（默认 `02:00`）后，**下一条指令**会触发惰性清空（不需要常驻定时器），因此不会出现"过了清空时间还加到昨天队列上"的情况。

## 配置（`_conf_schema.json`）

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `clear_time` | string | `02:00` | 每日清空时间 |
| `group_scoped` | bool | `true` | 队列按群隔离；关闭则所有群共用（0.1.0 的旧行为） |
| `default_queue` | string | 空 | 省略队列名时使用的默认队列 |
| `max_lines_per_message` | int | `8` | 单条消息最多处理多少行 |

> 持久化：队列数据存在 AstrBot 插件 KV（`self.put_kv_data("state", ...)`）里，
> 重载/重启不丢；清空时间按群独立，用 `/修改清空队列时间` 改过之后以改过的值为准。


## 开发

```bash
python tests/test_queue_store.py    # 纯逻辑自测，不需要 AstrBot
```

`queue_store.py` 不依赖 AstrBot，可直接单元测试；`main.py` 只做指令注册、scope 判定与 KV 读写。

## 致谢与许可

- 队列语义、文案与后缀表移植自 Koishi 的 [`koishi-plugin-nearcade`](https://github.com/Naptie/koishi-plugin-nearcade)
  （作者 Naptie，MPL-2.0）的本地队列补丁（`arcadeQueues` / `getOrCreateQueue` /
  `formatQueueMessage` / `modifyQueue`），本插件已剥离其中的 nearcade 联动部分。
- 本仓库沿用原有许可：**AGPL-3.0**（见 `LICENSE`）。
