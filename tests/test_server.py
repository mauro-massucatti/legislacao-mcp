"""Testes sem rede (padrão) e contra Senado e Planalto (-m live)."""
import json

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S


async def test_tres_ferramentas():
    assert sorted(t.name for t in await S.server.list_tools()) == [
        "legislacao_alteracoes", "legislacao_artigo", "legislacao_norma"]


@pytest.mark.parametrize("entrada,esperado", [
    ("código civil", ("lei", "10406", "2002")), ("Lei 6.404/1976", ("lei", "6404", "1976")),
    ("LC 123/2006", ("lc", "123", "2006")), ("Decreto-Lei 5.452/43", ("decreto-lei", "5452", "1943")),
    ("clt", ("decreto-lei", "5452", "1943")),
])
def test_resolver(entrada, esperado):
    assert S._resolver(entrada, None, None, None) == esperado


def test_candidatos_irregulares_do_planalto():
    assert any("leis/leis_2001/l10303" in u for u in F.candidatos("lei", "10303", "2001"))
    assert any("leis/2003/l10.825" in u for u in F.candidatos("lei", "10825", "2003"))
    assert any("decreto-lei/del0200" in u for u in F.candidatos("decreto-lei", "200", "1967"))


def test_extrair_artigo_com_ponto_e_letra():
    texto = "Art. 1.032. Antes.\nTexto.\nArt. 1.033. Dissolve-se.\nI - um;\nArt. 1.034. Depois."
    assert F.extrair_artigo(texto, "1033").startswith("Art. 1.033. Dissolve-se.")
    assert "1.034" not in F.extrair_artigo(texto, "1033")


@pytest.mark.live
async def test_live_codigo_civil_1033():
    d = json.loads(await S.legislacao_artigo(artigo="1.033", norma="código civil"))
    assert "Dissolve-se a sociedade" in d["texto"]
    assert any("14.195" in a["norma"] for a in d["alteracoes_no_artigo_segundo_o_senado"])
