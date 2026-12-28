"""Defeitos de 10/12/2026: CLT com duas numerações, decreto-lei em pasta por período, cliente HTTP do Planalto.
Sem rede (o Planalto é simulado com httpx.MockTransport); os casos reais ficam em -m live."""
import json

import httpx
import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

CLT = """DECRETO-LEI Nº 5.452, DE 1º DE MAIO DE 1943
Aprova a Consolidação das Leis do Trabalho.
O PRESIDENTE DA REPÚBLICA, usando da atribuição que lhe confere o art. 180 da Constituição,
DECRETA:
Art. 1º Fica aprovada a Consolidação das Leis do Trabalho, que a este decreto-lei acompanha.
Art. 2º O presente decreto-lei entrará em vigor em 10 de novembro de 1943.
Rio de Janeiro, 1 de maio de 1943, 122º da Independência e 55º da República.
GETÚLIO VARGAS.
Este texto não substitui o publicado no DOU de 9.8.1943
CONSOLIDAÇÃO DAS LEIS DO TRABALHO
TÍTULO I
INTRODUÇÃO
Art. 1º - Esta Consolidação estatui as normas que regulam as relações individuais e coletivas de trabalho.
Art. 2º - Considera-se empregador a empresa, individual ou coletiva.
§ 2º Sempre que uma ou mais empresas, tendo, embora, cada uma delas, personalidade jurídica própria, estiverem sob a direção, controle ou administração de outra, ou ainda quando, mesmo guardando cada uma sua autonomia, integrem grupo econômico, serão responsáveis solidariamente.
Art. 3º - Considera-se empregado toda pessoa física.
Art. 13 - A Carteira de Trabalho e Previdência Social é obrigatória.
Art. 13-A. Artigo acrescido.
Art. 14. Depois."""

CF = """CONSTITUIÇÃO DA REPÚBLICA FEDERATIVA DO BRASIL DE 1988
Art. 1º A República Federativa do Brasil.
Art. 2º São Poderes da União.
Art. 5º Todos são iguais perante a lei.
Art. 250. Com o objetivo de assegurar recursos.
Brasília, 5 de outubro de 1988.
Este texto não substitui o publicado no DOU de 5.10.1988
ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS
Art. 1º. O Presidente da República prestarão o compromisso.
Art. 2º. No dia 7 de setembro de 1993 o eleitorado definirá.
Art. 5º. Não se aplicam às eleições previstas para 15 de novembro de 1988."""

RIR_FALSO = """DECRETO Nº 9.580, DE 22 DE NOVEMBRO DE 2018
DECRETA:
Art. 1º Fica aprovado o Regulamento do Imposto sobre a Renda, anexo a este Decreto.
Art. 2º Este Decreto entra em vigor.
Este texto não substitui o publicado no DOU de 23.11.2018
ANEXO
REGULAMENTO DO IMPOSTO SOBRE A RENDA E PROVENTOS DE QUALQUER NATUREZA
Art. 1º As pessoas físicas são contribuintes.
Art. 2º As pessoas físicas domiciliadas.
Art. 210. A base de cálculo.
CAPÍTULO II
DOS MÉTODOS E DOS CRITÉRIOS CONTÁBEIS
Art. 1º, art. 2º e art. 4º ao art. 71 da Lei nº 12.973, de 13 de maio de 2014
Art. 211. Seguinte."""

LEI_ALTERADORA = """LEI Nº 99.999, DE 1º DE JANEIRO DE 2026
Art. 1º A Lei nº 1.000 passa a vigorar com as seguintes alterações:
"Art. 1º Artigo citado da lei alterada.
"Art. 2º Outro artigo citado." (NR)
Art. 2º Esta Lei entra em vigor na data de sua publicação."""


# ---------------- defeito 1: duas numerações no mesmo texto ----------------

def test_clt_art_2_e_o_da_consolidacao():
    r = F.localizar_artigo(CLT, "2")
    assert r["texto"].startswith("Art. 2º - Considera-se empregador") and "grupo econômico" in r["texto"]
    assert r["parte"] == "CONSOLIDAÇÃO DAS LEIS DO TRABALHO"
    assert r["mesmo_numero_em_outra_parte"][0]["inicio_do_texto"].startswith("Art. 2º O presente decreto-lei")
    assert F.extrair_artigo(CLT, "2").startswith("Art. 2º - Considera-se empregador")  # assinatura antiga também


