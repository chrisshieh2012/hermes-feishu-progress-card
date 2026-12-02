飞书进度卡接线补丁

基线为 Hermes e97efa9c350f1b5a47b8825696af5a7fad6f8778。该提交的
gateway/run_busy.py 和 plugins/platforms/feishu/adapter.py 与附带的副本逐字节一致。

在目标 checkout 根目录先核对工作区，再检查补丁。PATCH 指向转交到 mini 的补丁绝对路径。

  git status --short
  git apply --check "$PATCH"
  git apply "$PATCH"

将补丁保存在 checkout 外。后续升级 Hermes 时，在新版 checkout 上重新执行
git apply --check。若飞书插件路径或回合挂点已经迁移，按新版实装移植并重跑测试。

接线在正常飞书私聊回合开始时发一张卡，使用现有 busy_ack_detail 开关。工具事件复用
回合现有回调，轮次取 api_call_count。run_busy.py 的 busy ack 只在运行中收到跟进消息
时触发，有卡时省略重复的进度详情，排队、转向等操作反馈继续发送。首次发卡走
_send_interactive_card，刷新走现有认证客户端的 message.patch，保留终态卡。进度卡
发卡及终态送达在后台处理。飞书 Edit Message 用于文本与富文本。

离线测试命令（使用 Hermes 测试环境及已安装的 lark-oapi）

  bash scripts/run_tests.sh -j 1 \
    tests/gateway/test_feishu_progress_wiring.py \
    tests/plugins/platforms/feishu/test_progress_card.py \
    tests/gateway/test_feishu.py tests/gateway/test_busy_session_ack.py \
    tests/gateway/test_prompt_delivery_after_adapter_replacement.py \
    tests/gateway/test_subagent_failure_notice.py

本地用 Python 3.12.13 和 lark-oapi 1.6.5 运行上述 6 个测试文件。125 项通过，0 项失败。
补丁已在基线的干净 Git 索引通过 git apply --check 等效检查。

mini 验收

1. 先用测试应用发 value 0.46 和 46 的同版卡片。手机飞书截图并记录客户端版本。
   若 0.46 对应约 46% 的条长，把 _CHART_VALUE_SCALE 改为 0.01。若 46 对应，保留 1.0。
   模块暂取 1.0，待实测后更新常量注释。
2. 私聊发一个清理测试目录的长任务。首卡状态行应为「收到，正在处理。」；首轮之后
   观察轮次、工具步骤和用时，静默 12 秒后用时应刷新。同一个消息 ID 最后变绿并带摘要，
   完整文字结论照常送达。
3. 用不存在的测试路径触发一个报告失败的回合。同一张卡应变红，显示轮次及原因，
   例如第 4 轮失败时保留内部进度值 8。颜色使用 Hermes 回合的实际结果判定。
4. 回归 Photon 和飞书文字消息。补丁未改网关配置、未应用到 mini、未重启网关、未改飞书应用。

飞书消息接口说明
https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/guide/faq
