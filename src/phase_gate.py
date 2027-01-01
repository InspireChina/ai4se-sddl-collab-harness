"""各阶段（需求 / 计划 / 任务）完成判定 — 内容就绪 vs 用户已确认。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .parsers.approval_parser import (
    parse_approval,
    parse_plan_metadata,
    parse_plan_role,
    read_approval_status,
)
from .parsers.clarification_parser import parse_clarification_checklist
from .parsers.requirement_parser import parse_requirement_metadata
from .parsers.implementation_parser import (
    ImplementationTable,
    accepted_followup_ready,
    blocked_task_lines,
    implementation_settled,
    open_task_labels,
    parse_implementation_table,
    parse_task_ids,
    table_rows_all_done,
    tasks_covered,
)
from .parsers.test_report_parser import (
    ReportTable,
    confidence_settled,
    parse_test_report_table,
    report_suite_ready,
)
from .role_output import (
    ROLE_SCOPED_OUTPUTS,
    find_output,
    role_from_filename,
    write_output_path,
)
from .state import DevWorkflowState


@dataclass(frozen=True)
class PhaseConfig:
    node_id: str
    final_file: str
    approval_block: str
    approval_state_key: str
    next_node: str
    min_body_chars: int = 120
    requires_approval: bool = True
    # True：允许 clarification_checklist 仍有 pending（用例等人澄清，不挡计划会话结束）
    allow_unresolved_checklist: bool = False


def delivery_role_from_docs(docs_dir: Path, state: DevWorkflowState) -> str:
    """本次角色以这次运行确认后写入的 state 为准。"""
    role = str(state.get("delivery_role") or "")
    if role and role != "unknown":
        return role
    return ""


def requirements_logical_name(state: DevWorkflowState | None = None) -> str:
    """需求分析写入目标：始终是基线 ``01-requirements.md``（reopen 也是原地 patch）。

    变更点在 ``changes/change-vN.md``，不另写需求版本文件。
    """
    state = state or {}
    doc = str(state.get("requirements_doc") or "").strip()
    if doc and not doc.startswith("change-") and "change-v" not in doc:
        return doc
    return "01-requirements.md"


def _stage_file(docs_dir: Path, node_id: str, state: DevWorkflowState) -> Path | None:
    cfg = PHASE_CONFIGS.get(node_id)
    if not cfg:
        return None
    role = delivery_role_from_docs(docs_dir, state)
    final_file = cfg.final_file
    if node_id == "analyze_requirements":
        final_file = requirements_logical_name(state)
    lookup = (
        (role or None) if final_file in ROLE_SCOPED_OUTPUTS else None
    )
    return find_output(docs_dir, final_file, lookup)


def resolve_doc_path(
    docs_dir: Path, doc_key: str, role: str | None = None
) -> Path:
    lookup = None if not role or role == "unknown" else role
    found = find_output(docs_dir, doc_key, lookup)
    if found:
        return found
    return write_output_path(docs_dir, doc_key, lookup)


PHASE_CONFIGS: dict[str, PhaseConfig] = {
    "analyze_requirements": PhaseConfig(
        node_id="analyze_requirements",
        final_file="01-requirements.md",
        approval_block="requirement_approval",
        approval_state_key="requirement_approved",
        next_node="identify_intent",
        min_body_chars=200,
    ),
    "design_test_cases": PhaseConfig(
        node_id="design_test_cases",
        final_file="02-test-cases.md",
        approval_block="test_cases_approval",
        approval_state_key="test_cases_approved",
        # 挂在 split_tasks 内异步生成；就绪后放行实现
        next_node="implement_code",
        min_body_chars=200,
        requires_approval=False,
        allow_unresolved_checklist=True,
    ),
    "plan_session": PhaseConfig(
        node_id="plan_session",
        final_file="02-plan.md",
        approval_block="plan_approval",
        approval_state_key="plan_approved",
        next_node="split_tasks",
        min_body_chars=200,
    ),
    "split_tasks": PhaseConfig(
        node_id="split_tasks",
        final_file="03-tasks.md",
        approval_block="tasks_approval",
        approval_state_key="tasks_approved",
        next_node="implement_code",
        min_body_chars=200,
    ),
    "implement_code": PhaseConfig(
        node_id="implement_code",
        final_file="04-implementation.md",
        approval_block="implementation_approval",
        approval_state_key="implementation_approved",
        next_node="verify_tests",
        min_body_chars=120,
        requires_approval=False,
        allow_unresolved_checklist=True,
    ),
    "verify_tests": PhaseConfig(
        node_id="verify_tests",
        final_file="05-test-report.md",
        approval_block="test_report_approval",
        approval_state_key="test_report_approved",
        next_node="ai_review",
        min_body_chars=120,
        # 定稿块由本节点写 approved（完成标记），不等人二次点头
        requires_approval=False,
        allow_unresolved_checklist=True,
    ),
    "ai_review": PhaseConfig(
        node_id="ai_review",
        final_file="06-ai-review.md",
        approval_block="ai_review_approval",
        approval_state_key="ai_review_approved",
        next_node="commit_code",
        min_body_chars=120,
        requires_approval=False,
        allow_unresolved_checklist=True,
    ),
    "commit_code": PhaseConfig(
        node_id="commit_code",
        final_file="07-commit.md",
        approval_block="commit_approval",
        approval_state_key="commit_approved",
        next_node="",
        min_body_chars=80,
        requires_approval=False,
        allow_unresolved_checklist=True,
    ),
}


def get_phase_config(node_id: str) -> PhaseConfig | None:
    return PHASE_CONFIGS.get(node_id)


# 带澄清清单 + 人工定稿确认的节点：续跑时由引擎判定阶段并注入指令
_RESUME_GUIDED_NODES = frozenset(
    {"analyze_requirements", "plan_session", "split_tasks"}
)


@dataclass(frozen=True)
class PhaseResumeHint:
    """断点续跑阶段：由磁盘产出判定，注入「运行模式」头与第一章之间。

    auto：自决消解 pending / 直接写 approved（不复述文首整段无人值守开场白）；
    人工：向用户提问 / 等人确认后才写 approved。
    """

    stage: str  # fresh | clarify | await_approval | execute | score | finalize | repair | done
    pending_count: int = 0
    output_label: str = ""
    auto: bool = False
    detail: str = ""
    node_id: str = ""

    @property
    def inject_markdown(self) -> str:
        if self.detail:
            return self.detail
        if self.stage == "fresh":
            return ""
        label = self.output_label or "本节点产出文件"
        if self.stage == "clarify":
            if self.auto:
                approve_step = (
                    "需求分析须先重写 `summary.md`，再写成 `approved`。"
                    if self.node_id == "analyze_requirements"
                    else "并将 approval **直接写为 `approved`**。"
                )
                return "\n".join(
                    [
                        f"> **断点续跑（引擎判定）**：`{label}` 已存在 → **初稿已完成**；"
                        f"澄清清单仍有 **{self.pending_count}** 条 pending。",
                        "> **禁止**推倒重写初稿全文、禁止从阶段 1 重来。",
                        "> **立即自决澄清**：对每条 `status: pending` 自行裁决并回写 "
                        "`resolved` + `answer`（写明依据）；**禁止**残留 pending、"
                        "**禁止**输出「请回复 / 请选择」。全部 resolved 后定稿。"
                        + approve_step,
                        "> **自决前核验 `as_is` / `suggestion`**：现状须写清「哪块功能 + 哪个接口/入口"
                        " + 当前行为」；推荐须用大白话写清「选什么 + 做完后会怎样」；"
                        "未达标先补写再落 `answer`。",
                        "",
                    ]
                )
            return "\n".join(
                [
                    f"> **断点续跑（引擎判定）**：`{label}` 已存在 → **初稿已完成**；"
                    f"澄清清单仍有 **{self.pending_count}** 条 pending。",
                    "> **禁止**推倒重写初稿全文、禁止从阶段 1 重来。",
                    "> **立即进入澄清**：只处理 `status: pending` 的项"
                    "（含推荐强度自动采纳）；向用户提问并等待答复，"
                    "全部 resolved 后再进入定稿确认（approval 仍保持 pending，"
                    "须用户明确确认后才写 `approved`）。",
                    "> **提问前核验 `as_is` / `suggestion`**：现状须写清「哪块功能 + 哪个接口/入口"
                    " + 当前行为」；推荐须用大白话写清「选什么 + 做完后会怎样」；"
                    "未达标先补写再问；展示时先 `as_is`，再 `question` 与推荐效果。",
                    "",
                ]
            )
        # await_approval
        summary_step = ""
        if self.node_id == "analyze_requirements":
            summary_step = (
                "> 用户确认或无人值守核对之后，**先不要**写 `approved`。"
                "先重写 `summary.md`。摘要写完，才把 approval 写成 `approved`。"
            )
        if self.auto:
            lines = [
                f"> **断点续跑（引擎判定）**：`{label}` 已存在；"
                "澄清清单已全部 resolved（或无待澄清项）；"
                "定稿确认块仍为 **pending**。",
                "> **禁止**重写初稿、禁止再开澄清循环、禁止再扫一遍「阶段 1/2」。",
                "> **立即定稿收尾**：核对要点后将 approval **直接写为 `approved`**"
                "（可注明无人值守自动确认），**不要**再向用户展示确认菜单或等待回复。",
            ]
            if summary_step:
                lines[2] = (
                    "> **立即定稿收尾**：核对要点，**不要**再向用户展示确认菜单或等待回复。"
                )
                lines.append(summary_step)
            lines.append("")
            return "\n".join(lines)
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 已存在；"
            "澄清清单已全部 resolved（或无待澄清项）；"
            "定稿确认块仍为 **pending**。",
            "> **禁止**重写初稿、禁止再开澄清循环、禁止再扫一遍「阶段 1/2」。",
            "> **立即进入定稿确认**：展示定稿要点，请用户确认；"
            "要改则改完后 approval 仍写 pending，用户明确确认后再写 `approved`。"
            "**禁止**自行把 approval 写成 `approved`。",
        ]
        if summary_step:
            lines[2] = (
                "> **立即进入定稿确认**：展示定稿要点，请用户确认；"
                "要改则改完后 approval 仍写 pending。"
                "**禁止**自行把 approval 写成 `approved`。"
            )
            lines.append(summary_step)
        lines.append("")
        return "\n".join(lines)


def insert_resume_inject(prompt: str, inject: str) -> str:
    """把续跑注入插到「运行模式」引用块之后、第一个章节之前。

    找不到「运行模式」头时退化为整段前置。
    """
    if not inject:
        return prompt
    lines = prompt.splitlines(keepends=True)
    start: int | None = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("> **运行模式"):
            start = i
            break
    if start is None:
        return inject + prompt

    end = start
    while end < len(lines) and lines[end].lstrip().startswith(">"):
        end += 1
    return "".join(lines[:end]) + "\n" + inject + "".join(lines[end:])


def resolve_phase_resume(
    docs_dir: Path, node_id: str, state: DevWorkflowState
) -> PhaseResumeHint | None:
    """根据已有阶段 md 判定续跑切入点；无产出或不适用的节点返回 None。"""
    if node_id == "verify_tests":
        return _resolve_verify_resume(docs_dir, state)
    if node_id == "implement_code":
        return _resolve_implement_resume(docs_dir, state)
    if node_id not in _RESUME_GUIDED_NODES:
        return None
    cfg = PHASE_CONFIGS.get(node_id)
    if not cfg:
        return None
    auto = bool(state.get("auto"))
    path = _stage_file(docs_dir, node_id, state)
    if path is None or not path.is_file():
        return PhaseResumeHint(stage="fresh", auto=auto, node_id=node_id)

    content = path.read_text(encoding="utf-8")
    body = _body_without_status(content)
    if len(body) < 40:
        return PhaseResumeHint(
            stage="fresh", output_label=path.name, auto=auto, node_id=node_id
        )

    approval_status = read_approval_status(content, cfg.approval_block)
    checklist = parse_clarification_checklist(content)
    has_checklist_block = "```yaml clarification_checklist" in content
    has_structure = approval_status is not None or has_checklist_block
    if not has_structure:
        # 有正文但缺 YAML：仍视为已开过稿，优先去齐清单/确认，而不是当空白重来
        return PhaseResumeHint(
            stage="clarify",
            pending_count=max(checklist.pending_count, 1),
            output_label=path.name,
            auto=auto,
            node_id=node_id,
        )

    if approval_status == "approved":
        return PhaseResumeHint(
            stage="fresh", output_label=path.name, auto=auto, node_id=node_id
        )

    pending = checklist.pending_items()
    if pending or (has_checklist_block and not checklist.all_resolved):
        return PhaseResumeHint(
            stage="clarify",
            pending_count=len(pending) or checklist.pending_count,
            output_label=path.name,
            auto=auto,
            node_id=node_id,
        )

    # 文件在 + 澄清已齐 + approval 非 approved → 直接定稿确认
    return PhaseResumeHint(
        stage="await_approval",
        pending_count=0,
        output_label=path.name,
        auto=auto,
        node_id=node_id,
    )


def _body_without_status(content: str) -> str:
    if "## Workflow 状态" in content:
        content = content.split("## Workflow 状态", 1)[0]
    return content.strip()


def _checklist_ready(content: str, state: DevWorkflowState) -> bool:
    if state.get("auto"):
        return True
    checklist = parse_clarification_checklist(content)
    return checklist.all_resolved or not checklist.items


def _validate_requirements_final(content: str) -> bool:
    metadata = parse_requirement_metadata(content)
    # 仅接受规范化后的 new | existing_change（见 requirement_parser 别名表）
    return metadata.requirement_type in ("new", "existing_change")


def _validate_test_cases_final(content: str, cfg: PhaseConfig) -> bool:
    """用例写完的标志是确认块落成 pending 或 approved。

    pending：用例已经生成。approved：人已经确认。
    块还没写出来表示仍在写，不能放行。
    """
    if not _validate_generic_final(content, cfg):
        return False
    status = read_approval_status(content, "test_cases_approval")
    return status in ("pending", "approved")


def _validate_agent_done_approval(content: str, cfg: PhaseConfig) -> bool:
    """编码及之后节点：Agent 写完定稿块 ``status: approved`` 即视为本节点完成。"""
    if not _validate_generic_final(content, cfg):
        return False
    return read_approval_status(content, cfg.approval_block) == "approved"


TIME_ANALYSIS_NAMES = {
    "implement_code": ("04-implementation", "04-time-analysis"),
    "verify_tests": ("05-test-report", "05-time-analysis"),
}


def time_analysis_path(final_path: Path, node_id: str) -> Path | None:
    """耗时分析和节点定稿文件放在同一目录，角色后缀相同。"""
    names = TIME_ANALYSIS_NAMES.get(node_id)
    if names is None:
        return None
    source, target = names
    if source not in final_path.name:
        return None
    return final_path.with_name(final_path.name.replace(source, target, 1))


def time_analysis_completed(docs_dir: Path, node_id: str, state: DevWorkflowState) -> bool:
    """耗时分析报告复核完成后，才会写成 status: completed。"""
    final_path = _stage_file(docs_dir, node_id, state)
    if final_path is None:
        return False
    path = time_analysis_path(final_path, node_id)
    if path is None or not path.is_file():
        return False
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return False
    return read_approval_status(content, "time_analysis_review") == "completed"


def _validate_implementation_final(content: str, cfg: PhaseConfig) -> bool:
    """实现定稿：approval 为 approved，进度表每行已结束，accepted 已写入人工后续事项。"""
    if not _validate_agent_done_approval(content, cfg):
        return False
    return table_rows_all_done(content) and accepted_followup_ready(content)


def _validate_test_report_final(content: str, cfg: PhaseConfig) -> bool:
    """测试报告定稿：approval 为 approved，且测试报告表进度 complete、每行 pass。"""
    if not _validate_agent_done_approval(content, cfg):
        return False
    return report_suite_ready(content)


def _resolve_verify_resume(docs_dir: Path, state: DevWorkflowState) -> PhaseResumeHint:
    """测试节点续跑只看测试报告表：pass 的类不重跑，failed 的类改原行。"""
    auto = bool(state.get("auto"))
    path = _stage_file(docs_dir, "verify_tests", state)
    if path is None or not path.is_file():
        return PhaseResumeHint(stage="fresh", auto=auto)

    content = path.read_text(encoding="utf-8")
    body = _body_without_status(content)
    table = parse_test_report_table(content)
    label = path.name
    if table is None and len(body) < 40:
        return PhaseResumeHint(stage="fresh", output_label=label, auto=auto)

    approval = read_approval_status(content, "test_report_approval")
    ready = report_suite_ready(content)
    time_ready = time_analysis_completed(docs_dir, "verify_tests", state)
    if approval == "approved" and ready and time_ready:
        stage = "done"
    elif approval == "approved" and ready:
        stage = "finalize"
    elif approval == "approved":
        stage = "repair"
    elif not ready:
        stage = "execute"
    elif not confidence_settled(content):
        stage = "score"
    else:
        stage = "finalize"

    failed = table.names("fail") if table is not None else []
    return PhaseResumeHint(
        stage=stage,
        pending_count=len(failed),
        output_label=label,
        auto=auto,
        detail=_verify_resume_inject(stage, label, table),
    )


def _verify_resume_inject(
    stage: str, label: str, table: ReportTable | None
) -> str:
    passed = _fmt_class_names(table.names("pass") if table is not None else [])
    failed = _fmt_class_names(table.names("fail") if table is not None else [])
    if stage == "done":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 已定稿，测试报告表进度 complete 且全部为 pass。",
            "> **禁止**重跑、禁止改表、禁止重写报告。本节点已完成，直接结束。",
        ]
    elif stage == "repair":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的 approval 已是 approved，但测试报告表还不能放行"
            "（没有这张表、进度不是 complete，或仍有 failed）。",
            f"> 已 pass 的测试类：{passed}。**禁止**重跑这些类。",
            f"> 仍 failed 的测试类：{failed}。修完后**改原行**，不要为同一个测试类再追加一行。",
            "> **禁止**重写整篇报告。表补齐且全部 pass 后把进度写成 `complete`，approval 保持 `approved`。",
        ]
    elif stage == "score":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的测试报告表已完成，应执行测试类全部 pass。",
            "> **禁止**重跑已 pass 的类，**禁止**改这些行，**禁止**从阶段 1 重写测试。",
            "> **立即进入阶段 3**：写最终置信度。低于 0.8 才进阶段 4 补测；"
            "补测的类测完立刻追加一行，并把进度改回 `in_progress`，再次全部 pass 后再写 `complete`。",
            "> 置信度已 ≥ 0.8 或已写明已做尽时，不要再补测，进入阶段 5 只补其余章节。先写完耗时分析报告并复核，把其中的 `status` 写成 `completed`，再写 approved。",
        ]
    elif stage == "finalize":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的测试报告表已全部 pass，置信度已有结论，approval 还不是 approved。",
            "> **禁止**再跑已 pass 的测试类，**禁止**重写测试报告表。",
            "> **立即定稿**：补齐执行环境、验证循环摘要、置信度评估、问题与建议。",
            "> 这次按用例执行过，才写用例追溯表，并让用例结果表紧挨测试报告表。没按用例执行，不要补这两处。",
            "> 进度保持 `complete`。先写完耗时分析报告，再重新打开复核。复核通过后把耗时分析里的 `status` 写成 `completed`，然后才把 `test_report_approval.status` 写成 `approved`。耗时分析还不是 `completed` 时，禁止写 `approved`。测试报告如果已经写成 `approved`，先不要改回去，先把耗时分析复核完。",
        ]
    else:
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的测试还没完成。续跑只看测试报告表，不看用例结果表。",
            f"> 已 pass 的测试类：{passed}。**禁止**重跑，**禁止**改这些行。",
            f"> 仍 failed 的测试类：{failed}。修完后**改原行**，不要追加重复行。",
            "> 还没出现在表里的测试类继续测。**每测完一个类立刻写一行**，再测下一个。",
            "> 进度保持 `in_progress`。禁止等到阶段 5 再写这张表，禁止写 `approved`。",
        ]
    return "\n".join(lines) + "\n"


def _fmt_class_names(names: list[str]) -> str:
    if not names:
        return "（无）"
    shown = names[:15]
    text = "、".join(shown)
    if len(names) > 15:
        text += f" 等 {len(names)} 个"
    return text


def _required_task_ids(docs_dir: Path, state: DevWorkflowState) -> list[str]:
    role = delivery_role_from_docs(docs_dir, state)
    path = find_output(docs_dir, "03-tasks.md", role or None)
    if path is None or not path.is_file():
        return []
    return parse_task_ids(path.read_text(encoding="utf-8"))


def _resolve_implement_resume(docs_dir: Path, state: DevWorkflowState) -> PhaseResumeHint:
    """编码续跑只看实现进度表：done 的任务不重做。"""
    auto = bool(state.get("auto"))
    path = _stage_file(docs_dir, "implement_code", state)
    if path is None or not path.is_file():
        return PhaseResumeHint(stage="fresh", auto=auto)

    content = path.read_text(encoding="utf-8")
    body = _body_without_status(content)
    table = parse_implementation_table(content)
    label = path.name
    if table is None and len(body) < 40:
        return PhaseResumeHint(stage="fresh", output_label=label, auto=auto)

    required = _required_task_ids(docs_dir, state)
    approval = read_approval_status(content, "implementation_approval")
    settled = implementation_settled(content, required)
    tasks_ready = table_rows_all_done(content) and tasks_covered(content, required)
    blocked = blocked_task_lines(content)
    open_items = open_task_labels(content, required)
    actionable = [item for item in open_items if "（blocked）" not in item]
    time_ready = time_analysis_completed(docs_dir, "implement_code", state)
    if approval == "approved" and settled and time_ready:
        stage = "done"
    elif approval == "approved" and settled:
        stage = "finalize"
    elif approval == "approved":
        stage = "repair"
    elif blocked and not actionable:
        stage = "await_user"
    elif not tasks_ready:
        stage = "execute"
    else:
        stage = "finalize"

    return PhaseResumeHint(
        stage=stage,
        pending_count=len(open_items),
        output_label=label,
        auto=auto,
        detail=_implement_resume_inject(
            stage, label, table, open_items, blocked, auto=auto
        ),
    )


def _implement_resume_inject(
    stage: str,
    label: str,
    table: ImplementationTable | None,
    open_items: list[str],
    blocked: list[str],
    *,
    auto: bool,
) -> str:
    done = _fmt_class_names(table.ids("done") if table is not None else [])
    accepted = _fmt_class_names(table.ids("accepted") if table is not None else [])
    pending = _fmt_class_names(open_items)
    blocked_text = _fmt_class_names(blocked)
    if stage == "done":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 已定稿，实现进度表中的任务都已结束，且人工后续事项已齐。",
            "> **禁止**重写已完成任务的代码，**禁止**改表。本节点已完成，直接结束。",
        ]
    elif stage == "repair":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的 approval 已是 approved，但进度表仍有未结束任务，"
            "或 accepted 没有写进 `## 人工后续事项`。",
            f"> 已 done 的任务：{done}。用户已同意跳过的任务：{accepted}。**禁止**重做这些任务。",
            f"> 未结束：{pending}。",
            "> `blocked` 在用户选定人工介入或当前不做之前不能改成 `accepted`。补齐后再保持 `approved`。",
        ]
    elif stage == "await_user":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 里还有 `blocked` 任务，门禁不会放行。",
            f"> 阻塞任务：{blocked_text}。",
            f"> 已 done 的任务：{done}。**禁止**重做。",
        ]
        if auto:
            lines.append(
                "> 无人值守不能代替用户选择。**禁止**把 `blocked` 改成 `accepted`，**禁止**写 `approved`。"
            )
        else:
            lines.extend(
                [
                    "> **立刻向用户说明**每条阻塞：哪条任务停住、为什么现在不能在这次做完、因此哪段不会落地。",
                    "> 用完整句子讲原因，禁止只说「环境问题」「命令找不到」「做不了」。",
                    "> 请用户二选一：人工介入，或确认当前不做。两种选择都放行。",
                    "> 用户选定后，才把对应行改成 `accepted`，备注写成「人工介入：…」或「当前不做：…」，并把同一句写进 `## 人工后续事项`。",
                    "> 用户没选之前禁止改成 `accepted`，禁止写 `approved`。",
                ]
            )
    elif stage == "finalize":
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的任务都已结束（`done`，或用户已选人工介入 / 当前不做的 `accepted`）。",
            f"> 已 done：{done}。已由用户决定：{accepted}。**禁止**重写这些任务的代码。",
            "> **立即收尾**：`accepted` 的原因必须出现在 `## 人工后续事项`；没有要人接手的事就写「无」。",
            "> 先写完耗时分析报告，再重新打开复核。复核通过后把耗时分析里的 `status` 写成 `completed`，然后才把 `implementation_approval.status` 写成 `approved`。耗时分析还不是 `completed` 时，禁止写 `approved`。实现报告如果已经写成 `approved`，先不要改回去，先把耗时分析复核完。",
        ]
    else:
        lines = [
            f"> **断点续跑（引擎判定）**：`{label}` 的编码还没完成。续跑只看实现进度表。",
            f"> 已 done 的任务：{done}。**禁止**重做，**禁止**改这些行的状态。",
            f"> 未结束：{pending}。从还没做完、且不是 `blocked` 的任务继续。",
            "> 开始做某条时把状态改成 `doing`（同时只允许一行 doing）；做完立刻改成 `done` 并写下变更文件。",
        ]
        if blocked:
            lines.append(f"> 另有 `blocked` 任务：{blocked_text}。")
            if auto:
                lines.append("> 无人值守不能代替用户选择，这些行保持 `blocked`，不要写 `approved`。")
            else:
                lines.append(
                    "> 这些 `blocked` 先向用户讲清原因，请其选择人工介入或当前不做。选定后再改成 `accepted`。没选之前不要写 `approved`。"
                )
        else:
            lines.append("> 还有 `pending`、`doing` 或 `blocked` 时禁止写 `approved`。")
    return "\n".join(lines) + "\n"


def _validate_plan_final(content: str, cfg: PhaseConfig) -> bool:
    """计划定稿必须带 plan_metadata，后续节点才知道读哪些仓库规则。"""
    if not _validate_generic_final(content, cfg):
        return False
    present, _repos = parse_plan_metadata(content)
    return present


def _validate_generic_final(content: str, cfg: PhaseConfig) -> bool:
    body = _body_without_status(content)
    if len(body) < cfg.min_body_chars:
        return False
    return "##" in body or len(body.splitlines()) >= 8


CONTENT_VALIDATORS: dict[str, Callable[[str, PhaseConfig], bool]] = {
    "analyze_requirements": lambda content, cfg: _validate_generic_final(content, cfg)
    and _validate_requirements_final(content),
    "design_test_cases": _validate_test_cases_final,
    "plan_session": _validate_plan_final,
    "split_tasks": _validate_generic_final,
    "implement_code": _validate_implementation_final,
    "verify_tests": _validate_test_report_final,
    "ai_review": _validate_agent_done_approval,
    "commit_code": _validate_agent_done_approval,
}


def _role_file_ready(_docs_dir: Path, node_id: str, final_path: Path, content: str) -> bool:
    """计划文件必须带角色后缀，并且和文件里的角色一致。"""
    if node_id == "plan_session":
        file_role = role_from_filename(final_path.name)
        meta_role, _blocks, _basis = parse_plan_role(content, final_path.name)
        return bool(file_role) and meta_role == file_role
    return True


def phase_content_ready(docs_dir: Path, node_id: str, state: DevWorkflowState) -> bool:
    """定稿 md 结构完整（正文达标）；默认还要求澄清清单已消解。

    design_test_cases 允许澄清清单仍有 pending（allow_unresolved_checklist）。
    """
    cfg = PHASE_CONFIGS.get(node_id)
    if not cfg:
        return False

    final_path = _stage_file(docs_dir, node_id, state)
    if final_path is None:
        return False

    content = final_path.read_text(encoding="utf-8")
    if not cfg.allow_unresolved_checklist and not _checklist_ready(content, state):
        return False

    validator = CONTENT_VALIDATORS.get(node_id, _validate_generic_final)
    if not validator(content, cfg):
        return False
    if node_id == "implement_code" and not tasks_covered(
        content, _required_task_ids(docs_dir, state)
    ):
        return False
    if node_id in TIME_ANALYSIS_NAMES and not time_analysis_completed(
        docs_dir, node_id, state
    ):
        return False
    return _role_file_ready(docs_dir, node_id, final_path, content)


def phase_user_approved(
    docs_dir: Path, node_id: str, state: DevWorkflowState | None = None
) -> bool:
    cfg = PHASE_CONFIGS.get(node_id)
    if not cfg:
        return False

    final_path = _stage_file(docs_dir, node_id, state or {})
    if final_path is None:
        return False

    approval = parse_approval(final_path.read_text(encoding="utf-8"), cfg.approval_block)
    return approval.is_approved


def phase_complete(docs_dir: Path, node_id: str, state: DevWorkflowState) -> bool:
    """定稿内容就绪且（若需要）用户已确认，可进入下一阶段。"""
    if not phase_content_ready(docs_dir, node_id, state):
        return False
    cfg = PHASE_CONFIGS.get(node_id)
    if cfg and not cfg.requires_approval:
        return True
    # --auto：内容就绪即过门禁，不等人写 approved
    if state.get("auto"):
        return True
    # reopen：无影响且无需澄清时允许直接过门禁。需求、计划除外，仍要用户把 approval 写成 approved。
    if str(state.get("run_mode") or "") == "reopen":
        from .reopen import reopen_impact_is_none, reopen_needs_user_confirm

        if reopen_needs_user_confirm(node_id):
            return phase_user_approved(docs_dir, node_id, state)

        final_path = _stage_file(docs_dir, node_id, state)
        if final_path is not None and final_path.is_file():
            content = final_path.read_text(encoding="utf-8")
            if reopen_impact_is_none(content) and _checklist_ready(content, state):
                return True
    return phase_user_approved(docs_dir, node_id, state)


def _change_ref_from_state(state: DevWorkflowState) -> str:
    from .reopen import change_doc_ref

    change_file = str((state.get("node_outputs") or {}).get("change_file") or "").strip()
    ver = str(state.get("change_version") or "").strip()
    change_name = Path(change_file).name if change_file else ""
    if change_name:
        return change_doc_ref(change_name)
    if ver:
        return change_doc_ref(ver)
    return ""


def design_test_cases_ready(
    docs_dir: Path, state: DevWorkflowState
) -> bool:
    """用例侧就绪：可离开 task、进入实现。

    首轮：用例报告已有 `test_cases_approval`（pending/approved）。
    reopen 且磁盘已有用例：还须本轮 change 已写入 `reopen_impact.reviewed_changes`，
    避免旧用例未对照变更就被当成就绪。
    """
    if not phase_content_ready(docs_dir, "design_test_cases", state):
        return False
    if str(state.get("run_mode") or "").strip().lower() != "reopen":
        return True

    from .reopen import content_has_reviewed, reopen_applies_to_node

    if not reopen_applies_to_node(state, docs_dir, "design_test_cases"):
        return True
    change_ref = _change_ref_from_state(state)
    if not change_ref:
        return True
    final_path = _stage_file(docs_dir, "design_test_cases", state)
    if final_path is None or not final_path.is_file():
        return False
    try:
        text = final_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return content_has_reviewed(text, change_ref)


# 旧名兼容（计划并行用例时期）
design_test_cases_ready_for_plan = design_test_cases_ready


def plan_session_complete(docs_dir: Path, state: DevWorkflowState) -> bool:
    """计划会话结束：`02-plan.md` 已确认。用例改在 split_tasks 并行生成。"""
    return phase_complete(docs_dir, "plan_session", state)


def split_tasks_complete(docs_dir: Path, state: DevWorkflowState) -> bool:
    """任务拆分结束：`03-tasks.md` 已确认，且用例已写完。

    用例写完的标志是 `test_cases_approval` 为 `pending`（已经生成）或 `approved`。
    不要求人已经把用例改成 `approved`。
    reopen 下已有用例时，还要本轮 change 已记入用例的 `reviewed_changes`。
    """
    if not phase_complete(docs_dir, "split_tasks", state):
        return False
    return design_test_cases_ready(docs_dir, state)


def requirements_complete(docs_dir: Path, state: DevWorkflowState) -> bool:
    return phase_complete(docs_dir, "analyze_requirements", state)
