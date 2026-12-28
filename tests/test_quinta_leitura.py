"""Leituras independentes de 28/12/2026 (a segunda rodada do dia). Cada caso falhava no código anterior, salvo os marcados
como controle. Onde se diz "página real", o trecho é do texto publicado no Planalto; os demais são inventados."""
import codecs
import datetime
import json
import time

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

M = "[[texto anterior ou revogado: "
L = F.limpar_planalto


@pytest.fixture(autouse=True)
def relogio(monkeypatch):
    monkeypatch.setattr(F, "hoje", lambda: datetime.date(2026, 12, 28), raising=False)


def bloco(html, artigo, **k):
    r = F.localizar_artigo(L(html), artigo, **k)
    return r and r["texto"]


async def resposta(monkeypatch, html, artigo, *vides, erro=None, **k):
    async def _texto(*x):
        return "https://planalto/x.htm", L(html)

    async def _ficha(*x):
        if erro:
            raise F.ErroLegislacao(erro)
        return {"vides": {"vide": list(vides)}}
    monkeypatch.setattr(F, "texto_planalto", _texto)
    monkeypatch.setattr(F, "ficha", _ficha)
    return json.loads(await S.legislacao_artigo(artigo=artigo, norma="Lei 2.000/2000", **k))


def vide(*itens, norma="Lei nº 9 de 01/02/2026", data="01/02/2026"):
    return {"nomeNormaPosterior": norma, "datAssinatura": data, "comentario": "x",
            "itens": {"item": [{"dispositivo": d, "comentario": c} for d, c in itens]}}


# ---------------- numeração e recorte ----------------

@pytest.mark.parametrize("html,artigo,saida", [
    ("<p>Art. 22. Base.</p><p>Art. 22A Prazo novo.</p>", "22", "Art. 22. Base."),
    ("<p>Art. 22. Base.</p><p>Art. 22A Prazo novo.</p>", "22-A", "Art. 22A Prazo novo."),
    ("<p>Art. 2º Base.</p><p>Art. 2ºB Regra.</p>", "2-B", "Art. 2ºB Regra."),
    ("<p>Art. 103. X.</p><p>Art. 104A companhia responde.</p>", "104", "Art. 104A companhia responde."),        # controle
    ("<p>Art. 103. X.</p><p>Art. 104.A companhia responde.</p>", "104", "Art. 104.A companhia responde."),      # LSA (controle)
    ("<p>Art. 1.º Base.</p><p>Art. 1.º-A Nova.</p>", "1", "Art. 1.º Base."),
    ("<p>Art. 1.º Base.</p><p>Art. 1.º-A Nova.</p>", "1-A", "Art. 1.º-A Nova."),
    ("<p>Art. 10-A. Base.</p><p>Art. 10-A2. Outro.</p><p>Art. 100. Fim.</p>", "10-A", "Art. 10-A. Base."),
    ("<p>Art. 6º A.</p><p><s>Art. 7º</s> 8º Prazo atual.</p>", "8", f"{M}Art. 7º]] 8º Prazo atual."),
    ("<p>Art. 6º A.</p><p><s>Art. 7º</s> 8º Prazo atual.</p>", "7", None),
    ("<p><s>Art. 217.</s> (Revogado pela Lei Complementar nº 227, de 2026)</p>", "217",                         # LC 214 (controle)
     f"{M}Art. 217.]] (Revogado pela Lei Complementar nº 227, de 2026)"),
])
def test_rotulo_do_artigo(html, artigo, saida):
    assert bloco(html, artigo) == saida


def test_remissao_depois_de_quebra_com_ponto_e_letra():
    h = "<p>Art. 22. Aplica-se o<br>Art. 22-A. da Lei X.<br>§ 1º Exceção.</p><p>Art. 23. Fim.</p>"
    assert "Exceção" in bloco(h, "22") and bloco(h, "22-A") is None
    # página real, Constituição (controle): o "e" depois do ponto não é remissão
    assert bloco("<p>Art. 117. e Parágrafo único. (Revogados pela Emenda Constitucional nº 24, de 1999)</p>", "117")


@pytest.mark.parametrize("linha,artigo", [
    ("Art. 561. e Art. 562. (Revogado pela Lei nº 8.658, de 26.5.1993)", "562"),                      # página real, CPP
    ("Art. 556. a Art. 560 (Revogado pela Lei nº 8.658, de 26.5.1993)", "558"),                       # página real, CPP
    ("Art. 144. a Art. 147. (Revogado pela Medida Provisória nº 2.187-13, de 2001)", "146"),          # página real, Lei 8.213
    ("Arts. 22A a 22C. (Revogados pela Lei nº 9, de 2020)", "22-B")])
