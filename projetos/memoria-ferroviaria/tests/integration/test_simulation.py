"""Ensaio de ponta a ponta: sessões em processos separados, quedas e recuperação do banco."""

import os
import sys
from pathlib import Path

from helpers import FakeProbe
from memoria_ferroviaria.simulation.run import Rehearsal, as_markdown

HERE = Path(__file__).resolve().parent


def test_ensaio_completo_da_preservacao(tmp_path, settings, monkeypatch):
    paths = [str(HERE.parent), str(HERE.parents[1] / "src"), os.environ.get("PYTHONPATH", "")]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(p for p in paths if p))
    base = tmp_path / "simulacao"
    base.mkdir()
    worker = (sys.executable, str(HERE / "simulation_driver.py"))
    outcome = Rehearsal(base, settings, FakeProbe(), worker).run()
    failed = [f"{c.etapa}: {c.nome} ({c.detalhe})" for c in outcome.checks if not c.ok]
    assert not failed, "\n".join(failed)
    assert len(outcome.checks) > 35 and len(outcome.sessoes) == 6
    assert "APROVADA" in as_markdown(outcome)
