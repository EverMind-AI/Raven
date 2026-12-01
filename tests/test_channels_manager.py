"""Tests for raven.gateway.manager.ChannelManager — spec-based init
(incl. the missing-dependency / ImportError path), allow_from validation, and
status accessors. Outbound delivery moved to the spine outlets (no longer the
manager's job)."""

from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace

import pytest

from raven.channels.base import ChannelBase
from raven.channels.contract import Capabilities, ChannelSpec
from raven.config.schema import ProvidersConfig
from raven.gateway.manager import ChannelManager, missing_dep_hint


class _FakeChannel:
    def __init__(self, config):
        self.config = config
        self._running = False
        self.transcription_api_key = ""

    @property
    def is_running(self) -> bool:
        return self._running

    async def start(self) -> None:  # pragma: no cover - not exercised
        self._running = True

    async def stop(self) -> None:  # pragma: no cover - not exercised
        self._running = False

    async def send(self, chat_id, content, media=None) -> None:  # pragma: no cover
        pass


def _spec(factory, display_name="Fake", interactive_login=False) -> ChannelSpec:
    return ChannelSpec(
        display_name=display_name,
        factory=factory,
        capabilities=Capabilities(interactive_login=interactive_login),
    )


def _config(channels=None):
    chan = SimpleNamespace()
    for name, section in (channels or {}).items():
        setattr(chan, name, section)
    return SimpleNamespace(
        providers=ProvidersConfig.model_validate({"groq": {"apiKey": "gk"}}),
        channels=chan,
    )


def _manager(monkeypatch, specs, config) -> ChannelManager:
    monkeypatch.setattr("raven.channels.registry.discover_specs", lambda: specs)
    return ChannelManager(config)


# ── _init_channels ────────────────────────────────────────────────────


def test_init_builds_enabled_channel_and_sets_groq_key(monkeypatch):
    mgr = _manager(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    assert mgr.enabled_channels == ["fake"]
    assert mgr.channels["fake"].transcription_api_key == "gk"  # set by manager


def test_init_skips_disabled_channel(monkeypatch):
    mgr = _manager(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=False, allow_from=["*"])}),
    )
    assert mgr.channels == {}


