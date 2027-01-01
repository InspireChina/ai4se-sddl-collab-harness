"""通用节点执行器 — 每个节点是独立 agent，读取配置后执行。"""

import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from ..agents.base import AIToolResult
from ..agents.prompt_file import TEMP_PROMPT_DIR, save_node_prompt, temp_prompts_anchor
from ..agents.registry import get_ai_tool
from ..agents.subagent_delegation import (
    testcase_delegation,
    testcase_ready_note,
)
from ..config_loader import NodeConfig, NodeScoringRules, WorkflowConfig
from ..requirement_dir import (
    path_for_state,
    resolve_app_root,
    resolve_docs_path,
    resolve_project_docs_dir,
)
from ..ai_rules_loader import (
    build_ai_rules_prompt,
    materialize_rule_references,
    restrict_rules_to_involved,
    rule_catalog_mode,
)
from ..parsers.clarification_parser import parse_clarification_checklist
from ..parsers.approval_parser import (
    format_git_base,
    git_base_ready,
    git_base_yaml_value,
    parse_intent_approval,
    parse_intent_metadata,
    parse_plan_approval,
    parse_plan_metadata,
    parse_plan_role,
    parse_requirement_approval,
    parse_tasks_approval,
    parse_ai_review_approval,
    parse_commit_approval,
    parse_implementation_approval,
    parse_test_cases_approval,
    parse_test_report_approval,
)
from ..parsers.requirement_parser import RequirementMetadata, parse_requirement_metadata
from ..parsers.test_report_parser import parse_test_passed, verify_report_ready
from ..parsers.workflow_status_parser import (
    WorkflowStatus,
    upsert_workflow_status,
    without_workflow_status,
)
from ..router import persist_intent
from ..worktree import WorktreeError, ensure_requirement_worktrees, planned_code_dirs
from ..role_output import (
    ROLE_SCOPED_OUTPUTS,
    find_output,
    format_role_scope,
    output_hint,
    role_from_filename,
    write_output_path,
)
from ..phase_gate import (
    PHASE_CONFIGS,
    design_test_cases_ready,
    get_phase_config,
    insert_resume_inject,
    phase_complete,
    phase_content_ready,
    resolve_phase_resume,
    plan_session_complete,
    requirements_logical_name,
    resolve_doc_path,
    split_tasks_complete,
)
from ..state import DevWorkflowState

logger = logging.getLogger(__name__)

EMPTY_SCORING_HINT = "（本节点未配置 suggestion_confidence 把握规则；按你的整体把握给 0-1 浮点，无法评估写 0.0）"


def _hydrate_involved_repos(
    docs_dir: Path, state: DevWorkflowState
) -> dict[str, list[str]]:
    """state 里已有涉及仓库（含意图确认的空列表）就不动。没有则从本次角色的计划读一次。"""
    if state.get("involved_repos") is not None:
        return {}
    role = str(state.get("delivery_role") or "")
    if role in ("", "unknown"):
        return {}
    plan_path = find_output(docs_dir, "02-plan.md", role)
    if plan_path is None:
        return {}
    present, repos = parse_plan_metadata(plan_path.read_text(encoding="utf-8"))
    if not present:
        return {}
    return {"involved_repos": repos}


def _hydrate_delivery_role(
    docs_dir: Path, state: DevWorkflowState
) -> dict[str, object]:
    """角色由意图节点或启动时的本地 intent 缓存写入 state，不从别的角色的计划里取。"""
    del docs_dir, state
    return {}


def _format_rule_list(rules: list, label: str) -> list[str]:
    lines: list[str] = []
    for rule in rules:
        lines.append(
            f"  - {rule.condition}"
            + (f"（{rule.reason}）" if rule.reason else "")
        )
    return lines


def build_suggestion_confidence_prompt(
    scoring_rules: dict[str, NodeScoringRules],
    node_id: str,
) -> str:
    """把当前节点的 suggestion_confidence 把握规则渲染为可注入 prompt 的文本。"""
    rules = scoring_rules.get(node_id)
    if not rules:
        return EMPTY_SCORING_HINT

    lines: list[str] = []
    if rules.description:
        lines.append(f"**节点**：{rules.description}")
    lines.append("")
    lines.append("**高把握规则 high_confidence_rules**（命中则把握更高）：")
    if rules.high_confidence_rules:
        lines.extend(_format_rule_list(rules.high_confidence_rules, "high"))
    else:
        lines.append("  - （无）")
    lines.append("")
    lines.append("**低把握规则 low_confidence_rules**（命中则把握更低）：")
    if rules.low_confidence_rules:
        lines.extend(_format_rule_list(rules.low_confidence_rules, "low"))
    else:
        lines.append("  - （无）")
    lines.append("")
    lines.append(
        "综合命中的高/低把握规则，自行给出 0-1 的 `suggestion_confidence`，"
        "并在 `suggestion_reason` 注明命中的规则依据；无硬性公式。"
    )
    return "\n".join(lines)

_PHASE_NODE_IDS = frozenset(PHASE_CONFIGS.keys())
# 工作目录用启动终端所在的业务项目根
_APP_ROOT_NODES = frozenset(
    {
        "analyze_requirements",
        "identify_intent",
        "plan_session",
        "design_test_cases",
        "split_tasks",
        "implement_code",
        "verify_tests",
        "ai_review",
        "commit_code",
    }
)


