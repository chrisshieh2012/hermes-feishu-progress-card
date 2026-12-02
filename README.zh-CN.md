# Hermes 飞书进度卡

[English](README.md)

每轮任务只发一张飞书（Lark）进度卡，并且原地更新，而不是每次工具调用都推一张卡。

默认情况下，Hermes 的飞书通道每次工具调用都会推一张状态卡（`Reading skill …`、`terminal`、`memos_search`……），任务稍微复杂一点，私聊就被刷屏了。这个补丁让网关在每轮开始时发一张交互卡，并在本轮结束前原地更新：

- **首卡只显示 `收到，正在处理。`**——还没有轮次计数和用时。
- **步骤列表**：已用过的工具（● 已完成、◐ 进行中、○ 待处理），最多显示 8 步；更早的已完成步骤会折叠成一行 `已完成 N 步`。
- **进度条**（`linearProgress`）加状态行，例如 `正在执行命令 · 第 4 轮 · 用时 0 分 19 秒`。
- **终态原地呈现**：同一张卡在成功时变绿（`已完成 · 共 N 轮 · 用时 …` 加结论行），失败时变红；卡片下方的文字回复照常发送。
- **失败保留到达值**：第 4 轮失败就停在 8，不会拉满到 100。
- **补丁节流**：每 800ms 最多 patch 一次，突发合并；静默 12 秒后心跳刷新用时；最多重试 2 次（1 秒、3 秒后）后停止更新。
- **范围**：仅飞书私聊（不含群聊），受现有的 `display.platforms.feishu.busy_ack_detail` 开关控制。工具进度刷屏保持关闭（`display.platforms.feishu.tool_progress off`）；子代理走同一套 turn hook，同样受约束。

## 交互演示

[docs/demo.html](docs/demo.html) 是个单文件页面，渲染的是同一张卡，可以点着走完一轮模拟：开始、一步步推工具、成功变绿或失败变红。按钮是在本地跑 JS 模拟飞书卡片的回调，不需要飞书应用和网关。在浏览器里打开这个文件就能玩；也可以在仓库 Settings → Pages 里选 Deploy from branch → `main` → `/docs`，拿到在线地址。

## 安装

前置条件：Hermes 的 git checkout。已在 v0.23.4 上测试（提交 `8fc0374447313e276f6b9a2764bfc750190c966a`）；补丁基线为 `e97efa9c350f1b5a47b8825696af5a7fad6f8778`。

```bash
cd /path/to/hermes-agent
git status --short          # 应该是干净的工作区
git apply --check feishu-progress-wiring.patch
git apply feishu-progress-wiring.patch
bash scripts/run_tests.sh -j 1 \
  tests/gateway/test_feishu_progress_wiring.py \
  tests/plugins/platforms/feishu/test_progress_card.py
hermes gateway restart
```

然后在飞书私聊里发一个多步骤任务，看同一张卡更新。

补丁涉及的文件（8 个）：

| 文件 | 改动 |
|---|---|
| `plugins/platforms/feishu/feishu_progress.py` | 新增：卡片模块（创建 / patch / 结束、工作线程、重试、凭证脱敏） |
| `gateway/run_turn.py` | 飞书私聊每轮开始时建卡，结束时收尾 |
| `gateway/run_turn_progress.py` | 每个 `tool.started` 事件记到卡上（轮次取自 `api_call_count`） |
| `gateway/run_busy.py` | 卡片生效期间，busy ack 里不再重复进度详情 |
| `gateway/turn_context.py` | turn context 新增 `feishu_progress_card` 字段 |
| `plugins/platforms/feishu/adapter.py` | 用现有的已认证客户端发首卡；新增 `_update_interactive_card`（`message.patch`） |
| `tests/gateway/test_feishu_progress_wiring.py` | 新增：接线测试 |
| `tests/plugins/platforms/feishu/test_progress_card.py` | 新增：模块测试 |

本仓库根目录的 `feishu_progress.py` 就是补丁创建的那个文件，放在这里是方便阅读；安装请走补丁，不要直接复制文件。

> **升级 Hermes：** `hermes update` 会覆盖 checkout，补丁会被清空。把补丁文件放在 checkout 外面，升级后重新打上（先 `git apply --check`）。如果新版本的飞书插件路径或 turn hook 变了，移植补丁并重跑测试。

## 中文工具标签

步骤标签来自 `feishu_progress.py` 里的 `TOOL_LABELS_ZH` 表。这是本地偏好，不是上游行为——上游默认应该是英文工具名。

| 工具 | 标签 |
|---|---|
| `terminal` | 正在执行命令 |
| `skill_view`、`Reading skill…` | 正在读取技能 |
| `memos_search` | 正在查记忆 |
| `memos_get` | 正在读取记忆条目 |
| `read_file` | 正在读取文件 |
| `write_file` | 正在写文件 |
| `edit_file` | 正在编辑文件 |
| `search`、`web_search` | 正在搜索 |
| `browser`、`browser_*` | 正在浏览网页 |
| `delegate`、`子任务` | 正在派发子任务 |
| `tool_describe` | 正在查看工具说明 |
| `session_search` | 正在查会话 |

没有对应条目的工具会回退显示英文原名——那就是往表里加一行的信号。（`Reading skill <name>` 和 `browser_*` 按前缀匹配，其余精确匹配。）

## 已知限制

- **卡片标题截断到 30 字符**，可能切在半个词中间（例如 `terminal` → `term`）。标题取用户消息的第一行。
- **关键词摘要截断到 20 字符**，同样可能切在半个词中间（例如 `scan` → `sca`）。
- **`_CHART_VALUE_SCALE` 是 1.0（0–100 口径），尚未在真实飞书客户端上验证过。** VChart 文档写的是 [0, 1] 范围；飞书封装的实际渲染还需 A/B 测试（同一张卡分别发 0.46 和 46，手机客户端上看）。如果 0.46 渲染成约 46%，把常量改成 0.01。
- 仅飞书私聊；群聊不覆盖。
- 两个接线测试文件需要在 Hermes checkout 里跑；模块测试（`tests/plugins/platforms/feishu/test_progress_card.py`）装了 `lark-oapi` 就能单独跑。

## 实现说明

接线说明原文见 [`docs/wiring-notes.md`](docs/wiring-notes.md)（基线、离线测试命令、实测验收清单）。

## 许可证

MIT——见 [LICENSE](LICENSE)。
