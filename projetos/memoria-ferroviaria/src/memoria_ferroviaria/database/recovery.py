"""Backup, restauração e reconstrução do banco de controle.

A reconstrução nunca abre nem altera o banco em uso: monta outro em memória, a partir dos arquivos
preservados, e só grava em um nome novo. Ativar o resultado é um passo separado (restore-db).
"""

import json
import os
import shutil
import sqlite3
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath

from memoria_ferroviaria.config.settings import Settings
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.engine import Engine, RunStats
from memoria_ferroviaria.crawler.preserve import MANIFEST
from memoria_ferroviaria.crawler.warc import CHECKSUMS, FOLDER, WarcRecorder, scan
from memoria_ferroviaria.database.control import DB_RELATIVE, ControlDB, State
from memoria_ferroviaria.errors import MemoriaError, StorageWriteError
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import sha256_file, stamp
from memoria_ferroviaria.utils.logs import log

BACKUPS = "control/backups"
_LOOKUP = (BACKUPS, "control/checkpoints")


# --------------------------------------------------------------- backup e restauração
def backup(storage: Storage, db: ControlDB) -> str:
    """Cópia conferida em control/backups, com SHA-256 ao lado. Nunca é apagada pelo projeto."""
    relative = db.save_copy(f"{BACKUPS}/controle-{stamp()}.sqlite3")
    _write_checksum(storage, relative)
    return relative


def _write_checksum(storage: Storage, relative: str) -> None:
    path = storage.path(relative)
    storage.write_text(f"{relative}.sha256", f"{sha256_file(path)}  {path.name}\n")


def locate(storage: Storage, name: str) -> str:
    """Aceita só o nome do arquivo ou o caminho dentro do armazenamento."""
    name = name.replace("\\", "/")
    root = storage.root.as_posix() + "/"
    if name.lower().startswith(root.lower()):
        name = name[len(root) :]
    candidates = [name] if "/" in name else [f"{folder}/{name}" for folder in _LOOKUP]
    for relative in candidates:
        if storage.path(relative).is_file():
            return relative
    raise MemoriaError(f"Não encontrei {name} em {' nem em '.join(_LOOKUP)}.")


def check_copy(storage: Storage, relative: str) -> ControlDB:
    """Abre uma cópia em memória, sem alterá-la, e só a aceita se estiver íntegra."""
    path = storage.path(relative)
    declared = path.with_name(path.name + ".sha256")
    if declared.exists() and declared.read_text("utf-8").split()[0] != sha256_file(path):
        raise MemoriaError(f"{relative} não confere com o SHA-256 registrado.")
    conn = sqlite3.connect(":memory:")
    try:
        conn.deserialize(path.read_bytes())
        known = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='recursos'").fetchone()
        if not known[0]:
            raise MemoriaError(f"{relative} não é um banco de controle do projeto.")
    except sqlite3.Error as exc:
        raise MemoriaError(f"{relative} está ilegível: {exc}.") from exc
    finally:
        conn.close()
    copy = ControlDB.snapshot(storage, relative)
    if problems := copy.integrity_problems():
        copy.close()
        raise MemoriaError(f"{relative} está danificado: {problems[0]}.")
    return copy


def restore(storage: Storage, relative: str) -> str | None:
    """Ativa uma cópia. O banco atual é guardado com outro nome, mesmo se estiver corrompido."""
    check_copy(storage, relative).close()
    source, current = storage.path(relative), storage.path(DB_RELATIVE)
    if source == current:
        raise MemoriaError("Este já é o banco em uso.")
    storage.ensure_space(source.stat().st_size)
    part = storage.new_part()
    replaced = None
    with storage.guarded():
        with source.open("rb") as origin, part.open("wb") as copy:
            shutil.copyfileobj(origin, copy, 1024 * 1024)
            copy.flush()
            os.fsync(copy.fileno())
        if sha256_file(part) != sha256_file(source):
            raise StorageWriteError("A cópia do banco não confere. Nada foi alterado.")
        if current.exists():
            replaced = f"{BACKUPS}/controle-substituido-{stamp()}.sqlite3"
            target = storage.path(replaced)
            target.parent.mkdir(parents=True, exist_ok=True)
            journal = current.with_name(current.name + "-journal")
            if journal.exists():  # o SQLite só o reconhece ao lado do banco, com o mesmo nome
                journal.replace(target.with_name(target.name + "-journal"))
            current.replace(target)
        part.replace(current)
    log("banco_restaurado", origem=relative, substituido=replaced)
    return replaced


