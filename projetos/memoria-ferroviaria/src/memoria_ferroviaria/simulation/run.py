"""Ensaio completo da preservação com um site sintético: coleta, quedas, retomada e recuperação.

Tudo acontece em uma pasta isolada, com identidade e banco próprios. O acervo, o banco e a
configuração do projeto não participam, e nenhum acesso sai deste computador.
"""

import json
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from memoria_ferroviaria.config.settings import SITE_HOST, Settings
from memoria_ferroviaria.crawler.warc import scan
from memoria_ferroviaria.database import recovery
from memoria_ferroviaria.database.control import DB_RELATIVE, ControlDB
from memoria_ferroviaria.errors import MemoriaError
from memoria_ferroviaria.processing.export import export_station
from memoria_ferroviaria.processing.gold import build_gold
from memoria_ferroviaria.processing.silver import process_pages
from memoria_ferroviaria.simulation.site import Item, LocalServer, build_site
from memoria_ferroviaria.simulation.worker import KILLED, simulation_settings
from memoria_ferroviaria.storage.manager import Storage, StorageManager
from memoria_ferroviaria.storage.volumes import VolumeProbe
from memoria_ferroviaria.utils.common import human_size, now_iso
from memoria_ferroviaria.validation.integrity import validate_archive
from memoria_ferroviaria.validation.replay import check_replay

WORKER = (sys.executable, "-m", "memoria_ferroviaria.simulation.worker")
BASE_URL = f"https://{SITE_HOST}"
FIRST_LIMIT = 150  # segundos da primeira sessão, no relógio simulado
OUTAGE = (40, 400)  # queda de internet da segunda sessão
DIES_AT = 45  # acesso da segunda sessão em que o processo é encerrado à força


@dataclass
class Check:
    etapa: str
    nome: str
    ok: bool
    detalhe: str


@dataclass
class Outcome:
    checks: list[Check] = field(default_factory=list)
    sessoes: list[dict] = field(default_factory=list)
    numeros: dict[str, object] = field(default_factory=dict)
    segundos: float = 0

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)


