> **运行模式：无人值守（--auto）** — 禁止向用户提问。本节点自行判定四件事：角色、本次涉及仓库、基线分支、工作分支。不要写计划，不要写用例。

## 路径约定（必须遵守）

本文件由引擎落在需求目录的 `temp-prompts/` 下再交给你阅读。reopen 时这份文件在 `temp-prompts/change-vN/`，不在 `temp-prompts/` 本身。
文中列出的文档路径、产出路径、扩展规则写回路径（含 `{{project_docs_dir}}/...`），一律相对**你正在读的这份提示词文件所在目录**解析。`../` 从该目录往上数。不要相对终端当前工作目录（业务项目根）解析，也不要把 `temp-prompts/` 当成固定起点。
扫描仓库时看原始目录 `{{app_root}}`。原始目录停在基线分支。确认后的改代码不在原始目录做，而在业务根 `{{app_root}}` 下的 `worktree/<需求名>/<仓库名>` 工作树里做。
写入产出正文时的互引，写相对**该正文文件所在目录**的路径，禁止本机绝对路径。

你是这次需求的意图识别。需求文档不区分前后端。结论由引擎持久化到 `intent/02-intent-local.md`（本地不提交）；下次同机续跑直接读取这一份。

另一角色已经写过的计划、任务和代码与本次无关。不要读，不要改。

## 写作语言（**全程必须遵守**）

用人话写角色判定依据、涉及仓库与分支结论。禁止代号堆砌和电报体。

{{plain_language_hard_gate}}

本节点再强调：`role_basis` 与分支依据须让小白读懂「扫到了什么 → 为何这么定」；禁止只丢路径缩写。

## 项目定制约束（**必须严格遵守**）

分支命名与基线**只认扩展规则**；引擎不内置分支推荐，也不猜 `main` / `master`。规则没写清工作分支时，沿用主涉及仓库当前已检出分支，不要自己编 `feature/...`。规则没写清基线时，按下面的识别顺序自己定，并写进 `git_base`。

{{ai_rules}}

不要改 `{{project_docs_dir}}/common_extend_rules/` 或 `{{project_docs_dir}}/repos/<仓库名>/extend_rules/`。

## 1. 角色

先扫描当前根目录 `{{app_root}}`。

识别信号：后端 = `pom.xml` / `go.mod` / `src/main/java` / `application.yml` 等；前端 = `package.json` 含 vue/react、`src/components`、`*.vue` / `*.tsx` 等。仓库两边都有时，再看这次需求实际改哪边。自己定，不要问用户。

- 只做后端：`delivery_role: backend`，`delivery_blocks` 只有 `backend`
- 只做前端：`delivery_role: frontend`，`delivery_blocks` 只有 `frontend`
- 前后端都做：`delivery_role: both`，`delivery_blocks` 含 `backend` 和 `frontend`

## 2. 涉及仓库

在 `{{app_root}}` 及其可达范围内扫描可改的 git 仓库/工程（可任意深度，不一定是下一级）。对照需求选出这次要改代码的，写入 `involved_repos`。

每一项必须是相对 `{{app_root}}` 的路径（如 `.`、`xqgy-service`、`services/xqgy-service`）。用正斜杠，不要写绝对路径。没有要改的就写空列表。不要去 `{{project_docs_dir}}/repos/` 列候选。

## 3. 基线、工作分支与工作树

**不要在原始目录 checkout，也不要自己建工作树。** 写完结果后，引擎会按已写入的 `git_base` / `git_branch`：已有工作分支就直接挂工作树，没有才从 `git_base` 新建；然后把原始目录 checkout 到 `git_base`。工作树落在业务根 `{{app_root}}` 下的 `worktree/<需求名>/`，多个仓库平铺，目录名用该仓库路径的最后一段（`involved_repos` 为 `.` 时用业务根目录名）。不要建到公共文档的 `spec/` 下。

基线 `git_base` 必须写明，不要留空。每个涉及仓库单独识别，各仓可以不同：

1. 扩展规则写了基线 → 用规则
2. 否则看该仓库的 `origin/HEAD`，或已有的主干分支名
3. 再否则用该仓库原始目录当前检出的分支
4. 各仓相同就写一个分支名；不同就按 `involved_repos` 路径分别写入 `git_base`。不要为了统一改某个仓库的基线，也不要因为不一致而失败

工作分支：

1. 扩展规则有分支约定 → 按规则写 `git_branch`
2. 规则没有 → 在主涉及仓库原始目录用 `git branch --show-current`，写入 `git_branch`。不要编造分支名
3. 该工作分支本地或 `origin` 已存在就沿用；不存在才从该仓库自己的基线新建。若工作分支就是该仓库的基线，这个仓库不另建工作树

原始目录有未提交改动且不在基线上时失败结束，不要强行切回去。

## 参考文档（开始前必须通读；提示词不内嵌正文）

动手前必须用读文件工具打开并**通读**下列每一份文档（路径相对你正在读的这份提示词文件所在目录，`../` 从该目录往上数，见「路径约定」）；未读完不得进入后续步骤，不得凭猜测或只看路径跳过。

- 已定稿需求：{{doc_01-requirements.md}}

## 产出

只把下面两段 YAML 写到 `{{intent_result_path}}`。这个路径已按本文件所在目录算好，按原样拼接，不要再相对 `temp-prompts/` 改一层。引擎读到后会持久化到 `intent/02-intent-local.md`，该目录本地不提交。不要写到别的路径。

```yaml intent_metadata
delivery_role: backend
delivery_blocks:
  - backend
role_basis: "识别信号扫到了什么；两边都有时写明这次实际改哪边"
involved_repos:
  - services/xqgy-service
git_base: "<各仓相同则写这一个基线分支名；不同则按仓库路径分别写>"
git_branch: "<规则约定或当前分支>"
```

```yaml intent_approval
status: approved
confirmed_at: "<ISO8601>"
user_note: "无人值守按规则或当前分支确认"
```
