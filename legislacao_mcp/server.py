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
import re
import time
import unicodedata
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BeforeValidator, Field

from . import __version__
from . import fontes as F
from . import historico as H
from .tarefas import Gestor



def _como_texto(valor: object) -> object:
    """O esquema declara texto ("type": "string"), para o cliente não converter "1.033" em decimal.
    Até 10/12/2026 era "texto ou inteiro" (anyOf), que o Claude Code descarta ao montar a chamada:
    sem tipo, "1.033" virava 1.033 e a chamada falhava (16 conversas). Inteiro que ainda chegue vira
    texto; decimal continua recusado com instrução, porque 1.050 viraria 1.05 (09/10/2026)."""
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int):
        return str(valor)
    if isinstance(valor, float):
        raise ValueError("número com ponto foi convertido em decimal pelo cliente; envie como texto ('1.033' ou '1033')")
    return valor


Artigo = Annotated[str, BeforeValidator(_como_texto)]
Texto = Annotated[str, BeforeValidator(_como_texto)]

server = MCPServer(
    name="legislacao",
    version=__version__,
    instructions=(
        "Legislação federal pela fonte oficial. legislacao_artigo traz a redação vigente de um artigo pelo texto "
        "compilado do Planalto, com o texto anterior ou revogado marcado entre [[ ]], e as normas que alteraram "
        "aquele artigo segundo o Senado. legislacao_norma dá a ficha e o link oficial; legislacao_alteracoes, o "
        "histórico. legislacao_historico dá o histórico legislativo de uma lei ou proposição (Câmara e Senado): "
        "proposição de origem, exposição de motivos, pareceres, substitutivos, redação final, emendas e os links "
        "oficiais de inteiro teor, para interpretação histórica. Aceita apelidos ('código civil', 'lei das sa', "
        "'clt', 'lc 123'). Ao citar, use o texto devolvido, nunca a memória, e indique a fonte (Planalto, versão "
        "compilada, consultada em tal data). Resposta com concluido=false traz tarefa_id: chame legislacao_tarefa "
        "com ele, nunca repita a chamada."
    ),
)

TAREFAS = Gestor()
LIMITE_ULTIMO_ARTIGO = 15000
LIMITE_TEXTO = 90000        # caracteres; a resposta inteira tem teto de 120.000
SO_LEITURA = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                             open_world_hint=True)
Tipo = Literal["lei", "lc", "decreto-lei", "decreto", "constituicao", "ec", "mp"]


def _ok(d: Any) -> str:
    return json.dumps(d, ensure_ascii=False, indent=2)


def _abreviar(bloco: str, ultimo: bool) -> str:
    """O corte é só do que se mostra: os avisos se calculam antes, sobre o artigo inteiro. Marca aberta é fechada."""
    limite = LIMITE_ULTIMO_ARTIGO if ultimo else LIMITE_TEXTO
    if len(bloco) <= limite:
        return bloco
    corte = bloco[:limite]
    if corte.rfind("[[") > corte.rfind("]]"):
        corte = corte.rstrip("]") + "]]"
    causa = "é o último do texto, e o que segue pode incluir tabela ou anexo; " if ultimo else ""
    return corte + f"\n[... cortado: o trecho tem {len(bloco)} caracteres; {causa}veja o resto na fonte]"


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c)).strip()


