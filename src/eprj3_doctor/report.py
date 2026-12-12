"""输出层：中文文本清单与 --json 结构化结果。

默认对路径做脱敏（只留文件名），因为输出会进 CI 日志、贴进 issue，
本机绝对路径没必要跟着一起公开。--no-redact 才输出原路径。
"""

from __future__ import annotations

import json
from pathlib import Path

from .checks import Finding, Skip, exit_code_for

__all__ = ["render_text", "render_json", "redact_path"]

_SEVERITY_LABEL = {"error": "阻断", "warn": "告警", "info": "提示"}

_EXIT_LABEL = {0: "通过", 1: "通过（有告警）", 2: "未通过（有阻断项）"}


def redact_path(path: Path, no_redact: bool) -> str:
    return str(path) if no_redact else path.name


def render_text(
    findings: list[Finding],
    target: Path,
    no_redact: bool = False,
    skips: list[Skip] | None = None,
) -> str:
    lines = [f"eprj3-doctor 检查：{redact_path(target, no_redact)}", ""]
    if not findings:
        lines.append("没有任何问题。")
    else:
        counts: dict[str, int] = {}
        for f in findings:
            counts[f.severity] = counts.get(f.severity, 0) + 1
        head = "  ".join(
            f"{_SEVERITY_LABEL[s]}={counts[s]}" for s in ("error", "warn") if s in counts
        )
        lines.append(f"共 {len(findings)} 项：{head}")
        lines.append("")
        for f in findings:
            lines.append(f"[{_SEVERITY_LABEL.get(f.severity, f.severity)}] {f.rule_id}  {f.title}")
            lines.append(f"    {f.detail}")
    if skips:
        # 缺数据没跑的检查必须点名，且说明「这不等于通过」。
        lines.append("")
        lines.append(f"另有 {len(skips)} 项没跑（缺数据，不代表通过）：")
        for s in skips:
            lines.append(f"[跳过] {s.rule_id}  {s.title}")
            lines.append(f"    原因：{s.reason}")
    code = exit_code_for(findings)
    lines.append("")
    lines.append(f"结论：{_EXIT_LABEL[code]}（退出码 {code}）")
    return "\n".join(lines)


def render_json(
    findings: list[Finding],
    target: Path,
    no_redact: bool = False,
    skips: list[Skip] | None = None,
) -> str:
    payload = {
        "tool": "eprj3-doctor",
        "target": redact_path(target, no_redact),
        "exitCode": exit_code_for(findings),
        "summary": {
            "total": len(findings),
            "error": sum(1 for f in findings if f.severity == "error"),
            "warn": sum(1 for f in findings if f.severity == "warn"),
            "skipped": len(skips or []),
        },
        "findings": [
            {
                "ruleId": f.rule_id,
                "severity": f.severity,
                "title": f.title,
                "detail": f.detail,
                "evidence": f.evidence,
            }
            for f in findings
        ],
        "skipped": [
            {"ruleId": s.rule_id, "title": s.title, "reason": s.reason} for s in (skips or [])
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)
