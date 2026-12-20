"""Discovery caching and config overlay."""

from __future__ import annotations

from src.adapters.base import AgentInfo, AuthLoggedOut, AuthUnknown, ModelInfo
from src.config.settings import AgentSettings, ModelSettings, parse_settings
from src.discovery.service import DiscoveryService
from src.store.agents import NotInstalled
from src.store.store import Store
from tests.fakes import FakeAdapter

DEFAULTS = parse_settings("", "test")


class CountingAdapter(FakeAdapter):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.detections = 0

    async def detect(self) -> AgentInfo | None:
        self.detections += 1
        return await super().detect()


class BrokenAdapter(FakeAdapter):
    async def detect(self) -> AgentInfo | None:
        raise RuntimeError("probe exploded")


async def test_results_are_cached_until_refresh(store: Store) -> None:
    adapter = CountingAdapter()
    service = DiscoveryService({adapter.id: adapter}, store, DEFAULTS)
    first = await service.list()
    await service.list()
    assert adapter.detections == 1
    await service.list(refresh=True)
    assert adapter.detections == 2
    assert first[0].ready
    assert first[0].efforts == ("low", "medium", "high", "turbo")


async def test_not_installed_and_broken_agents_are_listed(store: Store) -> None:
    missing = FakeAdapter("missing", installed=False)
    broken = BrokenAdapter("broken")
    service = DiscoveryService({"missing": missing, "broken": broken}, store, DEFAULTS)
    by_id = {a.id: a for a in await service.list()}
    assert by_id["missing"].auth == NotInstalled()
    assert not by_id["missing"].installed
    assert isinstance(by_id["broken"].auth, AuthUnknown)
    assert "probe exploded" in by_id["broken"].auth.reason


async def test_logged_out_agent_is_not_ready(store: Store) -> None:
    adapter = FakeAdapter(info_overrides={"auth": AuthLoggedOut()})
    status = await DiscoveryService({"fake": adapter}, store, DEFAULTS).get("fake")
    assert status is not None
    assert status.installed
    assert not status.ready


async def test_get_unknown_agent(store: Store) -> None:
    assert await DiscoveryService({}, store, DEFAULTS).get("nope") is None


async def test_config_overrides_efforts_and_models(store: Store) -> None:
    adapter = FakeAdapter("alpha")  # config only accepts known agent ids
    settings = DEFAULTS.model_copy(
        update={
            "agents": {
                "alpha": AgentSettings(
                    efforts=("low", "high"),
                    models=(
                        ModelSettings(id="fake-model", efforts=("high",), description="narrowed"),
                        ModelSettings(id="brand-new"),
                    ),
                )
            }
        }
    )

    status = await DiscoveryService({"alpha": adapter}, store, settings).get("alpha")
    assert status is not None
    assert status.efforts == ("low", "high")
    assert status.efforts_source == "config"
    assert status.find_model("fake-model") == ModelInfo(
        "fake-model", efforts=("high",), source="config", description="narrowed"
    )
    assert status.efforts_for("fake-model") == ("high",)
    assert status.efforts_for("brand-new") == ("low", "high")  # inherits agent levels
    assert status.efforts_for("fake-small") == ("low",)  # model's own list from the agent
    assert status.efforts_for(None) == ("low", "high")
    # The cache keeps what the agent reported; config is applied on read.
    cached = store.agents.get("alpha")
    assert cached is not None
    assert cached.efforts == ("low", "medium", "high", "turbo")
