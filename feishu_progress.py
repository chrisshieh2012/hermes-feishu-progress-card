"""Render one Feishu progress card per task via lark-oapi 1.6.5."""

import asyncio
import contextvars
import html
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from typing import Awaitable, Callable, Optional, Tuple

import lark_oapi as lark
from lark_oapi.api.im.v1 import (
    CreateMessageRequest,
    CreateMessageRequestBody,
    PatchMessageRequest,
    PatchMessageRequestBody,
)

TOOL_LABELS_ZH = {
    "terminal": "正在执行命令",
    "skill_view": "正在读取技能",
    "Reading skill": "正在读取技能",
    "memos_search": "正在查记忆",
    "memos_get": "正在读取记忆条目",
    "read_file": "正在读取文件",
    "write_file": "正在写文件",
    "edit_file": "正在编辑文件",
    "search": "正在搜索",
    "web_search": "正在搜索",
    "browser": "正在浏览网页",
    "delegate": "正在派发子任务",
    "子任务": "正在派发子任务",
    "tool_describe": "正在查看工具说明",
    "session_search": "正在查会话",
}

_MIN_INTERVAL = 0.8
_HEARTBEAT = 12.0
_RETRY_DELAYS = (1.0, 3.0)
_MAX_STEPS = 8
# Provisional: match the supplied Feishu prototype pending the Mac mini A/B test.
# VChart documents [0, 1]; its Feishu wrapper's mobile behavior still needs verification.
_CHART_VALUE_SCALE = 1.0
_ICONS = {"done": "●", "current": "◐", "pending": "○", "failed": "●"}
_LOG = logging.getLogger(__name__)
_SDK_LOG = logging.getLogger("Lark")
_SDK_CALL = threading.local()


@dataclass(frozen=True)
class _Step:
    text: str
    status: str


@dataclass(frozen=True)
class _Snapshot:
    title: str
    started_at: float
    iteration: int = 0
    current_tool: str = ""
    steps: Tuple[_Step, ...] = ()
    collapsed_done: int = 0
    state: str = "running"
    conclusion: str = ""


def _label(tool_name: str) -> str:
    if tool_name.startswith("browser_"):
        return TOOL_LABELS_ZH["browser"]
    if tool_name.startswith("Reading skill"):
        return TOOL_LABELS_ZH["Reading skill"]
    return TOOL_LABELS_ZH.get(tool_name, tool_name) or "收到，正在处理"


def _markdown(text: str) -> str:
    return re.sub(r"([\\`*_\[\]~])", r"\\\1", html.escape(text, quote=False))


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"


def _allow_sdk_log(_record):
    return not getattr(_SDK_CALL, "private", False)


# SDK 1.6.5 traces auth bodies and headers at DEBUG. Other SDK calls retain their logs.
_SDK_LOG.addFilter(_allow_sdk_log)


def _call_sdk(call, request):
    previous = getattr(_SDK_CALL, "private", False)
    _SDK_CALL.private = True
    try:
        return call(request)
    finally:
        _SDK_CALL.private = previous


def _build_card(snapshot: _Snapshot, now: float, show_chart: bool) -> str:
    elapsed = _duration(now - snapshot.started_at)
    active_value = min(90, snapshot.iteration * 2)
    if snapshot.state == "success":
        template, color, value = "green", "#00B578", 100
        status = f"已完成 · 共 {snapshot.iteration} 轮 · 用时 {elapsed}"
    elif snapshot.state == "failed":
        template, color, value = "red", "#D93025", active_value
        reason = re.split(r"[。！？\n]", snapshot.conclusion, maxsplit=1)[0][:120]
        status = f"执行失败 · 停在第 {snapshot.iteration} 轮：{reason or '未提供失败原因'}"
    else:
        template, color = "blue", "#3370FF"
        value = active_value
        status = "收到，正在处理。"
        if snapshot.iteration:
            status = f"{_label(snapshot.current_tool)} · 第 {snapshot.iteration} 轮 · 已用 {elapsed}"

    elements = []
    if show_chart:
        elements.append({
            "tag": "chart", "element_id": "progress_bar", "height": "24px", "preview": False,
            "chart_spec": {
                "type": "linearProgress", "direction": "horizontal",
                "xField": "value", "yField": "name",
                "data": {"values": [{"value": value * _CHART_VALUE_SCALE, "name": "活跃指示"}]},
                "progress": {"style": {"fill": color}}, "bandWidth": 8,
                "axes": [{"orient": "bottom", "visible": False},
                         {"orient": "left", "visible": False}],
                "label": {"visible": False}, "tooltip": {"visible": False},
            },
        })
    if snapshot.steps:
        lines = [f"已完成 {snapshot.collapsed_done} 步"] if snapshot.collapsed_done else []
        lines.extend(f"{_ICONS[step.status]} {_markdown(step.text)}" for step in snapshot.steps)
        elements.append({"tag": "markdown", "element_id": "steps", "content": "\n".join(lines)})
    elements.append({"tag": "markdown", "element_id": "status_line", "content": _markdown(status)})
    if snapshot.conclusion:
        elements.append({"tag": "markdown", "element_id": "conclusion",
                         "content": _markdown(snapshot.conclusion)})
    card = {
        "schema": "2.0",
        "config": {"update_multi": True, "enable_forward": False,
                   "summary": {"content": "正在执行任务" if snapshot.state == "running" else status}},
        "header": {"template": template, "title": {"tag": "plain_text", "content": snapshot.title}},
        "body": {"elements": elements},
    }
    return json.dumps(card, ensure_ascii=False)


