"""`ppt_fetch`: bring something from the web into the deck's own materials.

Search finds things; this is what makes one of them usable. Without it a deck can
only be built from files a human already put on disk, which is fine for a paper and
not fine for "make me a deck about X" -- the author can read a page with web_fetch
and then has nowhere to put the figure it found on it.

Where a download lands is decided here rather than asked for, and that is the
point: a document or an image goes into the materials directory, so the next
`ppt_ingest` reads it like any other source and its figures and numbers enter the
fact index. A `.pptx` goes to the project's template slot instead, because a deck
is not a source to quote -- it is a house style to work inside.

The format is decided by looking at the bytes, not by trusting the server. A URL
ending in `.png` that returns HTML, or a `Content-Type: image/png` on a 40MB video,
are both ordinary on the open web; writing either into the materials directory
would fail later somewhere that reads like a bug in the ingest.

A picture's caption comes in with it. Nothing here can see the page a picture sits
on -- the words beside it are in the HTML, not in the bytes -- so the caption is a
parameter, and the author who just read that page with web_fetch is the only thing
holding both. Without it every web figure reached the catalogue with `caption: null`
while a paper's figure arrived with the line printed under it, and a deck given a
marketing banner and no source words captioned it as an architecture diagram.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import zipfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urljoin

import httpx
from loguru import logger

from raven.contracts.tool import Tool
from raven.security.network import DEFAULT_MAX_REDIRECTS
from raven.utils import cairo
from raven_ppt.contracts import Project
from raven_ppt.services.ingest import sources
from raven_ppt.services.template import bind, template_dir
from raven_ppt.tools import _return

MAX_BYTES = 32 * 1024 * 1024
TIMEOUT_S = 60.0
MAX_REDIRECTS = DEFAULT_MAX_REDIRECTS
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class _ResolverTimeoutError(ValueError):
    """The URL judge did not answer within the resolver deadline."""


def _user_agent() -> str:
    """Who is downloading, in the ``name/version (contact)`` form hosts ask for.

    httpx's default ``python-httpx/<version>`` is refused outright by Wikimedia's
    hosts (upload.wikimedia.org, thumb.wikimedia.org, *.wikipedia.org) and by some
    government sites, whose policy is to block generic library agents. One live
    deck had all five of its Commons pictures come back 403 while the same URLs
    answered 200 to an agent that named itself, and the author fell back to curl,
    which lands a picture without its caption.
    """
    try:
        release = version("ppt-engine")
    except PackageNotFoundError:
        release = "0"
    return f"raven-ppt/{release} (+https://github.com/EverMind-AI/Raven)"


USER_AGENT = _user_agent()

# What the bytes may turn out to be, and where each kind belongs.
_DOCUMENT, _IMAGE, _TEMPLATE = "document", "image", "template"

# Long enough for a paper's caption, short enough that a paragraph pasted in is
# not one.
CAPTION_MAX_CHARS = 500
# EXIF 0x010E is `ImageDescription`; a PNG keeps the same thing in a `tEXt` or
# `iTXt` chunk, which Pillow surfaces in `Image.info` under the chunk's keyword.
_EXIF_IMAGE_DESCRIPTION = 0x010E
_TEXT_CHUNK_KEYS = ("Description", "ImageDescription", "Title")
# Said rather than dropped in silence: a caption belongs to one picture, and a
# document holds many.
_CAPTION_ON_A_DOCUMENT = (
    "the caption was not recorded: it describes one picture, and this download is a document. Its own "
    "figures reach the catalogue with the captions their pages print"
)

# Where material lands when this deck has no directory of its own yet.


def _figure_id(deck, path: Path) -> str | None:
    """The id the figure catalogue keys this file under, once ingest has run.

    Handed back because nothing else can be derived from what this tool returns: the
    catalogue keys a picture as `<stem>-<digest>`, and `ppt_figure_inspect` takes those
    ids and nothing else. A measured run fetched ten images, called inspect with the
    filenames it had just passed here, was told none of them was in the catalogue,
    guessed at the digests on its second try and got their length wrong -- two
    iterations spent recovering a string this tool already had.

    None when the catalogue is not there yet or holds no entry for this file, which is
    the state before ingest has read it.
    """
    from raven_ppt.services.ingest.pipeline import CATALOGUE_FILE

    try:
        loaded = json.loads((deck.ingest_dir / CATALOGUE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    assets = loaded.get("assets") if isinstance(loaded, dict) else None
    for name, entry in (assets or {}).items():
        if isinstance(entry, dict) and entry.get("source_file") == path.name:
            return str(name)
    return None


def _why(exc: Exception) -> str:
    """The exception as something to read.

    `httpx.ConnectTimeout("")` renders as the empty string, so the message that
    reached one run was `the download failed: ` with nothing after the colon --
    no cause, no class, nothing to act on.
    """
    said = str(exc).strip()
    return f"{type(exc).__name__}: {said}" if said else type(exc).__name__


def _reach_hint(exc: Exception, proxy: str | None) -> dict[str, str]:
    """What to try when the host was never reached, as opposed to refusing.

    A status is the server talking and needs no hint. A connect or read timeout
    is the network, and on a machine that reaches the internet through a proxy it
    is almost always that this tool is not using one: every client here is built
    `trust_env=False`, so `HTTPS_PROXY` in the environment -- the setting anyone
    would reach for first -- is deliberately ignored and the tool goes direct.
    Measured on one run: three fetches timed out at 50s each while curl through
    the very same proxy answered in 0.86s, and nothing in the refusal said why.
    """
    if isinstance(exc, httpx.HTTPStatusError) or proxy:
        return {}
    if not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout, httpx.PoolTimeout)):
        return {}
    return {
        "hint": "the host was never reached and no proxy is configured. This tool ignores HTTPS_PROXY in "
        "the environment on purpose; set tools.web.proxy in the config instead, which the web tools and "
        "this one all read"
    }


# How many of a batch's downloads run at once.
_FETCH_CONCURRENCY = 4


class PptFetchTool(Tool):
    name = "ppt_fetch"
    description = (
        "Download a source into this deck's materials: a PDF, an image, a text or HTML page, or a "
        ".pptx to use as the template. Search first with web_search, ppt_image_search for pictures, then "
        "fetch what you will actually use -- several at once with urls=[...], one call for the whole list. A document or an image is ingested on arrival, so its text and "
        "figures are in the deck's evidence when this returns; a .pptx is bound as the deck's template. "
        "The format is decided by the bytes rather than by the URL or the server's content type. When you "
        "fetch a picture, pass the words the page printed about it as caption -- that is the only way they "
        "reach the figure catalogue, since nothing here can see the page the picture came off. A picture "
        "comes back with the figure_id the catalogue keys it under; that is what ppt_figure_inspect and a "
        "page's figure take, and it is not the filename you asked for."
    )
    timeout_seconds = 120.0

    def __init__(self, workspace: Path, proxy: str | None = None, ingest: Any | None = None) -> None:
        self.workspace = workspace
        self.proxy = proxy
        self.ingest = ingest

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project": {"type": "string", "description": "the deck project, as given to ppt_prepare"},
                "url": {"type": "string", "description": "http(s) URL of the source"},
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "several sources in one call, fetched together and ingested once: after a search, "
                        "list every URL you will use here instead of one call each -- each call is a model "
                        "round trip, and a live run spent nine of them on fetches alone"
                    ),
                },
                "filename": {
                    "type": "string",
                    "description": (
                        "optional name to save it as; the extension comes from what the bytes actually are, "
                        "whatever you pass"
                    ),
                },
                "caption": {
                    "type": "string",
                    "description": (
                        "for a picture: the source's own words about it -- the caption printed beside it, "
                        "its figure label, its alt text, whatever the fetched page shows "
                        "for it. Copy those words across; do not write your own summary of what you think "
                        "the picture shows. This lands in the figure catalogue as the caption a page may "
                        "credit, so an invented one is a claim about evidence that nobody made. Leave it out "
                        "when the page said nothing"
                    ),
                },
            },
            "required": ["project"],
        }

    async def execute(
        self,
        project: str,
        url: str = "",
        filename: str | None = None,
        caption: str | None = None,
        urls: list[str] | None = None,
        **kwargs: Any,
    ) -> str:
        wanted = [str(u).strip() for u in (urls or []) if str(u).strip()]
        if url and url.strip():
            wanted.insert(0, url.strip())
        if not wanted:
            return _return.failed("nothing to fetch", hint="give url, or urls=[...] for several at once")
        if len(wanted) == 1:
            return await self._fetch_one(project, wanted[0], filename, caption, ingest_after=True)
        try:
            deck = Project(workspace=self.workspace, slug=project)
        except ValueError as exc:
            return _return.failed(str(exc))
        gate = asyncio.Semaphore(_FETCH_CONCURRENCY)
        # One name per url, decided before anything is written. Two sources whose paths
        # end in the same basename -- one.example/image.png and two.example/image.png --
        # both landed on sources/image.png, and `receive` replaced the manifest row and
        # the bytes: two successful rows, one source ingested. The url's own digest is
        # what tells them apart, and it is short enough to stay a name a model can read.
        names = _batch_names(wanted)

        async def one(target: str) -> dict[str, Any]:
            async with gate:
                said = await self._fetch_one(project, target, names[target], None, ingest_after=False)
            try:
                return json.loads(said)
            except ValueError:
                return {"ok": False, "url": target, "error": said[:200]}

        results = list(await asyncio.gather(*(one(target) for target in wanted)))
        read = await self._read(deck)
        failed = [item for item in results if not item.get("ok")]
        asks = []
        if failed:
            asks.append(f"{len(failed)} of {len(results)} fetches failed; the error is on each")
        if not read:
            asks.append("run ppt_ingest so these reach the deck's materials and figure catalogue")
        return _return.done(project=project, results=results, **({"sources_read": read} if read else {}), asks=asks)

    async def _fetch_one(
        self, project: str, url: str, filename: str | None, caption: str | None, *, ingest_after: bool
    ) -> str:
        from raven.security.network import judge_under_deadline, resolver_timeout_reason, validate_url_target

        try:
            deck = Project(workspace=self.workspace, slug=project)
        except ValueError as exc:
            return _return.failed(str(exc))
        # Reads the verdict rather than waiting for a throw: this returns
        # `(ok, why)` and raises nothing, so catching an exception here let every
        # refused address through -- loopback and the cloud metadata endpoint
        # among them -- for as long as the call has been written this way.
        # Off the loop and bounded: the callers gather one of these per URL, so a
        # slow resolver would serialize the gather, and a dead one would hold it.
        verdict = await judge_under_deadline(validate_url_target, url)
        if verdict is None:
            return _return.failed(f"that URL cannot be fetched: {resolver_timeout_reason()}", retryable=True)
        allowed, refusal = verdict
        if not allowed:
            return _return.failed(f"that URL cannot be fetched: {refusal}")

        try:
            payload = await self._download(url)
        except _ResolverTimeoutError as exc:
            return _return.failed(str(exc), retryable=True)
        except httpx.HTTPError as exc:
            return _return.failed(f"the download failed: {_why(exc)}", **_reach_hint(exc, self.proxy))
        except ValueError as exc:
            return _return.failed(str(exc))

        try:
            payload, suffix, kind = _sniff(payload)
        except ValueError as exc:
            return _return.failed(str(exc))

        name = _safe_name(url, filename, suffix)
        if kind == _TEMPLATE:
            destination = template_dir(deck) / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(payload)
            return self._bound(deck, destination, project, url, len(payload))

        # The caller's words beat the file's own metadata: they are what the page
        # printed next to this picture, while an `ImageDescription` field is whatever
        # the file happened to be exported with. The metadata is the fallback for a
        # fetch that arrives with nothing, which is how every web picture arrived
        # before this parameter existed.
        described = (_clean(caption) or _embedded_caption(payload)) if kind == _IMAGE else None

        # Into the deck's own source set, with the URL beside it. There is no
        # `materials_dir` to choose any more: a fetch that could land elsewhere
        # started a second pile, and the ingest that followed replaced the index
        # rather than adding to it -- twice in live runs the source the user supplied
        # left the deck's evidence while sitting on disk.
        source = sources.receive(deck, name, payload, f"{sources.FETCH}{url}", caption=described)
        if source is None:
            return _return.failed(f"nothing here can read a {suffix} file")
        read = await self._read(deck) if ingest_after else 0
        figure_id = _figure_id(deck, source.path) if kind == _IMAGE else None
        return _return.done(
            project=project,
            url=url,
            kind=kind,
            path=str(source.path),
            bytes=len(payload),
            **({"figure_id": figure_id} if figure_id else {}),
            **({"caption": source.caption} if source.caption else {}),
            **({"note": _CAPTION_ON_A_DOCUMENT} if caption and kind != _IMAGE else {}),
            **({"sources_read": read} if read else {}),
            asks=(
                []
                if read or not ingest_after
                else ["run ppt_ingest so this reaches the deck's materials and figure catalogue"]
            ),
        )

    async def _read(self, deck: Project) -> int:
        """Read the deck's sources now that one more has arrived.

        Here rather than left to the author: the reply used to end with "run
        ppt_ingest again", and a run that fetched two papers and forgot would build a
        deck whose evidence did not include them.
        """
        if self.ingest is None:
            return 0
        try:
            outcome = await asyncio.to_thread(self.ingest, deck.sources_dir, deck.ingest_dir)
        except (OSError, ValueError, FileNotFoundError):
            return 0
        return len(outcome.source_files)

    def _bound(self, deck: Project, path: Path, project: str, url: str, size: int) -> str:
        """A downloaded .pptx, prepared the same way one handed over by path is.

        Downloading it and leaving it in the slot was the earlier behaviour, and
        it left the two entry points disagreeing: a template that arrived by URL
        was never prepared, so nothing downstream saw one. Binding here is what
        makes "is there a template?" a question with one answer.
        """
        template = bind(path, deck)
        if template is None:
            path.unlink(missing_ok=True)
            return _return.failed(
                f"{path.name} downloaded but does not open as a presentation",
                url=url,
                bytes=size,
            )
        return _return.done(
            project=project,
            url=url,
            kind=_TEMPLATE,
            template=template.source.name,
            path=str(template.source),
            bytes=size,
            canvas_in=f"{template.inventory.width_in:g}x{template.inventory.height_in:g}",
            example_pages=template.example_pages,
            asks=[
                "call ppt_template with just the project to see the pages this template ships and read "
                "them as python-pptx -- its master, theme, layouts and canvas are the deck's house style now"
            ],
        )

    async def _download(self, url: str) -> bytes:
        """The body, refused before it is held if it is too large to be a source.

        Checked twice: the declared length first, so an oversized file costs
        nothing, and then the bytes as they arrive, because a server may not
        declare one.

        The redirect chain is followed here rather than by the client, because a
        client that follows redirects itself checks the address it was given and
        none of the ones it is sent to: a public URL answering `302 Location:
        http://169.254.169.254/` had the metadata body returned and ingested. Each
        hop is judged before it is requested, and a relative Location is resolved
        against the URL it came from so the hop it names is an absolute URL the
        judge can read. The chain is bounded because it has to end.

        The first hop is judged once more than the others because `_fetch_one`
        has already called `validate_url_target` on it; that verdict is used to
        refuse the fetch, but it discards the addresses, and this loop needs them
        to pin the connection.

        Each hop connects to the address its judge resolved, because judging one
        answer and connecting to a second one is the window rebinding uses: a name
        that answers public to the check and loopback to the client reaches the
        inside while the verdict says it is public. The judge's addresses are
        handed to `_pin_request`, so the connection target is one of them while
        Host and SNI still carry the site's name.
        """
        # `_pin_request` is underscore-private in core, not a published API. This
        # plugin is first-party and ships from the same tree at the same version,
        # so it calls the helper directly and accepts the private coupling. The
        # coupling is this caller's choice; core does not promise the name lasts.
        from raven.security.network import (
            _pin_request,
            judge_resolved_url,
            judge_under_deadline,
            judge_url_target,
            resolver_timeout_reason,
        )

        async with httpx.AsyncClient(
            proxy=self.proxy,
            follow_redirects=False,
            timeout=TIMEOUT_S,
            trust_env=False,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            current = url
            for hop in range(MAX_REDIRECTS + 1):
                # Off the loop and bounded: the judge resolves through the
                # synchronous `socket.getaddrinfo`, which can hold for seconds on
                # a slow resolver -- or never return -- while one process serves
                # every session's turn.
                judge = judge_url_target if hop == 0 else judge_resolved_url
                verdict = await judge_under_deadline(judge, current)
                if verdict is None:
                    raise _ResolverTimeoutError(f"that URL cannot be fetched: {resolver_timeout_reason()}")
                allowed, refusal, addresses = verdict
                if not allowed:
                    raise ValueError(f"that URL cannot be fetched: {refusal}")
                target, pinned = _pin_request(current, addresses)
                async with client.stream("GET", target, **pinned) as response:
                    if response.status_code in _REDIRECT_CODES:
                        location = response.headers.get("location") or ""
                        if not location:
                            raise ValueError(
                                f"that URL cannot be fetched: the redirect from {current} carried no location"
                            )
                        current = urljoin(current, location)
                        continue
                    response.raise_for_status()
                    declared = response.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > MAX_BYTES:
                        raise ValueError(f"that source is {int(declared) // 1_048_576}MB; the limit is 32MB")
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in response.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise ValueError("that source is larger than the 32MB limit")
                        chunks.append(chunk)
                    return b"".join(chunks)
            raise ValueError(f"that URL redirected more than {MAX_REDIRECTS} times")


def _sniff(payload: bytes) -> tuple[bytes, str, str]:
    """(payload, suffix, kind) from the bytes themselves.

    The payload comes back because one kind is not usable as it arrives: a brand
    ships its mark as SVG, python-pptx places raster images only, and an SVG is
    text -- so it fell through to the document branch and a logo was saved as
    `mem0-logo.md` holding path data. The deck that followed had a competitor
    analysis with none of the competitor's marks on it. Rasterised here rather
    than at placement time, because every reader downstream -- the ingest
    catalogue, the figure inspector, the author -- asks the same question of it,
    and one of them answering "it is a document" is what happened.
    """
    if payload.startswith(b"%PDF-"):
        return payload, ".pdf", _DOCUMENT
    if payload.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile as exc:
            raise ValueError("that download is a broken ZIP archive") from exc
        if {"[Content_Types].xml", "ppt/presentation.xml"}.issubset(names):
            return payload, ".pptx", _TEMPLATE
        raise ValueError("that download is a ZIP archive but not a PowerPoint file")
    if (image := _image_suffix(payload)) is not None:
        # A WebP arrives from most image hosts and python-pptx places none of them,
        # so the ingest refused it as unreadable; one run spent three fetches on the
        # same picture that way. It is a raster already, so it becomes the one the deck
        # can place, here, for the same reason the SVG below does.
        if image == ".webp":
            return _as_png(payload), ".png", _IMAGE
        return payload, image, _IMAGE
    text = _as_text(payload)
    if text is None:
        raise ValueError("that download is not a PDF, a PowerPoint file, an image, or text")
    if (raster := _rasterised_svg(payload, text)) is not None:
        return raster, ".png", _IMAGE
    # Markup or not, it is text a reader can use, and the ingest strips the tags.
    # The distinction is kept because the ingest reads the two differently.
    return payload, (".html" if "<html" in text[:2000].casefold() else ".md"), _DOCUMENT


# Wide enough that a mark stays crisp across a title bar, and small enough that a
# logo is not a megabyte. A vector has no size of its own, so one has to be chosen.
SVG_WIDTH_PX = 1600


# The first element of the document, past a byte-order mark and any XML
# declaration, comment or doctype. An HTML page carrying inline `<svg>` icons is a
# page, not a picture, and never reaches the rasteriser.
_SVG_ROOT = re.compile(r"\A\ufeff?\s*(?:<\?.*?\?>\s*|<!--.*?-->\s*|<!doctype[^>]*>\s*)*<svg[\s>/]", re.I | re.S)


def _load_cairosvg() -> tuple[ModuleType | None, str]:
    """`(cairosvg, "")`, or `(None, why)` when it cannot be imported.

    `cairocffi` raises `OSError`, not `ImportError`, when the package is installed
    and the native library is not, so both are caught. Its message lists every
    name it tried, one per line; the first line is the one worth repeating.
    """
    try:
        with cairo.libcairo_reachable():
            import cairosvg
    except (ImportError, OSError) as exc:
        return None, (str(exc).splitlines() or [type(exc).__name__])[0]
    return cairosvg, ""


def _rasterised_svg(payload: bytes, text: str) -> bytes | None:
    """An SVG as PNG bytes, or None when this is not an SVG.

    An SVG that cannot be drawn is refused rather than kept as text. Kept, it was
    saved as a `.md` of path data that the ingest read as a document: no figure id
    came back, nothing was logged, and the deck went without the logo while every
    call reported success.
    """
    if not _SVG_ROOT.match(text[:4096]):
        return None
    cairosvg, missing = _load_cairosvg()
    if cairosvg is None:
        logger.warning("ppt_fetch: an SVG was refused because cairo could not be loaded: {}", missing)
        raise ValueError(
            "that download is an SVG and nothing here can draw it: the native cairo library "
            f"could not be loaded ({missing}); {cairo.install_hint()}"
        )
    try:
        return cairosvg.svg2png(bytestring=payload, output_width=SVG_WIDTH_PX)
    except Exception as exc:  # noqa: BLE001 -- cairosvg raises whatever its XML and CSS parsers raise
        logger.warning("ppt_fetch: an SVG was refused because it would not draw: {!r}", exc)
        raise ValueError(f"that download is an SVG that would not draw: {str(exc) or type(exc).__name__}") from exc


def _as_text(payload: bytes) -> str | None:
    """The payload as text, or None when it only happens to decode as some.

    Decoding as UTF-8 is a weaker test than it looks: a run of control bytes
    decodes cleanly and is not a document. So a NUL anywhere near the start
    disqualifies it outright, and a body that is mostly unprintable is treated as
    the binary it is -- otherwise a truncated video saved as `.md` becomes the
    ingest's problem to explain.
    """
    head = payload[:8192]
    if b"\x00" in head:
        return None
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    sample = text[:8192]
    if not sample.strip():
        return None
    printable = sum(1 for char in sample if char.isprintable() or char in "\t\r\n")
    return text if printable / len(sample) >= 0.95 else None


def _as_png(payload: bytes) -> bytes:
    """The same picture as PNG, with the description the file carried about itself.

    Re-encoding drops the EXIF block, and `_embedded_caption` is what reads the
    description out of a fetch that arrived with no caption -- so the text moves into
    a PNG text chunk it also reads, or the conversion would cost the provenance.
    """
    from PIL import Image, PngImagePlugin

    described = _embedded_caption(payload)
    with Image.open(io.BytesIO(payload)) as image:
        out = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        if described:
            info.add_text("Description", described)
        image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB").save(out, format="PNG", pnginfo=info)
    return out.getvalue()


def _image_suffix(payload: bytes) -> str | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
            fmt = (image.format or "").upper()
    except (ImportError, OSError, ValueError):
        return None
    return {"GIF": ".gif", "JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}.get(fmt)


def _clean(text: str | None) -> str | None:
    """One caption line, or None when there is nothing usable in ``text``.

    Control bytes go first and separately: an EXIF string is NUL-padded, and a
    whitespace collapse leaves those in place -- straight into the catalogue the
    ingest writes and a slide's source note reads.
    """
    if not text:
        return None
    collapsed = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", text)).strip()
    return collapsed[:CAPTION_MAX_CHARS] or None


def _embedded_caption(payload: bytes) -> str | None:
    """The description an image file carries about itself, if it carries one.

    Only what the bytes hold. A page's `alt` text and its `<figcaption>` are not
    here -- they live in the HTML around the picture, which this never sees -- and
    that is why the caller is asked for them rather than this being the whole
    answer. What a real file does sometimes carry is an EXIF `ImageDescription`, or
    a PNG text chunk keyed `Description` or `Title`, both written by whatever
    exported it.
    """
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as image:
            candidates = [image.getexif().get(_EXIF_IMAGE_DESCRIPTION)]
            candidates.extend(image.info.get(key) for key in _TEXT_CHUNK_KEYS)
    except Exception:  # noqa: BLE001 -- metadata this cannot read is metadata this does not have
        return None
    for candidate in candidates:
        if isinstance(candidate, bytes):
            candidate = candidate.decode("utf-8", "replace")
        if isinstance(candidate, str) and (found := _clean(candidate)) is not None:
            return found
    return None


def _batch_names(urls: list[str]) -> dict[str, str | None]:
    """A requested filename per url, distinct wherever two urls would collide.

    Grouped on the name a destination is written under rather than on the url's own
    basename: `_safe_name` replaces every run of characters outside its allowlist with
    a single underscore, so `chart+final.png` and `chart@final.png` are two basenames
    and one destination. The content type decides the trailing suffix and is not known
    until the body arrives, so the stem alone can be compared here -- two urls sharing
    a stem are renamed even where their suffixes would have parted them, which costs a
    longer name and never a lost source.

    The mark goes before the stem's own extension rather than after it, because
    `_safe_name` strips whatever it reads as a suffix from the name handed to it: on
    `image.tar` a trailing mark would have been read as the extension and dropped,
    putting both urls back on one destination.

    `None` where the stem is already unique in this batch, so a single-source batch
    keeps the name the url gave it and only a real collision is renamed.
    """
    stems: dict[str, list[str]] = {}
    for url in urls:
        stems.setdefault(_safe_name(url, None, ""), []).append(url)
    chosen: dict[str, str | None] = {}
    for name, sharing in stems.items():
        if len(sharing) == 1:
            chosen[sharing[0]] = None
            continue
        stem = Path(name).stem or "download"
        suffix = Path(name).suffix
        for url in sharing:
            mark = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
            chosen[url] = f"{stem}-{mark}{suffix}"
    return chosen


def _safe_name(url: str, requested: str | None, suffix: str) -> str:
    raw = Path(requested or url.split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1] or "download")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", raw.name).strip("._")[:120] or "download"
    base = safe[: -len(raw.suffix)] if raw.suffix else safe
    return f"{base or 'download'}{suffix}"
