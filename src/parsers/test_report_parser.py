"""从测试报告计算 test_passed：有测试报告表时以该表为准。"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .approval_parser import read_approval_status
from .workflow_status_parser import parse_workflow_status

STATUS_HEADING = "## Workflow 状态"
REPORT_TABLE_HEADING = "测试报告表"
_REPORT_HEADER_NAMES = ("模块", "测试类", "数量", "结果")

_RESULT_HEADERS = frozenset({"结果", "判定", "结论", "result", "status"})
_PASSED_KEYS = frozenset({"testpassed", "测试通过", "测试结论"})

_PASS = frozenset({"pass", "passed", "ok", "yes", "true", "通过", "成功"})
_SKIP = frozenset({"skip", "skipped", "跳过"})
_FAIL = frozenset(
    {"fail", "failed", "false", "no", "失败", "未通过", "blocked", "block", "阻塞"}
)

_SEP = re.compile(r"^:?-{3,}:?$")
_MARKUP = re.compile(r"[*`_✅✔❌]")
_PROGRESS_RE = re.compile(
    r"进度\s*[:：]\s*(in_progress|complete|进行中|已完成)",
    re.IGNORECASE,
)
_CONFIDENCE_RE = re.compile(
    r"最终置信度[^\d]{0,24}(0(?:\.\d+)?|1(?:\.0+)?)"
)


@dataclass(frozen=True)
class ClassRunRow:
    module: str
    class_name: str
    count: str
    result: str
    command: str
    note: str


@dataclass(frozen=True)
class ReportTable:
    """运行中逐行写入的测试报告表。progress 为 in_progress 或 complete。"""

    progress: str
    rows: tuple[ClassRunRow, ...]

    def names(self, result: str) -> list[str]:
        return [row.class_name for row in self.rows if row.result == result and row.class_name]


def parse_test_passed(content: str) -> bool:
    """有测试报告表时只看该表（进度 complete 且每行 pass）。

    还没有这张表时，沿用 Workflow 状态表的 test_passed，再退回用例结果表。
    """
    if parse_test_report_table(content) is not None:
        return report_suite_ready(content)
    status = parse_workflow_status(content)
    if status is not None and status.test_passed is not None:
        return status.test_passed
    table = last_result_table(content)
    if not table:
        return False
    return _table_passed(table)


def has_test_result_table(content: str) -> bool:
    """存在测试报告表（不要求已经全部 pass）。"""
    return parse_test_report_table(content) is not None


def report_suite_ready(content: str) -> bool:
    """测试报告表进度为 complete，且至少一行、每一行结果都是 pass。"""
    table = parse_test_report_table(content)
    if table is None or table.progress != "complete" or not table.rows:
        return False
    return all(row.result == "pass" for row in table.rows)


def confidence_settled(content: str) -> bool:
    """置信度已有结论：最终置信度 ≥ 0.8，或写明已做尽。"""
    body = _strip_workflow_status(content)
    if "已做尽" in body:
        return True
    match = _CONFIDENCE_RE.search(body)
    if match is None:
        return False
    try:
        return float(match.group(1)) >= 0.8
    except ValueError:
        return False


def verify_report_ready(content: str) -> bool:
    """定稿完成：``test_report_approval.status == approved``，且测试报告表已全部 pass。

    引擎以此自动退出交互 CLI 并进入下一节点。
    """
    body = _strip_workflow_status(content)
    if read_approval_status(body, "test_report_approval") != "approved":
        return False
    return report_suite_ready(body)


def parse_test_report_table(content: str) -> ReportTable | None:
    """定位「测试报告表」：优先 ``## 测试报告表`` 小节，否则在全文里找表头匹配的表。"""
    body = _strip_workflow_status(content)
    section = _heading_section(body, REPORT_TABLE_HEADING)
    if section is not None:
        table = _last_header_match(section)
        if table is not None:
            return ReportTable(
                progress=_read_progress(section),
                rows=tuple(_class_rows(table)),
            )
    located = _last_match_with_preface(body)
    if located is None:
        return None
    preface, table = located
    return ReportTable(progress=_read_progress(preface), rows=tuple(_class_rows(table)))


def last_result_table(content: str) -> list[list[str]] | None:
    tables = extract_markdown_tables(_strip_workflow_status(content))
    if not tables:
        return None
    table = tables[-1]
    if _is_result_table(table):
        return table
    return None