def test_init_disables_channel_on_missing_dependency(monkeypatch):
    """A channel whose factory can't import its SDK is disabled, not fatal."""

    def boom(config):
        raise ImportError("No module named 'botpy'")

    mgr = _manager(
        monkeypatch,
        {"fake": _spec(boom)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    assert "fake" not in mgr.channels  # disabled, construction did not raise


def test_validate_allow_from_rejects_empty(monkeypatch):
    with pytest.raises(SystemExit):
        _manager(
            monkeypatch,
            {"fake": _spec(_FakeChannel)},
            _config({"fake": SimpleNamespace(enabled=True, allow_from=[])}),
        )


# ── missing_dep_hint (install-mode / OS split) ───────────────────────

_EDITABLE_JSON = '{"url": "file:///src", "dir_info": {"editable": true}}'
_WHEEL_JSON = '{"url": "https://x/raven-0.1.2.whl", "archive_info": {}}'


def _patch_direct_url(monkeypatch, read_text_result):
    class _Dist:
        def read_text(self, name):
            return read_text_result

    monkeypatch.setattr("raven.gateway.manager.distribution", lambda pkg: _Dist())


def test_hint_editable_syncs_the_umbrella_extra_inexactly(monkeypatch):
    """Editable checkout -> the umbrella extra, and --inexact so syncing one
    channel's SDK in does not uninstall every other channel's."""
    _patch_direct_url(monkeypatch, _EDITABLE_JSON)
    hint = missing_dep_hint()
    assert hint == "Run: uv sync --inexact --extra channels"
    assert "--extra channel-" not in hint


@pytest.mark.parametrize(
    "raw",
    [
        _WHEEL_JSON,  # archive_info: no 'dir_info' key -> .get chain must not KeyError
        None,  # direct_url.json absent -> read_text returns None
        '{"url": "file:///x", "dir_info": {}}',  # dir_info present, 'editable' missing
        "{}",  # empty object
        "{not valid json",  # corrupt file -> JSONDecodeError must be swallowed
    ],
    ids=["wheel", "absent", "dir_info_no_editable", "empty", "malformed"],
)
def test_hint_non_editable_points_to_installer(monkeypatch, raw):
    """Any non-editable / malformed direct_url.json -> installer hint, never raises."""
    _patch_direct_url(monkeypatch, raw)
    monkeypatch.setattr("raven.gateway.manager.sys.platform", "linux")
    hint = missing_dep_hint()
    assert "uv sync" not in hint
    assert "install.sh" in hint


def test_hint_package_not_found_points_to_installer(monkeypatch):
    """raven distribution not found -> installer hint, no exception."""

    def _raise(pkg):
        raise PackageNotFoundError(pkg)

    monkeypatch.setattr("raven.gateway.manager.distribution", _raise)
    monkeypatch.setattr("raven.gateway.manager.sys.platform", "darwin")
    assert "install.sh" in missing_dep_hint()


@pytest.mark.parametrize(
    "platform, marker",
    [("win32", "raw.githubusercontent.com"), ("darwin", "install.sh"), ("linux", "install.sh")],
)
def test_hint_installer_matches_os(monkeypatch, platform, marker):
    """Wheel install picks the installer for the running OS (irm vs curl)."""
    _patch_direct_url(monkeypatch, _WHEEL_JSON)
    monkeypatch.setattr("raven.gateway.manager.sys.platform", platform)
    assert marker in missing_dep_hint()


@pytest.mark.parametrize(
    "direct_url, platform, expected",
    [
        (_EDITABLE_JSON, "linux", "uv sync --inexact --extra channels"),
        (_WHEEL_JSON, "linux", "install.sh"),
        (_WHEEL_JSON, "win32", "raw.githubusercontent.com"),
    ],
    ids=["editable", "wheel-unix", "wheel-win"],
)
def test_init_warning_carries_install_hint(monkeypatch, direct_url, platform, expected):
    """A channel disabled by ImportError logs the mode-correct install hint."""
    from loguru import logger

    _patch_direct_url(monkeypatch, direct_url)
    monkeypatch.setattr("raven.gateway.manager.sys.platform", platform)

    def boom(config):
        raise ImportError("No module named 'lark_oapi'")

    lines: list[str] = []
    sink_id = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        _manager(
            monkeypatch,
            {"feishu": _spec(boom)},
            _config({"feishu": SimpleNamespace(enabled=True, allow_from=["*"])}),
        )
    finally:
        logger.remove(sink_id)

    warning = "".join(lines)
    assert "feishu channel disabled" in warning
    assert expected in warning


def test_init_warning_replaces_the_generic_hint_for_a_missing_crypto_backend(monkeypatch):
    """The umbrella extra installs the SDK, not its crypto backend, so re-running
    the sync cannot fix this. The warning carries the backend's own remedy."""
    from loguru import logger

    from raven.channels.adapters.matrix.spec import MISSING_E2EE_BACKEND_REASON, MissingE2eeBackendError

    _patch_direct_url(monkeypatch, _EDITABLE_JSON)

    def boom(config):
        raise MissingE2eeBackendError(MISSING_E2EE_BACKEND_REASON)

    lines: list[str] = []
    sink_id = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        _manager(
            monkeypatch,
            {"matrix": _spec(boom)},
            _config({"matrix": SimpleNamespace(enabled=True, allow_from=["*"])}),
        )
    finally:
        logger.remove(sink_id)

    warning = "".join(lines)
    assert "matrix channel disabled" in warning
    assert MISSING_E2EE_BACKEND_REASON in warning
    assert "uv sync --inexact --extra channels" not in warning


# ── status / accessors ────────────────────────────────────────────────


def test_get_status_and_get_channel(monkeypatch):
    mgr = _manager(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    mgr.channels["fake"]._running = True
    assert mgr.get_status() == {"fake": {"enabled": True, "running": True}}
    assert mgr.get_channel("fake") is mgr.channels["fake"]
    assert mgr.get_channel("nope") is None


# ── missing_dependency_channels (read-only probe for status / doctor) ──


def test_missing_dependency_channels_reports_only_enabled_import_failures(monkeypatch):
    """An enabled channel whose SDK is absent is reported; a disabled one is not,
    and neither is a channel that fails to build for some other reason -- that is
    a different diagnosis than "install the dependency"."""
    from raven.gateway.manager import missing_dependency_channels

    def no_sdk(config):
        raise ImportError("No module named 'telegram'")

    def other_failure(config):
        raise ValueError("bad token")

    monkeypatch.setattr(
        "raven.channels.registry.discover_specs",
        lambda: {
            "telegram": _spec(no_sdk),
            "discord": _spec(no_sdk),
            "slack": _spec(other_failure),
        },
    )
    config = _config(
        {
            "telegram": SimpleNamespace(enabled=True, allow_from=["*"]),
            "discord": SimpleNamespace(enabled=False, allow_from=["*"]),
            "slack": SimpleNamespace(enabled=True, allow_from=["*"]),
        }
    )

    assert missing_dependency_channels(config) == ["telegram"]


def test_missing_dependency_channels_probes_with_the_dispensed_view(monkeypatch):
    """The probe builds exactly what ``_init_channels`` builds. On the raw
    section a factory that reads declared cargo dies on a plain-dict extra
    before it reaches its SDK import, the other-failure swallow eats that, and
    the missing dependency this probe exists to see goes unreported."""
    from raven.gateway.manager import missing_dependency_channels

    def reads_cargo_then_fails_import(section):
        assert section.mention.require_in_groups is True
        raise ImportError("No module named 'mochat_sdk'")

    spec = ChannelSpec(
        display_name="Fake",
        factory=reads_cargo_then_fails_import,
        capabilities=Capabilities(),
        config_schema={
            "mention": {
                "type": "object",
                "fields": {"require_in_groups": {"type": "boolean", "default": True}},
            },
        },
    )
    monkeypatch.setattr("raven.channels.registry.discover_specs", lambda: {"fake": spec})
    monkeypatch.setattr("raven.config.loader.channel_cargo_slice", lambda name: {})
    config = _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])})

    assert missing_dependency_channels(config) == ["fake"]


