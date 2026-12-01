"""EverOS multimodal parsing — shared helper behind the ``understand_media`` tool.

Wraps ``everos.memory.extract.parser`` (the same parser EverOS runs during
memory ingest) so the tool layer stays thin and there's a single place that
turns a file into text via EverOS's independent vision/audio model.

The ``everos`` imports are deferred to call time — they pull the optional
``everos[multimodal]`` extra — so importing this module is cheap and safe even
when the extra isn't installed. Configuration (model / endpoint) comes from
EverOS's own ``EVEROS_MULTIMODAL__*`` settings, not from Raven config.
"""

from __future__ import annotations

import base64
import logging
import mimetypes
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

logger = logging.getLogger("raven_everos")

# Extension → modality hint. Only used for the human-readable provenance
# tag; ``everalgo.parser`` itself dispatches by extension/MIME.
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif", ".gif", ".svg"}
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".amr", ".aiff", ".aac", ".ogg", ".flac"}
_DOC_EXTS = {
    ".pdf",
    ".html",
    ".htm",
    ".eml",
    ".docx",
    ".doc",
    ".pptx",
    ".ppt",
    ".xlsx",
    ".xls",
    ".odt",
    ".ods",
    ".odp",
    ".rtf",
    ".pages",
    ".key",
    ".numbers",
}


class MultimodalUnavailableError(RuntimeError):
    """EverOS's multimodal parser/LLM isn't installed, configured, or compatible.

    Raised once for the whole call (not per file) so the tool can surface
    a single actionable message instead of repeating it per attachment.
    """


def _modality_for(ext: str) -> str:
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _DOC_EXTS:
        return "document"
    return "file"


def _content_item(path: Path) -> dict[str, Any]:
    """Build a base64-backed ContentItem dict for ``everalgo.parser``.

    base64 (not ``file://``) keeps the payload self-contained, sidestepping
    a deployment's ``EVEROS_MULTIMODAL__FILE_URI_ALLOW_DIRS`` allowlist.
    """
    raw = path.read_bytes()
    return {
        "type": _modality_for(path.suffix.lower()),
        "base64": base64.b64encode(raw).decode(),
        "ext": path.suffix.lower(),
        "mime": mimetypes.guess_type(str(path))[0] or "",
        "name": path.name,
    }


def _is_http_url(ref: str) -> bool:
    """True if ``ref`` is an ``http``/``https`` URL (vs a local file path)."""
    return urlparse(ref).scheme in ("http", "https")


def _content_item_for(ref: str) -> dict[str, Any]:
    """Build a ContentItem for a local file path or an ``http(s)`` URL.

    URLs become ``uri``-backed items — everalgo fetches them and dispatches
    by the response Content-Type (HTML / PDF / image / ...), so the parser
    stays filesystem-stateless. Local paths become base64-backed items keyed
    by extension. Isolated as a seam so input routing is unit-testable
    without a live LLM.

    Raises:
        FileNotFoundError: ``ref`` is a local path that isn't a regular file.
        OSError: the local file exists but can't be read.
    """
    if _is_http_url(ref):
        return {"type": "url", "uri": ref, "name": ref}
    path = Path(ref).expanduser()
    if not path.is_file():
        raise FileNotFoundError(ref)
    return _content_item(path)


def _build_multimodal_llm() -> Any:
    """Build the ``[multimodal]`` LLM client, or raise when it is unconfigured.

    everos 1.8 removed ``get_multimodal_llm_client``; the parser now takes the
    client explicitly, so this adapter builds it from the same settings section
    the removed singleton read.
    """
    from everos.component.llm import build_llm_provider, resolve_multimodal_config
    from everos.config import load_settings

    return build_llm_provider(resolve_multimodal_config(load_settings()))


async def understand_files(paths: list[str]) -> list[dict[str, Any]]:
    """Parse each input to text via EverOS. Returns one dict per input:
    ``{"path", "name", "text"}`` on success or ``{"path", "name", "error"}``.

    Each input is either a local file path or an ``http(s)`` URL — URLs are
    fetched by everalgo and dispatched by the response Content-Type. Inputs
    are parsed independently so one unsupported/failed item (e.g. a video,
    which EverOS doesn't parse yet) doesn't abort the rest.

    Raises:
        MultimodalUnavailableError: EverOS multimodal extra not installed, the
            multimodal LLM isn't configured (``EVEROS_MULTIMODAL__*``), or its
            parser API no longer matches the call made here.
    """
    try:
        from everos.component.llm import LLMNotConfiguredError
        from everos.component.parser import build_raw_file
        from everos.config import load_settings
        from everos.core.errors import MultimodalNotEnabledError, UnsupportedModalityError
        from everos.memory.extract.parser import (
            enrich_content_items,
            require_multimodal,
        )
    except ImportError as e:
        raise MultimodalUnavailableError(
            f"EverOS multimodal parser not installed (`pip install 'everos[multimodal]'`): {e}"
        ) from e

    try:
        require_multimodal()
        # Build the client once here: enrich_content_items takes the LLM
        # explicitly now, and an unconfigured deployment would otherwise
        # report the same failure once per attachment.
        llm = _build_multimodal_llm()
    except (MultimodalNotEnabledError, LLMNotConfiguredError) as e:
        raise MultimodalUnavailableError(str(e)) from e

    raw_file_builder = partial(build_raw_file, settings_source=load_settings)

    out: list[dict[str, Any]] = []
    for p in paths:
        try:
            item = _content_item_for(p)
        except FileNotFoundError:
            out.append({"path": p, "name": Path(p).name or p, "error": "file not found"})
            continue
        except OSError as e:
            out.append(
                {
                    "path": p,
                    "name": Path(p).name or p,
                    "error": f"cannot read file: {e}",
                }
            )
            continue
        name = item.get("name") or p
        try:
            # Parse one at a time so any failure — an UnsupportedModalityError
            # (unsupported modality / missing system dep), a native-lib error
            # (e.g. SVG needing libcairo), or anything unexpected — is isolated
            # to this item and never aborts the rest of the batch. The broad
            # catch is intentional: this is a best-effort per-item enrichment,
            # not a place to surface bugs.
            await enrich_content_items([item], llm=llm, raw_file_builder=raw_file_builder)
        except UnsupportedModalityError as e:
            out.append({"path": p, "name": name, "error": str(e)})
            continue
        except TypeError as e:
            # Our call no longer matches EverOS's parser API, which is true of
            # every attachment. Degrading it per item would report a version
            # mismatch as "this file could not be understood".
            raise MultimodalUnavailableError(
                f"EverOS's multimodal parser API does not match this Raven build: {e}"
            ) from e
        except Exception as e:  # noqa: BLE001 — per-item isolation is the contract
            logger.warning("understand_media: failed to parse %r (%s)", name, e)
            out.append(
                {
                    "path": p,
                    "name": name,
                    "error": str(e) or type(e).__name__,
                }
            )
            continue
        parsed = item.get("parsed_content")
        if parsed:
            out.append({"path": p, "name": name, "text": parsed})
        else:
            out.append(
                {
                    "path": p,
                    "name": name,
                    "error": item.get("parse_error") or "could not be understood",
                }
            )
    return out


__all__ = ["MultimodalUnavailableError", "understand_files"]
