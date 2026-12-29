"""Interpretação de datas, números e valores curtos, sem inventar precisão."""

import calendar
import re
from datetime import date

from memoria_ferroviaria.models.station import (
    Company,
    DatePrecision,
    HistoricalDate,
    HistoricalValue,
    NamedPeriod,
)

_UNKNOWN = re.compile(r"^(n/?d\.?|n\.\s?d\.|\?+|-+|desconhecid[ao]|não disponível|)$", re.I)
_FULL = re.compile(r"^(\d{1,2})\s*[./-]\s*(\d{1,2})\s*[./-]\s*(\d{4})$")
_MONTH = re.compile(r"^(\d{1,2})\s*[./-]\s*(\d{4})$")
_YEAR = re.compile(r"^(\d{4})$")
_YEARS = re.compile(r"^(\d{4})\s*([-/–]|a|ou|e)\s*(\d{1,4})$", re.I)
_DECADE = re.compile(r"^(?:anos|d[eé]cada\s+de)\s+(\d{4}|\d{2})(?:\s*[/-]\s*(\d{2,4}))?$", re.I)
_BETWEEN = re.compile(r"^entre\s+(\d{4})\s+e\s+(\d{4})$", re.I)
_PROBABLY = re.compile(r"^(?:prov(?:avelm(?:ente)?)?\.?|possivelmente)\s+", re.I)
_CIRCA = re.compile(r"^(?:c\.|ca\.|cerca de|circa|aprox\.?(?:imadamente)?|por volta de)\s*", re.I)


def _expand(reference: int, tail: str) -> int:
    """'1977-9' -> 1979; '1871-72' -> 1872."""
    return int(str(reference)[: 4 - len(tail)] + tail)


def parse_date(text: str) -> HistoricalDate:
    """Interpreta uma única data. O que não for reconhecido permanece só como texto."""
    original = text.strip()
    result = HistoricalDate(original=original)
    core = original
    if match := re.search(r"\(([^()]*)\)\s*$", core):
        result.qualificador = match.group(1).strip() or None
        core = core[: match.start()].strip()
    if "?" in core:
        result.incerta = True
        core = core.replace("?", "").strip()
        if not core:
            return result
    if probably := _PROBABLY.match(core):
        result.incerta = True
        core = core[probably.end() :].strip()
    if circa := _CIRCA.match(core):
        result.aproximada = True
        core = core[circa.end() :].strip()
    core = _BETWEEN.sub(r"\1-\2", core.rstrip(".;, "))
    if _UNKNOWN.match(core):
        return result

    if m := _FULL.match(core):
        day, month, year = map(int, m.groups())
        try:
            iso = date(year, month, day).isoformat()
        except ValueError:
            result.observacao = "data impossível no calendário"
            return result
        result.normalizado = result.inicio = result.fim = iso
        result.precisao = DatePrecision.DAY
        if day == month == 1:
            result.observacao = "1º de janeiro: pode ser convenção para ano sem dia conhecido"
    elif (m := _MONTH.match(core)) and 1 <= int(m[1]) <= 12:
        month, year = int(m[1]), int(m[2])
        result.normalizado = f"{year}-{month:02d}"
        result.inicio = f"{year}-{month:02d}-01"
        result.fim = f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
        result.precisao = DatePrecision.MONTH
    elif m := _YEAR.match(core):
        result.normalizado = m[1]
        result.inicio, result.fim = f"{m[1]}-01-01", f"{m[1]}-12-31"
        result.precisao = DatePrecision.YEAR
    elif (m := _YEARS.match(core)) and (end := _expand(int(m[1]), m[3])) >= int(m[1]):
        result.inicio, result.fim = f"{m[1]}-01-01", f"{end}-12-31"
        result.precisao = DatePrecision.RANGE
        if m[2] in "/" or m[2].lower() in {"ou", "e"}:
            result.observacao = "a página não esclarece se é período ou datas alternativas"
    elif m := _DECADE.match(core):
        assumed = len(m[1]) == 2
        start = int(m[1]) if not assumed else 1900 + int(m[1])
        end = _expand(start, m[2]) if m[2] else start
        if start % 10 == 0 and end % 10 == 0 and end >= start:
            result.inicio, result.fim = f"{start}-01-01", f"{end + 9}-12-31"
            result.precisao = DatePrecision.DECADE
            result.aproximada = True
            if assumed:
                result.observacao = "século XX presumido"
    vague = result.aproximada and result.precisao is not DatePrecision.DECADE
    if (vague or result.incerta) and result.inicio:
        # "c.1902" e "1891?" não limitam o período: não há início nem fim documentados.
        result.inicio = result.fim = None
        result.observacao = "limites do período não informados pela página"
    return result


