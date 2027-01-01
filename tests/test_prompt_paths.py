"""提示词文档路径：相对 temp-prompts/（提示词所在目录），不内嵌正文、不用本机绝对路径。"""

from __future__ import annotations

from pathlib import Path

from src.agents.prompt_file import launch_read_prompt, prompt_display_path
from src.ai_rules_loader import build_ai_rules_prompt
from src.nodes.node_runner import NodeRunner, _format_doc_ref, _prompt_rel_path


def test_prompt_rel_path_from_temp_prompts(tmp_path: Path) -> None:
    """从 temp-prompts/ 引用 requirements/ → ../requirements/..."""
    temp = tmp_path / "spec" / "demo" / "temp-prompts"
    req = tmp_path / "spec" / "demo" / "requirements" / "01-requirements.md"
    req.parent.mkdir(parents=True)
    temp.mkdir(parents=True)
    req.write_text("x", encoding="utf-8")
    assert _prompt_rel_path(req, temp) == "../requirements/01-requirements.md"


def test_prompt_rel_path_same_dir_is_filename(tmp_path: Path) -> None:
    plan_dir = tmp_path / "plan"
    plan = plan_dir / "02-plan-backend.md"
    plan_dir.mkdir(parents=True)
    plan.write_text("x", encoding="utf-8")
    assert _prompt_rel_path(plan, plan_dir) == "02-plan-backend.md"


def test_format_doc_ref_missing(tmp_path: Path) -> None:
    missing = tmp_path / "nope.md"
    assert _format_doc_ref(missing, tmp_path) == "（尚无此文件）"


def test_format_doc_ref_existing_from_temp_prompts(tmp_path: Path) -> None:
    docs = tmp_path / "spec" / "demo"
    temp = docs / "temp-prompts"
    doc = docs / "requirements" / "01-requirements.md"
    temp.mkdir(parents=True)
    doc.parent.mkdir(parents=True)
    doc.write_text("# req\n" + ("body\n" * 50), encoding="utf-8")
    ref = _format_doc_ref(doc, temp)
    assert ref == "`../requirements/01-requirements.md`"
    assert "body" not in ref


def test_launch_read_prompt_uses_cwd_relative_path(tmp_path: Path) -> None:
    cwd = tmp_path / "app"
    prompt_file = tmp_path / "docs" / "spec" / "demo" / "temp-prompts" / "x.prompt.md"
    prompt_file.parent.mkdir(parents=True)
    cwd.mkdir(parents=True)
    prompt_file.write_text("x", encoding="utf-8")
    text = launch_read_prompt(prompt_file, cwd=cwd)
    expected = prompt_display_path(prompt_file, cwd)
    assert expected in text
    assert "temp-prompts/" in text
    assert str(prompt_file.resolve()) not in text


def test_project_docs_rel_from_temp_prompts(tmp_path: Path) -> None:
    """从 temp-prompts/ 看 project_docs_dir → ../../..（不上本机绝对路径）。"""
    project_docs = tmp_path / "team-docs" / "proj"
    temp = project_docs / "spec" / "demo" / "temp-prompts"
    temp.mkdir(parents=True)
    assert _prompt_rel_path(project_docs, temp) == "../../.."


def test_ai_rules_write_back_uses_relative_project_docs() -> None:
    text = build_ai_rules_prompt([], project_docs_dir="../../..")
    assert "`../../../common_extend_rules/`" in text
    assert "`../../../repos/<仓库名>/extend_rules/`" in text
    assert "/Users/" not in text
    assert "project_docs_dir/common" not in text


def test_all_prompts_declare_temp_prompts_path_anchor() -> None:
    root = Path(__file__).resolve().parents[1] / "prompts"
    # reopen_inject / plain_language_hard_gate 是引擎叠加或注入片段，不是独立节点提示词
    skip = {
        "reopen_inject.md",
        "plain_language_hard_gate.md",
        "extend_rule_revision.md",
    }
    missing = [
        p.name
        for p in sorted(root.glob("*.md"))
        if p.name not in skip
        and (
            "路径约定（必须遵守）" not in p.read_text(encoding="utf-8")
            or "temp-prompts/" not in p.read_text(encoding="utf-8")
        )
    ]
    assert missing == []


