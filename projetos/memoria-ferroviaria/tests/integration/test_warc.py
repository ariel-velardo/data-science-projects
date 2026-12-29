import gzip
import json
import os
import tempfile

import httpx
import pytest
from warcio.archiveiterator import ArchiveIterator

from helpers import BASE, JPG, FakeSite, station_html
from memoria_ferroviaria import errors
from memoria_ferroviaria.config.settings import WarcMode
from memoria_ferroviaria.crawler.warc import CHECKSUMS, INDEX, surt
from memoria_ferroviaria.validation.integrity import validate_archive

MODIFIED = "Wed, 05 Aug 2026 15:45:45 GMT"


def site(**extra) -> FakeSite:
    home = (
        '<a href="f/vila.htm">V</a><img src="a.jpg"><img src="copia.jpg">'
        '<a href="sumiu.htm">S</a><a href="velha.htm">R</a>'
    )
    return FakeSite(
        {
            "": home,
            "f/vila.htm": station_html(),
            "a.jpg": JPG,
            "copia.jpg": JPG,
            "velha.htm": httpx.Response(301, headers={"location": "/nova.htm"}),
            "nova.htm": "<html>nova</html>",
            **extra,
        }
    )


def volumes(storage):
    return sorted(storage.path("bronze/warc").glob("*.warc.gz"))


def records(storage):
    """Lê os volumes com o warcio, sem usar o código do projeto."""
    found = []
    for path in volumes(storage):
        with path.open("rb") as handle:
            for record in ArchiveIterator(handle, check_digests=True):
                body = record.content_stream().read()
                assert record.digest_checker.passed is not False
                found.append((record, body))
    return found


def by_url(storage, kind):
    return {
        r.rec_headers["WARC-Target-URI"].removeprefix(BASE): (r, body)
        for r, body in records(storage)
        if r.rec_type == kind
    }


def test_captura_fiel(make_engine, storage, db):
    make_engine(site()).collect()
    record, body = by_url(storage, "response")["f/vila.htm"]
    assert body == station_html().encode("cp1252")
    assert record.http_headers.get_statuscode() == "200"
    assert record.http_headers["content-type"] == "text/html"
    assert record.rec_headers["WARC-Payload-Digest"].startswith("sha256:")
    assert record.rec_headers["WARC-Date"].endswith("Z")
    request, _ = by_url(storage, "request")["f/vila.htm"]
    assert request.rec_headers["WARC-Concurrent-To"] == record.rec_headers["WARC-Record-ID"]
    assert "MemoriaFerroviaria" in request.http_headers["User-Agent"]
    info = records(storage)[0]
    assert info[0].rec_type == "warcinfo" and "autorização sintética".encode() in info[1]
    assert validate_archive(storage, db).ok


def test_conteudo_repetido_vira_revisit(make_engine, storage):
    make_engine(site()).collect()
    first, _ = by_url(storage, "response")["a.jpg"]
    repeated, body = by_url(storage, "revisit")["copia.jpg"]
    assert body == b""
    headers = repeated.rec_headers
    assert headers["WARC-Refers-To"] == first.rec_headers["WARC-Record-ID"]
    assert headers["WARC-Refers-To-Target-URI"] == BASE + "a.jpg"
    assert headers["WARC-Payload-Digest"] == first.rec_headers["WARC-Payload-Digest"]
    assert headers["WARC-Profile"].endswith("identical-payload-digest")


def test_redirecionamento_e_pagina_inexistente_ficam_registrados(make_engine, storage):
    make_engine(site()).collect()
    responses = by_url(storage, "response")
    assert responses["velha.htm"][0].http_headers["location"] == "/nova.htm"
    assert responses["nova.htm"][1] == b"<html>nova</html>"
    assert responses["sumiu.htm"][0].http_headers.get_statuscode() == "404"


def test_304_registra_visita_sem_repetir_o_corpo(make_engine, storage, db):
    def conditional(request):
        if request.headers.get("if-modified-since") == MODIFIED:
            return httpx.Response(304)
        return httpx.Response(200, headers={"last-modified": MODIFIED}, content=b"<html>ok")

    fake = FakeSite({"": conditional})
    make_engine(fake).collect()
    with db.tx() as c:
        c.execute("UPDATE recursos SET verificado_em='2000-01-01T00:00:00+00:00'")
    make_engine(fake).collect(update=True)
    revisit, _ = by_url(storage, "revisit")[""]
    assert revisit.rec_headers["WARC-Profile"].endswith("server-not-modified")


def test_resposta_comprimida_nao_deixa_cabecalho_falso(make_engine, storage):
    page = b"<html>texto</html>"
    packed = httpx.Response(200, headers={"content-encoding": "gzip"}, content=gzip.compress(page))

    def respond(request):
        return httpx.Response(200, headers=packed.headers, content=gzip.compress(page))

    make_engine(FakeSite({"": respond})).collect()
    record, body = by_url(storage, "response")[""]
    assert body == page
    assert record.http_headers["content-encoding"] is None
    assert record.http_headers["X-Archive-Orig-content-encoding"] == "gzip"


@pytest.mark.parametrize(("mode", "images"), [(WarcMode.OFF, None), (WarcMode.HTML, False)])
def test_modos(make_engine, storage, full_settings, mode, images):
    make_engine(site(), full_settings.model_copy(update={"warc_mode": mode})).collect()
    if images is None:
        assert volumes(storage) == []
    else:
        found = by_url(storage, "response")
        assert "f/vila.htm" in found and "a.jpg" not in found
    assert len(list(storage.path("bronze/images").rglob("*.jpg"))) == 1


