"""Extração de páginas de estação.

O site usa há duas décadas a mesma ficha em tabela, com pequenas variações. O parser se
apoia em rótulos ("Altitude:", "Uso atual:") e no código (SP-0839); classes CSS são só reforço.
Campo ausente fica vazio e texto desconhecido na ficha vai para `campos_nao_reconhecidos`.
"""

import re
import uuid
from collections.abc import Callable

from bs4 import BeautifulSoup, Tag
from bs4.element import PreformattedString

from memoria_ferroviaria.crawler import urls
from memoria_ferroviaria.errors import is_infrastructure
from memoria_ferroviaria.models.station import (
    HistoricalValue,
    IndexEntry,
    NeighborStation,
    Station,
    Testimony,
)
from memoria_ferroviaria.parsers.media import CAPTION, PRESS, parse_media
from memoria_ferroviaria.parsers.text import (
    block_lines,
    block_text,
    decode_html,
    make_soup,
    squash,
)
from memoria_ferroviaria.parsers.values import (
    is_municipality,
    is_unnamed,
    parse_altitude,
    parse_company,
    parse_date,
    parse_dates,
    parse_measure,
    parse_named_period,
    parse_tracks,
    reference_year,
)
from memoria_ferroviaria.utils.common import slugify

PARSER_VERSION = "7"
# Página lida por esta versão ou depois não precisa de novo acesso: as mudanças seguintes se aplicam
# aos textos guardados.
READING_VERSION = 6

# Aceita os erros de digitação "SP--0896" e "SPP-0980", que ficam anotados em um alerta.
CODE = re.compile(r"^([A-Z]{2})(?:(?<=SP)P)?\s*--?\s*(\d{3,5}[A-Za-z]?)$")
_MUNICIPALITY = re.compile(
    r"Munic[ií]pios?\s+(?:de|do|da|dos|das|d')\s*(.*?)\s*,\s*([A-Z]{2})\b(.*)$", re.I
)
# "Município de", sem UF e às vezes sem nome: só vale na célula com a marcação própria.
_BARE_MUNICIPALITY = re.compile(
    r"Munic[ií]pios?\s+(?:de|do|da|dos|das|d')(?:\s+([^,;()]{1,60}?))?\s*,?\s*$", re.I
)
_NO_MUNICIPALITY = "município ausente na página"
_FORMER = re.compile(r"\(\s*(?:ex-|antig[ao]s?|anteriormente|primitiva)\s*:?\s*([^()]+)\)", re.I)
_LINE_HISTORY = re.compile(r"^\W*HIST[OÓ]RICO\s+D[AO]\s+(?:LINHA|RAMAL)\s*:?\s*", re.I)
_STATION_HISTORY = re.compile(
    r"^\W*(?:HIST[OÓ]RICO\s+DA\s+ESTA[CÇ][AÃ]O|[AO]\s+(?:ESTA[CÇ][AÃ]O|PARADA|POSTO))\s*:\s*",
    re.I,
)
_SOURCES = re.compile(r"\(?\s*Fontes?\s*:\s*(.+?)\)?\s*$", re.I | re.S)
# Citação que abre a linha e termina em ' (autor, data)'. Aceita aspas internas, mas não
# atravessa o início de outra citação.
_QUOTE = re.compile(
    r'^[ \t]*["“]\s*((?:(?!\n\s*["“]).){20,}?)\s*["”]\s*\(\s*([A-ZÀ-Ý][^()]{2,200}?)\s*\)',
    re.M | re.S,
)
_NEIGHBORS_TITLE = re.compile(r"^(?:Siga a linha|Esta[cç][oõ]es da linha)\s*:?", re.I)
_LABELS = {
    "altitude": re.compile(r"^A[il]ti\w{1,3}de\s*[:-]\s*(.*)$", re.I | re.S),
    "inauguracao": re.compile(r"^Inaugura[cç][aã]o\s*:\s*(.*)$", re.I | re.S),
    "fechamento": re.compile(r"^(?:Fechamento|Desativa[cç][aã]o)\s*:\s*(.*)$", re.I | re.S),
    "demolicao": re.compile(r"^Demoli[cç][aã]o\s*:\s*(.*)$", re.I | re.S),
    "uso": re.compile(r"^Uso(?:\s+atual)?\s*:\s*(.*)$", re.I | re.S),
    "construcao": re.compile(
        r"^Data\s+d[ea]\s+(?:constru[cç][aã]o|abertura\s+do\s+pr[eé]dio)[^:]{0,40}:\s*(.*)$",
        re.I | re.S,
    ),
    "coordenadas": re.compile(r"^Coordenadas[^:]{0,20}:\s*(.*)$", re.I | re.S),
}


