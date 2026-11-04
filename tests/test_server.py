"""Testes sem rede (padrão) e contra Senado e Planalto (-m live)."""
import json

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S


async def test_ferramentas():
    assert sorted(t.name for t in await S.server.list_tools()) == [
        "legislacao_alteracoes", "legislacao_artigo", "legislacao_historico", "legislacao_norma",
        "legislacao_tarefa"]


@pytest.mark.parametrize("entrada,esperado", [
    ("código civil", ("lei", "10406", "2002")), ("Lei 6.404/1976", ("lei", "6404", "1976")),
    ("LC 123/2006", ("lc", "123", "2006")), ("Decreto-Lei 5.452/43", ("decreto-lei", "5452", "1943")),
    ("clt", ("decreto-lei", "5452", "1943")),
    ("Lei nº 14.443, de 2022", ("lei", "14443", "2022")), ("Lei n. 9.263, de 12 de janeiro de 1996", ("lei", "9263", "1996")),
    ("Lei Complementar nº 182, de 1º de junho de 2021", ("lc", "182", "2021")), ("Decreto nº 8.420, de 18.3.2015", ("decreto", "8420", "2015")),
    ("EC 132/2023", ("ec", "132", "2023")), ("Emenda Constitucional nº 132, de 2023", ("ec", "132", "2023")),
    ("MP 2.200-2/2001", ("mp", "2200-2", "2001")), ("Medida Provisória nº 1.393, de 2026", ("mp", "1393", "2026")),
    ("mpv 881/2019", ("mp", "881", "2019")), ("Decreto-Lei 5.452/1943", ("decreto-lei", "5452", "1943")),
])
def test_resolver(entrada, esperado):
    assert S._resolver(entrada, None, None, None) == esperado


def test_resolver_sem_ano_pede_o_ano():
    with pytest.raises(F.ErroLegislacao, match="Falta o ano"):
        S._resolver("Lei 14.443", None, None, None)


def test_candidatos_irregulares_do_planalto():
    assert any("leis/leis_2001/l10303" in u for u in F.candidatos("lei", "10303", "2001"))
    assert any("leis/2003/l10.825" in u for u in F.candidatos("lei", "10825", "2003"))
    assert any("decreto-lei/del0200" in u for u in F.candidatos("decreto-lei", "200", "1967"))
    assert any(u.endswith("constituicao/emendas/emc/emc132.htm") for u in F.candidatos("ec", "132", "2023"))
    assert any(u.endswith("mpv/antigas_2001/2200-2.htm") for u in F.candidatos("mp", "2200-2", "2001"))
    assert any("_ato2023-2026/2026/mpv/mpv1393" in u for u in F.candidatos("mp", "1393", "2026"))


def test_extrair_artigo_com_ponto_e_letra():
    texto = "Art. 1.032. Antes.\nTexto.\nArt. 1.033. Dissolve-se.\nI - um;\nArt. 1.034. Depois."
    assert F.extrair_artigo(texto, "1033").startswith("Art. 1.033. Dissolve-se.")
    assert "1.034" not in F.extrair_artigo(texto, "1033")


def test_quebra_do_codigo_fonte_nao_corta_o_artigo():
    # CPC 855 no Planalto (24/10/2026): a quebra de linha do HTML punha "art. 856" no começo de linha
    h = ('<p><font>Art. 855. Quando recair em crédito do executado, enquanto não ocorrer a hipótese prevista no\n'
         '    </font>\n    <a href="#art856">\n     <font>art. 856</font></a><font>, considerar-se-á feita a penhora:\n'
         '</font></p><p>I - ao terceiro devedor;</p><p>Art. 856. A penhora de crédito.</p>')
    a = F.extrair_artigo(F.limpar_planalto(h), "855")
    assert "prevista no art. 856, considerar-se-á feita a penhora:" in a
    assert "I - ao terceiro devedor;" in a and "A penhora de crédito" not in a


def test_remissao_minuscula_nao_abre_artigo():
    # CPC 1.015 e 860 saíam como a remissão de outro artigo que começava a linha
    texto = "Art. 1.009. Da sentença cabe apelação.\nart. 1.015\nintegrarem capítulo.\nArt. 1.015. Cabe agravo.\nI - tutelas;"
    assert F.extrair_artigo(texto, "1015").startswith("Art. 1.015. Cabe agravo.")
    assert F.extrair_artigo(texto, "1009").endswith("integrarem capítulo.")


