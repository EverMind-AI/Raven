"""Prepare and score the native DeepPrinciple workbench tracks."""

import csv
import io
import json
import re
from decimal import Decimal
from functools import partial

from caho.eval_physics import grade, option_set
from raven.ops import harness_catalog

CRYSTAL = "science_materials.pxrd_crystal_system"
REDOX = "science_chemistry.redox_potential"
DESCRIPTORS = "science_biology.descriptor_prediction"
SYSTEMS = ("triclinic", "monoclinic", "orthorhombic", "tetragonal", "trigonal", "hexagonal", "cubic")
FIELDS = ("HBD", "MW", "LogP", "HBA")
TOLERANCES = {"HBD": Decimal(0), "HBA": Decimal(0), "MW": Decimal("0.01"), "LogP": Decimal("0.01")}

CONTRACTS = {
    CRYSTAL: "Return only one crystal system: " + ", ".join(SYSTEMS) + ".",
    REDOX: "Return a single number in volts versus the reference electrode in the question. Omit units.",
    DESCRIPTORS: "Return four labeled lines: HBD: <integer>, MW: <g/mol>, LogP: <number>, HBA: <integer>. "
    "Use an integer count for HBD and HBA and at least two decimal places for MW and LogP.",
    "science_chemistry": "Return only the molecular formula, using element symbols and integer atom counts.",
    "science_biology": "Return only A (follows Lipinski's Rule of Five) or B (violates it).",
    "science_materials": "Return only the complete set of correct option letters from A-D, in alphabetical order.",
}


def composition(text):
    if len(text) > 256 or not re.fullmatch(r"(?:[A-Z][a-z]?(?:[1-9][0-9]{0,3})?)+", text):
        return None
    atoms = {}
    for symbol, count in re.findall(r"([A-Z][a-z]?)([0-9]*)", text):
        atoms[symbol] = atoms.get(symbol, 0) + int(count or 1)
    return atoms


def binary_label(text):
    label = text.upper()
    return label if label in ("A", "B") else None


def crystal_label(text):
    label = text.strip().lower()
    return label if label in SYSTEMS else None


def number(value):
    value = str(value).strip()
    if len(value) > 64 or not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,2})?", value):
        return None
    return Decimal(value)


def grade_fields(trace, response, fields, failures):
    trace.final_response = response
    trace.num_tests = fields
    trace.pass_count = fields - len(failures)
    trace.success = not failures
    trace.loss = float(not trace.success)
    trace.partial_loss = 1 - trace.pass_count / fields
    trace.evaluation_failures = failures


def grade_redox(trace, response, expected):
    actual = number(response)
    failures = []
    if actual is None:
        failures.append({"code": "invalid_format"})
    elif abs(actual - Decimal(expected["volts"])) > Decimal(expected["threshold"]):
        failures.append({"code": "outside_voltage_tolerance"})
    grade_fields(trace, response, 1, failures)


def grade_descriptors(trace, response, expected):
    values = {}
    for line in response.strip().splitlines():
        key, sep, value = line.partition(":")
        key = key.strip()
        if not sep or key not in FIELDS:
            values.clear()
            break
        values[key] = None if key in values else number(value)
    failures = []
    for key in FIELDS:
        value = values.get(key)
        if value is None or (key in ("HBD", "HBA") and (value < 0 or value != value.to_integral_value())):
            failures.append({"code": "invalid_format", "field": key})
        elif abs(value - Decimal(expected[key])) > TOLERANCES[key]:
            failures.append({"code": "outside_tolerance", "field": key})
    grade_fields(trace, response, len(FIELDS), failures)


NORMALIZERS = {"science_biology": binary_label, "science_chemistry": composition, CRYSTAL: crystal_label}


def grader_for(name):
    if name == REDOX:
        return grade_redox
    if name == DESCRIPTORS:
        return grade_descriptors
    normalize = NORMALIZERS.get(name)
    return partial(score_exact, normalize=normalize) if normalize else grade


