"""Controle transacional em SQLite: fila, versões, vínculos e execuções.

Ajustes para HD removível: journal_mode=DELETE (o WAL depende de arquivos auxiliares e
memória compartilhada) e synchronous=EXTRA (sincroniza também o diretório do journal).
"""

import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from enum import StrEnum

from memoria_ferroviaria.crawler.urls import IMAGE, classify, image_role
from memoria_ferroviaria.errors import StorageDisconnected, StorageWriteError
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso, stamp

DB_RELATIVE = "control/inventory/controle.sqlite3"
SCHEMA_VERSION = 7
UNKNOWN_CLASS = "desconhecida"
# Versões reduzidas de outra imagem, mesmo sem "peq" no endereço: não são fotos independentes.
REDUCED = "id IN (SELECT miniatura_id FROM midias_pagina WHERE miniatura_id IS NOT NULL)"


class State(StrEnum):
    DISCOVERED = "descoberto"
    INVENTORIED = "inventariado"
    IN_PROGRESS = "em_coleta"
    COLLECTED = "coletado"
    ERROR = "erro"
    MISSING = "inexistente"
    QUARANTINED = "quarentena"
    REDIRECTED = "redirecionado"
    BLOCKED = "proibido_robots"
    EXTERNAL = "externo"
    IGNORED = "ignorado"