def test_missing_dependency_probe_keeps_every_channel_in_registry_order(monkeypatch):
    """Two enabled channels that cannot start each keep their own reason.

    The E2EE channel must not swallow the other one's remedy: the generic SDK
    hint is still owed because a second channel is genuinely missing its SDK,
    and the order the probe answers in is the registry's, not sorted alphabetically.
    """
    from raven.channels.adapters.matrix.spec import MISSING_E2EE_BACKEND_REASON, MissingE2eeBackendError
    from raven.gateway.manager import missing_dependency_channels, missing_dependency_errors, missing_dependency_reasons

    def no_crypto(config):
        raise MissingE2eeBackendError(MISSING_E2EE_BACKEND_REASON)

    def no_sdk(config):
        raise ImportError("No module named 'telegram'")

    monkeypatch.setattr(
        "raven.channels.registry.discover_specs",
        lambda: {"zeta": _spec(no_crypto), "alpha": _spec(no_sdk)},
    )
    config = _config(
        {
            "zeta": SimpleNamespace(enabled=True, allow_from=["*"]),
            "alpha": SimpleNamespace(enabled=True, allow_from=["*"]),
        }
    )

    reasons = missing_dependency_reasons(config)
    assert list(reasons) == ["zeta", "alpha"], "registry order, not sorted()"
    assert list(missing_dependency_channels(config)) == ["zeta", "alpha"]
    assert reasons["zeta"] == MISSING_E2EE_BACKEND_REASON
    assert "telegram" in reasons["alpha"]

    from raven.gateway.manager import needs_channel_sdk_hint

    assert needs_channel_sdk_hint(missing_dependency_errors(config).values()) is True


def test_sdk_hint_judges_the_error_type_not_the_message(monkeypatch):
    """A rewording of the E2EE remedy must not turn the generic hint back on."""
    from raven.channels.adapters.matrix.spec import MissingE2eeBackendError
    from raven.gateway.manager import needs_channel_sdk_hint

    assert needs_channel_sdk_hint([ImportError("No module named 'telegram'")]) is True
    assert needs_channel_sdk_hint([MissingE2eeBackendError("some other wording")]) is False


def test_missing_dependency_reason_has_a_placeholder_for_an_empty_message(monkeypatch):
    """``str(ImportError())`` is "", which renders a bare ``channel:`` line."""

    def silent(config):
        raise ImportError()

    monkeypatch.setattr("raven.channels.registry.discover_specs", lambda: {"fake": _spec(silent)})
    config = _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])})

    from raven.gateway.manager import missing_dependency_reasons

    assert missing_dependency_reasons(config) == {"fake": "(no detail)"}


# ── start_one / stop_one (a channel enabled while the gateway runs) ────


