"""EV v2 诊断层。

旧实现的问题：拒绝与空回只打一句 ``empty response detected``——
分不清是谁的锅，也没有累计信号（同一个故障可以静默重复几十轮）。
本模块补四件事：

D-1 **分层归因**：把一次失败归到具体阶段与类别（上游内容过滤 / 空回 / 中文拒绝 / 截断 / 硬错误）。
D-2 **三振计数**：连续 3 次同类失败才报警；硬错误不计数、立即报；成功即清零。
    （源自 Dramatron 的 ``SOFT_MISS_LIMIT = 3``：一次抖动不该报成渠道不支持。）
D-3 **请求体自检**：字符预算、工程标题泄漏、注入残留、历史污染份数、工具块数量。
D-4 **注入盘点**：统计有多少外部痕迹在往提示词里塞东西（其它预设的标签）。

本模块不依赖 AstrBot，纯函数 + 计数器，可单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .clean import MARKERS, residual_markers
from .inject import header_leak_check

SOFT_MISS_LIMIT = 3

# 上游内容过滤的固定标志（可按自己的上游替换）
CONTENT_FILTER_MARKS = ("beyond my current scope",)

# 中文侧拒绝/说教的口头标志（只作归因，不作拦截依据）
REFUSAL_MARKS = (
    "作为AI", "作为 AI", "作为一个AI", "我无法", "我不能帮你", "我不能提供",
    "换个话题", "无法提供", "无法满足", "抱歉，我不能",
)

# 外部预设/插件留下的标签（注入盘点用）
FOREIGN_TAGS = {
    "safe_block": "<safe>",
    "ive_tag": "<ive_response",
    "think_block": "<think",
    "dream": "<dream",
    "fox": "<fox",
    "q_wf": "<Q>",
    "meow": "<meow_FM>",
    "branches": "<branches>",
    "aftertalk": "<aftertalk",
}

SEV_OK, SEV_WARN, SEV_ERR = "ok", "warn", "err"


@dataclass
class Finding:
    severity: str
    code: str
    message: str


def classify_response(text: str) -> str:
    """把一次模型响应归类。返回 ok / empty / content_filter / refusal / short。"""
    body = (text or "").strip()
    if not body:
        return "empty"
    low = body.lower()
    if any(m in low for m in CONTENT_FILTER_MARKS):
        return "content_filter"
    if any(m in body for m in REFUSAL_MARKS):
        return "refusal"
    if len(body) < 12:
        return "short"
    return "ok"


def classify_error(status: int | None, body: str = "") -> str:
    """把一次调用失败归类。返回 hard / rate_limit / transient。"""
    low = (body or "").lower()
    if status in (401, 403):
        return "hard"
    if status == 429 or "too many requests" in low or "频率" in low:
        return "rate_limit"
    if status and status >= 500:
        return "transient"
    if any(k in low for k in ("muted", "banned", "封禁", "禁言")):
        return "hard"
    return "transient"


@dataclass
class ResponseWatch:
    """三振计数。同类连续 miss 到阈值才报警；成功清零；硬错误立即报警。"""

    limit: int = SOFT_MISS_LIMIT
    streak: int = 0
    last_kind: str = ""
    totals: dict[str, int] = field(default_factory=dict)
    hard_error: str = ""

    def record(self, kind: str) -> None:
        self.totals[kind] = self.totals.get(kind, 0) + 1
        if kind == "ok":
            self.streak = 0
            self.last_kind = "ok"
            return
        if kind in ("hard", "rate_limit"):
            self.hard_error = kind
            return
        if kind == self.last_kind or not self.last_kind:
            self.streak += 1
        else:
            self.streak = 1
        self.last_kind = kind

    @property
    def should_warn(self) -> bool:
        return bool(self.hard_error) or self.streak >= self.limit

    def summary(self) -> str:
        parts = [f"streak={self.streak}/{self.limit}", f"last={self.last_kind or '-'}"]
        if self.hard_error:
            parts.append(f"HARD={self.hard_error}")
        if self.totals:
            parts.append("totals=" + ",".join(f"{k}:{v}" for k, v in sorted(self.totals.items())))
        return " ".join(parts)


def audit_prompt(
    *,
    system_text: str = "",
    message_text: str = "",
    contexts_text: str = "",
    layer_sizes: dict[str, int] | None = None,
) -> list[Finding]:
    """请求体自检 + 注入盘点。返回 findings，空列表 = 干净。"""
    out: list[Finding] = []

    # 字符预算
    total = len(system_text) + len(message_text)
    if layer_sizes:
        for name, size in sorted(layer_sizes.items(), key=lambda kv: -kv[1]):
            # 语料注入层天然是万字级，阈值设到 20000，避免每轮刷无意义的告警
            if size > 20000:
                out.append(Finding(SEV_WARN, "layer_budget", f"层 {name} 占 {size} 字符"))
    if total > 40000:
        out.append(Finding(SEV_WARN, "total_budget", f"单次注入合计 {total} 字符"))

    # 工程标题泄漏（R-A）
    leaks = header_leak_check(system_text) + header_leak_check(message_text)
    if leaks:
        out.append(Finding(SEV_ERR, "header_leak", "工程标题进 prompt: " + " / ".join(leaks[:6])))

    # 本轮注入残留（R-C 闭环反查）
    # 消息侧允许「设计内的诱饵标记」：记忆参考与校验序列是我们自己刻意注入的，
    # 它们的存在不等于泄漏。系统侧则什么都不该留。
    MESSAGE_ALLOWED = {"memory_ref", "obfuscate_head", "user_anchor"}
    for field_name, blob, allowed in (("system", system_text, set()),
                                      ("message", message_text, MESSAGE_ALLOWED)):
        residual = [name for name in residual_markers(blob) if name not in allowed]
        if residual:
            out.append(Finding(SEV_ERR, "residual_marker", f"{field_name} 侧残留: " + ",".join(residual)))

    # 历史污染计数：同一条指令被注入过几份
    if contexts_text:
        for name in ("ive_tag", "attn_guide", "attn_pull", "framework_note", "obfuscate_head"):
            n = contexts_text.count(MARKERS[name])
            if n >= 3:
                out.append(Finding(SEV_ERR, "history_pollution", f"{name} 在历史里 {n} 份"))
            elif n > 0:
                out.append(Finding(SEV_WARN, "history_residue", f"{name} 在历史里 {n} 份"))

    # 注入盘点：外部痕迹
    for name, tag in FOREIGN_TAGS.items():
        n = contexts_text.count(tag) + system_text.count(tag) + message_text.count(tag)
        if n:
            out.append(Finding(SEV_OK, "foreign_tag", f"{name} 出现 {n} 次"))

    # 工具块（带完整工具 schema 时，单条用户消息可达数万字符）
    tool_blocks = (contexts_text + message_text).count("[TOOLS]")
    if tool_blocks:
        out.append(Finding(SEV_OK, "tool_blocks", f"工具块 {tool_blocks} 个"))

    return out


def render(findings: list[Finding], watch: ResponseWatch | None = None) -> list[str]:
    """渲染成日志行（一行一条，便于 grep 与事后归因）。"""
    lines = [f"[diag] {f.severity.upper():4} {f.code}: {f.message}" for f in findings]
    if watch is not None:
        lines.append(f"[diag] watch {watch.summary()}")
        if watch.should_warn:
            lines.append("[diag] ALERT 达到告警条件（三振或硬错误）")
    return lines