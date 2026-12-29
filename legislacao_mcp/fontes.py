"""
Fontes de legislação federal.

- Senado, dados abertos (legis.senado.leg.br/dadosabertos): ficha da norma e
  "vides", a lista das normas posteriores que alteraram, revogaram ou
  regulamentaram cada dispositivo. JSON sem chave. Códigos de tipo verificados
  em 03/10/2026: LEI, LCP, DEL, DEC, CON.
- Planalto (planalto.gov.br/ccivil_03): o texto. O endereço não segue um padrão
  único; tenta-se a lista de padrões conhecidos, preferindo a versão compilada
  (com as alterações incorporadas e o texto revogado riscado), e guarda-se o
  endereço achado. Página inexistente devolve 404 de verdade.
"""
from __future__ import annotations

import hashlib
import asyncio
import bisect
import codecs
import contextvars
import datetime
import json
import logging
import os
import re
import time
import weakref
from html.parser import HTMLParser
from pathlib import Path
from typing import NamedTuple

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)

SENADO = "https://legis.senado.leg.br/dadosabertos"
PLANALTO = "https://www.planalto.gov.br/ccivil_03"
CACHE = Path(os.environ.get("LEGISLACAO_CACHE", "~/Library/Caches/legislacao-mcp")).expanduser()
VALIDADE_TEXTO_S = 3 * 24 * 3600
VERSAO_CACHE = "v4"     # o que se guarda é o texto já limpo: mudou a limpeza, muda a versão (28/12/2026)
# O Planalto deixa pendurada a conexão de quem se apresenta como "curl/..." ou "python-httpx/..." (conferido em
# 10/12/2026: sem resposta em 20 s); com este cabeçalho, que identifica só a ferramenta, responde 200 em 1,4 s.
UA = "Mozilla/5.0 (Macintosh) legislacao-mcp/0.1"
CABECALHOS = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
              "Accept-Language": "pt-BR,pt;q=0.9"}
TIMEOUT = 40
# Planalto: cada página tem 8 s para conectar e 20 s para chegar; a busca inteira, 35 s, para caber com o Senado
# nos 60 s do Desktop. Pedidos em fila, com 0,3 s entre um e outro; erro de conexão repete uma vez (1 s depois)
# e 429/5xx uma vez (até 4 s depois); página que não chega no prazo não se repete: passa-se ao endereço seguinte.
TIMEOUT_PLANALTO = httpx.Timeout(20, connect=8)
PRAZO_PLANALTO_S = 35
RITMO_PLANALTO_S = 0.3
_TRANSPORTE_PLANALTO: httpx.AsyncBaseTransport | None = None     # os testes trocam por httpx.MockTransport
_dormir = asyncio.sleep
_relogio = time.monotonic

TIPOS = {"lei": "LEI", "lc": "LCP", "decreto-lei": "DEL", "decreto": "DEC", "constituicao": "CON",
         "ec": "EMC", "mp": "MPV"}

# Apelidos usados no escritório. Numeração conferida no Senado.
APELIDOS = {
    "codigo civil": ("lei", "10406", "2002"), "cc": ("lei", "10406", "2002"),
    "lei das sa": ("lei", "6404", "1976"), "lsa": ("lei", "6404", "1976"),
    "lei das sociedades anonimas": ("lei", "6404", "1976"), "lei das s.a.": ("lei", "6404", "1976"),
    "cpc": ("lei", "13105", "2015"), "codigo de processo civil": ("lei", "13105", "2015"),
    "cdc": ("lei", "8078", "1990"), "codigo de defesa do consumidor": ("lei", "8078", "1990"),
    "ctn": ("lei", "5172", "1966"), "codigo tributario nacional": ("lei", "5172", "1966"),
    "clt": ("decreto-lei", "5452", "1943"), "consolidacao das leis do trabalho": ("decreto-lei", "5452", "1943"),
    "lei de falencias": ("lei", "11101", "2005"), "lrf": ("lei", "11101", "2005"),
    "estatuto da me e epp": ("lc", "123", "2006"), "simples nacional": ("lc", "123", "2006"),
    "lgpd": ("lei", "13709", "2018"), "marco civil da internet": ("lei", "12965", "2014"),
    "lei anticorrupcao": ("lei", "12846", "2013"), "lei de defesa da concorrencia": ("lei", "12529", "2011"),
    "lei do registro de empresas": ("lei", "8934", "1994"), "lei de arbitragem": ("lei", "9307", "1996"),
    "lei da liberdade economica": ("lei", "13874", "2019"), "marco legal das startups": ("lc", "182", "2021"),
    "lei de locacoes": ("lei", "8245", "1991"), "lei do mercado de capitais": ("lei", "6385", "1976"),
    "constituicao": ("constituicao", "", "1988"), "cf": ("constituicao", "", "1988"),
}


class ErroLegislacao(Exception):
    pass


def _cliente(timeout: float = TIMEOUT) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, headers=CABECALHOS, follow_redirects=True)


# ---------------- Senado ----------------

