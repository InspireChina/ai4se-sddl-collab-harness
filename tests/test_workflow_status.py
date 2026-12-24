from src.nodes.node_runner import NodeRunner
from src.parsers.approval_parser import read_approval_status
from src.parsers.workflow_status_parser import (
    WorkflowStatus,
    upsert_workflow_status,
    without_workflow_status,
)


def test_approval_after_workflow_status_survives_finalize() -> None:
    raw = "\n".join(
        [
            "# 测试用例报告",
            "",
            "正文已经写完。",
            "",
            "## Workflow 状态",
            "",
            "| 字段 | 值 |",
            "|------|-----|",
            "| node | design_test_cases |",
            "",
            "```yaml test_cases_approval",
            "status: pending",
            'confirmed_at: ""',
            'user_note: ""',
            "```",
            "",
        ]
    )

    stripped = NodeRunner._strip_existing_status(raw)
    assert "test_cases_approval" in stripped
    assert "## Workflow 状态" not in stripped

    final = upsert_workflow_status(
        stripped,
        WorkflowStatus(
            node="design_test_cases",
            status="completed",
            next_node="implement_code",
            phase="test_cases",
        ),
    )
    assert read_approval_status(final, "test_cases_approval") == "pending"
    assert final.find("test_cases_approval") < final.find("## Workflow 状态")
    assert without_workflow_status(final).find("test_cases_approval") >= 0