def test_faixa_revogada_alcanca_o_artigo_do_meio(linha, artigo):
    assert bloco(f"<p>{linha}</p><p>LIVRO III</p>", artigo) == linha


async def test_faixa_revogada_depois_do_artigo_individual_vira_aviso(monkeypatch):
    h = "<p>Art. 52. Prazo de 90 dias.</p><p>Arts. 52 a 58 (Revogados pela Lei nº 9, de 2020)</p><p>Art. 59. B.</p>"
    r = await resposta(monkeypatch, h, "52")
    assert r["texto"] == "Art. 52. Prazo de 90 dias." and "Arts. 52 a 58" in r["aviso_revogacao_em_conjunto"]
    assert "aviso_revogacao_em_conjunto" not in await resposta(monkeypatch, h, "59")


def test_aspa_que_fecha_sozinha_na_linha():
    h = ("<p>Art. 1º A Lei X passa a vigorar com a seguinte redação:</p><p>“Art. 40. Externa.</p><p>”</p>"
         "<p>Art. 2º Própria.</p><p>Art. 3º Altera: “um termo”.</p>")
    t = L(h)
    inicio, fim, anunciada = F._transcricoes(t)[0][0]
    assert anunciada and t[inicio:fim] == "“Art. 40. Externa.\n\n”"


def test_transcricao_com_a_mesma_numeracao_da_lei_deixa_duvida_dita():
    h = ("<p>Art. 5º A Lei X passa a vigorar com a seguinte redação:</p><p>“Art. 5º Externa.</p><p>Art. 6º Externa também.</p>"
         "<p>Art. 7º Ainda externa.” (NR)</p>")
    assert all("aviso_recorte" in F.localizar_artigo(L(h), n) for n in ("6", "7"))
    assert "aviso_recorte" not in F.localizar_artigo(L(h + "<p>Art. 6º Própria.</p>"), "6")


def test_artigo_proprio_dentro_de_aspa_esquecida_nao_ganha_duvida():
    """Página real, Emenda Constitucional 115/2022, arts. 1º e 2º (controle)."""
    h = ('<p>Art. 1º O caput do art. 5º passa a vigorar acrescido do seguinte inciso LXXIX:</p><p>"Art. 5º ......</p><p>...... (NR)</p>'
         '<p>Art. 2º O caput do art. 21 passa a vigorar acrescido do seguinte inciso XXVI:</p><p>"Art. 21. ....</p><p>XXVI - X." (NR)</p>'
         "<p>Art. 3º Esta Emenda entra em vigor na data de sua publicação.</p>")
    assert "aviso_recorte" not in F.localizar_artigo(L(h), "2")


def test_duvida_segue_nos_artigos_seguintes_ate_a_numeracao_voltar():
    h = ("<p>Art. 1º A.</p><p>Art. 2º A Lei X passa a vigorar com o seguinte artigo:</p><p>Art. 40. Novo. (NR)</p>"
         "<p>Art. 41. Outra. (NR)</p>")
    assert all("aviso_recorte" in F.localizar_artigo(L(h), n) for n in ("40", "41"))


ADCT = ("<p>Art. 1º P1.</p><p>Art. 2º P2.</p><p>ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS</p><p>Art. 1º-A T1.</p>"
        "<p>Art. 2º T2.</p>")


async def test_anexo_que_nao_existe_nao_vira_o_texto_principal(monkeypatch):
    assert bloco(ADCT, "2", parte="anexo") == "Art. 2º T2."
    r = await resposta(monkeypatch, "<p>Art. 1º P1.</p>", "1", parte="anexo")
    assert "texto" not in r and "numeração só" in r["erro"]
    assert (await resposta(monkeypatch, "<p>Art. 1º P1.</p>", "1", parte="ato"))["texto"] == "Art. 1º P1."


def test_artigo_de_modelo_anexo_nao_passa_por_artigo_da_lei():
    h = "<p>Art. 1º A.</p><p>Art. 2º B.</p><p>Brasília, 1 de maio de 2026.</p><p>ANEXO I</p><p>MODELO</p><p>Art. 50. Do modelo.</p>"
    r = F.localizar_artigo(L(h), "50")
    assert r["parte"] == "ANEXO I" and "aviso_parte" in r and bloco(h, "2") == "Art. 2º B."
    # página real, LC 227/2026 (controle): "ANEXO XXI", transcrito, vem antes dos arts. 175 a 182 da própria lei
    assert len(F.partes(L("<p>Art. 174. Altera:</p><p>ANEXO XXI</p><p>Art. 175. C.</p><p>Art. 176. D.</p>"))) == 1


