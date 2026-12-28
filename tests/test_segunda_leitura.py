"""Segunda leitura independente das correções, 28/12/2026: cada caso falhava no código anterior, salvo os marcados como
controle. O HTML é mínimo, no formato em que o Planalto escreve; os textos são inventados."""
import datetime
import json
import time

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

M = "[[texto anterior ou revogado: "
L = F.limpar_planalto


def bloco(html, artigo):
    r = F.localizar_artigo(L(html), artigo)
    return r and r["texto"]


# ---------------- marca de texto riscado ----------------

@pytest.mark.parametrize("html,saida", [
    ('<style>.antiga{text-decoration:line-through}</style><p>Prazo de <span class="antiga">90</span> 30 dias.</p>',
     f"Prazo de {M}90]] 30 dias."),
    ('<style>p.antiga span{text-decoration:line-through}</style><p class="antiga"><span>90</span> 30 dias.</p>', f"{M}90]] 30 dias."),
    ('<p><span style="text-decoration:line-through;text-decoration:none">Vale hoje.</span></p>', "Vale hoje."),
    ('<p><s style="text-decoration:none">Vale hoje.</s></p>', "Vale hoje."),
    ('<table><tr><td style="text-decoration:line-through">90 dias<td>30 dias</tr></table>', f"{M}90 dias]] 30 dias"),
    ('<ul><li style="text-decoration:line-through">Antes<li>Agora</ul>', f"{M}Antes]]\nAgora"),
    ("<table><tr><td><s>Antigo</tr></table><p>Atual.</p><p>Também atual.</p>", f"{M}Antigo]]\n\nAtual.\n\nTambém atual."),
])
def test_risco_segue_o_que_o_navegador_mostra(html, saida):
    assert "\n".join(x.strip() for x in L(html).strip().split("\n")) == saida


def test_trecho_oculto_nao_sai_como_texto_e_deixa_aviso():
    t = L('<p>Art. 1º <span style="display:none">É proibido.</span> É permitido.</p>')
    assert "proibido" not in t and "É permitido." in t and F.OCULTO in t


async def test_regra_de_risco_que_nao_se_sabe_aplicar_vira_aviso(monkeypatch):
    t = L('<style>p:nth-child(2){text-decoration:line-through}</style><p>Art. 1º A.</p><p>Art. 2º B.</p>')
    r = await resposta(monkeypatch, t, "1")
    assert r["texto"] == "Art. 1º A." and "aviso_marcacao" in r


def test_cabecalho_da_pagina_sem_fechamento_nao_apaga_o_texto():
    t = L("<html><head><title>Lei</title><p>Revogada pela Lei nº 3.000</p><p>Art. 1º A.</p></html>")
    assert "Revogada pela Lei nº 3.000" in t and "Art. 1º A." in t and "Lei\n" not in t


def test_risco_aninhado_marca_o_trecho_inteiro():
    """Reforço (controle): a asserção antiga aceitava só o fim do trecho dentro da marca."""
    t = L("<p><strike>um <strike>dois</strike> três</strike> quatro</p>").strip()
    assert F._sem_marcas(t) == "um dois três quatro" and F._so_vigente(t).strip() == "quatro"


# ---------------- recorte dos artigos ----------------

ASPAS = "<p>Art. 5º A Lei X passa a vigorar assim:</p><p>“Art. 6º Externa.</p><p>Art. 6º-A Também externa.” (NR)</p>"


def test_segundo_artigo_dentro_das_mesmas_aspas_e_de_outra_lei():
    assert bloco(ASPAS, "6-A") is None and "Também externa" in F.artigo_so_transcrito(L(ASPAS), "6-A")
    assert "Também externa" in bloco(ASPAS, "5")                        # o artigo que introduz a transcrição vem inteiro


def test_acrescimo_sem_aspas_e_de_outra_lei():
    h = ("<p>Art. 2º Acrescente-se à Lei X o seguinte artigo:</p><p>Art. 3º-A Somente na Lei X. (NR)</p>"
         "<p>Art. 3º Disposição final.</p>")
    assert bloco(h, "3-A") is None and bloco(h, "3") == "Art. 3º Disposição final." and "Somente na Lei X" in bloco(h, "2")


