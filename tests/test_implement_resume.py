"""编码节点：实现进度表对齐任务清单，并按未完成任务续跑。"""

from __future__ import annotations

from pathlib import Path

from src.parsers.implementation_parser import parse_task_ids
from src.phase_gate import phase_complete, resolve_phase_resume
from src.role_output import write_output_path


def _tasks(*ids: str) -> str:
    lines = ["# 任务", "", "## 任务详情", ""]
    for task_id in ids:
        lines.append(f"### {task_id}：做一件事")
        lines.append("")
    lines.extend(
        [
            "```markdown",
            "### TASK9：示例不要算",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def _report(*, approved: bool, rows: str, manual: bool = True) -> str:
    status = "approved" if approved else "pending"
    followup = "## 人工后续事项\n\n无\n" if manual else ""
    return f"""# 实现报告

## 实现进度表

| 任务 | 状态 | 变更文件 | 备注 |
|------|------|----------|------|
{rows}
## 关键决策

按任务清单实现。

{followup}
```yaml implementation_approval
status: {status}
confirmed_at: "2026-01-01T00:00:00Z"
user_note: "done"
```
"""


def _write(docs: Path, logical: str, text: str) -> None:
    path = write_output_path(docs, logical, "backend")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_time_analysis(docs: Path, status: str = "completed") -> None:
    path = docs / "code" / "04-time-analysis-backend.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# 耗时分析\n\n"
        "```yaml time_analysis_review\n"
        f"status: {status}\n"
        "```\n",
        encoding="utf-8",
    )


def test_task_ids_ignore_fenced_example() -> None:
    assert parse_task_ids(_tasks("TASK1", "TASK2")) == ["TASK1", "TASK2"]


def test_phase_complete_requires_every_task_done(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    state = {"delivery_role": "backend"}
    _write(docs, "03-tasks.md", _tasks("TASK1", "TASK2"))
    _write(
        docs,
        "04-implementation.md",
        _report(approved=True, rows="| TASK1 | done | src/A.java | |\n"),
    )
    assert not phase_complete(docs, "implement_code", state)

    _write(
        docs,
        "04-implementation.md",
        _report(
            approved=True,
            rows="| TASK1 | done | src/A.java | |\n| TASK2 | done | src/B.java | |\n",
            manual=False,
        ),
    )
    assert not phase_complete(docs, "implement_code", state)

    _write(
        docs,
        "04-implementation.md",
        _report(
            approved=True,
            rows="| TASK1 | done | src/A.java | |\n| TASK2 | done | src/B.java | |\n",
        ),
    )
    assert not phase_complete(docs, "implement_code", state)
    _write_time_analysis(docs)
    assert phase_complete(docs, "implement_code", state)


def test_resume_execute_names_open_task(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    _write(docs, "03-tasks.md", _tasks("TASK1", "TASK2"))
    _write(
        docs,
        "04-implementation.md",
        _report(
            approved=False,
            rows="| TASK1 | done | src/A.java | |\n| TASK2 | doing | | |\n",
        ),
    )
    hint = resolve_phase_resume(docs, "implement_code", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "execute"
    text = hint.inject_markdown
    assert "TASK1" in text
    assert "TASK2（doing）" in text
    assert "重做" in text


def test_resume_finalize_when_tasks_done_but_not_approved(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    _write(docs, "03-tasks.md", _tasks("TASK1"))
    _write(
        docs,
        "04-implementation.md",
        _report(approved=False, rows="| TASK1 | done | src/A.java | |\n"),
    )
    hint = resolve_phase_resume(docs, "implement_code", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "finalize"
    assert "人工后续事项" in hint.inject_markdown
    assert "耗时分析报告" in hint.inject_markdown
    assert hint.inject_markdown.index("耗时分析报告") < hint.inject_markdown.index(
        "写成 `approved`"
    )


def test_resume_finalize_when_approved_but_time_analysis_pending(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    state = {"delivery_role": "backend"}
    _write(docs, "03-tasks.md", _tasks("TASK1"))
    _write(
        docs,
        "04-implementation.md",
        _report(approved=True, rows="| TASK1 | done | src/A.java | |\n"),
    )
    _write_time_analysis(docs, "pending")
    assert not phase_complete(docs, "implement_code", state)
    hint = resolve_phase_resume(docs, "implement_code", state)
    assert hint is not None
    assert hint.stage == "finalize"
    assert "耗时分析" in hint.inject_markdown
    assert "completed" in hint.inject_markdown
    assert "禁止写 `approved`" in hint.inject_markdown


def test_resume_repair_when_approved_but_task_missing(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    _write(docs, "03-tasks.md", _tasks("TASK1", "TASK2"))
    _write(
        docs,
        "04-implementation.md",
        _report(approved=True, rows="| TASK1 | done | src/A.java | |\n"),
    )
    hint = resolve_phase_resume(docs, "implement_code", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "repair"
    assert "TASK2（表中缺失）" in hint.inject_markdown


def test_blocked_waits_for_user_and_does_not_pass(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    state = {"delivery_role": "backend"}
    rows = (
        "| TASK1 | done | src/A.java | |\n"
        "| TASK2 | blocked | | 本地没有目标数据库，取消状态的表结构迁移没法在这次执行 |\n"
    )
    _write(docs, "03-tasks.md", _tasks("TASK1", "TASK2"))
    _write(docs, "04-implementation.md", _report(approved=False, rows=rows))
    assert not phase_complete(docs, "implement_code", state)
    hint = resolve_phase_resume(docs, "implement_code", state)
    assert hint is not None
    assert hint.stage == "await_user"
    assert "目标数据库" in hint.inject_markdown
    assert "accepted" in hint.inject_markdown


def test_accepted_passes_after_user_agrees(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    state = {"delivery_role": "backend"}
    rows = (
        "| TASK1 | done | src/A.java | |\n"
        "| TASK2 | accepted | | 人工介入：本地没有目标数据库，表结构迁移由人来执行 |\n"
    )
    body = _report(approved=True, rows=rows, manual=False)
    body = body.replace(
        "```yaml implementation_approval",
        "## 人工后续事项\n\n- TASK2：人工介入：本地没有目标数据库，表结构迁移由人来执行。\n\n```yaml implementation_approval",
    )
    _write(docs, "03-tasks.md", _tasks("TASK1", "TASK2"))
    _write(docs, "04-implementation.md", body)
    assert not phase_complete(docs, "implement_code", state)
    _write_time_analysis(docs)
    assert phase_complete(docs, "implement_code", state)
