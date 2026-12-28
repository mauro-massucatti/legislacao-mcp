"""Revisão independente de 28/12/2026: casos em que o conector devolvia texto errado de lei sem avisar.
Em `amostras/` há recortes reais das páginas do Planalto (28/12/2026); os demais casos são escritos à mão."""
import json
import os
from pathlib import Path

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

AMOSTRAS = Path(__file__).parent / "amostras"
M = "[[texto anterior ou revogado: "


# ---------------- texto riscado ----------------

def test_risco_por_css_sai_marcado():
    """LC 123/2006, art. 3º, II: o limite antigo é riscado por estilo, não por <strike>."""
    h = ('<p>Art. 3º Para os efeitos desta Lei:</p>'
         '<p><span style="text-decoration: line-through">II - no caso da empresa de pequeno porte, até R$ 3.600.000,00</span></p>'
         '<p>II - no caso de empresa de pequeno porte, até R$ 4.800.000,<span>0</span><span>0</span></p>')
    linhas = [x for x in F.limpar_planalto(h).split("\n") if x]
    assert linhas[1] == M + "II - no caso da empresa de pequeno porte, até R$ 3.600.000,00]]"
    assert linhas[2] == "II - no caso de empresa de pequeno porte, até R$ 4.800.000,00"


@pytest.mark.parametrize("abre,fecha", [("<strike>", "</strike>"), ("<s>", "</s>"), ("<del>", "</del>"),
                                        ('<div style="text-decoration:line-through">', "</div>")])
def test_risco_de_varios_paragrafos_marca_cada_linha(abre, fecha):
    t = F.limpar_planalto(f"<p>Art. 1º Vale.</p>{abre}<p>Art. 2º Antigo.</p><p>Art. 3º Também antigo.</p>{fecha}<p>Art. 4º Vale.</p>")
    assert F.extrair_artigo(t, "3") == M + "Art. 3º Também antigo.]]"
    assert F.extrair_artigo(t, "4") == "Art. 4º Vale."


def test_risco_aninhado_nao_termina_antes_da_hora():
    t = F.limpar_planalto("<p><strike>um <strike>dois</strike> três</strike> quatro</p>")
    assert "três]]" in t and t.strip().endswith("quatro")


def test_sinal_de_menor_no_texto_nao_some():
    assert "RBT12 <= 180.000" in F.limpar_planalto("<p>se RBT12 <= 180.000, então</p>")


# ---------------- cabeçalho do artigo ----------------

@pytest.mark.parametrize("cabeca", ["Art . 2º", "Art 2º", "Art. . 2º", "Art..2º", "ART. 2º", f"Art. {M}2º"])
def test_cabecalhos_irregulares_do_planalto(cabeca):
    t = f"Art. 1º Um.\n{cabeca} Dois.\nArt. 3º Três."
    assert F.extrair_artigo(t, "1") == "Art. 1º Um."
    assert F.extrair_artigo(t, "2").endswith("Dois.")


def test_numero_partido_na_fonte():
    t = "Art. 5º Definições.\nArt. 55. A.\nArt. 56. (VETADO).\nArt. 5 7. (VETADO).\nArt. 58. (VETADO)."
    assert F.extrair_artigo(t, "57") == "Art. 5 7. (VETADO)."
    assert F.extrair_artigo(t, "56") == "Art. 56. (VETADO)."
    assert F.extrair_artigo(t, "5") == "Art. 5º Definições."


def test_faixa_revogada_responde_pelos_artigos_do_meio():
    t = "Art. 51. A.\nArts. 52 a 58. (Revogados pelo Decreto-lei nº 406, de 1968)\nArt. 59. B."
    assert F.extrair_artigo(t, "51") == "Art. 51. A."
    assert "Revogados" in F.extrair_artigo(t, "55")
    assert F.extrair_artigo(t, "60") is None


# ---------------- artigo de outra lei, transcrito ----------------

