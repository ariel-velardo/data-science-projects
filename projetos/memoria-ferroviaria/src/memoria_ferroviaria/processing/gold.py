"""Silver -> Gold: tabelas em SQLite e Parquet, reconstruídas por inteiro a cada execução."""

import json
import sqlite3

import polars as pl

from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.processing.silver import load_stations
from memoria_ferroviaria.storage.manager import Storage

GOLD_DB = "gold/sqlite/acervo.sqlite3"
TXT, INT, NUM, LOG = pl.String, pl.Int64, pl.Float64, pl.Boolean

SCHEMAS: dict[str, dict[str, type[pl.DataType]]] = {
    "estacoes": {
        "id_interno": TXT,
        "codigo": TXT,
        "nome": TXT,
        "nome_original": TXT,
        "nomes_anteriores": TXT,
        "uf": TXT,
        "municipio": TXT,
        "linha": TXT,
        "ramal": TXT,
        "km": NUM,
        "km_original": TXT,
        "km_ano_referencia": INT,
        "altitude_m": NUM,
        "altitude_original": TXT,
        "uso_informado": TXT,
        "uso_ano_referencia": INT,
        "trilhos": TXT,
        "trilhos_original": TXT,
        "conservacao": TXT,
        "coordenadas_original": TXT,
        "atualizacao_pagina": TXT,
        "url_original": TXT,
        "coletado_em": TXT,
        "sha256_origem": TXT,
        "pasta": TXT,
        "alertas": TXT,
    },
    "datas": {
        "id_interno": TXT,
        "evento": TXT,
        "ordem": INT,
        "original": TXT,
        "normalizado": TXT,
        "inicio": TXT,
        "fim": TXT,
        "precisao": TXT,
        "aproximada": LOG,
        "incerta": LOG,
        "qualificador": TXT,
        "observacao": TXT,
    },
    "companhias": {
        "id_interno": TXT,
        "ordem": INT,
        "nome": TXT,
        "ano_inicio": INT,
        "ano_fim": INT,
        "em_aberto": LOG,
        "original": TXT,
    },
    "municipios_anteriores": {
        "id_interno": TXT,
        "ordem": INT,
        "nome": TXT,
        "ano_inicio": INT,
        "ano_fim": INT,
        "em_aberto": LOG,
        "original": TXT,
    },
    "vizinhas": {"id_interno": TXT, "posicao": TXT, "nome": TXT, "url": TXT, "id_vizinha": TXT},
    "midias": {
        "id_interno": TXT,
        "tipo": TXT,
        "url": TXT,
        "url_miniatura": TXT,
        "url_vinculada": TXT,
        "capa": LOG,
        "exibida": LOG,
        "legenda": TXT,
        "legenda_compartilhada": LOG,
        "texto_alternativo": TXT,
        "creditos": TXT,
        "sha256": TXT,
        "caminho": TXT,
        "largura": INT,
        "altura": INT,
        "sha256_miniatura": TXT,
        "caminho_miniatura": TXT,
    },
    # Sem chave de estação: incluem o que não tem página própria ou não tem ficha.
    "entradas_indice": {
        "pagina_indice": TXT,
        "nome": TXT,
        "companhia": TXT,
        "linha": TXT,
        "url": TXT,
    },
    "paginas": {
        "url": TXT,
        "categoria": TXT,
        "pasta": TXT,
        "sha256": TXT,
        "erro": TXT,
    },
}
_INDEPENDENT = {"entradas_indice", "paginas"}
_EVENTS = {
    "inauguracao": "inauguracao",
    "fechamento": "fechamento",
    "demolicao": "demolicao",
    "construcao_predio": "construcao_predio",
}


def _get(value: dict | None, key: str):
    return value.get(key) if value else None


