"""需求工作树：在 spec/<需求名>/ 下平铺各涉及仓库，原始目录停在基线分支。"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .parsers.approval_parser import GitBase, git_base_for_repo

logger = logging.getLogger(__name__)

# spec/<需求名>/ 里已有的文档目录，仓库工作树不能占用这些名字。
RESERVED_SPEC_NAMES = frozenset(
    {
        "requirements",
        "changes",
        "intent",
        "plan",
        "task",
        "code",
        "temp-prompts",
    }
)

_GITIGNORE_HEADER = "# 本需求的仓库工作树（本地检出，不提交）"


class WorktreeError(RuntimeError):
    """工作树建不起来或原始目录回不到基线。"""


@dataclass(frozen=True)
class RequirementWorktree:
    involved: str
    name: str
    source: Path
    path: Path
    branch: str
    base: str


def flatten_repo_name(involved: str, app_root: Path) -> str:
    """工作树目录名：involved_repos 最后一段；`.` 用业务根目录名。"""
    text = str(involved or "").strip().replace("\\", "/").strip("/")
    if not text or text == ".":
        name = app_root.resolve().name
    else:
        name = Path(text).name
    if not name or name in {".", ".."}:
        raise WorktreeError(f"无法从涉及仓库路径得到工作树目录名: {involved!r}")
    return name


def worktree_names(involved_repos: list[str], app_root: Path) -> dict[str, str]:
    """involved 路径 → 平铺目录名。重名或撞上文档目录时改用连字符路径。"""
    names: dict[str, str] = {}
    used: dict[str, str] = {}
    for raw in involved_repos:
        involved = str(raw).strip()
        if not involved:
            continue
        name = flatten_repo_name(involved, app_root)
        if name in RESERVED_SPEC_NAMES or name in used:
            dashed = involved.replace("\\", "/").strip("/").replace("/", "-")
            if not dashed or dashed == ".":
                dashed = f"repo-{name}"
            name = dashed
        if name in RESERVED_SPEC_NAMES or name in used:
            raise WorktreeError(
                f"工作树目录名冲突: {involved} → {name}（已占用: {used.get(name, name)}）"
            )
        names[involved] = name
        used[name] = involved
    return names


def ensure_requirement_worktrees(
    *,
    app_root: Path,
    docs_dir: Path,
    involved_repos: list[str],
    git_branch: str,
    git_base: GitBase = "",
) -> list[RequirementWorktree]:
    """为每个涉及仓库准备代码目录。原始仓库停在基线；工作分支与基线不同时建工作树。"""
    branch = (git_branch or "").strip()
    if not branch or branch.startswith("-"):
        raise WorktreeError("工作分支为空或非法，无法准备工作树")
    docs_dir = docs_dir.resolve()
    app_root = app_root.resolve()
    docs_dir.mkdir(parents=True, exist_ok=True)
    names = worktree_names(list(involved_repos or []), app_root)
    prepared: list[RequirementWorktree] = []
    for involved, name in names.items():
        source = _resolve_source_repo(app_root, involved)
        base = resolve_base_branch(source, git_base_for_repo(git_base, involved))
        _ensure_original_on_base(source, base)
        dest = docs_dir / name
        if branch == base:
            prepared.append(
                RequirementWorktree(
                    involved=involved,
                    name=name,
                    source=source,
                    path=source,
                    branch=branch,
                    base=base,
                )
            )
            continue
        _ensure_worktree(source, dest, branch, base)
        prepared.append(
            RequirementWorktree(
                involved=involved,
                name=name,
                source=source,
                path=dest,
                branch=branch,
                base=base,
            )
        )
    _write_worktree_gitignore(docs_dir, [item.name for item in prepared if item.path != item.source])
    if prepared:
        logger.info(
            "工作树已就绪：%s",
            "、".join(f"{item.involved}→{item.path.name}@{item.branch}" for item in prepared),
        )
    return prepared


def remove_requirement_worktrees(docs_dir: Path) -> None:
    """去掉本需求目录下的工作树。--fresh 时调用。"""
    docs_dir = docs_dir.resolve()
    if not docs_dir.is_dir():
        return
    for child in sorted(docs_dir.iterdir()):
        if not child.is_dir() or child.name in RESERVED_SPEC_NAMES:
            continue
        if not _is_linked_worktree(child):
            continue
        source = _worktree_source(child)
        if source is None:
            logger.warning("工作树 %s 找不到主仓库，跳过移除", child)
            continue
        result = _git(source, "worktree", "remove", "--force", str(child))
        if result.returncode != 0:
            raise WorktreeError(
                f"移除工作树失败 {child}: {(result.stderr or result.stdout).strip()}"
            )
        logger.info("已移除工作树 %s", child)


def planned_code_dirs(
    *,
    app_root: Path,
    docs_dir: Path,
    involved_repos: list[str],
    git_branch: str,
    git_base: GitBase = "",
) -> list[Path]:
    """后续节点改代码的目录，顺序与 involved_repos 一致。"""
    app_root = app_root.resolve()
    docs_dir = docs_dir.resolve()
    names = worktree_names(list(involved_repos or []), app_root)
    branch = git_branch.strip()
    paths: list[Path] = []
    for involved, name in names.items():
        source = _resolve_source_repo(app_root, involved)
        base = resolve_base_branch(source, git_base_for_repo(git_base, involved))
        paths.append(source if branch == base else docs_dir / name)
    return paths


def resolve_base_branch(repo: Path, git_base: str) -> str:
    """基线只认意图节点确认过的 git_base，不由引擎猜 main/master。"""
    wanted = (git_base or "").strip()
    if not wanted or wanted.startswith("-"):
        raise WorktreeError(f"{repo} 缺少已确认的基线分支 git_base")
    if _branch_exists(repo, wanted) or _remote_branch_exists(repo, wanted):
        return wanted
    raise WorktreeError(f"{repo} 没有基线分支 {wanted}（本地和 origin 都没有）")


def _resolve_source_repo(app_root: Path, involved: str) -> Path:
    text = involved.replace("\\", "/").strip()
    path = app_root if text in {"", "."} else (app_root / text)
    path = path.resolve()
    try:
        path.relative_to(app_root)
    except ValueError as exc:
        raise WorktreeError(f"涉及仓库超出业务根: {involved}") from exc
    if not path.is_dir():
        raise WorktreeError(f"涉及仓库目录不存在: {path}")
    top = _git(path, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise WorktreeError(f"{path} 不是 git 仓库")
    source = Path(top.stdout.strip()).resolve()
    try:
        source.relative_to(app_root)
    except ValueError as exc:
        raise WorktreeError(f"仓库根超出业务根: {source}") from exc
    return source


def _ensure_original_on_base(source: Path, base: str) -> None:
    current = _current_branch(source)
    if current == base:
        return
    if _is_dirty(source):
        raise WorktreeError(
            f"{source} 当前在 {current or '分离 HEAD'}，且有未提交改动，不能切回基线 {base}"
        )
    if _branch_exists(source, base):
        result = _git(source, "checkout", base)
    elif _remote_branch_exists(source, base):
        result = _git(source, "checkout", "-b", base, f"origin/{base}")
    else:
        raise WorktreeError(f"{source} 没有基线分支 {base}")
    if result.returncode != 0:
        raise WorktreeError(
            f"{source} 切回基线 {base} 失败: {(result.stderr or result.stdout).strip()}"
        )


def _ensure_worktree(source: Path, dest: Path, branch: str, base: str) -> None:
    if dest.exists():
        if _worktree_matches(source, dest, branch):
            return
        if _is_linked_worktree(dest) and _worktree_belongs_to(source, dest):
            if _is_dirty(dest):
                raise WorktreeError(f"工作树 {dest} 有未提交改动，且不在分支 {branch}")
            result = _git(dest, "checkout", branch)
            if result.returncode != 0 and not _branch_exists(source, branch):
                start = f"origin/{branch}" if _remote_branch_exists(source, branch) else base
                created = _git(dest, "checkout", "-b", branch, start)
                if created.returncode != 0:
                    raise WorktreeError(
                        f"工作树 {dest} 无法切到 {branch}: "
                        f"{(created.stderr or created.stdout).strip()}"
                    )
            elif result.returncode != 0:
                raise WorktreeError(
                    f"工作树 {dest} 无法切到 {branch}: "
                    f"{(result.stderr or result.stdout).strip()}"
                )
            return
        raise WorktreeError(f"工作树目标已存在且不是本仓库的工作树: {dest}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    if _branch_exists(source, branch):
        # 本地已有工作分支：直接挂到工作树，不从基线重建。
        result = _git(source, "worktree", "add", str(dest), branch)
    elif _remote_branch_exists(source, branch):
        # 只有远端分支：检出已有分支，不从基线新建。
        result = _git(source, "worktree", "add", "-b", branch, str(dest), f"origin/{branch}")
    else:
        result = _git(source, "worktree", "add", "-b", branch, str(dest), base)
    if result.returncode != 0:
        raise WorktreeError(
            f"创建工作树失败 {source} → {dest} ({branch}): "
            f"{(result.stderr or result.stdout).strip()}"
        )


def _write_worktree_gitignore(docs_dir: Path, names: list[str]) -> None:
    if not names:
        return
    path = docs_dir / ".gitignore"
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    lines = existing.splitlines()
    missing = [f"/{name}/" for name in names if f"/{name}/" not in lines and name not in lines]
    if not missing and _GITIGNORE_HEADER in existing:
        return
    block = [_GITIGNORE_HEADER, *missing]
    text = existing.rstrip()
    addition = "\n".join(block)
    path.write_text((text + "\n\n" if text else "") + addition + "\n", encoding="utf-8")


def _branch_exists(repo: Path, branch: str) -> bool:
    result = _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    return result.returncode == 0


def _remote_branch_exists(repo: Path, branch: str) -> bool:
    result = _git(repo, "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{branch}")
    return result.returncode == 0


def _current_branch(repo: Path) -> str:
    result = _git(repo, "branch", "--show-current")
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _is_dirty(repo: Path) -> bool:
    result = _git(repo, "status", "--porcelain")
    return bool(result.stdout.strip())


def _is_linked_worktree(path: Path) -> bool:
    git_file = path / ".git"
    return git_file.is_file()


def _worktree_source(path: Path) -> Path | None:
    result = _git(path, "rev-parse", "--git-common-dir")
    if result.returncode != 0:
        return None
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = (path / common).resolve()
    else:
        common = common.resolve()
    # 主仓库的 common dir 是 <repo>/.git
    if common.name == ".git":
        return common.parent
    return common


def _worktree_belongs_to(source: Path, dest: Path) -> bool:
    found = _worktree_source(dest)
    return found is not None and found.resolve() == source.resolve()


def _worktree_matches(source: Path, dest: Path, branch: str) -> bool:
    if not dest.is_dir() or not _worktree_belongs_to(source, dest):
        return False
    return _current_branch(dest) == branch


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
