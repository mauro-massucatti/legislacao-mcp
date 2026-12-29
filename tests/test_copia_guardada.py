"""consultado_em é o dia em que a fonte foi lida; quando o texto vem de cópia guardada, a resposta diz isso (29/12/2026)."""
import json
import os
import time

import httpx

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

PAGINA = ("<p>LEI Nº 2.000, DE 1 DE MAIO DE 2020</p><p>Art. 1º Vale.</p>" + "<p>.</p>" * 600).encode()


async def _consultar():
    return json.loads(await S.legislacao_artigo(artigo="1", norma="Lei 2.000/2020", com_alteracoes=False))


async def test_texto_de_copia_guardada_diz_de_quando_e(monkeypatch, tmp_path):
    monkeypatch.setattr(F, "CACHE", tmp_path)
    txt, meta = F._caminho_cache("lei:2000:2020", ".txt"), F._caminho_cache("lei:2000:2020", ".json")
    txt.write_text("LEI Nº 2.000, DE 1 DE MAIO DE 2020\nArt. 1º Vale.", encoding="utf-8")
    ontem = time.time() - 24 * 3600
    dia = time.strftime("%Y-%m-%d", time.localtime(ontem))
    meta.write_text(json.dumps({"url": "https://planalto/x.htm", "baixado_em": dia}))
    os.utime(txt, (ontem, ontem))
    r = await _consultar()
    assert r["consultado_em"] == dia
    assert "cópia guardada" in r["aviso_copia_guardada"]
    assert "/".join(reversed(dia.split("-"))) in r["aviso_copia_guardada"]
    assert "não a de hoje" in r["aviso_copia_guardada"]
    # artigo que a norma não tem: a resposta também diz de quando é o texto em que ele foi procurado
    nada = json.loads(await S.legislacao_artigo(artigo="99", norma="Lei 2.000/2020", com_alteracoes=False))
    assert "erro" in nada and nada["consultado_em"] == dia and "cópia guardada" in nada["aviso_copia_guardada"]


async def test_texto_baixado_na_chamada_nao_tem_aviso_e_o_seguinte_tem(monkeypatch, tmp_path):
    monkeypatch.setattr(F, "CACHE", tmp_path)
    monkeypatch.setattr(F, "RITMO_PLANALTO_S", 0)
    monkeypatch.setattr(F, "_TRANSPORTE_PLANALTO", httpx.MockTransport(lambda pedido: httpx.Response(200, content=PAGINA)))
    primeira, segunda = await _consultar(), await _consultar()
    assert primeira["consultado_em"] == time.strftime("%Y-%m-%d") and "aviso_copia_guardada" not in primeira
    assert segunda["consultado_em"] == primeira["consultado_em"] and "aviso_copia_guardada" in segunda
    # cópia lida hoje: o aviso não manda trocar a data de hoje por outra
    assert "hoje mais cedo" in segunda["aviso_copia_guardada"] and "não a de hoje" not in segunda["aviso_copia_guardada"]
