> **【reopen 模式注入】** 本轮是验收前变更（`run_mode=reopen`），版本 `{{change_version}}`。本段优先于后面常规提示里与之冲突的条款。{{reopen_gate_banner}}

## 本轮变更清单（change 文件）

- 变更文件：{{change_doc}}
- 范围：{{change_scope}}
- **变更点**（用户/ skill 只写了「改什么」；**落在哪份文档、哪一段由你对照旧产出自己判断**，不要假设 change 文件里已有编号或落点）：
{{change_details_text}}

## 上一节点改了什么（快速定位，必读）

{{upstream_reopen_impact}}

上一节点若 `impact: patch`，优先顺着它的「改过的位置」在本节点旧文档里找应对齐的地方；若 `none`，再对照上面的变更点做轻量检查。

## 工作方式（快、准）

1. **读到哪改到哪**：打开本节点旧产出 + 变更点 + 上一节点变更摘要。
{{reopen_edit_steps}}
   结果**直接覆盖本节点原文件**（路径即 `{{final_output_path}}` / 各角色既有 `02-plan-*.md`、`03-tasks-*.md` 等），禁止另存 `*-vN` 副本，禁止整篇无故重写。
2. **旧状态不是免审（硬约束）**：本轮**不**注入「断点续跑」提示。已有澄清清单、实现进度表、测试报告表、`auto-test-results` 只是起点，**自行对照 change / 上游变更裁定**哪些仍有效、哪些必须改或重做。禁止因为显示 `resolved` / `done` / `pass` /「进度 complete」就整段跳过。也禁止无差别清空整表重来。
   - **澄清清单**：已 `resolved` 仍可能过期。对照变更后：仍成立的保留；过期的修订 `as_is` / `question` / `suggestion` / `answer`，或打回 `pending`，或删掉已作废项。`as_is` 须零熟悉度可读（哪块功能 + 哪个接口/入口 + 当前行为）；`suggestion` 须用大白话写清「选什么 + 做完后会怎样」。**禁止**为 change 已写死的事再开 Q8/Q9…「覆盖上一轮」；change 已明确的内容**直接改需求/方案正文，不要再澄清一遍**。仅当旧文档与 change 都未覆盖的新歧义时，才允许新增澄清项。
   - **实现进度表**：新 task ID → 补 `pending`；清单已删的 ID → 去掉或备注作废；同 ID 但任务正文/验收变了，或实现会被本轮变更打到 → 该行改回 `pending`/`doing` 并重做；未触及且仍对齐清单 → 保留 `done`。
   - **测试报告表 / 用例结果**：与本轮实现变更无关且断言仍成立的 `pass` 可保留不重跑；被波及或预期已变的改原行重跑；缺的类补测。`auto-test-results` 里失效结论作废后重跑，有效的可沿用。
   - **正文 / 方案 / 任务 / 验收 / 结论节**：改原段落、原条目、原表格行；不要在文末再堆一段「本轮补充：…」却留下旧说法。
   - **元数据 / 范围 / 风险等 YAML**：就地更新字段值，不要另起一套并行描述。
3. **倾向（非绝对）**：
   - 变更点落在业务/验收，或上一节点改了需求 → 本节点（及之后）更可能要动
   - 变更点落在方案/接口/表，或上一节点只改了计划 → 需求可 `none`，计划及之后更可能要动
   - 仅实现细节 → 前面文档常 `none`，从任务或编码起再改
4. **需求节点**：变更点触及业务时，**就地改** `{{requirements_doc}}`（`01-requirements.md`）里冲突的正文与清单，**不要**因「文件已存在」就跳过正文、只往 checklist 追加；change 清单只在 `changes/change-vN.md`，不要拿 change 文件当需求正文去覆盖整文件另存。
5. **意图**：有缓存则沿用角色/仓/分支；本注入不替代意图节点。
6. **定稿须带** ``reopen_impact``（写在被覆盖的原文件 YAML 区；已复核清单也放在这里，不要另开 metadata 字段）：

```yaml reopen_impact
impact: none
summary: "没改 / 或一句话说明改了什么（下一节点靠这段快速定位）"
touched_anchors:
  - "US-1"
reviewed_changes:
  - changes/change-{{change_version}}.md
```

- `impact`：`none` 或 `patch`
- `touched_anchors`：实际改过的位置（编号或章节名）；没改写 `[]`
- `reviewed_changes`：已对照过的 **change** 文件列表；在原有列表上**追加**本轮 `changes/change-{{change_version}}.md`，不要删已有项；**不要**写 `00-requirement.md`
- `patch` 时引擎会把**本节点之后**的确认打回 pending；`none` 不动下游
- 引擎也会自动补写本轮 change；续跑读各节点 md 的 `reopen_impact.reviewed_changes`，不靠 change 文件的 `last_node`

---

## 以下是本节点常规阶段提示词

从这里往下是**本节点日常交付用的同一套阶段提示词**（产出结构、YAML 块、澄清/定稿、`--auto` 与人工确认等），与首轮从 0 到 1 时该节点看到的模板一致，**不是**另一份「原始需求正文」。

阅读与执行顺序：

1. **先遵守上文 reopen 注入**（变更点、**原地改冲突**、禁止一味追加、`reopen_impact` / `reviewed_changes`）。
2. 再按**下方阶段提示词**完成本节点该做的事（格式、门禁、角色范围等仍有效）。
3. 两处冲突时：**以上文 reopen 为准**（禁止整篇无故重写、禁止另存 `*-vN`、禁止只追加不改旧文；旧 `resolved`/`done`/`pass` 须自行裁定而非免审）。下方「文件已存在可跳过正文 / 直接进澄清 / 续跑只看进度表且禁止重做已完成项」等条款在 reopen 下**不适用**——有变更就必须先改冲突原文，并核对清单与进度表。{{reopen_conflict_note}}