# nome que serve a mais de uma lei não se adivinha; e a LC que as instruções aceitam sem ano
AMBIGUOS = {
    "lrf": "Lei 11.101/2005 (recuperação e falência) ou LC 101/2000 (responsabilidade fiscal)",
    "lei do mercado de capitais": "Lei 6.385/1976 (a da CVM) ou Lei 4.728/1965",
}
SEM_ANO = {"lc 123": ("lc", "123", "2006"), "lei complementar 123": ("lc", "123", "2006")}
# Só com o nome exato. Ficam fora de F.APELIDOS porque há quem procure aquela lista dentro de um texto corrido, onde "código penal"
# casaria em "Código Penal Militar".
APELIDOS_EXATOS = {
    "constituicao federal": ("constituicao", "", "1988"),
    "codigo penal": ("decreto-lei", "2848", "1940"), "cp": ("decreto-lei", "2848", "1940"),
    "codigo de processo penal": ("decreto-lei", "3689", "1941"), "cpp": ("decreto-lei", "3689", "1941"),
    "lei de recuperacao judicial": ("lei", "11101", "2005"), "estatuto da advocacia": ("lei", "8906", "1994"),
    "lei do inquilinato": ("lei", "8245", "1991"), "lei de liberdade economica": ("lei", "13874", "2019"),
    "lei de propriedade industrial": ("lei", "9279", "1996"), "lei da propriedade industrial": ("lei", "9279", "1996"),
    "codigo comercial": ("lei", "556", "1850"),
}


def _resolver(norma: str | None, tipo: str | None, numero: str | None, ano: str | None) -> tuple[str, str, str]:
    if norma:
        chave = _sem_acento(norma).replace("nº", "").replace("n.", "")
        chave = re.sub(r"\s+", " ", chave).strip()
        if chave in AMBIGUOS:
            raise F.ErroLegislacao(f"'{norma}' serve a mais de uma lei: {AMBIGUOS[chave]}. Diga qual, com número e ano.")
        if chave in SEM_ANO:
            return SEM_ANO[chave]
        if chave in F.APELIDOS:
            return F.APELIDOS[chave]
        if chave in APELIDOS_EXATOS:
            return APELIDOS_EXATOS[chave]
        # "Lei 6.404/1976", e também a forma de citação "Lei nº 14.443, de 2022" ou "de 12 de janeiro de 1996"
        m = re.match(r"(lei complementar|lc|lcp|decreto-lei|decreto lei|del|decreto|dec|lei|emenda constitucional|ec|emc|"
                     r"medida provisoria|mp|mpv)\s*(?:n[ºo°]?\.?\s*)?([\d.]+(?:-\d{1,2}(?!\d))?)"
                     r"(?:\s*/\s*(\d{2,4})|\s*,?\s*de\s+(?:\d{1,2}(?:º|o)?\s+de\s+[a-zç]+\s+de\s+|\d{1,2}[./]\d{1,2}[./])?(\d{4}))\b", chave)
        if m:
            t = {"lei complementar": "lc", "lcp": "lc", "decreto lei": "decreto-lei", "del": "decreto-lei",
                 "dec": "decreto", "emenda constitucional": "ec", "emc": "ec", "medida provisoria": "mp",
                 "mpv": "mp"}.get(m.group(1), m.group(1))
            a = m.group(3) or m.group(4)
            if len(a) == 2:
                a = ("19" if int(a) > 30 else "20") + a
            return t, m.group(2).replace(".", ""), a
        if re.match(r"(lei complementar|lc|lcp|decreto-lei|decreto lei|del|decreto|dec|lei)\s*(?:n[ºo°]?\.?\s*)?[\d.]+\s*$", chave):
            raise F.ErroLegislacao(f"Falta o ano em '{norma}'. Use 'Lei 14.443/2022' ou 'Lei nº 14.443, de 2022'.")
        raise F.ErroLegislacao(f"Não reconheci '{norma}'. Use 'Lei 6.404/1976', 'Lei nº 14.443, de 2022', 'LC 123/2006' ou tipo, número e ano.")
    if not (tipo and ano):
        raise F.ErroLegislacao("Informe 'norma' (ex.: 'Lei 6.404/1976' ou 'código civil') ou tipo, número e ano.")
    return tipo, str(numero or "").replace(".", ""), str(ano)


NormaArg = Annotated[str | None, Field(description="A norma por extenso ou apelido: 'Lei 6.404/1976', 'Lei nº 14.443, de 2022', 'LC 123/2006', 'Decreto-Lei 5.452/1943', 'código civil', 'lei das sa', 'clt', 'constituição'.")]


