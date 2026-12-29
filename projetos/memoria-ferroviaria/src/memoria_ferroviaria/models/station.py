"""Modelos de dados. Todo campo histórico guarda o texto original e o valor normalizado."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

# Textos de autoria de Ralph Giesbrecht ou de terceiros; ver docs/SOURCE_AND_RIGHTS.md.
AUTHORED_FIELDS = ("historia_linha", "historia_estacao", "depoimentos", "referencias", "midias")


class DatePrecision(StrEnum):
    DAY = "dia"
    MONTH = "mes"
    YEAR = "ano"
    RANGE = "intervalo"
    DECADE = "decada"
    UNKNOWN = "desconhecida"


class HistoricalDate(BaseModel):
    """Data como publicada. `inicio` e `fim` limitam o período possível; não são datas exatas."""

    original: str
    normalizado: str | None = Field(
        None, description="ISO parcial (AAAA, AAAA-MM ou AAAA-MM-DD) quando a data é única"
    )
    inicio: str | None = None
    fim: str | None = None
    precisao: DatePrecision = DatePrecision.UNKNOWN
    aproximada: bool = False
    incerta: bool = False
    qualificador: str | None = None
    observacao: str | None = None


class HistoricalValue(BaseModel):
    original: str
    normalizado: Any = None
    ano_referencia: int | None = None
    observacao: str | None = None


class NamedPeriod(BaseModel):
    """Nome com período, usado em companhias e na sequência de municípios."""

    original: str
    nome: str
    ano_inicio: int | None = None
    ano_fim: int | None = None
    em_aberto: bool = Field(False, description="Página traz período sem fim, como '(1992-)'")


class Company(NamedPeriod):
    """Companhia ferroviária responsável pela estação em um período."""


class NeighborStation(BaseModel):
    nome: str
    url: str | None = None


class MediaKind(StrEnum):
    PHOTO = "fotografia"
    MAP = "mapa"
    NEWSPAPER = "recorte_jornal"
    DOCUMENT = "documento"
    UNKNOWN = "desconhecida"


class Media(BaseModel):
    tipo: MediaKind
    url: str = Field(description="Maior versão publicada: a ampliada, se existir")
    url_miniatura: str | None = None
    url_vinculada: str | None = Field(
        None, description="Destino do clique quando ele leva a outra imagem (erro do site)"
    )
    capa: bool = False
    exibida: bool = Field(True, description="Falso para links sem miniatura visível")
    legenda: str | None = None
    legenda_compartilhada: bool = Field(False, description="Uma legenda para várias imagens")
    texto_alternativo: str | None = None
    creditos: list[str] = Field(default_factory=list)
    sha256: str | None = None
    caminho: str | None = Field(None, description="Referência relativa à raiz do armazenamento")
    largura: int | None = None
    altura: int | None = None
    sha256_miniatura: str | None = None
    caminho_miniatura: str | None = None


class Testimony(BaseModel):
    tipo: str = Field(description="'depoimento' ou 'imprensa'")
    texto: str
    atribuicao: str


class Station(BaseModel):
    """Uma página de estação. A chave é derivada da URL; nome e código são atributos."""

    id_interno: str
    codigo: str | None = None
    nome: HistoricalValue | None = None
    nomes_anteriores: list[str] = Field(default_factory=list)
    uf: str | None = None
    municipio: HistoricalValue | None = None
    municipios_anteriores: list[NamedPeriod] = Field(default_factory=list)
    companhias: list[Company] = Field(default_factory=list)
    linha: HistoricalValue | None = None
    ramal: HistoricalValue | None = None
    quilometragem: HistoricalValue | None = None
    altitude_m: HistoricalValue | None = None
    inauguracao: list[HistoricalDate] = Field(default_factory=list)
    fechamento: list[HistoricalDate] = Field(default_factory=list)
    demolicao: list[HistoricalDate] = Field(default_factory=list)
    construcao_predio: list[HistoricalDate] = Field(default_factory=list)
    uso_informado: HistoricalValue | None = None
    trilhos: HistoricalValue | None = None
    conservacao: HistoricalValue | None = None
    coordenadas: HistoricalValue | None = None
    estacoes_anteriores: list[NeighborStation] = Field(default_factory=list)
    proximas_estacoes: list[NeighborStation] = Field(default_factory=list)
    historia_linha: str | None = None
    historia_estacao: str | None = None
    depoimentos: list[Testimony] = Field(default_factory=list)
    referencias: list[str] = Field(default_factory=list)
    midias: list[Media] = Field(default_factory=list)
    autor_pagina: str | None = None
    atualizacao_pagina: HistoricalDate | None = None
    url_original: str
    coletado_em: str | None = None
    sha256_origem: str | None = None
    codificacao: str | None = None
    versao_parser: str
    alertas: list[str] = Field(default_factory=list)
    campos_nao_reconhecidos: list[str] = Field(default_factory=list)
    caracteristicas_layout: list[str] = Field(default_factory=list)

    def factual(self) -> dict:
        """Somente dados factuais, sem textos autorais nem legendas."""
        data = self.model_dump(mode="json", exclude=set(AUTHORED_FIELDS))
        data["contagens"] = {
            "midias": len(self.midias),
            "referencias": len(self.referencias),
            "depoimentos": len(self.depoimentos),
            "caracteres_historia_linha": len(self.historia_linha or ""),
            "caracteres_historia_estacao": len(self.historia_estacao or ""),
        }
        return data


class IndexEntry(BaseModel):
    """Linha de um índice. Existe mesmo quando a estação não tem página própria."""

    name: str
    company: str = ""
    line: str = ""
    url: str = ""
