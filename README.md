# Hermes Feishu Progress Card

[中文](README.zh-CN.md)

One updating Feishu (Lark) progress card per turn, instead of one card per tool call.

Out of the box, Hermes's Feishu channel pushes a status card for every tool call
(`Reading skill …`, `terminal`, `memos_search`, …), which floods a DM during any
non-trivial task. This patch makes the gateway send a single interactive card when
a turn starts and update it in place until the turn ends:

- **First card shows only `收到，正在处理。`** — no round counter, no elapsed time yet.
- **Step list** of the tools used so far (● done, ◐ current, ○ pending), capped at
  8 visible steps; older finished steps collapse into a `已完成 N 步` line.
- **Progress bar** (`linearProgress`) plus a status line such as
  `正在执行命令 · 第 4 轮 · 用时 0 分 19 秒`.
- **Final state in place:** the same card turns green on success
  (`已完成 · 共 N 轮 · 用时 …` plus a conclusion line) or red on failure, and the
  normal text reply is still delivered underneath.
- **Failure keeps the reached value:** a turn that fails on round 4 stops at 8,
  it is not pulled up to 100.
- **Patch throttle:** at most one patch every 800 ms, bursts merged; a 12-second
  heartbeat refreshes the elapsed time when nothing happens; at most 2 retries
  (after 1 s and 3 s) before updates stop.
- **Scope:** Feishu direct messages only (not group chats), gated by the existing
  `display.platforms.feishu.busy_ack_detail` switch. Tool-progress spam stays off
  (`display.platforms.feishu.tool_progress off`); subagents are covered by the same
  turn hooks.

## Interactive demo

[docs/demo.html](docs/demo.html) is a standalone page that renders the same card
and lets you click through a simulated turn: start, step through the tools, finish
green or red. The buttons run local JavaScript that simulates the Feishu card
callbacks — no Feishu app or gateway needed. Open the file in a browser, or enable
GitHub Pages (Settings → Pages → Deploy from branch → `main` → `/docs`) for a
live link.

## Install

Prerequisites: a Hermes git checkout. Tested on v0.23.4
(commit `8fc0374447313e276f6b9a2764bfc750190c966a`); the patch base is
`e97efa9c350f1b5a47b8825696af5a7fad6f8778`.

```bash
cd /path/to/hermes-agent
git status --short          # expect a clean tree
git apply --check feishu-progress-wiring.patch
git apply feishu-progress-wiring.patch
bash scripts/run_tests.sh -j 1 \
  tests/gateway/test_feishu_progress_wiring.py \
  tests/plugins/platforms/feishu/test_progress_card.py
hermes gateway restart
```

Then send any multi-step task in a Feishu DM and watch the single card update.

What the patch touches (8 files):

| File | Change |
|---|---|
| `plugins/platforms/feishu/feishu_progress.py` | New: the card module (create / patch / finish, worker thread, retries, credential redaction) |
| `gateway/run_turn.py` | Starts the card at the beginning of a Feishu DM turn, finishes it at turn end |
| `gateway/run_turn_progress.py` | Records each `tool.started` event (round from `api_call_count`) on the card |
| `gateway/run_busy.py` | Omits the duplicate progress detail from the busy ack while a card is live |
| `gateway/turn_context.py` | New `feishu_progress_card` field on the turn context |
| `plugins/platforms/feishu/adapter.py` | Sends the first card via the existing authenticated client; adds `_update_interactive_card` (`message.patch`) |
| `tests/gateway/test_feishu_progress_wiring.py` | New: wiring tests |
| `tests/plugins/platforms/feishu/test_progress_card.py` | New: module tests |

`feishu_progress.py` in this repo's root is the same file the patch creates,
included for reading. Install via the patch, not by copying the file.

> **Upgrading Hermes:** `hermes update` overwrites the checkout and will wipe
> this patch. Keep the patch file outside the checkout and re-apply it
> (`git apply --check` first) after updating. If the Feishu plugin path or the
> turn hooks have moved in the new version, port the patch and re-run the tests.

## Chinese tool labels

Step labels come from the `TOOL_LABELS_ZH` table in `feishu_progress.py`.
This is a local preference, not upstream behavior — the upstream default would
be the English tool names.

| Tool | Label |
|---|---|
| `terminal` | 正在执行命令 |
| `skill_view`, `Reading skill…` | 正在读取技能 |
| `memos_search` | 正在查记忆 |
| `memos_get` | 正在读取记忆条目 |
| `read_file` | 正在读取文件 |
| `write_file` | 正在写文件 |
| `edit_file` | 正在编辑文件 |
| `search`, `web_search` | 正在搜索 |
| `browser`, `browser_*` | 正在浏览网页 |
| `delegate`, `子任务` | 正在派发子任务 |
| `tool_describe` | 正在查看工具说明 |
| `session_search` | 正在查会话 |

A tool with no entry falls back to its English name — that is the signal to add
one line to the table. (`Reading skill <name>` and `browser_*` match by prefix;
everything else matches exactly.)

## Known limitations

- **Card title truncated to 30 characters**, and the cut can land mid-word
  (e.g. `terminal` → `term`). The title is the first line of the user's message.
- **Keyword summary truncated to 20 characters**, same mid-word issue
  (e.g. `scan` → `sca`).
- **`_CHART_VALUE_SCALE` is 1.0 (0–100 scale) and not yet verified against a real
  Feishu client.** VChart documents a [0, 1] range; the Feishu wrapper's actual
  rendering still needs an A/B test (same card with values 0.46 and 46, checked
  on a phone client). If 0.46 renders as ~46%, change the constant to 0.01.
- Feishu DM only; group chats are not covered.
- The two wiring test files need the Hermes checkout to run; the module tests
  (`tests/plugins/platforms/feishu/test_progress_card.py`) run standalone with
  `lark-oapi` installed.

## Implementation notes

See [`docs/wiring-notes.md`](docs/wiring-notes.md) for the original wiring notes
(baseline, offline test command, live acceptance checklist).

## License

MIT — see [LICENSE](LICENSE).