ALTERADORA = """Art. 1º Esta Lei altera outra.
Art. 2º A Lei nº 1.000 passa a vigorar com as seguintes alterações:
“Art. 3º Texto da outra lei.
Parágrafo único. Mais da outra.” (NR)
“ Art. 50. Texto da outra lei.” (NR)
Art. 3º Texto próprio.
Art. 4º Entra em vigor na data de sua publicação."""


def test_artigo_transcrito_nao_passa_por_artigo_da_lei():
    assert F.extrair_artigo(ALTERADORA, "3") == "Art. 3º Texto próprio."
    assert F.extrair_artigo(ALTERADORA, "2").endswith("“ Art. 50. Texto da outra lei.” (NR)")
    assert F.extrair_artigo(ALTERADORA, "50") is None
    assert "Texto da outra lei" in F.artigo_so_transcrito(ALTERADORA, "50")
    assert F.artigo_so_transcrito(ALTERADORA, "3") is None


def test_transcricao_sem_aspas_reconhecida_pela_numeracao():
    t = "Art. 1º A.\nArt. 2º Altera:\nArt. 341. De outra.\nArt. 342. De outra.\nArt. 3º Próprio.\nArt. 4º Fim."
    assert F.extrair_artigo(t, "341") is None
    assert F.extrair_artigo(t, "3") == "Art. 3º Próprio."


def test_aspa_que_o_planalto_nao_fecha_nao_esconde_artigo():
    """Lei 6.404/1976, art. 124: aspa aberta e nunca fechada; os artigos seguintes são da própria lei."""
    t = "Art. 1º A.\nArt. 2º B.\n\"§ 1º Aspa aberta.\nArt. 3º C.\nArt. 4º D.\" (NR)\nArt. 5º E."
    for texto in (t, t.replace('" (NR)', "")):                          # fecha tarde, e nunca fecha
        # o bloco inteiro: "B" está também em "Aspa aBerta" e nada diria do recorte
        fim = '" (NR)' if '" (NR)' in texto else ""
        assert [F.extrair_artigo(texto, n) for n in "2345"] == [
            'Art. 2º B.\n"§ 1º Aspa aberta.', "Art. 3º C.", "Art. 4º D." + fim, "Art. 5º E."]


def test_ultimo_artigo_nao_traz_os_anexos():
    t = "Art. 1º A.\nArt. 2º Entra em vigor.\nBrasília, 14 de dezembro de 2006; 185º da Independência.\n" + "ANEXO tabela " * 200
    assert F.extrair_artigo(t, "2") == "Art. 2º Entra em vigor."


# ---------------- a resposta da ferramenta ----------------

def _fonte(monkeypatch, texto, ficha=None):
    async def falso(t, n, a):
        return "https://planalto/x.htm", texto

    async def falsa(t, n, a):
        return ficha or {}
    monkeypatch.setattr(F, "texto_planalto", falso)
    monkeypatch.setattr(F, "ficha", falsa)


def _vide(norma, data, dispositivo, comentario, efeito="Declaração de Alteração Permanente"):
    return {"nomeNormaPosterior": norma, "datAssinatura": data, "comentario": efeito,
            "itens": {"item": [{"dispositivo": dispositivo, "comentario": comentario}] if dispositivo else []}}


async def test_artigo_so_transcrito_vira_erro_explicado(monkeypatch):
    _fonte(monkeypatch, ALTERADORA)
    d = json.loads(await S.legislacao_artigo(artigo="50", norma="Lei 2.000/2020"))
    assert "outra lei" in d["erro"] and "trecho_de_outra_lei" in d and "texto" not in d


async def test_artigo_inexistente_nunca_devolve_o_vizinho(monkeypatch):
    _fonte(monkeypatch, "Art. 1º A.\nArt. 2º B.")
    d = json.loads(await S.legislacao_artigo(artigo="3", norma="Lei 2.000/2020"))
    assert "Não localizei" in d["erro"] and "texto" not in d