def _hot(monkeypatch, specs, launch_config, disk_config):
    """A manager launched with ``launch_config`` while config on disk now says
    ``disk_config`` -- the shape a hot start actually happens in: the switch was
    written by another process after this gateway booted."""
    mgr = _manager(monkeypatch, specs, launch_config)
    monkeypatch.setattr("raven.config.loader.load_config", lambda: disk_config)
    return mgr


@pytest.mark.asyncio
async def test_start_one_builds_a_channel_enabled_after_launch(monkeypatch):
    """The whole point: the flag was written by the page's own process, so the
    section has to be re-read from disk. Reading self.config would find the
    channel still off and refuse to start it."""
    started = []
    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=False, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    assert mgr.enabled_channels == []
    mgr.on_started = started.append

    retired: list[str] = []

    async def note(name: str) -> None:
        retired.append(name)

    mgr.on_stopped = note

    assert await mgr.start_one("fake") == "started"
    assert mgr.enabled_channels == ["fake"]
    # The outlet hook fires with the new channel: without it the channel
    # receives and every reply to it is dropped by the hub.
    assert started == [mgr.channels["fake"]]
    assert mgr.channels["fake"].transcription_api_key == "gk"
    assert await mgr.stop_one("fake") == "stopped"
    assert mgr.enabled_channels == []
    # And the outlet is retired with it. The hub's worker is resident and holds
    # the adapter it started with, so a stop that left the outlet registered
    # meant the next start received on the new adapter and replied through the
    # stopped one.
    assert retired == ["fake"]


