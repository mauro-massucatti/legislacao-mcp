"""Leitura independente de 28/12/2026 (a terceira rodada do dia). Em `amostras/` há recortes reais das páginas do Planalto; os
demais casos são inventados. Cada caso falhava no código anterior, salvo os marcados como controle."""
import datetime
import json
from pathlib import Path

import pytest

from legislacao_mcp import fontes as F
from legislacao_mcp import server as S

AMOSTRAS = Path(__file__).parent / "amostras"
L = F.limpar_planalto


def amostra(nome: str) -> str:
    return L((AMOSTRAS / f"{nome}.htm").read_bytes().decode("cp1252"))


def em(monkeypatch, *dia: int) -> None:
    monkeypatch.setattr(F, "hoje", lambda: datetime.date(*dia))


async def resposta(monkeypatch, texto, norma, artigo="1", vides=()):
    async def _texto(*x):
        return "https://planalto/x.htm", texto

    async def _ficha(*x):
        return {"vides": {"vide": list(vides)}}
    monkeypatch.setattr(F, "texto_planalto", _texto)
    monkeypatch.setattr(F, "ficha", _ficha)
    return json.loads(await S.legislacao_artigo(artigo=artigo, norma=norma))


def vide(norma, efeito, *dispositivos):
    return {"nomeNormaPosterior": norma, "datAssinatura": norma[-10:], "comentario": efeito,
            "itens": {"item": [{"dispositivo": d, "comentario": e} for d, e in dispositivos]}}


# ---------------- medida provisória que não virou lei ----------------

@pytest.mark.parametrize("nome,norma,nota", [("mpv927-topo-art1", "MP 927/2020", "Vigência encerrada"),
                                             ("mpv1045-topo-art1", "MP 1.045/2021", "Rejeitada")])
async def test_mp_encerrada_ou_rejeitada_traz_aviso_geral(monkeypatch, nome, norma, nota):
    r = await resposta(monkeypatch, amostra(nome), norma)
    assert nota in r["aviso_norma"] and "Art. 1º" in r["texto"]


@pytest.mark.parametrize("ato,efeito,diz", [
    ("Ato do Presidente do Congresso Nacional nº 92 de 30/07/2020", "Declaração de Vigência Encerrada", "vigência encerrada"),
    ("Ato Declaratório nº 3 de 16/02/2022", "Declaração de Rejeição", "rejeição")])
async def test_fim_da_mp_registrado_so_no_senado_tambem_avisa(monkeypatch, ato, efeito, diz):
    r = await resposta(monkeypatch, "MEDIDA PROVISÓRIA Nº 9, DE 1º DE MARÇO DE 2020\n\nArt. 1º Texto.", "MP 9/2020", vides=[vide(ato, efeito)])
    assert f"o Senado registra {diz} ({ato})" in r["aviso_norma"]


def test_nota_de_outra_mp_e_lei_com_a_mesma_palavra_nao_avisam():
    """Controle."""
    mp = "MEDIDA PROVISÓRIA Nº 9, DE 1º DE MARÇO DE 2020\n(Vide Medida Provisória nº 8, de 2020)\nVigência encerrada\n\nArt. 1º Texto."
    assert F.situacao_no_topo(mp) is None
    assert F.situacao_no_topo("LEI Nº 9, DE 1º DE MARÇO DE 2020\n(Vide Medida Provisória nº 8, de 2020)\nVigência encerrada\n\nArt. 1º T.") is None