def test_anexo_citado_em_comeco_de_linha_nao_corta_o_artigo():
    assert bloco("<p>Art. 2º Aplica-se o<br>Anexo I desta Lei.<br>§ 1º Exceção.</p>", "2").endswith("§ 1º Exceção.")
    assert bloco("<p>Art. 2º Fim.</p><p>Anexo I</p><p>Tabela.</p>", "2") == "Art. 2º Fim."                     # controle


# ---------------- estilo, oculto e codificação: cada saída foi conferida no Chrome ----------------

@pytest.mark.parametrize("html,saida", [
    ("<style>tbody td{text-decoration:line-through}</style><table><tr><td>90</td></tr></table>", f"{M}90]]"),
    ("<style>.x > div span{text-decoration:line-through}</style><section class=x><div><div><span>90</span></div></div></section>", f"{M}90]]"),
    ("<style>p{text-decoration:line-through ! important}</style><p style='text-decoration:none'>90</p>", f"{M}90]]"),
    ("<p>A</p><template><p>Art. 2º Inerte</p></template>", "A"),
    ("<style>.antiga b{text-decoration:line-through}</style><p class=antiga><b>Velho</p><p>Novo</b></p>", f"{M}Velho]]\n\nNovo"),
    ("<style>.antiga b{text-decoration:line-through}</style><p><b>Novo</p><p class=antiga>Velho</b></p>", f"Novo\n\n{M}Velho]]"),
    ("<p><del style='text-decoration:normal'>90</del> 30</p>", f"{M}90]] 30"),
    ("<p><span style='text-decoration:line-through'>90 <span style='display:inline-block'>30</span></span></p>", f"{M}90]] 30"),
    ("<!doctype html><style>.antiga{text-decoration:line-through}</style><p class=Antiga>Atual</p>", "Atual"),
    ("<style>.antiga{text-decoration:line-through}</style><p class=Antiga>Velho</p>", f"{M}Velho]]"),           # controle
    ("<p><s>a</p><table><tr><td>dentro</td></tr></table><p>fora</s> x</p>", f"{M}a]]\n\ndentro\n\n{M}fora]] x"),
])
def test_marca_igual_a_do_navegador(html, saida):
    assert "\n".join(x.strip() for x in L(html).strip().split("\n")) == saida


@pytest.mark.parametrize("cabeca,avisa", [
    ('<link rel="stylesheet" href="nova.css">', True), ("<style>@import url(outra.css);</style>", True),
    ("<style>p:nth-child(2){display:none}</style>", True),
    ('<link rel="stylesheet" href="https://exemplo.test/leis.css">', True),
    # as folhas que as páginas reais usam, lidas uma a uma (controle)
    ('<link href="http://www.planalto.gov.br/ccivil_03/css/header.css" rel="stylesheet">', False),
    ('<link rel="stylesheet" href="../integracao/fontawesome/css/all.min.css" >', False),
    ('<link rel="stylesheet" media="print" href="nova.css">', False)])
async def test_folha_que_nao_se_leu_ou_nao_se_entendeu_e_dita(monkeypatch, cabeca, avisa):
    r = await resposta(monkeypatch, cabeca + "<p>Art. 1º A.</p>", "1")
    assert ("aviso_marcacao" in r) is avisa and r["texto"] == "Art. 1º A."


def test_bytes_de_outra_codificacao_no_meio_da_pagina():
    texto = "<p>Art. 2º-B Novo.</p><p>§ 1º Regra.</p>"
    assert F._decodificar(texto.encode() + b"<p>x \x96 y</p>") == texto + "<p>x – y</p>"
    assert F._decodificar((texto + "–").encode("windows-1252")) == texto + "–"                               # controle
    assert F._decodificar(codecs.BOM_UTF8 + texto.encode()) == texto


# ---------------- cruzamento com o Senado ----------------

