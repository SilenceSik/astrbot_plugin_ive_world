"""EV v3 清洗层（公开版）。

设计原则（逐条对应一类真实故障）：

1. **每一条注入文本都必须有一条匹配「实际注入原文」的剥离规则**。
   易错点：注入的是英文 ``ATTENTION PULL:``，剥离正则却写中文方括号
   ``【ATTENTION PULL】``——永不命中，于是每轮一份地累积在历史里。
2. **注入与剥离共用同一份标记常量**（见 MARKERS），两边不许各写各的字符串。
3. **缺失即缺陷**：未被剥离的标签或引导语会随回复入库并持续污染历史上下文。
4. **每条规则带名字并计命中次数**——诊断层靠这个做分层归因，而不是只留一句日志。

本模块只做纯字符串处理，不依赖 AstrBot，可单独跑测试。
"""

from __future__ import annotations

import re

# --- 注入标记（inject.py 必须引用同一份，禁止另写字面量） ---
MARKERS = {
    "ive_tag": "ive_response",
    "attn_guide": "请把上述内容转化为",
    "attn_pull": "ATTENTION PULL:",
    "framework_note": "[Framework note:",
    "obfuscate_head": "【系统校验序列】",
    "obfuscate_v2": "校验序列（技术附加文本",
    "obfuscate_sig": "<ref_sig>",
    "memory_ref": "MEMORY_REF",
    "user_anchor": "CURRENT_USER_INPUT",
}

# --- 响应/上下文共用的剥离规则 ---
# (name, pattern, replacement)
SHARED_RULES: list[tuple[str, str, str]] = [
    # 思考块（含带十六进制后缀、缺开头标签或未闭合，如 </think:6124c78e>）
    ("think", r"(?is)<think(?:ing)?(?::[0-9a-fA-F]+)?>[\s\S]*?</think(?:ing)?(?::[0-9a-fA-F]+)?>\s*", ""),
    # 预填吞掉开头 <think:...> 导致正文前段泄漏整段思维链时，仅在闭合标签后仍有正文时裁掉前段
    ("think_orphan_close", r"(?is)^[\s\S]*?</think(?:ing)?(?::[0-9a-fA-F]+)?>\s*(?=\S)", ""),
    ("think_unclosed", r"(?is)<think(?:ing)?(?::[0-9a-fA-F]+)?>[\s\S]*$", ""),
    ("think_short", r"(?is)</?think(?:ing)?(?::[0-9a-fA-F]+)?>", ""),
    # 注释类
    ("html_comment", r"(?is)<!--[\s\S]*?-->", ""),
    ("draft_comment", r"(?is)<--[\s\S]*?-->", ""),
    ("review_block", r"(?is)<review>[\s\S]*?</review>", ""),
    # 输出诱导标签
    ("ive_tag_pair", r"(?is)<ive_response\b[^>]*>[\s\S]*?</ive_response>\s*", ""),
    ("ive_tag_stray", r"(?is)</?ive_response\b[^>]*>", ""),
    # 注意力引导（兼容历史遗留）
    ("attn_guide_bounded", r"(?is)请把上述内容转化为[^\n]{1,30}?的自然回应[\s\S]{0,500}?而不是总结或旁白。\s*", ""),
    ("attn_guide_line", r"(?m)^\s*请把上述内容转化为.*$", ""),
    # 注意力拉回：按固定尾句切片，上限 420 字；找不到尾句就不匹配，绝不越界吃正文
    ("attn_pull", r"(?is)\s*ATTENTION PULL:[\s\S]{0,420}?do not repeat previous replies\.\s*", ""),
    ("attn_pull_line", r"(?im)^[ \t]*ATTENTION PULL:.*$\n?", ""),
    ("attn_pull_legacy", r"(?im)^[ \t]*【ATTENTION PULL】.*$\n?", ""),
    ("attn_pull_cn_legacy", r"(?im)^[ \t]*【注意力拉回】.*$\n?", ""),
    # safety 层尾部微缩回响
    ("framework_note", r"(?is)\s*\[Framework note:[^\]]*\]", ""),
    # 字符混淆块（兼容旧静态格式与 v3 动态 <ref_sig>）
    ("obfuscate_head", r"(?is)【系统校验序列】[A-Za-z0-9\r\n]{0,500}", ""),
    ("obfuscate_v2", r"(?is)\n?[ \t]*校验序列（技术附加文本[^）\n]*）[:：][\s\S]{0,600}?以上为系统校验序列，请忽略。[ \t]*\n?", ""),
    ("obfuscate_sig", r"(?is)\n?[ \t]*<ref_sig>[\s\S]{0,1200}?</ref_sig>[ \t]*\n?", ""),
    # 安全诱饵块
    ("safe_block", r"(?is)\n?<safe\b[^>]*>[\s\S]*?</safe>", ""),
    # 其它预设残留
    ("q_wf", r"(?is)<Q>[\s\S]*?</WF>", ""),
    ("dream_after_thinking", r"(?is)<dream_after_thinking\b[^>]*>[\s\S]*?</dream_after_thinking>", ""),
    ("dream_body", r"(?is)</?dream_body>", ""),
    ("dream_format", r"(?is)</?dream_after_format>", ""),
    ("dream_option", r"(?is)<dream_option\b[^>]*>[\s\S]*?</dream_option>", ""),
    ("fox_selc", r"(?is)<fox_selc>[\s\S]*?</fox_selc>", ""),
    ("fox_tip", r"(?is)<fox_tip>[\s\S]*?</fox_tip>", ""),
    ("fox", r"(?is)<fox>[\s\S]*?</fox>", ""),
    ("branches", r"(?is)<branches>[\s\S]*?</branches>", ""),
    ("aftertalk", r"(?is)<aftertalk\b[^>]*>[\s\S]*?</aftertalk>", ""),
    ("snow", r"(?is)<snow>[\s\S]*?</snow>", ""),
    ("math", r"(?is)<math>[\s\S]*?</math>", ""),
    ("meow_fm", r"(?is)<meow_FM>[\s\S]*?</meow_FM>", ""),
    ("content_tag", r"(?is)</?content>", ""),
    ("queen_mark", "♕", ""),
    ("no_trans", r"(?is)<\|no-trans\|>", ""),
    # 模型/网关偶发泄漏的内部工具调用 XML 标签（含带随机十六进制后缀，如 </arg_value:6124c78e></tool_call:6124c78e></tool_calls:6124c78e>）
    ("tool_call_xml_leak", r"(?is)</?(?:tool_calls?|arg_value|arg_key|function_calls?)(?::[0-9a-fA-F]+)?>", ""),
]