def test_clt_parte_ato_devolve_o_decreto_lei_de_aprovacao():
    r = F.localizar_artigo(CLT, "2", parte="ato")
    assert r["texto"].startswith("Art. 2º O presente decreto-lei") and "GETÚLIO" not in r["texto"]
    assert "Considera-se empregador" not in r["texto"]


def test_artigo_que_so_existe_no_corpo_nao_traz_outra_parte():
    r = F.localizar_artigo(CLT, "3")
    assert r["parte"] == "CONSOLIDAÇÃO DAS LEIS DO TRABALHO" and "mesmo_numero_em_outra_parte" not in r


def test_constituicao_principal_e_o_texto_permanente_e_adct_por_anexo():
    r = F.localizar_artigo(CF, "5")
    assert r["texto"].startswith("Art. 5º Todos são iguais") and r["parte"] == "texto do ato"
    assert F.localizar_artigo(CF, "5", parte="anexo")["texto"].startswith("Art. 5º. Não se aplicam")


def test_remissao_em_lista_nao_abre_parte_nova():
    ps = F.partes(RIR_FALSO)
    assert [p["rotulo"] for p in ps] == ["texto do ato",
                                         "ANEXO: REGULAMENTO DO IMPOSTO SOBRE A RENDA E PROVENTOS DE QUALQUER NATUREZA"]
    assert F.localizar_artigo(RIR_FALSO, "1")["texto"].startswith("Art. 1º As pessoas físicas")
    assert F.localizar_artigo(RIR_FALSO, "210")["texto"].startswith("Art. 210.")


def test_artigos_citados_entre_aspas_nao_dividem_nem_trocam_o_artigo():
    assert len(F.partes(LEI_ALTERADORA)) == 1
    um = F.localizar_artigo(LEI_ALTERADORA, "1")
    assert list(um) == ["texto"] and "Outro artigo citado" in um["texto"]
    assert F.localizar_artigo(LEI_ALTERADORA, "2")["texto"] == "Art. 2º Esta Lei entra em vigor na data de sua publicação."


def test_decreto_que_poe_regulamento_em_vigor_na_forma_do_anexo():
    # Decreto 3.048/1999 (RPS): sem "fica aprovado", "passa a vigorar na forma do texto apenso"
    rps = ("DECRETO Nº 3.048, DE 6 DE MAIO DE 1999\nArt. 1 o O Regulamento da Previdência Social passa a vigorar na "
           "forma do texto apenso ao presente Decreto.\nArt. 2 o Este Decreto entra em vigor.\nREGULAMENTO DA PREVIDÊNCIA "
           "SOCIAL\nArt. 1 o A previdência social.\nArt. 2 o A previdência social rege-se.")
    assert F.localizar_artigo(rps, "2")["texto"].startswith("Art. 2 o A previdência social rege-se.")


def test_anexo_que_comeca_com_artigos_de_letra():
    texto = ("DECRETO Nº 1, DE 2000\nArt. 1º Fica aprovado o Regulamento anexo.\nArt. 2º Vigência.\nANEXO\n"
             + "Art. 1º Primeiro.\n" + "".join(f"Art. 1º-{c} Letra {c}.\n" for c in "ABCDEFG") + "Art. 2º Segundo.")
    assert [p["rotulo"] for p in F.partes(texto)] == ["texto do ato", "ANEXO"]
    assert F.localizar_artigo(texto, "1-C")["texto"] == "Art. 1º-C Letra C."
    assert F.localizar_artigo(texto, "2")["texto"] == "Art. 2º Segundo."


def test_artigo_de_milhar_com_letra_e_redacao_riscada():
    texto = ("Art. 1.052. Antes.\n[[texto anterior ou revogado: Art. 1.052-A. Redação antiga.]]\n"
             "Art. 1.052-A. Redação vigente.\nArt. 1.053. Depois.")
    for pedido in ("1.052-A", "1052-A"):
        assert F.extrair_artigo(texto, pedido).endswith("Art. 1.052-A. Redação vigente.")


def test_artigo_com_letra_depois_do_ordinal():
    # Lei 6.404/1976 no Planalto: "Art. 4 o -A." não era achado, e o art. 4º arrastava o 4º-A junto
    texto = "Art. 4 o Para os efeitos desta Lei.\nArt. 4 o -A. Na companhia aberta.\nArt. 5 o O estatuto."
    assert F.extrair_artigo(texto, "4-A").startswith("Art. 4 o -A. Na companhia aberta.")
    assert F.extrair_artigo(texto, "4") == "Art. 4 o Para os efeitos desta Lei."


