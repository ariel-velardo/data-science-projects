"""Piloto: extrai metadados factuais de poucas páginas, sem preservar o conteúdo delas."""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from memoria_ferroviaria.config.settings import START_URL
from memoria_ferroviaria.crawler.fetcher import Fetcher, MemorySink
from memoria_ferroviaria.models.station import Station
from memoria_ferroviaria.parsers.station import FACT_FIELDS, coverage, parse_station
from memoria_ferroviaria.parsers.text import decode_html, make_soup, squash
from memoria_ferroviaria.storage.manager import Storage
from memoria_ferroviaria.utils.common import now_iso, stamp

# Estações pedidas para o piloto e exemplos de outros estados ou fora de uso.
PILOT_PAGES = (
    "p/perus.htm",
    "c/caieiras.htm",
    "f/francorocha.htm",
    "b/baltfidelis.htm",
    "f/francmorato.htm",
    "b/botujuru.htm",
    "c/campolimpo.htm",
    "v/varzea.htm",
    "j/jundiai.htm",
    "v/valinhos-vel.htm",
    "mmg/guaranesia.htm",
    "efcb_mg_linhacentro/cotegipe.htm",
    "efl_rj_petropolis/praiaformosa.htm",
    "efl_rj_petropolis/ramos.htm",
    "rs_bage_riogrande/bage.htm",
    "rs_bage_riogrande/bretedebage.htm",
)


@dataclass
class PilotItem:
    url: str
    status: int | None
    size: int = 0
    sha256: str = ""
    error: str | None = None
    station: Station | None = None
    mismatches: list[str] = field(default_factory=list)
    checked: int = 0


def _originals(station: Station) -> dict[str, str]:
    """Valores textuais que precisam aparecer, tal como estão, na página exibida."""
    values = {}
    for name in (
        "nome",
        "municipio",
        "linha",
        "ramal",
        "quilometragem",
        "altitude_m",
        "uso_informado",
        "trilhos",
    ):
        if value := getattr(station, name):
            values[name] = value.original
    for name in ("inauguracao", "fechamento", "demolicao", "construcao_predio"):
        for i, item in enumerate(getattr(station, name), 1):
            values[f"{name}[{i}]"] = item.original
    for i, company in enumerate(station.companhias, 1):
        values[f"companhias[{i}]"] = company.original
    if station.codigo:
        values["codigo"] = station.codigo
    return values


def compare_with_page(station: Station, visible_text: str) -> tuple[int, list[str]]:
    """Confere se cada valor extraído existe no texto exibido (ignora espaços)."""
    page = re.sub(r"\s", "", visible_text)
    originals = _originals(station)
    wrong = [f"{k}: '{v}'" for k, v in originals.items() if re.sub(r"\s", "", v) not in page]
    return len(originals), wrong


def run_pilot(
    fetcher: Fetcher,
    pages: tuple[str, ...] = PILOT_PAGES,
    on_item: Callable[[PilotItem], None] = lambda item: None,
) -> list[PilotItem]:
    items = []
    for page in pages:
        sink = MemorySink()
        result = fetcher.fetch(START_URL + page, sink)
        item = PilotItem(result.final_url, result.status, error=result.error)
        if result.ok:
            data = sink.data
            content_type = result.headers.get("content-type", "")
            item.size = len(data)
            item.sha256 = hashlib.sha256(data).hexdigest()
            item.station = parse_station(data, result.final_url, content_type)
            item.station.coletado_em = now_iso()
            item.station.sha256_origem = item.sha256
            soup = make_soup(decode_html(data, content_type)[0])
            item.checked, item.mismatches = compare_with_page(
                item.station, squash(soup.get_text(" "))
            )
        elif not item.error:
            item.error = f"HTTP {result.status}"
        items.append(item)
        on_item(item)
    return items


def pilot_markdown(items: list[PilotItem]) -> str:
    ok = [i for i in items if i.station]
    lines = [
        "# Relatório do piloto",
        "",
        f"Gerado em {now_iso()}. Páginas lidas em memória; textos, legendas e imagens não foram "
        "gravados. Todos os números abaixo são medidos.",
        "",
        f"- Páginas solicitadas: {len(items)}",
        f"- Páginas extraídas: {len(ok)}",
        f"- Valores conferidos com o texto exibido: {sum(i.checked for i in ok)}",
        f"- Divergências: {sum(len(i.mismatches) for i in ok)}",
        "",
        "## Cobertura por campo",
        "",
        "| Campo | Presente | Ausente em |",
        "|---|---|---|",
    ]
    for name in FACT_FIELDS:
        absent = [i.station.codigo or i.url for i in ok if not coverage(i.station)[name]]
        shown = "todas" if len(absent) == len(ok) else ", ".join(absent) or "-"
        lines.append(f"| {name} | {len(ok) - len(absent)}/{len(ok)} | {shown} |")
    lines += ["", "## Páginas", ""]
    all_layouts = [set(i.station.caracteristicas_layout) for i in ok]
    common = set.intersection(*all_layouts) if all_layouts else set()
    for item in items:
        if not item.station:
            lines += [f"### {item.url}", "", f"- Falha: {item.error}", ""]
            continue
        s = item.station
        dates = "; ".join(d.original for d in s.construcao_predio) or "-"
        value = lambda v: v.original if v else "-"  # noqa: E731
        lines += [
            f"### {s.codigo or 'sem código'}: {value(s.nome)}",
            "",
            f"- URL: {item.url}",
            f"- Município: {s.municipio.normalizado if s.municipio else '-'}; anteriores: "
            f"{'; '.join(m.original for m in s.municipios_anteriores) or '-'}",
            f"- Linha: {value(s.linha or s.ramal)}; km {value(s.quilometragem)}; "
            f"altitude {value(s.altitude_m)}",
            f"- Inauguração: {'; '.join(d.original for d in s.inauguracao) or '-'}; "
            f"prédio: {dates}",
            f"- Uso informado: {value(s.uso_informado)}; {value(s.trilhos)}",
            f"- Tamanho: {item.size} bytes; codificação: {s.codificacao}; mídias "
            f"referenciadas: {len(s.midias)}",
            f"- Diferenças de layout: "
            f"{', '.join(sorted(set(s.caracteristicas_layout) ^ common)) or 'nenhuma'}",
        ]
        lines += [f"- Alerta: {a}" for a in s.alertas]
        lines += [f"- Não reconhecido na ficha: {c}" for c in s.campos_nao_reconhecidos]
        lines += [f"- Divergência: {m}" for m in item.mismatches]
        lines.append("")
    return "\n".join(lines)


def save_pilot(storage: Storage, items: list[PilotItem]) -> str:
    base = f"control/reports/piloto-{stamp()}"
    storage.write_text(f"{base}.md", pilot_markdown(items))
    storage.write_json(
        f"{base}.json",
        [
            {
                "url": i.url,
                "status_http": i.status,
                "tamanho": i.size,
                "sha256": i.sha256,
                "erro": i.error,
                "divergencias": i.mismatches,
                "metadados": i.station.factual() if i.station else None,
            }
            for i in items
        ],
    )
    return f"{base}.md"
