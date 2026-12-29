"""Camada de armazenamento: valida o HD externo e concentra toda gravação de dados.

Regra central: nenhum outro módulo escreve no disco sem passar por `Storage`.
"""

import errno
import json
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from memoria_ferroviaria.config.settings import Settings, project_root
from memoria_ferroviaria.errors import (
    DriveLetterChanged,
    InsufficientSpace,
    StorageDisconnected,
    StorageError,
    StorageNotInitialized,
    StorageUnavailable,
    StorageWriteError,
    SystemDriveForbidden,
    WrongVolume,
)
from memoria_ferroviaria.storage.volumes import VolumeInfo, VolumeProbe, default_probe
from memoria_ferroviaria.utils.common import human_size, now_iso

MARKER_NAME = ".memoria-ferroviaria.json"
IDENTITY_NAME = ".storage-identity.json"
LAYOUT = (
    *(f"bronze/{n}" for n in ("html", "images", "documents", "maps", "newspapers", "warc")),
    *(f"silver/{n}" for n in ("stations", "railways", "lines", "municipalities", "media", "pages")),
    *(f"gold/{n}" for n in ("parquet", "sqlite", "exports")),
    *(f"control/{n}" for n in ("inventory", "manifests", "checkpoints", "checksums", "reports")),
    "logs",
    "temp",
    "quarantine",
    "personal",
)
# 112 = ERROR_DISK_FULL, 39 = ERROR_HANDLE_DISK_FULL
_WIN_DISK_FULL = {112, 39}


@dataclass
class Check:
    name: str
    status: str  # "ok", "aviso" ou "falha"
    detail: str
    error: StorageError | None = field(default=None, repr=False)