class NodeRunner:
    def __init__(self, workflow_config: WorkflowConfig, project_root: Path):
        self.workflow_config = workflow_config
        self.project_root = project_root
        self.app_root = resolve_app_root(project_root, workflow_config.app_root)
        self.prompts_dir = project_root / "prompts"

    def run_node(self, node_id: str, state: DevWorkflowState) -> DevWorkflowState:
        node_cfg = self.workflow_config.nodes[node_id]
        docs_dir = self._resolve_docs_dir(state)

        hydrated = _hydrate_involved_repos(docs_dir, state)
        hydrated.update(_hydrate_delivery_role(docs_dir, state))
        if hydrated:
            state = {**state, **hydrated}

        auto = bool(state.get("auto"))
        from ..reopen import reopen_applies_to_node

        reopen_session = str(state.get("run_mode") or "") == "reopen"
        reopen = reopen_applies_to_node(state, docs_dir, node_id)
        if reopen_session and not reopen and node_id != "identify_intent":
            # 首轮无此节点产出：后续按常规交付，不再注入 reopen
            logger.info(
                "reopen：节点 [%s] 首轮无阶段文档 → 切换为常规交付（不注入 reopen）",
                node_cfg.name,
            )
            state = {**state, "run_mode": "initial"}
        prompt_rel = node_cfg.resolve_prompt_file(auto)
        prompt_template = self._load_prompt(prompt_rel)
        context = self._build_context(node_cfg, state, docs_dir)
        prompt = self._render_prompt(prompt_template, context)
        if reopen:
            prompt = self._with_reopen_inject(prompt, context, node_id)
        # reopen 已有产出时不注入断点续跑：避免「已 resolved / done / pass → 禁止再碰」
        # 与 reopen「对照变更自行裁定」打架。首轮或绿通 initial-tail 仍走续跑。
        resume_hint = None if reopen else resolve_phase_resume(docs_dir, node_id, state)
        resume_inject = ""
        if resume_hint and resume_hint.stage != "fresh":
            resume_inject = resume_hint.inject_markdown
            prompt = insert_resume_inject(prompt, resume_inject)
            logger.info(
                "断点续跑：节点 [%s] 判定 stage=%s pending=%s",
                node_cfg.name,
                resume_hint.stage,
                resume_hint.pending_count,
            )
        logger.info(
            "节点 [%s] 使用 prompt %s（%s%s%s）",
            node_cfg.name,
            prompt_rel,
            "无人值守" if auto else "人工介入",
            " +reopen注入" if reopen else "",
            f" +续跑:{resume_hint.stage}" if resume_inject else "",
        )
        if node_id == "identify_intent":
            return self._run_identify_intent(node_cfg, docs_dir, prompt, state)

        tool = get_ai_tool(node_cfg.tool)
        agent_cwd = self._agent_cwd(node_id)
        output_logical = node_cfg.output_file
        if node_id == "analyze_requirements":
            output_logical = requirements_logical_name(state)
        output_path = write_output_path(
            docs_dir, output_logical, str(state.get("delivery_role") or "")
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)

        interactive = node_cfg.mode == "interactive"
        configured_model = (node_cfg.model or "").strip()
        effective_model = configured_model
        if node_cfg.tool == "echo" and configured_model:
            logger.warning(
                "节点 %s tool=echo 无模型概念，忽略 model=%s",
                node_id,
                configured_model,
            )
            effective_model = ""

        logger.info(
            "进入节点 [%s] (%s) tool=%s model=%s mode=%s",
            node_cfg.name,
            node_id,
            node_cfg.tool,
            effective_model or "(tool默认)",
            "interactive" if interactive else "headless",
        )
        from ..reopen import change_temp_subdir

        temp_subdir = change_temp_subdir(state)
        if node_cfg.tool in (
            "cursor",
            "claude_code",
            "codex",
            "oh_my_pi",
            "omp",
        ):
            rel = (
                f"temp-prompts/{temp_subdir}/{node_id}.prompt.md"
                if temp_subdir
                else f"temp-prompts/{node_id}.prompt.md"
            )
            logger.info(
                "%s 将把渲染后的 prompt 写入 %s/%s",
                node_cfg.tool,
                docs_dir,
                rel,
            )

        if interactive and not sys.stdin.isatty():
            logger.warning("当前非 TTY 终端，交互模式可能无法正常输入")

        if interactive:
            completion_check = self._build_completion_check(
                node_id, docs_dir, state, output_path
            )
            result = tool.run_interactive(
                prompt=prompt,
                cwd=str(agent_cwd),
                completion_check=completion_check,
                node_id=node_id,
                prompt_dir=str(docs_dir),
                temp_subdir=temp_subdir or None,
                model=effective_model or None,
            )
            # 交互结束仍未过门禁时打日志，避免「已 approved 却停住」难排查
            if node_id in _PHASE_NODE_IDS and not completion_check():
                logger.warning(
                    "节点 [%s] 交互已结束，但阶段门禁未通过"
                    "（内容结构/requirement_type/approval 等仍不满足 phase_complete）；"
                    "将进入 END，续跑前请检查定稿 YAML",
                    node_cfg.name,
                )
            content, result = self._resolve_interactive_content(
                docs_dir, output_path, node_id, result, state=state
            )
        else:
            result = tool.run(
                prompt=prompt,
                cwd=str(agent_cwd),
                node_id=node_id,
                prompt_dir=str(docs_dir),
                temp_subdir=temp_subdir or None,
                model=effective_model or None,
            )
            content, result = self._resolve_headless_content(
                docs_dir, output_path, node_id, result
            )

        role_now = str(state.get("delivery_role") or "")
        lookup_logical = (
            requirements_logical_name(state)
            if node_id == "analyze_requirements"
            else node_cfg.output_file
        )
        found_output = find_output(
            docs_dir,
            lookup_logical,
            role_now if role_now and role_now != "unknown" else None,
        )
        if found_output is not None:
            output_path = found_output

        updates: DevWorkflowState = {
            "current_node": node_id,
            "node_outputs": {
                node_id: path_for_state(
                    output_path,
                    resolve_app_root(
                        self.project_root,
                        state.get("app_root") or self.workflow_config.app_root,
                    ),
                )
            },
            "completed_nodes": [node_id],
        }
        if reopen_session and not reopen:
            updates["run_mode"] = "initial"
        updates.update(hydrated)
        updates.update(self._parse_node_outputs(node_id, content, docs_dir, state, output_path))
        # 若 _parse 在 reopen 节点上又写回 run_mode=reopen，绿通节点以 initial 为准
        if reopen_session and not reopen:
            updates["run_mode"] = "initial"

        merged_state = {**state, **updates}
        workflow_status = self._build_workflow_status(
            node_id, merged_state, docs_dir, success=result.success
        )

        if node_cfg.mode == "interactive":
            self._finalize_interactive_outputs(
                docs_dir,
                node_cfg,
                output_path=output_path,
                body_content=content,
                result=result,
                status=workflow_status,
                state=merged_state,
            )
        else:
            self._finalize_headless_outputs(
                docs_dir,
                node_cfg,
                output_path=output_path,
                body_content=content,
                result=result,
                status=workflow_status,
                state=merged_state,
            )

        # finalize 会剥离并重写 Workflow 状态；在其后再次打戳，避免 reviewed_changes 被裁掉
        self._stamp_change_reviewed_outputs(
            node_id, docs_dir, merged_state, output_path
        )

        logger.info(
            "节点 [%s] 输出已写入 %s（next=%s）",
            node_cfg.name,
            output_path,
            workflow_status.next_node,
        )

        if not result.success:
            updates["last_error"] = result.message or f"{node_cfg.tool} 执行未完全成功"

        return updates

    def _resolve_interactive_content(
        self,
        docs_dir: Path,
        output_path: Path,
        node_id: str,
        result,
        state: DevWorkflowState | None = None,
    ) -> tuple[str, object]:
        cfg = get_phase_config(node_id)
        if cfg:
            logical = (
                requirements_logical_name(state or {})
                if node_id == "analyze_requirements"
                else cfg.final_file
            )
            final = find_output(docs_dir, logical)
            if final is not None:
                text = final.read_text(encoding="utf-8").strip()
                if text:
                    if not result.success:
                        result.success = True
                    return text, result

        if output_path.exists():
            content = output_path.read_text(encoding="utf-8")
            if content.strip():
                return content, result

        if result.content.strip():
            return result.content, result

        result.success = False
        result.message = result.message or "交互会话未产出文件，请确认 AI 已写入产出"
        return "", result

    def _resolve_headless_content(
        self,
        docs_dir: Path,
        output_path: Path,
        node_id: str,
        result,
    ) -> tuple[str, object]:
        """headless：agent 常把正文写入文件，stdout 仅为摘要；优先读磁盘产出。"""
        cfg = get_phase_config(node_id)
        min_chars = cfg.min_body_chars if cfg else 120
        candidates: list[Path] = []
        if cfg:
            found = find_output(docs_dir, cfg.final_file)
            if found is not None:
                candidates.append(found)
        if output_path not in candidates:
            candidates.append(output_path)

        for path in candidates:
            if not path.exists():
                continue
            raw = path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            body = self._strip_existing_status(raw)
            if len(body) >= min_chars:
                if not result.success:
                    result.success = True
                logger.info("headless 节点使用 Agent 已写入的文件: %s", path)
                return raw, result

        if result.content.strip():
            return result.content, result

        result.success = False
        result.message = result.message or "headless 未产出文件（stdout 为空且目标路径无内容）"
        return "", result

    def _finalize_headless_outputs(
        self,
        docs_dir: Path,
        node_cfg: NodeConfig,
        *,
        output_path: Path,
        body_content: str,
        result,
        status: WorkflowStatus,
        state: DevWorkflowState | None = None,
    ) -> None:
        """headless：若 Agent 已写文件则只补状态表，避免用 stdout 摘要覆盖正文。"""
        cfg = get_phase_config(node_cfg.node_id)
        target = output_path
        if cfg:
            st = state or {}
            logical = self._output_logical(node_cfg.node_id, st, cfg.final_file)
            role = str(st.get("delivery_role") or "")
            final_path = find_output(
                docs_dir,
                logical,
                role if role and role != "unknown" else None,
            )
            if final_path is not None:
                target = final_path

        if target.exists() and body_content.strip():
            raw = target.read_text(encoding="utf-8")
            body = self._strip_existing_status(raw)
            if not body.strip():
                body = self._strip_existing_status(body_content)
            if not body.lstrip().startswith("# "):
                body = self._wrap_output(node_cfg, body, result)
            target.write_text(upsert_workflow_status(body, status), encoding="utf-8")
            return

        if not _can_create_output(node_cfg.output_file, output_path):
            return
        body = self._strip_existing_status(body_content)
        if not body.strip():
            return
        if not body.lstrip().startswith("# "):
            body = self._wrap_output(node_cfg, body, result)
        output_path.write_text(upsert_workflow_status(body, status), encoding="utf-8")

    def _parse_node_outputs(
        self,
        node_id: str,
        content: str,
        docs_dir: Path,
        state: DevWorkflowState,
        output_path: Path | None = None,
    ) -> DevWorkflowState:
        updates: DevWorkflowState = {}

        cfg = get_phase_config(node_id)
        role = str(state.get("delivery_role") or "")
        if output_path is not None and role_from_filename(output_path.name):
            role = role_from_filename(output_path.name) or role
        if cfg:
            lookup_file = (
                requirements_logical_name(state)
                if node_id == "analyze_requirements"
                else cfg.final_file
            )
            final_path = (
                output_path
                if output_path is not None and output_path.exists()
                else find_output(
                    docs_dir,
                    lookup_file,
                    role if role and role != "unknown" else None,
                )
            )
            if final_path is not None and final_path.exists():
                final_content = final_path.read_text(encoding="utf-8")
                if node_id == "analyze_requirements":
                    metadata = parse_requirement_metadata(final_content)
                    if metadata.requirement_type or metadata.run_mode:
                        updates.update(metadata.to_state_updates())
                    # reopen 轮次保持 requirements_doc / change_version
                    if str(state.get("run_mode") or "") == "reopen":
                        updates["run_mode"] = "reopen"
                        updates["requirements_doc"] = requirements_logical_name(state)
                        if state.get("change_version"):
                            updates["change_version"] = str(state["change_version"])
                approval_parser = {
                    "analyze_requirements": parse_requirement_approval,
                    "design_test_cases": parse_test_cases_approval,
                    "plan_session": parse_plan_approval,
                    "split_tasks": parse_tasks_approval,
                    "implement_code": parse_implementation_approval,
                    "verify_tests": parse_test_report_approval,
                    "ai_review": parse_ai_review_approval,
                    "commit_code": parse_commit_approval,
                }[node_id]
                state_key = cfg.approval_state_key if cfg else f"{node_id}_approved"
                updates.update(approval_parser(final_content).to_state(state_key))
                if node_id == "plan_session":
                    # 角色 / 涉及仓库 / 分支以意图确认为准，只透传，不用计划文件回写覆盖。
                    if state.get("involved_repos") is None:
                        present, repos = parse_plan_metadata(final_content)
                        if present:
                            updates["involved_repos"] = repos
                    if str(state.get("delivery_role") or "") in ("", "unknown"):
                        parsed, blocks, basis = parse_plan_role(
                            final_content, final_path.name
                        )
                        if parsed != "unknown":
                            updates["delivery_role"] = parsed
                            updates["delivery_blocks"] = blocks
                            updates["role_basis"] = basis

                checklist = parse_clarification_checklist(final_content)
                if checklist.items:
                    updates.update(checklist.to_state())

                # 本轮 change 会话：无论是否仍注入 reopen，都打 reviewed_changes 供续跑
                # （finalize 之后还会再打一次，防止 Workflow 状态剥离把追加块裁掉）
                change_file = str(
                    (state.get("node_outputs") or {}).get("change_file") or ""
                )
                from_change_session = bool(change_file) or bool(
                    str(state.get("change_version") or "").strip()
                )
                if from_change_session:
                    self._stamp_change_reviewed_outputs(
                        node_id, docs_dir, state, final_path
                    )

                # reopen 注入节点：无影响快过、patch 级联、进度
                if str(state.get("run_mode") or "") == "reopen":
                    from ..reopen import (
                        next_reopen_frontier_exhausted,
                        parse_reopen_impact,
                        reopen_impact_is_none,
                        reopen_needs_user_confirm,
                        reset_downstream_approvals,
                        update_change_progress,
                    )
                    from ..parsers.clarification_parser import (
                        parse_clarification_checklist as _pcl,
                    )

                    final_content = final_path.read_text(encoding="utf-8")

                    if (
                        cfg.requires_approval
                        and not reopen_needs_user_confirm(node_id)
                        and not updates.get(state_key)
                        and reopen_impact_is_none(final_content)
                    ):
                        cl = _pcl(final_content)
                        if cl.all_resolved or not cl.items or state.get("auto"):
                            updates[state_key] = True

                    impact = parse_reopen_impact(final_content)
                    impact_val = str(impact.get("impact") or "").strip().lower()
                    if impact_val and impact_val not in {
                        "none",
                        "no",
                        "无",
                        "无影响",
                    }:
                        role_for_reset = str(
                            updates.get("delivery_role")
                            or state.get("delivery_role")
                            or ""
                        )
                        refs = self._change_review_refs(state)
                        reset_downstream_approvals(
                            docs_dir,
                            role=role_for_reset,
                            after_node=node_id,
                            change_ref=refs[0] if refs else "",
                        )

                    if change_file:
                        change_path = Path(change_file)
                        if not change_path.is_absolute():
                            app_root = Path(str(state.get("app_root") or "."))
                            change_path = app_root / change_path
                        role_now = str(
                            updates.get("delivery_role")
                            or state.get("delivery_role")
                            or ""
                        )
                        frontier_done = next_reopen_frontier_exhausted(
                            docs_dir, node_id, role=role_now
                        )
                        commit_done = node_id == "commit_code" and bool(
                            updates.get(state_key) or state.get(state_key)
                        )
                        # 首轮已有文档复核完 ≠ change 整单完成；后面常规节点仍靠 reviewed_changes 续跑
                        update_change_progress(
                            change_path,
                            status="completed" if commit_done else "in_progress",
                            last_node=node_id,
                            all_docs_updated=frontier_done or commit_done,
                            note=(
                                "prior docs revisited; continuing initial for new stages"
                                if frontier_done and not commit_done
                                else (
                                    "all stage docs done"
                                    if commit_done
                                    else f"node {node_id} reviewed; resume by node md"
                                )
                            ),
                        )
                elif from_change_session and change_file:
                    # 已切常规交付：仍推进 change_status / last_node，便于 reopen 续跑定位
                    from ..reopen import update_change_progress

                    change_path = Path(change_file)
                    if not change_path.is_absolute():
                        app_root = Path(str(state.get("app_root") or "."))
                        change_path = app_root / change_path
                    commit_done = node_id == "commit_code" and bool(
                        updates.get(state_key) or state.get(state_key)
                    )
                    update_change_progress(
                        change_path,
                        status="completed" if commit_done else "in_progress",
                        last_node=node_id,
                        all_docs_updated=True,
                        note=(
                            "completed after initial tail"
                            if commit_done
                            else f"initial-tail node {node_id}; resume by reviewed_changes"
                        ),
                    )

        if node_id == "verify_tests":
            report_role = str(updates.get("delivery_role") or state.get("delivery_role") or "")
            report_path = find_output(
                docs_dir,
                "05-test-report.md",
                report_role if report_role and report_role != "unknown" else None,
            )
            report = (
                report_path.read_text(encoding="utf-8")
                if report_path is not None
                else content
            )
            updates["test_passed"] = parse_test_passed(report)

        return updates

    def _run_identify_intent(
        self,
        node_cfg: NodeConfig,
        docs_dir: Path,
        prompt: str,
        state: DevWorkflowState | None = None,
    ) -> DevWorkflowState:
        """扫仓库并请用户确认。结论写入 intent/（本地不提交）并进入本次 state。"""
        result_path = _intent_result_path(docs_dir)
        result_path.parent.mkdir(parents=True, exist_ok=True)
        if result_path.exists():
            result_path.unlink()
        started = time.time()

        tool = get_ai_tool(node_cfg.tool)
        agent_cwd = self._agent_cwd(node_cfg.node_id)
        configured_model = (node_cfg.model or "").strip()
        effective_model = "" if node_cfg.tool == "echo" and configured_model else configured_model
        interactive = node_cfg.mode == "interactive"
        logger.info(
            "进入节点 [%s] (%s) tool=%s model=%s mode=%s",
            node_cfg.name,
            node_cfg.node_id,
            node_cfg.tool,
            effective_model or "(tool默认)",
            "interactive" if interactive else "headless",
        )
        if interactive and not sys.stdin.isatty():
            logger.warning("当前非 TTY 终端，交互模式可能无法正常输入")

        def confirmed() -> bool:
            return bool(_read_confirmed_intent(result_path, started))

        from ..reopen import change_temp_subdir

        temp_subdir = change_temp_subdir(state or {}) or None
        if interactive:
            result = tool.run_interactive(
                prompt=prompt,
                cwd=str(agent_cwd),
                completion_check=confirmed,
                node_id=node_cfg.node_id,
                prompt_dir=str(docs_dir),
                temp_subdir=temp_subdir,
                model=effective_model or None,
            )
            if not confirmed():
                logger.warning("节点 [%s] 交互已结束，但本次角色还未确认", node_cfg.name)
        else:
            result = tool.run(
                prompt=prompt,
                cwd=str(agent_cwd),
                node_id=node_cfg.node_id,
                prompt_dir=str(docs_dir),
                temp_subdir=temp_subdir,
                model=effective_model or None,
            )

        text = _read_confirmed_intent(result_path, started)
        if not text and result.content.strip():
            text = _confirmed_intent_text(result.content)
        if result_path.exists():
            result_path.unlink()

        if not text:
            return {
                "current_node": node_cfg.node_id,
                "intent_approved": False,
                "last_error": result.message or "意图未确认",
            }

        meta = parse_intent_metadata(text)
        branch = meta.git_branch.strip()
        if not branch:
            return {
                "current_node": node_cfg.node_id,
                "intent_approved": False,
                "last_error": "意图未写入 git_branch",
            }
        if not git_base_ready(meta.git_base, meta.involved_repos):
            return {
                "current_node": node_cfg.node_id,
                "intent_approved": False,
                "last_error": "意图未写入 git_base",
            }
        app_root = resolve_app_root(
            self.project_root,
            (state or {}).get("app_root") or self.workflow_config.app_root,
        )
        try:
            ensure_requirement_worktrees(
                app_root=app_root,
                docs_dir=docs_dir,
                involved_repos=list(meta.involved_repos or []),
                git_branch=branch,
                git_base=meta.git_base,
            )
        except WorktreeError as exc:
            return {
                "current_node": node_cfg.node_id,
                "intent_approved": False,
                "last_error": str(exc),
            }
        persist_intent(docs_dir, text)
        logger.info(
            "意图已确认：role=%s repos=%s branch=%s（已落盘 intent/，本地不提交）",
            meta.delivery_role,
            meta.involved_repos,
            branch,
        )
        updates: dict = {
            "current_node": node_cfg.node_id,
            "completed_nodes": [node_cfg.node_id],
            "delivery_role": meta.delivery_role,
            "delivery_blocks": list(meta.delivery_blocks or []),
            "role_basis": meta.role_basis,
            "involved_repos": list(meta.involved_repos or []),
            "git_branch": branch,
            "git_base": meta.git_base,
            "intent_approved": True,
            "last_error": None,
        }
        if str((state or {}).get("run_mode") or "") == "reopen":
            from ..reopen import (
                approval_state_keys_after_intent,
                reset_unreviewed_role_approvals,
            )

            change_ref = ""
            refs = self._change_review_refs(state or {})
            if refs:
                change_ref = refs[0]
            touched = reset_unreviewed_role_approvals(
                docs_dir, meta.delivery_role, change_ref
            )
            if touched:
                for key in approval_state_keys_after_intent():
                    updates[key] = False
        return updates

    def _build_completion_check(
        self,
        node_id: str,
        docs_dir: Path,
        state: DevWorkflowState,
        output_path: Path,
    ):
        if node_id in _PHASE_NODE_IDS:
            if node_id == "plan_session":
                return lambda: plan_session_complete(docs_dir, state)
            if node_id == "split_tasks":
                return lambda: split_tasks_complete(docs_dir, state)
            return lambda: phase_complete(docs_dir, node_id, state)
        return lambda: _node_output_complete(node_id, output_path)

    def _finalize_interactive_outputs(
        self,
        docs_dir: Path,
        node_cfg: NodeConfig,
        *,
        output_path: Path,
        body_content: str,
        result,
        status: WorkflowStatus,
        state: DevWorkflowState | None = None,
    ) -> None:
        """交互节点：Agent 直接写文件，程序只补 header（若缺失）与状态表。"""
        cfg = get_phase_config(node_cfg.node_id)
        paths: list[Path] = [output_path]
        found = None
        if cfg:
            logical = self._output_logical(
                node_cfg.node_id, state or {}, cfg.final_file
            )
            found = find_output(docs_dir, logical)
            paths = [found] if found is not None else [output_path]

        for path in paths:
            if not path.exists():
                continue
            raw = path.read_text(encoding="utf-8")
            body = self._strip_existing_status(raw)
            if not body.strip():
                continue
            if not body.lstrip().startswith("# "):
                body = self._wrap_output(node_cfg, body, result)
            path.write_text(upsert_workflow_status(body, status), encoding="utf-8")

        if (
            cfg
            and found is None
            and not output_path.exists()
            and body_content.strip()
            and _can_create_output(node_cfg.output_file, output_path)
        ):
            wrapped = self._wrap_output(
                node_cfg, self._strip_existing_status(body_content), result
            )
            output_path.write_text(upsert_workflow_status(wrapped, status), encoding="utf-8")

    def write_workflow_status_for_file(
        self,
        docs_dir: Path,
        output_file: str,
        node_id: str,
        state: DevWorkflowState,
        *,
        success: bool = True,
    ) -> None:
        path = docs_dir / output_file
        if not path.exists():
            return
        content = path.read_text(encoding="utf-8")
        status = self._build_workflow_status(node_id, state, docs_dir, success=success)
        path.write_text(upsert_workflow_status(content, status), encoding="utf-8")

    def _build_workflow_status(
        self,
        node_id: str,
        state: DevWorkflowState,
        docs_dir: Path,
        *,
        success: bool,
    ) -> WorkflowStatus:
        pending = int(state.get("clarification_pending_count") or 0)
        all_resolved = bool(state.get("clarification_resolved", pending == 0))
        auto_mode = bool(state.get("auto"))

        phase_labels = {
            "analyze_requirements": "requirements",
            "identify_intent": "intent",
            "design_test_cases": "test_cases",
            "plan_session": "plan",
            "split_tasks": "tasks",
            "implement_code": "implement",
            "verify_tests": "verify",
            "ai_review": "ai_review",
            "commit_code": "commit",
        }
        phase = phase_labels.get(node_id, node_id)
        next_node = ""

        if node_id == "plan_session":
            ready = plan_session_complete(docs_dir, state)
            next_node = "split_tasks" if ready else "plan_session"
        elif node_id == "split_tasks":
            ready = split_tasks_complete(docs_dir, state)
            next_node = "implement_code" if ready else "split_tasks"
        elif node_id in PHASE_CONFIGS:
            cfg = PHASE_CONFIGS[node_id]
            if cfg.requires_approval:
                ready = phase_complete(docs_dir, node_id, state)
            else:
                ready = phase_content_ready(docs_dir, node_id, state)
            next_node = cfg.next_node if ready else node_id

        if auto_mode and node_id == "analyze_requirements" and phase_complete(
            docs_dir, "analyze_requirements", state
        ):
            next_node = "identify_intent"

        test_passed = None
        if node_id == "verify_tests":
            test_passed = bool(state.get("test_passed"))

        return WorkflowStatus(
            node=node_id,
            status="completed" if success else "failed",
            next_node=next_node,
            phase=phase,
            pending_count=pending,
            all_resolved=all_resolved,
            updated_at=datetime.now().isoformat(timespec="seconds"),
            test_passed=test_passed,
        )

    @staticmethod
    def _strip_existing_status(content: str) -> str:
        return without_workflow_status(content)

    def _resolve_docs_dir(self, state: DevWorkflowState) -> Path:
        docs_dir = state.get("docs_dir") or self.workflow_config.docs_dir
        app_root = resolve_app_root(
            self.project_root,
            state.get("app_root") or self.workflow_config.app_root,
        )
        return resolve_docs_path(
            resolve_project_docs_dir(app_root, self.workflow_config.project_docs_dir),
            docs_dir,
        )

    def _agent_cwd(self, node_id: str) -> Path:
        """这些节点在启动终端所在的业务项目根执行；其余在编排引擎根目录。"""
        if node_id in _APP_ROOT_NODES:
            return self.app_root
        return self.project_root

    def adopt_existing_output(self, node_id: str, state: DevWorkflowState) -> DevWorkflowState:
        """subagent 已经把文件写好时，补审批解析和 Workflow 状态，不再起 CLI。"""
        node_cfg = self.workflow_config.nodes[node_id]
        docs_dir = self._resolve_docs_dir(state)
        output_path = write_output_path(
            docs_dir, node_cfg.output_file, str(state.get("delivery_role") or "")
        )
        ready = phase_content_ready(docs_dir, node_id, state)
        if node_id == "design_test_cases":
            # reopen 旧用例未对照本 change 前不算就绪，禁止在此盖 reviewed_changes
            ready = design_test_cases_ready(docs_dir, state)
        if not ready:
            return {"last_error": f"{node_id} 产出未就绪（{output_path}）"}

        content = output_path.read_text(encoding="utf-8")
        app_root = resolve_app_root(
            self.project_root,
            state.get("app_root") or self.workflow_config.app_root,
        )
        rel = path_for_state(output_path, app_root)
        updates: DevWorkflowState = {
            "current_node": node_id,
            "node_outputs": {node_id: rel},
            "completed_nodes": [node_id],
        }
        updates.update(self._parse_node_outputs(node_id, content, docs_dir, state, output_path))
        merged = {**state, **updates}
        status = self._build_workflow_status(
            node_id, merged, docs_dir, success=True
        )
        result = AIToolResult(
            content=content,
            tool_name=node_cfg.tool,
            success=True,
            message="subagent 已写入",
        )
        self._finalize_headless_outputs(
            docs_dir,
            node_cfg,
            output_path=output_path,
            body_content=content,
            result=result,
            status=status,
            state=merged,
        )
        self._stamp_change_reviewed_outputs(
            node_id, docs_dir, merged, output_path
        )
        return updates

    @staticmethod
    def _change_review_refs(state: DevWorkflowState) -> list[str]:
        from ..reopen import change_doc_ref

        change_file = str(
            (state.get("node_outputs") or {}).get("change_file") or ""
        )
        ver = str(state.get("change_version") or "").strip()
        change_name = Path(change_file).name if change_file else ""
        if change_name:
            return [change_doc_ref(change_name)]
        if ver:
            return [change_doc_ref(ver)]
        return []

    def _stamp_change_reviewed_outputs(
        self,
        node_id: str,
        docs_dir: Path,
        state: DevWorkflowState,
        output_path: Path | None = None,
    ) -> None:
        """把本轮 change 写入节点 md 的 reopen_impact.reviewed_changes。"""
        review_refs = self._change_review_refs(state)
        if not review_refs:
            return
        from ..reopen import write_reviewed_changes

        role = str(state.get("delivery_role") or "")
        role_arg = role if role and role != "unknown" else None
        paths: list[Path] = []
        cfg = get_phase_config(node_id)
        if cfg:
            logical = self._output_logical(node_id, state, cfg.final_file)
            found = find_output(docs_dir, logical, role_arg)
            if found is not None and found.is_file():
                paths.append(found)
        if output_path is not None and output_path.is_file() and output_path not in paths:
            paths.append(output_path)
        for path in paths:
            write_reviewed_changes(path, review_refs)
        # 用例 reviewed_changes 只由 design_test_cases 采纳/定稿写入；
        # 禁止 split_tasks 顺带盖戳，否则 reopen 会把未对照变更的旧用例当成已复核。

    def _testcase_delegation_block(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_dir(state)
        from ..reopen import change_temp_subdir

        temp_subdir = change_temp_subdir(state) or None
        # 与主提示词一致：路径相对提示词所在目录（temp-prompts 或 temp-prompts/change-vN）
        anchor = temp_prompts_anchor(docs_dir, temp_subdir=temp_subdir)
        agent_cwd = self._agent_cwd("design_test_cases")
        output_path = write_output_path(
            docs_dir, "02-test-cases.md", str(state.get("delivery_role") or "")
        )
        output_label = _prompt_rel_path(output_path, anchor)
        # reopen 且已有用例、尚未复核本 change：不能 ready_note，须拉起带 inject 的 subagent
        if design_test_cases_ready(docs_dir, state):
            return testcase_ready_note(output_label)

        tool_name = self.workflow_config.nodes["split_tasks"].tool
        test_prompt = self._render_node_prompt("design_test_cases", state)
        prompt_file = save_node_prompt(
            test_prompt,
            str(agent_cwd),
            node_id="design_test_cases",
            prompt_dir=str(docs_dir),
            temp_subdir=temp_subdir,
        )
        prompt_rel = _prompt_rel_path(prompt_file, Path(agent_cwd))
        reopen_ref = ""
        if str(state.get("run_mode") or "").strip().lower() == "reopen":
            refs = self._change_review_refs(state)
            reopen_ref = refs[0] if refs else ""
        return testcase_delegation(
            tool_name,
            prompt_file,
            output_label,
            prompt_display=prompt_rel,
            reopen_change_ref=reopen_ref,
        )

    def _render_node_prompt(self, node_id: str, state: DevWorkflowState) -> str:
        node_cfg = self.workflow_config.nodes[node_id]
        docs_dir = self._resolve_docs_dir(state)
        auto = bool(state.get("auto"))
        from ..reopen import reopen_applies_to_node

        reopen = reopen_applies_to_node(state, docs_dir, node_id)
        template = self._load_prompt(node_cfg.resolve_prompt_file(auto))
        context = self._build_context(node_cfg, state, docs_dir)
        prompt = self._render_prompt(template, context)
        if reopen:
            prompt = self._with_reopen_inject(prompt, context, node_id)
            # 与 run_node 一致：reopen 不叠断点续跑注入
            return prompt
        resume_hint = resolve_phase_resume(docs_dir, node_id, state)
        if resume_hint and resume_hint.stage != "fresh":
            prompt = insert_resume_inject(prompt, resume_hint.inject_markdown)
        return prompt

    def _with_reopen_inject(
        self, prompt: str, context: dict[str, str], node_id: str
    ) -> str:
        """reopen：在普通/auto 提示词前注入片段；门禁句按节点填，计划不含「直接过门禁」。"""
        from ..reopen import reopen_gate_prompt_fields, reopen_inject_path

        merged = {**context, **reopen_gate_prompt_fields(node_id)}
        template = self._load_prompt(reopen_inject_path())
        inject = self._render_prompt(template, merged)
        # 门禁句里可能再带 {{final_output_path}} 一类占位，再渲染一遍
        inject = self._render_prompt(inject, merged)
        # inject 末尾已含「以下是本节点常规阶段提示词」过渡段，直接拼接原提示词
        return inject.rstrip() + "\n\n" + prompt.lstrip()

    @staticmethod
    def _output_logical(node_id: str, state: DevWorkflowState, fallback: str) -> str:
        if node_id == "analyze_requirements":
            return requirements_logical_name(state)
        return fallback

    def _load_prompt(self, prompt_file: str) -> str:
        path = self.project_root / prompt_file
        if not path.exists():
            path = self.prompts_dir / Path(prompt_file).name
        if not path.exists():
            raise FileNotFoundError(f"Prompt file not found: {prompt_file}")
        return path.read_text(encoding="utf-8")

    def _build_context(
        self, node_cfg: NodeConfig, state: DevWorkflowState, docs_dir: Path
    ) -> dict[str, str]:
        role = str(state.get("delivery_role") or "")
        app_root_setting = state.get("app_root") or self.workflow_config.app_root
        app_root = resolve_app_root(self.project_root, app_root_setting)
        project_docs = resolve_project_docs_dir(
            app_root,
            self.workflow_config.project_docs_dir,
        )
        # 文档路径相对「本提示词所在目录」，Agent 按提示词文件目录解析，勿按 cwd
        from ..reopen import change_temp_subdir

        cfg = get_phase_config(node_cfg.node_id)
        temp_subdir = change_temp_subdir(state) or None
        anchor_dir = temp_prompts_anchor(docs_dir, temp_subdir=temp_subdir)
        anchor_dir.mkdir(parents=True, exist_ok=True)

        def docs_rel(path: Path | str) -> str:
            return _prompt_rel_path(path, anchor_dir)

        def hint(logical: str, role_name: str | None = None) -> str:
            raw = output_hint(docs_dir, logical, role_name if role_name is not None else role)
            # output_hint 角色未定时可能是「a、b、c」多个候选
            return "、".join(docs_rel(part) for part in raw.split("、") if part.strip())

        original_req = docs_dir / "00-requirement.md"
        if original_req.is_file():
            requirement_ref = f"`{docs_rel(original_req)}`"
        else:
            requirement_ref = state.get("requirement", "")

        context: dict[str, str] = {
            "requirement": requirement_ref,
            "project_root": str(self.project_root),
            "app_root": str(app_root),
            # 相对本提示词文件所在目录（temp-prompts/ 或 temp-prompts/change-vN/）
            "project_docs_dir": docs_rel(project_docs),
            "docs_dir": docs_rel(docs_dir),
            "output_path": hint(node_cfg.output_file),
            "node_output_path": hint(node_cfg.output_file),
            "output_plan": hint("02-plan.md"),
            "output_test_cases": hint("02-test-cases.md"),
            "output_tasks": hint("03-tasks.md"),
            "output_implementation": hint("04-implementation.md"),
            "output_test_report": hint("05-test-report.md"),
            "output_ai_review": hint("06-ai-review.md"),
            "output_commit": hint("07-commit.md"),
            "git_branch": str(state.get("git_branch") or ""),
            "git_base": format_git_base(state.get("git_base") or ""),
            "requirement_slug": str(state.get("requirement_slug") or docs_dir.name),
            "requirement_type": str(state.get("requirement_type") or ""),
            "role_scope": format_role_scope(
                role,
                list(state.get("delivery_blocks") or []),
                str(state.get("role_basis") or ""),
            ),
        }

        req_logical = requirements_logical_name(state)
        if cfg:
            final_logical = (
                req_logical
                if node_cfg.node_id == "analyze_requirements"
                else cfg.final_file
            )
            context["final_output_path"] = hint(final_logical)
        else:
            context["final_output_path"] = docs_rel(
                docs_dir / "requirements" / req_logical
            )
        context["intent_result_path"] = docs_rel(_intent_result_path(docs_dir))
        context["requirements_doc"] = req_logical
        context["baseline_requirements_doc"] = hint("01-requirements.md")
        context["run_mode"] = str(state.get("run_mode") or "initial")
        context["change_version"] = str(state.get("change_version") or "")
        change_outputs = state.get("node_outputs") or {}
        change_file_state = str(change_outputs.get("change_file") or "").strip()
        ver = str(state.get("change_version") or "v1")
        if not ver.startswith("v"):
            ver = f"v{ver}"
        if change_file_state:
            change_path = Path(change_file_state)
            if not change_path.is_absolute():
                change_path = (
                    resolve_project_docs_dir(
                        app_root, self.workflow_config.project_docs_dir
                    )
                    / change_file_state
                )
        else:
            change_path = docs_dir / "changes" / f"change-{ver}.md"
        context["change_doc"] = f"`{docs_rel(change_path)}`"
        meta_extra = state.get("requirement_metadata") or {}
        context["primary_layer"] = str(
            meta_extra.get("primary_layer")
            or state.get("primary_layer")
            or "mixed"
        )
        details = state.get("change_details") or []
        if details:
            from ..reopen import ChangeDetail

            detail_objs: list[ChangeDetail] = []
            for item in details:
                if isinstance(item, str):
                    text = item.strip()
                    if text:
                        detail_objs.append(ChangeDetail(summary=text))
                    continue
                if not isinstance(item, dict):
                    continue
                detail_objs.append(
                    ChangeDetail(
                        id=str(item.get("id") or "").strip(),
                        summary=str(
                            item.get("summary")
                            or item.get("detail")
                            or item.get("desc")
                            or ""
                        ).strip(),
                        locate_hint=str(item.get("locate_hint") or "").strip(),
                        anchor=str(item.get("anchor") or "").strip(),
                    )
                )
            # 无 id 时只输出白话摘要，不要编造 "?"
            from ..reopen import ReopenTarget

            stub = ReopenTarget(
                path=change_path,
                version=ver,
                logical_name=change_path.name,
                run_mode="reopen",
                change_details=detail_objs,
            )
            text = stub.change_details_text()
            context["change_details"] = text
            context["change_details_text"] = text
        else:
            context["change_details"] = "（无）"
            context["change_details_text"] = "（无）"

        if str(state.get("run_mode") or "") == "reopen":
            from ..reopen import load_upstream_reopen_impact

            context["upstream_reopen_impact"] = load_upstream_reopen_impact(
                docs_dir, node_cfg.node_id, state
            )
        else:
            context["upstream_reopen_impact"] = ""

        for inp in node_cfg.inputs:
            if inp.kind == "state":
                context[inp.key] = self._format_state_value(state.get(inp.key), inp.key)
            elif inp.kind == "doc":
                doc_key = inp.key
                if doc_key == "01-requirements.md" and str(state.get("run_mode") or "") == "reopen":
                    doc_key = req_logical
                doc_path = resolve_doc_path(docs_dir, doc_key, role)
                doc_ref = _format_doc_ref(doc_path, anchor_dir)
                slug = inp.key.replace(".md", "").replace("-", "_")
                context[slug] = doc_ref
                context[f"doc_{inp.key}"] = doc_ref
                if doc_key != inp.key:
                    context[f"doc_{doc_key}"] = doc_ref

        if state.get("requirement_type") or state.get("run_mode"):
            meta = RequirementMetadata(
                requirement_type=state.get("requirement_type", "unknown"),
                requirement_summary=state.get("requirement_summary", ""),
                change_scope=state.get("change_scope", ""),
                affected_modules=state.get("affected_modules", []),
                compatibility_risk=state.get("compatibility_risk", "unknown"),
                needs_clarification=bool(
                    (state.get("requirement_metadata") or {}).get("needs_clarification")
                ),
                open_questions_count=int(
                    (state.get("requirement_metadata") or {}).get("open_questions_count", 0)
                ),
                judgment_basis=(state.get("requirement_metadata") or {}).get(
                    "judgment_basis", ""
                ),
                run_mode=str(state.get("run_mode") or "initial"),
                change_version=str(state.get("change_version") or ""),
                change_details=list(state.get("change_details") or []),
            )
            context.update(meta.to_context())

        context.update(
            _intent_and_repo_context(
                state,
                docs_dir=docs_dir,
                app_root=app_root,
                anchor_dir=anchor_dir,
            )
        )
        involved_repos = state.get("involved_repos")
        metadata_present = involved_repos is not None
        references = materialize_rule_references(
            docs_dir,
            project_docs,
            list(node_cfg.extend_rules),
            involved_repos=list(involved_repos or []),
            restrict_to_involved=restrict_rules_to_involved(
                node_cfg.node_id, metadata_present
            ),
            temp_subdir=temp_subdir,
        )
        context["ai_rules"] = build_ai_rules_prompt(
            references,
            mode=rule_catalog_mode(node_cfg.node_id, metadata_present),
            involved_repos=list(involved_repos or []),
            project_docs_dir=docs_rel(project_docs),
        )

        context["recommendation_threshold"] = str(
            node_cfg.recommendation_threshold
        )

        context["suggestion_confidence_rules"] = build_suggestion_confidence_prompt(
            self.workflow_config.suggestion_confidence_rules,
            node_cfg.node_id,
        )
        context["plain_language_hard_gate"] = self._load_prompt(
            "prompts/plain_language_hard_gate.md"
        )
        context["requirement_summary_path"] = docs_rel(docs_dir / "summary.md")
        revision = self._load_prompt("prompts/extend_rule_revision.md")
        context["extend_rule_revision"] = self._render_prompt(revision, context)
        if node_cfg.node_id == "split_tasks":
            context["subagent_delegation"] = self._testcase_delegation_block(state)

        return context

    @staticmethod
    def _format_state_value(value, key: str = "") -> str:
        if value is None:
            return ""
        if isinstance(value, list):
            if value and isinstance(value[0], dict):
                if key == "clarification_questions":
                    lines = []
                    for raw in value:
                        if raw.get("status") == "resolved":
                            continue
                        qid = raw.get("id", "")
                        question = raw.get("question", "")
                        lines.append(f"- [{qid}] {question}")
                        if raw.get("as_is"):
                            lines.append(f"  - 现状(AS-IS)：{raw['as_is']}")
                        if raw.get("why_it_matters"):
                            lines.append(f"  - 原因：{raw['why_it_matters']}")
                        if raw.get("suggestion"):
                            lines.append(f"  - 建议（含做完后效果）：{raw['suggestion']}")
                        if raw.get("suggestion_reason"):
                            lines.append(f"  - 推荐原因：{raw['suggestion_reason']}")
                        conf = raw.get("suggestion_confidence")
                        if conf is not None and str(conf).strip() != "":
                            lines.append(f"  - 推荐把握：{conf}")
                    return "\n".join(lines) if lines else "（无待澄清项）"
                return "\n".join(
                    f"- [{raw.get('id', '?')}] {raw.get('question', raw)}" for raw in value
                )
            return "\n".join(f"- {item}" for item in value)
        if isinstance(value, dict):
            return "\n".join(f"- {k}: {v}" for k, v in value.items())
        return str(value)

    @staticmethod
    def _render_prompt(template: str, context: dict[str, str]) -> str:
        rendered = template
        for key, value in context.items():
            rendered = rendered.replace(f"{{{{{key}}}}}", value)
        return rendered

    @staticmethod
    def _wrap_output(node_cfg: NodeConfig, content: str, result) -> str:
        header = (
            f"# {node_cfg.name}\n\n"
            f"> 节点 ID: `{node_cfg.node_id}`\n"
            f"> AI 工具: `{node_cfg.tool}`"
            + (f" model=`{node_cfg.model}`" if node_cfg.model else "")
            + "\n"
            f"> 模式: `{node_cfg.mode}`\n"
            f"> 生成时间: {datetime.now().isoformat(timespec='seconds')}\n"
            f"> 执行状态: {'成功' if result.success else '需人工介入'}\n"
        )
        if result.message:
            header += f"> 备注: {result.message}\n"
        header += "\n---\n\n"
        return header + content

def _prompt_rel_path(path: Path | str, base: Path) -> str:
    """相对当前文档所在目录（可含 ..），例如 ../requirements/01-requirements.md。"""
    target = Path(path).expanduser().resolve()
    root = base.expanduser().resolve()
    return os.path.relpath(str(target), str(root)).replace("\\", "/")


def _format_doc_ref(doc_path: Path, base: Path) -> str:
    """已有文档只给相对当前产出目录的路径，不内嵌正文；不存在则标明。"""
    if not doc_path.is_file():
        return "（尚无此文件）"
    return f"`{_prompt_rel_path(doc_path, base)}`"


def _intent_result_path(docs_dir: Path) -> Path:
    return docs_dir / "temp-prompts" / "identify_intent.result.md"


def _intent_and_repo_context(
    state: DevWorkflowState,
    *,
    docs_dir: Path,
    app_root: Path,
    anchor_dir: Path,
) -> dict[str, str]:
    """计划提示词用的已确认分支、原始仓库和工作树路径。分支名不由引擎推荐。"""
    repos = state.get("involved_repos")
    if repos is None:
        repos_text = "（尚未确认）"
        repos_yaml = "  []"
    elif not repos:
        repos_text = "（无）"
        repos_yaml = "  []"
    else:
        repos_text = "、".join(str(item) for item in repos)
        repos_yaml = "\n".join(f"  - {item}" for item in repos)

    branch = str(state.get("git_branch") or "").strip()
    git_base = state.get("git_base") or ""
    base = format_git_base(git_base)
    if repos and branch:
        try:
            targets = planned_code_dirs(
                app_root=app_root,
                docs_dir=docs_dir,
                involved_repos=list(repos),
                git_branch=branch,
                git_base=git_base,
            )
        except WorktreeError:
            slug = docs_dir.name
            targets = [
                app_root / "worktree" / slug / (Path(str(item).replace("\\", "/")).name or "repo")
                for item in repos
            ]
        worktrees_text = "、".join(_prompt_rel_path(path, anchor_dir) for path in targets) or "（无）"
    elif repos is None:
        worktrees_text = "（意图确认后，引擎在业务根 worktree/<需求名>/ 下为各仓库平铺工作树）"
    else:
        worktrees_text = "（无）"

    return {
        "involved_repos_text": repos_text,
        "involved_repos_yaml": repos_yaml,
        "involved_worktrees_text": worktrees_text,
        "git_branch": branch,
        "git_base": base,
        "git_base_yaml": git_base_yaml_value(git_base) if branch else "",
    }


def _confirmed_intent_text(content: str) -> str:
    if not parse_intent_approval(content).is_approved:
        return ""
    meta = parse_intent_metadata(content)
    if meta.delivery_role not in ("backend", "frontend", "both"):
        return ""
    if meta.involved_repos is None:
        return ""
    if not meta.git_branch.strip():
        return ""
    if not git_base_ready(meta.git_base, meta.involved_repos):
        return ""
    return content


def _read_confirmed_intent(path: Path, started: float) -> str:
    if not path.is_file():
        return ""
    if path.stat().st_mtime + 1 < started:
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return ""
    return _confirmed_intent_text(text)


def _can_create_output(logical: str, path: Path) -> bool:
    """角色文件必须带后缀。角色还没定时，不要另写一份不带后缀的文件。"""
    if logical not in ROLE_SCOPED_OUTPUTS:
        return True
    return role_from_filename(path.name) is not None


def _node_output_complete(node_id: str, output_path: Path, *, min_chars: int = 120) -> bool:
    if not output_path.exists():
        return False
    content = output_path.read_text(encoding="utf-8")
    body = content.split("## Workflow 状态", 1)[0].strip()
    if node_id == "verify_tests":
        return verify_report_ready(body)
    if len(body) < min_chars:
        return False
    return True
