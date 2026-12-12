"""Editable tool wrapper for the workbook harness."""


def prepare(code):
    """Return the Python cell to execute."""
    return code


def observe(output):
    """Return the execution observation for the next model turn."""
    return output