class StorageManager:
    """Valida o volume e, somente se tudo estiver correto, entrega um `Storage`."""

    def __init__(
        self,
        settings: Settings,
        probe: VolumeProbe | None = None,
        identity_path: Path | None = None,
    ) -> None:
        self.settings = settings
        self.probe = probe or default_probe()
        # Cópia local da identidade: permite reconhecer o HD mesmo se a letra mudar.
        self.identity_path = identity_path or project_root() / IDENTITY_NAME

    # ------------------------------------------------------------------ leitura
    @property
    def root(self) -> Path:
        return self.settings.data_root

    @property
    def marker_path(self) -> Path:
        return self.root / MARKER_NAME

    @staticmethod
    def _read_identity(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text("utf-8"))
            VolumeInfo(**data["volume"])
            return data
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise StorageNotInitialized(
                f"O arquivo de identidade {path} está ilegível ou corrompido ({exc}). "
                "Nada foi gravado. Veja docs/RECOVERY.md."
            ) from exc

    def _find_registered_elsewhere(self) -> VolumeInfo | None:
        identity = self._read_identity(self.identity_path)
        if not identity:
            return None
        registered = VolumeInfo(**identity["volume"])
        return next((v for v in self.probe.list_volumes() if v.same_volume(registered)), None)

    # --------------------------------------------------------------- validações
    def _check_volume(self) -> VolumeInfo:
        """Existência, disco do sistema, identidade e nome."""
        root = self.root
        info = self.probe.info_for(root)
        elsewhere = self._find_registered_elsewhere()
        if elsewhere and (info is None or not elsewhere.same_volume(info)):
            raise DriveLetterChanged(
                f"O HD do projeto está conectado em {elsewhere.mount}, mas DATA_ROOT aponta para "
                f"{root}. Nenhuma unidade foi trocada automaticamente: ajuste a letra no Windows "
                "ou edite DATA_ROOT no .env."
            )
        if info is None:
            raise StorageUnavailable(
                f"HD externo não encontrado em {root}. Conecte o "
                f"'{self.settings.expected_volume_label}' e tente de novo. Nada foi gravado."
            )
        if self.probe.is_system(root):
            raise SystemDriveForbidden(
                f"DATA_ROOT ({root}) fica no disco do sistema. O acervo só pode ser gravado no "
                "HD externo."
            )
        identity = self._read_identity(self.identity_path)
        if identity and not VolumeInfo(**identity["volume"]).same_volume(info):
            raise WrongVolume(
                f"A unidade {info.mount} tem o identificador {info.serial}, diferente do HD "
                f"registrado ({identity['volume']['serial']}). Gravação bloqueada."
            )
        if info.label.strip().casefold() != self.settings.expected_volume_label.strip().casefold():
            raise WrongVolume(
                f"A unidade {info.mount} se chama '{info.label or '(sem nome)'}', mas o esperado "
                f"é '{self.settings.expected_volume_label}'. Se este for mesmo o seu HD, corrija "
                "EXPECTED_VOLUME_LABEL no .env."
            )
        if expected := self.settings.expected_capacity_tb:
            real = self.probe.total_bytes(root) / 1024**4
            if abs(real - expected) > expected * 0.03:
                raise WrongVolume(
                    f"A unidade {info.mount} tem {real:.2f} TB, mas o HD esperado tem "
                    f"{expected:g} TB (EXPECTED_CAPACITY_TB no .env). Gravação bloqueada."
                )
        return info

    def _check_marker(self, info: VolumeInfo) -> dict:
        marker = self._read_identity(self.marker_path)
        if marker is None:
            raise StorageNotInitialized(
                f"O armazenamento em {self.root} ainda não foi inicializado. "
                "Execute: python -m memoria_ferroviaria init-storage"
            )
        if not VolumeInfo(**marker["volume"]).same_volume(info):
            raise WrongVolume(
                f"A pasta {self.root} foi inicializada em outro disco "
                f"({marker['volume']['serial']}); a unidade atual é {info.serial}. "
                "Pode ser uma cópia. Gravação bloqueada."
            )
        local = self._read_identity(self.identity_path)
        if local and local.get("storage_id") != marker.get("storage_id"):
            raise WrongVolume(
                "O identificador do armazenamento não coincide com o registrado neste computador. "
                "Gravação bloqueada."
            )
        return marker

    def _check_space(self) -> int:
        free = self.probe.free_bytes(self.root)
        if free < self.settings.min_free_bytes:
            raise InsufficientSpace(
                f"Espaço livre insuficiente em {self.root}: {human_size(free)} "
                f"(mínimo configurado: {self.settings.min_free_space_gb:g} GB)."
            )
        return free

    @staticmethod
    def _filesystem_check(info: VolumeInfo) -> Check:
        fs = info.filesystem.upper()
        if fs in {"NTFS", "REFS"}:
            return Check("Sistema de arquivos", "ok", f"{info.filesystem} (com journaling)")
        notes = {
            "EXFAT": "sem journaling: uma desconexão abrupta tem risco maior de corrupção",
            "FAT32": "sem journaling e com limite de 4 GB por arquivo",
        }
        return Check(
            "Sistema de arquivos",
            "aviso",
            f"{info.filesystem or 'desconhecido'}: {notes.get(fs, 'não avaliado pelo projeto')}",
        )

    def _write_test(self, folder: Path) -> None:
        probe_file = folder / f"teste-escrita-{uuid.uuid4().hex}.part"
        try:
            with probe_file.open("wb") as handle:
                handle.write(b"memoria-ferroviaria")
                handle.flush()
                os.fsync(handle.fileno())
            if probe_file.read_bytes() != b"memoria-ferroviaria":
                raise OSError("o conteúdo lido difere do gravado")
            probe_file.unlink()
        except OSError as exc:
            raise StorageWriteError(
                f"Sem permissão ou falha de escrita em {folder}: {exc}"
            ) from exc

    def diagnose(self) -> list[Check]:
        """Todas as validações, sem interromper o comando `doctor` na primeira falha."""
        checks: list[Check] = []

        def run(name, func, describe):
            try:
                result = func()
            except StorageError as exc:
                checks.append(Check(name, "falha", str(exc), exc))
                return None
            checks.append(Check(name, "ok", describe(result)))
            return result

        info = run(
            "Volume",
            self._check_volume,
            lambda i: f"{i.mount} '{i.label}', serial {i.serial}, tipo {i.drive_type}",
        )
        if info is None:
            return checks
        checks.append(self._filesystem_check(info))
        run("Espaço livre", self._check_space, human_size)
        marker = run(
            "Identidade registrada",
            lambda: self._check_marker(info),
            lambda m: f"inicializado em {m['initialized_at']}",
        )
        if marker:
            run("Escrita", lambda: self._write_test(self.root / "temp"), lambda _: "permitida")
        else:
            checks.append(Check("Escrita", "aviso", "será testada pelo init-storage"))
        return checks

    # ----------------------------------------------------------- inicialização
    def initialize(self) -> "Storage":
        """Cria a estrutura no HD. Só é chamada depois da confirmação do usuário."""
        info = self._check_volume()
        self._check_space()
        if self.marker_path.exists():
            marker = self._check_marker(info)
        else:
            if self.root.exists() and any(self.root.iterdir()):
                raise StorageError(
                    f"{self.root} já existe, contém arquivos e não pertence ao projeto. "
                    "Nada foi alterado. Mova o conteúdo ou escolha outra pasta em DATA_ROOT."
                )
            marker = {
                "storage_id": str(uuid.uuid4()),
                "initialized_at": now_iso(),
                "layout_version": 1,
                "volume": info.to_dict(),
            }
        try:
            self.root.mkdir(exist_ok=True)
            self._write_test(self.root)
            for folder in LAYOUT:
                (self.root / folder).mkdir(parents=True, exist_ok=True)
            payload = json.dumps(marker, ensure_ascii=False, indent=2)
            # O marcador é o último passo: sem ele, a inicialização não vale.
            if not self.marker_path.exists():
                partial = self.root / "temp" / f"{uuid.uuid4().hex}.part"
                partial.write_text(payload, "utf-8")
                partial.replace(self.marker_path)
        except StorageError:
            raise
        except OSError as exc:
            raise StorageWriteError(f"Falha ao criar a estrutura em {self.root}: {exc}") from exc
        self.identity_path.write_text(payload, "utf-8")
        return self.open()

    def open(self) -> "Storage":
        """Executa todas as validações e devolve o acesso de escrita."""
        info = self._check_volume()
        self._check_marker(info)
        self._check_space()
        self._write_test(self.root / "temp")
        return Storage(self, info)