def _leaf_cells(root: Tag) -> list[Tag]:
    return [td for td in root.find_all("td") if td.find("td") is None]


def _cell_text(cell: Tag) -> str:
    return squash(block_text(cell))


def classify_page(soup: BeautifulSoup) -> str:
    """'estacao', 'indice' ou 'outra'."""
    if any(CODE.match(_cell_text(c)) for c in _leaf_cells(soup)):
        return "estacao"
    if soup.find("span", class_="municipio") and soup.find("span", class_="estacao"):
        return "estacao"
    if soup.find("td", class_="listaestacoes"):
        return "indice"
    return "outra"


def parse_index(soup: BeautifulSoup, page_url: str) -> list[IndexEntry]:
    """Lê os índices, incluindo estações citadas sem página própria."""
    entries: dict[tuple, IndexEntry] = {}
    for cell in soup.find_all("td", class_="listaestacoes"):
        if cell.find("td"):
            continue
        name = _cell_text(cell)
        anchor = cell.find("a", href=True)
        row = cell.find_parent("tr")
        company = row.find("td", class_="listacias") if row else None
        line = row.find("td", class_="listaramais") if row else None
        described = any(c is not None and _cell_text(c) for c in (company, line))
        if not name or (anchor is None and name.isupper() and not described):
            continue  # células vazias e cabeçalhos em maiúsculas, como "RAMAIS"
        url = urls.normalize(anchor["href"], page_url) if anchor else None
        entry = IndexEntry(
            name=name,
            company=_cell_text(company) if company else "",
            line=_cell_text(line) if line else "",
            url=url or "",
        )
        entries[(entry.name, entry.company, entry.line, entry.url)] = entry
    return list(entries.values())


# ------------------------------------------------------------------ ficha factual
def _parse_identity(soup: BeautifulSoup, station: Station) -> Tag | None:
    """Nome, município e UF. Devolve a célula onde estavam."""
    cell = next(
        (
            c
            for c in _leaf_cells(soup)
            if _MUNICIPALITY.search(_cell_text(c)) and len(_cell_text(c)) < 400
        ),
        None,
    )
    if cell is None:
        return _parse_bare_identity(soup, station)
    # A lista de municípios pode ocupar várias linhas: a célula é lida como um texto só.
    text = _cell_text(cell)
    match = _MUNICIPALITY.search(text)
    station.uf = match[2].upper()
    periods = [parse_named_period(p) for p in re.split(r"\s*;\s*", match[1]) if p.strip()]
    periods = [p for p in periods if re.search(r"\w", p.nome)]
    # A página pode trazer só "Município de , RO": sem nome, o município fica vazio.
    if periods:
        # "Municípios de A (1883-1934); B (1934-)": vale o período em aberto ou, sem ele, o último.
        current = next((p for p in periods if p.em_aberto), periods[-1])
        station.municipio = HistoricalValue(
            original=text[match.start() :].strip(), normalizado=current.nome
        )
        _drop_unnamed(station)
        station.municipios_anteriores = [p for p in periods if p is not current]
    for former in _FORMER.findall(match[3]):
        station.municipios_anteriores.append(parse_named_period(former.strip()))

    _parse_title(squash(text[: match.start()]), station)
    return cell


def _parse_bare_identity(soup: BeautifulSoup, station: Station) -> Tag | None:
    """Identificação sem UF. O nome da estação continua válido; a UF virá do código."""
    for span in soup.find_all("span", class_="municipio"):
        cell = span.find_parent("td")
        text = _cell_text(cell) if cell else ""
        match = _BARE_MUNICIPALITY.search(text)
        if match is None or len(text) >= 400:
            continue
        if match[1]:
            station.municipio = HistoricalValue(
                original=text[match.start() :].strip(), normalizado=match[1]
            )
            _drop_unnamed(station)
        _parse_title(squash(text[: match.start()]), station)
        return cell
    return None