async def senado(caminho: str, params: dict | None = None) -> dict:
    try:
        async with _cliente() as c:
            r = await c.get(f"{SENADO}/{caminho}", params=params, headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        raise ErroLegislacao(f"O Senado não respondeu: {type(e).__name__}.") from None
    if r.status_code >= 400:
        raise ErroLegislacao(f"O Senado recusou a consulta (HTTP {r.status_code}).")
    try:
        return r.json()
    except ValueError:
        raise ErroLegislacao("Resposta inesperada do Senado.") from None


def _lista(x) -> list:
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


async def ficha(tipo: str, numero: str, ano: str) -> dict:
    cod = TIPOS[tipo]
    params = {"tipo": cod, "ano": ano}
    # MP reeditada (2.200-2/2001): o Senado guarda o número-base e põe a reedição no nome.
    base, _, reedicao = (numero or "").partition("-")
    if base:
        params["numero"] = base
    docs: list = []
    # Em 28/12/2026 o Senado respondia lista vazia para o Código Civil e a LC 214/2025, que ele tem; com a versão do serviço
    # no pedido, a mesma consulta trazia a norma. Vazio, então, se pergunta de novo antes de valer.
    for extra in ({}, {"v": "3"}):
        j = await senado("legislacao/lista", params | extra)
        docs = _lista((j.get("ListaDocumento", {}).get("documentos") or {}).get("documento"))
        if docs:
            break
    if reedicao:
        docs = [d for d in docs if str(d.get("norma", "")).startswith(f"{cod}-{base}-{reedicao}-")]
    elif tipo == "mp":
        docs = [d for d in docs if re.match(rf"{cod}-{base}-\d{{4}}-", str(d.get("norma", "")))] or docs
    if not docs:
        raise ErroLegislacao(f"O Senado respondeu sem registro de {tipo} {numero}/{ano}: a norma pode não estar na base dele, ou a "
                             "resposta pode ter falhado.")
    try:
        det = await senado(f"legislacao/{docs[0]['id']}")
        d = _lista(det["DetalheDocumento"]["documentos"]["documento"])[0]
    except (AttributeError, IndexError, KeyError, TypeError):
        d = None
    if not isinstance(d, dict):                                     # o texto do Planalto sai do mesmo jeito, com o aviso
        raise ErroLegislacao("O Senado respondeu em formato inesperado.")
    return d


def alteracoes(det: dict, artigo: str | None = None, maximo: int | None = 30) -> list[dict]:
    """As normas posteriores que atingiram a norma (ou só o artigo pedido). `maximo` limita os dispositivos mostrados
    por norma; quem analisa o conteúdo pede todos (None)."""
    alvo = None
    if artigo:
        alvo = _rotulo(artigo)
    saida = []
    for v in _lista((det.get("vides") or {}).get("vide")):
        itens = [i for i in _lista((v.get("itens") or {}).get("item"))]
        if alvo:
            itens = [i for i in itens if alvo in _artigos_do_senado(i.get("dispositivo") or "")]
            if not itens:
                continue
        saida.append({
            "norma": v.get("nomeNormaPosterior"), "data": v.get("datAssinatura"),
            "efeito": v.get("comentario"),
            "dispositivos": [f"{(i.get('dispositivo') or '').strip()} ({i.get('comentario')})" for i in itens][:maximo],
        })
        if maximo and len(itens) > maximo:
            saida[-1]["dispositivos_omitidos"] = len(itens) - maximo
    return saida


def _artigos_do_senado(dispositivo: str) -> list[str]:
    """Rótulos dos artigos do endereço, "22-A" para "Art. 22-A, § 1" e também para "Art. 22A"; em "Art. 5 e Art. 6", o "e" é
    conjunção."""
    return [m[1].replace(".", "") + (f"-{m[2].upper()}" if m[2] else "")
            for m in re.finditer(r"(?i)\bart\.?\s*(\d+(?:\.\d{3})*)(?:\s?[º°])?(?:(?:\s?-)?([a-z]{1,2})(?![\w-]))?(?![\d-])", dispositivo)]


# O "o" do ordinal só se aceita minúsculo e até o 9 ("5o" e, em texto copiado da página, "4 o -A"): em "337O" pode ser a letra do
# art. 337-O do Código Penal.
# Duas letras só coladas ao hífen e começadas por A ou B (22-AB): "5º - II" é inciso, "5º - CF" é a Constituição.
_ARTIGO_PEDIDO = re.compile(r"(?:[Aa][Rr][Tt](?:[Ii][Gg][Oo])?\b\.?\s*)?(\d{1,3}(?:\.\s?\d{3})+|\d+)(?:\.?\s?[º°]|(?<=\b\d)(?:o|\s?o(?![A-Za-z])))?"
                            r"(?:\s?[-‐‑–\u2014]\s?([A-Za-z])|[-‐‑–\u2014]?([ABab][A-Za-z])|([A-Za-z]))?\.?")


def numero_do_artigo(artigo: str) -> str:
    """'art. 1.052-A' vira '1052-A'. Parágrafo, inciso ou ADCT junto do número é erro com instrução: antes, "50, § 1º"
    respondia que o artigo não existia, e no Senado virava "501"; e "5º II" virava o art. 5º-II, e "1.2", o art. 12."""
    m = _ARTIGO_PEDIDO.fullmatch(str(artigo).strip(" \"'“”-"))              # "1845" entre aspas e "1082-" já chegaram assim
    # zero não é artigo; "O" ou "o" colado sem hífen pode ser ordinal ou letra, e trocar um pelo outro troca o artigo
    if m and int(re.sub(r"\D", "", m[1])) and not (m[1].startswith("0") and "." in m[1]) and m[4] not in ("O", "o"):
        letra = (m[2] or m[3] or m[4] or "").upper()
        return str(int(re.sub(r"\D", "", m[1]))) + (f"-{letra}" if letra else "")
    if re.search(r"(?i)[úu]nico", str(artigo)) and not re.search(r"\d", str(artigo)):
        raise ErroLegislacao("Este conector só localiza artigo com número: norma de artigo único se lê na fonte, cujo endereço "
                             "legislacao_norma informa.")
    if re.search(r"(?i)adct|constitucionais\s+transit", str(artigo)):
        raise ErroLegislacao(f"Para '{artigo}', informe só o número em 'artigo', norma='constituição' e parte='anexo' (o ADCT).")
    if re.search(r"(?i)transit", str(artigo)):                     # o art. 2.028 do Código Civil também é disposição transitória
        raise ErroLegislacao(f"Para '{artigo}', informe só o número em 'artigo' e mantenha a mesma norma. Só para o ADCT da "
                             "Constituição use norma='constituição' e parte='anexo'.")
    raise ErroLegislacao(f"Não reconheci o artigo '{artigo}'. Informe só o número ('50', '1.033') e, em artigo acrescido, a letra "
                         "com hífen ('1.052-A', '337-O'): parágrafos, incisos e alíneas vêm no texto do artigo.")


_MUDA_TEXTO = re.compile(r"\((?:Alteração|Acréscimo|Revogação|Revogação de Parte do Texto|Supressão|Renumeração)\)$")
_ESPECIES = r"Lei\s+Complementar|Lei|Decreto-?\s?lei|Decreto|Medida\s+Provis[óo]ria|Emenda\s+Constitucional"
_CITA_NORMA = re.compile(rf"(?i)\b({_ESPECIES})\s+n\s?[º°o.]*\s*(\d[\d.]*(?:-\d+)?)([^()\n;]*)")
_VERBO_DE_ALTERACAO = (r"Reda[çc][ãa]o\s+dada|Nova\s+reda[çc][ãa]o|Inclu[íi]d|Acrescid|Acrescentad|Revogad|Renumerad|Alterad|Suprimid|"
                       r"Transformad|Restabelecid|Substitu[íi]d")
# A nota só com o nome da norma, "(Lei nº 9.639, de 1998)", vale se for exata e fechar a linha: "(Lei nº 9, de 2026, art. 4º)" cita
_NOTA = re.compile(rf"(?im)\(\s*((?:{_VERBO_DE_ALTERACAO})[^()\n]*)|\(\s*((?:{_ESPECIES})\s+n\s?[º°o.]*\s*\d[\d.]*(?:-\d+)?,?\s*de\s+[\d./]+)\s*\)\W*$"
                   rf"|\b((?:{_VERBO_DE_ALTERACAO})[^()\n]{{0,160}})")


def _data(s: str | None) -> tuple[int, int, int]:
    m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", s or "")
    return (int(m[3]), int(m[2]), int(m[1])) if m else (0, 0, 0)


def _normas_citadas(texto: str) -> list[tuple[str, str, int | None]]:
    """(espécie, número sem pontos, ano) de cada norma citada em nota de alteração: "(Redação dada pela Lei nº ...)".
    "Vide", regulamentação, valor em dinheiro e citação no corpo do artigo não provam que a mudança está no texto."""
    saida = []
    for nota in _NOTA.finditer(texto):
        for m in _CITA_NORMA.finditer(nota[1] or nota[2] or nota[3]):
            anos = re.findall(r"(?<!\d)(\d{4})(?!\d)", m[3].partition(" pel")[0])
            saida.append((_especie(m[1]), re.sub(r"\D", "", m[2]), int(anos[0]) if anos else None))
    return saida


def _especie(s: str) -> str:
    return re.sub(r"[\s-]+", "", s.lower()).replace("ó", "o")


def _romano(s: str) -> int:
    v = [{"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}[c] for c in s]
    return sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))


def _caminho_do_senado(dispositivo: str) -> tuple[str, ...] | None:
    """"Art. 3, § 4, Inciso 5, Alínea a (Alteração)" vira ("§4", "i5", "aa"); "Art. 3" é (), o artigo inteiro; None quando
    o endereço tem parte que não se entende ("§§ 1 e 2"), e então nenhuma nota da página serve de prova."""
    c = []
    for x in dispositivo.rpartition(" (")[0].lower().replace("º", "").split(",")[1:]:
        x = x.strip()
        if m := re.fullmatch(r"(?:(§)|(inciso)|(al[íi]nea)|(item))\s*([\w-]+)", x):
            valor = m[5]
            if m[2] and (r := re.fullmatch(r"([ivxlcdm]+)((?:-\w+)?)", valor)):
                valor = str(_romano(r[1].upper())) + r[2]
            c.append(("§" if m[1] else "i" if m[2] else "a" if m[3] else "t") + valor)
        elif x.startswith("parágrafo"):
            c.append("§único")
        elif x == "caput":
            c.append("caput")
        elif x and x != "apenas o caput":                               # "Art. 89, § 4, apenas o Caput": o próprio § 4
            return None
    return tuple(c if not c or c[0] == "caput" or c[0][0] == "§" else ["caput", *c])


# "§ 1º-A Regra", "§ 1º-A."; mas "§ 1º - A multa" e "§ 1º-A multa" são o § 1º, com a frase começando por "A"
_PREFIXOS = (("§", re.compile(r"§\s*(\d+)\s*[º°o]?\s*(-[A-Z](?=\s*(?:[.(–-]|$)|\s+[A-ZÀ-Ý\"“]))?|(Par[áa]grafo\s+[úu]nico)")),
             ("i", re.compile(r"([IVXLCDM]+)(-[A-Z])?\s*[-–.)]")), ("a", re.compile(r"([a-z]{1,2})(-[A-Z])?\s*\)")),
             ("t", re.compile(r"(\d+)\s*[.)-]")))
# parágrafo ou inciso que começa no meio da linha (CLT, art. 625-A): depois de fim de frase, com rótulo e maiúscula
_NO_MEIO = re.compile(r"(?<=[.:;)])(?<!revogado:)[ ]+(?=(?:§\s*\d+\s*[º°o]|Parágrafo único)(?:-[A-Z])?\s*[-–.]?\s*[A-ZÀ-Ý])|(?<=[:;])(?<!revogado:)[ ]+(?=[IVXLC]+\s+[-–]\s)")


def _pedacos(linha: str) -> list[str]:
    """A linha dividida nos dispositivos que ela junta, cada pedaço com a marca de riscado aberta e fechada."""
    saida, aberta = [], False
    for p in _NO_MEIO.split(linha):
        p = (MARCA if aberta else "") + p
        aberta = p.rfind(MARCA) > p.rfind("]]")
        saida.append(p + ("]]" if aberta else ""))
    return saida


_ABRE_LISTA = re.compile(r":(?:\s|\]\]|\([^()]*\))*$")


def _dispositivos_do_bloco(bloco: str) -> list[tuple[tuple[str, ...], str, str]]:
    """[(caminho como o de _caminho_do_senado, trecho, trecho sem rótulo e sem marcas)] de cada dispositivo do artigo."""
    saida, atual, mae, antes = [], ("caput",), ("caput",), ""
    for linha in (p for x in bloco.split("\n") for p in _pedacos(x)):
        nua, fim = _sem_marcas(linha), 0
        if lido := _ler_rotulo(nua, 0):
            nua, atual = nua[lido[2]:].lstrip(" .-–"), ("caput",)
        for tipo, padrao in _PREFIXOS:
            m = padrao.match(nua)
            if not m:
                continue
            fim = m.end()
            if tipo == "§":
                atual = ("§único" if m[3] else "§" + m[1] + (m[2] or "").lower(),)
            else:
                valor = str(_romano(m[1])) if tipo == "i" else m[1]
                if tipo == "i":
                    if len(atual) == 2 and atual[1][0] == "a":          # "a) conciliar e julgar:" abre incisos (CLT, art. 652);
                        mae = atual if _ABRE_LISTA.search(antes) else atual[:1]     # "b) revogada." não (CLT, art. 433)
                    elif atual[:2] != mae:
                        mae = atual[:1]
                    atual = mae
                elif tipo == "a" and len(mae) == 2 and mae[0] == atual[0] and len(valor) == 1 and ord(valor) == ord(mae[1][1]) + 1:
                    atual = mae = (mae[0], "a" + valor)                 # e a alínea b que volta depois deles
                atual = (*(x for x in atual if tipo == "i" or x[0] in "c§i" or (tipo == "t" and x[0] == "a")),
                         tipo + valor + (m[2] or "").lower() if tipo != "t" else tipo + valor)
            break
        saida.append((atual, linha, nua[fim:]))
        antes = linha if linha.strip() else antes
    return saida


def _tem_texto(linha: str, corpo: str) -> bool:
    """Se sobra redação vigente no dispositivo, tirados o rótulo, as notas e o riscado: "É de 5%." é redação."""
    if MARCA in linha:                                                  # o rótulo pode estar fora do risco: "§ 1º [[...]]"
        corpo = _so_vigente(linha).strip()
        if lido := _ler_rotulo(corpo, 0):
            corpo = corpo[lido[2]:].lstrip(" .-–")
        corpo = next((corpo[m.end():] for _, p in _PREFIXOS if (m := p.match(corpo))), corpo)
        corpo = re.sub(r"^\s*(?:§|Art\b\.?)?\s*[\d.]*\s?[º°]?(?=\W*$)", "", corpo)
    corpo = re.sub(r"\([^()]*\)|(?i:vig[êe]ncia|(?:revogad|vetad|suprimid)[oa]s?\b(?=\W*$|\s+(?:pel[ao]s?|por|n[ao]s?|em|conforme)\b)[^\n]*)", "", corpo)
    return re.search(r"\w", corpo) is not None


def nao_incorporadas(alt: list[dict], bloco: str, desde_ano: int) -> list[dict]:
    """Normas que, para o Senado, mudaram o texto do artigo e que o Planalto não mostra no dispositivo mudado: vigência
    futura ou compilação atrasada (CLT, art. 392, e a Lei 15.371/2026, em 28/12/2026). Cada uma traz só os dispositivos
    sem a nota e "so_riscada", se a única nota está em redação riscada. Não se aponta a mudança do dispositivo que já
    traz outra, posterior e em vigor, do mesmo dispositivo ou do artigo inteiro. `alt` deve vir com todos os dispositivos."""
    vigentes: list[tuple[tuple[str, ...], tuple]] = []
    riscadas: list[tuple[tuple[str, ...], tuple]] = []
    adiadas: list[tuple[tuple[str, ...], tuple]] = []                   # nota de redação que ainda pode não valer
    com_texto: list[tuple[str, ...]] = []                               # dispositivos com texto não riscado, além das notas
    for caminho, linha, corpo in _dispositivos_do_bloco(bloco):
        if _tem_texto(linha, corpo):
            com_texto.append(caminho)
        ativa = _so_vigente(linha)
        ativo = _normas_citadas(ativa)
        vigentes += [(caminho, n) for n in ativo]
        if nota_de_vigencia(ativa) and traz_data_futura(ativa):
            adiadas += [(caminho, n) for n in ativo]
        riscadas += [(caminho, n) for n in _normas_citadas(_sem_marcas(linha)) if n not in ativo]
    mudam = [(a, d, _caminho_do_senado(d)) for a in alt for d in dict.fromkeys(a["dispositivos"]) if _MUDA_TEXTO.search(d)]

    def consta(a: dict, caminho: tuple[str, ...] | None, notas: list) -> bool:
        m = _CITA_NORMA.match(a["norma"] or "")
        if not m or caminho is None:
            return False
        esp, num, ano = _especie(m[1]), re.sub(r"\D", "", m[2]), _data(a["data"])[0]
        # A nota do próprio dispositivo ou de um que ele contém. A do § 1º nada diz do inciso II dele: a lei pode ter mudado
        # os dois, e a página trazer só uma das mudanças.
        return any((e, n) == (esp, num) and y in (None, ano) and c[:len(caminho)] == caminho for c, (e, n, y) in notas)

    def ja_saiu(d: str, caminho: tuple[str, ...] | None) -> bool:
        """O dispositivo revogado, suprimido ou renumerado já não está lá, ou está riscado: o texto mostra a mudança."""
        return caminho is not None and re.search(r"\((?:Revogação|Supressão|Renumeração)\)$", d) is not None and not any(
            c[:len(caminho)] == caminho for c in com_texto)

    mostradas = [(_data(a["data"]), c) for a, _, c in mudam if consta(a, c, vigentes) and not consta(a, c, adiadas)]
    saida: dict[tuple, dict] = {}
    for a in alt:
        if _data(a["data"])[0] < desde_ano or not re.match(r"(?:Lei|Decreto|Medida|Emenda)", a["norma"] or ""):
            continue
        faltam = [(d, c) for x, d, c in mudam if x is a and not consta(a, c, vigentes) and not ja_saiu(d, c)
                  and not any(quando > _data(a["data"]) and outro in (c, ()) for quando, outro in mostradas)]
        if faltam:                                                      # o Senado às vezes repete a norma em dois registros
            r = saida.setdefault((a["norma"], a["data"]), {**a, "dispositivos": [], "so_riscada": True})
            r["dispositivos"] = list(dict.fromkeys(r["dispositivos"] + [d for d, _ in faltam]))
            r["so_riscada"] = r["so_riscada"] and all(consta(a, c, riscadas) for _, c in faltam)
    return list(saida.values())


# "(P rodução de efeitos)" e "(Produçã o de efeitos)" estão assim em páginas do Planalto
_VIGENCIA = r"(?:vig[êe]ncia|p\s?rodu[çc][ãa]\s?o\s+de\s+efeitos?)"
_NOTA_VIGENCIA = re.compile(rf"(?im)\(\s*(?:vide\s+)?{_VIGENCIA}\b[^()\n]*\)"
                            rf"|(?:^|[).;:\]])\s*{_VIGENCIA}(?:\s+encerrada)?\s*(?=$|[(\[.])"
                            rf"|(?:^|[).;\]])\s*{_VIGENCIA}\s*(?::|em\b|a\s+partir\b|a\s+contar\b|até\b|desde\b|ap[óo]s\b)(?=[^\n]{{0,40}}\d)")


def nota_de_vigencia(bloco: str) -> bool:
    """Se há, fora do texto riscado, a nota editorial "(Vigência)", "Produção de efeitos" ou "Vigência a partir de
    1º/1/2028", em qualquer caixa. A palavra no corpo do artigo ("prorroga-se a vigência do contrato") não conta."""
    return _NOTA_VIGENCIA.search(_so_vigente(bloco)) is not None


def hoje() -> datetime.date:
    """O dia em Brasília, qualquer que seja o fuso do computador: em UTC, o aviso de vigência acabaria três horas antes."""
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).date()


