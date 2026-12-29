"""Site sintético, com a estrutura do site real e nenhum conteúdo dele, servido só neste computador.

Tudo é inventado: estações, linhas, textos e imagens (bytes pseudoaleatórios com cabeçalho JPEG).
"""

import random
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENCODING = "cp1252"
MODIFIED = "Tue, 01 Dec 2026 12:00:00 GMT"
_LINES = {"a": "Tronco Imaginário", "b": "Ramal do Faz de Conta", "c": "Ramal da Invenção"}
_NAMES = ("Aurora", "Brisa", "Colina", "Estrela", "Figueira", "Horizonte")


@dataclass
class Item:
    body: bytes = b""
    type: str = "text/html"
    status: int = 200
    location: str = ""
    failures: int = 0  # respostas 503 antes da primeira resposta boa


def picture(seed: str, size: int) -> bytes:
    """JPEG de mentira: cabeçalho com dimensões, ruído e marca de fim."""
    noise = random.Random(seed)
    header = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    frame = b"\xff\xc0\x00\x0b\x08\x01\xe0\x02\x80\x01\x01\x11\x00"
    return header + frame + noise.randbytes(size) + b"\xff\xd9"


def _page(title: str, body: str) -> Item:
    text = (
        f"<html><head><title>{title}</title></head><body>\n{body}\n"
        '<img src="/graphics/logo.gif"></body></html>'
    )
    return Item(text.encode(ENCODING))


def _station(name: str, code: str, line: str, previous: str, following: str, slug: str) -> Item:
    state = code[:2]
    return _page(
        name,
        f"""<table><tr><td><table>
<tr class="menu"><td>Siga a linha:</td></tr>
<tr class="atualizacao"><td><a href="{previous}">Anterior</a><br>{name}<br>
<a href="{following}">Seguinte</a><br>
<a href="/ramais/mapa_{slug[0]}.jpg"><img src="/ramais/mapa_{slug[0]}-peq.jpg"></a><br>
ESTIVE NO LOCAL: NÃO</td></tr>
<tr><td><a href="http://exemplo.org/fora.htm">Site externo</a></td></tr></table></td><td><table>
<tr class="estacao"><td class="dados">Estrada de Ferro Imaginária (1890-1950)<br>
Rede de Mentira (1950-1990)</td></tr>
<tr class="estacao"><td><span class="estacao"><a href="fotos/{slug}.jpg">
<img src="fotos/fotospeq/{slug}-peq.jpg"></a>{name.upper()}</span><br>
<span class="municipio">Município de Cidade {name}, {state}</span></td></tr>
<tr><td class="dados"><b>{line} -</b> km 12,500 (1935)</td><td class="dados">{code}</td></tr>
<tr><td class="dados"><b>Altitude:</b> 640 m</td>
<td class="dados"><b>Inauguração:</b> 01.05.1890</td></tr>
<tr><td class="dados"><b>Uso atual:</b> fechada (2001)</td><td class="dados">sem trilhos</td></tr>
<tr><td class="atualizacao"><b>HISTORICO DA LINHA:</b> Linha inventada para a simulação.</td></tr>
<tr><td class="dados"><b>A ESTAÇÃO:</b> Texto sintético sobre {name}, sem relação com o site.
<br><a href="fotos/{slug}_2.jpg"><img src="fotos/{slug}_2.jpg"></a><br>
<i><b>ACIMA:</b> Vista inventada em 1960 (Foto Pessoa Inventada).</i>
<br>(<b>Fontes:</b> Guia Fictício, 1960)</td></tr>
<tr><td>Atualização: 26.07.2021</td></tr></table></td></tr></table>""",
    )


def _index(title: str, rows: list[tuple[str, str, str]]) -> Item:
    lines = "".join(
        f'<tr><td class="listaestacoes"><a href="{link}">{name}</a></td>'
        f'<td class="listacias">Imaginária</td><td class="listaramais">{line}</td></tr>'
        for name, link, line in rows
    )
    return _page(title, f"<table>{lines}</table>")