def _drop_unnamed(station: Station) -> None:
    """ "Município de ?", "de -" ou "de xx": o campo fica vazio, e o texto vai para o alerta."""
    value = station.municipio
    if value and is_unnamed(value.normalizado):
        station.municipio = None
        station.alertas.append(f"município sem nome na página: '{value.original}'")


def _identity_from_companies(station: Station) -> None:
    """Identificação sem UF e com períodos ("Município de X (1960-)"), lida como companhias."""
    lines = [c.original for c in station.companhias]
    places = [line for line in lines if is_municipality(line)]
    if not places:
        return
    station.companhias = []
    if station.municipio is None:
        periods = [parse_named_period(re.sub(r"^\S+\s+\S+\s+", "", p)) for p in places]
        current = next((p for p in periods if p.em_aberto), periods[-1])
        station.municipio = HistoricalValue(original="; ".join(places), normalizado=current.nome)
        station.municipios_anteriores = [p for p in periods if p is not current]
        station.alertas = [a for a in station.alertas if a != _NO_MUNICIPALITY]
    titles = [line for line in lines if line not in places]
    if station.nome is None and titles:
        _parse_title(titles[0], station)


def _parse_title(title: str, station: Station) -> None:
    if title:
        former = _FORMER.findall(title)
        for group in former:
            names = [n.strip() for n in re.split(r"\s*(?:,|;|/|\s+e\s+)\s*", group) if n.strip()]
            station.nomes_anteriores.extend(names)
            if re.search(r"\s+e\s+", group):
                station.alertas.append(
                    f"nomes anteriores separados pela conjunção 'e' em '{group.strip()}': conferir"
                )
        name = squash(re.sub(r"\([^()]*\)", " ", title))
        station.nome = HistoricalValue(original=title, normalizado=name or None)


def _parse_line_cell(text: str, station: Station) -> None:
    match = re.match(r"^(.*?)\s*[-–]?\s*\bkm\b\.?\s*(.*)$", text, re.I | re.S)
    name, km = (match[1], match[2]) if match else (text, "")
    name = name.strip(" -–")
    if name:
        value = HistoricalValue(original=name, normalizado=name)
        if re.match(r"(?:sub-?)?ramal\b", name, re.I):
            station.ramal = value
        else:
            station.linha = value
    if km:
        station.quilometragem = parse_measure(km)


def _parse_facts(soup: BeautifulSoup, station: Station) -> None:
    identity = _parse_identity(soup, station)
    cells = _leaf_cells(soup)
    code_cell = next((c for c in cells if CODE.match(_cell_text(c))), None)
    if code_cell is not None:
        _set_code(_cell_text(code_cell), station)
        prefix = station.codigo[:2]
        if station.uf is None:
            station.uf = prefix
            station.alertas.append("UF obtida do código, pois o município não informa")
        elif station.uf != prefix:
            station.alertas.append(f"código {station.codigo} diverge da UF {station.uf}")
        row = code_cell.find_parent("tr")  # HTML malformado pode deixar a célula sem linha
        row_cells = _leaf_cells(row) if row else []
        first = next((c for c in row_cells if c is not code_cell and _cell_text(c)), None)
        if first is not None:
            _parse_line_cell(_cell_text(first), station)

    if station.municipio is None:
        station.alertas.append(_NO_MUNICIPALITY)
    # Ficha = células entre a identificação e o primeiro texto histórico.
    start = next((i for i, c in enumerate(cells) if c is identity), None)
    if start is None:
        start = next((i for i, c in enumerate(cells) if c is code_cell), 0)
    if start:
        # "Linha Sul - km 64 (1960)" também tem ano entre parênteses, mas não é companhia.
        near = [
            c
            for c in reversed(cells[max(0, start - 3) : start])
            if _cell_text(c) and not re.search(r"\bkm\b", _cell_text(c), re.I)
        ]
        previous = next(
            (c for c in near if re.search(r"\(\s*\d{4}|\d{4}\s*\)", _cell_text(c))), None
        )
        if previous is None and near and _is_company_cell(near[0]):
            previous = near[0]  # companhia sem período ou com "(n/d)"
        if previous is not None:
            station.companhias = [parse_company(line) for line in block_lines(previous)]
            _identity_from_companies(station)

    consumed = {id(identity), id(code_cell)}
    if code_cell is not None:
        consumed |= {id(c) for c in row_cells}
    for cell in cells[start:]:
        text = _cell_text(cell)
        if _LINE_HISTORY.match(text) or _STATION_HISTORY.match(text):
            break
        if not text or id(cell) in consumed:
            continue
        if len(text) > 300:
            break  # texto corrido: a ficha terminou
        _read_fact(text, station)