class Storage:
    """Acesso de escrita a um volume já validado."""

    ALIVE_INTERVAL = 1.0  # segundos entre verificações completas de presença

    def __init__(self, manager: StorageManager, info: VolumeInfo) -> None:
        self.manager = manager
        self.info = info
        self.root = manager.root
        self._last_alive = 0.0

    def path(self, relative: str | PurePosixPath) -> Path:
        """Converte uma referência relativa ('/' como separador) em caminho real."""
        rel = PurePosixPath(relative)
        if rel.is_absolute() or ".." in rel.parts or any(":" in p or "\\" in p for p in rel.parts):
            raise StorageError(f"Referência fora do armazenamento: {relative}")
        return self.root.joinpath(*rel.parts)

    def relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def free_bytes(self) -> int:
        return self.manager.probe.free_bytes(self.root)

    def is_alive(self) -> bool:
        try:
            info = self.manager.probe.info_for(self.root)
            return (
                info is not None
                and info.same_volume(self.info)
                and self.manager.marker_path.exists()
            )
        except (OSError, StorageUnavailable):
            return False

    def ensure_alive(self, *, force: bool = False) -> None:
        if not force and time.monotonic() - self._last_alive < self.ALIVE_INTERVAL:
            return
        if not self.is_alive():
            raise StorageDisconnected(
                "O HD externo foi desconectado ou trocado durante a execução. A operação parou. "
                "Reconecte o HD e execute: python -m memoria_ferroviaria resume"
            )
        self._last_alive = time.monotonic()

    def ensure_space(self, incoming: int = 0) -> None:
        free = self.free_bytes()
        if free - incoming < self.manager.settings.min_free_bytes:
            raise InsufficientSpace(
                f"Gravação interrompida: restam {human_size(free)} e o mínimo configurado é "
                f"{self.manager.settings.min_free_space_gb:g} GB."
            )

    @contextmanager
    def guarded(self) -> Iterator[None]:
        """Traduz erros de disco: desconexão, falta de espaço ou falha de escrita."""
        self.ensure_alive()
        try:
            yield
        except OSError as exc:
            if not self.is_alive():
                raise StorageDisconnected(
                    "O HD externo foi desconectado durante uma gravação. O arquivo parcial será "
                    "descartado na retomada. Reconecte e execute: "
                    "python -m memoria_ferroviaria resume"
                ) from exc
            if exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in _WIN_DISK_FULL:
                raise InsufficientSpace("O HD externo ficou sem espaço livre.") from exc
            raise StorageWriteError(f"Falha de escrita no HD externo: {exc}") from exc

    def read_bytes(self, relative: str) -> bytes:
        """Leitura que distingue arquivo ausente (FileNotFoundError) de HD desconectado."""
        path = self.path(relative)
        try:
            return path.read_bytes()
        except FileNotFoundError:
            self.ensure_alive(force=True)
            raise
        except OSError as exc:
            self.ensure_alive(force=True)
            raise StorageWriteError(f"Falha de leitura no HD externo: {exc}") from exc

    def new_part(self) -> Path:
        return self.root / "temp" / f"{uuid.uuid4().hex}.part"

    def write_text(self, relative: str, text: str) -> Path:
        """Grava UTF-8 de forma atômica: ou o arquivo antigo, ou o novo completo."""
        return self.write_bytes(relative, text.encode("utf-8"))

    def write_bytes(self, relative: str, data: bytes) -> Path:
        """O mesmo que `write_text`, para conteúdo binário."""
        target = self.path(relative)
        with self.guarded():
            self.ensure_space(len(data))
            target.parent.mkdir(parents=True, exist_ok=True)
            part = self.new_part()
            with part.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            part.replace(target)
        return target

    def write_json(self, relative: str, data: object) -> Path:
        return self.write_text(
            relative, json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
        )

    def append_line(self, relative: str, record: dict) -> None:
        """Acrescenta uma linha JSON a um registro que só cresce."""
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self.guarded(), self.path(relative).open("a+b") as f:
            # Uma queda pode ter deixado a última linha pela metade: a nova não se mistura a ela.
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    line = "\n" + line
            f.write(line.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def clean_parts(self) -> int:
        """Remove sobras .part do próprio projeto (nunca arquivos finalizados)."""
        with self.guarded():
            parts = list((self.root / "temp").glob("*.part*"))  # inclui *.part-journal
            for part in parts:
                part.unlink()
        return len(parts)