_MESES = {m: i for i, m in enumerate("janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split(), 1)}
_MESES["marco"] = 3
_DATA_ESCRITA = re.compile(rf"(?i)(\d{{1,2}})\s?[º°o]?\s*(?:de\s+({'|'.join(_MESES)})\s+de\s+|[/.](\d{{1,2}})[/.])(\d{{4}})")
_POR_EXTENSO = {"primeiro": 1, "segundo": 2, "terceiro": 3, "quarto": 4, "quinto": 5, "sexto": 6, "sétimo": 7, "oitavo": 8, "nono": 9,
                "décimo": 10, "catorze": 14, "cem": 100, "cento": 100, "duzentos": 200, "trezentos": 300, "quatrocentos": 400} | {
    x: i for i, x in enumerate("um dois três quatro cinco seis sete oito nove dez onze doze treze quatorze quinze dezesseis dezessete "
                               "dezoito dezenove".split(), 1)} | {
    x: 10 * i for i, x in enumerate("vinte trinta quarenta cinquenta sessenta setenta oitenta noventa".split(), 2)}
_PRAZO = re.compile(r"(?i)(\d+|\b(?:[a-zê]+ e ){0,2}[a-zêé]+)\s*(?:\([^()]*\)\s*)?(dias|m[êe]s(?:es)?|anos?)\b")


def _datas(texto: str) -> list[datetime.date]:
    saida = []
    for m in _DATA_ESCRITA.finditer(texto):
        try:
            saida.append(datetime.date(int(m[4]), _MESES[m[2].lower()] if m[2] else int(m[3]), int(m[1])))
        except ValueError:
            pass
    return saida


def traz_data_futura(texto: str) -> bool:
    """Se o trecho cita dia que ainda não chegou, ou ano posterior ao corrente ("exercício de 2029")."""
    return any(d > hoje() for d in _datas(texto)) or any(
        int(a) > hoje().year for a in re.findall(r"(?<![\d.,/-])(20\d\d)(?![\d-]|[.,]\d)", _DATA_ESCRITA.sub(" ", texto)))


def _prazo_por_correr(texto: str, publicada: datetime.date | None) -> bool:
    """Se o prazo contado da publicação ("após decorridos 180 dias", "primeiro dia do quarto mês subsequente") ainda pode
    estar correndo. Mês vale 31 dias, e há dez dias de folga, porque a data da publicação nem sempre se lê."""
    if publicada is None:
        return False
    fim = 31 if re.search(r"(?i)\bprimeiro\s+dia\s+do\s+m[êe]s\s+(?:imediatamente\s+)?(?:subseq|seguinte)", texto) else 0
    for m in _PRAZO.finditer(texto):
        if (re.match(r"(?i)[^.;\n]{0,60}publica", texto[m.end():m.end() + 70])
                or re.search(r"(?i)publica[^.;\n]{0,30}ap[óo]s\s+(?:decorridos?\s+)?$", texto[max(0, m.start() - 70):m.start()])):
            n = int(m[1]) if m[1].isdigit() else sum(_POR_EXTENSO.get(x, 0) for x in m[1].lower().split(" e "))
            fim = max(fim, n * {"d": 1, "m": 31, "a": 366}[m[2][0].lower()])
    return fim > 0 and publicada + datetime.timedelta(days=min(fim, 36500) + 10) > hoje()


_CLAUSULA_DE_VIGENCIA = re.compile(r"(?i)\b(?:est[ae]|[oa]\s+presente)\s+(?:lei|medida|decreto|emenda|c[óo]digo|consolida|ato)\b[^\n]{0,120}?"
                                   r"\b(?:entr(?:a|ar[áa]|am)\s+em\s+vigor|vigorar[áa]|produ(?:z|zir[áa])\s+(?:seus\s+)?efeitos?)")


def vigencia_por_vir(texto: str, ano: str | None = None) -> dict | None:
    """{"onde", "trecho"} quando a nota do alto da página ou a cláusula de vigência da própria norma ("Esta Lei entra em
    vigor...") traz data que ainda não chegou ou prazo que pode estar correndo: MP 1.399/2026, art. 19, e LC 214/2025,
    art. 544. O alcance por dispositivo não se interpreta: quem lê confere. O prazo se conta da publicação que a página
    informa ou da assinatura; sem data do ano pedido no título, do último dia de `ano`: na dúvida, avisa. "estimado" diz
    que só há prazo, contado com folga."""
    abre = [a for a in _abertura_de_artigos(texto) if not a["citado"]]
    topo = _so_vigente(texto[:min(5000, abre[0]["pos"] if abre else 5000)])
    data = re.search(r"(?im)^\s*[A-ZÀ-Ý][^\n]{0,80}?\bn[^\n]{0,40}?,\s*de\s+([^\n]{8,40})", topo)
    assinada = next(iter(_datas(data[1])), None) if data else None
    if re.fullmatch(r"\d{4}", ano or "") and int(ano or 0) and (assinada is None or assinada.year < int(ano or 0)):
        assinada = min(datetime.date(int(ano or 0), 12, 31), hoje())  # data ausente ou de outro documento
    if assinada and (dou := re.search(r"(?i)não substitui o publicado no D\.?O\.?U\.?[^\d\n]{0,15}([\d./]{8,10})", texto)):
        assinada = max([assinada, *(d for d in _datas(dou[1]) if (d - assinada).days < 60)])
    for linha in topo.split("\n"):
        if re.match(rf"(?i)\W*{_VIGENCIA}", linha) and nota_de_vigencia(linha) and (
                traz_data_futura(linha) or _prazo_por_correr(linha, assinada)):
            return {"onde": "nota do alto da página", "trecho": linha.strip()[:300], "estimado": not traz_data_futura(linha)}
    for i, a in enumerate(abre):
        bloco = texto[a["pos"]:abre[i + 1]["pos"] if i + 1 < len(abre) else len(texto)]
        if not _CLAUSULA_DE_VIGENCIA.search(bloco):
            continue
        linhas = [x.strip() for x in _so_vigente(_sem_encerramento(bloco)).split("\n") if x.strip()]
        for k, linha in enumerate(linhas):
            if _CLAUSULA_DE_VIGENCIA.search(linha) and not _ABRE_ASPA.match(linha):
                adiante, segue = [], False
                for x in linhas[k:]:
                    segue = traz_data_futura(x) or _prazo_por_correr(x, assinada) or (segue and not re.match(r"[IVXLC]+\s*[-–]", x))
                    if segue:                                           # com as alíneas do inciso que termina em dois-pontos
                        adiante.append(x)
                if adiante:
                    trecho = " / ".join(dict.fromkeys([linha, *adiante]))
                    return {"onde": f"art. {a['rotulo']}", "trecho": trecho[:600] + (" [...]" if len(trecho) > 600 else ""),
                            "estimado": not any(traz_data_futura(x) for x in adiante)}
    return None


def revogacao_da_norma(alt: list[dict]) -> str | None:
    """"Lei nº 14.133 de 01/04/2021", se o Senado registra a revogação da norma no todo."""
    return next((a["norma"] for a in reversed(alt) if re.search(r"(?i)revogação.*norma no todo", a["efeito"] or "")
                 and "provis" not in (a["efeito"] or "").lower()), None)


def fim_da_mp(alt: list[dict]) -> str | None:
    """"vigência encerrada (Ato ... nº 92 de 30/07/2020)" ou "rejeição (...)": como o Senado registra a MP que não virou lei."""
    for a in reversed(alt):
        if (m := re.search(r"(?i)declaração de (vigência encerrada|rejeição)", a["efeito"] or "")) and not a["dispositivos"]:
            return f"{m[1].lower()} ({a['norma']})"
    return None


# ---------------- Planalto ----------------

def _faixa_ato(ano: int) -> str | None:
    for ini in (2004, 2007, 2011, 2015, 2019, 2023, 2027):
        fim = ini + (2 if ini == 2004 else 3)
        if ini <= ano <= fim:
            return f"_ato{ini}-{fim}"
    return None


def candidatos(tipo: str, numero: str, ano: str) -> list[str]:
    n, a = re.sub(r"\D", "", numero), int(ano)
    bases: list[str] = []
    ato = _faixa_ato(a)
    pontuado = f"{int(n):,}".replace(",", ".") if n else n      # 10825 -> 10.825
    if tipo == "lei":
        if ato:
            bases += [f"{ato}/{a}/lei/l{n}", f"{ato}/{a}/lei/l{pontuado}"]
        if a == 2001:
            bases.append(f"leis/leis_2001/l{n}")
        if 2000 <= a <= 2003:
            bases += [f"leis/{a}/l{n}", f"leis/{a}/l{pontuado}"]
        bases.append(f"leis/l{n}")
        if a < 1890:                                                # leis do Império: o Código Comercial é leis/lim/lim556.htm
            return [f"{PLANALTO}/leis/lim/lim{n}.htm"] + _com_sufixos(bases)
        if a < 2004:                                                # Lei 8.666/1993: só existe leis/l8666cons.htm
            return _com_sufixos(bases) + [f"{PLANALTO}/leis/l{n}cons.htm"]
    elif tipo == "lc":
        bases.append(f"leis/lcp/lcp{n}")
    elif tipo == "decreto-lei":
        # Raiz (códigos e normas-tronco: CLT, CP, CPP, LINDB) e a pasta do período, onde o arquivo tem 4 ou 3
        # dígitos (1965-1988/del2398, 1937-1946/del093). O número recomeçou em 1965: a conferência do cabeçalho
        # separa o DL 25/1937 (raiz) do DL 25/1966 (1965-1988). Sufixo antes da pasta: versão compilada primeiro.
        nomes = list(dict.fromkeys([f"del{n.zfill(4)}", f"del{n}"]))
        pasta = _pasta_decreto_lei(a)
        if pasta:
            nomes_p = list(dict.fromkeys([f"del{n.zfill(4)}", f"del{n.zfill(3)}", f"del{n}"]))
            pastas = [f"decreto-lei/{x}" for x in nomes] + [f"{pasta}/{x}" for x in nomes_p]
        else:
            pastas = [f"decreto-lei/{x}" for x in nomes]
        return _com_sufixos(pastas, por_sufixo=True)
    elif tipo == "decreto":
        if ato:
            bases.append(f"{ato}/{a}/decreto/d{n}")
        if 2000 <= a <= 2003:
            bases.append(f"decreto/{a}/d{n}")
        bases += [f"decreto/d{n}", f"decreto/antigos/d{n}"]
        if len(n) < 4:
            bases += [f"decreto/d{n.zfill(4)}", f"decreto/antigos/d{n.zfill(4)}"]
    elif tipo == "constituicao":
        bases.append("constituicao/constituicao")
    elif tipo == "ec":
        bases.append(f"constituicao/emendas/emc/emc{n}")
    elif tipo == "mp":
        reed = numero.partition("-")[2]
        nr = f"{n[:len(n) - len(reed)]}-{reed}" if reed else n          # 2200-2 -> "2200-2"
        if ato:
            bases.append(f"{ato}/{a}/mpv/mpv{nr}")
        if a <= 2001:
            bases += [f"mpv/antigas_{a}/{nr}", f"mpv/Antigas_{a}/{nr}"]
        bases.append(f"mpv/{nr}")
    return _com_sufixos(bases)


_SUFIXOS = ("compilado", "compilada", "consol", "")


def _com_sufixos(bases: list[str], por_sufixo: bool = False) -> list[str]:
    pares = [(b, s) for s in _SUFIXOS for b in bases] if por_sufixo else [(b, s) for b in bases for s in _SUFIXOS]
    return list(dict.fromkeys(f"{PLANALTO}/{b}{s}.htm" for b, s in pares))


def _pasta_decreto_lei(ano: int) -> str | None:
    """Decreto-lei federal só houve em 1937-1946 e 1965-1988; o Planalto tem uma pasta e um índice para cada período."""
    if 1937 <= ano <= 1946:
        return "decreto-lei/1937-1946"
    if 1965 <= ano <= 1988:
        return "decreto-lei/1965-1988"
    return None


def enderecos_no_indice(indice_html: str, pasta: str, numero: str) -> list[str]:
    """Endereços que o índice do período (_quadro.htm) dá para o decreto-lei, já com as variantes compiladas.
    O índice aponta para a raiz ("../Del5452.htm") ou para a própria pasta ("Del2398.htm", "Del093.htm")."""
    n = str(int(re.sub(r"\D", "", numero) or 0))
    saida = []
    for g in re.findall(r"""href\s*=\s*(?:"([^"#]+)"|'([^'#]+)'|([^\s>"'#]+))""", indice_html, re.I):
        href = next(x for x in g if x)
        m = re.fullmatch(rf"(\.\./)?del0*{n}(?:compilado|compilada)?\.htm", href.strip(), re.I)
        if not m:
            continue
        nome = re.sub(r"(?i)(compilado|compilada)?\.htm$", "", href.strip().split("/")[-1]).lower()
        base = f"decreto-lei/{nome}" if m.group(1) else f"{pasta}/{nome}"
        saida.append(base)
    return _com_sufixos(list(dict.fromkeys(saida)))


def _caminho_cache(chave: str, ext: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / (hashlib.sha1(f"{VERSAO_CACHE}:{chave}".encode()).hexdigest()[:16] + ext)


# Se o texto da última chamada de texto_planalto, nesta tarefa, veio do que estava guardado em vez de ser baixado.
DE_COPIA_GUARDADA: contextvars.ContextVar[bool] = contextvars.ContextVar("de_copia_guardada", default=False)


class _SemTempo(Exception):
    pass


_RITMO: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, tuple[asyncio.Lock, list[float]]]" = \
    weakref.WeakKeyDictionary()


def _trava_planalto() -> tuple[asyncio.Lock, list[float]]:
    """Uma fila por laço de eventos: pedidos ao Planalto um de cada vez, com RITMO_PLANALTO_S entre eles."""
    laco = asyncio.get_running_loop()
    if laco not in _RITMO:
        _RITMO[laco] = (asyncio.Lock(), [0.0])
    return _RITMO[laco]


async def _pedir_planalto(c: httpx.AsyncClient, url: str, prazo: float) -> httpx.Response | None:
    """A resposta HTTP, ou None se a rede falhou (conexão recusada, reset, tempo esgotado)."""
    trava, ultimo = _trava_planalto()
    for tentativa in range(2):
        if prazo - _relogio() <= 1:
            raise _SemTempo
        async with trava:
            espera = RITMO_PLANALTO_S - (_relogio() - ultimo[0])
            if espera > 0:
                await _dormir(espera)
            restante = prazo - _relogio()
            if restante <= 1:
                raise _SemTempo
            ultimo[0] = _relogio()
            t = httpx.Timeout(min(TIMEOUT_PLANALTO.read, restante), connect=min(TIMEOUT_PLANALTO.connect, restante))
            try:
                r = await c.get(url, timeout=t)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError, httpx.ReadError):
                if tentativa == 0:
                    await _dormir(1)
                    continue
                return None
            except httpx.HTTPError:          # ReadTimeout e afins: não insiste na mesma página
                return None
        if r.status_code in (429, 500, 502, 503, 504) and tentativa == 0:
            try:
                pausa = float(r.headers.get("Retry-After", "1.5"))
            except ValueError:
                pausa = 1.5
            await _dormir(min(max(pausa, 0.5), 4))
            continue
        return r
    return r


async def _indice_decreto_lei(c: httpx.AsyncClient, pasta: str, prazo: float) -> str | None:
    """O _quadro.htm do período (cerca de 1 MB), guardado pelo mesmo prazo do texto."""
    arq = _caminho_cache(f"indice:{pasta}", ".html")
    if arq.exists() and time.time() - arq.stat().st_mtime < VALIDADE_TEXTO_S:
        return arq.read_text(encoding="utf-8")
    r = await _pedir_planalto(c, f"{PLANALTO}/{pasta}/_quadro.htm", prazo)
    if r is None or r.status_code != 200:
        return None
    h = _decodificar(r.content)
    arq.write_text(h, encoding="utf-8")
    return h


async def texto_planalto(tipo: str, numero: str, ano: str) -> tuple[str, str]:
    """(url, texto limpo) da versão compilada quando existe. A página só é aceita se o cabeçalho não disser
    outro número ou outro ano (conferir_cabecalho); o que está guardado é conferido de novo na leitura."""
    chave = f"{tipo}:{numero}:{ano}"
    meta = _caminho_cache(chave, ".json")
    txt = _caminho_cache(chave, ".txt")
    guardado = None
    DE_COPIA_GUARDADA.set(False)
    if meta.exists() and txt.exists():
        url_g = json.loads(meta.read_text())["url"]
        texto_g = txt.read_text(encoding="utf-8")
        if conferir_cabecalho(texto_g, tipo, numero, ano) is not False:
            if time.time() - txt.stat().st_mtime < VALIDADE_TEXTO_S:
                DE_COPIA_GUARDADA.set(True)
                return url_g, texto_g
            guardado = url_g                    # vencido: tenta primeiro o endereço que já deu certo
    prazo = _relogio() + PRAZO_PLANALTO_S
    falhas_rede, outra_norma, tentadas = [], [], set()
    async with httpx.AsyncClient(headers=CABECALHOS, follow_redirects=True, timeout=TIMEOUT_PLANALTO,
                                 transport=_TRANSPORTE_PLANALTO) as c:
        async def tentar(urls: list[str]) -> tuple[str, str] | None:
            for url in urls:
                if url in tentadas:
                    continue
                tentadas.add(url)
                r = await _pedir_planalto(c, url, prazo)
                if r is None or r.status_code >= 500:
                    falhas_rede.append(url)
                    continue
                if r.status_code == 200 and len(r.content) > 2000:
                    texto = limpar_planalto(_decodificar(r.content))
                    if conferir_cabecalho(texto, tipo, numero, ano) is False:
                        lido = ler_cabecalho(texto, tipo)
                        outra_norma.append(f"{url} (cabeçalho: nº {lido[0]}, de {lido[1]})")
                        continue
                    _gravar(txt, texto)
                    _gravar(meta, json.dumps({"url": url, "baixado_em": time.strftime("%Y-%m-%d"), "texto_sha1": _resumo(texto)}))
                    return url, texto
            return None

        try:
            achado = await tentar([guardado]) if guardado else None      # vencido: o endereço que já deu certo
            if achado is None and tipo == "decreto-lei" and (pasta := _pasta_decreto_lei(int(ano))):
                indice = await _indice_decreto_lei(c, pasta, prazo)     # o índice do período dá o endereço exato
                if indice:
                    achado = await tentar(enderecos_no_indice(indice, pasta, numero))
            if achado is None:
                achado = await tentar(candidatos(tipo, numero, ano))
            if achado:
                return achado
        except _SemTempo:
            raise ErroLegislacao(f"O Planalto demorou mais de {PRAZO_PLANALTO_S} s para responder sobre {tipo} "
                                 f"{numero}/{ano} ({len(falhas_rede)} página(s) sem resposta). Tente de novo em "
                                 "alguns minutos.") from None
    if outra_norma:
        raise ErroLegislacao(f"As páginas do Planalto achadas para {tipo} {numero}/{ano} são de outra norma com o "
                             f"mesmo número: {'; '.join(outra_norma)}. Não devolvo texto de norma trocada.")
    if falhas_rede:
        raise ErroLegislacao(f"O Planalto não respondeu de forma estável ({len(falhas_rede)} página(s) sem resposta) "
                             f"e não achei {tipo} {numero}/{ano} nas que responderam. Tente de novo em alguns minutos.")
    raise ErroLegislacao(f"Não achei o texto de {tipo} {numero}/{ano} no Planalto pelos padrões conhecidos.")


def data_da_consulta(tipo: str, numero: str, ano: str, texto: str | None = None) -> str | None:
    """Dia em que o texto foi baixado do Planalto (AAAA-MM-DD): pode ter até três dias. Com `texto`, só responde se a data
    guardada for a desse mesmo texto: outro processo do conector pode ter trocado os arquivos no meio da leitura."""
    chave = f"{tipo}:{numero}:{ano}"
    txt, meta = _caminho_cache(chave, ".txt"), _caminho_cache(chave, ".json")
    try:
        d = json.loads(meta.read_text())
        if texto is not None and d.get("texto_sha1", _resumo(txt.read_text(encoding="utf-8"))) != _resumo(texto):
            return None
        return d.get("baixado_em") or time.strftime("%Y-%m-%d", time.localtime(txt.stat().st_mtime))
    except (OSError, ValueError):
        return None


def _resumo(texto: str) -> str:
    return hashlib.sha1(texto.encode("utf-8", "replace")).hexdigest()


def _gravar(arq: Path, conteudo: str) -> None:
    """Grava ao lado e troca de uma vez: quem lê ao mesmo tempo nunca vê metade."""
    novo = arq.with_name(f"{arq.name}.{os.getpid()}.novo")
    novo.write_text(conteudo, encoding="utf-8")
    novo.replace(arq)


def _decodificar(b: bytes) -> str:
    try:
        return b.decode("utf-8-sig")        # página acentuada em outra codificação nunca é UTF-8 válido por acaso
    except UnicodeDecodeError:
        pass
    # página em UTF-8 com alguns bytes de Windows-1252 no meio: só esses se leem à parte. Em página toda em
    # Windows-1252 quase nenhuma letra acentuada forma sequência UTF-8 válida, e as falhas são a maioria.
    falhas = 0

    def avulso(e: UnicodeDecodeError) -> tuple[str, int]:
        nonlocal falhas
        falhas += 1
        return e.object[e.start:e.start + 1].decode("windows-1252", "replace"), e.start + 1
    codecs.register_error("legislacao_avulso", avulso)
    misto = b.decode("utf-8", "legislacao_avulso")
    if sum(1 for c in misto if ord(c) > 127) > 2 * falhas:
        return misto.removeprefix("\ufeff")
    cabeca = b[:3000].decode("ascii", "ignore").lower()
    m = re.search(r"charset=([\w-]+)", cabeca)
    cod = (m.group(1) if m else "windows-1252").replace("iso-8859-1", "windows-1252")
    try:
        return b.decode(cod)
    except (LookupError, UnicodeDecodeError):
        return b.decode("windows-1252", "replace")


# Elementos de formatação do HTML: aberto dentro de um parágrafo e não fechado, o navegador os reabre no seguinte.
_FORMATACAO = {"a", "b", "big", "code", "em", "font", "i", "nobr", "s", "small", "strike", "strong", "tt", "u"}
_BLOCOS = {"address", "blockquote", "center", "dd", "div", "dl", "dt", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li",
           "ol", "p", "pre", "table", "tbody", "tfoot", "thead", "tr", "ul"}
_CELULAS = {"td", "th", "caption"}
_GRUPOS_TABELA = {"tbody", "thead", "tfoot"}
_VAZIOS = {"area", "base", "basefont", "br", "col", "hr", "img", "input", "link", "meta", "param", "wbr"}
_DE_CABECA = {"base", "basefont", "link", "meta", "noscript", "script", "style", "template", "title"}
# Abertura que fecha sozinha a anterior (</td>, </tr>, </li> são opcionais): o que fecha e onde a procura para.
_FECHA_ANTES = {**{t: (_CELULAS, {"table"}) for t in _CELULAS},
                "tr": (_CELULAS | {"tr"}, {"table"}),
                **{t: (_CELULAS | _GRUPOS_TABELA | {"tr"}, {"table"}) for t in _GRUPOS_TABELA},
                "li": ({"li"}, {"ul", "ol", "table"} | _CELULAS),
                "dd": ({"dd", "dt"}, {"dl", "table"} | _CELULAS), "dt": ({"dd", "dt"}, {"dl", "table"} | _CELULAS)}
MARCA = "[[texto anterior ou revogado: "
OCULTO = "[trecho oculto na página do Planalto, que o navegador não mostra: omitido]"
AVISO_ESTILO = ("[A página usa uma regra de estilo que risca ou esconde texto e que o conector não soube aplicar: pode haver redação "
                "anterior sem marca]")
AVISO_FOLHA = ("[A página usa folha de estilo externa que o conector não leu: se ela riscar ou esconder texto, a redação anterior "
               "está sem marca]")
# Folhas externas que as páginas do Planalto usam, lidas em 28/12/2026: nenhuma risca nem esconde texto de norma.
_FOLHAS_CONFERIDAS = ("css/header.css", "css/font.css", "integracao/css/style.css", "integracao/fontawesome/css/all.min.css",
                      "alvorada.css", "leis.css")
_PESA = re.compile(r"(?i)line-through|display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)")
# valor que o navegador não reconhece não vale, e fica o que valia antes (<del style="text-decoration:normal"> segue riscado)
_VALOR_ACEITO = {
    "text-decoration": re.compile(r"(?<![\w-])(?:none|underline|overline|line-through|blink|inherit|initial|unset|revert|solid|double|"
                                  r"dotted|dashed|wavy)(?![\w-])|#[0-9a-f]{3,8}\b|rgba?\("),
    "display": re.compile(r"none|block|contents|flex|grid|flow-root|inline(?:-\w+)?|list-item|table(?:-[\w-]+)?|inherit|initial|unset|revert"),
    "visibility": re.compile(r"visible|hidden|collapse|inherit|initial|unset|revert"),
    "float": re.compile(r"left|right|none"), "position": re.compile(r"static|relative|absolute|fixed|sticky")}


def _declaracoes(css: str) -> list[tuple[str, str, bool]]:
    """(propriedade, valor, é !important) das declarações que mudam o risco ou escondem o texto, na ordem."""
    saida = []
    for d in css.lower().split(";"):
        prop, _, valor = d.partition(":")
        prop = {"text-decoration-line": "text-decoration"}.get(prop.strip(), prop.strip())
        valor, imp = re.subn(r"!\s*important", " ", valor)
        valor = valor.strip()
        aceito = _VALOR_ACEITO.get(prop)
        if aceito and (aceito.search(valor) if prop == "text-decoration" else aceito.fullmatch(valor)):
            saida.append((prop, valor, imp > 0))
    return saida


class _Folhas(HTMLParser):
    """Só o conteúdo de <style> que vale na tela (o que está em comentário condicional do Word não vale), e se a página
    chama folha externa que não está entre as conferidas."""

    def __init__(self) -> None:
        super().__init__()
        self.partes: list[str] = []
        self.dentro = self.externa = False

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "").lower() for k, v in attrs}
        na_tela = bool(re.search(r"all|screen|^$", a.get("media", "")))
        if tag == "style":
            self.dentro = na_tela
        elif tag == "link" and na_tela and "stylesheet" in a.get("rel", "").split() and "alternate" not in a["rel"]:
            self._conferir(a.get("href", ""))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "style":
            self.dentro = False

    def handle_data(self, dados):
        if self.dentro:
            self.partes.append(dados)
            for x in re.findall(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)""", re.sub(r"(?s)/\*.*?\*/", "", dados.lower())):
                self._conferir(x)

    def _conferir(self, href: str) -> None:
        href = href.strip().partition("?")[0]
        do_planalto = "//" not in href or re.match(r"(?:https?:)?//(?:www\.)?planalto\.gov\.br/", href)
        if href and not (do_planalto and any(("/" + href).endswith("/" + x) for x in _FOLHAS_CONFERIDAS)):
            self.externa = True


_SELETOR = re.compile(r"(?i)(\*|[a-z][\w-]*)?((?:[.#][\w-]+)*)")


def _regras_de_estilo(css: str) -> tuple[list[tuple], bool]:
    """([(partes do seletor, especificidade, declarações)], se ficou sem interpretar regra que risca ou esconde)."""
    css = re.sub(r"(?s)/\*.*?\*/", "", css).replace("<!--", "").replace("-->", "")
    regras, incerto, i = [], False, 0
    while (abre := css.find("{", i)) >= 0:
        prelude, nivel, j = css[i:abre].rpartition(";")[2].strip(), 1, abre + 1
        while j < len(css) and nivel:
            nivel += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        corpo, i = css[abre + 1:j - 1], j
        if prelude.startswith("@"):
            if re.match(r"(?i)@media\s+(?:only\s+)?(?:screen|all)\s*$", prelude):
                dentro, duvida = _regras_de_estilo(corpo)
                regras, incerto = regras + dentro, incerto or duvida
            elif _PESA.search(corpo) and not re.match(r"(?i)@media\s+(?:only\s+)?print\b", prelude):
                incerto = True
            continue
        decl = _declaracoes(corpo)
        if not decl:
            continue
        for seletor in prelude.split(","):
            partes, espec, filho = [], [0, 0, 0], False
            for pedaco in seletor.replace(">", " > ").split():
                if pedaco == ">":
                    filho = True
                    continue
                m = _SELETOR.fullmatch(pedaco)
                if not m:
                    partes = []
                    # :hover e afins só valem com o mouse em cima; o resto que risque ou esconda fica como dúvida declarada
                    if _PESA.search(corpo) and not re.search(r"(?i):(?:hover|active|focus)", seletor):
                        incerto = True
                    break
                tag = None if m[1] in (None, "*") else m[1].lower()
                ids, classes = set(re.findall(r"#([\w-]+)", m[2])), set(re.findall(r"\.([\w-]+)", m[2]))
                partes.append((tag, ids, classes, filho))
                espec = [espec[0] + len(ids), espec[1] + len(classes), espec[2] + (tag is not None)]
                filho = False
            if partes:
                regras.append((partes, tuple(espec), decl))
    return regras, incerto


class _Elemento(NamedTuple):
    tag: str
    risca: bool = False         # o próprio elemento risca (o risco alcança tudo o que está dentro)
    some: bool = False          # display:none, que nada dentro desfaz
    invisivel: bool = False     # visibility:hidden, que se herda e pode ser desfeito dentro
    isola: bool = False         # caixa em que o risco de fora não entra (inline-block, flutuante, posição absoluta)
    ident: str = ""
    classes: frozenset = frozenset()
    attrs: dict = {}


class _Leitor(HTMLParser):
    """Lê a página como o navegador a mostra: (trecho, riscado) em ordem. O Planalto risca de dois modos, com
    <strike>, <s> ou <del> e com style="text-decoration:line-through"; este é o da LC 123/2006 e da LC 214/2025, e
    até 28/12/2026 passava sem marca, de modo que a redação antiga saía como vigente. Regra em folha de estilo da
    própria página também conta; vale a declaração que venceria no navegador."""

    def __init__(self, regras: list[tuple] = (), exato: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.regras, self.exato = regras, exato         # exato: nome de classe distingue maiúscula (página com doctype)
        self.pilha: list[_Elemento] = []
        # formatação que o fechamento do parágrafo interrompeu e que o navegador reabre no próximo texto; uma lista por célula
        self.pendentes: list[list[tuple[str, dict]]] = [[]]
        self.sumidos = 0
        self.saida: list[tuple[str, bool]] = []
        self.mudo: str | None = None
        self.cabeca = False

    def _empilhar(self, e: _Elemento) -> None:
        self.pilha.append(e)
        self.sumidos += e.some
        if e.tag in _CELULAS:
            self.pendentes.append([])

    def _tirar(self, i: int) -> None:
        e = self.pilha.pop(i)
        self.sumidos -= e.some
        if e.tag in _CELULAS and len(self.pendentes) > 1:
            self.pendentes.pop()

    def _riscado(self) -> bool:
        for e in reversed(self.pilha):
            if e.risca or e.isola:
                return e.risca
        return False

    def _reabrir(self) -> None:
        if self.pendentes[-1]:
            abrir, self.pendentes[-1] = self.pendentes[-1], []
            for tag, attrs in abrir:
                self._empilhar(self._elemento(tag, attrs))      # o estilo se recalcula no lugar novo

    def _oculto(self) -> bool:
        return self.sumidos > 0 or bool(self.pilha and self.pilha[-1].invisivel)

    def _quebra(self, sinal: str) -> None:
        if not self._oculto():
            self.saida.append((sinal, False))

    def _fechar_ate(self, i: int) -> None:
        """Fecha tudo da posição i para cima; a formatação que ficou aberta continua valendo, salvo a que foi aberta
        dentro de célula de tabela, que morre com a célula."""
        reabrir = []
        for k in range(i, len(self.pilha)):
            if self.pilha[k].tag in _CELULAS:
                break
            if k > i and self.pilha[k].tag in _FORMATACAO:
                reabrir.append((self.pilha[k].tag, self.pilha[k].attrs))
        while len(self.pilha) > i:
            self._tirar(-1)
        self.pendentes[-1] += reabrir

    def _procurar(self, tags: set[str], barreira: set[str]) -> int | None:
        for i in range(len(self.pilha) - 1, -1, -1):
            if self.pilha[i].tag in tags:
                return i
            if self.pilha[i].tag in barreira:
                return None
        return None

    def _casa(self, partes: list[tuple], e: _Elemento) -> bool:
        def serve(p, x):
            return (p[0] is None or p[0] == x.tag) and p[1] <= {x.ident} and p[2] <= x.classes
        if not serve(partes[-1], e):
            return False
        lugares, direto = [len(self.pilha)], partes[-1][3]              # onde a parte anterior do seletor pode estar
        for p in reversed(partes[:-1]):
            antes = [j - 1 for j in lugares if j] if direto else range(max(lugares))
            lugares, direto = [j for j in antes if serve(p, self.pilha[j])], p[3]
            if not lugares:
                return False
        return True

    def _elemento(self, tag: str, attrs: dict[str, str]) -> _Elemento:
        """O elemento com o estilo que vale: padrão da tag, folha da página, atributo style e, acima, !important."""
        ident, classes = attrs.get("id", ""), attrs.get("class", "")
        if not self.exato:
            ident, classes = ident.lower(), classes.lower()
        e = _Elemento(tag, ident=ident, classes=frozenset(classes.split()), attrs=attrs)
        vale = {"text-decoration": ((0,), "line-through" if tag in ("strike", "s", "del") else "none"),
                "display": ((0,), "none" if "hidden" in attrs else "")}
        propostas = [((3 if imp else 1, *espec), p, v) for partes, espec, decl in self.regras if self._casa(partes, e)
                     for p, v, imp in decl]
        propostas += [((4 if imp else 2,), p, v) for p, v, imp in _declaracoes(attrs.get("style", ""))]
        for peso, p, v in propostas:
            if p not in vale or peso >= vale[p][0]:
                vale[p] = (peso, v)
        pai = self.pilha[-1] if self.pilha else _Elemento("")
        risco, visao = vale["text-decoration"][1], vale.get("visibility", ((0,), "inherit"))[1]
        # "none line-through" (Lei 8.666/1993, art. 17) é inválido para o navegador, mas a intenção é riscar
        return e._replace(risca="line-through" in risco or (risco == "inherit" and pai.risca),
                          some=vale["display"][1] == "none",
                          isola=vale["display"][1].startswith("inline-") or vale.get("float", (0, ""))[1] in ("left", "right")
                          or vale.get("position", (0, ""))[1] in ("absolute", "fixed"),
                          invisivel=pai.invisivel if visao in ("inherit", "unset") else visao in ("hidden", "collapse"))

    def handle_starttag(self, tag, attrs):
        if self.mudo:
            if tag != "body":
                return
            self.mudo = None
        if tag == "head":
            self.cabeca = True
            return
        if tag not in _DE_CABECA:
            self.cabeca = False                    # <body> e </head> são opcionais: o corpo começa no primeiro elemento dele
        if tag in ("script", "style", "title", "template"):
            self.mudo = tag
            return
        if tag in _BLOCOS and (i := self._procurar({"p"}, _CELULAS)) is not None:
            self._fechar_ate(i)
        if tag in _FECHA_ANTES:
            while (i := self._procurar(*_FECHA_ANTES[tag])) is not None:
                self._fechar_ate(i)
        if tag == "tr" or tag in _CELULAS - {"caption"}:                # <tbody> e <tr> que a página omite existem para o navegador
            i = self._procurar({"table", "tr"} | _GRUPOS_TABELA, set())
            if i is not None and self.pilha[i].tag == "table":
                self._empilhar(self._elemento("tbody", {}))
            if i is not None and tag != "tr" and self.pilha[-1].tag != "tr" and self.pilha[i].tag != "tr":
                self._empilhar(self._elemento("tr", {}))
        if tag in _BLOCOS or tag == "br":
            self._quebra("\n")
        elif tag in _CELULAS:
            self._quebra(" ")
        elif tag not in _DE_CABECA:
            self._reabrir()
        if tag not in _VAZIOS:
            self._empilhar(self._elemento(tag, {k: v or "" for k, v in reversed(attrs)}))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)          # em HTML, a barra de <span/> não fecha nada

    def handle_endtag(self, tag):
        if self.mudo:
            if tag == self.mudo:
                self.mudo = None
            return
        if tag == "head":
            self.cabeca = False
        elif tag in _BLOCOS:
            self._quebra("\n")
            barreira = set() if tag == "table" else {"table"} if tag in _GRUPOS_TABELA | {"tr"} else _CELULAS
            if (i := self._procurar({tag}, barreira)) is not None:
                self._fechar_ate(i)
        elif tag in _CELULAS:
            self._quebra(" ")
            if (i := self._procurar({tag}, {"table"})) is not None:
                self._fechar_ate(i)
        elif tag in _FORMATACAO:
            adiadas = self.pendentes[-1]
            if (k := next((k for k in range(len(adiadas) - 1, -1, -1) if adiadas[k][0] == tag), None)) is not None:
                adiadas.pop(k)
            elif (i := self._procurar({tag}, _CELULAS)) is not None:
                self._tirar(i)
        elif (i := self._procurar({tag}, _BLOCOS | _CELULAS)) is not None:
            self._fechar_ate(i)

    def handle_data(self, dados):
        if self.mudo or (self.cabeca and not dados.strip()):
            return
        self.cabeca = False
        if dados.strip():
            self._reabrir()
        if self._oculto():
            if re.search(r"\w", dados) and not (self.saida and self.saida[-1][0] == OCULTO):
                self.saida.append((OCULTO, False))
            return
        if dados.strip() in ("o", "a") and any(e.tag == "sup" for e in self.pilha[-4:]):
            dados = {"o": "º", "a": "ª"}[dados.strip()]                  # n<sup>o</sup>, 1<sup>a</sup>
        self.saida.append((re.sub(r"\s+", " ", dados), self._riscado()))


def _modo_padrao(h: str) -> bool:
    """Se o navegador distingue maiúscula em nome de classe: só com doctype moderno, que as páginas do Planalto não têm."""
    m = re.match(r"(?is)\s*(?:<!--.*?-->\s*)*<!doctype\s+html\b([^>]*)>", h[:5000])
    return bool(m) and not re.search(r"(?i)//dtd html (?:2|3)|//dtd html 4\.0\d? (?:transitional|frameset)", m[1])


def limpar_planalto(h: str) -> str:
    """O texto da página, um parágrafo por linha, com o trecho riscado entre [[ ]] em cada linha que o tenha.
    Marca de formatação não vira espaço: o Planalto parte palavra e número no meio (R$ 4.800.000,<span>00)."""
    regras, avisos, exato = [], [], _modo_padrao(h)
    if re.search(r"(?i)<style\b|stylesheet", h):
        folhas = _Folhas()
        folhas.feed(h)
        folhas.close()
        css = "\n".join(folhas.partes)
        regras, incerto = _regras_de_estilo(css if exato else css.lower())
        avisos = [a for a, sim in ((AVISO_ESTILO, incerto), (AVISO_FOLHA, folhas.externa)) if sim]
    leitor = _Leitor(regras, exato)
    leitor.feed(h)
    leitor.close()
    linhas: list[list[tuple[str, bool]]] = [[]]
    for trecho, riscado in leitor.saida:
        if trecho == "\n":
            linhas.append([])
        else:
            linhas[-1].append((trecho, riscado))
    texto = re.sub(r"\n{3,}", "\n\n", "\n".join(_montar_linha(linha) for linha in linhas)).strip()
    return "\n\n".join([*avisos, texto])


def marcacao_incerta(texto: str) -> bool:
    """Se a página tem regra ou folha de estilo que o conector não aplicou, o que vale para todos os artigos."""
    return texto.startswith((AVISO_ESTILO, AVISO_FOLHA))


def _montar_linha(trechos: list[tuple[str, bool]]) -> str:
    grupos: list[list] = []
    for trecho, riscado in trechos:
        if grupos and (grupos[-1][1] == riscado or not trecho.strip()):
            grupos[-1][0] += trecho                                     # espaço não abre nem fecha risco
        elif grupos and not grupos[-1][0].strip():
            grupos[-1] = [grupos[-1][0] + trecho, riscado]
        else:
            grupos.append([trecho, riscado])
    linha = "".join(f" {MARCA}{t.strip()}]] " if r and t.strip() else t for t, r in grupos)
    linha = re.sub(r"[ \t\xa0]+", " ", linha)
    return re.sub(r" +([,;:])", r"\1", linha).strip()                   # "art. 856 ," vira "art. 856,"


def extrair_artigo(texto: str, artigo: str) -> str | None:
    """O artigo da parte principal do texto (no CLT, o da Consolidação, não o do decreto-lei de aprovação)."""
    r = localizar_artigo(texto, artigo)
    return r["texto"] if r else None


# "Art." ou "ART." em começo de linha abre artigo; "art." minúsculo é remissão. O Planalto também escreve "Art . 2º",
# "Art 3º", "Art. . 154", "Art..87", "Art. 22A." (sem hífen) e risca só o número ("Art. [[...: 115"), de modo que o
# cabeçalho é lido na linha sem as marcas de risco. O travessão do estilo antigo ("Art. 13 - A Carteira...") tem
# espaço depois do hífen e não é letra de artigo acrescido.
_ORDINAL = r"(?:\.?\s?[º°]|\s?o(?![a-zà-ÿ]))?"                               # "1º", "1.º", "1o"
_LETRA = r"(?:\s?[-‐‑–](?:([A-Z]{1,2})(?![A-Za-zà-ÿ\d])|([a-z])(?=\s*(?:[.)]|$)))|([A-Z]{1,2})(?=\s*(?:[.(–-]|$)))?"
# "Art. 22A Prazo", sem ponto: é letra, salvo se puder ser o começo da frase colado ao número ("Art. 104A companhia")
_LETRA_COLADA = re.compile(r"([A-Z]{1,2})(?=\s+\S)")
_COMECO_DE_FRASE = {"A", "O", "E", "AS", "OS", "AO", "NA", "NO", "DA", "DO", "DE", "EM", "SE", "UM"}
_ROTULO_ESTRANHO = re.compile(r"[-‐‑–]?[A-Z]{1,2}\d[\w-]*")                  # "10-A2": limita o anterior e não responde por 10-A
_NUMERO = rf"(\d{{1,3}}(?:\.\d{{3}})+(?!\d)|\d+){_ORDINAL}{_LETRA}"
_CABECA = re.compile(r"\s*(?:Art|ART|rt(?=\. \d))[ .]*(?<=[ .])(?=\d)")
_ROTULO_LIDO = re.compile(_NUMERO)
# "Art. 7º da Lei X", "Art. 22-A. da Lei X"; depois do ponto, "e" não: "Art. 117. e Parágrafo único. (Revogados...)"
_REMISSAO = re.compile(r"\s*(?:,|(?:d[aeo]s?|dest[ae]s?|dess[ae]s?|e|ou|c/c|combinado)\s)|\.\s*(?:d[aeo]s?|dest[ae]s?|dess[ae]s?)\s")
_ITEM_LIDO = re.compile(rf"(\d{{1,3}}(?:\.\d{{3}})+(?!\d)|\d+){_ORDINAL}(?:\s?[-‐‑–]\s?([A-Z]{{1,2}}|[a-z])(?![A-Za-zà-ÿ])|([A-Z]{{1,2}})(?![A-Za-zà-ÿ]))?")
_ITEM_DE_FAIXA = re.sub(r"\((?!\?)", "(?:", _ITEM_LIDO.pattern)
_FAIXA = re.compile(rf"\s*(?:Art|ART)[sS]?[ .]*({_ITEM_DE_FAIXA}(?:(?:\s*[.,;]?\s+(?:a|ao|até|e)\s+|\s*[,;]\s*)(?:o\s+)?(?:[Aa]rt\.\s*)?"
                    rf"{_ITEM_DE_FAIXA})+)[\s.\-–]*\(?\s*(?i:revogad|vetad|suprimid)")
_PARTIDO = re.compile(r" (\d{1,2})(?=\s?[.\-–º])")
_MILHAR_PARTIDO = re.compile(r"\. (\d{3})(?!\d)")
_ABRE_ASPA = re.compile(r"\s*[“\"‘]")
_ASPA_DEPOIS_DO_CAPUT = re.compile(r":\s*[“\"‘][^”\"’]*$")
_COMANDO_DE_ALTERACAO = re.compile(r"(?i)(?:passam? a (?:vigorar|viger|ter)|seguintes? (?:reda[çc]|altera[çc]|modifica[çc]|artigo|"
                                   r"acr[ée]scimo)|acresc(?:id|ent)|acrescente)")


def _anuncia(linha: str) -> bool:
    """"... passa a vigorar com a seguinte redação:". O fim se olha antes: procurar o verbo e ler até o fim a cada
    repetição dele levava tempo quadrático."""
    return linha.rstrip().endswith(":") and _COMANDO_DE_ALTERACAO.search(linha) is not None


def _sem_marcas(linha: str) -> str:
    return re.sub(r"\s+", " ", linha.replace(MARCA, "").replace("]]", "")).strip()


def _so_vigente(texto: str) -> str:
    return re.sub(r"\[\[texto anterior ou revogado: .*?\]\]", " ", texto)


def _fecha_aspa(linha: str) -> bool:
    """A linha termina em aspa, descontados pontuação, "(NR)", notas entre parênteses e marcas. Lida da direita para a
    esquerda, consumindo cada trecho uma vez: a expressão regular de antes levava tempo cúbico em pontilhado."""
    fim = len(linha)
    while fim:
        c = linha[fim - 1]
        if c in " .;,\t\xa0]":
            fim -= 1
        elif c == ")" and (abre := linha.rfind("(", 0, fim)) >= 0 and ")" not in linha[abre:fim - 1]:
            fim = abre
        else:
            return c in "”\"’"
    return False


def _ler_rotulo(vista: str, ultimo: int) -> tuple[int, str, int] | None:
    """(número, rótulo "1052-A", onde termina) do cabeçalho de artigo que abre a linha, ou None. `ultimo` é o número do
    artigo anterior, que decide o número partido na fonte ("Art. 5 7. (VETADO)" depois do 56)."""
    c = _CABECA.match(vista)
    m = _ROTULO_LIDO.match(vista, c.end()) if c else None
    if not m:
        return None
    numero, letra, fim = m[1].replace(".", ""), (m[2] or m[3] or m[4] or "").upper(), m.end()
    if estranho := _ROTULO_ESTRANHO.match(vista, fim):
        return int(numero), numero + estranho[0], estranho.end()
    if not letra and (x := _LETRA_COLADA.match(vista, fim)) and (x[1] not in _COMECO_DE_FRASE or ultimo >= int(numero)):
        letra, fim = x[1], x.end()                                      # A e O só são letra se o artigo base já passou
    if not letra:
        if (p := _PARTIDO.match(vista, fim)) and int(numero + p[1]) == ultimo + 1:
            numero, fim = numero + p[1], p.end()
        elif p := _MILHAR_PARTIDO.match(vista, fim):                    # "Art. 1. 052-A."
            q = _ROTULO_LIDO.match(vista, p.start(1))
            letra_q = (q[2] or q[3] or q[4] or "").upper()
            if letra_q or int(numero + p[1]) in (ultimo, ultimo + 1):
                numero, letra, fim = numero + p[1], letra_q, q.end()
        elif q := re.compile(r"[\d.]*\.\d+").match(vista, fim):         # "Art. 10.33": número malformado
            junto = (numero + q[0]).replace(".", "")
            if int(junto) != ultimo + 1:
                return ultimo, numero + q[0], q.end()                   # limita o anterior, mas não responde por número algum
            numero, fim = junto, q.end()
    if _REMISSAO.match(vista, fim):                                     # "Art. 7º da Lei X", "Art. 1º, art. 2º e..."
        return None
    return int(numero), numero + (f"-{letra}" if letra else ""), fim


def _chave_rotulo(rotulo: str) -> tuple[int, int, str]:
    n, _, letra = rotulo.partition("-")
    return int(n), len(letra), letra


def _itens_da_faixa(vista: str) -> list[tuple[str, str]] | None:
    """Os intervalos de "Arts. 52 a 58 (Revogados...)", "Arts. 6º-A a 6º-C", "Arts. 28 e 29": [("52", "58")]."""
    m = _FAIXA.match(vista)
    if not m:
        return None
    itens: list[tuple[str, str]] = []
    fim = 0
    for x in _ITEM_LIDO.finditer(m[1]):
        rotulo = x[1].replace(".", "") + (f"-{(x[2] or x[3]).upper()}" if x[2] or x[3] else "")
        if itens and re.search(r"\s(?:a|ao|até)\s", m[1][fim:x.start()]):
            itens[-1] = (itens[-1][0], rotulo)
        else:
            itens.append((rotulo, rotulo))
        fim = x.end()
    return itens


def _na_faixa(rotulo: str, itens: list[tuple[str, str]]) -> bool:
    """Artigo com letra só se dá por alcançado se a letra estiver nas pontas ou entre pontas de mesmo número."""
    alvo = _chave_rotulo(rotulo)
    for ini, fim in itens:
        a, b = _chave_rotulo(ini), _chave_rotulo(fim)
        if alvo in (a, b) or (a < alvo < b and (not alvo[1] or (alvo[0] == b[0] and b[1]) or (alvo[0] == a[0] == b[0]))):
            return True
    return False


def _transcricoes(texto: str) -> tuple[list[tuple[int, int, bool]], list[int]]:
    """([(início, fim, anunciada)] dos trechos entre aspas, [fim de cada linha que anuncia alteração sem abrir aspa]).
    Anunciada é a transcrição que vem logo depois de "passa a vigorar com a seguinte redação:" (ou de outra anunciada)."""
    pares, anuncios = [], []
    aberta: int | None = None
    forte = anuncio = False                 # a linha anterior com texto anuncia alteração, ou fecha transcrição anunciada
    for m in re.finditer(r"(?m)^[^\n]+$", texto):
        linha = _sem_marcas(m.group(0))
        if not re.search(r"\w", linha):
            if aberta is not None and _fecha_aspa(linha):                # a aspa que fecha sozinha na linha
                pares.append((aberta, m.end(), forte))
                aberta, anuncio = None, forte
            continue
        abre = _ABRE_ASPA.match(linha)
        if aberta is not None and abre and linha[abre.end() - 1] == "“" and _CABECA.match(linha, abre.end()):
            pares.append((aberta, m.start() - 1, False))                # a aspa anterior nunca fechou
            aberta = None
        if aberta is None:
            no_meio = not abre and (a := _ASPA_DEPOIS_DO_CAPUT.search(linha)) and _anuncia(linha[:a.start() + 1])
            if abre or no_meio:
                aberta, forte = (m.start() if abre else m.end()), bool(anuncio or no_meio)
                if abre and _fecha_aspa(linha[abre.end():]):
                    aberta, anuncio = None, forte
                continue
            anuncio = _anuncia(linha)
            if anuncio:
                anuncios.append(m.end())
        elif _fecha_aspa(linha):
            pares.append((aberta, m.end(), forte))
            aberta, anuncio = None, forte
    return pares, anuncios


_NUMERO_TROCADO = re.compile(r"\s*\[\[texto anterior ou revogado: (?:Art|ART)[ .]*\d[\d.]*\s?[º°o]?(?:-[A-Z])?[ .]*\]\]\s*(?=\d+(?:\.\d{3})*(?:-[A-Z])?\s?[º°.])")


def _continua_aspa(texto: str, par: tuple[int, int, bool], n: int) -> bool:
    """Se a transcrição começa por artigo (“Art. 5º ...), termina em (NR) e `n` segue a numeração dela."""
    linha = _sem_marcas(texto[par[0]:texto.find("\n", par[0])])
    abre = _ABRE_ASPA.match(linha)
    lido = _ler_rotulo(linha[abre.end():], 0) if abre else None
    return bool(lido) and n > lido[0] and re.search(r"\(NR\)[\s.;]*$", texto[max(par[0], par[1] - 20):par[1]]) is not None


def _abertura_de_artigos(texto: str) -> list[dict]:
    """Cada linha que abre artigo: posição, rótulo ("1052-A"), se está dentro de transcrição entre aspas, isto é, se é
    artigo de outra lei, citado por lei que a altera ('passa a vigorar com a seguinte redação: “Art. ...” (NR)'), e a
    faixa que a linha revoga de uma vez ("Arts. 52 a 58")."""
    pares, anuncios = _transcricoes(texto)
    saida: list[dict] = []
    i = k = 0
    for m in re.finditer(r"(?m)^[^\n]+$", texto):
        linha = m.group(0)
        if "rt" not in linha and "RT" not in linha:
            continue
        inicios = [0]
        if linha.lstrip().startswith(MARCA):                            # "[[Art. 6º Antigo.]] Art. 6º-A Novo."
            inicios += [x.end() for x in re.finditer(r"[.;:)”\"]\s*\]\]\s*(?=Art|ART)", linha)]
            if _ler_rotulo(linha[len(MARCA):linha.find("]]")].strip(), 0):
                inicios += [x.end() for x in re.finditer(r"\]\]\s*(?=Art|ART)", linha)]
        for ini in sorted(set(inicios)):
            resto = linha[ini:]
            nua = _sem_marcas(resto)
            if nua[:3] not in ("Art", "ART", "rt."):
                continue
            pos, ultimo = m.start() + ini, saida[-1]["ate"] if saida else 0
            faixa = _itens_da_faixa(nua)
            if faixa:
                n, rotulo = int(faixa[0][0].partition("-")[0]), " e ".join(" a ".join(dict.fromkeys(x)) for x in faixa)
                ate = max(int(x[1].partition("-")[0]) for x in faixa)
            else:
                ativa = re.sub(r"\s+", " ", _so_vigente(resto))
                if trocado := _NUMERO_TROCADO.match(resto):             # "[[Art. 7º]] 8º Prazo": o prefixo foi riscado junto
                    ativa = "Art. " + ativa.lstrip()
                vigente = None if resto.lstrip().startswith(MARCA) and not trocado else _ler_rotulo(ativa, ultimo)
                lido = vigente or _ler_rotulo(nua, ultimo)              # "Art. [[7º]] 8º": vale o número não riscado
                if not lido:
                    continue
                n, rotulo, _ = lido
                ate = n
            while i < len(pares) and pares[i][1] < pos:
                i += 1
            dentro = i < len(pares) and pares[i][0] <= pos
            while k < len(anuncios) and anuncios[k] < (saida[-1]["pos"] if saida else 0):
                k += 1
            saida.append({"pos": pos, "n": n, "ate": ate, "rotulo": rotulo, "faixa": faixa, "aspa": i if dentro else None,
                          "anunciada": dentro and pares[i][2], "continua_aspa": dentro and _continua_aspa(texto, pares[i], n), "citado": False, "duvida": False,
                          "riscado": (resto.lstrip().startswith(MARCA) and not _NUMERO_TROCADO.match(resto)) or _so_vigente(resto).strip() in ("Art.", ""),
                          "apos_anuncio": not dentro and k < len(anuncios) and anuncios[k] < pos
                          and not re.search("[“\"‘]", texto[anuncios[k]:pos])})
    _marcar_citados(saida, texto)
    return saida


def _marcar_citados(abre: list[dict], texto: str) -> None:
    """Artigo de outra lei transcrito no meio desta. Sinais: estar entre aspas depois do anúncio da alteração; estar
    entre aspas sem que a numeração continue; ou saltar na numeração e ela depois voltar ao ponto (174, 341, 342, 175).
    A aspa sem anúncio não basta, porque o Planalto esquece de fechá-las (Lei 6.404/1976, art. 124): se a numeração
    segue contínua por dentro e depois dela, o artigo é da própria lei. O que segue o anúncio sem aspa e sem volta da
    numeração fica com a dúvida declarada."""
    onde: dict[str, list[int]] = {}
    for k, a in enumerate(abre):
        if a["aspa"] is None:
            onde.setdefault(a["rotulo"], []).append(k)

    def proximo(rotulo: str, depois: int) -> int | None:
        ks = onde.get(rotulo, [])
        x = bisect.bisect_right(ks, depois)
        return ks[x] if x < len(ks) else None

    def volta(numero: int, depois: int) -> int | None:
        """Onde a numeração própria retoma em `numero` (com ou sem letra) antes de recomeçar do 1."""
        ks = por_numero.get(numero, [])
        x = bisect.bisect_right(ks, depois)
        fim = proximo("1", depois)
        return ks[x] if x < len(ks) and (fim is None or ks[x] < fim) else None

    por_numero: dict[int, list[int]] = {}
    for k, a in enumerate(abre):
        if a["aspa"] is None:
            por_numero.setdefault(a["n"], []).append(k)
    ultimo, i, salto, decidida = 0, 0, False, None
    while i < len(abre):
        a = abre[i]
        fim = i + 1
        if a["aspa"] is not None and a["aspa"] != decidida:
            while fim < len(abre) and abre[fim]["aspa"] == a["aspa"]:
                fim += 1
            depois = abre[fim]["n"] if fim < len(abre) else None
            segue = a["n"] in (ultimo, ultimo + 1)
            # aspa anunciada mas nunca fechada (Lei 9.430/1996, art. 4º): por dentro corre a numeração da própria lei
            corrida = segue and len({x["n"] for x in abre[i:fim]} - {ultimo}) > 1
            if depois is None:
                citada = not segue or (a["anunciada"] and not corrida)
            else:
                citada = depois == 1 or ultimo <= depois <= ultimo + (1 if segue else 3) or (
                    a["anunciada"] and not segue and abre[fim - 1]["n"] not in (depois - 1, depois))
            if citada:
                for x in abre[i:fim]:
                    x["citado"] = True
                i = fim
                continue
            for x in abre[i:fim]:                                       # a numeração segue por dentro da transcrição: pode ser das duas
                x["duvida"] = x["anunciada"] and x["continua_aspa"]
            if depois is None:
                decidida = a["aspa"]                                    # nada depois que diga de quem é a numeração
        ate = None
        if ultimo and a["rotulo"] != "1":
            if a["n"] not in (ultimo, ultimo + 1):
                ate = volta(ultimo + 1, i)
            elif a["n"] == ultimo + 1 and not a["riscado"] and a["apos_anuncio"]:
                ate = proximo(str(ultimo + 1), i)                       # 3-A ou 3, e só depois o art. 3º da própria lei
                if ate is not None and "(NR)" not in texto[a["pos"]:abre[ate]["pos"]] and "-" not in a["rotulo"]:
                    ate = None
        if ate is not None:
            for x in abre[i:ate]:
                x["citado"] = True
            i = ate
            continue
        fora_da_ordem = a["n"] not in (ultimo, ultimo + 1)
        salto = not fora_da_ordem if salto else fora_da_ordem and a["apos_anuncio"]     # o seguinte ao duvidoso segue duvidoso
        if salto:
            a["duvida"] = True
        elif a["apos_anuncio"] and (a["n"] not in (ultimo, ultimo + 1) or "(NR)" in texto[a["pos"]:abre[i + 1]["pos"] if i + 1 < len(abre) else len(texto)]):
            a["duvida"] = True
        ultimo = a["ate"]
        i += 1


def _rotulo(artigo: str) -> str:
    n = re.sub(r"(?i)^\s*art(?:igo)?\b\.?", "", str(artigo)).replace("º", "").replace("°", "")
    n = re.sub(r"[‐‑–]", "-", re.sub(r"[\s.]", "", n)).upper()
    return re.sub(r"^(\d+)O(?=$|-)", r"\1", n)                              # "5o", "5o-A"


_ASSINATURA = re.compile(r"(?m)^(?:Bras[ií]lia|Rio de Janeiro)\b[^\n\d]{0,20}\d{1,2}[^\n\d]{0,25}\d{4}\b")
_TITULO_ANEXO = re.compile(r"(?m)^(?:\[\[texto anterior ou revogado: )?(?:ANEXOS?|Anexo)\b[ .]*(?:[IVXLC]+\b|\d+|[ÚU]NICO|[úu]nico|$|[-–(:])[^\n]*$")
_ANEXO_CITADO = re.compile(r"(?m)^Anexos?\s+(?:[IVXLC]+|\d+|[úu]nico)\s+(?:[aà]|d[aeo]s?|dest[ae]s?|e|que)\s[^\n]*[.;,:]$")


def _titulo_de_anexo(texto: str, desde: int = 0) -> int | None:
    """Onde está o primeiro título de anexo; "Anexo I desta Lei.", em começo de linha, é remissão no meio de um artigo."""
    return next((m.start() for m in _TITULO_ANEXO.finditer(texto, desde) if not _ANEXO_CITADO.match(texto, m.start())), None)


def _sem_encerramento(bloco: str) -> str:
    """Depois do último artigo vêm a assinatura e, às vezes, anexos e tabelas, que não são texto dele."""
    assinatura = _ASSINATURA.search(bloco)
    cortes = [x for x in (assinatura and assinatura.start(), _titulo_de_anexo(bloco)) if x]
    return bloco[:min(cortes)].strip() if cortes else bloco


def anexo_depois(texto: str, bloco: str) -> bool:
    """Se o artigo é o último do texto e depois dele há anexo, que a resposta não traz."""
    resto = texto[texto.find(bloco) + len(bloco):].lstrip()
    titulo = _titulo_de_anexo(resto)
    return titulo is not None and (titulo == 0 or _ASSINATURA.match(resto) is not None)


def _ocorrencias(texto: str, artigo: str) -> tuple[list[dict], list[dict]]:
    """(blocos do próprio texto, blocos citados de outra lei) para o artigo: [{"texto", "duvida"}]. Redações sucessivas
    do mesmo artigo, uma logo depois da outra, formam um bloco só; o bloco vai até o próximo artigo do próprio texto."""
    n = _rotulo(artigo)
    abre = _abertura_de_artigos(texto)
    proprios, citados, anterior = [], [], None
    for i, a in enumerate(abre):
        chave = (a["rotulo"], a["citado"])
        if not a["citado"]:
            repetido, anterior = anterior == a["rotulo"], a["rotulo"]
        else:
            repetido = i > 0 and chave == (abre[i - 1]["rotulo"], abre[i - 1]["citado"])
        if a["rotulo"] != n or repetido:
            continue
        fim = next((x["pos"] for x in abre[i + 1:] if x["rotulo"] != n and (a["citado"] or not x["citado"])), len(texto))
        bloco = texto[a["pos"]:fim].strip()
        (citados if a["citado"] else proprios).append(
            {"texto": _sem_encerramento(bloco) if fim == len(texto) else bloco, "duvida": a["duvida"]})
    if re.fullmatch(r"\d+(?:-[A-Z]{1,2})?", n):         # "Arts. 52 a 58 (Revogados pelo Decreto-lei nº 406, de 1968)"
        for a in abre:
            if a["faixa"] and _na_faixa(n, a["faixa"]):
                linha = texto[a["pos"]:].partition("\n")[0].strip()
                if not a["citado"] and proprios:                        # o artigo está lá, e uma linha à parte o revoga em conjunto
                    proprios[0].setdefault("faixa", linha)
                    continue
                (citados if a["citado"] else proprios).append({"texto": linha, "duvida": a["duvida"]})
    return proprios, citados


def _extrair_bloco(texto: str, artigo: str) -> str | None:
    proprios, _ = _ocorrencias(texto, artigo)
    return proprios[0]["texto"] if proprios else None


def artigo_so_transcrito(texto: str, artigo: str) -> str | None:
    """O trecho, quando o número só aparece como artigo de outra lei, transcrito pela lei que a altera."""
    proprios, citados = _ocorrencias(texto, artigo)
    if proprios:
        return None
    if citados:
        return citados[0]["texto"]
    n = _rotulo(artigo)                                  # a linha que já começa pela aspa: “Art. 50. ...
    for m in re.finditer(r"(?m)^[^\n]*?[“\"‘]\s*(Art[ .]*\d[^\n]*)", texto):
        lido = _ler_rotulo(_sem_marcas(m.group(1)), 0)
        if lido and lido[1] == n:
            return m.group(0).strip()
    return None


_ATO = (r"(?:Lei(?:\s+Complementar)?|Decreto(?:-\s?lei)?|Medida\s+Provis[óo]ria|Emenda\s+Constitucional|Ato\s+\w+|Constitui[çc][ãa]o|"
        r"Resolu[çc][ãa]o)(?:\s+n\s?[º°o.]*\s*\d[\d.]*(?:-\d+)?)?(?:\s*,?\s*de\s+(?:\d{1,2}\s?[º°o]?(?:\s+de\s+\w+\s+de\s+|[./]\d{1,2}[./]))?\d{4})?")
_SITUACAO = re.compile(rf"(?i)\b((?:revogad[oa]|convertid[oa])\s+(?:pel[oa]|n[oa])\s+(?:{_ATO}|[^()\n]{{5,90}}))")
# o que pode vir antes da nota na mesma linha: outra nota, o título da norma, os enlaces do alto da página
_ANTES_DA_NOTA = re.compile(r"(?i)(?:^|[)\]]|\b(?:LEI|DECRETO|MEDIDA)\b[^a-zà-ÿ]*\d{4}\.?|texto\s+(?:compilado|atualizado|para\s+impress[ãa]o)|"
                            r"vig[êe]ncia|produ[çc][ãa]o\s+de\s+efeitos?|mensagem\s+de\s+veto)\s*\(?\s*$")


_FIM_DE_MP = re.compile(r"(?i)\W*(vig[êe]ncia\s+encerrada|rejeitada|(?:perda\s+de|sem)\s+efic[áa]cia)\W*")


def _mencoes_no_topo(texto: str) -> list[tuple[str, bool]]:
    """(menção a revogação ou conversão antes do art. 1º, se é nota sobre a norma inteira)."""
    m = next((a["pos"] for a in _abertura_de_artigos(texto[:20000])), None)
    topo = _so_vigente(texto[:min(5000 if m is None else m, 5000)])
    saida = []
    for paragrafo in re.split(r"\n\s*\n", topo):
        unido = re.sub(r"\s+", " ", paragrafo)
        for quebra in (paragrafo.split("\n"), [unido]):        # a nota pode estar partida por <br>
            achados = [(x.group(1).strip(" .;,"), bool((x.group(1)[0].isupper() and _ANTES_DA_NOTA.search(linha[:x.start()]))
                                                       or re.fullmatch(rf"\W*{re.escape(x.group(1))}\W*", unido)))     # a nota sozinha
                       for linha in quebra for x in _SITUACAO.finditer(linha)]
            if any(re.search(r"\d{4}$", a) for a, _ in achados):
                break
        saida += achados
    if ler_cabecalho(texto, "mp"):                              # MP 927/2020: "Vigência encerrada"; MP 1.045/2021: "Rejeitada"
        linhas = [x.strip() for x in topo.split("\n") if x.strip()]
        for antes, linha in zip(["", *linhas], linhas):
            if m := _FIM_DE_MP.fullmatch(linha):                # depois de "(Vide Medida Provisória nº ...)", a nota é da outra
                saida.append((m[1], not re.match(r"(?i)\(?vide\s+medida\s+provis", antes)))
    return saida


def situacao_no_topo(texto: str) -> str | None:
    """O aviso do Planalto antes do art. 1º sobre a norma inteira: "Revogado pela Lei nº 14.133, de 2021"."""
    return next((a for a, inteira in _mencoes_no_topo(texto) if inteira), None)


def mencao_de_revogacao_no_topo(texto: str) -> str | None:
    """Revogação citada no alto da página sem ser nota sobre a norma: "Restabelece o art. 8º, revogado pela Lei nº ..."."""
    return next((a for a, inteira in _mencoes_no_topo(texto) if not inteira), None)


# ---------------- Partes do texto (ato de aprovação e corpo anexo) ----------------
# A CLT (DL 5.452/1943) e os decretos que aprovam regulamento (RIR, Decreto 9.580/2018) trazem no mesmo
# compilado duas numerações: a do ato de aprovação (Art. 1º "Fica aprovada...", Art. 2º "entra em vigor")
# e a do corpo anexo (Art. 1º ... Art. 922). A Constituição reinicia no ADCT. Conferido em 10/12/2026:
# Código Penal, CPP, LINDB, Código Civil, CPC, CTN e Lei 6.404/1976 têm uma numeração só.

# linha que encerra o ato e abre o corpo anexo: a nota de publicação do Planalto ou um título curto
# (o Planalto às vezes escreve o título do anexo em caixa mista: "Anexo I", "Regulamento do ...")
_MARCO = re.compile(r"(?im)^(?:Este texto não substitui o publicado[^\n]*"
                    r"|(?:ANEXO|CONSOLIDAÇÃO|REGULAMENTO|REGIMENTO|CÓDIGO|ESTATUTO|ATO DAS DISPOSIÇÕES)\b[^\n]{0,200})$")
_NOTA_PUBLICACAO = re.compile(r"(?i)^Este texto não substitui")
_APROVACAO = re.compile(r"(?i)\b(?:ficam?\s+(?:aprovad|promulgad)[oa]s?|aprova\s+(?:o|a|os|as)\b|promulga\b"
                        r"|na\s+forma\s+do\s+texto\s+(?:anexo|apenso))")
_ADCT = re.compile(r"(?i)^ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS")


def _cabecalhos(texto: str) -> list[tuple[int, int, bool]]:
    """(posição, número, tem letra) de cada linha que abre artigo do próprio texto, fora de transcrição."""
    return [(a["pos"], a["n"], "-" in a["rotulo"]) for a in _abertura_de_artigos(texto) if not a["citado"]]


def partes(texto: str) -> list[dict]:
    """Divide o texto onde a numeração dos artigos recomeça (Art. 1 de novo, seguido de Art. 2) depois de um
    marco: a nota "Este texto não substitui o publicado..." ou um título (ANEXO, CONSOLIDAÇÃO, REGULAMENTO,
    ATO DAS DISPOSIÇÕES...). Artigo que venha depois da assinatura e de um título, fora da ordem, é do anexo (contrato ou
    regulamento-modelo), qualquer que seja o número. O título do ADCT, ou o de um anexo depois do qual a numeração anterior não volta,
    dispensa o art. 2º. Sem recomeço com marco, uma parte só, e nada muda na extração."""
    cabs = _cabecalhos(texto)
    cortes: list[tuple[int, str]] = []
    maior, anterior = 0, 0
    for i, (pos, num, com_letra) in enumerate(cabs):
        assinatura = _ASSINATURA.search(texto, anterior, pos) if maior >= 1 else None
        fim_do_ato = assinatura and (num not in (maior, maior + 1) or _titulo_de_anexo(texto[assinatura.end():pos]) is not None)
        if maior >= 1 and (num == 1 or fim_do_ato):
            marcos = [m for m in _MARCO.finditer(texto, anterior, pos) if not _ANEXO_CITADO.match(texto, m.start())]
            titulos = [m.group(0).strip() for m in marcos if not _NOTA_PUBLICACAO.match(m.group(0))]
            adct = any(_ADCT.match(x) for x in titulos)
            if com_letra and not adct and not fim_do_ato:               # 1º-A só abre parte nova sob o título do ADCT
                marcos = []
            seguido = any(n == 2 for _, n, _ in cabs[i + 1:i + 25])
            volta = any(n == maior + 1 for _, n, _ in cabs[i + 1:])
            if marcos and (seguido and num == 1 or adct or (titulos and not volta) or (fim_do_ato and titulos)):
                rotulo = titulos[0] if titulos else "anexo"
                if len(titulos) > 1 and re.fullmatch(r"(?i)ANEXO(?:\s+[IVXLC\d]+)?", rotulo):
                    rotulo = f"{rotulo}: {titulos[1]}"          # "ANEXO: REGULAMENTO DO IMPOSTO..."
                cortes.append((marcos[0].start(), rotulo[:120]))
                maior = 0
        maior = max(maior, num)
        anterior = pos
    saida, ini, rotulo = [], 0, "texto do ato"
    for corte, titulo in cortes + [(len(texto), "")]:
        n = sum(1 for p, _, _ in cabs if ini <= p < corte)
        saida.append({"inicio": ini, "fim": corte, "rotulo": rotulo, "artigos": n})
        ini, rotulo = corte, titulo
    return saida


def parte_principal(texto: str, ps: list[dict]) -> int:
    """Índice da parte que se cita pelo número do artigo. Ato curto (até 15 artigos) que aprova o que vem
    anexo ("Fica aprovada a Consolidação", "Fica aprovado o Regulamento"): o primeiro anexo (CLT, RIR).
    Fora disso, o texto do próprio ato (a Constituição, não o ADCT; a lei, não o anexo dela)."""
    if len(ps) > 1:
        p0 = ps[0]
        if p0["artigos"] <= 15 and _APROVACAO.search(texto[p0["inicio"]:p0["fim"]]):
            return 1
    return 0


def localizar_artigo(texto: str, artigo: str, parte: str = "principal") -> dict | None:
    """{"texto": ...} do artigo. Quando o texto tem mais de uma numeração, também "parte" (de onde veio),
    "partes_do_texto" e, se o número existe em outra parte, "mesmo_numero_em_outra_parte".
    parte: "principal" (padrão), "ato" (a primeira numeração: o decreto de aprovação; na Constituição, o texto
    permanente) ou "anexo" (a seguinte: a Consolidação, o Regulamento, o ADCT)."""
    ps = partes(texto)
    if len(ps) == 1 and parte == "anexo":
        return None                             # não há segunda numeração: devolver a única seria trocar o artigo pedido
    if len(ps) == 1:
        proprios, _ = _ocorrencias(texto, artigo)
        return _com_duvida({"texto": proprios[0]["texto"]}, proprios[0]) if proprios else None
    principal = parte_principal(texto, ps)
    ordem = {"ato": [0], "anexo": list(range(1, len(ps)))}.get(
        parte, [principal] + [j for j in range(len(ps)) if j != principal])
    achados = []
    for i in dict.fromkeys(ordem + list(range(len(ps)))):
        proprios, _ = _ocorrencias(texto[ps[i]["inicio"]:ps[i]["fim"]], artigo)
        if proprios:
            achados.append((i, proprios[0]))
    escolhido = next((a for a in achados if a[0] in ordem), None)
    if escolhido is None:
        return None
    r = {"texto": escolhido[1]["texto"], "parte": ps[escolhido[0]]["rotulo"], "partes_do_texto": [p["rotulo"] for p in ps]}
    if parte == "principal" and escolhido[0] != principal:
        r["aviso_parte"] = (f"O art. {artigo} não existe em '{ps[principal]['rotulo']}', a numeração principal "
                            f"deste texto; veio de '{r['parte']}'.")
    outros = [{"parte": ps[i]["rotulo"], "inicio_do_texto": b["texto"][:300]} for i, b in achados if i != escolhido[0]]
    if outros:
        r["mesmo_numero_em_outra_parte"] = outros
    return _com_duvida(r, escolhido[1])


def _com_duvida(r: dict, bloco: dict) -> dict:
    if bloco["duvida"]:
        r["aviso_recorte"] = ("Não foi possível determinar se este artigo é da própria norma ou de outra, que ela altera e "
                              "transcreve no artigo anterior. Confira na fonte antes de citar.")
    if bloco.get("faixa") and re.search(r"\w", re.sub(r"\([^()]*\)", "", _so_vigente(bloco["texto"]))):
        r["aviso_revogacao_em_conjunto"] = (f"Outra linha da página trata deste artigo em conjunto com outros: '{bloco['faixa'][:300]}'. "
                                            "Pode estar revogado: confira na fonte antes de citar.")
    return r


# ---------------- Conferência do cabeçalho (número e ano) ----------------
# A numeração dos decretos-leis recomeçou: decreto-lei/del0025.htm é o DL 25 de 1937 e
# decreto-lei/1965-1988/del0025.htm, o de 1966. A página só vale se o cabeçalho disser o número e o ano pedidos.

_TIPO_CABECALHO = {"lei": "LEI", "lc": "LEI COMPLEMENTAR", "decreto-lei": "DECRETO-LEI", "decreto": "DECRETO",
                   "ec": "EMENDA CONSTITUCIONAL", "mp": "MEDIDA PROVISÓRIA"}


def ler_cabecalho(texto: str, tipo: str) -> tuple[str, str] | None:
    """(número sem pontos, ano) do título da norma, nos primeiros 5.000 caracteres, ou None se não for lido."""
    rotulo = _TIPO_CABECALHO.get(tipo)
    if not rotulo:
        return None
    rot = re.escape(rotulo).replace("Ó", "[ÓO]").replace(r"\-", r"[\s-]").replace(r"\ ", r"\s+")
    m = re.search(rf"(?im)^\s*{rot}\s+N\s*[º°o.]*\s*[º°]?\s*(\d[\d.]*(?:\s*-\s*\d+)?)\s*[,.–-]?\s*DE\s+([\s\S]{{0,40}}?)(\d{{4}})\b",
                  texto[:5000])
    if not m:
        return None
    return re.sub(r"[\s.]", "", m.group(1)), m.group(3)


def conferir_cabecalho(texto: str, tipo: str, numero: str, ano: str) -> bool | None:
    """True se o título bate com número e ano; False se diverge; None se não foi lido (Constituição incluída)."""
    lido = ler_cabecalho(texto, tipo)
    if lido is None:
        return None
    num, a = lido
    base, _, reed = num.partition("-")
    nb, _, nr = str(numero).partition("-")
    pb, pr = re.sub(r"\D", "", nb), re.sub(r"\D", "", nr)
    return base.lstrip("0") == pb.lstrip("0") and reed == pr and a == str(ano)
