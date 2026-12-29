"""Registro das capturas em WARC 1.1 (ISO 28500), com deduplicação e volumes.

- Cada registro é um membro gzip próprio: dá para ler um item pelo par (posição, comprimento).
- Conteúdo já guardado vira um registro "revisit", que aponta para a primeira captura.
- O banco de controle guarda a posição confirmada. O que passar dela, após uma queda, é a sobra de
  uma gravação incompleta e é cortado antes da próxima.
"""

import base64
import hashlib
import io
import json
import os
import sqlite3
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from warcio.archiveiterator import ArchiveIterator
from warcio.exceptions import ArchiveLoadFailed
from warcio.statusandheaders import StatusAndHeaders
from warcio.utils import Digester
from warcio.warcwriter import WARCWriter

from memoria_ferroviaria import __version__
from memoria_ferroviaria.config.settings import Settings, WarcMode
from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.crawler.fetcher import Exchange
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.errors import MemoriaError, StorageWriteError, WarcLimitReached
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso, sha256_file, stamp
from memoria_ferroviaria.utils.logs import log

FOLDER = "bronze/warc"
INDEX = "control/inventory/acervo.cdxj"
CHECKSUMS = "control/checksums/warc.sha256.jsonl"
NOT_MODIFIED = "http://netpreserve.org/warc/1.1/revisit/server-not-modified"
# O corpo é guardado sem compressão nem fragmentação de transporte; os cabeçalhos que descreviam
# isso são renomeados, como fazem as ferramentas de arquivamento, para não mentir na leitura.
_TRANSPORT = {"content-encoding", "transfer-encoding"}


class _Writer(WARCWriter):
    """warcio com SHA-256 e sem arquivos temporários fora do HD externo."""

    @staticmethod
    def _create_digester() -> Digester:
        return Digester("sha256")

    @staticmethod
    def _create_temp_file():
        raise RuntimeError("warcio tentou criar um arquivo temporário fora do armazenamento")


@dataclass
class _Row:
    kind: str
    record_id: str
    url: str | None
    date: str
    status: int | None = None
    mime: str | None = None
    sha256: str | None = None
    size: int | None = None
    offset: int = 0
    length: int = 0


def warc_digest(sha256_hex: str) -> str:
    """'sha256:' em base32, a forma usada nos cabeçalhos WARC."""
    return "sha256:" + base64.b32encode(bytes.fromhex(sha256_hex)).decode()