@pytest.mark.parametrize("html,item,avisa", [
    # a nota do § 1º nada diz do inciso II
    ("<p>Art. 3º R.</p><p>§ 1º Novo. (Redação dada pela Lei nº 9, de 2026)</p><p>II. Antigo.</p>", ("Art. 3, § 1, Inciso 2", "Alteração"), True),
    ("<p>Art. 3º Mantém-se (Lei nº 9, de 2026, art. 4º).</p>", ("Art. 3, caput", "Alteração"), True),
    ("<p>Art. 3º Novo. (Lei nº 9, de 2026)</p>", ("Art. 3, caput", "Alteração"), False),                       # controle
    ("<p>Art. 3º A.</p><p>§ 1º É de 5%.</p>", ("Art. 3, § 1", "Revogação"), True),
    ("<p>Art. 3º A.</p><p>§ 1º É VEDADO.</p>", ("Art. 3, § 1", "Revogação"), True),
    # página real, CLT, art. 401: "§ 1º - A penalidade" é o § 1º, e não o § 1º-A
    ("<p>Art. 3º A.</p><p>§ 1º - A penalidade será sempre aplicada no grau máximo</p>", ("Art. 3, § 1", "Revogação"), True),
    ("<p>Art. 3º A.</p><p>§ 1º-A. Regra nova.</p>", ("Art. 3, § 1", "Revogação"), False),                       # controle
    # página real, CLT, art. 625-A: o parágrafo começa no meio da linha
    ("<p>Art. 3º Regra geral. Parágrafo único. As comissões continuam.</p>", ("Art. 3, Parágrafo Único", "Revogação"), True),
    ("<p>Art. 3º R.</p><p>§ 3º Novo. (Redação dada pela Lei nº 9, de 2026)</p>", ("Art. 3, §§ 1 e 2", "Alteração"), True),
    ("<p>Art. 3º R.</p><p>II. Novo. (Redação dada pela Lei nº 9, de 2026)</p>", ("Art. 3, Inciso II", "Alteração"), False),
    ("<p>Art. 3º R.</p><p>§ 4º Novo. (Redação dada pela Lei nº 9, de 2026)</p>", ("Art. 3, § 4, apenas o Caput ", "Alteração"), False),
])
async def test_so_a_nota_do_proprio_dispositivo_cala_o_aviso(monkeypatch, html, item, avisa):
    assert ("aviso_alteracao_nao_incorporada" in await resposta(monkeypatch, html, "3", vide(item))) is avisa


def test_alineas_que_voltam_depois_dos_incisos():
    """Página real, CLT, art. 652 (controle do caminho): a alínea b vem depois dos incisos da alínea a."""
    h = "<p>Art. 652. Compete:</p><p>a) julgar:</p><p>I - um;</p><p>II - dois;</p><p>b) processar;</p><p>f) decidir.</p>"
    assert [c for c, linha, _ in F._dispositivos_do_bloco(L(h)) if "processar" in linha] == [("caput", "ab")]


async def test_alteracao_do_artigo_com_letra_nao_vai_para_o_artigo_base(monkeypatch):
    h, v = "<p>Art. 22. Base.</p><p>Art. 22A. Adição.</p>", vide(("Art. 22A, caput", "Alteração"))
    assert "aviso_alteracao_nao_incorporada" not in await resposta(monkeypatch, h, "22", v)
    assert "aviso_alteracao_nao_incorporada" in await resposta(monkeypatch, h, "22-A", v)
    assert F.alteracoes({"vides": {"vide": [vide(("Art. 100", "Alteração"), ("Art. 10-A", "Alteração"))]}}, "10") == []   # controle


async def test_redacao_que_ainda_nao_vale_nao_supera_a_que_ja_vale(monkeypatch):
    vs = (vide(("Art. 3, caput", "Alteração"), norma="Lei nº 8 de 01/02/2026"),
          vide(("Art. 3, caput", "Alteração"), norma="Lei nº 9 de 01/06/2026", data="01/06/2026"))
    h = "<p>Art. 3º Novo. (Redação dada pela Lei nº 9, de 2026){}</p>"
    r = await resposta(monkeypatch, h.format(" (Vigência em 2028)"), "3", *vs)
    assert "Lei nº 8" in r["aviso_alteracao_nao_incorporada"]
    assert "aviso_alteracao_nao_incorporada" not in await resposta(monkeypatch, h.format(""), "3", *vs)      # controle


async def test_registro_repetido_do_senado_aparece_uma_vez(monkeypatch):
    v = vide(("Art. 3, caput", "Alteração"), ("Art. 3, caput", "Alteração"))
    r = await resposta(monkeypatch, "<p>Art. 3º Antigo.</p>", "3", v, v)
    assert r["aviso_alteracao_nao_incorporada"].count("Lei nº 9") == r["aviso_alteracao_nao_incorporada"].count("caput") == 1


