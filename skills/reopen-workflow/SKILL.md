---
name: reopen-workflow
description: >-
  收集验收前的较大需求变更，写入需求目录的 change 文件，再拼装 sddl reopen 命令。
  需求发生比较大的变化时使用。小改动改走 light-change。
  本 skill 只写 change 文件并准备命令，不在当前 AI session 内执行 sddl reopen。
---

# Reopen Workflow

需求发生比较大的变化时，走本 skill。小改动走 `light-change`，不要写 `change-vN.md`，也不要 `sddl reopen`。什么算比较大，按这次改动本身判断，不按固定清单卡。

本 skill 只收集变更点、写入 `changes/change-vN.md`，再交出 `sddl reopen` 命令。命令在 AI session 外执行。禁止在当前 session 里执行 `sddl reopen` / `sddl start` / `start.sh`。

## 1. 锁定需求目录

1. 从用户输入或对话推断需求名。
2. `project_docs_dir` 以业务根 `sdd-loop-workflow-config/workflow-local.yaml` 为准。配置为空或目录不存在，说明后停止。
3. 名称必须对上已有 `spec/<name>/`。对不上就停下来问用户，不要猜新名。
4. 目录里至少要有 `requirements/01-requirements.md`。没有就提示先 `sddl start`，停止。

## 2. 收集变更点

只收集「改什么」。还不知道会改到哪份文档、哪个章节，不要编造落点或编号。

1. 对话里已经说清要改什么，就整理成条目，向用户复述后写入。
2. 对话里没有，再问用户这次要改什么。
3. 不要问落在需求还是计划、对应哪个 Story 或任务。那是后续节点对照旧产出时才判断的事。

用户给了链接、附件或图片时，把变更点整理成 Markdown 写入。用户直接给出的那一个页面可以打开读取；页内再嵌套的链接只原样留下。图片和附件放到 `changes/assets/change-vN/`，md 里用相对路径引用。

## 3. 写入 change 文件

目录：`<project_docs_dir>/spec/<name>/changes/`。没有就创建。

已有 `change-v1.md`、`change-v2.md` 时，下一版用最大序号加 1。没有则从 `v1` 起。若最新 change 已是 `completed`，新建下一版，不要复用已完成文件。

只写变更点，不要整份重写需求。

```markdown
# 变更 change-vN

```yaml change_metadata
run_mode: reopen
change_version: vN
change_scope: "一句话概括本次变更"
change_details:
  - "用白话写清要改什么"
```

```yaml change_status
status: pending
last_node: ""
all_docs_updated: false
updated_at: ""
note: ""
```

## 变更说明

（可选：再写几句背景。仍然只写改什么。）
```

写入后把该文件的绝对路径告诉用户。

## 4. 拼装 reopen 命令

在业务项目根执行：

```bash
sddl reopen --name "<name>"
```

用户明确要无人值守或自动跑完时，追加 `--auto`。

展示命令，说明请复制到新终端、或退出当前 AI session 后再执行，然后停止。