@pytest.mark.parametrize("aviso", ["(Revogado pela Lei nº 14.133, de 2021)", "Convertida na Lei nº 13.874, de 2019"])
async def test_norma_revogada_ou_convertida_avisa(monkeypatch, aviso):
    _fonte(monkeypatch, f"{aviso}\nDispõe sobre algo.\nArt. 1º A.\nArt. 2º B.")
    d = json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2000"))
    assert aviso.strip("()") in d["aviso_norma"]


def test_aviso_riscado_no_topo_nao_conta():
    assert F.situacao_no_topo(f"{M}(Revogado pela Medida Provisória nº 905, de 2019)]] Regula.\nArt. 1º A.") is None


async def test_revogacao_pelo_senado_avisa(monkeypatch):
    _fonte(monkeypatch, "Art. 1º A.\nArt. 2º B.", {"vides": {"vide": [
        _vide("Lei nº 3.000 de 01/04/2021", "01/04/2021", None, None, "Declaração de Revogação Permanente da Norma no Todo")]}})
    d = json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2000"))
    assert "Lei nº 3.000" in d["aviso_norma"]


ALT = [_vide("Lei nº 15.371 de 31/03/2026", "31/03/2026", "Art. 392, caput", "Alteração")]


def test_alteracao_que_o_planalto_ainda_nao_mostra():
    """CLT, art. 392, em 28/12/2026: a Lei 15.371/2026 já consta no Senado e o compilado não a cita no artigo."""
    alt = F.alteracoes({"vides": {"vide": ALT}}, "392")
    assert [a["norma"] for a in F.nao_incorporadas(alt, "Art. 392. Texto antigo.", 2024)] == ["Lei nº 15.371 de 31/03/2026"]
    assert F.nao_incorporadas(alt, "Art. 392. Novo. (Redação dada pela Lei nº 15.371, de 2026)", 2024) == []
    depois = ALT + [_vide("Lei nº 15.400 de 01/06/2026", "01/06/2026", "Art. 392, caput", "Alteração"),
                    _vide("Lei nº 15.401 de 02/06/2026", "02/06/2026", "Art. 392, § 1", "Alteração")]
    alt = F.alteracoes({"vides": {"vide": depois}}, "392")
    assert F.nao_incorporadas(alt, "Art. 392. (Redação dada pela Lei nº 15.400, de 2026)\n§ 1º B. (Incluído pela Lei nº 15.401, de 2026)", 2024) == []
    assert len(F.nao_incorporadas(alt, "Art. 392. § 1º (Redação dada pela Lei nº 15.401, de 2026)", 2024)) == 2


async def test_vigencia_no_artigo_avisa(monkeypatch):
    _fonte(monkeypatch, f"Art. 1º {M}Antigo.]] Novo. (Redação dada pela Lei nº 9, de 2026) (Vigência)\nArt. 2º Prorroga-se a vigência.")
    assert "aviso_vigencia" in json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2000"))
    assert "aviso_vigencia" not in json.loads(await S.legislacao_artigo(artigo="2", norma="Lei 2.000/2000"))


async def test_data_da_consulta_e_a_do_texto_guardado(monkeypatch, tmp_path):
    monkeypatch.setattr(F, "CACHE", tmp_path)
    arq = F._caminho_cache("lei:2000:2020", ".txt")
    arq.write_text("LEI Nº 2.000, DE 1 DE MAIO DE 2020\nArt. 1º A.", encoding="utf-8")
    F._caminho_cache("lei:2000:2020", ".json").write_text(json.dumps({"url": "https://planalto/x.htm"}))
    import time
    ontem = time.time() - 24 * 3600
    os.utime(arq, (ontem, ontem))
    d = json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2020", com_alteracoes=False))
    assert d["consultado_em"] == time.strftime("%Y-%m-%d", time.localtime(ontem))


# ---------------- número do artigo e nome da norma ----------------

@pytest.mark.parametrize("entrada,saida", [("1.033", "1033"), ("art. 5º", "5"), ("5o", "5"), ("1.052-A", "1052-A"),
                                           ("1078-a", "1078-A"), ("50A", "50-A"), ("Art. 5º-A", "5-A"), ('"1845"', "1845"), ("1082-", "1082")])
