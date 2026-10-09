"""
Servidor MCP de legislação federal.

Para citar lei com segurança: o texto vem do Planalto (versão compilada) e o
histórico de alterações do Senado, nunca de memória de modelo. Toda chamada
cabe nos 60 s do Desktop: a página do Planalto é baixada uma vez e guardada
por três dias.

Escrito contra o SDK `mcp` 2.x (`MCPServer`).
"""
from __future__ import annotations

import json
import unicodedata
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BeforeValidator, Field

from . import __version__
from . import fontes as F



def _como_texto(valor: object) -> object:
    """O cliente MCP converte "1033" em inteiro e "1.033" em decimal antes de enviar; o servidor
    aceita o inteiro e recusa o decimal com instrução clara, porque 1.050 viraria 1.05 (09/10/2026)."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        raise ValueError("artigo com ponto foi convertido em decimal pelo cliente; envie como texto sem ponto ('1033')")
    return valor


Artigo = Annotated[str | int, BeforeValidator(_como_texto)]

server = MCPServer(
    name="legislacao",
    version=__version__,
    instructions=(
        "Legislação federal pela fonte oficial. legislacao_artigo traz a redação vigente de um artigo pelo texto "
        "compilado do Planalto, com o texto anterior ou revogado marcado entre [[ ]], e as normas que alteraram "
        "aquele artigo segundo o Senado. legislacao_norma dá a ficha e o link oficial; legislacao_alteracoes, o "
        "histórico. Aceita apelidos ('código civil', 'lei das sa', 'clt', 'lc 123'). Ao citar, use o texto "
        "devolvido, nunca a memória, e indique a fonte (Planalto, versão compilada, consultada em tal data)."
    ),
)

SO_LEITURA = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                             open_world_hint=True)
Tipo = Literal["lei", "lc", "decreto-lei", "decreto", "constituicao"]


def _ok(d: Any) -> str:
    return json.dumps(d, ensure_ascii=False, indent=2)


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c)).strip()


def _resolver(norma: str | None, tipo: str | None, numero: str | None, ano: str | None) -> tuple[str, str, str]:
    if norma:
        chave = _sem_acento(norma).replace("nº", "").replace("n.", "")
        if chave in F.APELIDOS:
            return F.APELIDOS[chave]
        import re
        m = re.match(r"(lei complementar|lc|lcp|decreto-lei|decreto lei|del|decreto|dec|lei)\s*(?:n[ºo°]?\.?\s*)?([\d.]+)\s*/\s*(\d{2,4})", chave)
        if m:
            t = {"lei complementar": "lc", "lcp": "lc", "decreto lei": "decreto-lei", "del": "decreto-lei",
                 "dec": "decreto"}.get(m.group(1), m.group(1))
            a = m.group(3)
            if len(a) == 2:
                a = ("19" if int(a) > 30 else "20") + a
            return t, m.group(2).replace(".", ""), a
        raise F.ErroLegislacao(f"Não reconheci '{norma}'. Use 'Lei 6.404/1976', 'LC 123/2006' ou tipo, número e ano.")
    if not (tipo and ano):
        raise F.ErroLegislacao("Informe 'norma' (ex.: 'Lei 6.404/1976' ou 'código civil') ou tipo, número e ano.")
    return tipo, str(numero or "").replace(".", ""), str(ano)


NormaArg = Annotated[str | None, Field(description="A norma por extenso ou apelido: 'Lei 6.404/1976', 'LC 123/2006', 'Decreto-Lei 5.452/1943', 'código civil', 'lei das sa', 'clt', 'constituição'.")]


@server.tool(annotations=SO_LEITURA, meta={"anthropic/maxResultSizeChars": 120000})
async def legislacao_artigo(
    artigo: Annotated[Artigo, Field(description="Número do artigo: '116', '1.033', '1033', '116-A'.")],
    norma: NormaArg = None,
    tipo: Tipo | None = None, numero: str | int | None = None, ano: str | int | None = None,
    com_alteracoes: bool = True,
) -> str:
    """Redação de um artigo de lei federal pelo texto compilado do Planalto, com parágrafos, incisos e alíneas, e com o texto anterior ou revogado marcado entre [[ ]]; e, pelo Senado, as normas que alteraram aquele artigo. Use sempre que for citar ou interpretar um dispositivo: a redação vem da fonte oficial, não de memória."""
    try:
        artigo = str(artigo)
        t, n, a = _resolver(norma, tipo, numero, ano)
        url, texto = await F.texto_planalto(t, n, a)
        bloco = F.extrair_artigo(texto, artigo.replace(".", "") if artigo.replace(".", "").isdigit() else artigo)
        alt = None
        if com_alteracoes and t != "constituicao":
            try:
                alt = F.alteracoes(await F.ficha(t, n, a), artigo.replace(".", ""))
            except F.ErroLegislacao as e:
                alt = f"não consultado: {e}"
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    if bloco is None:
        return _ok({"erro": f"Não localizei o art. {artigo} no texto do Planalto.", "url": url,
                    "dica": "Confira o número; artigos acrescidos usam letra (ex.: 1.052-A)."})
    return _ok({"norma": f"{t} {n}/{a}".strip(), "artigo": artigo, "fonte": url,
                "texto": bloco, "alteracoes_no_artigo_segundo_o_senado": alt,
                "observacao": "Trechos entre [[ ]] são redação anterior ou revogada, riscada no Planalto."})


@server.tool(annotations=SO_LEITURA)
async def legislacao_norma(
    norma: NormaArg = None,
    tipo: Tipo | None = None, numero: str | int | None = None, ano: str | int | None = None,
) -> str:
    """Ficha de uma norma federal pelo Senado: nome oficial, ementa, data, apelidos, publicação no DOU, quantas normas posteriores a atingiram, e o endereço do texto no Planalto. Use para confirmar número, data e ementa antes de citar."""
    try:
        t, n, a = _resolver(norma, tipo, numero, ano)
        d = await F.ficha(t, n, a)
        try:
            url, _ = await F.texto_planalto(t, n, a)
        except F.ErroLegislacao:
            url = None
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    ident = d.get("identificacao", {})
    pubs = F._lista((d.get("publicacoes") or {}).get("publicacao"))
    return _ok({
        "nome": ident.get("normaNome"), "ementa": d.get("ementa") or ident.get("ementa"),
        "data": ident.get("dataassinatura"), "apelidos": ident.get("apelido"),
        "publicacao": [p.get("dispositivo") for p in pubs][:3],
        "normas_posteriores_que_a_atingiram": len(F.alteracoes(d)),
        "texto_planalto": url, "ficha_normas_leg_br": ident.get("urlDocumento"),
    })


@server.tool(annotations=SO_LEITURA)
async def legislacao_alteracoes(
    norma: NormaArg = None,
    tipo: Tipo | None = None, numero: str | int | None = None, ano: str | int | None = None,
    artigo: Annotated[Artigo | None, Field(description="Restringe ao artigo, ex.: '116'.")] = None,
    limite: Annotated[int, Field(ge=1, le=200)] = 50,
) -> str:
    """Histórico das normas posteriores que alteraram, revogaram, regulamentaram ou se correlacionam com uma norma federal (ou com um artigo dela), segundo o Senado, com os dispositivos atingidos. Use para saber desde quando vale uma redação ou se houve revogação."""
    try:
        t, n, a = _resolver(norma, tipo, numero, ano)
        alt = F.alteracoes(await F.ficha(t, n, a), artigo)
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    return _ok({"norma": f"{t} {n}/{a}", "artigo": artigo, "total": len(alt), "alteracoes": alt[-limite:],
                "fonte": "Senado Federal, dados abertos de legislação"})


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