def test_sobra_de_gravacao_interrompida_e_cortada(make_engine, storage, db):
    fake = site()
    make_engine(fake).collect(limit=2)
    volume = volumes(storage)[0]
    intact = volume.read_bytes()
    volume.write_bytes(intact + b"\x1f\x8b\x08\x00registro pela metade")
    assert validate_archive(storage, db).ok  # a sobra não invalida o que foi confirmado
    make_engine(fake).collect()
    assert volume.read_bytes().startswith(intact)
    assert len(by_url(storage, "response")) >= 5
    assert validate_archive(storage, db).ok


def test_volume_que_perdeu_dados_e_isolado(make_engine, storage, db):
    fake = site()
    make_engine(fake).collect(limit=2)
    volume = volumes(storage)[0]
    volume.write_bytes(volume.read_bytes()[:-50])
    make_engine(fake).collect()
    assert len(volumes(storage)) == 2
    assert any("danificado" in p for p in validate_archive(storage, db).problems)


def test_falha_no_banco_nao_deixa_registro_orfao(make_engine, storage, db, monkeypatch):
    engine = make_engine(site())

    def fail(*args, **kwargs):
        raise errors.StorageWriteError("queda simulada")

    with monkeypatch.context() as patch:
        patch.setattr(db, "add_version", fail)
        with pytest.raises(errors.StorageWriteError):
            engine.collect()
    make_engine(site()).collect()
    urls = [
        r.rec_headers["WARC-Target-URI"] for r, _ in records(storage) if r.rec_type != "request"
    ]
    assert urls.count(BASE) == 1
    assert validate_archive(storage, db).ok


def test_divisao_em_volumes_fechados_com_sha256(make_engine, storage, db, full_settings):
    images = {f"g{i}.jpg": JPG + os.urandom(400_000) for i in range(8)}
    home = "".join(f'<img src="{name}">' for name in images)
    settings = full_settings.model_copy(update={"warc_volume_mb": 1})
    make_engine(FakeSite({"": home, **images}), settings).collect()
    rows = db.query("SELECT nome, situacao, sha256 FROM warc_volumes ORDER BY id")
    assert [r["situacao"] for r in rows][-1] == "aberto" and len(rows) == 3
    assert all(r["sha256"] for r in rows[:-1])
    assert len(storage.path(CHECKSUMS).read_text("utf-8").splitlines()) == 2
    volumes(storage)[0].write_bytes(b"adulterado")
    assert any("SHA-256" in p for p in validate_archive(storage, db).problems)


def test_teto_interrompe_antes_de_acessar_o_site(make_engine, full_settings):
    fake = site()
    make_engine(fake).collect(limit=1)
    hits = len(fake.hits)
    tiny = full_settings.model_copy(update={"warc_max_gb": 1e-9})
    with pytest.raises(errors.WarcLimitReached, match="WARC_MAX_GB"):
        make_engine(fake, tiny).collect()
    assert len(fake.hits) == hits


def test_indice_aponta_para_cada_registro(make_engine, storage):
    engine = make_engine(site())
    engine.collect()
    relative, count = engine.recorder.write_index()
    assert relative == INDEX
    lines = storage.path(INDEX).read_text("utf-8").splitlines()
    assert len(lines) == count and lines == sorted(lines)
    for line in lines:
        _, moment, payload = line.split(" ", 2)
        entry = json.loads(payload)
        assert len(moment) == 14
        with (storage.path("bronze/warc") / entry["filename"]).open("rb") as handle:
            handle.seek(int(entry["offset"]))
            record = next(iter(ArchiveIterator(handle)))
            assert record.rec_headers["WARC-Target-URI"] == entry["url"]


def test_extracao_recupera_original_inclusive_repetido(make_engine, storage):
    engine = make_engine(site())
    engine.collect()
    relative, _ = engine.recorder.extract("http://estacoesferroviarias.com.br/copia.jpg")
    assert storage.path(relative).read_bytes() == JPG
    with pytest.raises(errors.MemoriaError, match="Não há conteúdo"):
        engine.recorder.extract(BASE + "nunca.htm")


def test_nenhum_temporario_fora_do_hd(make_engine, storage, db, tmp_path, monkeypatch):
    """Bronze, WARC, Silver, Gold e validação não podem usar a pasta temporária do sistema."""
    from memoria_ferroviaria.processing.gold import build_gold
    from memoria_ferroviaria.processing.silver import process_pages

    def forbidden(*args, **kwargs):
        raise AssertionError("arquivo temporário fora do armazenamento")

    for name in ("mkstemp", "TemporaryFile", "NamedTemporaryFile", "SpooledTemporaryFile"):
        monkeypatch.setattr(tempfile, name, forbidden)
    outside = {p for p in tmp_path.rglob("*") if storage.root not in p.parents}
    big = "<html>" + "x" * 2_000_000
    make_engine(site(**{"nova.htm": big})).collect()
    process_pages(storage, db)
    build_gold(storage, db)
    assert validate_archive(storage, db).ok
    assert {p for p in tmp_path.rglob("*") if storage.root not in p.parents} == outside
    assert not list(storage.path("temp").iterdir())


def test_surt():
    assert surt(BASE + "F/Vila.htm") == "br,com,estacoesferroviarias)/f/vila.htm"
