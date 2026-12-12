"""推送前自查：仓库里有没有不该公开的东西。

为什么有这个脚本：2026-12-12 审计时发现 `tests/test_epro.py` 里硬编码了一个
本机绝对路径（`E:\\<工作目录>\\...`），而且这个路径已经在 5 个提交里了。
人工检查漏掉一次就会永久留在公开历史里，所以把这类检查固化成机器检查。

用法：

    python scripts/preflight_secret_check.py             # 查当前跟踪的文件
    python scripts/preflight_secret_check.py --history    # 连全部历史一起查

退出码：0 干净，1 有命中。命中不代表一定有危害，但**每一条都要人看一眼**。

自查脚本自己被排除在外——它里面写着一堆规则字面量，不排除就会自己命中自己。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# (id, 说明, 正则)
RULES: list[tuple[str, str, str]] = [
    ("ABS-PATH", "Windows 绝对路径（会暴露本机目录结构）",
     r"[A-Za-z]:\\[^\s\"']*"),
    ("ABS-PATH-UNIX", "Unix 绝对路径（/Users、/home）",
     r"(?:/Users/|/home/)[A-Za-z0-9._-]+"),
    ("LOCAL-USER", "本机用户名出现在路径里",
     r"Users[\\/]+[0-9]{4,6}"),
    ("EMAIL", "邮箱地址",
     r"[0-9A-Za-z._%+-]+@[0-9A-Za-z.-]+\.[A-Za-z]{2,}"),
    ("GH-TOKEN", "GitHub 令牌",
     r"(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]{20,}"),
    ("API-KEY", "疑似 API Key",
     r"(?:sk-[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"),
    ("PRIVATE-KEY", "私钥内容",
     r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("CREDENTIAL", "可疑的账号密码赋值",
     r"(?:password|passwd|api[_-]?key|apikey|access[_-]?token|client[_-]?secret)"
     r"\s*[:=]\s*[\"'][^\"']{6,}[\"']"),
    ("PHONE", "中国大陆手机号",
     r"\b1[3-9][0-9]{9}\b"),
]

_SELF = Path(__file__).resolve()


def _git(*args: str) -> str:
    """跑 git 并把输出按 utf-8 解出来（含旧提交里的非 ASCII 文件名）。"""
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        cwd=_SELF.parent.parent,
    )
    if result.returncode not in (0, 1):
        raise SystemExit(f"git {args[0]} 失败：{result.stderr.decode('utf-8', 'replace')}")
    return result.stdout.decode("utf-8", "replace")


def scan_current() -> list[str]:
    """只看当前跟踪的文件。"""
    problems: list[str] = []
    for rule_id, why, pattern in RULES:
        # -P 用 PCRE：POSIX ERE 不支持 (?:...) 与 \b，规则要写得顺手只能用 PCRE
        out = _git("grep", "-I", "-P", "-n", "-e", pattern)
        for line in out.splitlines():
            if not line.strip() or line.startswith("scripts/preflight_secret_check.py"):
                continue
            problems.append(f"[{rule_id}] {line}    ← {why}")
    return problems


def scan_history() -> list[str]:
    """扫全部提交，同一处只报一次，并标出它出现在几个提交里。"""
    commits = _git("rev-list", "--all").split()
    if not commits:
        return []

    grouped: dict[tuple[str, str, str], set[str]] = {}
    seen_text: dict[tuple[str, str, str], str] = {}
    for rule_id, _why, pattern in RULES:
        out = _git("grep", "-I", "-P", "-n", "-e", pattern, *commits, "--")
        for line in out.splitlines():
            if not line.strip():
                continue
            commit, _, rest = line.partition(":")
            path, _, remainder = rest.partition(":")
            lineno, _, text = remainder.partition(":")
            if path == "scripts/preflight_secret_check.py":
                continue
            key = (rule_id, path, lineno)
            grouped.setdefault(key, set()).add(commit[:8])
            seen_text.setdefault(key, text.strip())

    problems: list[str] = []
    for (rule_id, path, lineno), hits in sorted(grouped.items()):
        why = next(w for r, w, _ in RULES if r == rule_id)
        problems.append(
            f"[{rule_id}] {path}:{lineno}  出现于 {len(hits)} 个提交  "
            f"{seen_text[(rule_id, path, lineno)][:70]}    ← {why}"
        )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="推送前敏感信息自查")
    parser.add_argument("--history", action="store_true", help="连全部提交历史一起扫")
    args = parser.parse_args(argv)

    problems = scan_current()
    scope = "当前跟踪的文件"
    if args.history:
        problems += scan_history()
        scope = "当前文件 + 全部历史"

    if not problems:
        print(f"干净：{scope}里没有命中 {len(RULES)} 条规则。")
        return 0

    print(f"命中 {len(problems)} 处（{scope}）：\n")
    for item in problems:
        print("  " + item)
    print(
        "\n提示：命中不等于有危害，但每一条都要人看一眼。"
        "已经推上来的历史不会被这条检查修好——历史是公开的。"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