def test_all_node_prompts_inject_plain_language_hard_gate() -> None:
    root = Path(__file__).resolve().parents[1] / "prompts"
    frag = (root / "plain_language_hard_gate.md").read_text(encoding="utf-8")
    assert "说人话——硬门槛" in frag
    assert "禁止电报体" in frag
    skip = {
        "plain_language_hard_gate.md",
        "reopen_inject.md",
        "extend_rule_revision.md",
    }
    missing = [
        p.name
        for p in sorted(root.glob("*.md"))
        if p.name not in skip
        and "{{plain_language_hard_gate}}" not in p.read_text(encoding="utf-8")
    ]
    assert missing == []
    for p in sorted(root.glob("*.md")):
        if p.name in skip:
            continue
        rendered = NodeRunner._render_prompt(
            p.read_text(encoding="utf-8"),
            {"plain_language_hard_gate": frag},
        )
        assert "{{plain_language_hard_gate}}" not in rendered
        assert "说人话——硬门槛" in rendered


def test_requirements_prompts_write_short_summary_after_approval() -> None:
    root = Path(__file__).resolve().parents[1] / "prompts"
    for name in ("01_requirements.md", "01_requirements.auto.md"):
        text = (root / name).read_text(encoding="utf-8")
        assert "{{requirement_summary_path}}" in text
        assert "需求背景、要做什么事、相关需求" in text
        assert "不要写主流程、关键规则、不做的事、边界" in text
        rendered = NodeRunner._render_prompt(
            text, {"requirement_summary_path": "../summary.md"}
        )
        assert "{{requirement_summary_path}}" not in rendered
        assert "../summary.md" in rendered
        assert "先不要写 `approved`" in text
        assert "{{project_business_memory_path}}" not in text
        assert "{{project_technical_memory_path}}" not in text
        assert "项目记忆" not in text
        stage = text.split("### 阶段 4", 1)[1]
        assert stage.index("{{requirement_summary_path}}") < stage.index("写成 `approved`")

    for path in sorted(root.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        assert "{{project_memory}}" not in text
        assert "{{project_memory_rules}}" not in text
        assert "project-business.md" not in text
        assert "project-technical.md" not in text


def test_implement_and_verify_prompts_write_time_report_before_approved() -> None:
    root = Path(__file__).resolve().parents[1] / "prompts"
    cases = {
        "04_implement_code.md": ("04-time-analysis", "implementation_approval"),
        "04_implement_code.auto.md": ("04-time-analysis", "implementation_approval"),
        "05_verify_tests.md": ("05-time-analysis", "test_report_approval"),
        "05_verify_tests.auto.md": ("05-time-analysis", "test_report_approval"),
    }
    for name, (report_name, approval) in cases.items():
        text = (root / name).read_text(encoding="utf-8")
        assert report_name in text
        assert "后面怎么优化" in text
        assert "时间花在哪" in text
        assert "禁止估一个数" in text
        marker_at = text.rfind(f"```yaml {approval}")
        before_marker = text[:marker_at]
        approved_at = before_marker.rfind("先不要写 `approved`")
        report_at = before_marker.rfind("耗时分析报告写完")
        review_at = before_marker.rfind("重新打开这份报告复核")
        completed_at = before_marker.rfind("status` 写成 `completed`")
        assert approved_at != -1
        assert report_at != -1
        assert review_at != -1
        assert completed_at != -1
        assert approved_at < report_at < review_at < completed_at
        assert "time_analysis_review" in text
        assert "status: completed" in text


def test_extend_rule_revision_only_on_interactive_prompts() -> None:
    root = Path(__file__).resolve().parents[1] / "prompts"
    text = (root / "extend_rule_revision.md").read_text(encoding="utf-8")
    assert "{{project_docs_dir}}" in text
    rendered = NodeRunner._render_prompt(text, {"project_docs_dir": "../../.."})
    assert "{{project_docs_dir}}" not in rendered
    assert "../../../common_extend_rules/" in rendered
    assert "用户明确同意前" in rendered

    interactive = {
        "01_requirements.md",
        "02_identify_intent.md",
        "02_plan_session.md",
        "03_split_tasks.md",
        "04_implement_code.md",
        "05_verify_tests.md",
        "06_ai_review.md",
        "07_commit.md",
    }
    for path in sorted(root.glob("*.md")):
        body = path.read_text(encoding="utf-8")
        if path.name in interactive:
            assert "{{extend_rule_revision}}" in body
            assert "用户反馈 → 扩展 rule 修订" not in body
            continue
        if path.name == "extend_rule_revision.md":
            continue
        assert "{{extend_rule_revision}}" not in body
        if path.name.endswith(".auto.md") or path.name.startswith("02_design_test_cases"):
            assert "不要改" in body and "extend_rules/" in body