def extract_markdown_tables(content: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if cells and all(_SEP.match(cell.replace(" ", "") or "") for cell in cells):
                continue
            current.append(cells)
            continue
        if current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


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
        if lines[index].startswith("## "):
            end = index
            break
    return "\n".join(lines[start:end])


def _read_progress(text: str) -> str:
    for line in text.splitlines():
        if line.strip().startswith("|"):
            continue
        match = _PROGRESS_RE.search(line)
        if match is None:
            continue
        raw = match.group(1).lower()
        if raw in ("complete", "已完成"):
            return "complete"
    return "in_progress"


def _last_header_match(content: str) -> list[list[str]] | None:
    found: list[list[str]] | None = None
    for table in extract_markdown_tables(content):
        if _is_test_report_table(table):
            found = table
    return found


def _last_match_with_preface(content: str) -> tuple[str, list[list[str]]] | None:
    found: tuple[str, list[list[str]]] | None = None
    preface: list[str] = []
    current: list[list[str]] = []
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("|"):
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if cells and all(_SEP.match(cell.replace(" ", "") or "") for cell in cells):
                continue
            current.append(cells)
            continue
        if current:
            if _is_test_report_table(current):
                found = ("\n".join(preface[-12:]), current)
            current = []
            preface = []
        preface.append(line)
    if current and _is_test_report_table(current):
        found = ("\n".join(preface[-12:]), current)
    return found


def _is_test_report_table(table: list[list[str]]) -> bool:
    if not table:
        return False
    headers = {_norm_header(cell) for cell in table[0]}
    return all(name in headers for name in _REPORT_HEADER_NAMES)


def _class_rows(table: list[list[str]]) -> list[ClassRunRow]:
    headers = table[0]
    module_idx = _header_index(headers, frozenset({"模块"}))
    class_idx = _header_index(headers, frozenset({"测试类"}))
    count_idx = _header_index(headers, frozenset({"数量"}))
    result_idx = _header_index(headers, frozenset({"结果"}))
    command_idx = _header_index(headers, frozenset({"命令"}))
    note_idx = _header_index(headers, frozenset({"备注"}))
    if class_idx is None or result_idx is None:
        return []
    rows: list[ClassRunRow] = []
    for raw in table[1:]:
        class_name = _cell(raw, class_idx)
        if not class_name:
            continue
        verdict = _classify(_cell(raw, result_idx)) or "unknown"
        rows.append(
            ClassRunRow(
                module=_cell(raw, module_idx),
                class_name=class_name,
                count=_cell(raw, count_idx),
                result=verdict,
                command=_cell(raw, command_idx),
                note=_cell(raw, note_idx),
            )
        )
    return rows


def _cell(row: list[str], index: int | None) -> str:
    if index is None or index >= len(row):
        return ""
    return row[index].strip()


def _norm_header(text: str) -> str:
    return _MARKUP.sub("", text).strip().lower()


def _norm_key(text: str) -> str:
    return re.sub(r"[\s_]+", "", _norm_header(text))


def _tokens(text: str) -> list[str]:
    cleaned = _MARKUP.sub("", text).strip().lower()
    cleaned = re.split(r"[/（(]", cleaned, 1)[0].strip()
    return [part for part in re.split(r"\s+", cleaned) if part]


def _classify(cell: str) -> str | None:
    raw = cell.strip()
    if not raw or raw in {"-", "—"}:
        return None
    if "❌" in raw:
        return "fail"
    tokens = _tokens(cell)
    joined = "".join(tokens)
    if joined in _FAIL or any(token in _FAIL for token in tokens):
        return "fail"
    if joined in _SKIP or any(token in _SKIP for token in tokens):
        return "skip"
    if joined in _PASS or any(token in _PASS for token in tokens) or "✅" in raw or "✔" in raw:
        return "pass"
    return None


def _header_index(headers: list[str], names: frozenset[str]) -> int | None:
    for idx, header in enumerate(headers):
        if _norm_header(header) in names:
            return idx
    return None


def _is_result_table(table: list[list[str]]) -> bool:
    if len(table) < 2:
        return False
    if _header_index(table[0], _RESULT_HEADERS) is not None:
        return True
    return any(_norm_key(row[0]) in _PASSED_KEYS for row in table[1:] if row)


def _table_passed(table: list[list[str]]) -> bool:
    headers = table[0]
    mapping = _key_value_mapping(table)
    for key in _PASSED_KEYS:
        if key in mapping:
            verdict = _classify(mapping[key])
            return verdict == "pass"

    result_idx = _header_index(headers, _RESULT_HEADERS)
    if result_idx is None:
        return False

    seen = False
    for row in table[1:]:
        if result_idx >= len(row):
            continue
        verdict = _classify(row[result_idx])
        if verdict is None:
            continue
        seen = True
        if verdict == "fail":
            return False
    return seen


def _key_value_mapping(table: list[list[str]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for row in table[1:]:
        if len(row) < 2:
            continue
        mapping[_norm_key(row[0])] = row[1]
    return mapping
