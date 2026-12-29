"""测试节点定稿门禁：认测试报告表，不认最后一张置信度表。"""

from __future__ import annotations

from pathlib import Path

from src.parsers.test_report_parser import (
    parse_test_passed,
    report_suite_ready,
    verify_report_ready,
)
from src.phase_gate import phase_complete, resolve_phase_resume
from src.role_output import write_output_path


def _report_body(
    *,
    approved: bool,
    progress: str = "complete",
    result: str = "pass",
    extra_row: str = "",
    confidence: str = "",
) -> str:
    status = "approved" if approved else "pending"
    return f"""# 测试报告

## 执行环境
pytest

## 测试报告表

进度: {progress}

| 模块 | 测试类 | 数量 | 结果 | 命令 | 备注 |
|------|--------|------|------|------|------|
| domain | com.example.OrderTest | 2 | {result} | mvn -Dtest=OrderTest test | |
{extra_row}
## 置信度评估

{confidence}

| 维度 | 得分 | 结论 |
|------|------|------|
| 覆盖 | 0.9 | 关键路径有断言 |
| 最终置信度 | 0.91 | 可以上线 |

## 用例结果表

| 用例编号 | 结果 |
|----------|------|
| TC-01 | pass |

```yaml test_report_approval
status: {status}
confirmed_at: "2026-01-01T00:00:00Z"
user_note: "stage5"
```
"""


def test_verify_report_ready_requires_approved_block() -> None:
    assert not verify_report_ready(_report_body(approved=False))
    assert verify_report_ready(_report_body(approved=True))


def test_verify_report_ready_ignores_case_table_without_report_table() -> None:
    text = """# 测试报告

只有用例结果表，没有测试报告表。

| 用例编号 | 结果 |
|----------|------|
| TC-01 | pass |

```yaml test_report_approval
status: approved
confirmed_at: "2026-01-01T00:00:00Z"
user_note: "stage5"
```
"""
    assert not verify_report_ready(text)
    assert not report_suite_ready(text)


def test_confidence_table_after_report_table_still_passes() -> None:
    assert verify_report_ready(_report_body(approved=True))


def test_case_table_nested_under_report_table_still_passes() -> None:
    text = """# 测试报告

## 执行环境
pytest 命令与环境说明写在这里，用来凑够正文长度。

## 测试报告表

进度: complete

| 模块 | 测试类 | 数量 | 结果 | 命令 | 备注 |
|------|--------|------|------|------|------|
| domain | com.example.OrderTest | 2 | pass | mvn -Dtest=OrderTest test | |

### 用例结果表

| 用例编号 | 结果 |
|----------|------|
| TC-01 | pass |

```yaml test_report_approval
status: approved
confirmed_at: "2026-01-01T00:00:00Z"
user_note: "stage5"
```
"""
    assert verify_report_ready(text)
    assert report_suite_ready(text)


def test_failed_row_or_in_progress_blocks_gate() -> None:
    assert not verify_report_ready(_report_body(approved=True, result="failed"))
    assert not verify_report_ready(_report_body(approved=True, progress="in_progress"))


def test_parse_test_passed_prefers_report_table_over_workflow_status() -> None:
    text = _report_body(approved=True, result="failed") + """
## Workflow 状态

| 字段 | 值 |
|------|-----|
| test_passed | true |
"""
    assert not parse_test_passed(text)


def test_phase_complete_verify_tests(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    path = write_output_path(docs, "05-test-report.md", "backend")
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"delivery_role": "backend", "auto": False}

    path.write_text(_report_body(approved=False), encoding="utf-8")
    assert not phase_complete(docs, "verify_tests", state)

    path.write_text(_report_body(approved=True, progress="in_progress"), encoding="utf-8")
    assert not phase_complete(docs, "verify_tests", state)

    path.write_text(_report_body(approved=True), encoding="utf-8")
    assert not phase_complete(docs, "verify_tests", state)
    time_path = docs / "code" / "05-time-analysis-backend.md"
    time_path.write_text(
        "# 耗时分析\n\n```yaml time_analysis_review\nstatus: pending\n```\n",
        encoding="utf-8",
    )
    assert not phase_complete(docs, "verify_tests", state)
    time_path.write_text(
        "# 耗时分析\n\n```yaml time_analysis_review\nstatus: completed\n```\n",
        encoding="utf-8",
    )
    assert phase_complete(docs, "verify_tests", state)


def _write_report(tmp_path: Path, body: str) -> Path:
    docs = tmp_path / "spec" / "demo"
    path = write_output_path(docs, "05-test-report.md", "backend")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return docs


def test_verify_resume_execute_lists_pass_and_failed(tmp_path: Path) -> None:
    docs = _write_report(
        tmp_path,
        _report_body(
            approved=False,
            progress="in_progress",
            extra_row="| application | com.example.OrderAppTest | 1 | failed | mvn -Dtest=OrderAppTest test | 断言不一致 |\n",
        ),
    )
    hint = resolve_phase_resume(docs, "verify_tests", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "execute"
    text = hint.inject_markdown
    assert "com.example.OrderTest" in text
    assert "com.example.OrderAppTest" in text
    assert "立刻写一行" in text
    assert "用例结果表" in text


def test_verify_resume_score_when_table_complete_without_confidence(tmp_path: Path) -> None:
    body = _report_body(approved=False, confidence="")
    body = body.replace("最终置信度", "评分还没写")
    docs = _write_report(tmp_path, body)
    hint = resolve_phase_resume(docs, "verify_tests", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "score"
    assert "阶段 3" in hint.inject_markdown
    assert hint.inject_markdown.index("耗时分析报告") < hint.inject_markdown.index("再写 approved")


def test_verify_resume_finalize_when_confidence_settled(tmp_path: Path) -> None:
    docs = _write_report(tmp_path, _report_body(approved=False, confidence="最终置信度 0.91"))
    hint = resolve_phase_resume(docs, "verify_tests", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "finalize"
    assert "耗时分析报告" in hint.inject_markdown
    assert hint.inject_markdown.index("耗时分析报告") < hint.inject_markdown.index(
        "写成 `approved`"
    )


def test_verify_resume_finalize_when_approved_but_time_analysis_pending(
    tmp_path: Path,
) -> None:
    docs = _write_report(tmp_path, _report_body(approved=True, confidence="最终置信度 0.91"))
    time_path = docs / "code" / "05-time-analysis-backend.md"
    time_path.write_text(
        "# 耗时分析\n\n```yaml time_analysis_review\nstatus: pending\n```\n",
        encoding="utf-8",
    )
    state = {"delivery_role": "backend"}
    assert not phase_complete(docs, "verify_tests", state)
    hint = resolve_phase_resume(docs, "verify_tests", state)
    assert hint is not None
    assert hint.stage == "finalize"
    assert "耗时分析" in hint.inject_markdown
    assert "completed" in hint.inject_markdown
    assert "禁止写 `approved`" in hint.inject_markdown


def test_verify_resume_repair_when_approved_but_failed(tmp_path: Path) -> None:
    docs = _write_report(tmp_path, _report_body(approved=True, result="failed"))
    hint = resolve_phase_resume(docs, "verify_tests", {"delivery_role": "backend"})
    assert hint is not None
    assert hint.stage == "repair"
    assert "改原行" in hint.inject_markdown
