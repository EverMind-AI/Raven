"""Offline XLSX execution and grading inside a single-purpose container."""

from __future__ import annotations

import base64
import contextlib
import datetime
import io
import json
import re
import subprocess
import sys
import types
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_from_string, range_boundaries

MAX_FILE = 24 * 1024 * 1024
MAX_MESSAGE = MAX_FILE * 3
MAX_OUTPUT = 16_000
RANGE = re.compile(
    r"\s*(?:(?P<sheet>'(?:[^']|'')*'|[^!,]+)!\s*)?['\s]*"
    r"(?P<address>\$?[A-Z]{1,3}(?:\$?\d+)?(?::(?:\$?[A-Z]{1,3})?\$?\d+|:\$?[A-Z]{1,3})?)"
    r"['\s]*(?P<separator>,|$)",
    re.I,
)


class LimitedOutput(io.StringIO):
    def write(self, text: str) -> int:
        remaining = MAX_OUTPUT - self.tell()
        if remaining > 0:
            super().write(text[:remaining])
        return len(text)


def decode_workbook(value: str) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if len(raw) > MAX_FILE:
        raise ValueError("workbook exceeds the size limit")
    with ZipFile(io.BytesIO(raw)) as archive:
        files = archive.infolist()
        if len(files) > 5_000 or sum(item.file_size for item in files) > 256 * 1024 * 1024:
            raise ValueError("workbook exceeds the expanded size limit")
    return raw


def receive() -> dict:
    line = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
    if not line:
        raise EOFError
    if len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
        raise ValueError("request exceeds the size limit")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def emit(value: dict) -> None:
    sys.stdout.write(json.dumps(value, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def execute() -> None:
    request = receive()
    Path("input.xlsx").write_bytes(decode_workbook(request["workbook"]))
    sources: set[str] = set()

    def activation_beacon(source, site=""):
        if isinstance(source, str):
            sources.add(source[:180])

    ledger = types.ModuleType("evolver.activation.ledger")
    ledger.activation_beacon = activation_beacon
    sys.modules[ledger.__name__] = ledger
    harness = {"activation_beacon": activation_beacon}
    exec(compile(request["harness"], "<workbook harness>", "exec"), harness)  # noqa: S102
    scope = {"__name__": "__main__"}
    emit({"ready": True})
    while True:
        request = receive()
        if request.get("finish"):
            result = Path("output.xlsx")
            if not result.is_file() or result.is_symlink() or result.stat().st_size > MAX_FILE:
                emit({"workbook": None, "activations": sorted(sources)})
            else:
                emit(
                    {"workbook": base64.b64encode(result.read_bytes()).decode("ascii"), "activations": sorted(sources)}
                )
            return
        stdout = LimitedOutput()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stdout):
            try:
                code = harness["prepare"](request["code"])
                exec(compile(code, "<spreadsheet execute>", "exec"), scope)  # noqa: S102
            except (Exception, SystemExit) as exc:
                print(f"{type(exc).__name__}: {exc}")
        observation = request.get("prefix", "") + stdout.getvalue() + request.get("suffix", "")
        emit({"output": str(harness["observe"](observation))[:MAX_OUTPUT]})


def target_ranges(answer: str, sheet_hint: str, sheets: list[str]):
    default = sheet_hint.strip(" '") if sheet_hint.strip(" '") in sheets else sheets[0]
    offset = 0
    while offset < len(answer):
        match = RANGE.match(answer, offset)
        if match is None:
            raise ValueError("invalid scoring range")
        sheet = default if not match["sheet"] else match["sheet"].strip().strip("'").rstrip("!").replace("''", "'")
        names = {name.casefold(): name for name in sheets}
        if sheet.casefold() not in names:
            raise ValueError("reference sheet not found")
        address = match["address"].upper().replace("$", "")
        # The V1 Verified archive uses a row-only endpoint once (BD2:308).
        if re.fullmatch(r"[A-Z]+\d+:\d+", address):
            column = coordinate_from_string(address.split(":")[0])[0]
            address = address.replace(":", f":{column}")
        bounds = range_boundaries(address)
        if bounds[0] is None or bounds[2] is None:
            raise ValueError("scoring range has no columns")
        yield names[sheet.casefold()], bounds
        offset = match.end()


def normalize(value):
    if isinstance(value, (int, float)):
        return round(float(value), 2)
    if isinstance(value, datetime.time):
        return str(value)[:5]
    if isinstance(value, datetime.datetime):
        duration = value - datetime.datetime(1899, 12, 30)
        return round(duration.days + duration.seconds / 86400, 0)
    if isinstance(value, str):
        try:
            return round(float(value), 2)
        except ValueError:
            return None if value == "" else value
    return value


def recalculate() -> None:
    raw = decode_workbook(receive()["workbook"])
    path = Path("recalculate/workbook.xlsx")
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    dest = Path("recalculated")
    dest.mkdir(exist_ok=True)
    subprocess.run(
        [
            "/usr/bin/libreoffice",
            "-env:UserInstallation=file:///tmp/lo-profile",
            "--headless",
            "--nologo",
            "--nodefault",
            "--convert-to",
            "xlsx:Calc MS Excel 2007 XML",
            "--outdir",
            dest,
            path,
        ],
        check=True,
        timeout=90,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    emit({"workbook": base64.b64encode((dest / path.name).read_bytes()).decode("ascii")})


def workbook(value: str):
    return load_workbook(io.BytesIO(decode_workbook(value)), data_only=True, keep_links=False)


def grade() -> None:
    request = receive()
    golden = workbook(request["reference"])
    ranges = list(target_ranges(request["range"], request.get("sheet") or "", golden.sheetnames))
    try:
        candidate = workbook(request["workbook"])
    except Exception:
        emit({"passed": 0, "total": 1, "failures": [{"requirement": "Produce a readable XLSX workbook"}]})
        return
    passed = total = 0
    failures = []
    sheet_names = {name.casefold(): name for name in candidate.sheetnames}
    for name, (left, top, right, bottom) in ranges:
        expected = golden[name]
        if name.casefold() not in sheet_names:
            total += 1
            failures.append({"requirement": f"Write results to the requested worksheet {name}"})
            continue
        actual = candidate[sheet_names[name.casefold()]]
        max_row = max(expected.max_row, actual.max_row)
        top = top or 1
        bottom = bottom or max(max_row, 1)
        if (bottom - top + 1) * (right - left + 1) > 2_000_000:
            raise ValueError("scoring range exceeds the size limit")
        for row in range(top, bottom + 1):
            for col in range(left, right + 1):
                target = expected.cell(row, col)
                want, got = normalize(target.value), normalize(actual.cell(row, col).value)
                total += 1
                if type(want) is type(got) and want == got:
                    passed += 1
                elif len(failures) < 12:
                    failures.append({"requirement": f"Match the expected result at {name}!{target.coordinate}"})
    if not total:
        raise ValueError("scoring range is empty")
    emit({"passed": passed, "total": total, "failures": failures})


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["grade"]:
            grade()
        elif sys.argv[1:] == ["recalculate"]:
            recalculate()
        else:
            execute()
    except EOFError:
        pass
    except Exception as error:
        emit({"error": type(error).__name__})
        sys.exit(1)
