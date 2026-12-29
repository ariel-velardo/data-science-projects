"""Consulta aos volumes do sistema. Só leitura: nada aqui altera o disco."""

import os
import shutil
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from memoria_ferroviaria.errors import StorageUnavailable

DRIVE_TYPES = {2: "removível", 3: "fixo", 4: "rede", 5: "óptico", 6: "RAM"}


@dataclass(frozen=True)
class VolumeInfo:
    mount: str
    label: str
    serial: str
    guid: str
    filesystem: str
    drive_type: str = "desconhecido"

    def same_volume(self, other: "VolumeInfo") -> bool:
        """O serial muda ao formatar; o GUID é atribuído pelo Windows desta máquina.

        O serial identifica o volume em qualquer computador, por isso é o critério.
        """
        return self.serial == other.serial

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


class VolumeProbe(Protocol):
    def info_for(self, path: Path) -> VolumeInfo | None: ...
    def list_volumes(self) -> list[VolumeInfo]: ...
    def free_bytes(self, path: Path) -> int: ...
    def total_bytes(self, path: Path) -> int: ...
    def is_system(self, path: Path) -> bool: ...


class WindowsVolumeProbe:
    """Implementação com a API Win32, via ctypes (sem dependência extra)."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetVolumeInformationW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        k32.GetVolumeInformationW.restype = wintypes.BOOL
        k32.GetVolumeNameForVolumeMountPointW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            wintypes.DWORD,
        ]
        k32.GetVolumeNameForVolumeMountPointW.restype = wintypes.BOOL
        k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        k32.GetDriveTypeW.restype = wintypes.UINT
        k32.GetLogicalDrives.restype = wintypes.DWORD
        # Evita a janela "insira um disco" quando a unidade está vazia.
        k32.SetErrorMode(0x0001 | 0x8000)
        self._k32 = k32

    @staticmethod
    def _mount(path: Path) -> str:
        # resolve() segue junções: uma pasta de E: que aponte para C: é vista como C:.
        drive = Path(os.path.realpath(path)).drive
        return f"{drive.upper()}\\" if drive else ""

    def _info(self, mount: str) -> VolumeInfo | None:
        c = self._ctypes
        label, fs, guid = (c.create_unicode_buffer(261) for _ in range(3))
        serial = c.c_ulong()
        ok = self._k32.GetVolumeInformationW(
            mount, label, 261, c.byref(serial), None, None, fs, 261
        )
        if not ok:
            return None
        self._k32.GetVolumeNameForVolumeMountPointW(mount, guid, 261)
        return VolumeInfo(
            mount=mount,
            label=label.value,
            serial=f"{serial.value:08X}",
            guid=guid.value,
            filesystem=fs.value,
            drive_type=DRIVE_TYPES.get(self._k32.GetDriveTypeW(mount), "desconhecido"),
        )

    def info_for(self, path: Path) -> VolumeInfo | None:
        mount = self._mount(path)
        return self._info(mount) if mount else None

    def list_volumes(self) -> list[VolumeInfo]:
        mask = self._k32.GetLogicalDrives()
        mounts = [f"{chr(65 + i)}:\\" for i in range(26) if mask >> i & 1]
        return [info for m in mounts if (info := self._info(m))]

    def free_bytes(self, path: Path) -> int:
        return shutil.disk_usage(self._mount(path)).free

    def total_bytes(self, path: Path) -> int:
        return shutil.disk_usage(self._mount(path)).total

    def is_system(self, path: Path) -> bool:
        mount = self._mount(path)
        system = os.environ.get("SYSTEMDRIVE", "C:").upper() + "\\"
        return mount in {system, "C:\\"}


class UnsupportedVolumeProbe:
    """Fora do Windows não há como confirmar a identidade do HD, então nada é liberado."""

    def _fail(self) -> None:
        raise StorageUnavailable(
            "A validação do HD externo só funciona no Windows. "
            "Neste sistema, apenas os testes sintéticos podem ser executados."
        )

    def info_for(self, path: Path) -> VolumeInfo | None:
        self._fail()

    def list_volumes(self) -> list[VolumeInfo]:
        self._fail()
        return []

    def free_bytes(self, path: Path) -> int:
        self._fail()
        return 0

    total_bytes = free_bytes

    def is_system(self, path: Path) -> bool:
        self._fail()
        return True


def default_probe() -> VolumeProbe:
    return WindowsVolumeProbe() if sys.platform == "win32" else UnsupportedVolumeProbe()