@pytest.mark.live
async def test_live_ec_e_mp_reeditada():
    ec = json.loads(await S.legislacao_alteracoes(norma="EC 132/2023"))
    assert ec["norma"] == "ec 132/2023"
    mp = json.loads(await S.legislacao_norma(norma="MP 2.200-2/2001"))
    assert "2.200-2" in mp["nome"]


@pytest.mark.live
async def test_live_codigo_civil_1033():
    d = json.loads(await S.legislacao_artigo(artigo="1.033", norma="código civil"))
    assert "Dissolve-se a sociedade" in d["texto"]
    assert any("14.195" in a["norma"] for a in d["alteracoes_no_artigo_segundo_o_senado"])


# ---------------- histórico legislativo ----------------

from legislacao_mcp import historico as H


@pytest.mark.parametrize("entrada,esperado", [
    ("MPV 881/2019", ("MPV", "881", "2019")), ("MP nº 881/19", ("MPV", "881", "2019")),
    ("PL 6.229/2005", ("PL", "6229", "2005")), ("pls 166/2010", ("PLS", "166", "2010")),
    ("Lei 13.874/2019", None), ("código civil", None),
])
def test_ler_proposicao(entrada, esperado):
    assert H.ler_proposicao(entrada) == esperado


def test_norma_gerada_no_despacho_da_camara():
    m = H._NORMA_NA_CAMARA.search("Transformado na Lei Ordinária 14112/2020. DOU 24/12/20")
    assert m and m.group(2) == "14112" and m.group(3) == "2020"
    assert H._NORMA_NA_CAMARA.search("Transformado na Lei 13874/2019. DOU 20/09/19").group(2) == "13874"


@pytest.mark.parametrize("tipo,categoria", [
    ("Parecer de Comissão", "pareceres"), ("Parecer do Relator", "pareceres"), ("Voto em Separado", "pareceres"),
    ("Substitutivo", "substitutivos_e_textos"), ("Projeto de Lei de Conversão", "substitutivos_e_textos"),
    ("Redação Final", "redacao_final"), ("Mensagem", "exposicao_de_motivos"), ("Requerimento", "outros_documentos"),
])
def test_categoria_camara(tipo, categoria):
    assert H._categoria_camara(tipo) == categoria


def _pacote_mpv():
    cam = {"id": 2199763, "autoria": "Poder Executivo", "norma_gerada": ("lei", "13874", "2019"),
           "detalhe": {"siglaTipo": "MPV", "numero": 881, "ano": 2019, "descricaoTipo": "Medida Provisória",
                       "urlInteiroTeor": "https://camara/mpv"},
           "tramitacoes": [{"dataHora": "2019-04-30T10:51", "descricaoTramitacao": "Apresentação de Proposição",
                            "url": "https://camara/1"},
                           {"dataHora": "2019-08-07", "descricaoTramitacao": "Apresentação de Requerimento",
                            "url": "https://camara/req"},
                           {"dataHora": "2019-08-13", "descricaoTramitacao": "Encaminhamento da Votação"}],
           "relacionadas": [{"id": i, "siglaTipo": "EMC", "numero": i, "ano": 2019, "ementa": "Dá nova redação"}
                            for i in range(1, 4)] + [{"id": 9, "siglaTipo": "EMA", "numero": 1, "ano": 2019}],
           "documentos": [{"casa": "Câmara", "identificacao": "MSC 164/2019", "tipo": "Mensagem", "data": "2019-07-19"},
                          {"casa": "Câmara", "identificacao": "PAR 1", "tipo": "Parecer de Comissão", "data": "2019-07-11"}]}
    sen = [{"id": 7746723, "identificacao": "MPV 881/2019",
            "detalhe": {"identificacao": "MPV 881/2019", "codigoMateria": 136531,
                        "normaGerada": {"descricao": "Lei nº 13.874 de 20/09/2019"},
                        "autoriaIniciativa": [{"autor": "Presidência da República"}]},
            "documentos": [{"siglaTipo": "PARECER", "identificacao": "PAR 1/2019", "descricaoTipo": "Parecer",
                            "dataDocumento": "2019-07-11", "urlDocumento": "http://legis.senado.leg.br/doc/1"},
                           {"siglaTipo": "EMENDA", "identificacao": "EMENDA 1"},
                           {"siglaTipo": "OFICIO", "descricaoTipo": "Ofício"}],
            "emendas": [{"identificacao": f"EMENDA {i} - MPV 881/2019", "tipo": "EMENDA_PARCIAL",
                         "autoria": "Deputado Fulano", "descricaoDocumentoEmenda": f"Altera o art. {i}"}
                        for i in range(1, 4)]}]
    return cam, sen


