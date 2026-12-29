import email.utils
import ssl
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from helpers import BASE, FakeSite
from memoria_ferroviaria.crawler.fetcher import Fetcher, MemorySink, parse_retry_after
from memoria_ferroviaria.errors import CrawlBlocked


class Clock:
    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make(settings, clock):
    def factory(site, **changes):
        chosen = settings.model_copy(update=changes)
        return Fetcher(chosen, transport=httpx.MockTransport(site), sleep=clock.sleep, clock=clock)

    return factory


def sequence(*responses):
    queue = list(responses)
    return lambda request: queue.pop(0) if len(queue) > 1 else queue[0]


def test_intervalo_minimo_e_identificacao(make, clock):
    site = FakeSite({"a.htm": "a", "b.htm": "b"})
    fetcher = make(site, contact="eu@exemplo.org")
    fetcher.fetch(BASE + "a.htm")
    fetcher.fetch(BASE + "b.htm")
    assert clock.sleeps == [3, 3]  # robots -> a -> b
    agent = site.requests[-1].headers["user-agent"]
    assert "MemoriaFerroviaria" in agent and "eu@exemplo.org" in agent
    assert site.requests[-1].headers["accept-encoding"] == "identity"


def test_ritmo_diminui_quando_o_servidor_fica_lento(make, clock):
    def slow(request):
        clock.now += 20
        return httpx.Response(200, content=b"x")

    fetcher = make(FakeSite({"a.htm": slow}))
    fetcher.fetch(BASE + "a.htm")
    assert fetcher.delay == 40


def test_retry_after_e_respeitado(make, clock):
    site = FakeSite(
        {
            "a.htm": sequence(
                httpx.Response(429, headers={"retry-after": "120"}),
                httpx.Response(200, content=b"ok"),
            )
        }
    )
    assert make(site).fetch(BASE + "a.htm").ok
    assert 120 in clock.sleeps


def test_retry_after_com_data():
    future = datetime.now(UTC) + timedelta(seconds=90)
    assert 80 < parse_retry_after(email.utils.format_datetime(future)) <= 90
    assert parse_retry_after("inválido") is None


def test_espera_longa_encerra_em_vez_de_insistir(make):
    site = FakeSite({"a.htm": httpx.Response(429, headers={"retry-after": "86400"})})
    with pytest.raises(CrawlBlocked, match="86400"):
        make(site).fetch(BASE + "a.htm")
    assert site.count("a.htm") == 1


def test_429_persistente_interrompe(make):
    site = FakeSite({"a.htm": httpx.Response(429)})
    with pytest.raises(CrawlBlocked, match="429"):
        make(site).fetch(BASE + "a.htm")
    assert site.count("a.htm") == 4  # 1 tentativa + 3 repetições


def test_erro_temporario_com_espera_progressiva(make, clock):
    site = FakeSite({"a.htm": httpx.Response(502)})
    result = make(site).fetch(BASE + "a.htm")
    assert not result.ok and "persistente" in result.error
    waits = [s for s in clock.sleeps if s >= 5]
    assert len(waits) == 3 and waits == sorted(waits)


def test_bloqueios_seguidos_param_a_coleta(make):
    fetcher = make(FakeSite({x: httpx.Response(403) for x in ("a", "b", "c")}))
    assert "recusado" in fetcher.fetch(BASE + "a").error
    fetcher.fetch(BASE + "b")
    with pytest.raises(CrawlBlocked, match="não tente contornar"):
        fetcher.fetch(BASE + "c")


def test_download_interrompido_recomeca_do_zero(make):
    good = httpx.Response(200, headers={"content-length": "10"}, content=b"0123456789")
    bad = httpx.Response(200, headers={"content-length": "10"}, content=b"0123")
    sink = MemorySink()
    result = make(FakeSite({"a.htm": sequence(bad, good)})).fetch(BASE + "a.htm", sink)
    assert result.ok and sink.data == b"0123456789"


def test_falha_de_rede_persistente(make):
    def down(request):
        raise httpx.ConnectError("sem rede")

    result = make(FakeSite({"a.htm": down})).fetch(BASE + "a.htm")
    assert result.status is None and "sem rede" in result.error


def test_arquivo_grande_demais(make):
    site = FakeSite({"a.jpg": httpx.Response(200, content=b"x" * (1024**2 + 1))})
    assert "limite" in make(site, max_resource_mb=1).fetch(BASE + "a.jpg").error


def test_redirecionamentos(make):
    site = FakeSite(
        {
            "velha.htm": httpx.Response(301, headers={"location": "/nova.htm"}),
            "nova.htm": "nova",
            "ciclo1.htm": httpx.Response(302, headers={"location": "ciclo2.htm"}),
            "ciclo2.htm": httpx.Response(302, headers={"location": "ciclo1.htm"}),
            "fora.htm": httpx.Response(302, headers={"location": "http://exemplo.org/x"}),
        }
    )
    fetcher = make(site)
    ok = fetcher.fetch(BASE + "velha.htm")
    assert ok.ok and ok.final_url == BASE + "nova.htm"
    assert "ciclo" in fetcher.fetch(BASE + "ciclo1.htm").error
    outside = fetcher.fetch(BASE + "fora.htm")
    assert outside.out_of_scope == "http://exemplo.org/x"
    assert all(r.url.host == "www.estacoesferroviarias.com.br" for r in site.requests)


def test_robots(make):
    rules = b"User-agent: *\nDisallow: /privado/\nCrawl-delay: 10\n"
    site = FakeSite({"robots.txt": httpx.Response(200, content=rules), "a.htm": "a"})
    fetcher = make(site)
    assert "robots" in fetcher.fetch(BASE + "privado/x.htm").error
    assert site.count("privado/x.htm") == 0
    assert fetcher.fetch(BASE + "a.htm").ok
    assert fetcher.delay == 10


def test_robots_inacessivel_impede_a_coleta(make):
    with pytest.raises(CrawlBlocked, match="robots.txt"):
        make(FakeSite({"robots.txt": httpx.Response(500)})).fetch(BASE + "a.htm")


def test_https_confia_tambem_nos_certificados_do_sistema(settings, monkeypatch):
    """Antivírus que inspecionam o HTTPS assinam com uma raiz que só existe no Windows."""
    contexts = []
    original = ssl.SSLContext.load_default_certs

    def spy(self, *args, **kwargs):
        contexts.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", spy)
    Fetcher(settings).close()
    assert contexts, "o cliente só confia na lista do certifi"
    # A verificação nunca pode ser desligada para contornar o problema.
    assert all(c.verify_mode is ssl.CERT_REQUIRED and c.check_hostname for c in contexts)
