import errno
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from helpers import GB, volume
from memoria_ferroviaria import errors
from memoria_ferroviaria.config.settings import Settings, load_settings
from memoria_ferroviaria.storage.manager import LAYOUT, StorageManager
from memoria_ferroviaria.storage.volumes import UnsupportedVolumeProbe
from memoria_ferroviaria.utils.lock import single_instance


def test_inicializacao_cria_estrutura_e_registra_volume(manager):
    storage = manager.initialize()
    assert all((storage.root / folder).is_dir() for folder in LAYOUT)
    marker = json.loads(manager.marker_path.read_text("utf-8"))
    assert marker["volume"]["serial"] == "A1B2C3D4"
    assert json.loads(manager.identity_path.read_text("utf-8")) == marker


def test_inicializar_de_novo_mantem_identidade(manager):
    manager.initialize()
    before = manager.marker_path.read_text("utf-8")
    manager.initialize()
    assert manager.marker_path.read_text("utf-8") == before


def test_hd_indisponivel_nao_grava_nada(manager, probe):
    probe.current = None
    with pytest.raises(errors.StorageUnavailable, match="HD externo não encontrado"):
        manager.initialize()
    assert not manager.root.exists()


def test_exige_inicializacao(manager):
    with pytest.raises(errors.StorageNotInitialized, match="init-storage"):
        manager.open()


def test_unidade_com_nome_incorreto(manager, probe):
    probe.current = volume(label="PENDRIVE")
    with pytest.raises(errors.WrongVolume, match="PENDRIVE"):
        manager.initialize()
    assert not manager.root.exists()


def test_outro_disco_com_o_mesmo_nome(manager, probe):
    manager.initialize()
    probe.current = volume(serial="FFFF0000")
    with pytest.raises(errors.WrongVolume, match="FFFF0000"):
        manager.open()


def test_copia_da_pasta_em_outro_disco_sem_registro_local(manager, probe):
    manager.initialize()
    manager.identity_path.unlink()
    probe.current = volume(serial="FFFF0000")
    with pytest.raises(errors.WrongVolume, match="outro disco"):
        manager.open()


@pytest.mark.parametrize("occupant", [None, volume(serial="99999999", label="OUTRO")])
def test_letra_alterada_e_detectada_sem_troca_automatica(manager, probe, occupant):
    manager.initialize()
    probe.current, probe.others = occupant, [volume(mount="F:\\")]
    with pytest.raises(errors.DriveLetterChanged, match=r"F:.*DATA_ROOT"):
        manager.open()


def test_disco_do_sistema_e_recusado(manager, probe):
    probe.system = True
    with pytest.raises(errors.SystemDriveForbidden):
        manager.initialize()
    assert not manager.root.exists()


def test_espaco_insuficiente(manager, probe):
    storage = manager.initialize()
    probe.free = 5 * GB
    with pytest.raises(errors.InsufficientSpace, match="mínimo"):
        manager.open()
    with pytest.raises(errors.InsufficientSpace):
        storage.write_text("control/reports/x.txt", "x")


def test_pasta_preexistente_de_terceiros_e_preservada(manager):
    manager.root.mkdir()
    (manager.root / "filme.mkv").write_text("não é do projeto")
    with pytest.raises(errors.StorageError, match="não pertence ao projeto"):
        manager.initialize()
    assert [p.name for p in manager.root.iterdir()] == ["filme.mkv"]


def test_erro_de_escrita(storage, monkeypatch):
    def fail(self, target):
        raise PermissionError(errno.EACCES, "acesso negado")

    storage.write_text("control/reports/x.txt", "original")
    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(errors.StorageWriteError, match="acesso negado"):
        storage.write_text("control/reports/x.txt", "novo")
    assert storage.path("control/reports/x.txt").read_text() == "original"


def test_disco_cheio_durante_a_gravacao(storage, monkeypatch):
    def fail(self, target):
        raise OSError(errno.ENOSPC, "sem espaço")

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(errors.InsufficientSpace):
        storage.write_text("control/reports/x.txt", "x")


def test_desconexao_durante_a_gravacao(storage, probe, monkeypatch):
    def unplug(self, target):
        probe.current = None
        raise OSError(errno.EIO, "dispositivo ausente")

    monkeypatch.setattr(Path, "replace", unplug)
    with pytest.raises(errors.StorageDisconnected, match="resume"):
        storage.write_text("control/reports/x.txt", "x")


def test_troca_de_disco_entre_gravacoes(storage, probe):
    probe.current = volume(serial="FFFF0000")
    with pytest.raises(errors.StorageDisconnected):
        storage.write_text("control/reports/x.txt", "x")
    assert not storage.path("control/reports/x.txt").exists()


@pytest.mark.parametrize("bad", ["../fora.txt", "/etc/passwd", "C:/x", "a\\..\\b"])
def test_referencia_fora_da_raiz(storage, bad):
    with pytest.raises(errors.StorageError):
        storage.path(bad)


def test_marcador_corrompido_bloqueia(manager):
    manager.initialize()
    manager.marker_path.write_text("{", "utf-8")
    with pytest.raises(errors.StorageNotInitialized, match="corrompido"):
        manager.open()


def test_diagnostico_nao_levanta_excecao(manager, probe):
    probe.current = volume(fs="exFAT")
    manager.initialize()
    by_name = {c.name: c for c in manager.diagnose()}
    assert by_name["Sistema de arquivos"].status == "aviso"
    assert by_name["Escrita"].status == "ok"
    probe.current = None
    assert [c.status for c in manager.diagnose()] == ["falha"]


def test_fora_do_windows_nada_e_liberado(settings, tmp_path):
    manager = StorageManager(settings, UnsupportedVolumeProbe(), tmp_path / "id.json")
    with pytest.raises(errors.StorageUnavailable, match="só funciona no Windows"):
        manager.open()


def test_execucao_unica(storage):
    lock = storage.path("control/execucao.lock")
    with single_instance(lock), pytest.raises(errors.AlreadyRunning), single_instance(lock):
        pass
    with single_instance(lock):
        pass


def test_configuracao_le_env_com_barras_do_windows(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "DATA_ROOT=E:\\MemoriaFerroviaria\nEXPECTED_VOLUME_LABEL=Seagate Portable Drive\n", "utf-8"
    )
    settings = load_settings(env)
    assert str(settings.data_root) == "E:\\MemoriaFerroviaria"
    assert settings.expected_volume_label == "Seagate Portable Drive"
    assert not settings.bulk_download_enabled


@pytest.mark.parametrize("bad", [{"concurrent_requests": 2}, {"download_delay": 1}])
def test_limites_de_acesso_nao_podem_ser_afrouxados(bad):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, data_root="E:\\x", expected_volume_label="x", **bad)


def test_env_ausente_explica_o_que_fazer(tmp_path):
    with pytest.raises(errors.ConfigError, match="copie .env.example"):
        load_settings(tmp_path / ".env")
