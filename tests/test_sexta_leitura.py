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


# ---------------- vigência ----------------

def test_efeitos_no_mes_seguinte_avisam_no_primeiro_mes(monkeypatch):
    """Lei 8.112/1990, art. 252, página real."""
    t = "LEI Nº 8.112, DE 11 DE DEZEMBRO DE 1990\n\nArt. 1º Texto.\n\n" + amostra("l8112-art252")
    em(monkeypatch, 1990, 12, 20)
    assert F.vigencia_por_vir(t, "1990")["onde"] == "art. 252"
    em(monkeypatch, 2026, 12, 28)
    assert F.vigencia_por_vir(t, "1990") is None                       # controle


@pytest.mark.parametrize("clausula", ["entra em vigor vinte dias após a data de sua publicação",          # Decreto 13.135/2026, art. 25
                                      "entra em vigor a contar da publicação, após decorridos 30 dias"])
def test_prazo_por_extenso_e_na_ordem_inversa(monkeypatch, clausula):
    em(monkeypatch, 2026, 10, 20)
    t = f"DECRETO Nº 13.135, DE 9 DE OUTUBRO DE 2026\n\nArt. 1º Texto.\n\nArt. 2º Este Decreto {clausula}."
    assert F.vigencia_por_vir(t, "2026")["estimado"]


def test_prazo_se_conta_da_publicacao_quando_a_pagina_a_informa(monkeypatch):
    em(monkeypatch, 2027, 1, 20)
    t = "LEI Nº 9, DE 1º DE DEZEMBRO DE 2026\n\nArt. 1º A.\n\nArt. 2º Esta Lei entra em vigor após 30 dias de sua publicação.\n\n"
    assert F.vigencia_por_vir(t, "2026") is None                       # controle
    assert F.vigencia_por_vir(t + "Este texto não substitui o publicado no DOU de 28.12.2026", "2026")


def test_nota_do_alto_so_com_prazo_e_data_de_outro_documento(monkeypatch):
    em(monkeypatch, 2026, 12, 28)
    assert F.vigencia_por_vir("LEI Nº 9, DE 20 DE DEZEMBRO DE 2026\n(Vigência após 90 dias da publicação)\nArt. 1º A.", "2026")
    t = "LEI Nº 2.000\nMensagem nº 7, de 1º de janeiro de 2002\nArt. 1º Esta Lei entra em vigor após 180 dias de sua publicação."
    assert F.vigencia_por_vir(t, "2026")


async def test_aviso_de_prazo_diz_que_e_estimado(monkeypatch):
    em(monkeypatch, 2026, 12, 28)
    t = "LEI Nº 9, DE 20 DE DEZEMBRO DE 2026\n\nArt. 1º A.\n\nArt. 2º Esta Lei entra em vigor "
    assert "estimado" in (await resposta(monkeypatch, t + "após 90 dias de sua publicação.", "Lei 9/2026"))["aviso_vigencia_da_norma"]
    r = await resposta(monkeypatch, t + "em 2 de fevereiro de 2027.", "Lei 9/2026")
    assert "estimado" not in r["aviso_vigencia_da_norma"]


def test_hoje_e_o_dia_em_brasilia(monkeypatch):
    """MP 1.399/2026: em 1º/02/2027, às 22h de Brasília, um servidor em UTC já está no dia 2."""
    instante = datetime.datetime(2027, 2, 2, 1, 0, tzinfo=datetime.timezone.utc)

    class Relogio(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return instante.astimezone(tz)

    class Dia(datetime.date):
        @classmethod
        def today(cls):
            return instante.date()
    monkeypatch.setattr(F.datetime, "datetime", Relogio)
    monkeypatch.setattr(F.datetime, "date", Dia)
    assert F.hoje().isoformat() == "2027-02-01"


# ---------------- número pedido ----------------

@pytest.mark.parametrize("pedido,saida", [("4 o -A", "4-A"), ("Art. 4 o -A.", "4-A"), ("5 o", "5"),
                                          ("4o-A", "4-A"), ("5oA", "5-A")])                                  # os dois últimos: controles
def test_ordinal_solto_do_texto_copiado(pedido, saida):
    assert F.numero_do_artigo(pedido) == saida


@pytest.mark.parametrize("pedido", ["337 o", "337o", "5 oab", "5 OAB"])
def test_ordinal_solto_nao_abre_porta_a_outro_artigo(pedido):
    """Controle."""
    with pytest.raises(F.ErroLegislacao):
        F.numero_do_artigo(pedido)


def test_disposicao_transitoria_fora_da_constituicao_nao_manda_ao_adct():
    with pytest.raises(F.ErroLegislacao, match="mantenha a mesma norma"):
        F.numero_do_artigo("art. 2.028 das disposições finais e transitórias")
    with pytest.raises(F.ErroLegislacao, match="use|informe.*ADCT"):     # controle
        F.numero_do_artigo("5º do Ato das Disposições Constitucionais Transitórias")


# ---------------- apelidos ----------------

@pytest.mark.parametrize("apelido,norma", [
    ("Código Penal", ("decreto-lei", "2848", "1940")), ("CP", ("decreto-lei", "2848", "1940")),
    ("Código de Processo Penal", ("decreto-lei", "3689", "1941")), ("CPP", ("decreto-lei", "3689", "1941")),
    ("Lei de Recuperação Judicial", ("lei", "11101", "2005")), ("Estatuto da Advocacia", ("lei", "8906", "1994")),
    ("Lei do Inquilinato", ("lei", "8245", "1991")), ("Lei de Propriedade Industrial", ("lei", "9279", "1996")),
    ("Lei de Liberdade Econômica", ("lei", "13874", "2019")), ("Código Comercial", ("lei", "556", "1850")),
    ("Constituição Federal", ("constituicao", "", "1988"))])
def test_apelidos_novos(apelido, norma):
    assert S._resolver(apelido, None, None, None) == norma


def test_apelido_novo_so_vale_pelo_nome_exato():
    assert not set(S.APELIDOS_EXATOS) & (set(F.APELIDOS) | set(S.AMBIGUOS))                                  # controle
    with pytest.raises(F.ErroLegislacao):
        S._resolver("Código Penal Militar", None, None, None)


def test_codigo_comercial_tem_endereco_proprio():
    assert F.candidatos("lei", "556", "1850")[0].endswith("/leis/lim/lim556.htm")
    assert not any("/lim/" in u for u in F.candidatos("lei", "8245", "1991"))                                # controle
