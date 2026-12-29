"""Configuração central. É o único lugar em que caminhos e limites são definidos."""

import os
from enum import StrEnum
from pathlib import Path

from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from memoria_ferroviaria import __version__
from memoria_ferroviaria.errors import BulkCollectionDisabled, ConfigError

SITE_HOST = "www.estacoesferroviarias.com.br"
SITE_ALIASES = frozenset({"estacoesferroviarias.com.br", SITE_HOST})
START_URL = f"https://{SITE_HOST}/"


class AuthorizationScope(StrEnum):
    NONE = "none"
    HTML = "html"
    FULL = "full"


def project_root() -> Path:
    """Raiz do código (SSD). A variável MEMORIA_PROJECT_ROOT serve para testes e instalações."""
    override = os.environ.get("MEMORIA_PROJECT_ROOT")
    return Path(override) if override else Path(__file__).resolve().parents[3]


class WarcMode(StrEnum):
    OFF = "off"
    HTML = "html"
    FULL = "full"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file_encoding="utf-8", extra="ignore")

    data_root: Path
    expected_volume_label: str = Field(min_length=1)
    min_free_space_gb: float = Field(default=20, ge=1)

    download_delay: float = Field(default=3, ge=3)
    concurrent_requests: int = Field(default=1, ge=1, le=1)
    download_timeout: float = Field(default=60, gt=0)
    retry_times: int = Field(default=3, ge=0, le=10)
    contact: str = ""
    max_resource_mb: int = Field(default=200, ge=1)
    inventory_limit_max: int = Field(default=200, ge=1, le=1000)

    warc_mode: WarcMode = WarcMode.FULL
    warc_volume_mb: int = Field(default=1000, ge=1, le=4000)
    warc_max_gb: float = Field(default=300, gt=0)

    inventory_pause_seconds: float = Field(default=60, ge=10)
    expected_capacity_tb: float | None = Field(default=None, gt=0)

    log_level: str = "INFO"
    resume_enabled: bool = True

    bulk_download_enabled: bool = False
    authorization_scope: AuthorizationScope = AuthorizationScope.NONE
    authorization_reference: str = ""

    @property
    def min_free_bytes(self) -> int:
        return int(self.min_free_space_gb * 1024**3)

    @property
    def user_agent(self) -> str:
        contact = f"; contato: {self.contact.strip()}" if self.contact.strip() else ""
        return f"MemoriaFerroviaria/{__version__} (preservacao historica, uso pessoal{contact})"

    def bulk_blockers(self) -> list[str]:
        """Motivos que impedem a coleta em massa (lista vazia = liberada)."""
        blockers = []
        if not self.bulk_download_enabled:
            blockers.append("BULK_DOWNLOAD_ENABLED está como false")
        if self.authorization_scope is AuthorizationScope.NONE:
            blockers.append("AUTHORIZATION_SCOPE está como none")
        if not self.authorization_reference.strip():
            blockers.append("AUTHORIZATION_REFERENCE está vazio")
        return blockers

    def require_bulk(self) -> None:
        if blockers := self.bulk_blockers():
            raise BulkCollectionDisabled(
                "Coleta em massa desabilitada: "
                + "; ".join(blockers)
                + ". Defina o escopo de autorização com o responsável pelo site antes de liberar "
                "(veja docs/SOURCE_AND_RIGHTS.md)."
            )


def load_settings(env_file: Path | None = None) -> Settings:
    env_file = env_file or project_root() / ".env"
    try:
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']).upper()}: {e['msg']}" for e in exc.errors()
        )
        hint = "" if env_file.exists() else f" O arquivo {env_file} não existe: copie .env.example."
        raise ConfigError(f"Configuração inválida ({problems}).{hint}") from exc