@server.tool(annotations=SO_LEITURA, meta={"anthropic/maxResultSizeChars": 120000})
async def legislacao_artigo(
    artigo: Annotated[Artigo, Field(description="Número do artigo: '116', '1.033', '1033', '116-A'.")],
    norma: NormaArg = None,
    tipo: Tipo | None = None, numero: Texto = None, ano: Texto = None,
    com_alteracoes: bool = True,
    parte: Annotated[Literal["principal", "ato", "anexo"], Field(description="Só para textos com duas numerações (CLT, decreto que aprova regulamento, Constituição e ADCT): 'principal' (padrão: na CLT, a Consolidação; no decreto, o regulamento anexo; na Constituição, o texto permanente), 'ato' (o decreto-lei ou decreto de aprovação; na Constituição, o texto permanente) ou 'anexo' (a Consolidação, o regulamento, o ADCT).")] = "principal",
) -> str:
    """Redação de um artigo de lei federal pelo texto compilado do Planalto, com parágrafos, incisos e alíneas, e com o texto anterior ou revogado marcado entre [[ ]]; e, pelo Senado, as normas que alteraram aquele artigo. Use sempre que for citar ou interpretar um dispositivo: a redação vem da fonte oficial, não de memória. Na CLT o art. 2º é o da Consolidação, não o do Decreto-Lei 5.452/1943 que a aprovou; quando o mesmo número existe nas duas numerações, a resposta diz de qual parte veio e mostra a outra. consultado_em é o dia em que a página foi lida no Planalto, que pode ser anterior a hoje: quando há aviso_copia_guardada, não escreva que o texto foi consultado hoje."""
    try:
        artigo = str(artigo)
        numero_artigo = F.numero_do_artigo(artigo)
        t, n, a = _resolver(norma, tipo, numero, ano)
        url, texto = await F.texto_planalto(t, n, a)
        consultado = F.data_da_consulta(t, n, a, texto)         # antes de esperar o Senado: é a data deste texto
        de_copia = F.DE_COPIA_GUARDADA.get()                    # idem: a marca é desta leitura
        achado = F.localizar_artigo(texto, numero_artigo, parte)
        bloco = achado["texto"] if achado else None
        alt, todas, revogada, encerrada = None, [], None, None
        if com_alteracoes and t == "constituicao":
            alt = ("não consultado: o Senado não é consultado para a Constituição; as emendas estão nas notas entre "
                   "parênteses do texto")
        elif com_alteracoes:
            try:
                det = await F.ficha(t, n, a)
                alt, todas = F.alteracoes(det, numero_artigo), F.alteracoes(det, numero_artigo, maximo=None)
                revogada = F.revogacao_da_norma(F.alteracoes(det))
                encerrada = F.fim_da_mp(F.alteracoes(det)) if t == "mp" else None
            except F.ErroLegislacao as e:
                alt = f"não consultado: {e} Assim, também não se conferiu no Senado se a norma inteira foi revogada."
        else:
            alt = ("não consultado, a pedido (com_alteracoes=false): também não se conferiu no Senado se a norma inteira foi "
                   "revogada")
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    situacao = F.situacao_no_topo(texto)
    avisos = {}
    if situacao or revogada or encerrada:
        avisos["aviso_norma"] = ("Atenção, norma inteira: " + "; ".join(
            x for x in (situacao and f"o Planalto diz '{situacao}'", revogada and f"o Senado registra revogação por {revogada}",
                        encerrada and f"o Senado registra {encerrada}")
            if x) + ". Não cite como direito vigente sem conferir.")
    elif mencao := F.mencao_de_revogacao_no_topo(texto):
        avisos["aviso_mencao_no_topo"] = (f"O alto da página traz '{mencao}'. Pode tratar só de um dispositivo, mas não se pôde "
                                          "excluir que seja a norma inteira. Confira na fonte.")
    if consultado and de_copia:
        dia, de_hoje = "/".join(reversed(consultado.split("-"))), consultado == time.strftime("%Y-%m-%d")
        avisos["aviso_copia_guardada"] = (
            f"Texto de cópia guardada neste computador: a página foi lida no Planalto em {dia}"
            + (", hoje mais cedo," if de_hoje else "") + " e não foi relida nesta chamada. Ao citar, use a data da leitura"
            + ("." if de_hoje else ", e não a de hoje."))
    if bloco is None:
        # o que não se conferiu também se diz quando o artigo não aparece, e de quando é o texto em que ele foi procurado
        resto = ({"consultado_em": consultado} if consultado else {}) | avisos | (
            {"alteracoes_no_artigo_segundo_o_senado": alt} if isinstance(alt, str) else {})
        if parte == "anexo" and len(F.partes(texto)) == 1:
            return _ok({"erro": f"O texto tem uma numeração só: não reconheci anexo com artigos próprios de onde tirar o art. {artigo}.",
                        "url": url, "dica": "Para o texto da própria norma, chame sem 'parte'.", **resto})
        transcrito = F.artigo_so_transcrito(texto, numero_artigo) if parte != "anexo" else None
        if transcrito:
            return _ok({"erro": f"A norma pedida não tem art. {artigo} próprio: o número só aparece como artigo de outra "
                                "lei, que ela altera ou transcreve.", "url": url, "trecho_de_outra_lei": transcrito[:3000],
                        "dica": "Peça o artigo na lei alterada, que traz a redação vigente.", **resto})
        if parte != "principal":
            return _ok({"erro": f"Não localizei o art. {artigo} na parte '{parte}' do texto do Planalto.", "url": url,
                        "partes_do_texto": [p["rotulo"] for p in F.partes(texto)], **resto})
        return _ok({"erro": f"Não localizei o art. {artigo} no texto do Planalto.", "url": url,
                    "dica": "Confira o número; artigos acrescidos usam letra (ex.: 1.052-A).", **resto})
    r = {"norma": f"{t} {n}/{a}".strip(), "artigo": artigo, "fonte": url, "consultado_em": consultado,
         "texto": _abreviar(bloco, texto.rstrip().endswith(bloco)), **avisos}
    if F.OCULTO in bloco or F.marcacao_incerta(texto):
        r["aviso_marcacao"] = ("Não foi possível determinar a marcação de parte desta página (trecho oculto, regra de estilo que o "
                               "conector não interpreta ou folha de estilo externa que ele não leu). Confira na fonte, na tela, o que está riscado antes de citar.")
    if fora := F.nao_incorporadas(todas, bloco, F.hoje().year - 2):
        def lista(xs):
            return "; ".join(f"{x['norma']} ({', '.join(x['dispositivos'][:6])}"
                             + (f" e mais {len(x['dispositivos']) - 6}" if len(x["dispositivos"]) > 6 else "") + ")" for x in xs)
        ausentes, so_riscadas = [x for x in fora if not x["so_riscada"]], [x for x in fora if x["so_riscada"]]
        r["aviso_alteracao_nao_incorporada"] = " ".join(filter(None, (
            ausentes and ("O Senado registra mudança neste artigo que o texto do Planalto ainda não mostra: " + lista(ausentes)
                          + ". Pode ser vigência futura ou compilação atrasada: leia a norma nova antes de citar."),
            so_riscadas and ("O Senado registra mudança cuja nota, no Planalto, só aparece em redação riscada: " + lista(so_riscadas)
                             + ". Pode ter sido substituída ou perdido a eficácia: confira na fonte."))))
    if F.nota_de_vigencia(bloco):
        r["aviso_vigencia"] = ("Há nota de vigência ou de produção de efeitos no artigo: o Planalto risca a redação antiga "
                               "assim que a nova é publicada, ainda que esta só valha depois. Confira a data de início.")
    if por_vir := F.vigencia_por_vir(texto, a):
        r["aviso_vigencia_da_norma"] = (f"A vigência da própria norma ({por_vir['onde']}) traz data ou prazo que ainda pode não ter "
                                        f"chegado: '{por_vir['trecho']}'. Confira se alcança este artigo antes de citá-lo como em vigor."
                                        + (" O prazo foi estimado com alguns dias de folga e pode já ter terminado: conte-o da publicação."
                                           if por_vir["estimado"] else ""))
    # campos novos só quando há o que dizer: as respostas das normas comuns ficam como eram
    if F.anexo_depois(texto, bloco):
        r["aviso_anexo"] = "Depois deste artigo, o último, a norma traz anexo, que não faz parte dele e não foi reproduzido: veja a fonte."
    for k in ("aviso_recorte", "aviso_revogacao_em_conjunto", "parte", "aviso_parte", "mesmo_numero_em_outra_parte", "partes_do_texto"):
        if k in achado:
            r[k] = achado[k]
    if "mesmo_numero_em_outra_parte" in achado:
        outra = "ato" if achado["parte"] != achado["partes_do_texto"][0] else "anexo"
        r["aviso_numeracao"] = (f"Este texto tem mais de uma numeração. Devolvi o art. {artigo} de "
                                f"'{achado['parte']}'; o mesmo número existe em outra parte (abaixo). Para ela, "
                                f"chame de novo com parte='{outra}'.")
    if t != "constituicao" and F.conferir_cabecalho(texto, t, n, a) is None:
        r["aviso_cabecalho"] = ("Não consegui ler número e ano no título da página do Planalto; confira na fonte "
                                "se é a norma pedida.")
    r["alteracoes_no_artigo_segundo_o_senado"] = alt
    r["observacao"] = "Trechos entre [[ ]] são redação anterior ou revogada, riscada no Planalto. " + (
        "Cite com a data de consultado_em." if consultado else
        "A data da consulta não pôde ser determinada (o texto guardado foi trocado durante a leitura): repita a consulta antes de citar.")
    return _ok(r)