# ---------------- vigência ----------------

@pytest.mark.parametrize("nota,avisa", [
    ("Vigência a partir de 1º de janeiro de 2028.", True), ("(P rodução de efeitos)", True), ("(Produçã o de efeitos)", True),
    ("Vigência da Legislação Tributária", False), ("A vigência em 2028 depende de lei.", False)])                # controles (CTN)
def test_nota_de_vigencia_com_data(nota, avisa):
    assert F.nota_de_vigencia(L(f"<p>Art. 1º 30 dias.</p><p>{nota}</p>")) is avisa


@pytest.mark.parametrize("clausula,avisa", [
    # páginas reais: MP 1.399/2026, art. 19; LC 238/2026, art. 10; Lei 9.249/1995, art. 35
    ("Esta Medida Provisória entra em vigor na data de sua publicação, produzindo efeitos a partir de 2 de fevereiro de 2027.", True),
    ("Esta Lei Complementar entra em vigor na data de sua publicação e produz efeitos a partir de:</p><p>I - 1º de janeiro de 2028.", True),
    ("Esta Lei entra em vigor na data de sua publicação, produzindo efeitos a partir de 1º de janeiro de 1996.", False),
    ("Esta Lei entra em vigor na data de sua publicação.", False),
    ("Esta Lei entra em vigor após decorridos 180 (cento e oitenta) dias de sua publicação oficial.", True),
    ("Esta Lei entra em vigor no primeiro dia do quarto mês subsequente ao de sua publicação.", True)])
async def test_vigencia_da_norma_alcanca_todo_artigo(monkeypatch, clausula, avisa):
    h = f"<p>LEI Nº 2.000, DE 1º DE DEZEMBRO DE 2026</p><p>Art. 1º É proibido.</p><p>Art. 2º {clausula}</p>"
    assert ("aviso_vigencia_da_norma" in await resposta(monkeypatch, h, "1")) is avisa


async def test_prazo_ja_corrido_e_clausula_transcrita_nao_avisam(monkeypatch):
    """Controle: lei antiga com vacância, e a cláusula de outra lei dentro de aspas."""
    h = ("<p>LEI Nº 2.000, DE 10 DE JANEIRO DE 2002</p><p>Art. 1º Altera:</p><p>“Art. 9º Esta Lei entra em vigor em 2030.” (NR)</p>"
         "<p>Art. 2º Este Código entrará em vigor 1 (um) ano após a sua publicação.</p>")
    assert "aviso_vigencia_da_norma" not in await resposta(monkeypatch, h, "2")


def test_prazo_sem_data_legivel_no_titulo_conta_do_ano_pedido():
    t = "Título sem data\nArt. 1º A.\nArt. 2º Esta Lei entra em vigor após decorridos 180 dias de sua publicação."
    assert F.vigencia_por_vir(t, "2026") and not F.vigencia_por_vir(t, "2002")


async def test_nota_de_revogacao_em_minuscula_sozinha_no_alto(monkeypatch):
    r = await resposta(monkeypatch, "<p>revogada pela Lei nº 9, de 2026</p><p>Art. 1º Prazo.</p>", "1")
    assert "norma inteira" in r["aviso_norma"]
    r = await resposta(monkeypatch, "<p>Restabelece o art. 8º,<br>revogado pela Lei nº 9, de 2026.</p><p>Art. 1º A.</p>", "1")
    assert "aviso_norma" not in r and "aviso_mencao_no_topo" in r                                           # controle


# ---------------- resposta ----------------

@pytest.mark.parametrize("html,transcrito", [("<p>Art. 1º R.</p>", False), ("<p>Art. 1º Altera:</p><p>“Art. 99. X.” (NR)</p>", True)])
async def test_senado_fora_do_ar_tambem_se_diz_quando_o_artigo_nao_aparece(monkeypatch, html, transcrito):
    r = await resposta(monkeypatch, "<p>Revogada pela Lei nº 9, de 2026</p>" + html, "99", erro="Senado indisponível.")
    assert "erro" in r and "indisponível" in r["alteracoes_no_artigo_segundo_o_senado"] and "aviso_norma" in r
    assert ("trecho_de_outra_lei" in r) is transcrito