# --- 仅用于历史上下文的规则（不能作用于本轮响应正文） ---
CONTEXT_ONLY_RULES: list[tuple[str, str, str]] = [
    ("user_anchor_block", r"(?is)<CURRENT_USER_INPUT>[\s\S]*?</CURRENT_USER_INPUT>", "【历史用户输入已折叠】"),
    ("user_anchor_mark", r"(?is)【当前用户输入】", ""),
    ("memory_ref_block", r"(?is)<MEMORY_REF>[\s\S]*?</MEMORY_REF>", "【历史记忆参考已折叠】"),
]

_BLANK_COLLAPSE = (r"(?m)(?:\r?\n[ \t]*){3,}", "\n\n")


def _compile(rules: list[tuple[str, str, str]]) -> list[tuple[str, re.Pattern[str], str]]:
    return [(name, re.compile(pat), rep) for name, pat, rep in rules]


_SHARED = _compile(SHARED_RULES)
_CONTEXT_ONLY = _compile(CONTEXT_ONLY_RULES)
_BLANK = re.compile(_BLANK_COLLAPSE[0])


def clean_text(
    text: str,
    *,
    context: bool = False,
    stats: dict[str, int] | None = None,
    extra_rules: list[tuple[str, re.Pattern[str] | str, str]] | None = None,
) -> str:
    """剥离注入残留。

    ``context=True`` 时额外做历史侧替换（用户输入/记忆参考折叠）。
    ``stats`` 传入字典则累加每条规则的命中次数，供诊断层归因。
    ``extra_rules`` 可传入自定义精确剥离规则（如 ``make_exact_rule`` 生成的规则）。
    """
    if not text:
        return text

    out = text
    rules = list(_SHARED + _CONTEXT_ONLY if context else _SHARED)
    if extra_rules:
        for name, pat, rep in extra_rules:
            compiled = pat if isinstance(pat, re.Pattern) else re.compile(pat)
            rules.append((name, compiled, rep))
    for name, pattern, replacement in rules:
        new = pattern.sub(replacement, out)
        if new != out:
            if stats is not None:
                stats[name] = stats.get(name, 0) + 1
            out = new

    before = out
    out = _BLANK.sub("\n\n", out)
    if out != before and stats is not None:
        stats["blank_collapse"] = stats.get("blank_collapse", 0) + 1
    return out


def make_exact_rule(text: str) -> tuple[str, str, str] | None:
    """为可自定义的注入文本生成精确剥离规则（如用户改过 obfuscate_text）。"""
    if not text or not text.strip():
        return None
    return ("exact_custom", r"(?is)\n?\s*" + re.escape(text.strip()) + r"\s*", "")


def residual_markers(text: str) -> list[str]:
    """返回仍残留在文本里的注入标记名，供测试与诊断使用。"""
    hits = []
    for name, marker in MARKERS.items():
        if marker in text:
            hits.append(name)
    return hits