SCHEMA = """
CREATE TABLE IF NOT EXISTS recursos (
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    tipo TEXT NOT NULL,
    estado TEXT NOT NULL,
    profundidade INTEGER NOT NULL DEFAULT 0,
    status_http INTEGER,
    content_type TEXT,
    tamanho_informado INTEGER,
    modificado_em TEXT,
    etag TEXT,
    url_final TEXT,
    tentativas INTEGER NOT NULL DEFAULT 0,
    ultimo_erro TEXT,
    descoberto_em TEXT NOT NULL,
    verificado_em TEXT,
    ausente_desde TEXT,
    origem_id INTEGER,
    categoria TEXT,
    tamanho_gzip INTEGER,
    sorteado INTEGER NOT NULL DEFAULT 0,
    papel TEXT,
    classe TEXT,
    sha256_lido TEXT
);
CREATE INDEX IF NOT EXISTS ix_recursos_estado ON recursos (estado, tipo);
CREATE TABLE IF NOT EXISTS vinculos (
    origem_id INTEGER NOT NULL REFERENCES recursos (id),
    destino_id INTEGER NOT NULL REFERENCES recursos (id),
    relacao TEXT NOT NULL,
    PRIMARY KEY (origem_id, destino_id, relacao)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS versoes (
    id INTEGER PRIMARY KEY,
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    sha256 TEXT NOT NULL,
    tamanho INTEGER NOT NULL,
    caminho TEXT NOT NULL,
    coletado_em TEXT NOT NULL,
    origem TEXT NOT NULL,
    http_json TEXT,
    atual INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ix_versoes_recurso ON versoes (recurso_id, atual);
CREATE INDEX IF NOT EXISTS ix_versoes_sha ON versoes (sha256);
CREATE TABLE IF NOT EXISTS entradas_indice (
    origem_id INTEGER NOT NULL REFERENCES recursos (id),
    nome TEXT NOT NULL,
    companhia TEXT NOT NULL DEFAULT '',
    linha TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (origem_id, nome, companhia, linha, url)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS processados (
    recurso_id INTEGER PRIMARY KEY REFERENCES recursos (id),
    sha256 TEXT NOT NULL,
    versao_parser TEXT NOT NULL,
    categoria TEXT NOT NULL,
    pasta TEXT,
    processado_em TEXT NOT NULL,
    erro TEXT
);
CREATE TABLE IF NOT EXISTS warc_volumes (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    situacao TEXT NOT NULL,
    criado_em TEXT NOT NULL,
    fechado_em TEXT,
    tamanho INTEGER,
    sha256 TEXT
);
CREATE TABLE IF NOT EXISTS warc_registros (
    id INTEGER PRIMARY KEY,
    volume_id INTEGER NOT NULL REFERENCES warc_volumes (id),
    recurso_id INTEGER REFERENCES recursos (id),
    tipo TEXT NOT NULL,
    record_id TEXT NOT NULL,
    url TEXT,
    data TEXT NOT NULL,
    status_http INTEGER,
    mime TEXT,
    sha256 TEXT,
    tamanho INTEGER,
    posicao INTEGER NOT NULL,
    comprimento INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_warc_sha ON warc_registros (sha256, tipo);
CREATE INDEX IF NOT EXISTS ix_warc_volume ON warc_registros (volume_id, posicao);
CREATE TABLE IF NOT EXISTS fatos_estacao (
    recurso_id INTEGER PRIMARY KEY REFERENCES recursos (id),
    versao_parser TEXT NOT NULL,
    dados TEXT,
    leiaute TEXT,
    segundos REAL,
    registrado_em TEXT NOT NULL,
    erro TEXT
);
CREATE TABLE IF NOT EXISTS midias_pagina (
    pagina_id INTEGER NOT NULL REFERENCES recursos (id),
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    miniatura_id INTEGER REFERENCES recursos (id),
    vinculada_id INTEGER REFERENCES recursos (id),
    classe TEXT NOT NULL,
    capa INTEGER NOT NULL,
    exibida INTEGER NOT NULL,
    tem_legenda INTEGER NOT NULL,
    legenda_compartilhada INTEGER NOT NULL,
    creditos INTEGER NOT NULL,
    PRIMARY KEY (pagina_id, recurso_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS falhas_extracao (
    id INTEGER PRIMARY KEY,
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    url TEXT NOT NULL,
    etapa TEXT NOT NULL,
    excecao TEXT NOT NULL,
    mensagem TEXT NOT NULL,
    traceback TEXT NOT NULL,
    ocorrido_em TEXT NOT NULL,
    versao_parser TEXT NOT NULL,
    sha256_lido TEXT,
    situacao TEXT NOT NULL DEFAULT 'pendente'
);
CREATE INDEX IF NOT EXISTS ix_falhas_recurso ON falhas_extracao (recurso_id, situacao);
CREATE TABLE IF NOT EXISTS revisitas (
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    motivo TEXT NOT NULL,
    registrado_em TEXT NOT NULL,
    situacao TEXT NOT NULL DEFAULT 'pendente',
    PRIMARY KEY (recurso_id, motivo)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS divergencias (
    id INTEGER PRIMARY KEY,
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    pagina_id INTEGER NOT NULL REFERENCES recursos (id),
    campo TEXT NOT NULL,
    tipo TEXT NOT NULL,
    anterior TEXT,
    novo TEXT,
    origem TEXT NOT NULL,
    situacao TEXT NOT NULL,
    registrado_em TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_divergencias ON divergencias (situacao, tipo);
CREATE TABLE IF NOT EXISTS amostra_estratos (
    semente INTEGER NOT NULL,
    estrato TEXT NOT NULL,
    populacao INTEGER NOT NULL,
    amostra INTEGER NOT NULL,
    sorteado_em TEXT NOT NULL,
    PRIMARY KEY (semente, estrato)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS amostras (
    semente INTEGER NOT NULL,
    estrato TEXT NOT NULL,
    recurso_id INTEGER NOT NULL REFERENCES recursos (id),
    ordem INTEGER NOT NULL,
    PRIMARY KEY (semente, estrato, recurso_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS classificacao_imagens (
    recurso_id INTEGER PRIMARY KEY REFERENCES recursos (id),
    classe TEXT NOT NULL,
    situacao TEXT NOT NULL,
    confianca TEXT,
    precisao REAL,
    referencia INTEGER,
    evidencia TEXT NOT NULL,
    versao TEXT NOT NULL,
    registrado_em TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessoes (
    id INTEGER PRIMARY KEY,
    comando TEXT NOT NULL,
    inicio TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    fim TEXT,
    situacao TEXT NOT NULL,
    limite_segundos REAL,
    limite_recursos INTEGER,
    recursos INTEGER NOT NULL DEFAULT 0,
    preservados INTEGER NOT NULL DEFAULT 0,
    erros INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    segundos REAL NOT NULL DEFAULT 0,
    segundos_offline REAL NOT NULL DEFAULT 0,
    detalhe TEXT
);
CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY,
    comando TEXT NOT NULL,
    inicio TEXT NOT NULL,
    fim TEXT,
    situacao TEXT NOT NULL,
    recursos INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,
    segundos REAL NOT NULL DEFAULT 0,
    detalhe TEXT
);
"""