def _set_code(text: str, station: Station) -> None:
    station.codigo = "-".join(CODE.match(text).groups())
    if re.sub(r"\s", "", text) != station.codigo:
        station.alertas.append(f"código publicado como '{text}'")


def _read_fact(text: str, station: Station) -> None:
    """Um campo da ficha. O que não for reconhecido é guardado como está."""
    label = next(((k, m) for k, rx in _LABELS.items() if (m := rx.match(text))), None)
    if label:
        _assign(label[0], label[1][1].strip(), station)
        if re.match(r"Data\s+de\s+abertura", text, re.I):
            station.alertas.append(
                "construção: a página informa a data de abertura do prédio atual"
            )
    elif re.search(r"\btrilhos\b", text, re.I) and len(text) < 60:
        station.trilhos = parse_tracks(text)
    elif not re.match(r"Atualiza[cç][aã]o|P[aá]gina elaborada", text, re.I):
        # Estação em duas linhas: a segunda completa o campo vazio, e o texto continua guardado
        # por causa da quilometragem.
        if match := re.match(
            r"((?:sub-?)?ramal|linha|tronco)\b.*?(?=\s*[-–]?\s*\bkm\b)", text, re.I
        ):
            field = "ramal" if match[1].lower().endswith("ramal") else "linha"
            if getattr(station, field) is None and (station.linha or station.ramal):
                value = match[0].strip(" -–")
                setattr(station, field, HistoricalValue(original=value, normalizado=value))
        station.campos_nao_reconhecidos.append(text)


def reinterpret(facts: dict) -> dict:
    """Aplica as regras atuais aos textos originais guardados na ficha, sem nova leitura."""
    station = Station.model_validate(facts)
    station.companhias = [parse_company(c.original) for c in station.companhias]
    _identity_from_companies(station)
    _drop_unnamed(station)
    for name in ("inauguracao", "fechamento", "demolicao", "construcao_predio"):
        setattr(station, name, [parse_date(d.original) for d in getattr(station, name)])
    if station.altitude_m:
        station.altitude_m = parse_altitude(station.altitude_m.original)
    texts, station.campos_nao_reconhecidos = station.campos_nao_reconhecidos, []
    for text in texts:
        if station.codigo is None and CODE.match(text):
            _set_code(text, station)
        else:
            _read_fact(text, station)
    return {**station.factual(), "contagens": facts["contagens"]}


def _is_company_cell(cell: Tag) -> bool:
    text = _cell_text(cell)
    row = cell.find_parent("tr")
    marked = "dados" in (cell.get("class") or []) and "estacao" in (
        (row and row.get("class")) or []
    )
    return marked and len(text) < 200 and ":" not in text and not CODE.match(text)


def _assign(key: str, value: str, station: Station) -> None:
    if not value:
        return
    if key == "altitude":
        station.altitude_m = parse_altitude(value)
    elif key == "inauguracao":
        station.inauguracao = parse_dates(value)
    elif key == "fechamento":
        station.fechamento = parse_dates(value)
    elif key == "demolicao":
        station.demolicao = parse_dates(value)
    elif key == "construcao":
        station.construcao_predio = parse_dates(value)
    elif key == "coordenadas":
        station.coordenadas = HistoricalValue(original=value)
    elif key == "uso":
        normalized = squash(re.sub(r"\([^()]*\)\s*$", "", value))
        station.uso_informado = HistoricalValue(
            original=value,
            normalizado=normalized,
            ano_referencia=reference_year(value),
            observacao="situação na data da página; pode não valer hoje",
        )
        state = re.search(
            r"\b(demolid[ao]|abandonad[ao]|em ru[ií]nas|ru[ií]nas|em reforma|restaurad[ao])\b",
            value,
            re.I,
        )
        if state:
            station.conservacao = HistoricalValue(
                original=value,
                normalizado=state[1].lower(),
                ano_referencia=reference_year(value),
                observacao="extraída do campo de uso; a página não tem campo próprio",
            )