@pytest.mark.asyncio
async def test_start_one_dispenses_declared_cargo_before_the_factory(monkeypatch):
    """A declaring channel hot-started by the control plane must receive the
    same door-dispensed view `_init_channels` hands out. On the raw section a
    declared nested table is a plain dict extra, so the adapter's attribute
    read (`config.mention.require_in_groups`) breaks on the first matching
    message rather than at start."""
    spec = ChannelSpec(
        display_name="Fake",
        factory=_FakeChannel,
        capabilities=Capabilities(),
        config_schema={
            "mention": {
                "type": "object",
                "fields": {"require_in_groups": {"type": "boolean", "default": True}},
            },
        },
    )
    mgr = _hot(
        monkeypatch,
        {"fake": spec},
        _config({"fake": SimpleNamespace(enabled=False, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    monkeypatch.setattr(
        "raven.config.loader.channel_cargo_slice",
        lambda name: {"mention": {"requireInGroups": False}},
    )

    assert await mgr.start_one("fake") == "started"
    config = mgr.channels["fake"].config
    assert config.mention.require_in_groups is False
    assert config.enabled is True


@pytest.mark.asyncio
async def test_start_one_answers_bad_config_when_the_door_refuses(monkeypatch):
    """Cargo the declaration refuses is a state the caller draws, not an
    exception escaping to the control-plane frame handler: the door's message
    names the owner and key in the log, and the gateway keeps running."""
    spec = ChannelSpec(
        display_name="Fake",
        factory=_FakeChannel,
        capabilities=Capabilities(),
        config_schema={"port": {"type": "integer", "default": 1}},
    )
    mgr = _hot(
        monkeypatch,
        {"fake": spec},
        _config({"fake": SimpleNamespace(enabled=False, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    monkeypatch.setattr(
        "raven.config.loader.channel_cargo_slice",
        lambda name: {"port": "not-a-number"},
    )

    assert await mgr.start_one("fake") == "bad_config"
    assert "fake" not in mgr.channels
    assert mgr.enabled_channels == []


@pytest.mark.asyncio
async def test_start_one_answers_rather_than_raising_for_every_refusal(monkeypatch):
    """Each of these is a state the caller draws. An empty allowFrom is fatal at
    start-up (SystemExit); a live gateway must answer instead of dying."""

    def no_sdk(config):
        raise ImportError("No module named 'telegram'")

    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_FakeChannel), "telegram": _spec(no_sdk)},
        _config({"fake": SimpleNamespace(enabled=False, allow_from=["*"])}),
        _config(
            {
                "fake": SimpleNamespace(enabled=False, allow_from=["*"]),
                "telegram": SimpleNamespace(enabled=True, allow_from=["*"]),
                "deny": SimpleNamespace(enabled=True, allow_from=[]),
            }
        ),
    )
    assert await mgr.start_one("fake") == "disabled"
    assert await mgr.start_one("nope") == "unknown"
    assert await mgr.start_one("telegram") == "missing_dep"
    monkeypatch.setattr(
        "raven.channels.registry.discover_specs",
        lambda: {"deny": _spec(_FakeChannel)},
    )
    assert await mgr.start_one("deny") == "deny_all"
    assert mgr.enabled_channels == []
    assert await mgr.stop_one("fake") == "absent"


@pytest.mark.asyncio
async def test_hot_start_warning_replaces_the_generic_hint_for_a_missing_crypto_backend(monkeypatch):
    """The switch pressed in the app reaches the same warning path as launch."""
    from loguru import logger

    from raven.channels.adapters.matrix.spec import MISSING_E2EE_BACKEND_REASON, MissingE2eeBackendError

    def no_crypto(config):
        raise MissingE2eeBackendError(MISSING_E2EE_BACKEND_REASON)

    mgr = _hot(
        monkeypatch,
        {"matrix": _spec(no_crypto)},
        _config({"matrix": SimpleNamespace(enabled=False, allow_from=["*"])}),
        _config({"matrix": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    _patch_direct_url(monkeypatch, _EDITABLE_JSON)

    lines: list[str] = []
    sink_id = logger.add(lambda m: lines.append(str(m)), level="WARNING")
    try:
        assert await mgr.start_one("matrix") == "missing_dep"
    finally:
        logger.remove(sink_id)

    warning = "".join(lines)
    assert "matrix channel not started" in warning
    assert MISSING_E2EE_BACKEND_REASON in warning
    assert "uv sync --inexact --extra channels" not in warning


@pytest.mark.asyncio
async def test_start_one_is_idempotent(monkeypatch):
    """Turning on an entrance that is already on changes nothing: the page asks
    to start on every apply, and a working adapter must survive the second one.
    A write that changed what the adapter was built with asks for a restart
    instead -- that is `restart_one`, below, not this."""
    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    first = mgr.channels["fake"]
    await first.start()
    assert await mgr.start_one("fake") == "already"
    assert mgr.channels["fake"] is first


@pytest.mark.asyncio
async def test_start_one_rebuilds_an_adapter_whose_start_gave_up(monkeypatch):
    """The state the reader gets stuck in: a scan login nobody completed.

    weixin gives up after the code expires three times, leaving the adapter in
    the table with `is_running` false -- and while "already" covered that, the
    entrance could never be started again without restarting the gateway. The
    row said "not started" and the one button offering to fix it did nothing.
    """
    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    dead = mgr.channels["fake"]
    retired: list[str] = []
    mgr.on_stopped = _async_collect(retired)
    assert dead.is_running is False

    assert await mgr.start_one("fake") == "started"
    assert mgr.channels["fake"] is not dead, "it handed back the adapter that had given up"
    # The dead one is retired properly on the way out, outlet included: the hub
    # worker holds the adapter it was registered with, so a rebuild that left
    # the old outlet in place would receive on the new adapter and reply on the
    # old one.
    assert retired == ["fake"]
    await mgr.stop_all()


@pytest.mark.asyncio
async def test_start_one_leaves_an_adapter_that_is_still_coming_up_alone(monkeypatch):
    """The launch path is a task per channel that returns only when the adapter
    stops, and mid-launch `is_running` is false for a channel that is perfectly
    fine -- weixin is not running while it waits for the first code. Rebuilding
    then would be a page write killing the gateway's own start.

    Driven through `start_all`, not by planting a task: what makes the two states
    distinguishable at all is that the launch records its tasks where `start_one`
    looks, and a test that plants one proves nothing about that.
    """
    import asyncio

    entered = asyncio.Event()
    forever: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    class _SlowChannel(_FakeChannel):
        async def start(self) -> None:
            entered.set()
            await forever

    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_SlowChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    coming_up = mgr.channels["fake"]
    launch = asyncio.create_task(mgr.start_all())
    await asyncio.wait_for(entered.wait(), timeout=2)
    assert coming_up.is_running is False, "the fake must not look running, or nothing is being tested"
    try:
        assert await mgr.start_one("fake") == "already"
        assert mgr.channels["fake"] is coming_up
    finally:
        forever.set_result(None)
        await asyncio.wait_for(launch, timeout=2)
    # And the record does not outlive the start it describes: a finished task
    # left in the table is a channel that looks like it is still coming up.
    assert "fake" not in mgr._tasks


@pytest.mark.asyncio
async def test_restart_one_rebuilds_a_running_adapter(monkeypatch):
    """A credential corrected on a channel that is running reaches config and
    nothing else: the adapter holds the slice it was built with and re-reads
    none of it, so the page's save was a write to disk and a silent no-op on the
    entrance it was meant to fix."""
    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_FakeChannel)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    first = mgr.channels["fake"]
    await first.start()
    started: list[object] = []
    retired: list[str] = []
    mgr.on_started = started.append
    mgr.on_stopped = _async_collect(retired)

    assert await mgr.restart_one("fake") == "started"
    rebuilt = mgr.channels["fake"]
    assert rebuilt is not first, "it handed back the adapter that still holds the old credential"
    assert first.is_running is False
    # The old adapter's outlet goes with it and the new one's is registered:
    # the hub's worker is resident, so a rebuild that skipped either would
    # receive on one adapter and reply through the other.
    assert retired == ["fake"]
    assert started == [rebuilt]
    await mgr.stop_one("fake")


@pytest.mark.asyncio
async def test_a_start_that_raises_leaves_the_adapter_stopped_and_restartable(monkeypatch):
    """Adapters raise from inside start() -- a rejected token, a refused socket
    -- after the running flag is already up, and the manager used only to log
    it: the object stayed in the table reading as running, so the row drew green
    on a channel that had never started and every later attempt met "already".
    """

    class _Refused(ChannelBase):
        name = "fake"

        def __init__(self, config):
            super().__init__(config)
            self.stopped = False

        async def start(self) -> None:
            self._running = True
            raise RuntimeError("the token was rejected by the server")

        async def stop(self) -> None:
            # A half-built adapter's teardown, which is the usual shape of one:
            # it refuses before it reaches anything, the flag included.
            self.stopped = True
            raise RuntimeError("this updater is not running")

        async def send(self, chat_id, content, media=None) -> None:  # pragma: no cover
            pass

    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_Refused)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    refused = mgr.channels["fake"]

    await mgr.start_all()

    assert refused.stopped is True, "the manager never asked it to stand down"
    assert refused.is_running is False
    assert await mgr.start_one("fake") == "started"
    assert mgr.channels["fake"] is not refused
    await mgr.stop_one("fake")


@pytest.mark.asyncio
async def test_a_stop_and_a_start_arriving_together_do_not_cross(monkeypatch):
    """Both hops arrive as their own task -- the page's transport dispatches
    each frame, and the row's switch is fire-and-forget -- so a reader
    double-tapping it had them overlap. The stop resumed after the start had
    installed a new adapter and retired the outlet it had just registered, by
    name: a channel reading as running with nothing listening, every reply
    dropped for want of an outlet.
    """
    import asyncio

    entered = asyncio.Event()
    stopping_now = asyncio.Event()

    class _SlowStop(_FakeChannel):
        async def start(self) -> None:
            self._running = True
            entered.set()
            await asyncio.Event().wait()

        async def stop(self) -> None:
            self._running = False
            stopping_now.set()
            await asyncio.sleep(0.05)

    mgr = _hot(
        monkeypatch,
        {"fake": _spec(_SlowStop)},
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
        _config({"fake": SimpleNamespace(enabled=True, allow_from=["*"])}),
    )
    first = mgr.channels["fake"]
    # One list for both hooks: what went wrong is the order, and two lists
    # cannot see it.
    events: list[str] = []
    mgr.on_started = lambda _ch: events.append("started")

    async def retire(_name: str) -> None:
        events.append("stopped")

    mgr.on_stopped = retire

    launch = asyncio.create_task(mgr.start_all())
    await asyncio.wait_for(entered.wait(), timeout=2)
    stop = asyncio.create_task(mgr.stop_one("fake"))
    await asyncio.wait_for(stopping_now.wait(), timeout=2)
    start = asyncio.create_task(mgr.start_one("fake"))
    assert await asyncio.wait_for(asyncio.gather(stop, start), timeout=2) == ["stopped", "started"]

    assert events == ["stopped", "started"], "the stop retired the outlet the start had just registered"
    survivor = mgr.channels["fake"]
    assert survivor is not first
    # The cancelled task's done callback runs a tick after the cancel, and that
    # tick is where a record kept by name alone took the new start's with it.
    await asyncio.sleep(0.01)
    alive = mgr._tasks.get("fake")
    assert alive is not None and not alive.done()
    await mgr.stop_one("fake")
    await asyncio.wait_for(launch, timeout=2)


def _async_collect(sink: list[str]):
    async def _on_stopped(name: str) -> None:
        sink.append(name)

    return _on_stopped