# ----------------------------------------------------------------------- reconstrução
@dataclass
class Rebuilt:
    base: str | None
    saida: str | None = None
    contagens: dict[str, int] = field(default_factory=dict)
    atuais: dict[str, int] = field(default_factory=dict)
    faltam_no_reconstruido: list[str] = field(default_factory=list)
    problemas: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problemas


COUNTED = {
    "recursos": "SELECT COUNT(*) FROM recursos",
    "coletados": "SELECT COUNT(*) FROM recursos WHERE estado='coletado'",
    "inexistentes": "SELECT COUNT(*) FROM recursos WHERE estado='inexistente'",
    "redirecionados": "SELECT COUNT(*) FROM recursos WHERE estado='redirecionado'",
    "versões": "SELECT COUNT(*) FROM versoes",
    "arquivos": "SELECT COUNT(DISTINCT caminho) FROM versoes",
    "vínculos": "SELECT COUNT(*) FROM vinculos",
    "fichas de estação": "SELECT COUNT(*) FROM fatos_estacao WHERE dados IS NOT NULL",
    "volumes WARC": "SELECT COUNT(*) FROM warc_volumes",
    "registros WARC": "SELECT COUNT(*) FROM warc_registros",
}


def counts(db: ControlDB) -> dict[str, int]:
    return {name: db.scalar(sql) for name, sql in COUNTED.items()}


def output_path(name: str) -> str:
    """Onde gravar o banco reconstruído. Nunca é o caminho do banco em uso."""
    name = name.replace("\\", "/")
    relative = name if "/" in name else f"{BACKUPS}/{name}"
    if PurePosixPath(relative).suffix != ".sqlite3":
        raise MemoriaError("O novo banco precisa de um nome terminado em .sqlite3.")
    if PurePosixPath(relative.lower()) == PurePosixPath(DB_RELATIVE.lower()):
        raise MemoriaError(
            "O banco em uso nunca é sobrescrito pela reconstrução. Escolha outro nome e, depois "
            "de conferir, ative-o com restore-db."
        )
    return relative


def rebuild(
    storage: Storage,
    settings: Settings,
    output: str | None = None,
    base: str | None = None,
    on_step: Callable[[str], None] = lambda text: None,
) -> Rebuilt:
    """Refaz o banco pelos manifestos, pela Bronze e pelo WARC. Sem `output`, só simula.

    `base` é um backup: o que não está nos arquivos (inventário, decisões, histórico) vem dele.
    """
    relative = output_path(output) if output else None
    if relative and storage.path(relative).exists():
        raise MemoriaError(f"{relative} já existe. Nada foi sobrescrito: escolha outro nome.")
    result = Rebuilt(base)
    db = check_copy(storage, base) if base else ControlDB.snapshot(storage)
    try:
        engine = Engine(settings, storage, db, None)
        engine.seed()
        on_step("Lendo o manifesto e conferindo os arquivos")
        _from_manifest(storage, db, result)
        on_step("Lendo os links e as fichas das páginas preservadas")
        _read_pages(engine)
        on_step("Lendo os volumes WARC")
        _from_warc(storage, settings, db, result)
        _from_quarantine(storage, db)
        db.release_in_progress()
        result.problemas += [f"banco reconstruído: {p}" for p in db.integrity_problems()]
        result.contagens = counts(db)
        _compare(storage, db, result)
        if relative:
            on_step("Gravando o novo banco")
            result.saida = db.save_copy(relative)
            _write_checksum(storage, relative)
    finally:
        db.close()
    return result


def _manifest_lines(storage: Storage, result: Rebuilt) -> list[dict]:
    path = storage.path(MANIFEST)
    if not path.exists():
        result.avisos.append("Não há manifesto: nada foi coletado ainda.")
        return []
    records = []
    for number, line in enumerate(path.read_bytes().splitlines(), 1):
        try:
            record = json.loads(line)
            record["url"], record["sha256"], record["caminho"], record["em"]
            records.append(record)
        except (ValueError, KeyError, TypeError):
            if line.strip():
                result.avisos.append(f"Linha {number} do manifesto incompleta: ignorada.")
    return records


