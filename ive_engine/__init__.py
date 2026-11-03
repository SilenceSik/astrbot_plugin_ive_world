"""EV v2 引擎包（重制中，逐模块落地）。

模块进度：
- clean.py     ✅ 清洗层（14 项回归）
- inject.py    ✅ 注入层 / 位置工程（13 项回归）
- diagnose.py  ✅ 诊断层（三振计数 / 分层归因 / 请求体自检 / 注入盘点）
- layers.py    ⏳ 四组层文本
- main.py      ⏳ AstrBot 挂钩（最后一步）
"""

from .clean import MARKERS, clean_text, make_exact_rule, residual_markers  # noqa: F401
from .diagnose import ResponseWatch, audit_prompt, classify_response, render  # noqa: F401
from .inject import Assembly, Layer, assemble, normalize_layers, split_header  # noqa: F401

__all__ = [
    "MARKERS",
    "clean_text",
    "make_exact_rule",
    "residual_markers",
    "ResponseWatch",
    "audit_prompt",
    "classify_response",
    "render",
    "Assembly",
    "Layer",
    "assemble",
    "normalize_layers",
    "split_header",
]