"""Decisões históricas sobre as companhias, com contexto, justificativa e fontes.

Cada decisão vale só para as grafias e o trecho informados. Para acrescentar uma, verifique antes o
contexto histórico nas fontes e escreva um teste em `tests/integration/test_companies.py`.
"""

from dataclasses import dataclass

from memoria_ferroviaria.utils.common import slugify

SITE = "https://www.estacoesferroviarias.com.br/"


@dataclass(frozen=True)
class Decision:
    id: str
    decisao: str
    formas: tuple[str, ...]  # grafia da fonte, com as abreviaturas por extenso
    entidade_id: str
    entidade: str
    linhas: tuple[str, ...]
    justificativa: str
    fontes: tuple[str, ...]
    km: tuple[float, float] | None = None
    ressalva: str = ""
    decidido_por: str = "Ariel"
    data: str = "2026-12-28"

    def applies(self, occurrence: dict) -> bool:
        """O estado não entra na conta: valem a linha e, quando informado, o trecho."""
        if slugify(occurrence["linha"]) not in {slugify(x) for x in self.linhas}:
            return False
        if self.km is None:
            return True
        km = occurrence["quilometragem"]
        return km is not None and self.km[0] <= km <= self.km[1]


@dataclass(frozen=True)
class Association:
    id: str
    formas: tuple[str, ...]
    justificativa: str
    fontes: tuple[str, ...]
    ressalva: str = ""
    decidido_por: str = "Ariel"
    data: str = "2026-12-28"


_CAMARA = "https://www2.camara.leg.br/legin/fed/decret/1920-1929/"
DECREES = (
    # Decreto 7.704, de 02/12/1909, cláusula I
    "https://legis.senado.leg.br/norma/591165/publicacao/15629645",
    "https://legis.senado.leg.br/norma/587991",  # Decreto 7.941, de 07/04/1910
    _CAMARA + "decreto-14598-a-31-dezembro-1920-532185-publicacaooriginal-92120-pe.html",
    _CAMARA + "decreto-15406-22-marco-1922-529419-publicacaooriginal-1-pe.html",
)

DECISIONS = (
    Decision(
        id="DH-001",
        decisao="manter como companhia distinta da E. F. do Norte paulista",
        formas=("Estrada de Ferro Norte",),
        entidade_id="estrada-ferro-norte-rio-de-janeiro",
        entidade="Estrada de Ferro Norte (Rio de Janeiro)",
        linhas=("Linha do Norte",),
        justificativa="opera a Linha do Norte de 1886 a 1888 e é seguida pela R. J. Northern "
        "Railway; a E. F. do Norte paulista está no Ramal de São Paulo e no da Penha e é seguida "
        "pela E. F. Central do Brasil",
        fontes=(SITE + "efl_rj_petropolis/duque.htm", SITE + "trens_sp_2/efnorte.htm"),
    ),
    Decision(
        id="DH-002",
        decisao="variação de nome da Estrada de Ferro Minas e Rio, entre Cruzeiro e Três Corações",
        formas=("Estrada de Ferro Minas-Rio",),
        entidade_id="estrada-ferro-minas-rio",
        entidade="Estrada de Ferro Minas e Rio",
        linhas=("Linha Cruzeiro-Juréia",),
        km=(0.0, 169.888),  # quilometragem da ficha de Três Corações
        justificativa="mesma linha, entre Cruzeiro e Três Corações (km 169,888), com "
        "início em 1884 nas duas grafias. A cláusula I do Decreto 7.704, de 02/12/1909, põe a "
        "Estrada de Ferro Minas e Rio na rede sul-mineira, com ponto inicial em Cruzeiro",
        fontes=(SITE + "p/pereque.htm", SITE + "rmv_cruz_jureia/celfulgencio.htm", *DECREES),
        ressalva="Perequê informa 1884-c. 1920 e Coronel Fulgêncio, 1884-1910. As duas datas "
        "ficam como estão nas fichas: houve reorganizações distintas em 1910 (Decreto 7.941) e em "
        "1920-1922 (Decretos 14.598-A e 15.406). O texto da própria página de Perequê "
        "também cita a formação da Rede Sul-Mineira em 1910",
    ),
)

# Denominações ligadas pela história, mas de entidades e períodos distintos. Os identificadores
# continuam separados.
ASSOCIATIONS = (
    Association(
        id="DH-003",
        formas=("Estrada de Ferro Sul de Minas", "Rede Sul-Mineira"),
        justificativa="sucedem a Minas e Rio na mesma linha: Rede Sul-Mineira nas fichas mineiras, "
        "E. F. Sul de Minas em Perequê e Rufino de Almeida. O decreto de 1909 (7.704, cláusula I) "
        "inclui a Minas e Rio na rede sul-mineira; o de 1910 reconhece a antiga "
        "Viação Férrea Sapucaí sob a denominação de Rede Sul Mineira; o de 1920 rescinde o "
        "contrato dela com a União; o de 1922 autoriza o arrendamento da rede a Minas Gerais; o "
        "decreto-lei de 1938 cita a E. F. Sul de Minas como formadora da Rede Mineira de Viação. "
        "Paulo Paranhos ('Ruim, mas vai', Revista da ASBRAP nº 21, p. 933, p. 11 do PDF, seção "
        "'Rede Mineira de Viação') registra que, nos primeiros anos da RMV, a Rede Sul Mineira "
        "passou a ser denominada Estrada de Ferro Sul de Minas - RMV Sul",
        ressalva="o artigo situa a mudança de nome depois da formação da RMV, em 1931; Perequê e "
        "Rufino de Almeida usam E. F. Sul de Minas antes disso, até 1931. As datas das fichas "
        "ficam como estão. O decreto-lei de 1938 foi lido em parte. O artigo e o Decreto 7.704 "
        "foram indicados por Ariel, com verificação externa pelo ChatGPT, e consultados "
        "diretamente em 28/12/2026",
        fontes=(
            SITE + "p/pereque.htm",
            *DECREES,
            "https://www.almg.gov.br/legislacao-mineira/texto/DEL/132/1938",
            "https://www.asbrap.org.br/revista/artigos/rev21_art13.pdf#page=11",
        ),
    ),
)


def decision_rows() -> list[dict]:
    """Registro das decisões e das associações históricas."""
    rows = [
        {
            "id": d.id,
            "situacao": "decidida",
            "nome": "; ".join(d.formas),
            "decisao": d.decisao,
            "entidade_id": d.entidade_id,
            "entidade": d.entidade,
            "linhas": "; ".join(d.linhas),
            "km_inicial": d.km[0] if d.km else None,
            "km_final": d.km[1] if d.km else None,
            "justificativa": d.justificativa,
            "ressalva": d.ressalva,
            "fontes": "; ".join(d.fontes),
            "decidido_por": d.decidido_por,
            "data": d.data,
        }
        for d in DECISIONS
    ]
    for a in ASSOCIATIONS:
        rows.append(
            dict.fromkeys(rows[0], "")
            | {
                "id": a.id,
                "situacao": "associação histórica",
                "nome": "; ".join(a.formas),
                "decisao": "associar as denominações, sem unir os identificadores",
                "justificativa": a.justificativa,
                "ressalva": a.ressalva,
                "fontes": "; ".join(a.fontes),
                "decidido_por": a.decidido_por,
                "data": a.data,
            }
        )
    return rows
