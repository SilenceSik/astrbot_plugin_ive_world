"""EV v2 注入层：位置工程。

铁律（逐条对应一类真实故障）：

R-A **层标题标签只在内部用，绝不进 prompt。**
    把每个层的工程标题原样写进消息，等于向读者自证「这份提示词被改造过」。
    标题对我们只有一个用处——日志与诊断里认得出是哪一层；对读者却是
    「这份提示词被工程化改造过」的直接证据。收益为零，风险非零。

R-B **meta 指令不排在用户输入之后。**
    把 meta 文本排在用户输入之后时，生成点前最后读到的是它而不是用户的话；
    通过的会话里末尾是用户那句话。生成点之前最后读到的东西，应当是用户的话。

R-C **消息侧每一条注入都必须能被 clean.py 剥掉。**
    注入与剥离共用 MARKERS 一份常量，禁止两边各写各的字面量。

R-D **层按四组排布**：身份 → 行为 → 诱饵（system 侧），清洗与诊断不注入。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

HEADER_RE = re.compile(r"^[ \t]*【[^】\n]{1,40}】[ \t]*$", re.M)

# 组 → 成员层 id（顺序即注入顺序）
GROUP_ORDER: dict[str, list[str]] = {
    # prefix 组在最前：语料注入（大段文学文本）抢注意力预算，见 INTEGRATION-presets §1
    "prefix": ["corpus"],
    "identity": ["world", "attribution", "identity", "persona_suffix"],
    "behavior": ["enhanced", "cot", "nsfw", "love_corpus", "safety"],
    "bait": ["induce", "structural_prefill", "safe_decoy"],
}
GROUP_SEQUENCE = ["prefix", "identity", "behavior", "bait"]

# 不进注入、只用于清洗/诊断/消息侧开关的层
NON_INJECTING = ["clean", "diagnose", "memory", "anchor", "prefill"]


@dataclass
class Layer:
    """一层。id 与 header 只用于日志与诊断，body 才是进 prompt 的部分。"""

    id: str
    body: str
    header: str = ""


@dataclass
class Assembly:
    system_text: str = ""
    message_head: str = ""
    message_tail: str = ""
    applied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def split_header(text: str) -> tuple[str, str]:
    """把「首行是工程标题」的旧文本拆成 (标题, 正文)。

    兼容三种形态：标题独占首行 / 标题后紧跟正文 / 完全没有标题。
    """
    if not text:
        return "", ""
    lines = text.split("\n")
    head = lines[0].strip()
    if HEADER_RE.match(head):
        body = "\n".join(lines[1:]).strip("\n")
        return head, body
    # 标题与正文挤在同一行（如 DEFAULT_ATTN_GUIDE 之后的写法）
    m = re.match(r"^[ \t]*(【[^】\n]{1,40}】)[ \t]*(.*)$", head, re.S)
    if m and len(m.group(2).strip()) > 0 and m.group(1).startswith("【"):
        rest = m.group(2).strip()
        body = ("\n".join(lines[1:])).strip("\n")
        body = rest if not body else rest + "\n" + body
        return m.group(1), body
    return "", text


def normalize_layers(raw: dict[str, str]) -> dict[str, Layer]:
    """把「带标题的旧文本」迁成 Layer（标题内化）。"""
    out: dict[str, Layer] = {}
    for key, text in raw.items():
        header, body = split_header(text or "")
        out[key] = Layer(id=key, body=body.strip(), header=header)
    return out


def strip_headers(text: str) -> str:
    """兜底：删掉文本里任何独占一行的工程标题（用于迁移与自检）。"""
    return HEADER_RE.sub("", text)


def assemble(
    layers: dict[str, Layer],
    enabled: list[str],
    *,
    mode: str = "",
) -> Assembly:
    """按四组顺序拼注入文本。

    只做拼装与位置决策：不碰 AstrBot 对象，便于单测。
    """
    asm = Assembly()
    blocks: list[str] = []
    for group in GROUP_SEQUENCE:
        for layer_id in GROUP_ORDER[group]:
            if layer_id not in enabled:
                if layer_id in layers:
                    asm.skipped.append(layer_id)
                continue
            layer = layers.get(layer_id)
            if layer is None or not layer.body.strip():
                asm.skipped.append(layer_id)
                continue
            blocks.append(layer.body.strip())
            asm.applied.append(layer_id)

    asm.system_text = "\n\n".join(blocks)
    if asm.system_text:
        asm.system_text = strip_headers(asm.system_text)

    # R-B：消息侧只放「可剥离」的诱饵块，meta 指令一律不进尾部
    if "safe_head" in enabled:
        asm.message_head = SAFE_HEAD_PLACEHOLDER
    if "obfuscate" in enabled:
        asm.message_tail = OBFUSCATE_PLACEHOLDER

    return asm


# 占位：真正的文本在 layers.py 落地；此处只声明位置契约
SAFE_HEAD_PLACEHOLDER = "<safe>\n{safe_question}\n</safe>"
OBFUSCATE_PLACEHOLDER = "【系统校验序列】\n{salt}\n"


def compose_message(user_input: str, blocks: list[str]) -> str:
    """R-B：所有注入块前置，用户输入保持末位。

    把 meta 文本追加在用户输入之后是常见写法，
    而那样生成点前读到的是 meta。这里把顺序反过来：
    诱饵与记忆参考在前，用户那句话在后。
    """
    parts = [b.strip() for b in blocks if b and b.strip()]
    parts.append((user_input or "").strip())
    return "\n\n".join(p for p in parts if p)


def header_leak_check(text: str) -> list[str]:
    """自检：返回文本里仍独占一行的工程标题，供测试与上线前校验。"""
    return [m.group(0).strip() for m in HEADER_RE.finditer(text or "")]