@server.tool(annotations=SO_LEITURA)
async def legislacao_norma(
    norma: NormaArg = None,
    tipo: Tipo | None = None, numero: Texto = None, ano: Texto = None,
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
    tipo: Tipo | None = None, numero: Texto = None, ano: Texto = None,
    artigo: Annotated[Artigo, Field(description="Restringe ao artigo, ex.: '116'.")] = None,
    limite: Annotated[int, Field(ge=1, le=200)] = 50,
) -> str:
    """Histórico das normas posteriores que alteraram, revogaram, regulamentaram ou se correlacionam com uma norma federal (ou com um artigo dela), segundo o Senado, com os dispositivos atingidos. Use para saber desde quando vale uma redação ou se houve revogação."""
    try:
        t, n, a = _resolver(norma, tipo, numero, ano)
        alt = F.alteracoes(await F.ficha(t, n, a), F.numero_do_artigo(artigo) if artigo else None)
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    return _ok({"norma": f"{t} {n}/{a}", "artigo": artigo, "total": len(alt), "alteracoes": alt[-limite:],
                "fonte": "Senado Federal, dados abertos de legislação"})


@server.tool(annotations=SO_LEITURA, meta={"anthropic/maxResultSizeChars": 120000})
async def legislacao_historico(
    norma: NormaArg = None,
    proposicao: Annotated[str | None, Field(description="A proposição, em vez da norma: 'MPV 881/2019', 'PL 6229/2005', 'PLS 166/2010', 'PLP 146/2019'.")] = None,
    tipo: Literal["lei", "lc"] | None = None, numero: Texto = None, ano: Texto = None,
    emendas: Annotated[bool, Field(description="Lista as emendas (autor, resumo, link). Sem isso vêm só as contagens.")] = False,
    buscar_emendas: Annotated[str | None, Field(description="Filtra as emendas pelo resumo, autor ou dispositivo, ex.: 'art. 50', 'Paulo Pimenta', 'EMA'. O resumo é o começo do texto da emenda, não o inteiro teor.")] = None,
    limite_emendas: Annotated[int, Field(ge=1, le=100)] = 50,
    deslocamento_emendas: Annotated[int, Field(ge=0)] = 0,
    tramitacao_completa: bool = False,
) -> str:
    """Histórico legislativo de uma lei federal ou proposição pela Câmara e pelo Senado: proposição de origem, exposição de motivos, pareceres e relatórios, substitutivos e textos aprovados (PLV, autógrafos), redação final, notas técnicas e quadros comparativos, vetos, marcos da tramitação e emendas (contadas; listadas com emendas=true), cada documento com o link oficial de inteiro teor. Use para interpretação histórica (vontade do legislador, o que foi proposto e rejeitado). Aceita a lei ('Lei 13.874/2019', 'lei da liberdade econômica') ou a proposição ('MPV 881/2019')."""
    try:
        prop = H.ler_proposicao(proposicao) or H.ler_proposicao(norma)
        if proposicao and not prop:
            raise F.ErroLegislacao(f"Não reconheci a proposição '{proposicao}'. Use 'MPV 881/2019', 'PL 6229/2005'.")
        alvo = None if prop else _resolver(norma, tipo, numero, ano)
    except F.ErroLegislacao as e:
        return f"Erro: {e}"
    rotulo = "{} {}/{}".format(*(prop or alvo))

    async def trabalho() -> dict:
        return await H.historico(norma=alvo, proposicao=prop, emendas=emendas, buscar_emendas=buscar_emendas,
                                 limite_emendas=limite_emendas, deslocamento_emendas=deslocamento_emendas,
                                 tramitacao_completa=tramitacao_completa)
    try:
        r, tid = await TAREFAS.executar(trabalho, "legislacao_historico", rotulo)
    except (F.ErroLegislacao, RuntimeError) as e:
        return f"Erro: {e}"
    if tid:
        return _ok({"concluido": False, "tarefa_id": tid, "consulta": rotulo,
                    "aviso": f"A consulta passou de {TAREFAS.orcamento_s:.0f} s e continua em segundo plano. Chame "
                             f"legislacao_tarefa com tarefa_id='{tid}'; não repita esta chamada."})
    return _ok({"concluido": True, "consulta": rotulo, **r})