def _warc_date(exchange: Exchange) -> str:
    return exchange.when.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class WarcRecorder:
    def __init__(self, settings: Settings, storage: Storage, db: ControlDB) -> None:
        self.settings = settings
        self.storage = storage
        self.db = db

    def wants(self, kind: str) -> bool:
        mode = self.settings.warc_mode
        return mode is WarcMode.FULL or (mode is WarcMode.HTML and kind == urls.PAGE)

    # ---------------------------------------------------------------- volumes
    def used_bytes(self) -> int:
        return self.db.scalar("SELECT COALESCE(SUM(comprimento), 0) FROM warc_registros")

    def ensure_budget(self, incoming: int = 0) -> None:
        """Chamada antes de acessar o site, para não haver captura fora do WARC."""
        if self.settings.warc_mode is WarcMode.OFF:
            return
        if self.used_bytes() + incoming > self.settings.warc_max_gb * 1024**3:
            raise WarcLimitReached(
                f"Os volumes WARC chegaram ao teto de {self.settings.warc_max_gb:g} GB. A coleta "
                "parou sem perda. Aumente WARC_MAX_GB ou use WARC_MODE=html e execute resume."
            )

    def _path(self, name: str) -> Path:
        return self.storage.path(f"{FOLDER}/{name}")

    def _committed_end(self, volume_id: int) -> int:
        return self.db.scalar(
            "SELECT COALESCE(MAX(posicao + comprimento), 0) FROM warc_registros WHERE volume_id=?",
            (volume_id,),
        )

    def _open_volume(self) -> sqlite3.Row:
        """Volume em uso, já sem a sobra de uma gravação interrompida."""
        rows = self.db.query("SELECT * FROM warc_volumes WHERE situacao='aberto' ORDER BY id")
        if rows:
            volume = rows[-1]
            path, end = self._path(volume["nome"]), self._committed_end(volume["id"])
            size = path.stat().st_size if path.exists() else -1
            if size > end:
                log("warc_sobra_descartada", volume=volume["nome"], bytes=size - end)
                with self.storage.guarded(), path.open("r+b") as handle:
                    handle.truncate(end)
                    handle.flush()
                    os.fsync(handle.fileno())
            elif size < end:
                # Registros confirmados sumiram (cache do disco perdido): isola o volume.
                with self.db.tx() as c:
                    c.execute(
                        "UPDATE warc_volumes SET situacao='danificado' WHERE id=?", (volume["id"],)
                    )
                log("warc_volume_danificado", 40, volume=volume["nome"], esperado=end, real=size)
                return self._new_volume()
            if end >= self.settings.warc_volume_mb * 1024**2:
                self.close_volume()
                return self._new_volume()
            return volume
        return self._new_volume()

    def repair(self) -> int:
        """Corta a sobra de uma queda no volume em uso. Devolve quantos bytes saíram."""
        rows = self.db.query("SELECT * FROM warc_volumes WHERE situacao='aberto' ORDER BY id")
        if not rows:
            return 0
        path, end = self._path(rows[-1]["nome"]), self._committed_end(rows[-1]["id"])
        extra = path.stat().st_size - end if path.exists() else 0
        self._open_volume()
        return max(0, extra)

    def unknown_captures(self) -> int:
        """Capturas gravadas que o banco não conhece. Uma queda deixa no máximo uma."""
        known = {v["nome"]: v for v in self.db.query("SELECT * FROM warc_volumes")}
        found = 0
        for path in sorted(self.storage.path(FOLDER).glob("*.warc.gz")):
            volume = known.get(path.name)
            start = self._committed_end(volume["id"]) if volume else 0
            if path.stat().st_size > start:
                found += sum(r.kind in ("response", "revisit") for r in scan(path, start).rows)
                # Todo volume é registrado no banco antes de existir no disco.
                found += 2 * (volume is None)
        return found

    def has_captures(self) -> bool:
        """O volume em uso já tem alguma captura, além da ficha de abertura?"""
        return bool(
            self.db.scalar(
                "SELECT 1 FROM warc_registros r JOIN warc_volumes v ON v.id=r.volume_id "
                "WHERE v.situacao='aberto' AND r.tipo<>'warcinfo' LIMIT 1"
            )
        )

    def _new_volume(self) -> sqlite3.Row:
        number = self.db.scalar("SELECT COUNT(*) FROM warc_volumes") + 1
        name = f"memoria-{number:05d}-{stamp()}.warc.gz"
        with self.db.tx() as c:
            volume_id = c.execute(
                "INSERT INTO warc_volumes (nome, situacao, criado_em) VALUES (?,'aberto',?)",
                (name, now_iso()),
            ).lastrowid
        info = {
            "software": f"MemoriaFerroviaria/{__version__} warcio",
            "format": "WARC File Format 1.1",
            "conformsTo": "https://iipc.github.io/warc-specifications/specifications/"
            "warc-format/warc-1.1/",
            "http-header-user-agent": self.settings.user_agent,
            "robots": "respeitado",
            "description": "Preservacao do site Estacoes Ferroviarias do Brasil. Autorizacao: "
            + (self.settings.authorization_reference or "nao registrada"),
        }
        with self.storage.guarded(), self._path(name).open("ab") as out:
            writer = _Writer(out, gzip=True, warc_version="1.1")
            record = writer.create_warcinfo_record(name, info)
            row = _Row("warcinfo", record.rec_headers["WARC-Record-ID"], None, now_iso())
            self._write(out, writer, record, row)
            os.fsync(out.fileno())
        with self.db.tx() as c:
            self.insert(c, volume_id, None, [row])
        return self.db.query("SELECT * FROM warc_volumes WHERE id=?", (volume_id,))[0]

    def close_volume(self) -> str | None:
        """Fecha o volume em uso e registra o SHA-256 dele. Volumes fechados não mudam mais."""
        rows = self.db.query("SELECT * FROM warc_volumes WHERE situacao='aberto' ORDER BY id")
        if not rows:
            return None
        volume = rows[-1]
        path = self._path(volume["nome"])
        with self.storage.guarded():
            if path.stat().st_size != self._committed_end(volume["id"]):
                raise StorageWriteError(
                    f"O volume {volume['nome']} difere do registrado. Execute validate."
                )
            digest, size = sha256_file(path), path.stat().st_size
        self.storage.append_line(
            CHECKSUMS, {"volume": volume["nome"], "sha256": digest, "tamanho": size}
        )
        with self.db.tx() as c:
            c.execute(
                "UPDATE warc_volumes SET situacao='fechado', fechado_em=?, sha256=?, tamanho=? "
                "WHERE id=?",
                (now_iso(), digest, size, volume["id"]),
            )
        return volume["nome"]

    # -------------------------------------------------------------- gravação
    @staticmethod
    def _write(out, writer: _Writer, record, row: _Row) -> None:
        row.offset = out.tell()
        writer.write_record(record)
        row.length = out.tell() - row.offset

    @staticmethod
    def insert(c: sqlite3.Connection, volume_id: int, resource_id: int | None, rows) -> None:
        c.executemany(
            "INSERT INTO warc_registros (volume_id, recurso_id, tipo, record_id, url, data, "
            "status_http, mime, sha256, tamanho, posicao, comprimento) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (volume_id, resource_id, r.kind, r.record_id, r.url, r.date, r.status, r.mime,
                 r.sha256, r.size, r.offset, r.length)
                for r in rows
            ],
        )  # fmt: skip

    def _original(self, sha256: str) -> sqlite3.Row | None:
        rows = self.db.query(
            "SELECT r.* FROM warc_registros r JOIN warc_volumes v ON v.id=r.volume_id "
            "WHERE r.sha256=? AND r.tipo='response' AND v.situacao<>'danificado' "
            "ORDER BY r.id LIMIT 1",
            (sha256,),
        )
        return rows[0] if rows else None

    def capture(
        self,
        resource_id: int,
        exchange: Exchange,
        body: Path | None = None,
        sha256: str | None = None,
        *,
        not_modified_sha: str | None = None,
    ) -> Callable[[sqlite3.Connection], None]:
        """Grava a captura no volume e devolve a função que a confirma no banco.

        A confirmação roda na mesma transação da versão. Sem ela, os bytes gravados são sobra.
        """
        volume = self._open_volume()
        path = self._path(volume["nome"])
        date = _warc_date(exchange)
        mime = next((v for k, v in exchange.response_headers if k.lower() == "content-type"), "")
        headers = [
            (f"X-Archive-Orig-{k}" if self._must_rename(k, body, sha256) else k, v)
            for k, v in exchange.response_headers
        ]
        http = StatusAndHeaders(exchange.status_line, headers, protocol=exchange.protocol)
        common = {"WARC-Date": date}
        if exchange.ip:
            common["WARC-IP-Address"] = exchange.ip

        known = not_modified_sha or sha256
        original = self._original(known) if known else None
        size = body.stat().st_size if body else 0
        payload = body.open("rb") if body and original is None else None
        try:
            with self.storage.guarded():
                self.storage.ensure_space(size)
                with path.open("ab") as out:
                    out.seek(0, os.SEEK_END)
                    writer = _Writer(out, gzip=True, warc_version="1.1")
                    if original is not None:
                        record = writer.create_revisit_record(
                            exchange.url,
                            digest=warc_digest(known),
                            refers_to_uri=original["url"],
                            refers_to_date=original["data"],
                            http_headers=http,
                            warc_headers_dict={**common, "WARC-Refers-To": original["record_id"]},
                        )
                        if not_modified_sha:
                            record.rec_headers.replace_header("WARC-Profile", NOT_MODIFIED)
                    else:
                        if body is None and self._declared_body(exchange):
                            common["WARC-Truncated"] = "unspecified"
                        record = writer.create_warc_record(
                            exchange.url,
                            "response",
                            payload=payload or io.BytesIO(),
                            length=size,
                            http_headers=http,
                            warc_headers_dict=common,
                        )
                    response = _Row(
                        record.rec_type,
                        record.rec_headers["WARC-Record-ID"],
                        exchange.url,
                        date,
                        exchange.status,
                        mime.split(";")[0].strip() or None,
                        known,
                        size if body else None,
                    )
                    self._write(out, writer, record, response)
                    request = self._request(writer, exchange, response.record_id, date)
                    out.flush()
                    self._write(out, writer, request[0], request[1])
                    out.flush()
                    os.fsync(out.fileno())
        finally:
            if payload:
                payload.close()
        rows = [response, request[1]]
        return lambda connection: self.insert(connection, volume["id"], resource_id, rows)

    @staticmethod
    def _must_rename(name: str, body: Path | None, sha256: str | None) -> bool:
        lowered = name.lower()
        without_body = body is None and sha256 is None
        return lowered in _TRANSPORT or (lowered == "content-length" and without_body)

    @staticmethod
    def _declared_body(exchange: Exchange) -> bool:
        length = next(
            (v for k, v in exchange.response_headers if k.lower() == "content-length"), None
        )
        return length != "0"

    @staticmethod
    def _request(writer: _Writer, exchange: Exchange, response_id: str, date: str):
        method, rest = exchange.request_line.split(" ", 1)
        http = StatusAndHeaders(rest, list(exchange.request_headers), protocol=method)
        record = writer.create_warc_record(
            exchange.url,
            "request",
            http_headers=http,
            warc_headers_dict={"WARC-Date": date, "WARC-Concurrent-To": response_id},
        )
        record_id = record.rec_headers["WARC-Record-ID"]
        return record, _Row("request", record_id, exchange.url, date)

    # --------------------------------------------------------------- consulta
    def write_index(self) -> tuple[str, int]:
        """Índice CDXJ, usado por pywb e outras ferramentas para navegar offline."""
        lines = []
        for r in self.db.query(
            "SELECT r.*, v.nome FROM warc_registros r JOIN warc_volumes v ON v.id=r.volume_id "
            "WHERE r.tipo IN ('response','revisit') AND v.situacao<>'danificado'"
        ):
            moment = "".join(ch for ch in r["data"] if ch.isdigit())[:14]
            entry = {
                "url": r["url"],
                "mime": "warc/revisit" if r["tipo"] == "revisit" else r["mime"] or "unk",
                "status": str(r["status_http"]),
                "digest": warc_digest(r["sha256"]) if r["sha256"] else "-",
                "length": str(r["comprimento"]),
                "offset": str(r["posicao"]),
                "filename": r["nome"],
            }
            lines.append(f"{surt(r['url'])} {moment} {json.dumps(entry, ensure_ascii=False)}")
        lines.sort()
        self.storage.write_text(INDEX, "\n".join(lines) + ("\n" if lines else ""))
        return INDEX, len(lines)

    def extract(self, url: str) -> tuple[str, str]:
        """Recupera o conteúdo mais recente de uma URL a partir do WARC. Confere o SHA-256."""
        canonical = urls.normalize(url, url)
        rows = self.db.query(
            "SELECT sha256 FROM warc_registros WHERE url=? AND sha256 IS NOT NULL "
            "ORDER BY id DESC LIMIT 1",
            (canonical,),
        )
        if not rows:
            raise MemoriaError(f"Não há conteúdo de {url} nos volumes WARC.")
        sha = rows[0]["sha256"]
        part = self.body_part(sha)
        if part is None:
            raise MemoriaError(f"O volume com o conteúdo de {url} está danificado ou ausente.")
        relative = f"gold/exports/warc-{sha[:12]}{urls.extension_of(canonical) or '.htm'}"
        with self.storage.guarded():
            part.replace(self.storage.path(relative))
        return relative, sha

    def body_part(self, sha: str) -> Path | None:
        """Copia um conteúdo do WARC para um .part já conferido. None se não houver captura."""
        original = self._original(sha)
        if original is None:
            return None
        volume = self.db.query(
            "SELECT nome FROM warc_volumes WHERE id=?", (original["volume_id"],)
        )[0]["nome"]
        if not self._path(volume).exists():
            return None
        part = self.storage.new_part()
        digest = hashlib.sha256()
        with self.storage.guarded(), self._path(volume).open("rb") as source:
            source.seek(original["posicao"])
            record = next(iter(ArchiveIterator(source)))
            with part.open("wb") as out:
                while chunk := record.raw_stream.read(64 * 1024):
                    digest.update(chunk)
                    out.write(chunk)
            if digest.hexdigest() != sha:
                part.unlink()
                raise MemoriaError(f"O conteúdo guardado em {volume} não confere com o SHA-256.")
        return part

    # --------------------------------------------------------------- auditoria
    def problems(self) -> Iterator[str]:
        """Volumes fechados: SHA-256 do arquivo. Em uso: cada registro e seus resumos."""
        for volume in self.db.query("SELECT * FROM warc_volumes ORDER BY id"):
            name, path = volume["nome"], self._path(volume["nome"])
            if not path.exists():
                yield f"volume WARC ausente: {name}"
            elif volume["situacao"] == "danificado":
                yield f"volume WARC danificado por uma queda: {name}"
            elif volume["situacao"] == "fechado":
                if sha256_file(path) != volume["sha256"]:
                    yield f"SHA-256 não confere: {name}"
            else:
                yield from self._check_records(volume, path)

    def _check_records(self, volume: sqlite3.Row, path: Path) -> Iterator[str]:
        name, end = volume["nome"], self._committed_end(volume["id"])
        expected = self.db.scalar(
            "SELECT COUNT(*) FROM warc_registros WHERE volume_id=?", (volume["id"],)
        )
        size = path.stat().st_size
        if size < end:
            yield f"volume WARC incompleto: {name}"
            return
        count = 0
        with path.open("rb") as source:
            try:
                for record in ArchiveIterator(_Limited(source, end), check_digests=True):
                    while record.raw_stream.read(64 * 1024):
                        pass
                    if record.digest_checker.passed is False:
                        yield f"registro com resumo divergente em {name}"
                    count += 1
            except (ArchiveLoadFailed, OSError, EOFError) as exc:
                yield f"volume WARC ilegível após {count} registros: {name} ({exc})"
                return
        if count != expected:
            yield f"{name} tem {count} registros; o banco tem {expected}"