# Colunas criadas depois da versão 1 do banco.
_ADDED_COLUMNS = {
    "origem_id": "INTEGER",
    "categoria": "TEXT",
    "tamanho_gzip": "INTEGER",
    "sorteado": "INTEGER NOT NULL DEFAULT 0",
    "papel": "TEXT",  # imagens: decorativa, miniatura ou conteudo (pelo endereço)
    "classe": "TEXT",  # mídias: fotografia, mapa, recorte_jornal, documento ou desconhecida
    "sha256_lido": "TEXT",  # resumo da página lida em memória, para achar repetidas
}


class ControlDB:
    def __init__(self, storage: Storage) -> None:
        self.storage = storage
        path = storage.path(DB_RELATIVE)
        if not path.exists() and any(storage.path("control/checkpoints").glob("*.sqlite3")):
            raise StorageWriteError(
                "O banco de controle sumiu, mas há cópias dele em control/checkpoints. Nenhum "
                "banco vazio foi criado. Use restore-db ou rebuild-db. Veja docs/RECOVERY.md."
            )
        with self._translate():
            self.conn = sqlite3.connect(path, isolation_level=None, timeout=10)
            self.conn.row_factory = sqlite3.Row
            for pragma in (
                "journal_mode=DELETE",
                "synchronous=EXTRA",
                "foreign_keys=ON",
                "temp_store=MEMORY",
            ):
                self.conn.execute(f"PRAGMA {pragma}")
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise StorageWriteError(
                    "O banco de controle foi criado por uma versão mais nova do projeto."
                )
            if self.conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise StorageWriteError(
                    "O banco de controle está corrompido. Nada foi alterado. Veja docs/RECOVERY.md."
                )
            self._migrate()

    def _migrate(self) -> None:
        self.conn.executescript(SCHEMA)
        present = {row["name"] for row in self.conn.execute("PRAGMA table_info(recursos)")}
        for column, kind in _ADDED_COLUMNS.items():
            if column not in present:
                self.conn.execute(f"ALTER TABLE recursos ADD COLUMN {column} {kind}")
        if "papel" not in present:
            self.conn.executemany(
                "UPDATE recursos SET papel=? WHERE id=?",
                [
                    (image_role(row["url"]), row["id"])
                    for row in self.conn.execute(
                        "SELECT id, url FROM recursos WHERE tipo='imagem'"
                    ).fetchall()
                ],
            )
        self.conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @classmethod
    def snapshot(cls, storage: Storage, relative: str | None = None) -> "ControlDB":
        """Cópia de um backup em memória, com as tabelas atuais. O arquivo não é alterado.

        Sem `relative`, um banco vazio em memória.
        """
        db = cls.__new__(cls)
        db.storage = storage
        with db._translate():
            db.conn = sqlite3.connect(":memory:", isolation_level=None)
            if relative:
                db.conn.deserialize(storage.path(relative).read_bytes())
            db.conn.row_factory = sqlite3.Row
            db.conn.execute("PRAGMA foreign_keys=ON")
            if db.scalar("PRAGMA user_version") > SCHEMA_VERSION:
                raise StorageWriteError(f"{relative} foi criado por uma versão mais nova.")
            db._migrate()
        return db

    @contextmanager
    def _translate(self) -> Iterator[None]:
        try:
            yield
        except sqlite3.Error as exc:
            if not self.storage.is_alive():
                raise StorageDisconnected(
                    "O HD externo foi desconectado durante o acesso ao banco de controle. "
                    "Reconecte e execute: python -m memoria_ferroviaria resume"
                ) from exc
            raise StorageWriteError(
                f"Falha no banco de controle: {exc}. Veja docs/RECOVERY.md."
            ) from exc

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Transação curta: tudo ou nada."""
        self.storage.ensure_alive()
        with self._translate():
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def query(self, sql: str, params: Iterable | dict = ()) -> list[sqlite3.Row]:
        with self._translate():
            return self.conn.execute(sql, params).fetchall()

    def scalar(self, sql: str, params: Iterable = ()) -> object:
        rows = self.query(sql, params)
        return rows[0][0] if rows else None

    def close(self) -> None:
        with suppress(sqlite3.Error):
            self.conn.close()

    # --------------------------------------------------------------- recursos
    def add_resource(self, url: str, kind: str, *, external: bool = False, depth: int = 0) -> int:
        state = State.EXTERNAL if external else State.DISCOVERED
        with self.tx() as c:
            return self._add(c, url, kind, state, depth)

    @staticmethod
    def _add(
        c: sqlite3.Connection,
        url: str,
        kind: str,
        state: State,
        depth: int,
        source_id: int | None = None,
        note: str | None = None,
    ) -> int:
        c.execute(
            "INSERT INTO recursos (url, tipo, estado, profundidade, descoberto_em, origem_id, "
            "ultimo_erro, papel) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (url) DO NOTHING",
            (
                url,
                kind,
                state,
                depth,
                now_iso(),
                source_id,
                note,
                image_role(url) if kind == IMAGE else None,
            ),
        )
        return c.execute("SELECT id FROM recursos WHERE url=?", (url,)).fetchone()[0]

    def add_links(self, source_id: int, links: Iterable, depth: int) -> int:
        """Registra os destinos de uma página. Links externos nunca entram na fila."""
        before = self.scalar("SELECT COUNT(*) FROM recursos")
        with self.tx() as c:
            for link in links:
                state = State.EXTERNAL if link.external else State.DISCOVERED
                if link.ignored:
                    state = State.IGNORED
                target = self._add(c, link.url, link.kind, state, depth, source_id, link.ignored)
                c.execute(
                    "INSERT OR IGNORE INTO vinculos VALUES (?,?,?)",
                    (source_id, target, link.relation),
                )
        return self.scalar("SELECT COUNT(*) FROM recursos") - before

    def add_index_entries(self, source_id: int, entries: Iterable) -> None:
        with self.tx() as c:
            c.executemany(
                "INSERT OR IGNORE INTO entradas_indice VALUES (?,?,?,?,?)",
                [(source_id, e.name, e.company, e.line, e.url) for e in entries],
            )

    def save_facts(
        self,
        resource_id: int,
        *,
        parser: str,
        data: dict | None,
        layout: str | None,
        seconds: float,
        error: str | None = None,
        changes: Iterable[dict] = (),
        origin: str = "",
    ) -> None:
        """Dados factuais de uma estação, sem textos autorais. `changes` vai para `divergencias`.

        Uma leitura com falha nunca apaga a ficha íntegra de uma leitura anterior.
        """
        with self.tx() as c:
            written = c.execute(
                "INSERT INTO fatos_estacao VALUES (?,?,?,?,?,?,?) ON CONFLICT (recurso_id) DO "
                "UPDATE SET versao_parser=excluded.versao_parser, dados=excluded.dados, "
                "leiaute=excluded.leiaute, segundos=excluded.segundos, "
                "registrado_em=excluded.registrado_em, erro=excluded.erro "
                "WHERE excluded.erro IS NULL OR fatos_estacao.dados IS NULL OR "
                "(fatos_estacao.erro IS NOT NULL AND excluded.dados IS NOT NULL)",
                (
                    resource_id,
                    parser,
                    json.dumps(data, ensure_ascii=False) if data else None,
                    layout,
                    seconds,
                    now_iso(),
                    error,
                ),
            ).rowcount
            for change in changes if written else ():
                self._diverge(c, resource_id, resource_id, origin=origin, **change)

    @staticmethod
    def _diverge(
        c: sqlite3.Connection,
        resource_id: int,
        page_id: int,
        *,
        campo: str,
        tipo: str,
        anterior: object,
        novo: object,
        origin: str,
    ) -> None:
        def text(value: object) -> str | None:
            return json.dumps(value, ensure_ascii=False) if value else None

        c.execute(
            "INSERT INTO divergencias (recurso_id, pagina_id, campo, tipo, anterior, novo, origem, "
            "situacao, registrado_em) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                resource_id,
                page_id,
                campo,
                tipo,
                text(anterior),
                text(novo),
                origin,
                "revisar" if tipo in ("alterado", "mantido") else "informativa",
                now_iso(),
            ),
        )

    def save_media(self, page_id: int, media: Iterable[dict], depth: int) -> None:
        """Associa as mídias à página e classifica. O recurso é registrado antes da classe.

        Guarda só indicadores (tem legenda, quantos créditos). O texto da legenda é autoral e fica
        para a coleta autorizada. Uma classe conhecida nunca volta a ser desconhecida, e um indício
        diferente em outra leitura vira divergência para revisão. Associações de uma leitura
        anterior que não reapareceram são mantidas, também com registro.
        """
        items: dict[str, dict] = {}
        for item in media:  # a mesma foto pode aparecer duas vezes: vale a que tem legenda
            old = items.get(item["url"])
            if old is None or item["tem_legenda"] > old["tem_legenda"]:
                items[item["url"]] = item
        with self.tx() as c:

            def resource(url: str | None) -> int | None:
                if url is None:
                    return None
                return self._add(c, url, classify(url), State.DISCOVERED, depth, page_id)

            before = {
                r["recurso_id"]: r["url"]
                for r in c.execute(
                    "SELECT m.recurso_id, r.url FROM midias_pagina m "
                    "JOIN recursos r ON r.id=m.recurso_id WHERE m.pagina_id=?",
                    (page_id,),
                )
            }
            paired = {i["url_miniatura"] for i in items.values()}
            for old, url in before.items():
                if url in items or url in paired:
                    c.execute(
                        "DELETE FROM midias_pagina WHERE pagina_id=? AND recurso_id=?",
                        (page_id, old),
                    )
                else:
                    self._diverge(c, old, page_id, campo="midia", tipo="mantido", anterior=url,
                                  novo=None, origin="site")  # fmt: skip
            for item in items.values():
                target = resource(item["url"])
                known = c.execute("SELECT classe FROM recursos WHERE id=?", (target,)).fetchone()[0]
                if UNKNOWN_CLASS not in (known or UNKNOWN_CLASS, item["classe"]) and (
                    known != item["classe"]
                ):
                    self._diverge(c, target, page_id, campo="classe_imagem", tipo="mantido",
                                  anterior=known, novo=item["classe"], origin="site")  # fmt: skip
                c.execute(
                    "INSERT INTO midias_pagina VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        page_id,
                        target,
                        resource(item["url_miniatura"]),
                        resource(item["url_vinculada"]),
                        item["classe"],
                        item["capa"],
                        item["exibida"],
                        item["tem_legenda"],
                        item["legenda_compartilhada"],
                        item["creditos"],
                    ),
                )
                c.execute(
                    "UPDATE recursos SET classe=? WHERE id=? AND COALESCE(classe, ?)=?",
                    (item["classe"], target, UNKNOWN_CLASS, UNKNOWN_CLASS),
                )
            c.execute(
                "UPDATE recursos SET classe=? WHERE classe IS NULL AND papel='conteudo' AND "
                "estado<>? AND id IN (SELECT destino_id FROM vinculos WHERE origem_id=?)",
                (UNKNOWN_CLASS, State.EXTERNAL, page_id),
            )

    # ------------------------------------------------------ falhas e revisitas
    def record_failure(
        self,
        resource_id: int,
        *,
        url: str,
        stage: str,
        exception: str,
        message: str,
        trace: str,
        parser: str,
        sha256: str | None,
    ) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO falhas_extracao (recurso_id, url, etapa, excecao, mensagem, "
                "traceback, ocorrido_em, versao_parser, sha256_lido) VALUES (?,?,?,?,?,?,?,?,?)",
                (resource_id, url, stage, exception, message, trace, now_iso(), parser, sha256),
            )
        self.mark_revisits([(resource_id, "falha_extracao")])

    def mark_revisits(self, pages: Iterable[tuple[int, str]]) -> None:
        """Anota páginas a reler no futuro. Repetir a anotação não duplica nada."""
        with self.tx() as c:
            c.executemany(
                "INSERT INTO revisitas (recurso_id, motivo, registrado_em) VALUES (?,?,?) "
                "ON CONFLICT (recurso_id, motivo) DO UPDATE SET situacao='pendente', "
                "registrado_em=excluded.registrado_em WHERE revisitas.situacao<>'pendente'",
                [(page, reason, now_iso()) for page, reason in pages],
            )

    def resolve_page(self, resource_id: int) -> None:
        """A página foi lida por inteiro: falhas e revisitas pendentes dela estão resolvidas."""
        with self.tx() as c:
            for table in ("falhas_extracao", "revisitas"):
                c.execute(
                    f"UPDATE {table} SET situacao='resolvida' WHERE recurso_id=? "
                    "AND situacao='pendente'",
                    (resource_id,),
                )

    def update_resource(
        self,
        resource_id: int,
        *,
        also: Callable[[sqlite3.Connection], None] = lambda connection: None,
        **fields: object,
    ) -> None:
        assignments = ", ".join(f"{name}=?" for name in fields)
        with self.tx() as c:
            c.execute(
                f"UPDATE recursos SET {assignments} WHERE id=?", (*fields.values(), resource_id)
            )
            also(c)

    def start_attempt(self, resource_id: int) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE recursos SET estado=?, tentativas=tentativas+1 WHERE id=?",
                (State.IN_PROGRESS, resource_id),
            )

    def undo_attempt(self) -> None:
        """O acesso não aconteceu por causa deste computador: não conta como tentativa."""
        with self.tx() as c:
            c.execute(
                "UPDATE recursos SET tentativas=MAX(0, tentativas-1) WHERE estado=?",
                (State.IN_PROGRESS,),
            )

    def release_in_progress(self) -> int:
        """Devolve à fila o que ficou no meio do caminho em uma interrupção."""
        with self.tx() as c:
            return c.execute(
                "UPDATE recursos SET estado=CASE WHEN EXISTS (SELECT 1 FROM versoes v "
                "WHERE v.recurso_id=recursos.id AND v.atual=1) THEN ? ELSE ? END WHERE estado=?",
                (State.COLLECTED, State.DISCOVERED, State.IN_PROGRESS),
            ).rowcount

    # ---------------------------------------------------------------- versões
    def current_version(self, resource_id: int) -> sqlite3.Row | None:
        rows = self.query("SELECT * FROM versoes WHERE recurso_id=? AND atual=1", (resource_id,))
        return rows[0] if rows else None

    def add_version(
        self,
        resource_id: int,
        *,
        sha256: str,
        size: int,
        path: str,
        origin: str,
        http: dict,
        fields: dict,
        also: Callable[[sqlite3.Connection], None] = lambda connection: None,
        when: str | None = None,
    ) -> bool:
        """Registra a versão e o estado do recurso juntos. Retorna True se o conteúdo é novo."""
        current = self.current_version(resource_id)
        is_new = current is None or current["sha256"] != sha256
        updates = {
            "estado": State.COLLECTED,
            "ultimo_erro": None,
            "ausente_desde": None,
            "verificado_em": now_iso(),
            **fields,
        }
        with self.tx() as c:
            if is_new:
                c.execute("UPDATE versoes SET atual=0 WHERE recurso_id=?", (resource_id,))
                c.execute(
                    "INSERT INTO versoes (recurso_id, sha256, tamanho, caminho, coletado_em, "
                    "origem, http_json) VALUES (?,?,?,?,?,?,?)",
                    (
                        resource_id,
                        sha256,
                        size,
                        path,
                        when or now_iso(),
                        origin,
                        json.dumps(http, ensure_ascii=False),
                    ),
                )
            assignments = ", ".join(f"{name}=?" for name in updates)
            c.execute(
                f"UPDATE recursos SET {assignments} WHERE id=?", (*updates.values(), resource_id)
            )
            also(c)  # registros WARC da mesma captura: tudo ou nada
        return is_new

    # -------------------------------------------------------------- execuções
    def start_run(self, command: str) -> int:
        with self.tx() as c:
            c.execute(
                "UPDATE execucoes SET situacao='interrompida', fim=? WHERE situacao='em_andamento'",
                (now_iso(),),
            )
            return c.execute(
                "INSERT INTO execucoes (comando, inicio, situacao) VALUES (?,?,'em_andamento')",
                (command, now_iso()),
            ).lastrowid

    def finish_run(
        self, run_id: int, status: str, resources: int, size: int, seconds: float, detail: str = ""
    ) -> None:
        with self.tx() as c:
            c.execute(
                "UPDATE execucoes SET fim=?, situacao=?, recursos=?, bytes=?, segundos=?, "
                "detalhe=? WHERE id=?",
                (now_iso(), status, resources, size, seconds, detail, run_id),
            )

    # ---------------------------------------------------------------- sessões
    def start_session(self, command: str, seconds: float | None, resources: int | None) -> int:
        """Uma sessão que ficou aberta terminou sem aviso: vale o último andamento gravado."""
        with self.tx() as c:
            c.execute(
                "UPDATE sessoes SET situacao='interrompida', fim=atualizado_em, "
                "detalhe='encerrada sem aviso' WHERE situacao='em_andamento'"
            )
            return c.execute(
                "INSERT INTO sessoes (comando, inicio, atualizado_em, situacao, limite_segundos, "
                "limite_recursos) VALUES (?,?,?,'em_andamento',?,?)",
                (command, now_iso(), now_iso(), seconds, resources),
            ).lastrowid

    def update_session(self, session_id: int, **fields: object) -> None:
        values = {"atualizado_em": now_iso(), **fields}
        assignments = ", ".join(f"{name}=?" for name in values)
        with self.tx() as c:
            c.execute(
                f"UPDATE sessoes SET {assignments} WHERE id=?", (*values.values(), session_id)
            )

    # ------------------------------------------------------------ checkpoints
    def save_copy(self, relative: str) -> str:
        """Cópia consistente do banco em um arquivo novo, conferida antes de receber o nome."""
        target = self.storage.path(relative)
        if target.exists():
            raise StorageWriteError(f"{relative} já existe. Nada foi sobrescrito.")
        size = self.scalar("PRAGMA page_count") * self.scalar("PRAGMA page_size")
        self.storage.ensure_space(size)
        part = self.storage.new_part()
        with self.storage.guarded(), self._translate():
            copy = sqlite3.connect(part)
            try:
                self.conn.backup(copy)
                problem = copy.execute("PRAGMA quick_check").fetchone()[0]
            finally:
                copy.close()
            if problem != "ok":
                raise StorageWriteError(f"A cópia do banco não passou na conferência: {problem}")
            target.parent.mkdir(parents=True, exist_ok=True)
            part.replace(target)
        return relative

    def checkpoint(self, keep: int = 5) -> str:
        """Cópia para recuperação após uma corrupção. Ficam as `keep` mais novas."""
        relative = self.save_copy(f"control/checkpoints/controle-{stamp()}.sqlite3")
        with self.storage.guarded():
            folder = self.storage.path("control/checkpoints")
            for old in sorted(folder.glob("controle-*.sqlite3"))[:-keep]:
                old.unlink()
        return relative

    def integrity_problems(self) -> list[str]:
        rows = [r[0] for r in self.query("PRAGMA integrity_check")]
        problems = [] if rows == ["ok"] else rows
        orphans = self.query("PRAGMA foreign_key_check")
        return problems + [f"vínculo órfão na tabela {r[0]}" for r in orphans]