def build_site() -> dict[str, Item]:
    """Endereços e conteúdos: é o gabarito com que o acervo é comparado no fim."""
    site: dict[str, Item] = {
        "/graphics/logo.gif": Item(b"GIF89a\x10\x00\x10\x00" + b"\x00" * 60 + b";", "image/gif")
    }
    folders = [*(f"/{letter}" for letter in "abc"), "/efi_mg_tronco", "/efi_mg_ramal"]
    home = [f'<a href="/{x}/est-{x}.htm">{x.upper()}</a>' for x in "abc"]
    home += [
        '<a href="/index_mg.htm">Minas</a>',
        '<a href="/antigo.htm">Endereço antigo</a>',
        '<a href="/sumiu.htm">Página que saiu do ar</a>',
        '<a href="/docs/guia.pdf">Guia</a>',
        '<a href="/docs/horarios.txt">Horários</a>',
    ]
    site["/"] = _page("Estações imaginárias", "<br>".join(home))
    site["/antigo.htm"] = Item(status=301, location="/a/aurora.htm")
    site["/docs/guia.pdf"] = Item(b"%PDF-1.4\n" + b"guia sintetico\n" * 900, "application/pdf")
    site["/docs/horarios.txt"] = Item(b"06:00 trem de mentira\n" * 40, "text/plain")
    site["/index_mg.htm"] = _page(
        "Minas", "".join(f'<a href="{f}/est.htm">{f}</a><br>' for f in folders[3:])
    )
    number = 0
    for folder in folders:
        letter = folder[1]
        state = "SP" if folder in folders[:3] else "MG"
        line = _LINES.get(letter, "Linha de Mentira") if state == "SP" else "Linha de Mentira"
        slugs = [name.lower() for name in _NAMES]
        rows = []
        for i, name in enumerate(_NAMES):
            number += 1
            slug, title = slugs[i], f"{name} {folder.strip('/').replace('_', ' ')}".title()
            previous = f"{slugs[i - 1]}.htm"
            following = f"{slugs[(i + 1) % len(slugs)]}.htm"
            site[f"{folder}/{slug}.htm"] = _station(
                title, f"{state}-{number:04d}", line, previous, following, slug
            )
            base = f"{folder}/fotos/{slug}"
            site[f"{base}.jpg"] = Item(picture(base, 40_000 + number * 700), "image/jpeg")
            site[f"{base}_2.jpg"] = Item(picture(base + "2", 25_000), "image/jpeg")
            site[f"{folder}/fotos/fotospeq/{slug}-peq.jpg"] = Item(
                picture(base + "p", 3_000), "image/jpeg"
            )
            rows.append((title, f"{folder}/{slug}.htm", line))
            for suffix, size in (("", 30_000), ("-peq", 2_500)):
                path = f"/ramais/mapa_{slug[0]}{suffix}.jpg"
                site[path] = Item(picture(path, size), "image/jpeg")
        name = f"{folder}/est-{letter}.htm" if state == "SP" else f"{folder}/est.htm"
        site[name] = _index(f"Índice {folder}", rows)
    # A mesma imagem em dois endereços, e um erro passageiro do servidor.
    site["/b/fotos/aurora_2.jpg"] = site["/a/fotos/aurora_2.jpg"]
    site["/c/fotos/brisa.jpg"].failures = 1
    return site


@dataclass
class Access:
    path: str
    status: int
    conditional: bool


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        """Clientes mortos no meio do caminho fazem parte do ensaio."""


@dataclass
class LocalServer:
    """Servidor em 127.0.0.1 que registra cada acesso, inclusive se dois se sobrepõem."""

    site: dict[str, Item]
    accesses: list[Access] = field(default_factory=list)
    simultaneous: int = 0

    def __enter__(self) -> "LocalServer":
        owner, lock = self, threading.Lock()
        active = 0
        left = {path: item.failures for path, item in self.site.items()}

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: object) -> None: ...

            def do_HEAD(self) -> None:
                self._answer(False)

            def do_GET(self) -> None:
                self._answer(True)

            def _answer(self, with_body: bool) -> None:
                nonlocal active
                with lock:
                    active += 1
                    owner.simultaneous = max(owner.simultaneous, active)
                try:
                    self._send(with_body)
                except OSError:
                    self.close_connection = True  # o cliente foi encerrado no meio
                finally:
                    with lock:
                        active -= 1

            def _send(self, with_body: bool) -> None:
                item = owner.site.get(self.path, Item(b"nada aqui", status=404))
                known = self.headers.get("If-Modified-Since") == MODIFIED
                status, body = item.status, item.body
                if left.get(self.path, 0) > 0:
                    left[self.path] -= 1
                    status, body = 503, b"volte logo"
                elif known and status == 200:
                    status, body = 304, b""
                owner.accesses.append(Access(self.path, status, known))
                self.send_response(status)
                self.send_header("Content-Type", item.type)
                self.send_header("Content-Length", str(len(body)))
                if status == 200:
                    self.send_header("Last-Modified", MODIFIED)
                if item.location:
                    self.send_header("Location", item.location)
                self.end_headers()
                if with_body:
                    half = len(body) // 2
                    self.wfile.write(body[:half])
                    self.wfile.flush()
                    time.sleep(0.001)
                    self.wfile.write(body[half:])

        self._server = _QuietServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *error: object) -> None:
        self._server.shutdown()
        self._server.server_close()
