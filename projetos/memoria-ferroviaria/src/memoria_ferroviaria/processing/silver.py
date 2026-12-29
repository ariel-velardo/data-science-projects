"""Bronze -> Silver: uma pasta por estação, em UTF-8, com referências relativas."""

import json
from collections import Counter
from dataclasses import dataclass, field
from traceback import format_exception

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.database.control import ControlDB
from memoria_ferroviaria.errors import is_infrastructure
from memoria_ferroviaria.models.station import Media, Station
from memoria_ferroviaria.parsers.media import parse_media
from memoria_ferroviaria.parsers.station import (
    PARSER_VERSION,
    classify_page,
    parse_station,
    station_id,
)
from memoria_ferroviaria.parsers.text import block_text, decode_html, make_soup, squash
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import image_size, now_iso, slugify
from memoria_ferroviaria.utils.logs import log


@dataclass
class ProcessStats:
    stations: int = 0
    other_pages: int = 0
    skipped: int = 0
    failures: list[str] = field(default_factory=list)


def station_folder(db: ControlDB, resource_id: int, station: Station) -> str:
    """Pasta estável: a primeira escolhida é mantida, mesmo se o nome mudar na página."""
    previous = db.scalar("SELECT pasta FROM processados WHERE recurso_id=?", (resource_id,))
    if previous and previous.startswith("silver/stations/"):
        return previous
    slug = slugify((station.nome.normalizado if station.nome else None) or "sem-nome")
    short = station.id_interno[:8]
    folder = f"silver/stations/{station.uf or '_SEM_UF'}/{station.codigo or 'SEM-CODIGO'}-{slug}"
    if station.codigo is None or db.scalar("SELECT 1 FROM processados WHERE pasta=?", (folder,)):
        folder += f"-{short}"  # sem código, ou código repetido em outra página
    return folder


def write_station(storage: Storage, folder: str, station: Station, full_text: str) -> None:
    testimonies = "\n\n".join(
        f"[{t.tipo}] {t.texto}\n({t.atribuicao})" for t in station.depoimentos
    )
    texts = {
        "conteudo_completo.txt": full_text,
        "historia_estacao.txt": station.historia_estacao or "",
        "historia_linha.txt": station.historia_linha or "",
        "depoimentos.txt": testimonies,
        "referencias.txt": "\n".join(station.referencias),
    }
    for name, text in texts.items():
        storage.write_text(f"{folder}/{name}", text + "\n" if text else "")
    storage.write_json(f"{folder}/midias.json", [m.model_dump(mode="json") for m in station.midias])
    storage.write_json(
        f"{folder}/creditos.json",
        {
            "autor_pagina": station.autor_pagina,
            "url_original": station.url_original,
            "referencias": station.referencias,
            "depoimentos": [t.atribuicao for t in station.depoimentos],
            "midias": [
                {"url": m.url, "legenda": m.legenda, "creditos": m.creditos} for m in station.midias
            ],
            "observacao": "Créditos extraídos automaticamente; a legenda original prevalece.",
        },
    )
    # metadados.json é o último arquivo: sua presença indica pasta completa.
    storage.write_json(f"{folder}/metadados.json", station.factual())


def write_page(storage: Storage, row, category: str, soup, full_text: str, db: ControlDB) -> str:
    """Páginas sem ficha (túneis, índices, textos avulsos) também chegam à Silver."""
    identifier = station_id(row["url"])
    name = slugify(row["url"].split("/", 3)[-1].rsplit(".", 1)[0]) or "inicio"
    folder = f"silver/pages/{name}-{identifier[:8]}"
    # Reaproveita a leitura de mídias; a ficha da estação fica vazia.
    holder = Station(id_interno=identifier, url_original=row["url"], versao_parser=PARSER_VERSION)
    parse_media(soup, row["url"], holder, None, None)
    _attach_media(storage, db, holder.midias)
    storage.write_text(f"{folder}/conteudo_completo.txt", full_text + "\n")
    storage.write_json(f"{folder}/midias.json", [m.model_dump(mode="json") for m in holder.midias])
    storage.write_json(
        f"{folder}/metadados.json",
        {
            "id_interno": identifier,
            "categoria": category,
            "titulo": squash(soup.title.get_text()) if soup.title else None,
            "url_original": row["url"],
            "coletado_em": row["coletado_em"],
            "sha256_origem": row["sha256"],
            "versao_parser": PARSER_VERSION,
            "alertas": holder.alertas,
        },
    )
    return folder


def _attach_media(storage: Storage, db: ControlDB, items: list[Media]) -> None:
    """Liga cada mídia ao arquivo preservado, inclusive quando a URL foi redirecionada."""

    def find(url: str | None):
        rows = url and db.query(
            "SELECT v.sha256, v.caminho FROM recursos r "
            "JOIN recursos d ON d.url=COALESCE(r.url_final, r.url) "
            "JOIN versoes v ON v.recurso_id=d.id AND v.atual=1 WHERE r.url=?",
            (url,),
        )
        return rows[0] if rows else None

    for media in items:
        if main := find(media.url):
            media.sha256, media.caminho = main["sha256"], main["caminho"]
            with storage.guarded():
                path = storage.path(main["caminho"])
                size = image_size(path.read_bytes()) if path.exists() else None
            media.largura, media.altura = size or (None, None)
        if thumb := find(media.url_miniatura):
            media.sha256_miniatura, media.caminho_miniatura = thumb["sha256"], thumb["caminho"]


