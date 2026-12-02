"""从实现报告读取实现进度表，并与任务清单里的 ### TASKn 对齐。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .test_report_parser import extract_markdown_tables

STATUS_HEADING = "## Workflow 状态"
_TASK_HEADING = re.compile(r"^###\s+(TASK\d+)\b", re.IGNORECASE)
_TASK_ID = re.compile(r"TASK\d+", re.IGNORECASE)
_MARKUP = re.compile(r"[*`_]")

_DONE = frozenset({"done", "完成", "已完成"})
_PENDING = frozenset({"pending", "未开始", "todo"})
_DOING = frozenset({"doing", "进行中", "in_progress"})
_BLOCKED = frozenset({"blocked", "阻塞"})
_ACCEPTED = frozenset({"accepted", "已确认", "同意继续"})


@dataclass(frozen=True)
class TaskProgressRow:
    task_id: str
    status: str
    files: str
    note: str


@dataclass(frozen=True)
class ImplementationTable:
    rows: tuple[TaskProgressRow, ...]

    def ids(self, status: str | None = None) -> list[str]:
        if status is None:
            return [row.task_id for row in self.rows]
        return [row.task_id for row in self.rows if row.status == status]


def parse_task_ids(content: str) -> list[str]:
    """任务清单里的 ``### TASK1`` 标题，按出现顺序、去重。代码块内的标题不算。"""
    body = _strip_workflow_status(content)
    found: list[str] = []
    seen: set[str] = set()
    in_fence = False
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _TASK_HEADING.match(stripped)
        if match is None:
            continue
        task_id = match.group(1).upper()
        if task_id in seen:
            continue
        seen.add(task_id)
        found.append(task_id)
    return found


def parse_implementation_table(content: str) -> ImplementationTable | None:
    """定位实现进度表：优先 ``## 实现进度表``，否则认表头含「任务」「状态」的表。"""
    body = _strip_workflow_status(content)
    section = _heading_section(body, "实现进度表")
    search = section if section is not None else body
    table = _last_progress_table(search)
    if table is None and section is not None:
        table = _last_progress_table(body)
    if table is None:
        return None
    return ImplementationTable(rows=tuple(_progress_rows(table)))


def _row_closed(row: TaskProgressRow) -> bool:
    """done 已落地。accepted 表示用户已决定人工介入或当前不做，备注里写了这个决定。"""
    if row.status == "done":
        return True
    note = row.note.strip()
    return row.status == "accepted" and ("人工介入" in note or "当前不做" in note)


def table_rows_all_done(content: str) -> bool:
    """至少一行，且每一行都已结束：done，或用户已决定人工介入 / 当前不做的 accepted。"""
    table = parse_implementation_table(content)
    if table is None or not table.rows:
        return False
    return all(_row_closed(row) for row in table.rows)


def tasks_covered(content: str, required_ids: list[str]) -> bool:
    """任务清单没有 ### TASKn 时不做对齐。有清单时，每个编号都要在表里且已结束。"""
    if not required_ids:
        return True
    table = parse_implementation_table(content)
    if table is None:
        return False
    closed = {row.task_id for row in table.rows if _row_closed(row)}
    return all(task_id in closed for task_id in required_ids)


def has_manual_followup(content: str) -> bool:
    body = _strip_workflow_status(content)
    return any(line.startswith("## ") and "人工后续事项" in line for line in body.splitlines())


def accepted_followup_ready(content: str) -> bool:
    """有 accepted 行时，人工后续事项里必须出现对应任务编号。"""
    if not has_manual_followup(content):
        return False
    table = parse_implementation_table(content)
    if table is None:
        return False
    accepted = [row.task_id for row in table.rows if row.status == "accepted"]
    if not accepted:
        return True
    section = _heading_section(_strip_workflow_status(content), "人工后续事项") or ""
    return all(task_id in section for task_id in accepted)


def implementation_settled(content: str, required_ids: list[str]) -> bool:
    return (
        table_rows_all_done(content)
        and tasks_covered(content, required_ids)
        and accepted_followup_ready(content)
    )


def open_task_labels(content: str, required_ids: list[str]) -> list[str]:
    """未结束的行，以及清单里有、表里没有的任务。"""
    table = parse_implementation_table(content)
    labels: list[str] = []
    present: set[str] = set()
    if table is not None:
        for row in table.rows:
            present.add(row.task_id)
            if not _row_closed(row):
                labels.append(f"{row.task_id}（{row.status}）")
    for task_id in required_ids:
        if task_id not in present:
            labels.append(f"{task_id}（表中缺失）")
    return labels


def blocked_task_lines(content: str) -> list[str]:
    table = parse_implementation_table(content)
    if table is None:
        return []
    lines: list[str] = []
    for row in table.rows:
        if row.status != "blocked":
            continue
        reason = row.note.strip() or "（备注里没有原因）"
        lines.append(f"{row.task_id}：{reason}")
    return lines


def _strip_workflow_status(content: str) -> str:
    return content.split(STATUS_HEADING, 1)[0]


def _heading_section(content: str, title: str) -> str | None:
    lines = content.splitlines()
    start: int | None = None
    for index, line in enumerate(lines):
        if line.startswith("## ") and title in line:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## ") and not lines[index].startswith("###"):
            end = index
            break
    return "\n".join(lines[start:end])


def _last_progress_table(content: str) -> list[list[str]] | None:
    found: list[list[str]] | None = None
    for table in extract_markdown_tables(content):
        if _is_progress_table(table):
            found = table
    return found


def _is_progress_table(table: list[list[str]]) -> bool:
    if not table:
        return False
    headers = {_norm(cell) for cell in table[0]}
    return "任务" in headers and "状态" in headers


def _progress_rows(table: list[list[str]]) -> list[TaskProgressRow]:
    headers = table[0]
    task_idx = _header_index(headers, "任务")
    status_idx = _header_index(headers, "状态")
    files_idx = _header_index(headers, "变更文件")
    note_idx = _header_index(headers, "备注")
    if task_idx is None or status_idx is None:
        return []
    rows: list[TaskProgressRow] = []
    for raw in table[1:]:
        task_id = _task_id(_cell(raw, task_idx))
        if not task_id:
            continue
        rows.append(
            TaskProgressRow(
                task_id=task_id,
                status=_normalize_status(_cell(raw, status_idx)),
                files=_cell(raw, files_idx),
                note=_cell(raw, note_idx),
            )
        )
    return rows


def _task_id(cell: str) -> str:
    match = _TASK_ID.search(cell)
    if match is None:
        return ""
    return match.group(0).upper()


def _normalize_status(cell: str) -> str:
    token = _norm(cell).split()[0] if _norm(cell) else ""
    if token in _DONE:
        return "done"
    if token in _DOING:
        return "doing"
    if token in _BLOCKED:
        return "blocked"
    if token in _ACCEPTED:
        return "accepted"
    if token in _PENDING:
        return "pending"
    return "pending" if not token else token


def _header_index(headers: list[str], name: str) -> int | None:
    for index, header in enumerate(headers):
        if _norm(header) == name:
            return index
    return None


def _cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index].strip()


def _norm(text: str) -> str:
    return _MARKUP.sub("", text).strip().lower()
