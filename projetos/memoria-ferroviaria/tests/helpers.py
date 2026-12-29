"""Apoio aos testes: HD simulado e páginas sintéticas. Nenhum texto vem do site real."""

from dataclasses import dataclass, field
from pathlib import Path

import httpx

from memoria_ferroviaria.storage.volumes import VolumeInfo

BASE = "https://www.estacoesferroviarias.com.br/"
LABEL = "Seagate Portable Drive"
GB = 1024**3
JPG = b"\xff\xd8\xff\xe0" + b"imagem sintetica" * 20


def volume(serial: str = "A1B2C3D4", mount: str = "E:\\", label: str = LABEL, fs: str = "NTFS"):
    return VolumeInfo(mount, label, serial, f"\\\\?\\Volume{{{serial}}}\\", fs, "fixo")


@dataclass
class FakeProbe:
    """Simula o Windows: volume presente, removido, trocado, cheio ou em outra letra."""

    current: VolumeInfo | None = field(default_factory=volume)
    others: list[VolumeInfo] = field(default_factory=list)
    free: int = 500 * GB
    system: bool = False

    def info_for(self, path: Path) -> VolumeInfo | None:
        return self.current

    def list_volumes(self) -> list[VolumeInfo]:
        return ([self.current] if self.current else []) + self.others

    def free_bytes(self, path: Path) -> int:
        return self.free

    def total_bytes(self, path: Path) -> int:
        return 4000 * GB

    def is_system(self, path: Path) -> bool:
        return self.system


def station_html(
    *,
    name: str = "VILA FICT&Iacute;CIA <br> (antiga PARADA VELHA)",
    municipality: str = "Munic&iacute;pio de Cidade Exemplo, SP",
    code: str = "SP-9001",
    line: str = "<b>Linha-tronco -</b> km 117,450 (1935)",
    altitude: str = "<b>Altitude:</b> 771 m",
    opening: str = "<b>Inaugura&ccedil;&atilde;o:</b> 16.02.1867",
    use: str = "<b>Uso atual:</b> fechada (2007)",
    tracks: str = "com trilhos",
    building: str = "c.1902 (antiga); 10/5/2014 (nova)",
    sidebar_title: str = "Siga a linha:",
    extra_row: str = "",
) -> str:
    return f"""<html><head><title>Teste</title>
<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1"></head><body>
<table><tr><td><table>
<tr class="menu"><td>{sidebar_title}</td></tr>
<tr class="atualizacao"><td><a href="indice.htm">Indice de esta&ccedil;&otilde;es</a><br>...<br>
<a href="../a/antes.htm">Antes</a><br> Vila Fict&iacute;cia<br> <a href="../d/depois.htm">Depois</a>
<br>...<br><a href="../ramais/mapa.jpg"><img src="../ramais/mapa-peq.jpg"></a><br>
<font>ESTIVE NO LOCAL: SIM</font></td></tr>
<tr><td><a href="amapa/indice.htm">AP</a> <a href="http://exemplo.org/x.htm">Externo</a>
<a href="mailto:a@b.c">e-mail</a> <a href="javascript:void(0)">js</a> <a href="#topo">topo</a>
</td></tr></table></td><td valign="top"><table>
<tr class="estacao"><td colspan="3" class="dados">Cia. de Ferro Exemplo (1867-1946)<br>
Rede Modelo (1946-)</td></tr>
<tr class="estacao"><td colspan="3"><span class="estacao"><a href="fotos/capa.jpg">
<img src="fotos/peq/capa-peq.jpg"></a>{name}</span><br>
<span class="municipio">{municipality}</span></td></tr>
<tr><td class="dados">{line}</td><td>&nbsp;</td><td class="dados">{code}</td></tr>
<tr><td class="dados">{altitude}</td><td>&nbsp;</td><td class="dados">{opening}</td></tr>
<tr><td class="dados">{use}</td><td>&nbsp;</td><td class="dados">{tracks}</td></tr>
<tr><td colspan="3"><b>Data de constru&ccedil;&atilde;o do pr&eacute;dio atual:</b> {building}
</td></tr>{extra_row}
<tr><td colspan="3" class="atualizacao"><i><b>HISTORICO DA LINHA:</b> Linha inventada para
teste.</i></td></tr>
<tr><td class="dados" colspan="3"><b>A ESTA&Ccedil;&Atilde;O:</b> Texto sint&eacute;tico sobre a
esta&ccedil;&atilde;o.<br><br>
&quot;<i>Lembro do "Bar do Fim" e do trem das seis que nunca existiu.</i>&quot;
(<i>Pessoa Inventada, 11/11/2002</i>).<br><br>
<table><tr><td><a href="fotos/jornal_g.jpg"><img src="fotos/jornal.jpg"></a></td>
<td><b>1894</b><br><b>AO LADO:</b> Not&iacute;cia inventada (O Estado de S. Paulo, 21/8/1894).
</td></tr></table>
<img src="fotos/patio.jpg"><br><i><b>ACIMA:</b> P&aacute;tio em 1966 (Foto Prof. Fulano A. de
Tal). </i><br><br>(<b>Fontes:</b> Fulano, pesquisa local; Guia Fict&iacute;cio, 1960)</td></tr>
<tr><td><table><tr><td><a href="fotos/g1.jpg"><img src="fotos/peq/g1-peq.jpg"></a><br>
Vista em 1989. Foto cedida por Beltrana Silva</td></tr></table></td></tr>
<tr><td>Atualiza&ccedil;&atilde;o: 26.07.2021</td></tr>
<tr><td>P&aacute;gina elaborada por Autor Exemplo.</td></tr>
</table></td></tr></table></body></html>"""


INDEX_HTML = """<html><body><table>
<tr><td class="listaestacoes"><b>RAMAIS</b></td></tr>
<tr><td class="listaestacoes"><a href="vila.htm">Vila Fict&iacute;cia</a></td>
<td class="listacias">Exemplo</td><td class="listaramais">tronco</td></tr>
<tr><td class="listaestacoes">Sem P&aacute;gina</td><td class="listacias">Modelo</td>
<td class="listaramais">ramal</td></tr></table></body></html>"""


class FakeSite:
    """Site em memória. Conta acessos para provar que nada é baixado duas vezes."""

    def __init__(self, routes: dict[str, object] | None = None) -> None:
        self.routes = {"robots.txt": httpx.Response(404), **(routes or {})}
        self.hits: list[str] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/")
        self.hits.append(path)
        self.requests.append(request)
        route = self.routes.get(path, httpx.Response(404))
        if callable(route):
            return route(request)
        if isinstance(route, httpx.Response):
            return httpx.Response(route.status_code, headers=route.headers, content=route.content)
        content = route.encode("cp1252") if isinstance(route, str) else route
        content_type = "image/jpeg" if path.endswith(".jpg") else "text/html"
        return httpx.Response(200, headers={"content-type": content_type}, content=content)

    def count(self, path: str) -> int:
        return self.hits.count(path)