def score_exact(trace, response, expected, *, normalize):
    actual, expected = normalize(response.strip()), normalize(expected)
    trace.final_response = response
    trace.num_tests = 1
    trace.success = actual is not None and actual == expected
    trace.pass_count = int(trace.success)
    trace.loss = trace.partial_loss = float(not trace.success)
    trace.evaluation_failures = (
        [] if trace.success else [{"code": "invalid_format" if actual is None else "incorrect_answer"}]
    )


def question_and_key(name, row, n):
    if name == CRYSTAL:
        request = (
            "Classify the crystal system from these powder X-ray diffraction peaks.\n"
            f"Peak positions: {row['Peak positions']}\nPeak intensities: {row['Peak intensities']}"
        )
        gold = crystal_label(row["Ground truth - Crystal system"])
        if not gold:
            raise ValueError(f"Invalid crystal system at row {n}.")
        return request, {"answer": gold}
    if name == REDOX:
        volts, threshold = number(row["Answer"]), number(row["threshold"])
        if volts is None or threshold is None or threshold < 0:
            raise ValueError(f"Invalid redox reference at row {n}.")
        return row["Question"].strip(), {"answer": {"volts": str(volts), "threshold": str(threshold)}}
    if name == DESCRIPTORS:
        answer = {field: row["Answer_" + field].strip() for field in FIELDS}
        if any(number(value) is None for value in answer.values()):
            raise ValueError(f"Invalid descriptor reference at row {n}.")
        return row["Question"].strip(), {"answer": answer}
    request = row["Question"].strip()
    gold = row["Answer"].strip()
    if name == "science_materials":
        request += "\n" + "\n".join(f"{k}. {row['Option_' + k]}" for k in "ABCD")
        options = option_set(gold)
        if not options:
            raise ValueError(f"Invalid option key at row {n}.")
        answer = {"gold": "".join(sorted(options))}
    else:
        if not NORMALIZERS[name](gold):
            raise ValueError(f"Invalid reference answer at row {n}.")
        answer = {"answer": gold}
    return request, answer


def prepare(directory, name):
    from caho.physics_workbench import freeze, physics_protocol, prepare_physics

    spec = harness_catalog.track(name)
    data = harness_catalog.cached(name)
    if data is None:
        raise ValueError("Download the selected DeepPrinciple task file before starting.")
    source = {
        "catalog_dataset": name,
        "source_file": spec.filename,
        "source_sha256": spec.sha256,
        "source_revision": spec.revision,
    }
    if name == "science_physics":
        return prepare_physics(directory, data, {**physics_protocol(), **source})
    text = data.decode("utf-8-sig")
    rows = (
        [json.loads(line) for line in text.splitlines()]
        if spec.filename.endswith(".jsonl")
        else list(csv.DictReader(io.StringIO(text, newline="")))
    )
    contract = CONTRACTS[name]
    splits = {"development": {}, "heldout": {}}
    numbers = {key: [] for key in splits}
    seen = set()
    prefix = {"science_chemistry": "C", "science_biology": "B", "science_materials": "M"}[name.partition(".")[0]]
    for n, row in enumerate(rows, 1):
        request, answer = question_and_key(name, row, n)
        ident = " ".join(request.casefold().split())
        if not ident or ident in seen:
            raise ValueError(f"Missing or duplicate question at row {n}.")
        seen.add(ident)
        split = "heldout" if (n - 1) % 3 == 0 else "development"
        splits[split][f"{prefix}{n:03}"] = {"request": request + "\n" + contract, **answer}
        numbers[split].append(n)
    if (len(numbers["development"]), len(numbers["heldout"])) != (spec.development, spec.heldout):
        raise ValueError("The task file does not match the registered split.")
    protocol = {
        **source,
        "baseline": "Solve the question carefully. " + contract,
        "output_contract": contract,
        "split_row_numbers": numbers,
    }
    return freeze(directory, splits, protocol, protocol["baseline"])