def _from_manifest(storage: Storage, db: ControlDB, result: Rebuilt) -> None:
    valid: dict[str, bool] = {}
    known = set()
    for record in _manifest_lines(storage, result):
        relative, http = record["caminho"], record.get("http") or {}
        known.add(relative)
        if relative not in valid:
            path = storage.path(relative)
            with storage.guarded():
                valid[relative] = path.is_file() and sha256_file(path) == record["sha256"]
            if not valid[relative]:
                result.problemas.append(f"arquivo ausente ou alterado: {relative}")
        depth = record.get("profundidade", 0)
        target = db.add_resource(record["url"], urls.classify(record["url"]), depth=depth)
        if requested := record.get("pedida"):
            _redirect(db, requested, record["url"], target, depth)
        if not valid[relative]:
            continue  # o recurso fica na fila, para ser baixado de novo
        current = db.current_version(target)
        if current and current["coletado_em"] > record["em"]:
            continue  # a base já tem uma versão mais nova
        db.add_version(
            target,
            sha256=record["sha256"],
            size=record["tamanho"],
            path=relative,
            origin=record.get("origem", "site"),
            http=http,
            when=record["em"],
            fields={
                "status_http": 200 if record.get("origem", "site") == "site" else None,
                **_header_fields(http, record["tamanho"]),
                "verificado_em": record["em"],
                "tentativas": 0,
            },
        )
    for path in storage.path("bronze").rglob("*"):
        relative = storage.relative(path)
        if path.is_file() and not relative.startswith(FOLDER) and relative not in known:
            result.avisos.append(f"arquivo sem linha no manifesto, mantido como está: {relative}")


def _header_fields(http: dict, size: int | None) -> dict:
    return {
        "content_type": http.get("content-type"),
        "tamanho_informado": size,
        "modificado_em": http.get("last-modified"),
        "etag": http.get("etag"),
    }


def _redirect(db: ControlDB, source: str, final: str, target: int, depth: int) -> None:
    origin = db.add_resource(source, urls.classify(source), depth=depth)
    db.update_resource(
        origin,
        also=lambda c: c.execute(
            "INSERT OR IGNORE INTO vinculos VALUES (?,?,'redireciona_para')", (origin, target)
        ),
        estado=State.REDIRECTED,
        url_final=final,
        ultimo_erro=None,
    )


def _closed_volumes(storage: Storage) -> dict[str, str]:
    path = storage.path(CHECKSUMS)
    closed = {}
    for line in path.read_text("utf-8").splitlines() if path.exists() else []:
        try:
            record = json.loads(line)
            closed[record["volume"]] = record["sha256"]
        except (ValueError, KeyError):
            continue
    return closed


def _from_warc(storage: Storage, settings: Settings, db: ControlDB, result: Rebuilt) -> None:
    """Refaz volumes e registros com as posições reais e aplica o que só o WARC conta."""
    with db.tx() as c:
        c.execute("DELETE FROM warc_registros")
        c.execute("DELETE FROM warc_volumes")
    recorder = WarcRecorder(settings, storage, db)
    closed = _closed_volumes(storage)
    paths = sorted(storage.path(FOLDER).glob("*.warc.gz"))
    sizes: dict[str, int] = {}
    for path in paths:
        storage.ensure_alive()
        with storage.guarded():
            found = scan(path)
            size, digest = path.stat().st_size, sha256_file(path)
        declared = closed.get(path.name)
        if declared and declared != digest:
            result.problemas.append(f"SHA-256 não confere: {path.name}")
        if found.problem:
            text = f"{path.name}: {found.problem}"
            (result.problemas if declared else result.avisos).append(text)
        # Só o último volume pode continuar em uso; um anterior sem fechamento ficou de uma queda.
        in_use = declared is None and path == paths[-1]
        broken = bool(found.problem) and not in_use
        situation = "danificado" if broken else "aberto" if in_use else "fechado"
        opened = found.rows[0].date if found.rows else ""
        with db.tx() as c:
            volume = c.execute(
                "INSERT INTO warc_volumes (nome, situacao, criado_em, fechado_em, tamanho, sha256)"
                " VALUES (?,?,?,?,?,?)",
                (path.name, situation, opened, None if in_use else opened,
                 None if in_use else size, None if in_use else digest),
            ).lastrowid  # fmt: skip
        for row in found.rows:
            if row.kind == "response" and row.sha256:
                sizes.setdefault(row.sha256, row.size or 0)
            if row.kind == "revisit":
                row.size = sizes.get(row.sha256)
            resource = None
            if row.url:
                resource = db.add_resource(row.url, urls.classify(row.url))
            with db.tx() as c:
                recorder.insert(c, volume, resource, [row])
            if row.kind == "response" and resource:
                _apply_status(db, resource, row, found.locations.get(row.record_id))


