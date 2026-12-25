# ai4se-sddl-collab-harness

基于 SDD 的团队协作 harness：从**需求 → 计划/用例 → 任务 → 代码 → 测试 → AI Review → 提交**。配置与扩展写在业务项目里，文档落在团队共享的 `project_docs_dir`。

![team-collab.png](assets/img/team-collab.png)

## 目录

1. [简单介绍](#1-简单介绍)
2. [快速使用](#2-快速使用)
3. [扩展能力](#3-扩展能力)
4. [内置 Skill](#4-内置-skill)
5. [公共文档](#5-公共文档)
6. [断点续跑](#6-断点续跑)
7. [验收前需求变更（reopen）](#7-验收前需求变更-reopen)

---

## 1. 简单介绍

- 按节点跑完整交付链路；人工模式可澄清/审批，`--auto` 无人值守自决。
- 产出按角色落盘（`-backend` / `-front` / `-all`）；需求与用例报告共用一份。
- **项目定制不改引擎 prompt**：改 `project_docs_dir` 下的扩展规则，以及业务侧 `workflow-local.yaml`。
- 结束时汇总须人工执行的事项（SQL / 配置等）到 Action List。

---

## 2. 快速使用

```bash
# 引擎仓库：初始化环境（Python 3.10～3.14）
./init_env.sh          # macOS / Linux
# Windows: .\init_env.cmd

# 业务项目根
sddl init              # 生成配置，填写 project_docs_dir
sddl start --file "/path/to/prd.md" --name login
sddl start --name login --auto          # 无人值守
sddl start --name login                 # 续跑（不要加 --fresh）

# 验收前需求变更（保留旧产出，按差异从需求分析起推进）
sddl reopen --name login
# 等价于引擎目录: python run.py --reopen --name login
```

| 开关 | 作用 |
|------|------|
| `--file` | 需求文件 |
| `--name` | 需求目录名 → `spec/<name>/` |
| `--auto` | 无人值守 |
| `--fresh` | 清空该需求产出后重来（与续跑 / reopen 互斥） |
| `--tool` / `--model` | 可选；覆盖**全部**节点。不传则用业务 `workflow-local.yaml` |

需要拼启动命令时用内置 [start-workflow](#41-start-workflow) skill，命令在**终端**执行。

---

## 3. 扩展能力

### 核心配置（业务项目根）

```text
your-project/
└── sdd-loop-workflow-config/
    ├── workflow-local.yaml              # project_docs_dir、tool/model、extend_rules、阈值
    └── suggestion-confidence-rules.yaml # 项目把握规则（叠加引擎基线；init 不覆盖）
```

`workflow-local.yaml` 可配：

| 项 | 说明 |
|----|------|
| `project_docs_dir` | 团队文档仓下的**项目目录**（必填且须存在） |
| `defaults.tool` / `defaults.model` | 全节点默认 |
| `nodes.<id>.tool` / `model` | **按节点**覆盖 tool / model |
| `nodes.<id>.extend_rules` | 该节点要读的规则 md（路径相对 `project_docs_dir`） |
| `nodes.<id>.recommendation_threshold` | 推荐自动采纳阈值（默认 0.8） |

优先级：**节点 tool/model > defaults > 引擎 `config/workflow.yaml`**。`model: ""` 表示用该 tool 默认模型。`tool` 可选：`claude_code` / `cursor` / `codex` / `oh_my_pi`（`omp`）/ `echo`。

```yaml
project_docs_dir: ../team-docs/my-project

defaults:
  tool: claude_code
  model: ""

nodes:
  analyze_requirements:
    tool: claude_code
    model: ""
    recommendation_threshold: 0.8
    extend_rules:
      - common_extend_rules/product.md
  plan_session:
    tool: cursor          # 仅计划节点换工具
    model: ""
    recommendation_threshold: 0.8
    extend_rules:
      - common_extend_rules/coding.md
      - repos/xqgy-service/extend_rules/api.md
  implement_code:
    tool: claude_code
    model: "claude-opus-4"
    recommendation_threshold: 0.8
    extend_rules: []
```

启动时一般**不带** `--tool`，按上表按节点生效；带 `--tool` / `--model` 会覆盖全部节点（调试用）。

### 自定义项目 rule

规则写在 `project_docs_dir`，**改源文件，不要只改 `temp-prompts/references/` 副本**：

```text
<project_docs_dir>/
  common_extend_rules/<文件>.md           # 公共
  repos/<仓库名>/extend_rules/<文件>.md   # 单仓库（还需在 involved_repos 里）
```

规则优先级高于引擎通用提示词。

### 项目侧 MCP / Rules / Skills

不在 yaml 里配工具表。在对应 **extend_rules md** 里写清要用的 MCP、仓库 Rules、业务 Skills。MCP 需事先在 AI 环境配好。

### `suggestion_confidence`

交互澄清里每条建议带 `suggestion_confidence`（0～1）：`>= recommendation_threshold` 自动采纳，否则问用户。

- 引擎基线：`config/suggestion-confidence-rules.yaml`
- 项目叠加：业务 `sdd-loop-workflow-config/suggestion-confidence-rules.yaml`（`high_confidence_rules` / `low_confidence_rules`，按节点追加；init 不覆盖）

```yaml
nodes:
  analyze_requirements:
    high_confidence_rules:
      - condition: "需求来自已确认的 PRD"
        reason: "有 PRD 背书"
    low_confidence_rules:
      - condition: "涉及支付链路"
        reason: "高风险不宜高置信自决"
```

---

## 4. 内置 Skill

引擎只维护 `skills/` 下的通用模板；`sddl init` 会同步到业务项目的 AI 技能目录（如 `.cursor/skills/`）。当前内置如下。

### 4.1 `start-workflow`

**作用**：根据对话里的需求来源，落本地需求文件（如需要），并拼好完整的 `sddl start ...` 命令交给你。

| 场景 | 行为 |
|------|------|
| 已有本地 PRD 路径 | 校验后直接拼 `--file` |
| 外部系统（Jira / Colla 等） | 用已配置的 MCP 拉取 → 写入 `origin_requirements/` → 再拼命令 |
| 续跑 / 审批后继续 | **不要**再用本 skill 拼启动命令；由外部终端里已在跑的进程续跑 |

**硬约束**：只准备命令，**禁止**在当前 AI session 里执行 `sddl start`。你复制命令到业务项目根的终端再跑。

### 4.2 `reopen-workflow`

**作用**：收集变更点 → 写入 `spec/<name>/changes/change-vN.md` → 拼好 `sddl reopen ...` 命令。

**硬约束**：只写 change 文件并准备命令，**禁止**在当前 AI session 里执行 `sddl reopen`。详见 [§7](#7-验收前变更-reopen)。

### 4.3 `run-automated-tests`

**作用**：读测试用例，按项目文档目录里的运行清单逐条验证，给出跳过 / 成功 / 失败、原因和证据。进度在 `spec/<name>/code/auto-test-results.md`：已有结论的用例不重跑；共用的启动和登录，以及某条用例已经找到、造好的数据和已经配好的配置，记成可核对的条件，还在就沿用。打开过页面的成功/失败须把关键断言截图落到同级 `auto-test-evidence/`，路径写入证据列（给人核对的凭证）；这不是 05 测试报告表。结果行与截图都是**完成一条就追加一条**，禁止全部跑完再一次性写。**跳过**仅限未开跑；已执行但最终预期未满足记**失败**，禁止洗成跳过。

清单固定为 `<project_docs_dir>/common/test-runtime.md`，其中必须有「执行用例环境」。只读这一版块判断能不能按用例执行：写清了执行方式（本地起前后端、本地只起前端直连 dev/test/uat，或直接在这些环境上验证）和对应入口才跑；版块缺失、写明不可用或没有入口就停止，不探端口、不猜环境。其余内容仍以清单原文为准。测试节点始终按仓库现有实践写单测或集成测试，记在测试报告表。这一版块看得出环境可用时，再按本 skill 额外执行用例，才写用例结果表和用例追溯表。没按用例执行时，这两处都不要写。从测试节点进来时，清单和 spec 路径相对该节点提示词文件所在目录（`temp-prompts/`，reopen 时为 `temp-prompts/change-vN/`）。给了需求名时，到该需求 `plan/` 里读 `git_branch` 作为开发分支。

### 4.4 `light-change`

**作用**：处理已有实现或已有需求上的提问、咨询、小优化、小改动和 bug 修复。按用户真实意图判断，不必等用户说出「改」或「bug」。提问和咨询里可能有用户理解与实现或已确认需求不一致的地方：先对照 spec 或源码回答，确认要改且仍是小改动或 bug 时再改代码。给了需求号就读 `<project_docs_dir>/spec/<name>/`；没给需求号就用各需求的 `summary.md` 判断属于哪一个。只有本轮问题确实属于该需求要交付的业务时才匹配，不要因为上一轮处理过、最近在做、或点了该需求目录下的文件，就强行靠上去。匹配到需求且本轮确实改了代码、配置或文档时，才把整理后的问题、前因顺序链、因果和调整方案追加到 `spec/<name>/changes/light-change.md`，不覆盖旧记录。提问和咨询没有变动时不追加。`project-bug.md` 不能因为看起来以后还可能用到就写。必须先打分，置信度达到 0.8 及以上才写入。取错表或字段、算法错误、业务理解错误是常见例子，不是全部。界面、文案、少了某个字段这类不记。

| 场景 | 行为 |
|------|------|
| 提问、咨询 | 先判断本轮是否真属于某个需求的业务；对不上就按未匹配读源码。对照后只回答，不写 `light-change.md`。有候选 bug 时先打分，满 0.8 才写入 `project-bug.md` |
| 小优化、小改动、bug 修复；单表添加 1-2 个字段 | 先定位需求目录或确认未匹配 → 读 spec 或源码 → 确认要改再改代码。匹配到需求且确实改了代码、配置或文档时，才追加过程记录。有候选 bug 时先打分，满 0.8 才写入 `project-bug.md` |
| 整体方案变更、业务结果换掉、主流程要重排、已确认规则方向反转、技术选型变化、领域模型大变化 | **不要**用本 skill；改走 [reopen](#7-验收前需求变更-reopen) |

**硬约束**：给了需求号必须对上已有目录；没给需求号且匹配到多个时先问用户；一个也对不上就读源码。本轮问题和需求业务对不上时，不要强行匹配或追加记录。提问和咨询没有变动时，不要追加 `light-change.md`。写入 `project-bug.md` 前必须先打分，未到 0.8 不写。禁止把推断出来、尚未确认的规则写成项目结论。禁止把 spec 产出 commit 进业务仓；light-change 记录只追加不覆盖；越界时停下来让用户升级 reopen。

---

## 5. 公共文档

### 目录约定

```text
<project_docs_dir>/
  origin_requirements/          # 原始需求
  common/test-runtime.md        # 自动化测试运行清单（须含「执行用例环境」；看不出环境可用则不按用例跑）
  common_extend_rules/          # 公共扩展规则
  repos/<仓库名>/extend_rules/  # 仓库扩展规则
  memory/
    project-bug.md              # 项目里还能参考的 bug 结论，含已匹配和未匹配需求的
  spec/<需求名>/
    requirements/               # 01-requirements.md（reopen 有差异时直接覆盖）
    summary.md                  # 需求定稿后由需求分析节点重写，只含背景、要做的事、相关需求
    changes/                    # change-vN.md 变更点清单；light-change.md 只追加该需求下确实发生过的改动
    intent/                     # 本地意图缓存（不提交）
    plan/                       # 计划、用例报告 + attachments/
    task/                       # 任务
    code/                       # 实现 / 测试 / review / 提交；编码和测试定稿前各写一份耗时分析；用例结果 auto-test-results.md + 截图 auto-test-evidence/
    temp-prompts/               # 运行时提示词；路径相对该提示词文件所在目录（reopen 在 change-vN/）
```

```text
<业务根>/
  worktree/<需求名>/
    <仓库目录名>/               # 该需求的 git 工作树，多个仓库平铺；本地检出，不提交
```

意图确认后，引擎在业务根的 `worktree/<需求名>/` 下为每个涉及仓库建工作树。目录名是 `involved_repos` 的最后一段。基线由意图节点按仓库识别并确认，写入 `git_base`；各仓可以不同。引擎不猜 `main` / `master`。工作分支已存在就直接挂到工作树，不存在才从 `git_base` 新建。然后把原始业务目录 checkout 到 `git_base`。后续计划到提交都在工作树里改代码。工作分支如果就是基线，不另建工作树。需求文档仍在公共文档的 `spec/<需求名>/`，工作树不建在那里。

### 使用与规范（简）

- **读提示词里的文档路径**：相对正在读的那份提示词文件所在目录（reopen 时是 `temp-prompts/change-vN/`），`../` 从该目录往上数。不要相对终端 cwd，也不要把 `temp-prompts/` 当成固定起点。
- **产出正文互引**：相对该正文文件所在目录；禁止本机绝对路径。
- **改规则**：交互节点注入同一份修订说明。用户明确改了项目规范时，先给用户看冲突和修改前后，同意后再写回 `common_extend_rules/` 或 `repos/.../extend_rules/`。无人值守和用例生成不改扩展规则。本需求口径写在需求文档里，不写进扩展规则。
- **禁止**把 `spec/` 文档产出 commit 进业务仓库。
- 编码→提交各节点以产出里的 `*_approval.status: approved` 作为定稿放行标记。
- 需求分析定稿确认后，先重写 `spec/<需求名>/summary.md`，只写需求背景、要做什么事、相关需求。摘要写完，才把 approval 写成 `approved`。bug 结论由 light-change 在打分后写入 `project-bug.md`：置信度达到 0.8 及以上才写。取错表或字段、算法错误、业务理解错误是常见例子，不是全部，也不能因为看起来像其中一类就写入。界面、文案、少了某个字段不记。`--fresh` 清掉该需求目录下的 markdown（包括 `summary.md`），`project-bug.md` 保留。

---

## 6. 断点续跑

产出在 `<project_docs_dir>/spec/<name>/`。同 `--name` 再 `sddl start`（**不加** `--fresh`）即从断点继续。

| 情况 | 做法 |
|------|------|
| 终端进程还在 | 对话里完成澄清/审批即可，勿再 start |
| 进程已退出 | `sddl start --name <同名>` |
| 要推倒重来 | 加 `--fresh`（会清空该需求阶段产出，含 `intent/` 和工作树） |
| 验收前需求变更 | 见 [§7 reopen](#7-验收前需求变更-reopen) |

续跑依据：已有定稿/approval 与文末 Workflow 状态；有本地 `intent/02-intent-local.md` 则跳过意图识别。编码段未写对应 `*_approval.approved` 时不会跳步。

---

## 7. 验收前变更（reopen）

适用：同一 `spec/<name>` **尚未验收**，且属于整体方案变更、领域模型大变化、技术选型变化，或业务侧出现下面任一情况：验收要看到的业务结果换了、主流程步骤或交接要重排、已确认规则的允许或禁止被反过来。技术选型变化与业务调整无关，指框架、存储、中间件、集成方式或部署方式更换；已选技术内部改配置、超时、索引不算。保留旧产出，按变更点逐节点快检。验收条目改写、补边界、Story 拆合，只要业务结果和主流程不变，以及 bug 修复、小需求变更、小优化、单表添加 1-2 个字段，走 `light-change`，不走 reopen。

### 步骤

1. 用 skill **`reopen-workflow`**：卡号须能对上已有 `spec/<name>/`；收集变更点（对话已有则直接用，否则再问）；写入 `changes/change-vN.md`（只写白话变更点，不编造落点/编号）。
2. 业务根执行 skill 给出的命令（或手动）：

```bash
sddl reopen --name <同名>
```

### 行为摘要

| 项 | 说明 |
|----|------|
| 入口 | skill `reopen-workflow` 写 change → `sddl reopen`（内部 = `start.sh --reopen`） |
| 提示词 | 原 `*.md`/`*.auto.md` + 注入 `reopen_inject.md` |
| 全链路 | 需求→plan→用例→任务→编码→测试→review→提交，逐节点对照变更点 |
| 启动复位 | **尚无节点复核过本 change** 时：所有已存在阶段 md 的 approval 打回 `pending` |
| 进度 | `change_status` 仍记 `status` / `last_node` / `all_docs_updated`（仅状态，不驱动续跑） |
| 续跑 | 各节点 md 的 `reopen_impact.reviewed_changes`（仅 `changes/change-vN.md`）；再次 reopen 从**尚未复核本 change** 的最早节点接着跑 |
| 复核范围 | 进入节点时若已有阶段文档则注入 reopen（**不**再叠断点续跑注入；对照已有澄清项/进度表自行裁定）；没有则常规交付。凡本轮 change 会话产出的节点，引擎都会写入 `reopen_impact.reviewed_changes` 供续跑 |
| 临时提示词 | 首轮 / initial-tail：`temp-prompts/<node>.prompt.md`；reopen 注入节点：`temp-prompts/change-vN/<node>.prompt.md`（不覆盖首轮） |
| 覆盖方式 | 有差异时**直接覆盖该节点原文件**（不另建版本副本）；`changes/` 仅存变更点清单 |
| 上游透传 | 下一节点注入上一节点的 `reopen_impact`，便于快速定位 |
| 意图 | 有缓存则沿用；没有则跑意图识别 |
| 加速 | 无差异 `impact: none` 且无需澄清 → 直接推进；`patch` 才失效下游 approval |