def test_origem_duvidosa_do_artigo_e_dita():
    h = "<p>Art. 1º A.</p><p>Art. 2º A Lei X passa a vigorar com o seguinte artigo:</p><p>Art. 40. Novo. (NR)</p><p>Art. 41. Outro.</p>"
    assert "aviso_recorte" in F.localizar_artigo(L(h), "40") and "aviso_recorte" not in F.localizar_artigo(L(h), "1")


def test_aspa_anunciada_e_nunca_fechada_nao_esconde_a_propria_lei():
    """Lei 9.430/1996, art. 4º, e Lei 4.506/1964, art. 14 (controle)."""
    h = '<p>Art. 1º A Lei X passa a vigorar com a seguinte redação:</p><p>"§ 1º Externo.</p>' + "".join(
        f"<p>Art. {n}º Próprio {n}.</p>" for n in range(2, 6)) + '<p>Art. 6º Altera:</p><p>"Fim."</p><p>Art. 7º Próprio 7.</p>'
    assert [bloco(h, str(n)) for n in (2, 5, 7)] == ["Art. 2º Próprio 2.", "Art. 5º Próprio 5.", "Art. 7º Próprio 7."]


def test_remissao_em_comeco_de_linha_nao_corta_o_artigo():
    h = "<p>Art. 6º Aplica-se o<br>Art. 7º da Lei X.<br>§ 1º Exceção do sexto.</p><p>Art. 7º Regra própria.</p>"
    assert "Exceção do sexto" in bloco(h, "6") and bloco(h, "7") == "Art. 7º Regra própria."


def test_marca_parcial_no_cabecalho():
    h = "<p>Art. 1º A.</p><p><s>Art.</s> 2º B.</p><p>Art. 3º C.</p>"
    assert bloco(h, "1") == "Art. 1º A." and bloco(h, "2").endswith("2º B.")
    assert bloco("<p>Art. 6º A.</p><p>Art. <s>7º</s> 8º B.</p>", "7") is None


def test_artigo_novo_na_linha_do_riscado():
    h = "<p><s>Art. 6º Texto anterior.</s> Art. 6º-A Prazo novo.</p><p>Art. 7º Fim.</p>"
    assert bloco(h, "6") == f"{M}Art. 6º Texto anterior.]]" and bloco(h, "6-A") == "Art. 6º-A Prazo novo."


@pytest.mark.parametrize("html,artigo,saida", [
    ("<p>Art. 1.052. Base.</p><p>Art. 1.052-a. Adição.</p><p>Art. 1.053. Fim.</p>", "1052-A", "Art. 1.052-a. Adição."),
    ("<p>Art. 1.052. Base.</p><p>Art. 1.052-a. Adição.</p><p>Art. 1.053. Fim.</p>", "1052", "Art. 1.052. Base."),
    ("<p>Art. 1. 052-A. Regra.</p>", "1", None), ("<p>Art. 1. 052-A. Regra.</p>", "1052-A", "Art. 1. 052-A. Regra."),
    # sem hífen, como na CLT (401A) e nas Leis 8.212/1991 (22A, 22B, 25A) e 8.080/1990 (6ºA)
    ("<p>Art. 22. Base.</p><p>Art. 22A. Agroindústria.</p><p>Art. 23. Fim.</p>", "22", "Art. 22. Base."),
    ("<p>Art. 22. Base.</p><p>Art. 22A. Agroindústria.</p><p>Art. 23. Fim.</p>", "22-A", "Art. 22A. Agroindústria."),
    ("<p>Art. 6º Base.</p><p>Art. 6ºA. Instâncias.</p>", "6-A", "Art. 6ºA. Instâncias."),
    ("<p>Art. 103. A.</p><p>Art. 104.A companhia responde.</p>", "104", "Art. 104.A companhia responde."),     # controle
])
def test_letra_e_milhar(html, artigo, saida):
    assert bloco(html, artigo) == saida