class FeishuProgressCard:
    """Create one instance per task. Only the worker sends patches."""

    def __init__(self, app_id: Optional[str] = None, app_secret: Optional[str] = None,
                 *, show_chart: bool = True, patch_card: Optional[Callable[[str, str], bool]] = None):
        app_id = app_id or os.getenv("FEISHU_APP_ID")
        app_secret = app_secret or os.getenv("FEISHU_APP_SECRET")
        if not app_id or not app_secret:
            raise ValueError("Feishu app credentials are required")
        credentials = sorted({app_id, app_secret}, key=len, reverse=True)
        self._credential_pattern = re.compile("|".join(map(re.escape, credentials)))
        self._patch_card = patch_card
        if patch_card is None:
            builder = lark.Client.builder().app_id(app_id).app_secret(app_secret).timeout(3)
            sdk_level = _SDK_LOG.level
            try:
                builder.log_level(lark.LogLevel(sdk_level))
            except ValueError:
                pass
            try:
                self._client = builder.build()
            finally:
                if _SDK_LOG.level != sdk_level:
                    _SDK_LOG.setLevel(sdk_level)
        self._show_chart = show_chart
        self._condition = threading.Condition()
        self._message_id = None
        self._snapshot = None  # type: Optional[_Snapshot]
        self._worker = None  # type: Optional[threading.Thread]
        self._send_task = None
        self._send_attempted = False
        self._delivery_failed = False
        self._terminal_delivered = False
        self._last_change = 0.0

    @property
    def snapshot(self) -> Optional[_Snapshot]:
        """Read-only task state, independent of transport and credentials."""
        with self._condition:
            return self._snapshot

    def _clean(self, text: str) -> str:
        return self._credential_pattern.sub("[已隐藏]", text).strip()

    @property
    def has_message(self) -> bool:
        with self._condition:
            return self._message_id is not None

    def _begin(self, title: str) -> _Snapshot:
        self._send_attempted = True
        title = self._clean(title).partition("\n")[0].strip()[:30] or "任务进度"
        self._snapshot = _Snapshot(title=title, started_at=time.monotonic())
        self._last_change = self._snapshot.started_at
        return self._snapshot

    def _activate(self, initial: _Snapshot, message_id: str) -> None:
        self._message_id = message_id
        self._worker = threading.Thread(
            target=contextvars.copy_context().run, args=(self._run, initial, time.monotonic()),
            daemon=True, name="feishu-progress-card",
        )
        self._worker.start()

    def send_initial_via(self, title: str, send: Callable[[dict], Awaitable[Optional[str]]]) -> None:
        """Start a single adapter send while buffering any early tool or terminal events."""
        with self._condition:
            if self._send_attempted:
                return
            initial = self._begin(title)
        self._send_task = asyncio.create_task(self._send_via(initial, send))

    async def _send_via(self, initial, send) -> None:
        try:
            message_id = await send(json.loads(_build_card(initial, initial.started_at, self._show_chart)))
        except Exception:
            message_id = None
        with self._condition:
            if message_id:
                self._activate(initial, message_id)
            else:
                self._delivery_failed = True
                _LOG.warning("Feishu progress card create failed")

    def send_initial(self, receive_id: str, title: str,
                     receive_id_type: str = "chat_id") -> Optional[str]:
        """Send the initial card once. Return its message ID or None on failure."""
        with self._condition:
            if self._send_attempted:
                return self._message_id
            initial = self._begin(title)
            req = CreateMessageRequest.builder().receive_id_type(receive_id_type).request_body(
                CreateMessageRequestBody.builder().receive_id(receive_id).msg_type("interactive")
                .content(_build_card(initial, initial.started_at, self._show_chart)).build()
            ).build()
            try:
                response = _call_sdk(self._client.im.v1.message.create, req)
                if response.success() and response.data.message_id:
                    self._activate(initial, response.data.message_id)
            except Exception:
                self._delivery_failed = True
                _LOG.warning("Feishu progress card create raised an exception")
                return None
            if self._message_id is None:
                self._delivery_failed = True
                _LOG.warning("Feishu progress card create failed")
                return None
            return self._message_id

    def update(self, iteration: int, tool_name: str, *, status: str = "current",
               file_path: str = "", command: str = "", keyword: str = "") -> None:
        """Record a tool step. Only the tool's matching summary field is read."""
        if status not in _ICONS or iteration < 0:
            raise ValueError("Invalid tool status or iteration")
        tool_name = " ".join(self._clean(tool_name).split())[:80]
        summary = ""
        if tool_name in ("read_file", "write_file", "edit_file"):
            summary = self._clean(file_path).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        elif tool_name == "terminal" and command.strip():
            executable = self._clean(command).split(maxsplit=1)[0].rsplit("/", 1)[-1]
            if re.fullmatch(r"[a-zA-Z0-9_.+\-]+", executable):
                summary = executable
        elif tool_name in ("search", "web_search", "memos_search"):
            summary = " ".join(self._clean(keyword).split())[:20]
        summary = " ".join(summary.split())[:60]
        text = f"{_label(tool_name)}：{summary}" if summary else _label(tool_name)

        with self._condition:
            old = self._snapshot
            if old is None or old.state != "running" or self._delivery_failed or iteration < old.iteration:
                return
            steps = old.steps
            collapsed_done = old.collapsed_done
            last = steps[-1] if steps else None
            same_tool = last is not None and (iteration, tool_name) == (old.iteration, old.current_tool)
            if same_tool and (last.status in ("current", "pending") or
                              (last.status == status and (last.text == text or not summary))):
                step = _Step(text if summary else last.text, status)
                steps = steps[:-1] + (step,)
            else:
                if last is not None and last.status == "current":
                    steps = steps[:-1] + (replace(last, status="done"),)
                steps += (_Step(text, status),)
                if len(steps) > _MAX_STEPS:
                    collapsed_done += steps[0].status == "done"
                    steps = steps[1:]
            new = replace(old, iteration=iteration, current_tool=tool_name,
                          steps=steps, collapsed_done=collapsed_done)
            if new != old:
                self._snapshot = new
                self._last_change = time.monotonic()
                self._condition.notify()

    def record_tool_start(self, iteration: int, tool_name: str, args: Optional[dict]) -> None:
        if not isinstance(args, dict):
            args = {}
        fields = {"file_path": args.get("path"), "command": args.get("command"),
                  "keyword": args.get("query")}
        self.update(iteration, tool_name, **{key: val for key, val in fields.items() if isinstance(val, str)})

    def finish_turn(self, result: Optional[dict]) -> None:
        result = result if isinstance(result, dict) else {}
        success = bool(result) and not (result.get("failed") or result.get("interrupted")
                                       or result.get("completed") is False)
        iteration = result.get("api_calls")
        conclusion = result.get("final_response")
        if not isinstance(conclusion, str) or not conclusion.strip():
            conclusion = "任务已完成。" if success else "任务未正常结束，请查看文字结论。"
        self.finish(success=success, conclusion=conclusion, iteration=iteration if type(iteration) is int else 0,
                    wait=False)

    def finish(self, *, success: bool = True, conclusion: str = "",
               iteration: int = 0, wait: bool = True) -> bool:
        """Finalize in place. With wait=False, queue delivery and return its current status."""
        with self._condition:
            snapshot = self._snapshot
            if snapshot is None:
                return False
            if snapshot.state == "running":
                steps = snapshot.steps
                if steps and steps[-1].status == "current":
                    steps = steps[:-1] + (replace(steps[-1], status="done" if success else "failed"),)
                self._snapshot = replace(snapshot, steps=steps, state="success" if success else "failed",
                                         iteration=max(snapshot.iteration, iteration),
                                         conclusion=self._clean(conclusion)[:300])
                self._condition.notify()
            worker = self._worker
        if wait and worker is not None:
            worker.join()
        return self._terminal_delivered

    def _run(self, delivered: _Snapshot, accepted_at: float) -> None:
        next_patch = accepted_at + _MIN_INTERVAL
        last_heartbeat = accepted_at
        failures = 0
        retry_at = 0.0
        while True:
            with self._condition:
                snapshot = self._snapshot
                now = time.monotonic()
                due = max(next_patch, retry_at)
                if not failures and snapshot == delivered:
                    due = max(due, max(last_heartbeat, self._last_change) + _HEARTBEAT)
                if now < due:
                    self._condition.wait(due - now)
                    continue

            ok = self._patch(snapshot, now)
            completed_at = time.monotonic()
            # Space every attempt, even after slow requests, retries, or a terminal event.
            next_patch = completed_at + _MIN_INTERVAL
            if ok:
                if snapshot.state != "running":
                    self._terminal_delivered = True
                    return
                if snapshot == delivered:
                    last_heartbeat = completed_at
                delivered = snapshot
                failures = 0
                retry_at = 0.0
            elif failures < len(_RETRY_DELAYS):
                retry_at = completed_at + _RETRY_DELAYS[failures]
                failures += 1
            else:
                with self._condition:
                    self._delivery_failed = True
                _LOG.warning("Feishu progress card updates stopped after three failed attempts")
                return

    def _patch(self, snapshot: _Snapshot, now: float) -> bool:
        try:
            content = _build_card(snapshot, now, self._show_chart)
            if self._patch_card is not None:
                return self._patch_card(self._message_id, content)
            req = PatchMessageRequest.builder().message_id(self._message_id).request_body(
                PatchMessageRequestBody.builder().content(content).build()
            ).build()
            return _call_sdk(self._client.im.v1.message.patch, req).success()
        except Exception:
            return False