def test_travessao_antigo_nao_vira_letra_de_artigo():
    assert F.extrair_artigo(CLT, "13").startswith("Art. 13 - A Carteira")
    assert F.extrair_artigo(CLT, "13-A") == "Art. 13-A. Artigo acrescido."


@pytest.mark.parametrize("entrada", ["Consolidação das Leis do Trabalho", "consolidacao das leis do trabalho", "CLT"])
def test_apelido_clt_por_extenso(entrada):
    assert S._resolver(entrada, None, None, None) == ("decreto-lei", "5452", "1943")


def test_sem_apelido_que_case_dentro_de_outro_nome():
    # o PopClip Jurídico procura os apelidos dentro do texto: "código penal" casaria em "Código Penal Militar"
    assert not any(k in F.APELIDOS for k in ("codigo penal", "cpp", "codigo de processo penal"))


async def test_ferramenta_clt_mostra_a_parte(monkeypatch):
    async def falso(t, n, a):
        return "https://planalto/del5452compilado.htm", CLT
    monkeypatch.setattr(F, "texto_planalto", falso)
    d = json.loads(await S.legislacao_artigo(artigo="2", norma="clt", com_alteracoes=False))
    assert "grupo econômico" in d["texto"] and d["parte"] == "CONSOLIDAÇÃO DAS LEIS DO TRABALHO"
    assert "parte='ato'" in d["aviso_numeracao"]
    d = json.loads(await S.legislacao_artigo(artigo="2", norma="clt", com_alteracoes=False, parte="ato"))
    assert d["texto"].startswith("Art. 2º O presente decreto-lei")


async def test_ferramenta_norma_comum_sem_campos_novos(monkeypatch):
    async def falso(t, n, a):
        return "https://planalto/l6404.htm", "LEI Nº 6.404, DE 15 DE DEZEMBRO DE 1976\nArt. 1º A companhia.\nArt. 2º Pode ser."
    monkeypatch.setattr(F, "texto_planalto", falso)
    d = json.loads(await S.legislacao_artigo(artigo="1", norma="lei das sa", com_alteracoes=False))
    # consultado_em entrou de propósito em 28/12/2026: o texto guardado pode ter até três dias
    assert list(d) == ["norma", "artigo", "fonte", "consultado_em", "texto", "alteracoes_no_artigo_segundo_o_senado", "observacao"]


# ---------------- defeito 2: decreto-lei em pasta por período e cabeçalho ----------------

@pytest.mark.parametrize("texto,tipo,esperado", [
    ("DECRETO-LEI Nº 2.398, DE 21 DE DEZEMBRO DE 1987.", "decreto-lei", ("2398", "1987")),
    ("DECRETO-LEI Nº 25, DE 1º DE NOVEMBRO DE\n1966.", "decreto-lei", ("25", "1966")),
    ("DECRETO-LEI N.º 5.452, DE 1º DE MAIO DE 1943", "decreto-lei", ("5452", "1943")),
    ("DECRETO N. 24.643 - DE 10 DE JULHO DE 1934", "decreto", ("24643", "1934")),
    ("LEI N o 10.303, DE 31 DE OUTUBRO DE 2001.", "lei", ("10303", "2001")),
    ("MEDIDA PROVISÓRIA N o 2.200-2, DE 24 DE AGOSTO DE 2001.", "mp", ("2200-2", "2001")),
    ("LEI COMPLEMENTAR Nº 123, DE 14 DE DEZEMBRO DE 2006", "lc", ("123", "2006")),
    ("EMENDA CONSTITUCIONAL Nº 1, DE 1992", "ec", ("1", "1992")),
    ("DECRETO LEI Nº 2.848, DE 7 DE DEZEMBRO DE 1940", "decreto-lei", ("2848", "1940")),
    ("Presidência da República\nLei nº 13.709, de 14 de agosto de 2018", "lei", ("13709", "2018")),
    ("(VIDE LEI Nº 1.000, DE 2020)\nLEI Nº 1.000, DE 15 DE MARÇO DE 1950", "lei", ("1000", "1950")),
    ("Presidência da República\nVide Lei nº 14.195, de 2021\nTexto sem título", "lei", None),
])
def test_ler_cabecalho(texto, tipo, esperado):
    assert F.ler_cabecalho(texto, tipo) == esperado