# -------------------------------------------------------------- estações vizinhas
def _sidebar_cell(soup: BeautifulSoup) -> Tag | None:
    """Célula lateral com a sequência da linha ('Siga a linha' ou 'Estações da linha')."""
    title = next((c for c in _leaf_cells(soup) if _NEIGHBORS_TITLE.match(_cell_text(c))), None)
    title_row = title.find_parent("tr") if title else None
    row = title_row.find_next_sibling("tr") if title_row else None
    return row.find("td") if row else None


def _sequences(cell: Tag, page_url: str) -> list[tuple[str, list[NeighborStation]]]:
    """Sequências da célula, com o texto que abriu cada uma, incluindo estações sem página.

    A primeira pode ser só um título com link, como "Estações da linha".
    """
    lines: list[list[tuple[str, str | None]]] = [[]]
    for node in cell.descendants:
        if isinstance(node, Tag):
            if node.name == "br":
                lines.append([])
            elif node.name in {"img", "table"}:
                break
        elif not isinstance(node, PreformattedString) and squash(node):
            anchor = node.find_parent("a")
            lines[-1].append((squash(node), anchor.get("href") if anchor else None))

    sequences: list[tuple[str, list[NeighborStation]]] = [("", [])]
    for parts in lines:
        text = squash(" ".join(t for t, _ in parts))
        if not text or re.match(r"[ÍI]ndice", text, re.I):
            continue
        is_marker = not re.search(r"\w", text) or text.startswith("(") or text.endswith(":")
        if re.match(r"ESTIVE", text, re.I):
            break
        if is_marker or re.match(r"Sa[ií]da", text, re.I):
            # "...", novo período ou outra seção
            if sequences[-1][1]:
                sequences.append((text, []))
            else:
                sequences[-1] = (text, [])
            continue
        href = next((h for _, h in parts if h), None)
        url = urls.normalize(href, page_url) if href else None
        if url and urls.classify(url) != urls.PAGE:
            break
        sequences[-1][1].append(NeighborStation(nome=text, url=url))
    return [s for s in sequences if s[1]]


def _find_station(entries: list[NeighborStation], name: str, page_url: str) -> int | None:
    """Posição da estação atual pelo nome: sem link ou, se for a única, com link próprio."""
    named = [i for i, e in enumerate(entries) if name and slugify(e.nome) == name]
    unlinked = [i for i in named if entries[i].url in (None, page_url)]
    if unlinked:
        return unlinked[0]
    return named[0] if len(named) == 1 else None


def _parse_neighbors(soup: BeautifulSoup, page_url: str, station: Station) -> None:
    """Separa o que vem antes e depois da estação atual, na ordem mostrada pela página."""
    cell = _sidebar_cell(soup)
    sequences = _sequences(cell, page_url) if cell else []
    if not sequences:
        return
    name = slugify(station.nome.normalizado or "") if station.nome else ""
    entries, current = sequences[0][1], None
    for position, (opening, found) in enumerate(sequences):
        # Depois de "(1910-70)" não dá para saber se a sequência continua ou é de outro período.
        if position and not re.fullmatch(r"\W+", opening):
            continue
        place = _find_station(found, name, page_url)
        if place is not None:
            entries, current = found, place
            break
    unlinked = [i for i, e in enumerate(entries) if e.url in (None, page_url)]
    if current is None and len(unlinked) == 1:
        current = unlinked[0]
    if current is None:
        station.alertas.append("vizinhas não separadas: estação atual não identificada na lista")
        return
    station.estacoes_anteriores = entries[:current]
    station.proximas_estacoes = entries[current + 1 :]


# ----------------------------------------------------------------- textos e mídias
def _find_history_cell(soup: BeautifulSoup, pattern: re.Pattern) -> Tag | None:
    matches = [td for td in soup.find_all("td") if pattern.match(squash(td.get_text(" "))[:80])]
    return matches[-1] if matches else None


