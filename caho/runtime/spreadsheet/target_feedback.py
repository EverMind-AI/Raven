"""Project SpreadsheetBench diagnostics without values, names, or raw exceptions."""

from __future__ import annotations

import re

from caho.types import ExecutionTrace

_CELL_MISMATCH = re.compile(r"Match the expected result at (.+)!([A-Z]{1,3}[1-9][0-9]{0,6})\Z", re.DOTALL)
_MISSING_SHEET = "Write results to the requested worksheet "
_MAX_CELL_EXAMPLES = 8
_INFRA_STAGES = {
    "workbook execute:": "execute",
    "workbook runner": "runner",
    "workbook reference recalculation:": "reference_recalculation",
    "workbook candidate recalculation:": "submission_recalculation",
    "subject model transport error": "subject_model",
}


def _infra_diagnostic(error: str) -> dict:
    stage = next((name for prefix, name in _INFRA_STAGES.items() if error.startswith(prefix)), "evaluation")
    if "timed out" in error or "TimeoutExpired" in error:
        return {"code": "timeout", "stage": stage}
    if stage == "subject_model":
        return {"code": "model_transport_error", "stage": stage}
    if "exited" in error or "closed unexpectedly" in error:
        return {"code": "worker_exit", "stage": stage}
    if "invalid workbook worker result" in error:
        return {"code": "invalid_worker_response", "stage": stage}
    return {"code": "execution_error", "stage": stage}


def workbook_target_diagnostics(trace: ExecutionTrace) -> list[dict]:
    if trace.infra_error is not None:
        return [_infra_diagnostic(trace.infra_error)]
    if trace.harness_violation is not None:
        return [{"code": "invalid_harness"}]

    codes = set()
    missing_sheets = set()
    sheet_groups = {}
    examples = []
    for row in trace.evaluation_failures:
        requirement = row.get("requirement")
        if not isinstance(requirement, str):
            continue
        if requirement == "Submit output.xlsx":
            codes.add("missing_submission")
        elif requirement == "Produce a readable XLSX workbook":
            codes.add("unreadable_workbook")
        elif requirement.startswith(_MISSING_SHEET):
            missing_sheets.add(requirement.removeprefix(_MISSING_SHEET))
        elif (match := _CELL_MISMATCH.fullmatch(requirement)) and len(examples) < _MAX_CELL_EXAMPLES:
            sheet, coordinate = match.groups()
            group = sheet_groups.setdefault(sheet, len(sheet_groups) + 1)
            example = {"sheet_group": group, "cell": coordinate}
            if example not in examples:
                examples.append(example)

    details = [{"code": code} for code in sorted(codes)]
    if missing_sheets:
        details.append({"code": "missing_worksheet", "worksheet_count": len(missing_sheets)})
    if examples:
        details.append({"code": "cell_mismatch", "examples": examples})
    return details