def test_conferir_cabecalho_separa_os_dois_dl_25():
    de_1937 = "DECRETO-LEI Nº 25, DE 30 DE NOVEMBRO DE 1937.\nOrganiza a proteção do patrimônio histórico."
    assert F.conferir_cabecalho(de_1937, "decreto-lei", "25", "1966") is False
    assert F.conferir_cabecalho(de_1937, "decreto-lei", "0025", "1937") is True
    assert F.conferir_cabecalho("sem título", "lei", "1", "2000") is None
    assert F.conferir_cabecalho("MEDIDA PROVISÓRIA Nº 2.200-1, DE 2001", "mp", "2200-2", "2001") is False
    assert F.conferir_cabecalho("MEDIDA PROVISÓRIA Nº 2.200-2, DE 24 DE AGOSTO DE 2001", "mp", "2.200-2", "2001") is True


def test_candidatos_de_decreto_lei_incluem_a_pasta_do_periodo():
    c = F.candidatos("decreto-lei", "2398", "1987")
    assert c[0].endswith("decreto-lei/del2398compilado.htm")              # raiz primeiro, como antes
    assert f"{F.PLANALTO}/decreto-lei/1965-1988/del2398compilado.htm" in c
    assert f"{F.PLANALTO}/decreto-lei/1937-1946/del093.htm" in F.candidatos("decreto-lei", "93", "1937")
    assert not any("19" in u.split("decreto-lei/")[1][:4] for u in F.candidatos("decreto-lei", "5452", "1950"))


def test_indice_do_periodo_da_o_endereco():
    indice = '<a href="../Del5452.htm">5.452</a> <a href="Del2398.htm">2.398</a> <a href="Del093.htm">93</a>'
    assert F.enderecos_no_indice(indice, "decreto-lei/1965-1988", "2398")[0] == \
        f"{F.PLANALTO}/decreto-lei/1965-1988/del2398compilado.htm"
    assert F.enderecos_no_indice(indice, "decreto-lei/1937-1946", "5452")[-1] == f"{F.PLANALTO}/decreto-lei/del5452.htm"
    assert F.enderecos_no_indice(indice, "decreto-lei/1937-1946", "93")[-1] == \
        f"{F.PLANALTO}/decreto-lei/1937-1946/del093.htm"
    assert F.enderecos_no_indice(indice, "decreto-lei/1965-1988", "239") == []
    assert F.enderecos_no_indice("<a href='Del2398.htm'>", "decreto-lei/1965-1988", "2398")
    assert F.enderecos_no_indice("<a href=Del2398.htm>", "decreto-lei/1965-1988", "2398")


def test_decreto_antigo_com_quatro_digitos():
    c = F.candidatos("decreto", "678", "1992")
    assert f"{F.PLANALTO}/decreto/d0678.htm" in c
    assert c.index(f"{F.PLANALTO}/decreto/d678.htm") < c.index(f"{F.PLANALTO}/decreto/d0678.htm")


# ---------------- defeito 3: cliente HTTP (Planalto simulado) ----------------

def _pagina(titulo: str, corpo: str = "Art. 1º Texto do artigo primeiro.") -> bytes:
    return (f"<html><body><p>{titulo}</p><p>{corpo}</p>" + "<p>enchimento</p>" * 300 + "</body></html>").encode("cp1252")


@pytest.fixture
def planalto(monkeypatch, tmp_path):
    """Liga um Planalto falso: dict url -> resposta (bytes, int ou exceção, ou lista delas em sequência)."""
    monkeypatch.setattr(F, "CACHE", tmp_path)
    monkeypatch.setattr(F, "RITMO_PLANALTO_S", 0)

    async def sem_espera(_s):
        return None
    monkeypatch.setattr(F, "_dormir", sem_espera)
    paginas: dict = {}
    pedidos: list = []

    def responder(req: httpx.Request):
        url = str(req.url)
        pedidos.append(url)
        assert req.headers["User-Agent"] == F.UA and "pt-BR" in req.headers["Accept-Language"]
        r = paginas.get(url, 404)
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        if isinstance(r, Exception):
            raise r
        if isinstance(r, int):
            return httpx.Response(r, content=b"x")
        return httpx.Response(200, content=r)
    monkeypatch.setattr(F, "_TRANSPORTE_PLANALTO", httpx.MockTransport(responder))
    return paginas, pedidos