def process_pages(storage: Storage, db: ControlDB, *, force: bool = False) -> ProcessStats:
    """Processa páginas novas ou alteradas. Reexecutar não refaz o que já está em dia."""
    stats = ProcessStats()
    rows = db.query(
        "SELECT r.id, r.url, r.content_type, v.sha256, v.caminho, v.coletado_em, "
        "p.sha256 AS feito, p.versao_parser, p.erro, p.pasta FROM recursos r "
        "JOIN versoes v ON v.recurso_id=r.id AND v.atual=1 "
        "LEFT JOIN processados p ON p.recurso_id=r.id WHERE r.tipo=? ORDER BY r.id",
        (urls.PAGE,),
    )
    for row in rows:
        media_changed = db.scalar(
            "SELECT 1 FROM vinculos l JOIN versoes v ON v.recurso_id=l.destino_id "
            "JOIN processados p ON p.recurso_id=l.origem_id "
            "WHERE l.origem_id=? AND v.coletado_em >= p.processado_em LIMIT 1",
            (row["id"],),
        )
        up_to_date = row["feito"] == row["sha256"] and row["versao_parser"] == PARSER_VERSION
        # Pasta apagada ou incompleta na Silver: é refeita a partir da Bronze.
        complete = bool(row["pasta"]) and storage.path(f"{row['pasta']}/metadados.json").exists()
        if up_to_date and complete and not row["erro"] and not media_changed and not force:
            stats.skipped += 1
            continue
        category, folder, error = "outra", None, None
        started = now_iso()
        try:
            data = storage.read_bytes(row["caminho"])
            soup = make_soup(decode_html(data, row["content_type"] or "")[0])
            category = classify_page(soup)
            if category == "estacao":
                station = parse_station(data, row["url"], row["content_type"] or "")
                station.coletado_em = row["coletado_em"]
                station.sha256_origem = row["sha256"]
                _attach_media(storage, db, station.midias)
                folder = station_folder(db, row["id"], station)
            full_text = block_text(soup.body or soup)
        except Exception as exc:
            if is_infrastructure(exc) and not isinstance(exc, FileNotFoundError):
                raise
            # Uma página problemática não interrompe as demais; fica registrada para revisão.
            error = f"{type(exc).__name__}: {exc}"
            stats.failures.append(f"{row['url']}: {error}")
            log("erro_extracao", 30, url=row["url"], traceback="".join(format_exception(exc)))
            _record_failure(db, row, error)
            continue
        if folder:
            write_station(storage, folder, station, full_text)
            stats.stations += 1
        else:
            folder = write_page(storage, row, category, soup, full_text, db)
            stats.other_pages += 1
        with db.tx() as c:
            c.execute(
                "INSERT INTO processados VALUES (?,?,?,?,?,?,?) ON CONFLICT (recurso_id) DO "
                "UPDATE SET sha256=excluded.sha256, versao_parser=excluded.versao_parser, "
                "categoria=excluded.categoria, pasta=excluded.pasta, "
                "processado_em=excluded.processado_em, erro=NULL",
                (row["id"], row["sha256"], PARSER_VERSION, category, folder, started, None),
            )
    write_groupings(storage, db)
    return stats


def _record_failure(db: ControlDB, row, error: str) -> None:
    """Guarda o erro sem tirar da Gold o resultado válido de uma execução anterior."""
    with db.tx() as c:
        c.execute(
            "INSERT INTO processados VALUES (?,?,?,'erro',NULL,?,?) "
            "ON CONFLICT (recurso_id) DO UPDATE SET erro=excluded.erro",
            (row["id"], row["sha256"], PARSER_VERSION, now_iso(), error),
        )


def load_stations(storage: Storage, db: ControlDB) -> list[dict]:
    """Metadados e mídias de todas as estações da camada Silver."""
    result = []
    for row in db.query(
        "SELECT pasta FROM processados WHERE categoria='estacao' AND pasta IS NOT NULL "
        "ORDER BY pasta"
    ):
        folder = storage.path(row["pasta"])
        data = json.loads((folder / "metadados.json").read_text("utf-8"))
        data["midias"] = json.loads((folder / "midias.json").read_text("utf-8"))
        data["pasta"] = row["pasta"]
        result.append(data)
    return result


def write_groupings(storage: Storage, db: ControlDB) -> None:
    """Listas de ferrovias, linhas, municípios e mídias, derivadas das estações."""
    stations = load_stations(storage, db)
    railways, lines, cities = Counter(), Counter(), Counter()
    media = []
    for s in stations:
        railways.update({c["nome"] for c in s["companhias"]})
        if value := s["linha"] or s["ramal"]:
            lines[(s["uf"], value["original"])] += 1
        if s["municipio"]:
            cities[(s["uf"], s["municipio"]["normalizado"])] += 1
        media += [{"estacao": s["id_interno"], **m} for m in s["midias"]]
    storage.write_json(
        "silver/railways/ferrovias.json",
        [{"nome": n, "estacoes": q} for n, q in sorted(railways.items())],
    )
    order = lambda item: (item[0][0] or "", item[0][1] or "")  # noqa: E731
    storage.write_json(
        "silver/lines/linhas.json",
        [{"uf": k[0], "nome": k[1], "estacoes": q} for k, q in sorted(lines.items(), key=order)],
    )
    storage.write_json(
        "silver/municipalities/municipios.json",
        [{"uf": k[0], "nome": k[1], "estacoes": q} for k, q in sorted(cities.items(), key=order)],
    )
    storage.write_json("silver/media/midias.json", media)
