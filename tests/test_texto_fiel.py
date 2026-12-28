"""Revisão independente de 28/12/2026: casos em que o conector devolvia texto errado de lei sem avisar.
As amostras são recortes pequenos das páginas do Planalto, com a marcação original."""
import json
import os

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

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
    for n, letra in (("2", "B"), ("3", "C"), ("4", "D"), ("5", "E")):
        assert letra in F.extrair_artigo(t, n)


def test_ultimo_artigo_nao_traz_os_anexos():
    t = "Art. 1º A.\nArt. 2º Entra em vigor.\nBrasília, 14 de dezembro de 2006; 185º da Independência.\n" + "ANEXO tabela " * 200
    assert F.extrair_artigo(t, "2") == "Art. 2º Entra em vigor."
