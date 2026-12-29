import pytest

from helpers import LABEL, FakeProbe, FakeSite
from memoria_ferroviaria.config.settings import AuthorizationScope, Settings
from memoria_ferroviaria.crawler.engine import Engine
from memoria_ferroviaria.crawler.fetcher import Fetcher
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.storage.manager import Storage, StorageManager

_VARIABLES = [name.upper() for name in Settings.model_fields]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """O .env e as variáveis da máquina não podem influenciar os testes."""
    for name in _VARIABLES:
        monkeypatch.delenv(name, raising=False)
    # Verificação de presença do HD a cada operação, sem janela de tolerância.
    monkeypatch.setattr(Storage, "ALIVE_INTERVAL", 0.0)


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None, data_root=tmp_path / "hd" / "Memoria", expected_volume_label=LABEL
    )


@pytest.fixture
def full_settings(settings):
    return settings.model_copy(
        update={
            "bulk_download_enabled": True,
            "authorization_scope": AuthorizationScope.FULL,
            "authorization_reference": "autorização sintética de teste",
        }
    )


@pytest.fixture
def probe():
    return FakeProbe()


@pytest.fixture
def manager(settings, probe, tmp_path):
    (tmp_path / "hd").mkdir()
    return StorageManager(settings, probe, tmp_path / "identidade.json")


@pytest.fixture
def storage(manager):
    return manager.initialize()


@pytest.fixture
def db(storage):
    database = ControlDB(storage)
    yield database
    database.close()


@pytest.fixture
def make_engine(storage, db, full_settings):
    """Cria um motor ligado a um site falso, sem esperas reais."""
    import httpx

    def factory(site: FakeSite, settings=None, sleeps: list | None = None) -> Engine:
        chosen = settings or full_settings
        fetcher = Fetcher(
            chosen,
            transport=httpx.MockTransport(site),
            sleep=(sleeps.append if sleeps is not None else lambda s: None),
        )
        return Engine(chosen, storage, db, fetcher)

    return factory
