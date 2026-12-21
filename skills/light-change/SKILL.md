---
name: light-change
description: >-
  按需求号读取公共文档仓里已有的 spec 产出作为上下文，再按用户口述做小改动/重构/修缺陷。
  比 reopen 轻：不写 change、不跑 sddl reopen/start、不重走需求→计划全链路。
  在用户提到下列意图时使用：轻量变更、小改、小修、简单重构、按需求号改代码、对照 spec 改实现、
  不走 reopen、修个小问题、实现微调、light-change。
  若变更会改业务口径、验收标准、方案边界或任务范围，改走 reopen-workflow。
---

# 轻量变更（对照 spec 改代码）

给入需求号（`spec/<name>/`），把**公共文档仓**里该需求已有产出读成上下文，再按用户本次口述改业务代码。本 skill 在当前 AI session 里直接改代码，不拼、不执行 `sddl`。

## 何时用 / 何时不用

| 用本 skill | 改走 `reopen-workflow` |
|------------|------------------------|
| 实现微调、小重构、修缺陷、补边界 | 改业务口径 / 验收 / Story |
| 对照已定稿 plan/任务改代码细节 | 改方案边界、模块职责、接口契约 |
| 用户明确说「小改 / 不走 reopen」 | 改任务范围、技术选型、表结构方向 |

拿不准是否越界 → **先问用户**要不要升级到 reopen；不要默默扩大成全链路变更。

## 硬性约束

1. **必须先读公共文档仓里的 `spec/<name>/`**，再碰业务代码。禁止只凭对话臆造需求/方案。
2. **禁止**执行 `sddl start` / `sddl reopen` / `start.sh` / `start.cmd`。
3. **禁止**写 `changes/change-vN.md`，禁止为「走完流程」去改 `01-requirements.md` / 计划 / 任务定稿（除非用户明确要求同步文档）。
4. **禁止**把 `spec/` 产出 commit 进业务仓库。
5. 改动范围贴住用户口述 + 已读上下文；不做顺手大重构。
6. 口令、token、连接串密码不要写进对话摘要或任意落盘笔记。

## 路径

1. 业务根打开 `sdd-loop-workflow-config/workflow-local.yaml`，读 `project_docs_dir`。
2. 空、路径不存在、或不是目录 → 说明后停止。
3. `project_docs_dir` 是共享仓下的**项目目录**（不是共享仓根，也不是业务代码根）。
4. 需求目录：`<project_docs_dir>/spec/<name>/`。
5. 业务代码在本需求工作树下改：`<project_docs_dir>/spec/<name>/<仓库目录名>`。原始业务目录停在基线，不要在那里切工作分支。不要把需求文档当代码提交。

## 1. 锁定需求目录

1. 从用户输入推断需求号 / `--name`（卡号、slug、目录名）。
2. 列出 `<project_docs_dir>/spec/`，**必须对上已有目录**。
   - 对得上 → 用该目录名。
   - 对不上 → 停下来问用户（是否写错、要用哪个已有目录）。**禁止**猜新名继续。
3. 至少应有 `requirements/01-requirements.md`；没有 → 提示先 `sddl start`，停止。

## 2. 装载上下文（只读）

按需打开，**先索引再精读**，不要一次把整个 spec 塞进上下文：

| 优先级 | 路径 | 用途 |
|--------|------|------|
| 必读 | `requirements/01-requirements.md` | 验收与业务口径 |
| 必读 | `plan/02-plan-*.md`（按已有角色后缀） | 方案、`git_branch`、`involved_repos`、`delivery_role` |
| 高优 | `task/03-tasks-*.md` | 任务边界与实现要点 |
| 高优 | `plan/02-test-cases.md` + `plan/attachments/` | 行为预期 |
| 高优 | `code/05-test-report.md`（有则读） | 已测范围、失败项、回归时别踩已知坑 |
| 按需 | `code/04-implementation.md` 等 | 已实现说明、已知坑 |
| 按需 | `code/auto-test-results.md`（有则读） | 按用例跑过的结论，避免重复踩坑 |
| 按需 | `changes/change-vN.md`（若有） | 历史变更点，避免改回已否决方案 |

元数据优先看计划里的 YAML：`git_branch`、`git_base`、`involved_repos`、`delivery_role`。

扩展规则（有触达再读，路径相对 `project_docs_dir`）：

- `common_extend_rules/`
- `repos/<仓库名>/extend_rules/`（仅 `involved_repos` 内的仓）

规则冲突时：以用户本轮口述为准，其次定稿需求/计划；需要改规则正文时写回上述目录，不要只改本地副本。

## 3. 工作区与分支

1. 确认当前工作目录是业务项目根。
2. 进入本需求目录下对应的工作树：`<project_docs_dir>/spec/<name>/<仓库目录名>`。仓库目录名是 `involved_repos` 的最后一段；`involved_repos` 为 `.` 时用业务根目录名。计划写了 `git_branch` 则核对工作树是否已在该分支。工作树不存在就停下来说明，不要去原始目录 checkout。**不要擅自改分支名。**
3. 计划未写 `involved_repos` → 只在已有工作树、且与用户点名的模块相关处改；不要扫无关仓。

## 4. 按用户需求改代码

1. 用一两句复述：**对照了哪份 spec + 本次要改什么 + 拟改哪些文件**；用户已说清且无歧义可直接干，有歧义先问。
2. 只改实现所必需的文件；测试按仓库现有实践补/改最小集。
3. 改完后做与改动匹配的最小验证（相关单测、类型检查、或用户点名的命令）。全量套件除非用户要求。
4. 向用户交代：改了什么、依据哪段 spec、怎么验的、有无与计划表述不一致之处（仅提示；默认不改文档）。

## 5. 越界升级

若改着发现必须动验收标准、方案边界或任务拆分才能做完：

1. **停止继续扩大代码改动**。
2. 说明冲突点与建议：改走 `reopen-workflow`。
3. 等用户决定；不要自行写 change 或执行 reopen。