def test_faixas_revogadas():
    h = ("<p>Art. 6º Regra.</p><p>Arts. 6º-A a 6º-C. (Revogados pela Lei nº 9, de 2020)</p><p>Art. 7º A.</p>"
         "<p>Arts. 8º e 9º (Revogados pela Lei nº 9, de 2020)</p><p>Art. 10. De 2029 a 2032, vale.</p>")
    assert bloco(h, "6") == "Art. 6º Regra." and bloco(h, "7") == "Art. 7º A."
    assert bloco(h, "6-B").startswith("Arts. 6º-A a 6º-C") and bloco(h, "9").startswith("Arts. 8º e 9º")
    assert bloco(h, "6-D") is None and bloco(h, "10") == "Art. 10. De 2029 a 2032, vale."


def test_faixa_dentro_de_transcricao_nao_e_da_propria_lei():
    h = "<p>Art. 2º Altera a Lei X:</p><p>“Art. 50. A.</p><p>Arts. 52 a 58. (Revogados)</p><p>Fim.” (NR)</p><p>Art. 3º B.</p>"
    assert bloco(h, "55") is None and "Arts. 52 a 58" in F.artigo_so_transcrito(L(h), "55")


@pytest.mark.parametrize("titulo", ["ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS", "ANEXO"])
def test_parte_nova_sem_art_2_proprio(titulo):
    """Sem linha que valha por art. 2º na parte nova: antes, a faixa "Arts. 2º a 3º" do exemplo já satisfazia a regra geral."""
    h = f"<p>Art. 1º A.</p><p>Art. 2º B.</p><p>{titulo}</p><p>Art. 1º C.</p>" + ("<p>Art. 3º D.</p>" if titulo != "ANEXO" else "")
    assert [bloco(h, "1"), F.localizar_artigo(L(h), "1", "anexo")["texto"]] == ["Art. 1º A.", "Art. 1º C."]
    assert bloco(h, "2") == "Art. 2º B." and len(F.partes(L(h.replace(titulo, "Seção I")))) == 1


async def test_ultimo_artigo_nao_traz_assinatura_nem_anexo(monkeypatch):
    t = L("<p>Art. 1º A.</p><p>Art. 2º Entra em vigor.</p><p>Brasília, 1 de maio de 2026.</p><p>ANEXO I</p><p>Limite de 10 dias.</p>")
    r = await resposta(monkeypatch, t, "2")
    assert r["texto"] == "Art. 2º Entra em vigor." and "aviso_anexo" in r
    assert "aviso_anexo" not in await resposta(monkeypatch, t, "1")


def test_leitura_de_pagina_grande_nao_trava():
    t0 = time.perf_counter()
    F._abertura_de_artigos("Art. 1º Altera:\n“Texto”" + "." * 1500 + "X\nArt. 2º Fim.")
    F._abertura_de_artigos("\n".join(f"Art. {i * 2}. A" for i in range(1, 6001)))
    assert time.perf_counter() - t0 < 1                                 # antes, o pontilhado sozinho passava de 4 s


# ---------------- número pedido ----------------

@pytest.mark.parametrize("pedido", ["5º II", "1.2", "1 2", "5º A", "10.33", "1.0333"])
def test_pedido_ambiguo_vira_instrucao(pedido):
    with pytest.raises(F.ErroLegislacao, match="Não reconheci"):
        F.numero_do_artigo(pedido)


@pytest.mark.parametrize("pedido,saida", [("50A", "50-A"), ("1078-a", "1078-A"), ("5o-A", "5-A"), ("1082-", "1082")])
def test_pedido_claro_continua_aceito(pedido, saida):                   # controle
    assert F.numero_do_artigo(pedido) == saida


# ---------------- situação da norma no alto da página ----------------

@pytest.mark.parametrize("html", ["<p>Revogada pela Lei<br>nº 3.000, de 2021</p>", "<p>Revogada pela Lei nº 3.000,<br>de 2021</p>"])
def test_nota_de_revogacao_partida_em_duas_linhas(html):
    assert F.situacao_no_topo(L(html + "<p>Art. 1º A.</p>")) == "Revogada pela Lei nº 3.000, de 2021"


