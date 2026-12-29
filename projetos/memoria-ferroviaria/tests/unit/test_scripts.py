"""Os scripts do Windows precisam manter codificação e verificações de segurança."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
MENU = ROOT / "INICIAR_MEMORIA_FERROVIARIA.ps1"


@pytest.mark.parametrize("path", [MENU, *sorted(SCRIPTS.glob("*.ps1"))], ids=lambda p: p.name)
def test_utf8_com_bom_e_crlf(path):
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    assert data.count(b"\n") == data.count(b"\r\n")


def test_instalador_usa_os_certificados_do_windows_sem_desligar_a_verificacao():
    text = (SCRIPTS / "01_instalar.ps1").read_text("utf-8-sig")
    assert "$env:PIP_USE_FEATURE = 'truststore'" in text
    assert "--require-hashes" in text
    assert "--trusted-host" not in text
    # O antivírus segura o fim dos downloads grandes por mais que os 15 s padrão do pip.
    assert text.count("-m pip install") == text.count("--timeout 120") == 2


def test_menu_so_coleta_pela_funcao_que_confere_a_autorizacao():
    text = MENU.read_text("utf-8-sig")
    guard = text.index("-not $p.coleta_liberada", text.index("function Start-Coleta"))
    assert text.count("'collect', '--max-horas'") == 1
    assert guard < text.index("'collect', '--max-horas'")
    assert "BULK_DOWNLOAD_ENABLED" not in text and "AUTHORIZATION" not in text


def test_atalho_do_menu():
    data = MENU.with_suffix(".bat").read_bytes()
    assert data.isascii() and data.count(b"\n") == data.count(b"\r\n")
    assert b"-ExecutionPolicy Bypass -File" in data and b"Set-ExecutionPolicy" not in data