async def test_dl_2398_pelo_indice_do_periodo(planalto):
    paginas, pedidos = planalto
    paginas[f"{F.PLANALTO}/decreto-lei/1965-1988/_quadro.htm"] = b'<a href="Del2398.htm">2.398</a>'
    paginas[f"{F.PLANALTO}/decreto-lei/1965-1988/del2398compilado.htm"] = _pagina(
        "DECRETO-LEI Nº 2.398, DE 21 DE DEZEMBRO DE 1987.", "Art. 3 o A transferência onerosa depende do laudêmio.")
    url, texto = await F.texto_planalto("decreto-lei", "2398", "1987")
    assert url.endswith("1965-1988/del2398compilado.htm") and "laudêmio" in F.extrair_artigo(texto, "3")
    assert len(pedidos) == 2                                  # índice e página, sem tentar padrões à toa


async def test_dl_25_de_1966_rejeita_a_pagina_de_1937(planalto):
    paginas, _ = planalto
    paginas[f"{F.PLANALTO}/decreto-lei/del0025.htm"] = _pagina("DECRETO-LEI Nº 25, DE 30 DE NOVEMBRO DE 1937.")
    paginas[f"{F.PLANALTO}/decreto-lei/1965-1988/del0025.htm"] = _pagina("DECRETO-LEI Nº 25, DE 1º DE NOVEMBRO DE 1966.")
    url, _ = await F.texto_planalto("decreto-lei", "25", "1966")
    assert url.endswith("1965-1988/del0025.htm")


async def test_so_a_norma_trocada_existe_vira_erro(planalto):
    paginas, _ = planalto
    paginas[f"{F.PLANALTO}/decreto-lei/del0025.htm"] = _pagina("DECRETO-LEI Nº 25, DE 30 DE NOVEMBRO DE 1937.")
    with pytest.raises(F.ErroLegislacao, match="outra norma com o mesmo número"):
        await F.texto_planalto("decreto-lei", "25", "1966")


async def test_cache_com_pagina_trocada_e_descartado(planalto):
    paginas, _ = planalto
    chave = "decreto-lei:25:1966"
    F._caminho_cache(chave, ".txt").write_text("DECRETO-LEI Nº 25, DE 30 DE NOVEMBRO DE 1937.\nArt. 1º Tombamento.")
    F._caminho_cache(chave, ".json").write_text(json.dumps({"url": f"{F.PLANALTO}/decreto-lei/del0025.htm"}))
    paginas[f"{F.PLANALTO}/decreto-lei/1965-1988/del0025.htm"] = _pagina("DECRETO-LEI Nº 25, DE 1º DE NOVEMBRO DE 1966.")
    url, texto = await F.texto_planalto("decreto-lei", "25", "1966")
    assert url.endswith("1965-1988/del0025.htm") and "1966" in texto


async def test_conexao_resetada_repete_uma_vez(planalto):
    paginas, pedidos = planalto
    u = f"{F.PLANALTO}/leis/l6404compilada.htm"
    paginas[u] = [httpx.ConnectError("Connection reset by peer"), _pagina("LEI Nº 6.404, DE 15 DE DEZEMBRO DE 1976.")]
    url, _ = await F.texto_planalto("lei", "6404", "1976")
    assert url == u and pedidos.count(u) == 2


async def test_planalto_fora_do_ar_nao_vira_nao_achei(planalto):
    paginas, _ = planalto
    for u in F.candidatos("lei", "6404", "1976"):
        paginas[u] = httpx.ConnectError("Connection reset by peer")
    with pytest.raises(F.ErroLegislacao, match="não respondeu"):
        await F.texto_planalto("lei", "6404", "1976")


async def test_tempo_esgotado_nao_repete_a_mesma_pagina(planalto):
    paginas, pedidos = planalto
    u = f"{F.PLANALTO}/leis/l6404compilado.htm"
    paginas[u] = httpx.ReadTimeout("lento")
    paginas[f"{F.PLANALTO}/leis/l6404compilada.htm"] = _pagina("LEI Nº 6.404, DE 15 DE DEZEMBRO DE 1976.")
    url, _ = await F.texto_planalto("lei", "6404", "1976")
    assert url.endswith("l6404compilada.htm") and pedidos.count(u) == 1


async def test_tudo_404_continua_nao_achei(planalto):
    with pytest.raises(F.ErroLegislacao, match="padrões conhecidos"):
        await F.texto_planalto("lei", "6404", "1976")