async def test_revogacao_de_dispositivo_na_ementa_nao_e_da_norma(monkeypatch):
    r = await resposta(monkeypatch, "Restabelece o art. 8º, revogado pela Lei nº 3.000, de 2021.\n\nArt. 1º Fica.", "1")
    assert "aviso_norma" not in r and "aviso_mencao_no_topo" in r


# ---------------- cruzamento com o Senado ----------------

def vide(norma, data, *itens):
    return {"nomeNormaPosterior": norma, "datAssinatura": data, "comentario": "x",
            "itens": {"item": [{"dispositivo": d, "comentario": c} for d, c in itens]}}


def faltam(html, *vides):
    return [x["norma"][:13] for x in F.nao_incorporadas(F.alteracoes({"vides": {"vide": list(vides)}}, "392", maximo=None), L(html), 2024)]


LEI = vide("Lei nº 15.371 de 31/03/2026", "31/03/2026", ("Art. 392, caput", "Alteração"))


@pytest.mark.parametrize("html", ["<p>Art. 392. Multa de R$ 15.371,00.</p>", "<p>Art. 392. Antigo. <s>(Redação dada pela Lei nº 15.371, de 2026)</s></p>",
                                  "<p>Art. 392. Antigo. (Vide Lei nº 15.371, de 2026)</p>",
                                  "<p>Art. 392. Antigo. (Redação dada pelo Decreto nº 15.371, de 2026)</p>"])
def test_so_a_nota_de_alteracao_vigente_prova_a_incorporacao(html):
    assert faltam(html, LEI) == ["Lei nº 15.371"]


def test_numero_sem_ponto_e_o_mesmo_numero():
    h = "<p>Art. 392. Novo. (Redação dada pela Lei nº 15.371, de 2026)</p>"
    assert faltam(h, vide("Lei nº 15371 de 31/03/2026", "31/03/2026", ("Art. 392, caput", "Alteração"))) == []


def test_nota_em_outro_paragrafo_nao_basta():
    h = "<p>Art. 392. A.</p><p>§ 1º Antigo.</p><p>§ 10. Novo. (Redação dada pela Lei nº 15.400, de 2026)</p>"
    assert faltam(h, vide("Lei nº 15.371 de 31/03/2026", "31/03/2026", ("Art. 392, § 1", "Alteração")),
                  vide("Lei nº 15.400 de 01/06/2026", "01/06/2026", ("Art. 392, § 10", "Alteração"))) == ["Lei nº 15.371"]


def test_regulamento_posterior_nao_substitui_a_alteracao():
    h = "<p>Art. 392. Antigo. (Regulamentado pelo Decreto nº 12.345, de 2026)</p>"
    assert faltam(h, LEI, vide("Decreto nº 12.345 de 01/06/2026", "01/06/2026", ("Art. 392, caput", "Regulamentação"))) == ["Lei nº 15.371"]


def test_dispositivo_ja_riscado_nao_gera_alarme():
    """Código Civil, art. 757, e LC 214/2025, art. 361: a nota da lei fica no caput, e o parágrafo só aparece riscado."""
    h = "<p><s>Art. 392. A.</s> (Revogado pela Lei nº 15.040, de 2024)</p><p><s>Parágrafo único. B.</s></p>"
    lei = vide("Lei nº 15.040 de 09/12/2024", "09/12/2024", ("Art. 392, caput", "Revogação"), ("Art. 392, Parágrafo Único", "Revogação"))
    assert faltam(h, lei) == []
    assert faltam(h.replace("<s>Par", "Par").replace("B.</s>", "B."), lei) == ["Lei nº 15.040"]          # as mesmas palavras, sem o risco


async def test_mudanca_depois_do_trigesimo_dispositivo(monkeypatch):
    itens = [(f"Art. 1, § {i}", "Regulamentação") for i in range(1, 31)] + [("Art. 1, § 31", "Alteração")]
    r = await resposta(monkeypatch, "Art. 1º Antigo.", "1", {"vides": {"vide": [vide("Lei nº 15.371 de 31/03/2026", "31/03/2026", *itens)]}})
    assert "§ 31" in r["aviso_alteracao_nao_incorporada"]
    assert len(r["alteracoes_no_artigo_segundo_o_senado"][0]["dispositivos"]) == 30