async def test_lista_vazia_do_senado_se_pergunta_de_novo(monkeypatch):
    """Visto em 28/12/2026: lista vazia para o Código Civil, que voltava a aparecer com a versão do serviço no pedido."""
    pedidos = []

    async def _senado(caminho, params=None):
        pedidos.append(params)
        if params is None:
            return {"DetalheDocumento": {"documentos": {"documento": {"id": "1", "normaNome": "Lei nº 10.406"}}}}
        cheia = {"documento": [{"id": "1", "norma": "LEI-10406-2002-01-10"}]}
        return {"ListaDocumento": {"documentos": cheia if "v" in params and params["numero"] == "10406" else ""}}
    monkeypatch.setattr(F, "senado", _senado)
    assert (await F.ficha("lei", "10406", "2002"))["normaNome"] == "Lei nº 10.406" and len(pedidos) == 3
    with pytest.raises(F.ErroLegislacao, match="sem registro.*pode ter falhado"):
        await F.ficha("lei", "99999", "2002")


async def test_data_so_vale_para_o_texto_a_que_pertence(monkeypatch, tmp_path):
    """Outro processo troca os dois arquivos: a data nova não pode sair com o texto antigo, e a falta dela é explicada."""
    monkeypatch.setattr(F, "CACHE", tmp_path)
    antes, depois = (f"LEI Nº 2.000, DE 1 DE MAIO DE 2020\nArt. 1º {x}." for x in ("Antes", "Depois"))
    txt, meta = F._caminho_cache("lei:2000:2020", ".txt"), F._caminho_cache("lei:2000:2020", ".json")
    txt.write_text(antes, encoding="utf-8")
    meta.write_text(json.dumps({"url": "u", "baixado_em": "2026-12-28", "texto_sha1": F._resumo(depois)}))
    assert F.data_da_consulta("lei", "2000", "2020", antes) is None

    async def _ficha(*x):
        return {}
    monkeypatch.setattr(F, "ficha", _ficha)
    r = json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2020"))
    assert r["consultado_em"] is None and "repita a consulta" in r["observacao"]


# ---------------- número pedido ----------------

@pytest.mark.parametrize("pedido", ["337O", "art. 337O", "22OA", "337o", "5 OAB", "5º - CF", "5º - II", "5-II", "0", "0.000", "10km", "22-A-A",
                                    "10 bis", "art. 22 A"])
def test_pedido_que_pode_ser_outro_artigo_e_recusado(pedido):
    with pytest.raises(F.ErroLegislacao, match="Não reconheci.*337-O"):
        F.numero_do_artigo(pedido)


def test_artigo_unico_tem_instrucao_propria():
    with pytest.raises(F.ErroLegislacao, match="artigo único se lê na fonte"):
        F.numero_do_artigo("artigo único")


@pytest.mark.parametrize("pedido,saida", [
    ("1.º", "1"), ("art. 5.º", "5"), ("22\u2014A", "22-A"), ("337-O", "337-O"), ("22-o", "22-O"),
    ("5o", "5"), ("10º", "10"), ("22-AB", "22-AB"), ("22h", "22-H"), ("1. 022", "1022"), ("22 - A", "22-A")])
def test_pedido_claro(pedido, saida):
    assert F.numero_do_artigo(pedido) == saida


# ---------------- tempo ----------------

@pytest.mark.parametrize("leitura", [
    lambda: F._abertura_de_artigos("Art. 1º " + "acrescenta " * 40000 + "fim."),
    lambda: L("<style>p{color:black}</style>" * 5000 + "<p>Art. 1º R.</p>"),
    lambda: L("<p><b><s>x" + "<p>y" * 20000),
    lambda: F.vigencia_por_vir("Art. 1º Esta Lei " + "entra em " * 40000 + "\nArt. 2º Vigência em " + "a " * 40000),
    lambda: F._normas_citadas("(Lei n" + "." * 20000),
    lambda: F.nota_de_vigencia("\n" * 20000 + "Vigência"),
    lambda: F.vigencia_por_vir("Art. 1º Esta Lei entra em vigor " + "30 (" * 20000, "2026"),
    lambda: F.nao_incorporadas(F.alteracoes({"vides": {"vide": [vide(("Art. 1, § 1", "Alteração"))]}}),
                               "Art. 1º " + "A. § 1º B (Lei nº 9 " * 5000, 2024)])
def test_pagina_grande_nao_trava(leitura):
    t0 = time.perf_counter()
    leitura()
    assert time.perf_counter() - t0 < 2