@dataclass
class Scan:
    """O que há em um volume, lido do próprio arquivo."""

    rows: list[_Row]
    locations: dict[str, str]  # record_id -> destino do redirecionamento
    end: int  # fim da última captura completa
    problem: str | None = None


def scan(path: Path, start: int = 0) -> Scan:
    """Lê as capturas de um volume sem usar o banco, conferindo o resumo de cada uma.

    Uma resposta só vale com a requisição correspondente: é a última parte de cada captura.
    """
    result = Scan([], {}, start)
    waiting: _Row | None = None
    with path.open("rb") as source:
        source.seek(start)
        reader = ArchiveIterator(source, check_digests=True)
        try:
            for record in reader:
                headers, http = record.rec_headers, record.http_headers
                size = 0
                while chunk := record.raw_stream.read(64 * 1024):
                    size += len(chunk)
                if record.digest_checker.passed is False:
                    result.problem = f"resumo divergente na posição {reader.get_record_offset()}"
                    break
                row = _Row(
                    record.rec_type,
                    headers["WARC-Record-ID"],
                    headers.get_header("WARC-Target-URI"),
                    headers["WARC-Date"],
                    offset=reader.get_record_offset(),
                    length=reader.get_record_length(),
                )
                if row.kind in ("response", "revisit"):
                    row.status = int(http.get_statuscode())
                    mime = http.get_header("Content-Type") or ""
                    row.mime = mime.split(";")[0].strip() or None
                    if size or row.kind == "revisit":
                        row.sha256 = _hex_digest(headers.get_header("WARC-Payload-Digest"))
                        row.size = size or None
                    if location := http.get_header("Location"):
                        result.locations[row.record_id] = location
                    waiting = row
                    continue
                result.rows += [waiting, row] if waiting else [row]
                waiting = None
                result.end = row.offset + row.length
        except (ArchiveLoadFailed, OSError, EOFError, KeyError, ValueError, TypeError) as exc:
            result.problem = f"leitura interrompida: {exc}"
    if result.rows and not _complete(path, result.rows[-1]):
        cut = result.rows.pop()
        while result.rows and cut.kind == "request" and result.rows[-1].kind != "request":
            cut = result.rows.pop()  # sai a captura inteira: resposta e requisição
        result.end = cut.offset
        result.problem = "captura incompleta no fim"
    if result.problem is None and path.stat().st_size > result.end:
        result.problem = "captura incompleta no fim"
    return result