async def test_cache_vencido_tenta_o_endereco_guardado_antes_do_indice(planalto):
    paginas, pedidos = planalto
    chave, u = "decreto-lei:2398:1987", f"{F.PLANALTO}/decreto-lei/1965-1988/del2398compilado.htm"
    arq = F._caminho_cache(chave, ".txt")
    arq.write_text("DECRETO-LEI Nº 2.398, DE 21 DE DEZEMBRO DE 1987\nArt. 1º Antigo.")
    F._caminho_cache(chave, ".json").write_text(json.dumps({"url": u}))
    import os
    os.utime(arq, (0, 0))                                      # vencido
    paginas[u] = _pagina("DECRETO-LEI Nº 2.398, DE 21 DE DEZEMBRO DE 1987.")
    assert (await F.texto_planalto("decreto-lei", "2398", "1987"))[0] == u
    assert pedidos == [u]                                     # nem índice de 1 MB, nem padrões


async def test_prazo_esgota_no_meio_da_busca(planalto, monkeypatch):
    paginas, pedidos = planalto
    agora = [1000.0]
    monkeypatch.setattr(F, "_relogio", lambda: agora[0])

    def lento(req):                                           # cada página "leva" 20 s
        agora[0] += 20
        return 404
    primeira = f"{F.PLANALTO}/leis/l6404compilado.htm"
    paginas[primeira] = httpx.ReadTimeout("lento")
    monkeypatch.setattr(F, "_TRANSPORTE_PLANALTO", httpx.MockTransport(lambda req: (pedidos.append(str(req.url)),
                                                                                       lento(req),
                                                                                       httpx.Response(404))[2]))
    with pytest.raises(F.ErroLegislacao, match="demorou mais de 35 s"):
        await F.texto_planalto("lei", "6404", "1976")
    assert 1 < len(pedidos) < len(F.candidatos("lei", "6404", "1976"))


async def test_prazo_total_da_busca(planalto, monkeypatch):
    paginas, _ = planalto
    monkeypatch.setattr(F, "PRAZO_PLANALTO_S", 0)
    with pytest.raises(F.ErroLegislacao, match="demorou"):
        await F.texto_planalto("lei", "6404", "1976")


# ---------------- contra o Planalto real ----------------

@pytest.mark.live
async def test_live_clt_art_2_grupo_economico():
    d = json.loads(await S.legislacao_artigo(artigo="2", norma="clt"))
    assert "Considera-se empregador" in d["texto"] and "grupo econômico" in d["texto"]
    assert d["parte"] == "CONSOLIDAÇÃO DAS LEIS DO TRABALHO"
    e = json.loads(await S.legislacao_artigo(artigo="2", norma="Consolidação das Leis do Trabalho", com_alteracoes=False))
    assert e["texto"] == d["texto"]


@pytest.mark.live
async def test_live_dl_2398_art_3():
    d = json.loads(await S.legislacao_artigo(artigo="3", norma="Decreto-Lei 2.398/1987"))
    assert "1965-1988/del2398" in d["fonte"] and "laudêmio" in d["texto"]


@pytest.mark.live
async def test_live_dl_25_de_1966_nao_e_o_de_1937():
    url, texto = await F.texto_planalto("decreto-lei", "25", "1966")
    assert "1965-1988" in url and F.conferir_cabecalho(texto, "decreto-lei", "25", "1966") is True


@pytest.mark.live
async def test_live_lsa_art_4_a():
    d = json.loads(await S.legislacao_artigo(artigo="4-A", norma="lei das sa", com_alteracoes=False))
    assert "companhia aberta" in d["texto"]


# Esquema dos números (10/12/2026): "texto ou inteiro" (anyOf) é descartado pelo Claude Code,
# que então mandava "1.033" como decimal. O esquema declara texto; inteiro ainda é aceito.

async def test_esquema_declara_texto_nos_numeros():
    from legislacao_mcp import server as S

    for t in await S.server.list_tools():
        props = t.input_schema["properties"]
        for campo in ("artigo", "numero", "ano"):
            if campo in props:
                assert props[campo].get("type") == "string", (t.name, campo, props[campo])
                assert "anyOf" not in props[campo], (t.name, campo)


async def test_inteiro_aceito_e_decimal_recusado_com_instrucao():
    from legislacao_mcp import server as S

    with pytest.raises(Exception, match="decimal"):
        await S.server.call_tool("legislacao_artigo", {"artigo": 1.033, "norma": "código civil"})
    with pytest.raises(Exception, match="decimal"):
        await S.server.call_tool("legislacao_norma", {"tipo": "lei", "numero": 14.13, "ano": 2021})
    assert S._como_texto(1033) == "1033"
    assert S._como_texto("1.033") == "1.033"