@server.tool(annotations=SO_LEITURA, meta={"anthropic/maxResultSizeChars": 120000})
async def legislacao_tarefa(
    tarefa_id: Annotated[str, Field(description="O tarefa_id devolvido por legislacao_historico.")],
    aguardar_s: Annotated[int, Field(ge=0, le=40, description="Quanto esperar pela conclusão antes de responder.")] = 30,
) -> str:
    """Recolhe o resultado de uma consulta que continuou em segundo plano (resposta com concluido=false). Use em vez de repetir a chamada original; se ainda estiver em andamento, chame de novo com o mesmo tarefa_id."""
    t = await TAREFAS.aguardar(tarefa_id, aguardar_s)
    if t is None:
        return f"Erro: não há tarefa '{tarefa_id}' neste servidor (expirou em 30 min ou o servidor reiniciou). Refaça a consulta."
    if t.estado == "em_andamento":
        return _ok({"concluido": False, "tarefa_id": t.id, "consulta": t.resumo,
                    "aviso": "Ainda em andamento: chame legislacao_tarefa de novo com o mesmo tarefa_id."})
    if t.estado == "falhou":
        e = None if t.task.cancelled() else t.task.exception()
        return f"Erro: {e}" if isinstance(e, F.ErroLegislacao) else f"Erro: a consulta falhou ({type(e).__name__}: {e})."
    return _ok({"concluido": True, "consulta": t.resumo, **t.task.result()})


def main() -> None:
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