# ---------------- resposta ----------------

@pytest.fixture(autouse=True)
def relogio(monkeypatch):
    """O corte de dois anos do cruzamento depende do dia: sem isto, estes testes venceriam em 2029."""
    monkeypatch.setattr(F, "hoje", lambda: datetime.date(2026, 12, 28))


async def resposta(monkeypatch, texto, artigo, ficha=None, **k):
    async def _texto(*x):
        return "https://planalto/x.htm", texto

    async def _ficha(*x):
        return ficha or {}
    monkeypatch.setattr(F, "texto_planalto", _texto)
    monkeypatch.setattr(F, "ficha", _ficha)
    return json.loads(await S.legislacao_artigo(artigo=artigo, norma="Lei 2.000/2000", **k))


@pytest.mark.parametrize("nota,avisa", [("(VIGÊNCIA)", True), ("(produção de efeitos)", True), ("Vigência", True),
                                        ("Vigência é o período de validade.", False)])
async def test_nota_de_vigencia_em_qualquer_caixa(monkeypatch, nota, avisa):
    r = await resposta(monkeypatch, L(f"<p>Art. 1º 30 dias. {nota}</p>"), "1")
    assert ("aviso_vigencia" in r) is avisa


async def test_sem_consulta_ao_senado_a_resposta_diz_o_que_nao_conferiu(monkeypatch):
    r = await resposta(monkeypatch, "Art. 1º A.", "1", com_alteracoes=False)
    assert "não se conferiu no Senado se a norma inteira" in r["alteracoes_no_artigo_segundo_o_senado"]


async def test_corte_do_texto_nao_muda_os_avisos_nem_parte_a_marca(monkeypatch):
    t = f"Art. 1º {M}" + "a " * 60000 + "]] Novo. (Redação dada pela Lei nº 15.371, de 2026) (Vigência)\nArt. 2º B."
    lei = vide("Lei nº 15.371 de 31/03/2026", "31/03/2026", ("Art. 1, caput", "Alteração"))
    r = await resposta(monkeypatch, t, "1", {"vides": {"vide": [lei]}})
    assert "aviso_vigencia" in r and "aviso_alteracao_nao_incorporada" not in r
    sem_nota = await resposta(monkeypatch, t.replace("(Redação dada pela Lei nº 15.371, de 2026) ", ""), "1", {"vides": {"vide": [lei]}})
    assert "aviso_alteracao_nao_incorporada" in sem_nota
    assert r["texto"].count("[[") == r["texto"].count("]]") and "cortado" in r["texto"]


async def test_data_e_a_do_texto_lido_mesmo_se_o_guardado_mudar(monkeypatch, tmp_path):
    monkeypatch.setattr(F, "CACHE", tmp_path)
    txt, meta = F._caminho_cache("lei:2000:2020", ".txt"), F._caminho_cache("lei:2000:2020", ".json")
    ontem = time.strftime("%Y-%m-%d", time.localtime(time.time() - 24 * 3600))
    txt.write_text("LEI Nº 2.000, DE 1 DE MAIO DE 2020\nArt. 1º Antes.", encoding="utf-8")
    meta.write_text(json.dumps({"url": "https://planalto/x.htm", "baixado_em": ontem}))

    async def _ficha(*x):                                               # outro processo baixa a página durante a espera
        txt.write_text("LEI Nº 2.000, DE 1 DE MAIO DE 2020\nArt. 1º Depois.", encoding="utf-8")
        meta.write_text(json.dumps({"url": "https://planalto/x.htm", "baixado_em": time.strftime("%Y-%m-%d")}))
        return {}
    monkeypatch.setattr(F, "ficha", _ficha)
    r = json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2020"))
    assert r["texto"] == "Art. 1º Antes." and r["consultado_em"] == ontem


def test_identificacao_nao_traz_nome_proprio():
    assert F.UA == "Mozilla/5.0 (Macintosh) legislacao-mcp/0.1"
