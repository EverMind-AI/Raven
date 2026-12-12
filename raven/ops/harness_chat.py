"""Bind one native Raven conversation to a workbench run."""

from __future__ import annotations

from uuid import uuid4

from raven.i18n import t, t_in
from raven.ops import harness_coach
from raven.ops.harness_jobs import lookup, status
from raven.ops.harness_models import role_models

PREFIX = "tui:harness-"


def _receipt(message):
    if message.get("reply"):
        return message["reply"]
    if message.get("read_round"):
        return t("Read at the start of round {n}.", n=message["read_round"])
    return t("Queued for round {n}.", n=message["target_round"])


def _append(session, message, original=None):
    text = message["text"]
    if message["kind"] == "direction":
        text = t("Next round: {text}", text=text)
    elif message["kind"] == "goal":
        text = t("Goal: {text}", text=text)
    session.add_message("user", original or text, harness_message_id=message["id"])
    session.add_message("assistant", _receipt(message))


def sync_reports(manager, session, reports):
    """Materialize durable worker notes once, including rounds completed while the tab was closed."""
    from datetime import datetime

    seen = {m.get("harness_round") for m in session.messages}
    added = False
    for report in reports:
        index = report["index"]
        if index in seen:
            continue
        outcome = report["outcome"]
        if outcome == "ungraded":
            text = t("Saved the worker output. This dataset has no independent quality score.")
        elif outcome == "no_target":
            text = t("No verified failing training case was found. Generation ended early.")
        elif outcome == "accepted":
            text = t("Selected {version} from {n} candidates.", version=report["version"], n=report["candidates"])
        else:
            text = t(
                "No candidate was adopted. Kept {version} after reviewing {n} candidates.",
                version=report["version"],
                n=report["candidates"],
            )
        if report.get("before") is not None and report.get("after") is not None:
            text += " " + t(
                "Training score: {before} → {after}.", before=f"{report['before']:.1%}", after=f"{report['after']:.1%}"
            )
        if outcome != "ungraded":
            text += " " + (
                t("No held-out score for this round.")
                if report.get("heldout") is None
                else t("Held-out score: {score}.", score=f"{report['heldout']:.1%}")
            )
        stamp = {"timestamp": datetime.fromtimestamp(report["finished"]).isoformat()} if report.get("finished") else {}
        session.add_message("assistant", t("Round {n}: {summary}", n=index, summary=text), harness_round=index, **stamp)
        added = True
    if added:
        manager.save(session)
    return added


def open_chat(manager, job):
    directory = lookup(job)
    record = status(directory)
    key = PREFIX + job
    session = manager.get_or_create(key)
    new = "harness_run" not in session.metadata
    if new:
        name = record.get("goal") or "AppWorld"
        session.metadata.update(harness_run=job, model=role_models(record)[0])
        session.set_title(f"Coach · {name[:65]} · {job[:8]}")
        session.add_message(
            "assistant", t("Ask me about this Harness run or send a requirement for an upcoming round.")
        )
    # Older workbench versions kept the conversation in the run directory.
    known = {m.get("harness_message_id") for m in session.messages}
    missing = [m for m in harness_coach.read(job)["messages"] if m["id"] not in known]
    for message in missing:
        _append(session, message)
    from raven.ops.harness_rounds import checkpoints, legacy, report_at

    paths = checkpoints(directory)
    reports = [report_at(p) for p in paths] if paths else [v["report"] for v in legacy(directory, record)]
    if not sync_reports(manager, session, reports) and (new or missing):
        manager.save(session)
    return {"id": key, "title": session.metadata["title"]}


async def reply(manager, session, content, request_id, has_media=False):
    if has_media:
        response = t("Coach can discuss the files selected for this run. Please send your question as text.")
    else:
        body = content.lstrip()
        prefixes = [t_in(lang, "Next round: {text}", text="").strip() for lang in ("en", "zh")]
        direction = next((p for p in prefixes if body.casefold().startswith(p.casefold())), None)
        text = body[len(direction) :].strip() if direction else content
        request_id = request_id or uuid4().hex
        try:
            result = await harness_coach.send(
                session.metadata["harness_run"],
                "direction" if direction else "question",
                text,
                request_id,
                model=session.metadata.get("model"),
            )
        except ValueError as exc:
            response = str(exc)
        else:
            message = next(m for m in result["messages"] if m["id"] == request_id)
            if not any(m.get("harness_message_id") == request_id for m in session.messages):
                _append(session, message, original=content)
                manager.save(session)
            return _receipt(message)
    session.add_message("user", content)
    session.add_message("assistant", response)
    manager.save(session)
    return response