class Rehearsal:
    def __init__(
        self,
        base: Path,
        settings: Settings,
        probe: VolumeProbe | None = None,
        worker: tuple[str, ...] = WORKER,
        on_step: Callable[[str], None] = lambda text: None,
    ) -> None:
        self.base, self.probe, self.worker, self.on_step = base, probe, worker, on_step
        self.label, self.min_free = settings.expected_volume_label, settings.min_free_space_gb
        self.settings = simulation_settings(base, self.label, self.min_free)
        self.outcome = Outcome()
        self.site: dict[str, Item] = build_site()
        self.stage = ""

    # ------------------------------------------------------------------- apoio
    def _check(self, name: str, ok: bool, detail: object = "") -> None:
        self.outcome.checks.append(Check(self.stage, name, bool(ok), str(detail)))

    def _step(self, title: str) -> None:
        self.stage = title
        self.on_step(title)

    def _session(self, title: str, **plan: object) -> tuple[int, dict]:
        """Roda uma sessão em outro processo e devolve o código de saída e o resultado."""
        self._step(title)
        full = {
            "base": str(self.base),
            "volume": self.label,
            "livre_minimo_gb": self.min_free,
            "porta": self.server.port,
            **plan,
        }
        before = len(self.server.accesses)
        done = subprocess.run(
            [*self.worker, json.dumps(full)],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        result = json.loads(done.stdout) if done.returncode == 0 else {}
        if done.returncode not in (0, KILLED):
            raise MemoriaError(f"A sessão simulada falhou: {done.stderr[-1500:]}")
        with self._db() as db:
            stored = db.scalar("SELECT COUNT(*) FROM versoes WHERE atual=1")
        self.outcome.sessoes.append(
            {
                "sessao": title,
                "saida": done.returncode,
                "acessos": len(self.server.accesses) - before,
                "preservados_ate_aqui": stored,
                **result,
            }
        )
        return done.returncode, result

    def _db(self) -> "_Opened":
        return _Opened(self.storage)

    # ------------------------------------------------------------------ roteiro
    def run(self) -> Outcome:
        started = time.monotonic()
        self.storage = StorageManager(
            self.settings, self.probe, self.base / "identidade.json"
        ).initialize()
        with LocalServer(self.site) as self.server:
            self._first()
            self._second()
            self._third()
            self._derived_layers()
            self._rebuild()
            self._outdated_database()
        self.outcome.segundos = time.monotonic() - started
        return self.outcome

    def _first(self) -> None:
        code, result = self._session(
            "Sessão 1: encerra pelo tempo", segundos=FIRST_LIMIT, inventario=6
        )
        self._check("terminou normalmente", code == 0, f"saída {code}")
        self._check(
            "parou pelo limite de tempo",
            result.get("detalhe") == "limite de tempo",
            f"{result.get('recursos')} recursos em {result.get('segundos_da_sessao')} s simulados",
        )
        self._check(
            "nenhum acesso começou depois do prazo",
            (result.get("ultimo_acesso") or 0) <= FIRST_LIMIT + 0.5,
            f"último acesso aos {result.get('ultimo_acesso')} s de {FIRST_LIMIT} s",
        )
        with self._db() as db:
            left = db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='em_coleta'")
            report = validate_archive(self.storage, db)
            open_volumes = db.scalar("SELECT COUNT(*) FROM warc_volumes WHERE situacao='aberto'")
            self.old_backup = recovery.backup(self.storage, db)
        self._check("nada ficou em processamento", left == 0, f"{left} recursos")
        self._check("volume WARC fechado com SHA-256", open_volumes == 0, result["volume_fechado"])
        self._check("acervo parcial íntegro", report.ok, f"{report.files_checked} arquivos")

    def _second(self) -> None:
        code, _ = self._session(
            "Sessão 2: queda de internet e encerramento abrupto",
            segundos=3600,
            sem_internet=OUTAGE,
            morrer_no_acesso=DIES_AT,
        )
        self._check("o processo foi morto no meio de um download", code == KILLED, f"saída {code}")
        parts = list(self.storage.path("temp").glob("*.part"))
        with self._db() as db:
            open_items = db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='em_coleta'")
            errors = db.scalar("SELECT COUNT(*) FROM recursos WHERE estado='erro'")
            session = db.query("SELECT * FROM sessoes ORDER BY id DESC LIMIT 1")[0]
            versions = db.scalar("SELECT COUNT(*) FROM versoes")
        self._check("sobrou um arquivo parcial, fora da Bronze", len(parts) == 1, len(parts))
        self._check("um recurso ficou em processamento", open_items == 1, open_items)
        self._check(
            "a queda não marcou recursos como indisponíveis", errors == 0, f"{errors} erros"
        )
        self._check(
            "a coleta esperou a internet voltar e continuou",
            session["segundos_offline"] > 0 and session["recursos"] > 0,
            f"{session['segundos_offline']:.0f} s de espera",
        )
        self._check(
            "a sessão morta continua aberta no banco, sem fim falso",
            session["situacao"] == "em_andamento",
            f"{versions} versões confirmadas",
        )

    def _third(self) -> None:
        code, result = self._session("Sessão 3: recupera e conclui")
        checked = result.get("conferencia", {})
        self._check("terminou a fila", result.get("situacao") == "concluida", f"saída {code}")
        self._check(
            "descartou o parcial e devolveu o recurso à fila",
            checked.get("Arquivos parciais descartados") == 1
            and checked.get("Recursos devolvidos à fila") == 1,
            f"{checked.get('Arquivos conferidos por SHA-256')} arquivos conferidos no início",
        )
        with self._db() as db:
            states = dict(db.query("SELECT estado, COUNT(*) FROM recursos GROUP BY estado"))
            sessions = [r[0] for r in db.query("SELECT situacao FROM sessoes ORDER BY id")]
            files = {
                r["url"]: r
                for r in db.query(
                    "SELECT r.url, v.caminho, v.sha256 FROM versoes v "
                    "JOIN recursos r ON r.id=v.recurso_id"
                )
            }
            repeated = db.scalar(
                "SELECT COUNT(*) FROM (SELECT 1 FROM versoes GROUP BY recurso_id, sha256 "
                "HAVING COUNT(*)>1)"
            )
            bodies = db.scalar(
                "SELECT COUNT(*) FROM (SELECT 1 FROM warc_registros WHERE tipo='response' AND "
                "sha256 IS NOT NULL GROUP BY sha256 HAVING COUNT(*)>1)"
            )
        self._check(
            "a sessão morta foi registrada como interrompida",
            sessions == ["pausada", "interrompida", "concluida"],
            ", ".join(sessions),
        )
        done = {"coletado", "redirecionado", "inexistente", "externo"}
        pending = {k: v for k, v in states.items() if k not in done}
        self._check("nada pendente nem com erro", not pending, states)

        expected = {BASE_URL + p: i for p, i in self.site.items() if i.status == 200}
        lost = sorted(set(expected) - set(files))
        self._check("nada se perdeu", not lost, f"{len(expected)} endereços esperados {lost[:3]}")
        different = [
            url
            for url, item in expected.items()
            if url in files and self.storage.read_bytes(files[url]["caminho"]) != item.body
        ]
        self._check("cada arquivo é idêntico, byte a byte, ao do site", not different, different)
        self._check("nenhuma versão duplicada no banco", repeated == 0, repeated)
        self._check("nenhum conteúdo repetido no WARC", bodies == 0, bodies)
        paths = len({r["caminho"] for r in files.values()})
        shas = len({r["sha256"] for r in files.values()})
        self._check(
            "conteúdo igual ocupa um só arquivo",
            paths == shas,
            f"{len(files)} URLs, {paths} arquivos",
        )
        self._accesses()
        self.outcome.numeros.update(
            {"Recursos preservados": len(files), "Arquivos distintos": paths,
             "Acessos ao servidor local": len(self.server.accesses)}
        )  # fmt: skip

    def _accesses(self) -> None:
        """O inventário lê sem guardar: as páginas dele são acessadas de novo pela coleta."""
        full = Counter(a.path for a in self.server.accesses if a.status == 200)
        extra = {path: n - 1 for path, n in full.items() if n > 1}
        inventoried = self.outcome.sessoes[0]["inventariados"]
        # Pelo redirecionamento, o destino de /antigo.htm é lido uma vez a mais.
        redirected = sum(a.path == "/antigo.htm" for a in self.server.accesses)
        allowed = inventoried + redirected + 1
        self._check(
            "só se repetiu o necessário",
            sum(extra.values()) <= allowed,
            f"{sum(extra.values())} repetições: {inventoried} páginas do inventário prévio, o "
            "download interrompido e o destino do redirecionamento",
        )
        images = {p: n for p, n in extra.items() if p.endswith((".jpg", ".gif", ".pdf"))}
        self._check("nenhuma mídia íntegra foi baixada de novo", sum(images.values()) <= 1, images)
        self._check("um acesso por vez", self.server.simultaneous == 1, self.server.simultaneous)

    def _derived_layers(self) -> None:
        self._step("Silver, Gold, validação, exportação e navegação offline")
        stations = sum(b"HISTORICO DA LINHA" in i.body for i in self.site.values())
        with self._db() as db:
            silver = process_pages(self.storage, db)
            gold = build_gold(self.storage, db)
            report = validate_archive(self.storage, db)
            folder, copied, missing = export_station(self.storage, db, "SP-0001")
        self._check("Silver", silver.stations == stations and not silver.failures,
                    f"{silver.stations} estações")  # fmt: skip
        self._check("Gold", gold["estacoes"] == stations, gold)
        self._check(
            "validação completa",
            report.ok and not report.notes,
            f"{report.files_checked} arquivos, {human_size(report.bytes_checked)}",
        )
        self._check("exportação de uma estação", copied >= 3 and missing == 0,
                    f"{copied} mídias em {folder}")  # fmt: skip
        replay = check_replay(self.storage)
        self._check(
            "navegação offline só com o WARC e o índice",
            replay.paginas > stations and not replay.problemas and not replay.fora_do_acervo,
            f"{replay.capturas} capturas, {replay.paginas} páginas, {replay.vinculos} links "
            f"{replay.fora_do_acervo[:3]}",
        )
        volumes = sorted(self.storage.path("bronze/warc").glob("*.warc.gz"))
        broken = [v.name for v in volumes if scan(v).problem]
        self._check("volumes WARC legíveis sem o banco", not broken, f"{len(volumes)} volumes")
        self.outcome.numeros.update(
            {"Estações": stations, "Volumes WARC": len(volumes),
             "Links navegados offline": replay.vinculos}
        )  # fmt: skip

    def _rebuild(self) -> None:
        self._step("Backup, reconstrução e restauração do banco")
        with self._db() as db:
            saved = recovery.backup(self.storage, db)
            original = recovery.counts(db)
        current = self.storage.path(DB_RELATIVE)
        before = current.read_bytes()
        trial = recovery.rebuild(self.storage, self.settings)
        self._check("simulação da reconstrução não grava nada", trial.saida is None and trial.ok,
                    trial.problemas)  # fmt: skip
        built = recovery.rebuild(self.storage, self.settings, "reconstruido.sqlite3")
        self._check("o banco em uso não foi alterado", current.read_bytes() == before, DB_RELATIVE)
        different = {
            k: (original[k], built.contagens[k])
            for k in original
            if original[k] != built.contagens[k]
        }
        self._check(
            "o banco refeito só com os arquivos tem os mesmos registros",
            not different and not built.faltam_no_reconstruido,
            different
            or f"{original['recursos']} recursos, {original['versões']} versões, "
            f"{original['registros WARC']} registros WARC",
        )
        try:
            recovery.rebuild(self.storage, self.settings, DB_RELATIVE)
            refused = False
        except MemoriaError:
            refused = True
        self._check("recusa sobrescrever o banco em uso", refused)

        # O banco some por completo; o reconstruído assume e a coleta não repete nada.
        replaced = recovery.restore(self.storage, built.saida)
        self._check(
            "o banco substituído foi guardado, não apagado",
            self.storage.path(replaced).read_bytes() == before,
            replaced,
        )
        with self._db() as db:
            report = validate_archive(self.storage, db)
        self._check("acervo válido com o banco reconstruído", report.ok, report.problems[:3])
        accesses = len(self.server.accesses)
        _, result = self._session("Sessão 4: depois da reconstrução")
        self._check(
            "nenhum recurso baixado de novo",
            result.get("recursos") == 0 and len(self.server.accesses) == accesses,
            f"{len(self.server.accesses) - accesses} acessos",
        )
        recovery.restore(self.storage, saved)
        with self._db() as db:
            self._check("restauração do backup", recovery.counts(db) == original, saved)

    def _outdated_database(self) -> None:
        self._step("Backup antigo restaurado por engano")
        recovery.restore(self.storage, self.old_backup)
        volumes = {p: p.stat().st_size for p in self.storage.path("bronze/warc").iterdir()}
        _, result = self._session("Sessão 5: com o banco antigo")
        self._check(
            "a coleta recusa um banco mais antigo que o acervo",
            result.get("erro") == "DatabaseOutdated" and result.get("acessos") == 0,
            result.get("mensagem", result),
        )
        same = {p: p.stat().st_size for p in self.storage.path("bronze/warc").iterdir()} == volumes
        self._check("nenhuma captura foi cortada", same, f"{len(volumes)} volumes")
        built = recovery.rebuild(self.storage, self.settings, "atualizado.sqlite3", self.old_backup)
        recovery.restore(self.storage, built.saida)
        _, result = self._session("Sessão 6: backup antigo completado pelos arquivos")
        self._check(
            "o backup antigo foi completado sem baixar nada",
            built.ok and result.get("situacao") == "concluida" and result.get("recursos") == 0,
            f"{built.contagens['versões']} versões",
        )
        with self._db() as db:
            report = validate_archive(self.storage, db)
        self._check("acervo íntegro no fim", report.ok, f"{report.files_checked} arquivos")


class _Opened:
    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    def __enter__(self) -> ControlDB:
        self._db = ControlDB(self._storage)
        return self._db

    def __exit__(self, *error: object) -> None:
        self._db.close()


def as_markdown(outcome: Outcome) -> str:
    passed = sum(c.ok for c in outcome.checks)
    lines = [
        "# Simulação da preservação",
        "",
        f"Gerado em {now_iso()}. Site sintético local; o site real não foi acessado.",
        "",
        f"**Resultado: {'APROVADA' if outcome.ok else 'REPROVADA'}** "
        f"({passed} de {len(outcome.checks)} verificações, em {outcome.segundos:.0f} s).",
        "",
        *(f"- {name}: {value}" for name, value in outcome.numeros.items()),
        "",
        "## Sessões",
        "",
        "| Sessão | Situação | Recursos | Acessos | Preservados até aqui | Tempo simulado |",
        "|---|---|---|---|---|---|",
    ]
    for s in outcome.sessoes:
        situation = s.get("detalhe") or s.get("situacao") or s.get("erro") or "processo morto"
        lines.append(
            f"| {s['sessao']} | {situation} | {s.get('recursos', '-')} | {s['acessos']} | "
            f"{s['preservados_ate_aqui']} | {s.get('segundos_da_sessao', '-')} |"
        )
    stage = None
    for check in outcome.checks:
        if check.etapa != stage:
            stage = check.etapa
            lines += [
                "",
                f"## {stage}",
                "",
                "| Verificação | Resultado | Detalhe |",
                "|---|---|---|",
            ]
        detail = check.detalhe.replace("|", "/").replace("\n", " ")
        lines.append(f"| {check.nome} | {'ok' if check.ok else 'FALHA'} | {detail} |")
    return "\n".join(lines) + "\n"
