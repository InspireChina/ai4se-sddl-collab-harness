"""需求工作树：平铺到业务根 worktree/<需求名>/，原始目录停在基线。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from src.worktree import (
    WorktreeError,
    ensure_requirement_worktrees,
    flatten_repo_name,
    remove_requirement_worktrees,
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(path: Path, *, branch: str = "main") -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", branch)
    _git(path, "config", "user.email", "dev@example.com")
    _git(path, "config", "user.name", "dev")
    (path / "README.md").write_text(path.name + "\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "init")


def _tree(app: Path, docs: Path, name: str) -> Path:
    return app / "worktree" / docs.name / name


def _branch(path: Path) -> str:
    out = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def test_flatten_uses_last_segment(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    app.mkdir()
    assert flatten_repo_name("services/xqgy-service", app) == "xqgy-service"
    assert flatten_repo_name(".", app) == "biz"


def test_worktrees_flatten_and_original_stays_on_base(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "docs" / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app / "services" / "api")
    _init_repo(app / "web")

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["services/api", "web"],
        git_branch="feature/login",
        git_base="main",
    )

    assert [item.name for item in prepared] == ["api", "web"]
    assert (_tree(app, docs, "api") / "README.md").is_file()
    assert (_tree(app, docs, "web") / "README.md").is_file()
    assert not (docs / "api").exists()
    assert not (docs / "web").exists()
    assert _branch(_tree(app, docs, "api")) == "feature/login"
    assert _branch(_tree(app, docs, "web")) == "feature/login"
    assert _branch(app / "services" / "api") == "main"
    assert _branch(app / "web") == "main"

    again = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["services/api", "web"],
        git_branch="feature/login",
        git_base="main",
    )
    assert [item.path for item in again] == [_tree(app, docs, "api"), _tree(app, docs, "web")]


def test_same_branch_as_base_keeps_original(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app)

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["."],
        git_branch="main",
        git_base="main",
    )
    assert prepared[0].path == app.resolve()
    assert not _tree(app, docs, "biz").exists()
    assert _branch(app) == "main"


def test_dirty_original_off_base_fails(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app)
    _git(app, "checkout", "-b", "feature/old")
    (app / "dirty.txt").write_text("x\n", encoding="utf-8")

    try:
        ensure_requirement_worktrees(
            app_root=app,
            docs_dir=docs,
            involved_repos=["."],
            git_branch="feature/login",
            git_base="main",
        )
    except WorktreeError as exc:
        assert "未提交" in str(exc)
    else:
        raise AssertionError("dirty original should fail")
    assert _branch(app) == "feature/old"


def test_missing_git_base_is_rejected(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app)
    try:
        ensure_requirement_worktrees(
            app_root=app,
            docs_dir=docs,
            involved_repos=["."],
            git_branch="feature/login",
            git_base="",
        )
    except WorktreeError as exc:
        assert "git_base" in str(exc)
    else:
        raise AssertionError("missing git_base should fail")


def test_existing_branch_is_reused_and_original_returns_to_base(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app)
    _git(app, "checkout", "-b", "feature/login")
    (app / "feature.txt").write_text("from feature\n", encoding="utf-8")
    _git(app, "add", "feature.txt")
    _git(app, "commit", "-m", "feature")
    _git(app, "checkout", "main")
    _git(app, "checkout", "-b", "other")

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["."],
        git_branch="feature/login",
        git_base="main",
    )
    assert prepared[0].path == _tree(app, docs, "biz")
    assert _branch(_tree(app, docs, "biz")) == "feature/login"
    assert (_tree(app, docs, "biz") / "feature.txt").read_text(encoding="utf-8") == "from feature\n"
    assert _branch(app) == "main"
    assert not (app / "feature.txt").exists()
    exclude = (app / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert "worktree/" in exclude.splitlines()


def test_remote_only_base_is_checked_out_locally(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(seed)
    _git(tmp_path, "clone", "--bare", str(seed), str(remote))
    _git(tmp_path, "clone", str(remote), str(app))
    _git(app, "config", "user.email", "dev@example.com")
    _git(app, "config", "user.name", "dev")
    _git(app, "checkout", "-b", "feature/wip")
    _git(app, "branch", "-D", "main")

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["."],
        git_branch="feature/login",
        git_base="main",
    )
    assert prepared[0].path == _tree(app, docs, "biz")
    assert _branch(_tree(app, docs, "biz")) == "feature/login"
    assert _branch(app) == "main"


def test_remove_worktrees(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app / "api")
    ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["api"],
        git_branch="feature/login",
        git_base="main",
    )
    assert _tree(app, docs, "api").is_dir()
    remove_requirement_worktrees(app_root=app, docs_dir=docs)
    assert not _tree(app, docs, "api").exists()
    assert _branch(app / "api") == "main"


def test_repos_can_use_different_bases(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app / "api", branch="main")
    _init_repo(app / "web", branch="master")

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["api", "web"],
        git_branch="feature/login",
        git_base={"api": "main", "web": "master"},
    )
    assert [item.base for item in prepared] == ["main", "master"]
    assert _branch(_tree(app, docs, "api")) == "feature/login"
    assert _branch(_tree(app, docs, "web")) == "feature/login"
    assert _branch(app / "api") == "main"
    assert _branch(app / "web") == "master"


def test_legacy_spec_worktree_moves_to_business_root(tmp_path: Path) -> None:
    app = tmp_path / "biz"
    docs = tmp_path / "docs" / "spec" / "login"
    docs.mkdir(parents=True)
    _init_repo(app / "api")
    legacy = docs / "api"
    _git(app / "api", "worktree", "add", "-b", "feature/login", str(legacy), "main")
    (docs / ".gitignore").write_text(
        "# 本需求的仓库工作树（本地检出，不提交）\n/api/\n",
        encoding="utf-8",
    )

    prepared = ensure_requirement_worktrees(
        app_root=app,
        docs_dir=docs,
        involved_repos=["api"],
        git_branch="feature/login",
        git_base="main",
    )

    assert prepared[0].path == _tree(app, docs, "api")
    assert _branch(_tree(app, docs, "api")) == "feature/login"
    assert not legacy.exists()
    assert not (docs / ".gitignore").exists()
    assert _branch(app / "api") == "main"
