"""LangGraph workflow 编排 — 节点与边在代码中固定定义。"""

import logging
from pathlib import Path

from langgraph.graph import END, StateGraph

from .config_loader import load_workflow_config
from .nodes.node_runner import NodeRunner
from .phase_gate import (
    design_test_cases_ready,
    phase_complete,
    phase_content_ready,
    plan_session_complete,
    requirements_complete,
    split_tasks_complete,
)
from .worktree import WorktreeError, ensure_requirement_worktrees, remove_requirement_worktrees
from .requirement_dir import (
    path_for_state,
    resolve_app_root,
    resolve_project_docs_dir,
    resolve_docs_path,
    resolve_requirement_docs_dir,
    save_original_requirement,
)
from .reopen import (
    approval_state_keys_after_intent,
    change_doc_ref,
    reset_requirements_if_unreviewed,
    reset_unreviewed_role_approvals,
    resolve_reopen_start,
    resolve_reopen_target,
    update_change_progress,
)
from .router import (
    clear_intent_cache,
    determine_start_node,
    is_workflow_complete,
    load_cached_intent,
    restore_state_from_docs,
    resume_node,
)
from .state import DevWorkflowState

logger = logging.getLogger(__name__)

class DevWorkflow:
    def __init__(self, project_root: Path, config_path: Path | None = None):
        self.project_root = project_root.resolve()
        self.config_path = config_path or (self.project_root / "config" / "workflow.yaml")
        self.workflow_config = load_workflow_config(self.config_path)
        self.node_runner = NodeRunner(self.workflow_config, self.project_root)
        self._graph = self._build_graph()

    def route_next(self, state: DevWorkflowState) -> DevWorkflowState:
        start = state.get("resume_from_node") or "analyze_requirements"
        logger.info("启动路由 → 从节点 %s 开始", start)
        return {"current_node": "route_next"}

    def analyze_requirements(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("analyze_requirements", state)

    def identify_intent(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("identify_intent", state)

    def plan_session(self, state: DevWorkflowState) -> DevWorkflowState:
        """一次交互会话写计划并完成澄清。用例改在 split_tasks 由后台 subagent 写。"""
        docs_dir = self._resolve_docs_path(state)
        # reopen：必须进节点做差异判定，不能因旧 approved 整段跳过
        if str(state.get("run_mode") or "") != "reopen" and plan_session_complete(
            docs_dir, state
        ):
            logger.info("计划已确认，跳过计划会话")
            return {"current_node": "plan_session"}

        return self.node_runner.run_node("plan_session", state)

    @staticmethod
    def _merge_branch_updates(
        base: DevWorkflowState, branch: DevWorkflowState
    ) -> DevWorkflowState:
        result = dict(base)
        for key, value in branch.items():
            if key in ("node_outputs", "requirement_metadata") and isinstance(value, dict):
                existing = dict(result.get(key) or {})
                existing.update(value)
                result[key] = existing
            elif key == "completed_nodes" and isinstance(value, list):
                existing = list(result.get("completed_nodes") or [])
                existing.extend(value)
                result["completed_nodes"] = existing
            else:
                result[key] = value
        return result

    def split_tasks(self, state: DevWorkflowState) -> DevWorkflowState:
        """拆任务；用例由该工具自己的后台 subagent 并行写。"""
        docs_dir = self._resolve_docs_path(state)
        if str(state.get("run_mode") or "") != "reopen" and split_tasks_complete(
            docs_dir, state
        ):
            logger.info("任务已确认且用例已就绪，跳过任务拆分")
            return {"current_node": "split_tasks"}

        merged = self.node_runner.run_node("split_tasks", state)
        errors: list[str] = []
        if merged.get("last_error"):
            errors.append(str(merged["last_error"]))

        adopted = self.node_runner.adopt_existing_output(
            "design_test_cases", {**state, **merged}
        )
        if adopted.get("last_error") and design_test_cases_ready(
            docs_dir, {**state, **merged}
        ):
            adopted = {k: v for k, v in adopted.items() if k != "last_error"}
        merged = self._merge_branch_updates(merged, adopted)

        if not design_test_cases_ready(docs_dir, {**state, **merged}):
            errors.append("design_test_cases 产出未就绪")
        if errors:
            merged["last_error"] = "; ".join(dict.fromkeys(errors))
        elif "last_error" in merged:
            merged["last_error"] = None
        merged["current_node"] = "split_tasks"
        return merged

    def implement_code(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("implement_code", state)

    def verify_tests(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("verify_tests", state)

    def ai_review(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("ai_review", state)

    def commit_code(self, state: DevWorkflowState) -> DevWorkflowState:
        return self.node_runner.run_node("commit_code", state)

    def _route_from_start(self, state: DevWorkflowState) -> str:
        return state.get("resume_from_node") or "analyze_requirements"

    def _route_after_analyze(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if not requirements_complete(docs_dir, state):
            return END
        # reopen：有 intent 缓存则跳过识别，直接 plan；无缓存则走 identify_intent
        if str(state.get("run_mode") or "") == "reopen":
            role = str(state.get("delivery_role") or "")
            if (
                role in ("backend", "frontend", "both")
                and state.get("intent_approved")
                and str(state.get("git_branch") or "").strip()
                and state.get("involved_repos") is not None
            ):
                logger.info("reopen：沿用本地意图缓存 → plan_session")
                return "plan_session"
            logger.info("reopen：无有效意图缓存 → identify_intent")
            return "identify_intent"
        return "identify_intent"

    def _route_after_intent(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        role = str(state.get("delivery_role") or "")
        if role not in ("backend", "frontend", "both") or not state.get("intent_approved"):
            return END
        if not str(state.get("git_branch") or "").strip():
            return END
        if state.get("involved_repos") is None:
            return END
        # reopen：固定从 plan 起逐节点差异判定，不按旧 approved 跳到编码段
        if str(state.get("run_mode") or "") == "reopen":
            logger.info("reopen：意图已确认 → plan_session（逐节点差异）")
            return "plan_session"
        if is_workflow_complete(docs_dir, role=role):
            logger.info("Workflow 已完成（本次角色的 07-commit.md status=completed）")
            return END
        nxt = resume_node(docs_dir, role, auto=bool(state.get("auto")))
        if nxt in ("analyze_requirements", "identify_intent"):
            return END
        return nxt

    def _route_after_plan_session(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if plan_session_complete(docs_dir, state):
            return "split_tasks"
        return END

    def _route_after_split_tasks(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if split_tasks_complete(docs_dir, state):
            return "implement_code"
        return END

    def _route_after_implement_code(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if phase_complete(docs_dir, "implement_code", state):
            return "verify_tests"
        return END

    def _route_after_verify_tests(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if phase_complete(docs_dir, "verify_tests", state):
            return "ai_review"
        return END

    def _route_after_ai_review(self, state: DevWorkflowState) -> str:
        docs_dir = self._resolve_docs_path(state)
        if phase_complete(docs_dir, "ai_review", state):
            return "commit_code"
        return END

    def _route_after_commit_code(self, state: DevWorkflowState) -> str:
        # 定稿与否都结束本次图；未定稿续跑会回到 commit_code
        return END

    def _resolve_app_root(self, state: DevWorkflowState | None = None) -> Path:
        if state and state.get("app_root"):
            return resolve_app_root(self.project_root, state["app_root"])
        return resolve_app_root(self.project_root, self.workflow_config.app_root)

    def _content_base(self, state: DevWorkflowState | None = None) -> Path:
        return resolve_project_docs_dir(
            self._resolve_app_root(state),
            self.workflow_config.project_docs_dir,
        )

    def _resolve_docs_path(self, state: DevWorkflowState) -> Path:
        docs_dir = state.get("docs_dir") or self.workflow_config.docs_dir
        return resolve_docs_path(self._content_base(state), docs_dir)

    def _build_graph(self):
        workflow = StateGraph(DevWorkflowState)

        workflow.add_node("route_next", self.route_next)
        workflow.add_node("analyze_requirements", self.analyze_requirements)
        workflow.add_node("identify_intent", self.identify_intent)
        workflow.add_node("plan_session", self.plan_session)
        workflow.add_node("split_tasks", self.split_tasks)
        workflow.add_node("implement_code", self.implement_code)
        workflow.add_node("verify_tests", self.verify_tests)
        workflow.add_node("ai_review", self.ai_review)
        workflow.add_node("commit_code", self.commit_code)

        workflow.set_entry_point("route_next")
        workflow.add_conditional_edges(
            "route_next",
            self._route_from_start,
            {
                "analyze_requirements": "analyze_requirements",
                "identify_intent": "identify_intent",
                "plan_session": "plan_session",
                "split_tasks": "split_tasks",
                "implement_code": "implement_code",
                "verify_tests": "verify_tests",
                "ai_review": "ai_review",
                "commit_code": "commit_code",
            },
        )
        workflow.add_conditional_edges(
            "analyze_requirements",
            self._route_after_analyze,
            {
                "identify_intent": "identify_intent",
                "plan_session": "plan_session",
                "split_tasks": "split_tasks",
                "implement_code": "implement_code",
                "verify_tests": "verify_tests",
                "ai_review": "ai_review",
                "commit_code": "commit_code",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "identify_intent",
            self._route_after_intent,
            {
                "plan_session": "plan_session",
                "split_tasks": "split_tasks",
                "implement_code": "implement_code",
                "verify_tests": "verify_tests",
                "ai_review": "ai_review",
                "commit_code": "commit_code",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "plan_session",
            self._route_after_plan_session,
            {
                "split_tasks": "split_tasks",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "split_tasks",
            self._route_after_split_tasks,
            {
                "implement_code": "implement_code",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "implement_code",
            self._route_after_implement_code,
            {
                "verify_tests": "verify_tests",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "verify_tests",
            self._route_after_verify_tests,
            {
                "ai_review": "ai_review",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "ai_review",
            self._route_after_ai_review,
            {
                "commit_code": "commit_code",
                END: END,
            },
        )
        workflow.add_conditional_edges(
            "commit_code",
            self._route_after_commit_code,
            {END: END},
        )

        return workflow.compile()

    @property
    def graph(self):
        return self._graph

    def run(
        self,
        requirement: str,
        docs_dir: str | None = None,
        *,
        name: str | None = None,
        source_file: Path | None = None,
        auto: bool = False,
        fresh: bool = False,
        reopen: bool = False,
    ) -> DevWorkflowState:
        if fresh and reopen:
            raise ValueError("--fresh 与 reopen 互斥")

        app_root = self._resolve_app_root()
        resolved_docs_dir, requirement_slug = resolve_requirement_docs_dir(
            app_root,
            requirement,
            docs_dir=docs_dir,
            name=name,
            source_file=source_file,
            project_docs_dir=self.workflow_config.project_docs_dir,
        )
        docs_path = resolve_docs_path(self._content_base(), resolved_docs_dir)

        if fresh and docs_path.exists():
            try:
                remove_requirement_worktrees(app_root=app_root, docs_dir=docs_path)
            except WorktreeError as exc:
                raise SystemExit(f"错误: {exc}") from exc
            for path in docs_path.rglob("*.md"):
                if path.name == "00-requirement.md":
                    continue
                path.unlink()
            clear_intent_cache(docs_path)

        reopen_target = None
        reopen_plan = None
        requirements_reset = False
        role_reset = False
        if reopen:
            reopen_target = resolve_reopen_target(docs_path)
            requirement = reopen_target.path.read_text(encoding="utf-8")
            original_path = docs_path / "00-requirement.md"
            if not original_path.is_file():
                raise ValueError(
                    f"reopen 需要已有 {original_path.name}（首轮原始需求），目录: {docs_path}"
                )
        else:
            original_path = save_original_requirement(docs_path, requirement)
        cached = None if fresh else load_cached_intent(docs_path)
        cached_role = str(cached["delivery_role"]) if cached else ""

        if reopen:
            reopen_plan = resolve_reopen_start(
                reopen_target,
                docs_path,
                has_intent_cache=cached is not None,
                role=cached_role,
            )
            start_node = reopen_plan.start_node
            logger.info(
                "reopen：%s（fresh=%s, reviewed_through=%s）→ %s",
                reopen_plan.note,
                reopen_plan.fresh,
                reopen_plan.last_node or "-",
                start_node,
            )
            if cached is None and start_node == "analyze_requirements":
                logger.info(
                    "reopen：未找到本地意图缓存，将在需求分析后进入 identify_intent"
                )
        else:
            start_node = determine_start_node(docs_path, auto=auto)

        initial: DevWorkflowState = {
            "requirement": requirement,
            "project_root": str(self.project_root),
            "app_root": str(app_root),
            "docs_dir": resolved_docs_dir,
            "requirement_slug": requirement_slug,
            "resume_from_node": start_node,
            "node_outputs": {
                "original_requirement": path_for_state(original_path, app_root),
            },
            "completed_nodes": [],
            "requirement_type": "",
            "requirement_summary": "",
            "change_scope": "",
            "affected_modules": [],
            "compatibility_risk": "",
            "run_mode": "reopen" if reopen else "initial",
            "change_version": "",
            "change_details": [],
            "requirements_doc": "01-requirements.md",
            "delivery_role": "unknown",
            "delivery_blocks": [],
            "role_basis": "",
            "involved_repos": None,
            "requirement_metadata": {},
            "clarification_questions": [],
            "clarification_resolved": False,
            "clarification_pending_count": 0,
            "clarification_round": 0,
            "user_clarifications": "",
            "auto": auto,
            "requirement_approved": False,
            "intent_approved": False,
            "plan_approved": False,
            "test_cases_approved": False,
            "tasks_approved": False,
            "git_branch": "",
            "git_base": "",
            "test_passed": False,
            "last_error": None,
        }
        if reopen_target is not None and reopen_plan is not None:
            initial.update(
                {
                    "run_mode": "reopen",
                    "change_version": reopen_target.version,
                    "change_details": [d.to_dict() for d in reopen_target.change_details],
                    "requirements_doc": "01-requirements.md",
                    "requirement_type": reopen_target.requirement_type
                    or "existing_change",
                    "requirement_summary": reopen_target.requirement_summary,
                    "change_scope": reopen_target.change_scope,
                    "requirement_metadata": {
                        "primary_layer": reopen_target.primary_layer or "mixed",
                    },
                    "node_outputs": {
                        "original_requirement": path_for_state(original_path, app_root),
                        "change_file": path_for_state(reopen_target.path, app_root),
                    },
                    "resume_from_node": start_node,
                }
            )
            change_ref = change_doc_ref(reopen_target.logical_name)
            # 从需求分析起跑才先动 requirements.md。角色文档等意图结果出来再改。
            requirements_reset = False
            if start_node == "analyze_requirements":
                req_touched = reset_requirements_if_unreviewed(docs_path, change_ref)
                requirements_reset = bool(req_touched)
                if req_touched:
                    logger.info(
                        "reopen 从需求分析起跑：仅 %s approval → pending",
                        ", ".join(Path(p).name for p in req_touched),
                    )
            role_reset = False
            if cached_role in ("backend", "frontend", "both"):
                # 本地意图缓存就是已经结束的识别结果，不必再跑一遍节点
                role_touched = reset_unreviewed_role_approvals(
                    docs_path, cached_role, change_ref
                )
                role_reset = bool(role_touched)
            elif start_node == "analyze_requirements":
                logger.info(
                    "reopen：角色未定，前后端阶段文档等 identify_intent 结束后再按角色打回 pending"
                )
            if reopen_plan.fresh:
                update_change_progress(
                    reopen_target.path,
                    status="in_progress",
                    last_node="",
                    all_docs_updated=False,
                    note=(
                        "reopen started; requirements pending if restarting from analyze; "
                        "role docs reset after intent"
                    ),
                )
            else:
                # 续跑：保留已过节点的 approval / last_node，只标记仍在进行
                update_change_progress(
                    reopen_target.path,
                    status="in_progress",
                    note=f"reopen resume from {start_node} ({reopen_plan.note})",
                )
        if cached:
            try:
                ensure_requirement_worktrees(
                    app_root=app_root,
                    docs_dir=docs_path,
                    involved_repos=list(cached.get("involved_repos") or []),
                    git_branch=str(cached.get("git_branch") or ""),
                    git_base=cached.get("git_base") or "",
                )
            except WorktreeError as exc:
                raise SystemExit(f"错误: {exc}") from exc
            initial.update(
                {
                    "delivery_role": cached_role,
                    "delivery_blocks": list(cached.get("delivery_blocks") or []),
                    "role_basis": str(cached.get("role_basis") or ""),
                    "involved_repos": list(cached.get("involved_repos") or []),
                    "git_branch": str(cached.get("git_branch") or ""),
                    "git_base": cached.get("git_base") or "",
                    "intent_approved": True,
                    "completed_nodes": ["identify_intent"],
                }
            )
        restored = restore_state_from_docs(docs_path, role=cached_role, auto=auto)
        if reopen:
            if requirements_reset:
                restored.pop("requirement_approved", None)
            if role_reset:
                for key in approval_state_keys_after_intent():
                    restored.pop(key, None)
            # 续跑：保留 docs restore 的 approval，方便门禁判断已过阶段
            if reopen_target is not None:
                restored["run_mode"] = "reopen"
                restored["change_version"] = reopen_target.version
                restored["requirements_doc"] = "01-requirements.md"
                restored["change_scope"] = reopen_target.change_scope
                if reopen_target.requirement_type:
                    restored["requirement_type"] = reopen_target.requirement_type
                if reopen_target.change_details:
                    restored["change_details"] = [
                        d.to_dict() for d in reopen_target.change_details
                    ]
        initial.update(restored)
        if reopen:
            initial["run_mode"] = "reopen"
            initial["resume_from_node"] = start_node
        return self._graph.invoke(initial)


def create_graph(project_root: str | Path | None = None):
    root = Path(project_root) if project_root else Path(__file__).parent.parent
    return DevWorkflow(root).graph
