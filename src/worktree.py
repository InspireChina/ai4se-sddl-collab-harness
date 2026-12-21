"""需求工作树：在业务根 worktree/<需求名>/ 下平铺各涉及仓库，原始目录停在基线分支。"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .parsers.approval_parser import GitBase, git_base_for_repo

logger = logging.getLogger(__name__)

WORKTREE_DIRNAME = "worktree"
_LEGACY_GITIGNORE_HEADER = "# 本需求的仓库工作树（本地检出，不提交）"
_EXCLUDE_LINE = "worktree/"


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


def requirement_worktree_root(app_root: Path, docs_dir: Path) -> Path:
    """业务根下的本需求工作树目录：worktree/<需求名>/。"""
    slug = docs_dir.resolve().name
    if not slug or slug in {".", ".."}:
        raise WorktreeError(f"无法从需求目录得到工作树路径: {docs_dir}")
    return app_root.resolve() / WORKTREE_DIRNAME / slug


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
    """involved 路径 → 平铺目录名。重名时改用连字符路径。"""
    names: dict[str, str] = {}
    used: dict[str, str] = {}
    for raw in involved_repos:
        involved = str(raw).strip()
        if not involved:
            continue
        name = flatten_repo_name(involved, app_root)
        if name in used:
            dashed = involved.replace("\\", "/").strip("/").replace("/", "-")
            if not dashed or dashed == ".":
                dashed = f"repo-{name}"
            name = dashed
        if name in used:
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
    worktree_root = requirement_worktree_root(app_root, docs_dir)
    names = worktree_names(list(involved_repos or []), app_root)
    prepared: list[RequirementWorktree] = []
    for involved, name in names.items():
        source = _resolve_source_repo(app_root, involved)
        base = resolve_base_branch(source, git_base_for_repo(git_base, involved))
        _ensure_original_on_base(source, base)
        dest = worktree_root / name
        _relocate_legacy_worktree(source, docs_dir / name, dest)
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
    created = [item for item in prepared if item.path != item.source]
    if created:
        _exclude_worktree_dir(app_root, created)
        _clear_legacy_worktree_gitignore(docs_dir, [item.name for item in created])
    if prepared:
        logger.info(
            "工作树已就绪：%s",
            "、".join(f"{item.involved}→{item.path.name}@{item.branch}" for item in prepared),
        )
    return prepared


def remove_requirement_worktrees(*, app_root: Path, docs_dir: Path) -> None:
    """去掉本需求工作树。--fresh 时调用。旧位置 spec/<需求名>/ 下的工作树一并移除。"""
    docs_dir = docs_dir.resolve()
    app_root = app_root.resolve()
    _remove_linked_worktrees(requirement_worktree_root(app_root, docs_dir))
    if docs_dir.is_dir():
        _remove_linked_worktrees(docs_dir)
        _clear_legacy_worktree_gitignore(docs_dir, [])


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
    worktree_root = requirement_worktree_root(app_root, docs_dir)
    names = worktree_names(list(involved_repos or []), app_root)
    branch = git_branch.strip()
    paths: list[Path] = []
    for involved, name in names.items():
        source = _resolve_source_repo(app_root, involved)
        base = resolve_base_branch(source, git_base_for_repo(git_base, involved))
        paths.append(source if branch == base else worktree_root / name)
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


def _relocate_legacy_worktree(source: Path, legacy: Path, dest: Path) -> None:
    """把误建在需求文档目录里的工作树挪到业务根 worktree/ 下。"""
    if legacy.resolve() == dest.resolve():
        return
    if not legacy.exists() or not _is_linked_worktree(legacy) or not _worktree_belongs_to(source, legacy):
        return
    if dest.exists():
        raise WorktreeError(f"工作树目标已存在，无法从 {legacy} 挪到 {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    result = _git(source, "worktree", "move", str(legacy), str(dest))
    if result.returncode != 0:
        raise WorktreeError(
            f"挪动工作树失败 {legacy} → {dest}: {(result.stderr or result.stdout).strip()}"
        )
    logger.info("已把工作树从 %s 挪到 %s", legacy, dest)


def _remove_linked_worktrees(root: Path) -> None:
    if not root.is_dir():
        return
    for child in sorted(root.iterdir()):
        if not child.is_dir() or not _is_linked_worktree(child):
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
    if root.is_dir() and not any(root.iterdir()):
        root.rmdir()
        parent = root.parent
        if parent.name == WORKTREE_DIRNAME and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()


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


def _clear_legacy_worktree_gitignore(docs_dir: Path, names: list[str]) -> None:
    path = docs_dir / ".gitignore"
    if not path.is_file():
        return
    existing = path.read_text(encoding="utf-8")
    if _LEGACY_GITIGNORE_HEADER not in existing:
        return
    drop = {_LEGACY_GITIGNORE_HEADER, *names, *[f"/{name}/" for name in names]}
    kept = [line for line in existing.splitlines() if line.strip() not in drop and line.strip()]
    # 旧文件只含工作树忽略规则时，名字参数为空也整段清掉。
    if not names:
        kept = []
        skipping = False
        for line in existing.splitlines():
            if line.strip() == _LEGACY_GITIGNORE_HEADER:
                skipping = True
                continue
            if skipping and (not line.strip() or line.strip().startswith("/")):
                continue
            skipping = False
            if line.strip():
                kept.append(line)
    if kept:
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    else:
        path.unlink()


def _exclude_worktree_dir(app_root: Path, created: list[RequirementWorktree]) -> None:
    """业务根本身是 git 仓库时，避免 worktree/ 出现在原始目录的未跟踪文件里。"""
    roots = {app_root.resolve()}
    roots.update(item.source.resolve() for item in created)
    worktree_home = (app_root / WORKTREE_DIRNAME).resolve()
    for repo in roots:
        try:
            worktree_home.relative_to(repo)
        except ValueError:
            continue
        _append_local_exclude(repo, _EXCLUDE_LINE)


def _append_local_exclude(repo: Path, line: str) -> None:
    git_dir = _git(repo, "rev-parse", "--git-dir")
    if git_dir.returncode != 0:
        return
    path = Path(git_dir.stdout.strip())
    if not path.is_absolute():
        path = (repo / path).resolve()
    exclude = path / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    if line in existing.splitlines():
        return
    text = existing.rstrip()
    exclude.write_text((text + "\n" if text else "") + line + "\n", encoding="utf-8")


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