def parse_dates(text: str) -> list[HistoricalDate]:
    """Um campo pode trazer várias datas: 'c.1902 (antiga); 10/5/2014 (nova)'."""
    text = text.strip()
    if not text:
        return []
    return [parse_date(part) for part in re.split(r"\s*;\s*", text) if part.strip()]


def parse_number(text: str) -> tuple[float | None, str | None]:
    """Número em formato brasileiro. Devolve (valor, observação)."""
    m = re.search(r"-?\d[\d.]*(?:,\d+)?", text)
    if not m:
        return None, None
    raw = m.group().rstrip(".")
    if "," in raw:
        return float(raw.replace(".", "").replace(",", ".")), None
    if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", raw):
        return None, "ponto ambíguo: separador de milhar ou decimal"
    if raw.count(".") > 1:
        return None, "número em formato não reconhecido"
    return float(raw), None


def reference_year(text: str) -> int | None:
    m = re.search(r"\((?:[^()]*\D)?(\d{4})\)\s*$", text.strip())
    return int(m[1]) if m else None


def parse_measure(text: str) -> HistoricalValue:
    """Quilometragem ou altitude, com o ano de referência entre parênteses."""
    without_year = re.sub(r"\([^()]*\)\s*$", "", text.strip())
    number, note = parse_number(without_year)
    return HistoricalValue(
        original=text.strip(),
        normalizado=number,
        ano_referencia=reference_year(text),
        observacao=note,
    )


def parse_altitude(text: str) -> HistoricalValue:
    """O site usa vírgula nos decimais: "1.043 m" é milhar. "881.742 m" só pode ser decimal."""
    value = parse_measure(text)
    dotted = re.fullmatch(r"(\d{1,3})\.(\d{3})\s*(?:m\.?)?", re.sub(r"\(.*", "", text).strip())
    if value.normalizado is None and dotted:
        if dotted[1] == "1":
            value.normalizado = float(dotted[1] + dotted[2])
            value.observacao = "ponto lido como separador de milhar"
        elif int(dotted[1]) > 9:
            value.normalizado = float(f"{dotted[1]}.{dotted[2]}")
            value.observacao = "ponto lido como decimal: em milhar, a altitude seria impossível"
    return value


def parse_company(line: str) -> Company:
    return Company(**parse_named_period(line).model_dump())


# Cada lado pode ser "1951", "c.1951", "1966/7", "1951?", "n/d", "?" ou vazio.
_SIDE = r"(?:(?:c\.?\s*)?(?P<{0}>\d{{4}})(?:/\d{{1,4}})?\s*\??|n\s*/?\s*d\.?|\?)?"
_PERIOD = re.compile(
    rf"\(\s*{_SIDE.format('inicio')}\s*(?P<traco>[-–])?"
    rf"(?P<lado_fim>\s*{_SIDE.format('fim')}\s*)\)\s*$",
    re.IGNORECASE,
)


_LOOSE_PERIOD = re.compile(r"\(\s*(?:[^()]*\d{2}[^()]*|n\s*/?\s*d\.?|[-–?\s]*)\)\s*$", re.I)


def is_unnamed(name: str | None) -> bool:
    """Marcador no lugar do nome: "?", "-", "n/d", "xx"."""
    return not re.search(r"[^\W\d_]{2}", name or "") or bool(re.fullmatch(r"x+", name, re.I))


def is_municipality(line: str) -> bool:
    return bool(re.match(r"Munic[ií]pios?\s+(?:de|do|da|dos|das)\s", line, re.I))


def parse_named_period(line: str) -> NamedPeriod:
    """'E. F. Exemplo (1946-1975)' -> nome, início e fim."""
    m = _PERIOD.search(line)
    if not m or not (m["inicio"] or m["fim"]):
        # "(n/d)", "(anos 1960-1975)": o nome é separado e os anos ficam vazios, sem suposição.
        loose = _LOOSE_PERIOD.search(line)
        name = line[: loose.start()].strip() if loose else ""
        return NamedPeriod(original=line, nome=name or line.strip())
    return NamedPeriod(
        original=line,
        nome=line[: m.start()].strip(),
        ano_inicio=int(m["inicio"]) if m["inicio"] else None,
        ano_fim=int(m["fim"]) if m["fim"] else None,
        em_aberto=bool(m["traco"] and not m["lado_fim"].strip()),
    )


def parse_tracks(text: str) -> HistoricalValue:
    lowered = text.lower()
    if "?" in lowered:
        value = "incerto"
    elif re.fullmatch(r"com\s+trilhos", lowered.strip()):
        value = "com_trilhos"
    elif re.fullmatch(r"sem\s+trilhos", lowered.strip()):
        value = "sem_trilhos"
    else:
        value = None
    return HistoricalValue(original=text.strip(), normalizado=value)