def _parse_histories(soup: BeautifulSoup, station: Station) -> Tag | None:
    if cell := _find_history_cell(soup, _LINE_HISTORY):
        station.historia_linha = _LINE_HISTORY.sub("", block_text(cell), count=1).strip() or None
    cell = _find_history_cell(soup, _STATION_HISTORY)
    if cell is None:
        return None
    text = _STATION_HISTORY.sub("", block_text(cell, skip=("table",)), count=1)
    if match := _SOURCES.search(text):
        station.referencias = [
            r.strip(" .") for r in re.split(r"\s*;\s*", squash(match[1])) if r.strip(" .")
        ]
        text = text[: match.start()]
    for quote in _QUOTE.finditer(text):
        source = squash(quote[2])
        station.depoimentos.append(
            Testimony(
                tipo="imprensa" if PRESS.search(source) else "depoimento",
                texto=quote[1].strip(),
                atribuicao=source,
            )
        )
    lines = [line for line in text.split("\n") if not CAPTION.match(line)]
    station.historia_estacao = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() or None
    return cell


def _parse_footer(soup: BeautifulSoup, station: Station) -> None:
    text = squash(soup.get_text(" "))
    if match := re.search(r"Atualiza[cç][aã]o\s*:\s*([\d./-]{4,10})", text):
        station.atualizacao_pagina = parse_date(match[1].rstrip("."))
    if match := re.search(r"P[aá]gina elaborada por\s+([^.]{3,80})", text):
        station.autor_pagina = match[1].strip()


def _layout(soup: BeautifulSoup, station: Station) -> list[str]:
    features = {
        "span_estacao": soup.find("span", class_="estacao"),
        "span_municipio": soup.find("span", class_="municipio"),
        "titulo_siga_a_linha": re.search(r"Siga a linha", soup.get_text(" "), re.I),
        "titulo_estacoes_da_linha": re.search(r"Estações da linha", soup.get_text(" "), re.I),
        "rotulos_em_negrito": soup.find("b", string=re.compile(r"Altitude", re.I)),
        "historico_linha": station.historia_linha,
        "historico_estacao": station.historia_estacao,
        "quadros": soup.find(["frame", "iframe"]),
    }
    return [name for name, present in features.items() if present]


def station_id(url: str) -> str:
    """Identificador estável: a mesma URL canônica gera sempre o mesmo valor."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, url))


def parse_station(
    data: bytes,
    url: str,
    content_type: str = "",
    on_error: Callable[[str, Exception], None] | None = None,
) -> Station:
    """Sem `on_error`, qualquer falha interrompe. Com ele, a falha de uma parte da página é
    informada ao chamador, vira alerta na ficha e as outras partes são aproveitadas."""
    text, encoding = decode_html(data, content_type)
    soup = make_soup(text)
    station = Station(
        id_interno=station_id(url),
        url_original=url,
        codificacao=encoding,
        versao_parser=PARSER_VERSION,
    )

    def part(name: str, extract: Callable[[], object]) -> object:
        if on_error is None:
            return extract()
        try:
            return extract()
        except Exception as exc:
            if is_infrastructure(exc):
                raise
            on_error(name, exc)
            station.alertas.append(f"extração incompleta: falha na etapa '{name}'")
            return None

    part("ficha", lambda: _parse_facts(soup, station))
    part("vizinhas", lambda: _parse_neighbors(soup, url, station))
    history_cell = part("textos", lambda: _parse_histories(soup, station))
    part("midias", lambda: parse_media(soup, url, station, history_cell, _sidebar_cell(soup)))
    part("rodape", lambda: _parse_footer(soup, station))
    station.caracteristicas_layout = part("leiaute", lambda: _layout(soup, station)) or []
    return station


FACT_FIELDS = (
    "codigo",
    "nome",
    "nomes_anteriores",
    "uf",
    "municipio",
    "municipios_anteriores",
    "companhias",
    "linha",
    "ramal",
    "quilometragem",
    "altitude_m",
    "inauguracao",
    "fechamento",
    "demolicao",
    "construcao_predio",
    "uso_informado",
    "trilhos",
    "conservacao",
    "coordenadas",
    "estacoes_anteriores",
    "proximas_estacoes",
    "historia_linha",
    "historia_estacao",
    "depoimentos",
    "referencias",
    "midias",
    "atualizacao_pagina",
)


def coverage(station: Station) -> dict[str, bool]:
    return {name: bool(getattr(station, name)) for name in FACT_FIELDS}