def _complete(path: Path, row: _Row) -> bool:
    """O membro gzip termina de verdade? O warcio aceita calado um fim cortado."""
    with path.open("rb") as source:
        source.seek(row.offset)
        gzip = zlib.decompressobj(zlib.MAX_WBITS | 16)
        try:
            while not gzip.eof and (chunk := source.read(64 * 1024)):
                gzip.decompress(chunk)
        except zlib.error:
            return False
    return gzip.eof


def _hex_digest(value: str | None) -> str | None:
    if not value or not value.startswith("sha256:"):
        return None
    return base64.b32decode(value.removeprefix("sha256:")).hex()


class _Limited(io.RawIOBase):
    """Leitura até a posição confirmada, ignorando sobra de uma gravação interrompida."""

    def __init__(self, source, end: int) -> None:
        self._source, self._end = source, end

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        left = self._end - self._source.tell()
        return self._source.read(left if size is None or size < 0 else min(size, left))

    def tell(self) -> int:
        return self._source.tell()


def surt(url: str) -> str:
    """Chave de ordenação: 'www.exemplo.com.br/F/x' -> 'br,com,exemplo)/f/x'."""
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    query = f"?{parts.query}" if parts.query else ""
    return f"{','.join(reversed(host.split('.')))}){parts.path or '/'}{query}".lower()
