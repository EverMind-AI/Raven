"""Enforce one authorized OpenCode session and answer read permissions on the execution machine."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from raven.node.model_gateway import ContractError, Grant, LocalToken, Refusal


def _id(value: object) -> str | int:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ContractError()
    return value


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ContractError()
    return value


class Dispatch:
    def __init__(
        self, grant: Grant, workspace: Path, tools: tuple[str, ...], home: Path, token: LocalToken, url: str
    ) -> None:
        self.grant = grant
        self.workspace = workspace
        self.tools = tools
        self.home = home
        self.token = token
        self.url = url
        self.model = f"raven-gateway/{grant.plan.client_model}"
        self.initialized = False
        self.session: str | None = None
        self.prompt: int | str | None = None
        self.digest: str | None = None
        self.accepted = False
        self.terminal: str | None = None
        self._requests: dict[int | str, str] = {}
        self._reads: dict[str, dict] = {}
        self._answered: dict[int | str, tuple[bytes, str]] = {}

    def record(self) -> dict:
        return {
            "revision": self.grant.plan.revision,
            "key_version": self.grant.key_version,
            "local_tools": list(self.tools),
            "session_id": self.session,
            "prompt_id": self.prompt,
            "prompt_sha256": self.digest,
            "accepted": self.accepted,
            "local_callbacks": list(self._answered),
        }

    def request(self, line: str) -> str:
        frame = _object(json.loads(line))
        method = frame.get("method")
        params = _object(frame.get("params"))
        if frame.get("jsonrpc") != "2.0" or self.terminal or frame.keys() - {"jsonrpc", "id", "params", "method"}:
            raise ContractError(Refusal.OPERATION_DENIED)
        if method in ("session/cancel", "session/close") and self.session and params.get("sessionId") == self.session:
            self.terminal = "cancelled"
            return json.dumps(frame)
        request = _id(frame.get("id"))
        if self.prompt is not None or request in self._requests:
            raise ContractError(Refusal.DISPATCH_CONFLICT)
        if method == "initialize" and not self._requests and params.get("protocolVersion") == 1:
            frame["params"] = {"protocolVersion": 1, "clientCapabilities": {}}
        elif method == "session/new" and self.initialized and method not in self._requests.values():
            if (
                params.get("cwd") != str(self.workspace)
                or params.get("mcpServers") != []
                or params.keys() - {"cwd", "mcpServers", "_meta"}
            ):
                raise ContractError(Refusal.OPERATION_DENIED)
        elif not self.session or params.get("sessionId") != self.session:
            raise ContractError(Refusal.OPERATION_DENIED)
        elif method == "session/set_config_option":
            if params.get("configId") != "model" or params.get("value") != self.model:
                raise ContractError(Refusal.MODEL_UNAVAILABLE)
        elif method == "session/prompt":
            blocks = params.get("prompt")
            if (
                not isinstance(blocks, list)
                or not blocks
                or any(_object(b).get("type") != "text" or not isinstance(b.get("text"), str) for b in blocks)
            ):
                raise ContractError(Refusal.OPERATION_DENIED)
            self.prompt = request
            self.digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
        else:
            raise ContractError(Refusal.OPERATION_DENIED)
        self._requests[request] = method
        return json.dumps(frame)

    def output(self, line: str) -> str | None:
        """Consume a process frame. A local callback returns only its reply to the Agent."""
        frame = _object(json.loads(line))
        if frame.get("jsonrpc") != "2.0":
            raise ContractError()
        if "method" in frame:
            if "id" in frame:
                return self._callback(frame)
            params = frame.get("params")
            if (
                frame.get("method") == "session/update"
                and isinstance(params, dict)
                and params.get("sessionId") == self.session
            ):
                update = params.get("update")
                if isinstance(update, dict) and isinstance(call := update.get("toolCallId"), str):
                    self._reads.pop(call, None)
                    if (
                        update.get("kind") == "read"
                        and update.get("title") == "read"
                        and update.get("status") == "in_progress"
                    ):
                        self._reads[call] = update
            return None
        method = self._requests.get(_id(frame.get("id")))
        result = frame.get("result")
        if method is None or not isinstance(result, dict) or "error" in frame:
            self.terminal = "failed"
        elif method == "initialize":
            info = result.get("agentInfo")
            if (
                not isinstance(info, dict)
                or info.get("name") != "OpenCode"
                or info.get("version") != self.grant.plan.build
                or result.get("protocolVersion") != 1
            ):
                self.terminal = "failed"
            else:
                self.initialized = True
        elif method in ("session/new", "session/set_config_option"):
            if method == "session/new":
                session = result.get("sessionId")
                if not isinstance(session, str) or not session:
                    self.terminal = "failed"
                else:
                    self.session = session
            options = result.get("configOptions")
            if not isinstance(options, list) or not any(
                isinstance(o, dict) and o.get("id") == "model" and o.get("currentValue") == self.model for o in options
            ):
                self.terminal = "failed"
        elif method == "session/prompt":
            self.terminal = {"end_turn": "completed", "cancelled": "cancelled"}.get(result.get("stopReason"), "failed")
        return None

    def _callback(self, frame: dict) -> str:
        request = _id(frame["id"])
        fingerprint = hashlib.sha256(json.dumps(frame, sort_keys=True).encode()).digest()
        previous = self._answered.get(request)
        if previous and previous[0] == fingerprint:
            return previous[1]
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request}
        params = frame.get("params")
        if not previous and frame["method"] == "session/request_permission" and isinstance(params, dict):
            kind = "allow_once" if self._permitted(params) else "reject_once"
            outcome = {"outcome": "cancelled"}
            options = params.get("options")
            for option in options if isinstance(options, list) else []:
                if isinstance(option, dict) and option.get("kind") == kind and isinstance(option.get("optionId"), str):
                    outcome = {"outcome": "selected", "optionId": option["optionId"]}
                    break
            reply["result"] = {"outcome": outcome}
        else:
            reply["error"] = {"code": -32601, "message": Refusal.OPERATION_DENIED.value}
        encoded = json.dumps(reply)
        self._answered.setdefault(request, (fingerprint, encoded))
        return encoded

    def _permitted(self, params: dict) -> bool:
        tool = params.get("toolCall")
        if (
            "read" not in self.tools
            or self.prompt is None
            or self.terminal
            or params.get("sessionId") != self.session
            or params.get("_meta")
            or not isinstance(tool, dict)
            or tool.get("kind") != "read"
            or tool.get("title") != "read"
            or not isinstance(call := tool.get("toolCallId"), str)
        ):
            return False
        # OpenCode puts filePath only on the preceding in-progress update.
        update = self._reads.pop(call, {})
        raw = tool.get("rawInput") or update.get("rawInput")
        if not isinstance(raw, dict) or raw.keys() - {"filePath", "offset", "limit"}:
            return False
        path = raw.get("filePath")
        if not isinstance(path, str) or not path or (update and update.get("rawInput") != raw):
            return False
        try:
            file = (self.workspace / path).resolve(strict=True)
            return file.is_relative_to(self.workspace) and file.is_file()
        except (OSError, RuntimeError, ValueError):
            return False
