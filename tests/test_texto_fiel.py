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
