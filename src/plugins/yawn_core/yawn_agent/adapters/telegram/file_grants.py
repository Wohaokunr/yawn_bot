"""TG 群聊和私聊共用的文件授权范围与输入校验。"""

from __future__ import annotations

import json
import re
from typing import Any

from src.plugins.yawn_core.yawn_agent.private.computer import (
    confirmed_telegram_inbox_ref,
    confirmed_telegram_text_ref,
)
from src.plugins.yawn_core.yawn_agent.tools.args import ToolError

WORKSPACE_STATUS_TOOL = "computer_files"
WORKSPACE_CATALOG_TOOL = "computer_kits"
WORKSPACE_VIEW_TOOLS = frozenset({WORKSPACE_STATUS_TOOL, WORKSPACE_CATALOG_TOOL})
DELEGATED_FILE_KITS = {
    "data.chart": "png",
    "doc.csv_to_xlsx": "xlsx",
    "doc.xlsx_to_csv": "csv",
    "pdf.extract_pages": "pdf",
    "image.strip_exif": "png",
}
COMPUTER_DO = "computer_do"
XLSX_TO_CSV = "doc.xlsx_to_csv"
_PDF_EXTRACT = "pdf.extract_pages"
_IMAGE_CLEAN = "image.strip_exif"
_PDF_PAGE_RANGE = r"[1-9][0-9]{0,2}(?:-[1-9][0-9]{0,2})?"
_PDF_PAGE_SELECTION = re.compile(rf"{_PDF_PAGE_RANGE}(?:,{_PDF_PAGE_RANGE}){{0,15}}")


def confirmed_telegram_docx_ref(ref: str) -> str | None:
    return confirmed_telegram_inbox_ref(ref, (".docx",))


def attachment_requires_computer(ref: object) -> bool:
    return isinstance(ref, str) and confirmed_telegram_docx_ref(ref) is not None


def confirmed_attachment_ref(ref: str) -> bool:
    return bool(confirmed_telegram_text_ref(ref) or confirmed_telegram_docx_ref(ref))


def telegram_file_kit_output_suffix(capability: str) -> str:
    return DELEGATED_FILE_KITS[capability]


def approved_telegram_file_kit(  # noqa: C901, PLR0911
    text: str,
    *,
    allow_excel: bool = False,
    allow_pdf: bool = False,
) -> dict[str, Any] | None:
    """Select an existing QQ file-producing capability on one exact input."""
    try:
        obj = json.loads(text, object_pairs_hook=unique_json_fields)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.keys() != {"capability", "args"}:
        return None
    name, args = obj["capability"], obj["args"]
    if not isinstance(name, str) or name not in DELEGATED_FILE_KITS:
        return None
    if not isinstance(args, dict):
        return None
    ref = args.get("path")
    if not isinstance(ref, str):
        return None
    if name == XLSX_TO_CSV:
        return (
            obj
            if allow_excel
            and args.keys() == {"path"}
            and confirmed_telegram_inbox_ref(ref, (".xlsx",))
            else None
        )
    if name == _PDF_EXTRACT:
        pages = args.get("pages")
        return (
            obj
            if allow_pdf
            and args.keys() == {"path", "pages"}
            and confirmed_telegram_inbox_ref(ref, (".pdf",))
            and isinstance(pages, str)
            and _PDF_PAGE_SELECTION.fullmatch(pages)
            else None
        )
    if name == _IMAGE_CLEAN:
        return (
            obj
            if args.keys() == {"path"}
            and confirmed_telegram_inbox_ref(ref, (".png", ".jpg", ".jpeg"))
            else None
        )
    if not confirmed_telegram_inbox_ref(ref, (".csv",)):
        return None
    if name == "doc.csv_to_xlsx":
        return obj if args.keys() == {"path"} else None
    from src.plugins.yawn_core.yawn_agent.sandbox.computer_kits import schema_for
    from src.plugins.yawn_core.yawn_agent.tools.args import validate_tool_arguments

    schema = schema_for(name)
    if schema is None or args.keys() - {"path", "kind", "x", "y", "title"}:
        return None
    properties, required = schema
    try:
        return {
            "capability": name,
            "args": validate_tool_arguments(name, properties, required, args),
        }
    except ToolError:
        return None


def unique_json_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def parse_scoped_computer_grant(
    source: str,
    *,
    allow_pdf: bool = False,
) -> tuple[str, str] | None:
    """Resolve the QQ computer family without granting the entire runner."""
    from src.plugins.yawn_core.yawn_agent.private.worker import TOOLSETS

    try:
        fields = json.loads(source, object_pairs_hook=unique_json_fields)
    except ValueError:
        return None
    if fields == {"action": "info"}:
        tool = WORKSPACE_STATUS_TOOL
        content = "检查本人工作区是否可用"
    elif fields == {"action": "list"}:
        tool = WORKSPACE_CATALOG_TOOL
        content = "列出可委派的离线电脑能力"
    elif approved_telegram_file_kit(source, allow_excel=True, allow_pdf=allow_pdf):
        tool = COMPUTER_DO
        content = source
    else:
        return None
    return (tool, content) if tool in TOOLSETS["computer"] else None
