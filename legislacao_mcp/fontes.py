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
import html
import json
import logging
import os
import re
import time
from pathlib import Path

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)

SENADO = "https://legis.senado.leg.br/dadosabertos"
PLANALTO = "https://www.planalto.gov.br/ccivil_03"
CACHE = Path(os.environ.get("LEGISLACAO_CACHE", "~/Library/Caches/legislacao-mcp")).expanduser()
VALIDADE_TEXTO_S = 3 * 24 * 3600
UA = "Mozilla/5.0 (Macintosh) legislacao-mcp/0.1 (Massucatti e Advogados)"
TIMEOUT = 40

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
    "clt": ("decreto-lei", "5452", "1943"),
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
    return httpx.AsyncClient(timeout=timeout, headers={"User-Agent": UA}, follow_redirects=True)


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
    j = await senado("legislacao/lista", params)
    docs = _lista((j.get("ListaDocumento", {}).get("documentos") or {}).get("documento"))
    if reedicao:
        docs = [d for d in docs if str(d.get("norma", "")).startswith(f"{cod}-{base}-{reedicao}-")]
    elif tipo == "mp":
        docs = [d for d in docs if re.match(rf"{cod}-{base}-\d{{4}}-", str(d.get("norma", "")))] or docs
    if not docs:
        raise ErroLegislacao(f"O Senado não tem {tipo} {numero}/{ano}.")
    det = await senado(f"legislacao/{docs[0]['id']}")
    d = _lista(det.get("DetalheDocumento", {}).get("documentos", {}).get("documento"))[0]
    return d


def alteracoes(det: dict, artigo: str | None = None) -> list[dict]:
    """As normas posteriores que atingiram a norma (ou só o artigo pedido)."""
    alvo = None
    if artigo:
        n = re.sub(r"[^0-9A-Za-z-]", "", artigo.lower().replace("º", "").replace("°", ""))
        alvo = re.compile(rf"\bart\.?\s*{re.escape(n)}(?![0-9-])", re.I)
    saida = []
    for v in _lista((det.get("vides") or {}).get("vide")):
        itens = [i for i in _lista((v.get("itens") or {}).get("item"))]
        if alvo:
            itens = [i for i in itens if alvo.search((i.get("dispositivo") or "").replace("º", ""))]
            if not itens:
                continue
        saida.append({
            "norma": v.get("nomeNormaPosterior"), "data": v.get("datAssinatura"),
            "efeito": v.get("comentario"),
            "dispositivos": [f"{(i.get('dispositivo') or '').strip()} ({i.get('comentario')})" for i in itens][:30],
        })
    return saida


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
    elif tipo == "lc":
        bases.append(f"leis/lcp/lcp{n}")
    elif tipo == "decreto-lei":
        bases += [f"decreto-lei/del{n.zfill(4)}", f"decreto-lei/del{n}"]
    elif tipo == "decreto":
        if ato:
            bases.append(f"{ato}/{a}/decreto/d{n}")
        if 2000 <= a <= 2003:
            bases.append(f"decreto/{a}/d{n}")
        bases += [f"decreto/d{n}", f"decreto/antigos/d{n}"]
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
    vistos, saida = set(), []
    for b in bases:
        for s in ("compilado", "compilada", "consol", ""):
            u = f"{PLANALTO}/{b}{s}.htm"
            if u not in vistos:
                vistos.add(u)
                saida.append(u)
    return saida


def _caminho_cache(chave: str, ext: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE / (hashlib.sha1(chave.encode()).hexdigest()[:16] + ext)


async def texto_planalto(tipo: str, numero: str, ano: str) -> tuple[str, str]:
    """(url, texto limpo) da versão compilada quando existe."""
    chave = f"{tipo}:{numero}:{ano}"
    meta = _caminho_cache(chave, ".json")
    txt = _caminho_cache(chave, ".txt")
    if meta.exists() and txt.exists() and time.time() - txt.stat().st_mtime < VALIDADE_TEXTO_S:
        return json.loads(meta.read_text())["url"], txt.read_text(encoding="utf-8")
    async with _cliente() as c:
        for url in candidatos(tipo, numero, ano):
            try:
                r = await c.get(url)
            except httpx.HTTPError:
                continue
            if r.status_code == 200 and len(r.content) > 2000:
                texto = limpar_planalto(_decodificar(r.content))
                txt.write_text(texto, encoding="utf-8")
                meta.write_text(json.dumps({"url": url}))
                return url, texto
    raise ErroLegislacao(f"Não achei o texto de {tipo} {numero}/{ano} no Planalto pelos padrões conhecidos.")


def _decodificar(b: bytes) -> str:
    cabeca = b[:3000].decode("ascii", "ignore").lower()
    m = re.search(r"charset=([\w-]+)", cabeca)
    cod = (m.group(1) if m else "windows-1252").replace("iso-8859-1", "windows-1252")
    try:
        return b.decode(cod)
    except (LookupError, UnicodeDecodeError):
        return b.decode("windows-1252", "replace")


_RISCO = re.compile(r"<(strike|s|del)\b[^>]*>(.*?)</\1\s*>", re.I | re.S)


def limpar_planalto(h: str) -> str:
    h = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", h)
    # quebra de linha do código-fonte não é parágrafo: no Planalto ela cai no meio da frase e
    # punha remissões ("art. 856") no começo de linha, onde passavam por artigo novo (CPC 855)
    h = re.sub(r"\s+", " ", h)
    # texto revogado ou de redação anterior vem riscado: marcar em vez de perder
    h = _RISCO.sub(lambda m: " [[texto anterior ou revogado: " + re.sub(r"<[^>]+>", " ", m.group(2)) + "]] ", h)
    h = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</tr>", "\n", h)
    h = re.sub(r"<[^>]+>", " ", h)
    h = html.unescape(h).replace(" ", " ")
    h = re.sub(r"[ \t]+", " ", h)
    h = re.sub(r" +([,;:])", r"\1", h)                       # "art. 856 ," vira "art. 856,"
    h = "\n".join(linha.strip() for linha in h.splitlines())
    return re.sub(r"\n{3,}", "\n\n", h).strip()


def extrair_artigo(texto: str, artigo: str) -> str | None:
    n = artigo.lower().replace("art.", "").replace("art", "").replace("º", "").replace("°", "").strip()
    n = re.sub(r"\s+", "", n)
    base_num, _, letra = n.upper().partition("-")
    if base_num.isdigit() and len(base_num) > 3:            # 1033 casa "1033" e "1.033"
        num = rf"{base_num[:-3]}\.?{base_num[-3:]}"
    else:
        num = re.escape(base_num)
    if letra:
        num += rf"\s*-\s*{re.escape(letra)}"
    # Só "Art." ou "ART." abrem artigo; "art." minúsculo é remissão dentro do texto
    inicio = re.compile(rf"(?m)^(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*{num}(?:º|°|o)?(?![0-9]|-[A-Z])\.?")
    proximo = re.compile(r"(?m)^(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*\d+")
    m = inicio.search(texto)
    if not m:
        return None
    resto = texto[m.end():]
    fim = None
    for p in proximo.finditer(resto):
        trecho_num = re.match(r".*?(?:Art|ART)\.\s*([\d.]+(?:-[A-Z])?)", p.group(0) + resto[p.end():p.end() + 6])
        rotulo = trecho_num.group(1).replace(".", "") if trecho_num else ""
        if rotulo.upper() != n.upper():
            fim = p.start()
            break
    bloco = texto[m.start(): m.end() + (fim if fim is not None else min(len(resto), 15000))]
    return bloco.strip()