def test_montar_agrupa_e_converte_link_do_senado():
    cam, sen = _pacote_mpv()
    r = H._montar(cam, sen, [], [], completa=False)
    assert r["norma_gerada"] == "Lei nº 13.874 de 20/09/2019"
    assert [x["identificacao"] for x in r["pareceres"]] == ["PAR 1", "PAR 1/2019"]
    assert r["pareceres"][1]["inteiro_teor"].startswith("https://")
    assert r["exposicao_de_motivos"][0]["identificacao"] == "MSC 164/2019"
    assert r["outros_documentos"] == {"Senado: Ofício": 1}
    assert [t["evento"] for t in r["tramitacao"]["camara"]] == ["Apresentação de Proposição"]
    assert r["proposicao_de_origem"]["senado"][0]["ficha"].endswith("/136531")


async def test_emendas_de_mpv_contam_uma_vez():
    cam, sen = _pacote_mpv()
    r = await H._emendas(None, cam, sen, listar=False, buscar=None, limite=50, deslocamento=0)
    assert r["total"] == 4 and r["por_casa"] == {"Senado/Congresso": 3, "Câmara": 1}
    assert "como_listar" in r


async def test_emendas_filtradas_sem_campos_internos():
    cam, sen = _pacote_mpv()
    cam["relacionadas"] = []
    r = await H._emendas(None, cam, sen, listar=True, buscar="art. 2", limite=50, deslocamento=0)
    assert r["encontradas"] == 1 and r["lista"][0]["identificacao"] == "EMENDA 2 - MPV 881/2019"
    assert not any(k.startswith("_") for k in r["lista"][0])


async def test_decreto_nao_tem_historico():
    assert (await S.legislacao_historico(norma="Decreto 10.178/2019")).startswith("Erro: Histórico legislativo só")


async def test_consulta_longa_devolve_tarefa_e_retoma(monkeypatch):
    import asyncio

    async def lento(**_):
        await asyncio.sleep(0.3)
        return {"norma_gerada": "Lei nº 13.874 de 20/09/2019"}
    monkeypatch.setattr(H, "historico", lento)
    monkeypatch.setattr(S.TAREFAS, "orcamento_s", 0.05)
    d = json.loads(await S.legislacao_historico(proposicao="MPV 881/2019"))
    assert d["concluido"] is False and d["tarefa_id"]
    pronto = json.loads(await S.legislacao_tarefa(tarefa_id=d["tarefa_id"], aguardar_s=5))
    assert pronto["concluido"] is True and pronto["norma_gerada"].startswith("Lei nº 13.874")
    assert (await S.legislacao_tarefa(tarefa_id="nao-existe", aguardar_s=0)).startswith("Erro")


@pytest.mark.live
async def test_live_mpv_881_liberdade_economica():
    d = json.loads(await S.legislacao_historico(proposicao="MPV 881/2019"))
    assert d["concluido"] and d["norma_gerada"] == "Lei nº 13.874 de 20/09/2019"
    assert d["proposicao_de_origem"]["camara"]["id_camara"] == 2199763
    assert d["tramitacao"]["camara_total"] >= 107 and d["emendas"]["relacionadas_na_camara"] >= 311
    assert d["emendas"]["total"] >= 301
    assert any(x["identificacao"] == "MSC 164/2019" for x in d["exposicao_de_motivos"])
    assert any(x["identificacao"] == "PAR 1/2019" and x["inteiro_teor"] for x in d["pareceres"])
    assert d["redacao_final"] and d["vetos"][0]["identificacao"] == "VET 32/2019"


@pytest.mark.live
async def test_live_lei_pelo_apelido_chega_a_mpv_e_lista_emendas():
    d = json.loads(await S.legislacao_historico(norma="lei da liberdade econômica", emendas=True,
                                                buscar_emendas="Paulo Pimenta"))
    assert d["proposicao_de_origem"]["senado"][0]["identificacao"] == "MPV 881/2019"
    assert d["emendas"]["encontradas"] >= 1 and all(e["inteiro_teor"] for e in d["emendas"]["lista"])


@pytest.mark.live
async def test_live_pl_da_camara_chega_ao_senado_pela_norma():
    d = json.loads(await S.legislacao_historico(proposicao="PL 6229/2005"))
    assert d["norma_gerada"].startswith("Lei nº 14.112")
    assert d["proposicao_de_origem"]["senado"][0]["identificacao"] == "PL 4458/2020"
