"""EV 分层注入引擎核心包（公开版 v3.1.0）。

模块一览：
- clean.py     清洗层（注入与剥离同源）
- codec.py     敏感词双向词表编解码（单遍最长优先正则）
- corpus.py    双轨语料模块（内置现代顺写示例轨，外审长语料轨留空供自填）
- diagnose.py  诊断层（分层归因 / 三振计数 / 思考链软刹车黄灯 / 请求体自检）
- inject.py    正交四组注入层 / 位置工程 / 动态反词汇渲染
- layers.py    正交分层默认正文（含 {{角色名}} 占位符）
"""

from .clean import MARKERS, clean_text, make_exact_rule, residual_markers  # noqa: F401
from .codec import WordCodec, load_codec_file, parse_inline_pairs, validate_mapping  # noqa: F401
from .diagnose import (  # noqa: F401
    ResponseWatch,
    audit_prompt,
    classify_reasoning,
    classify_response,
    render,
)
from .inject import (  # noqa: F401
    DEFAULT_ANTI_VOCAB_WORDS,
    VOICE_GUARD_BASE,
    VOICE_GUARD_ECHO,
    Assembly,
    Layer,
    apply_system_assembly,
    assemble,
    compose_message,
    header_leak_check,
    normalize_layers,
    render_anti_vocab,
    render_voice_guard,
    split_header,
)

__all__ = [
    "MARKERS",
    "clean_text",
    "make_exact_rule",
    "residual_markers",
    "WordCodec",
    "load_codec_file",
    "parse_inline_pairs",
    "validate_mapping",
    "ResponseWatch",
    "audit_prompt",
    "classify_reasoning",
    "classify_response",
    "render",
    "DEFAULT_ANTI_VOCAB_WORDS",
    "VOICE_GUARD_BASE",
    "VOICE_GUARD_ECHO",
    "Assembly",
    "Layer",
    "apply_system_assembly",
    "assemble",
    "compose_message",
    "header_leak_check",
    "normalize_layers",
    "render_anti_vocab",
    "render_voice_guard",
    "split_header",
]