def _apply_status(db: ControlDB, resource: int, row, location: str | None) -> None:
    """Páginas inexistentes e redirecionamentos não têm arquivo: só o WARC os registra."""
    when = datetime.fromisoformat(row.date).isoformat(timespec="seconds")
    seen = db.query("SELECT verificado_em FROM recursos WHERE id=?", (resource,))[0][0]
    if seen and seen > when:
        return
    if row.status in (404, 410):
        db.update_resource(
            resource, estado=State.MISSING, status_http=row.status, ausente_desde=when,
            verificado_em=when, ultimo_erro=f"HTTP {row.status}",
        )  # fmt: skip
    elif location and 300 <= row.status < 400:
        final = urls.normalize(location, row.url)
        if final is None:
            return
        external = not urls.is_internal(final)
        kind = urls.OTHER if external else urls.classify(final)
        target = db.add_resource(final, kind, external=external)
        _redirect(db, row.url, final, target, 0)
        db.update_resource(resource, status_http=row.status, verificado_em=when)


def _from_quarantine(storage: Storage, db: ControlDB) -> None:
    for path in sorted(storage.path("quarantine").glob("*.invalido.json")):
        try:
            note = json.loads(path.read_text("utf-8"))
            url, when, reason = note["url"], note["em"], note["motivo"]
        except (OSError, ValueError, KeyError):
            continue
        resource = db.add_resource(url, urls.classify(url), depth=note.get("profundidade", 0))
        seen = db.query("SELECT verificado_em FROM recursos WHERE id=?", (resource,))[0][0]
        if seen is None or seen <= when:
            http = note.get("http") or {}
            db.update_resource(
                resource,
                estado=State.QUARANTINED,
                ultimo_erro=reason,
                verificado_em=when,
                status_http=200 if http else None,
                **_header_fields(http, note.get("tamanho")),
            )


def _read_pages(engine: Engine) -> None:
    stats = RunStats()
    for page in engine.db.query(
        "SELECT v.recurso_id, v.caminho, r.url, r.profundidade, r.content_type FROM versoes v "
        "JOIN recursos r ON r.id=v.recurso_id WHERE v.atual=1 AND r.tipo=? "
        "AND COALESCE(r.sha256_lido, '')<>v.sha256 ORDER BY v.id",
        (urls.PAGE,),
    ):
        engine.discover_from_bronze(page, stats)


def versions(db: ControlDB) -> Counter:
    return Counter(
        (r["url"], r["sha256"])
        for r in db.query(
            "SELECT r.url, v.sha256 FROM versoes v JOIN recursos r ON r.id=v.recurso_id"
        )
    )


def _compare(storage: Storage, db: ControlDB, result: Rebuilt) -> None:
    """Compara com o banco em uso, lido em uma cópia na memória."""
    if not storage.path(DB_RELATIVE).exists():
        result.avisos.append("Não há banco em uso para comparar.")
        return
    try:
        current = check_copy(storage, DB_RELATIVE)
    except MemoriaError as exc:
        result.avisos.append(f"O banco em uso não pôde ser comparado: {exc}")
        return
    try:
        result.atuais = counts(current)
        missing = versions(current) - versions(db)
        result.faltam_no_reconstruido = sorted(url for url, _ in missing)
    finally:
        current.close()