def build_rows(stations: list[dict]) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {name: [] for name in SCHEMAS}
    by_url = {s["url_original"]: s["id_interno"] for s in stations}
    for s in stations:
        sid = s["id_interno"]
        rows["estacoes"].append(
            {
                "id_interno": sid,
                "codigo": s["codigo"],
                "nome": _get(s["nome"], "normalizado"),
                "nome_original": _get(s["nome"], "original"),
                "nomes_anteriores": json.dumps(s["nomes_anteriores"], ensure_ascii=False),
                "uf": s["uf"],
                "municipio": _get(s["municipio"], "normalizado"),
                "linha": _get(s["linha"], "original"),
                "ramal": _get(s["ramal"], "original"),
                "km": _get(s["quilometragem"], "normalizado"),
                "km_original": _get(s["quilometragem"], "original"),
                "km_ano_referencia": _get(s["quilometragem"], "ano_referencia"),
                "altitude_m": _get(s["altitude_m"], "normalizado"),
                "altitude_original": _get(s["altitude_m"], "original"),
                "uso_informado": _get(s["uso_informado"], "original"),
                "uso_ano_referencia": _get(s["uso_informado"], "ano_referencia"),
                "trilhos": _get(s["trilhos"], "normalizado"),
                "trilhos_original": _get(s["trilhos"], "original"),
                "conservacao": _get(s["conservacao"], "normalizado"),
                "coordenadas_original": _get(s["coordenadas"], "original"),
                "atualizacao_pagina": _get(s["atualizacao_pagina"], "normalizado"),
                "url_original": s["url_original"],
                "coletado_em": s["coletado_em"],
                "sha256_origem": s["sha256_origem"],
                "pasta": s["pasta"],
                "alertas": json.dumps(s["alertas"], ensure_ascii=False),
            }
        )
        for event, column in _EVENTS.items():
            rows["datas"] += [
                {"id_interno": sid, "evento": event, "ordem": i, **d}
                for i, d in enumerate(s[column], 1)
            ]
        for table in ("companhias", "municipios_anteriores"):
            rows[table] += [{"id_interno": sid, "ordem": i, **c} for i, c in enumerate(s[table], 1)]
        for position, column in (
            ("anterior", "estacoes_anteriores"),
            ("proxima", "proximas_estacoes"),
        ):
            rows["vizinhas"] += [
                {"id_interno": sid, "posicao": position, **n, "id_vizinha": by_url.get(n["url"])}
                for n in s[column]
            ]
        rows["midias"] += [
            {"id_interno": sid, **m, "creditos": json.dumps(m["creditos"], ensure_ascii=False)}
            for m in s["midias"]
        ]
    return rows


def build_gold(storage: Storage, db: ControlDB) -> dict[str, int]:
    """Grava em arquivos temporários e só então substitui os anteriores."""
    rows = build_rows(load_stations(storage, db))
    rows["entradas_indice"] = [
        {**dict(r), "url": r["url"] or None}
        for r in db.query(
            "SELECT r.url AS pagina_indice, e.nome, e.companhia, e.linha, e.url "
            "FROM entradas_indice e JOIN recursos r ON r.id=e.origem_id ORDER BY r.url, e.nome"
        )
    ]
    rows["paginas"] = [
        dict(r)
        for r in db.query(
            "SELECT r.url, p.categoria, p.pasta, p.sha256, p.erro FROM processados p "
            "JOIN recursos r ON r.id=p.recurso_id ORDER BY r.url"
        )
    ]
    frames = {name: pl.DataFrame(rows[name], schema=schema) for name, schema in SCHEMAS.items()}
    storage.ensure_space()
    part = storage.new_part()
    with storage.guarded():
        for name, frame in frames.items():
            temporary = storage.new_part()
            frame.write_parquet(temporary)
            temporary.replace(storage.path(f"gold/parquet/{name}.parquet"))
        sql_types = {TXT: "TEXT", INT: "INTEGER", NUM: "REAL", LOG: "INTEGER"}
        conn = sqlite3.connect(part)
        try:
            conn.execute("PRAGMA temp_store=MEMORY")  # nada de temporários no SSD
            for name, schema in SCHEMAS.items():
                key = (
                    " PRIMARY KEY"
                    if name == "estacoes"
                    else (" NOT NULL REFERENCES estacoes (id_interno)")
                )
                columns = ", ".join(
                    f"{c} {sql_types[t]}{key if c == 'id_interno' else ''}"
                    for c, t in schema.items()
                )
                conn.execute(f"CREATE TABLE {name} ({columns})")
                marks = ",".join("?" * len(schema))
                conn.executemany(f"INSERT INTO {name} VALUES ({marks})", frames[name].iter_rows())
                if name != "estacoes" and name not in _INDEPENDENT:
                    conn.execute(f"CREATE INDEX ix_{name} ON {name} (id_interno)")
            conn.commit()
        except sqlite3.OperationalError as exc:
            raise OSError(f"SQLite: {exc}") from exc
        finally:
            conn.close()
        part.replace(storage.path(GOLD_DB))
    return {name: frame.height for name, frame in frames.items()}