def test_numero_do_artigo(entrada, saida):
    assert F.numero_do_artigo(entrada) == saida


@pytest.mark.parametrize("entrada,dica", [("50, § 1º", "só o número"), ("7º, inciso I", "só o número"), ("5º do ADCT", "parte='anexo'")])
def test_paragrafo_junto_do_numero_e_erro_com_instrucao(entrada, dica):
    with pytest.raises(F.ErroLegislacao, match=dica):
        F.numero_do_artigo(entrada)


@pytest.mark.parametrize("nome", ["LRF", "lei do mercado de capitais"])
def test_nome_de_mais_de_uma_lei_pergunta(nome):
    with pytest.raises(F.ErroLegislacao, match="mais de uma lei"):
        S._resolver(nome, None, None, None)


def test_lc_123_sem_ano_como_prometem_as_instrucoes():
    assert S._resolver("LC 123", None, None, None) == ("lc", "123", "2006")


def test_mais_de_30_dispositivos_diz_quantos_ficaram_fora():
    v = _vide("Lei nº 1 de 01/01/2000", "01/01/2000", "Art. 1", "Alteração")
    v["itens"]["item"] *= 40
    assert F.alteracoes({"vides": {"vide": [v]}})[0]["dispositivos_omitidos"] == 10


@pytest.mark.parametrize("b", ["<p>Constituição, sanção</p>".encode("utf-8"), "<p>Constituição, sanção</p>".encode("cp1252"),
                               '<meta charset="utf-8"><p>Constituição, sanção</p>'.encode("cp1252"),
                               '<meta charset="iso-8859-1"><p>Constituição, sanção</p>'.encode("utf-8")])
def test_acentos_com_declaracao_ausente_ou_errada(b):
    assert "Constituição, sanção" in F._decodificar(b)


def test_lei_8666_so_existe_com_sufixo_cons():
    assert F.candidatos("lei", "8666", "1993")[-1].endswith("/leis/l8666cons.htm")


# ---------------- recortes reais ----------------

def _amostra(nome):
    return F.limpar_planalto(F._decodificar((AMOSTRAS / nome).read_bytes()))


def test_amostra_lc_123_limite_antigo_todo_marcado():
    antiga, vigente = [x for x in _amostra("lcp123-art3-II.htm").split("\n") if x]
    assert antiga.startswith(M + "II - ") and "R$ 3.600.000,00" in antiga and antiga.endswith("]]")
    assert antiga.count("[[") == antiga.count("]]") == 1                # uma marca só, da primeira à última palavra
    assert "[[" not in vigente and "R$ 4.800.000,00" in vigente


def test_amostra_cpc_1973_artigos_revogados_em_bloco():
    t = _amostra("l5869-arts1073a1077.htm")
    for n in ("1073", "1074", "1075", "1076", "1077"):
        bloco = F.extrair_artigo(t, n)
        assert bloco.startswith(M + "Art. 1." + n[1:]) and bloco.count("Art. 1.") == 1
        assert not F._so_vigente(bloco).strip()                         # nada do artigo revogado fica fora da marca
    assert [x[len(M):].split(" - ")[0] for x in F.extrair_artigo(t, "1074").split("\n")[1:] if x] == ["I", "II", "III", "IV"]


def test_amostra_lgpd_57_com_numero_partido():
    t = _amostra("l13709-arts56a58.htm")
    assert F.extrair_artigo(t, "57").startswith("Art. 5 7. (VETADO).") and "Art. 58" not in F.extrair_artigo(t, "57")
    assert F.extrair_artigo(t, "58") == "Art. 58. (VETADO)."
    assert F.extrair_artigo(t, "56") == "Art. 56. (VETADO)."


def test_lei_e_lei_complementar_de_mesmo_numero_nao_se_trocam():
    assert all("/lcp/" not in u for u in F.candidatos("lei", "123", "2006"))
    assert all("/lcp/" in u for u in F.candidatos("lc", "123", "2006"))
    assert S._resolver("Lei Complementar 123/2006", None, None, None) != S._resolver("Lei 123/2006", None, None, None)
