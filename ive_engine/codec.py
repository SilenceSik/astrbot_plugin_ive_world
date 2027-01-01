"""EV v3 敏感词双向词表编解码模块（codec，公开版）。

设计要点：
1. **映射方向**：``mapping`` 为 ``{安全词: 真词}``。
   - 输入侧（发往模型前）：``真词 -> 安全词``（encode）
   - 发送侧（展示给用户前，入库之后）：``安全词 -> 真词``（decode）
2. **单遍最长优先正则替换**：
   - 使用按长度降序构造的单遍正则 ``re.compile(...)``，彻底避免短词切碎长词，
     也避免多次 ``str.replace()`` 循环导致的串行二次误替换。
3. **双源合并**：支持从外部私有 JSON 文件（如 ``codec_config.json``）加载主词表，
   同时叠加界面快捷列表（``安全词=真词``）——私有词表不进插件源码，日常微调又可在 WebUI 完成。
4. **词表四铁律校验**（``validate_mapping``）：
   - 键/值非空且不相等；
   - 真词不重复（一对一可逆）；
   - 安全词之间互不为子串（防切碎/歧义）；
   - 安全词与真词集合不重叠（防编解码互撞）。

本模块不依赖 AstrBot，可独立单测。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field


def parse_inline_pairs(lines: list[str] | None) -> dict[str, str]:
    """解析 WebUI 快捷词条列表（每项形如 `安全词=真词` 或 `安全词:真词`）。"""
    out: dict[str, str] = {}
    for raw in lines or []:
        if not isinstance(raw, str):
            continue
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        sep = "=" if "=" in s else (":" if ":" in s else "")
        if not sep:
            continue
        safe, real = s.split(sep, 1)
        safe, real = safe.strip(), real.strip()
        if safe and real and safe != real:
            out[safe] = real
    return out


def load_codec_file(path: str) -> tuple[dict, str | None]:
    """读取外部 codec_config.json。返回 (data_dict, error_or_none)。"""
    if not path or not os.path.isfile(path):
        return {}, None
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}, f"codec 配置文件根节点不是 JSON 对象: {path}"
        return data, None
    except Exception as exc:
        return {}, f"codec 配置读取失败 ({path}): {exc}"


def validate_mapping(mapping: dict[str, str], *, corpus_text: str = "") -> list[str]:
    """按词表四铁律检查 {安全词: 真词} 映射，返回告警信息列表（空 = 干净）。"""
    issues: list[str] = []
    if not mapping:
        return issues

    safe_words = list(mapping.keys())
    real_words = list(mapping.values())

    for safe, real in mapping.items():
        if not safe.strip() or not real.strip():
            issues.append(f"空词条: {safe!r} -> {real!r}")
        elif safe == real:
            issues.append(f"安全词与真词相同: {safe!r}")

    seen_real: dict[str, str] = {}
    for safe, real in mapping.items():
        if real in seen_real:
            issues.append(f"真词重复映射: {real!r} <- {seen_real[real]!r} / {safe!r}")
        else:
            seen_real[real] = safe

    overlap = set(safe_words) & set(real_words)
    if overlap:
        issues.append("安全词与真词存在重叠: " + ", ".join(sorted(overlap)[:10]))

    sorted_safe = sorted(safe_words, key=len)
    for idx, short in enumerate(sorted_safe):
        for longer in sorted_safe[idx + 1:]:
            if short in longer:
                issues.append(f"安全词子串包含: {short!r} in {longer!r}")
                break

    if corpus_text:
        hits = [s for s in safe_words if s in corpus_text]
        if hits:
            issues.append(f"安全词在语料中出现 ({len(hits)} 个): " + ", ".join(hits[:8]))

    return issues


@dataclass
class WordCodec:
    """双向词表编解码器（单遍最长优先正则）。"""

    enabled: bool = False
    encode_input: bool = True
    decode_output: bool = True
    models: list[str] = field(default_factory=list)
    decode_map: dict[str, str] = field(default_factory=dict)  # {安全词: 真词}
    encode_map: dict[str, str] = field(init=False, default_factory=dict)  # {真词: 安全词}
    _enc_re: re.Pattern[str] | None = field(init=False, default=None, repr=False)
    _dec_re: re.Pattern[str] | None = field(init=False, default=None, repr=False)

    def __post_init__(self) -> None:
        clean_map: dict[str, str] = {}
        for k, v in (self.decode_map or {}).items():
            sk, sv = str(k).strip(), str(v).strip()
            if sk and sv and sk != sv:
                clean_map[sk] = sv
        self.decode_map = clean_map
        self.encode_map = {v: k for k, v in clean_map.items()}
        self.models = [str(x).strip().lower() for x in (self.models or []) if str(x).strip()]

        self._enc_re = self._build_pattern(self.encode_map)
        self._dec_re = self._build_pattern(self.decode_map)

    @staticmethod
    def _build_pattern(mapping: dict[str, str]) -> re.Pattern[str] | None:
        if not mapping:
            return None
        keys = sorted(mapping.keys(), key=len, reverse=True)
        return re.compile("|".join(re.escape(k) for k in keys))

    @property
    def is_ready(self) -> bool:
        return self.enabled and bool(self.decode_map)

    def match_model(self, candidates: list[str]) -> bool:
        """任一模型候选名命中 models 关键词即返回 True；models 为空表示对全部模型生效。"""
        if not self.models:
            return True
        for name in candidates:
            low = (name or "").strip().lower()
            if low and any(kw in low for kw in self.models):
                return True
        return False

    def encode(self, text: str) -> tuple[str, dict[str, int]]:
        """真词 -> 安全词（请求侧）。返回 (新文本, {真词: 次数})。"""
        if not text or self._enc_re is None:
            return text, {}
        stats: dict[str, int] = {}

        def _rep(match: re.Match[str]) -> str:
            real = match.group(0)
            stats[real] = stats.get(real, 0) + 1
            return self.encode_map[real]

        out = self._enc_re.sub(_rep, text)
        return out, stats

    def decode(self, text: str) -> tuple[str, dict[str, int]]:
        """安全词 -> 真词（发送前展示侧）。返回 (新文本, {安全词: 次数})。"""
        if not text or self._dec_re is None:
            return text, {}
        stats: dict[str, int] = {}

        def _rep(match: re.Match[str]) -> str:
            safe = match.group(0)
            stats[safe] = stats.get(safe, 0) + 1
            return self.decode_map[safe]

        out = self._dec_re.sub(_rep, text)
        return out, stats
