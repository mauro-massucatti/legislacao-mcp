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
VERSAO_CACHE = "v3"     # o que se guarda é o texto já limpo: mudou a limpeza, muda a versão (28/12/2026)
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
        if len(itens) > 30:
            saida[-1]["dispositivos_omitidos"] = len(itens) - 30
    return saida


def numero_do_artigo(artigo: str) -> str:
    """'art. 1.052-A' vira '1052-A'. Parágrafo, inciso ou ADCT junto do número é erro com instrução: antes, "50, § 1º"
    respondia que o artigo não existia, e no Senado virava "501"."""
    n = _rotulo(str(artigo).strip(" \"'“”-"))              # "1845" entre aspas e "1082-" já chegaram assim
    if re.fullmatch(r"\d+(?:-?[A-Z]{1,2})?", n):
        return re.sub(r"^(\d+)-?([A-Z]+)$", r"\1-\2", n)
    if re.search(r"(?i)adct|transit", str(artigo)):
        raise ErroLegislacao(f"Para '{artigo}', informe só o número em 'artigo', norma='constituição' e parte='anexo' (o ADCT).")
    raise ErroLegislacao(f"Não reconheci o artigo '{artigo}'. Informe só o número ('50', '1.033', '1.052-A'): parágrafos, "
                         "incisos e alíneas vêm no texto do artigo.")


_MUDA_TEXTO = re.compile(r"\((?:Alteração|Acréscimo|Revogação|Revogação de Parte do Texto|Supressão|Renumeração)\)$")


def _data(s: str | None) -> tuple[int, int, int]:
    m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})", s or "")
    return (int(m[3]), int(m[2]), int(m[1])) if m else (0, 0, 0)


def nao_incorporadas(alt: list[dict], bloco: str, desde_ano: int) -> list[dict]:
    """Normas que, para o Senado, mudaram o texto do artigo e que o Planalto não cita nele, salvo se o mesmo
    dispositivo já traz norma posterior: vigência futura ou compilação atrasada (CLT, art. 392, e a Lei 15.371/2026, em 28/12/2026)."""
    def citada(a: dict) -> bool:
        m = re.search(r"nº ([\d.]+)", a["norma"] or "")
        return bool(m) and re.search(rf"(?<![\d.]){m[1].replace('.', '[.]?')}(?![\d])", bloco) is not None
    def alvos(a: dict) -> list[str]:
        return [d.rpartition(" (")[0].strip() for d in a["dispositivos"]]
    citadas = [(_data(a["data"]), alvos(a)) for a in alt if citada(a)]

    def superada(a: dict) -> bool:
        depois = [x for quando, xs in citadas if quando > _data(a["data"]) for x in xs]
        return all(any(x.startswith(y) or y.startswith(x) for y in depois) for x in alvos(a))
    return [a for a in alt if _data(a["data"])[0] >= desde_ano and not citada(a)
            and re.match(r"(?:Lei|Decreto|Medida|Emenda)", a["norma"] or "")
            and any(_MUDA_TEXTO.search(d) for d in a["dispositivos"])
            and not superada(a)]


def revogacao_da_norma(alt: list[dict]) -> str | None:
    """"Lei nº 14.133 de 01/04/2021", se o Senado registra a revogação da norma no todo."""
    return next((a["norma"] for a in reversed(alt) if re.search(r"(?i)revogação.*norma no todo", a["efeito"] or "")
                 and "provis" not in (a["efeito"] or "").lower()), None)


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
    if meta.exists() and txt.exists():
        url_g = json.loads(meta.read_text())["url"]
        texto_g = txt.read_text(encoding="utf-8")
        if conferir_cabecalho(texto_g, tipo, numero, ano) is not False:
            if time.time() - txt.stat().st_mtime < VALIDADE_TEXTO_S:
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
                    txt.write_text(texto, encoding="utf-8")
                    meta.write_text(json.dumps({"url": url}))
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


def data_da_consulta(tipo: str, numero: str, ano: str) -> str | None:
    """Dia em que o texto guardado foi baixado do Planalto (AAAA-MM-DD): pode ter até três dias."""
    txt = _caminho_cache(f"{tipo}:{numero}:{ano}", ".txt")
    return time.strftime("%Y-%m-%d", time.localtime(txt.stat().st_mtime)) if txt.exists() else None


def _decodificar(b: bytes) -> str:
    try:
        return b.decode("utf-8-sig")        # página acentuada em outra codificação nunca é UTF-8 válido por acaso
    except UnicodeDecodeError:
        pass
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
AVISO_ESTILO = ("[A página usa uma regra de estilo que risca texto e que o conector não soube aplicar: pode haver redação "
                "anterior sem marca]")


def _declaracoes(css: str) -> list[tuple[str, str, bool]]:
    """(propriedade, valor, é !important) das declarações que mudam o risco ou escondem o texto, na ordem."""
    saida = []
    for d in css.lower().split(";"):
        prop, _, valor = d.partition(":")
        prop = {"text-decoration-line": "text-decoration"}.get(prop.strip(), prop.strip())
        if prop in ("text-decoration", "display", "visibility") and valor.strip():
            saida.append((prop, valor.replace("!important", " ").strip(), "!important" in valor))
    return saida


class _Folhas(HTMLParser):
    """Só o conteúdo de <style> que vale na tela (o que está em comentário condicional do Word não vale)."""

    def __init__(self) -> None:
        super().__init__()
        self.css, self.dentro = "", False

    def handle_starttag(self, tag, attrs):
        if tag == "style":
            self.dentro = bool(re.search(r"all|screen|^$", (dict(attrs).get("media") or "").lower()))

    def handle_endtag(self, tag):
        if tag == "style":
            self.dentro = False

    def handle_data(self, dados):
        if self.dentro:
            self.css += dados + "\n"


_SELETOR = re.compile(r"(\*|[a-z][\w-]*)?((?:[.#][\w-]+)*)")


def _regras_de_estilo(css: str) -> tuple[list[tuple], bool]:
    """([(partes do seletor, especificidade, declarações)], se ficou regra de risco sem interpretar)."""
    css = re.sub(r"(?s)/\*.*?\*/", "", css.lower()).replace("<!--", "").replace("-->", "")
    regras, incerto, i = [], False, 0
    while (abre := css.find("{", i)) >= 0:
        prelude, nivel, j = css[i:abre].rpartition(";")[2].strip(), 1, abre + 1
        while j < len(css) and nivel:
            nivel += {"{": 1, "}": -1}.get(css[j], 0)
            j += 1
        corpo, i = css[abre + 1:j - 1], j
        if prelude.startswith("@"):
            if re.match(r"@media\s+(?:only\s+)?(?:screen|all)\s*$", prelude):
                dentro, duvida = _regras_de_estilo(corpo)
                regras, incerto = regras + dentro, incerto or duvida
            elif "line-through" in corpo and not re.match(r"@media\s+(?:only\s+)?print\b", prelude):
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
                    # :hover e afins só valem com o mouse em cima; o resto que risque fica como dúvida declarada
                    if any("line-through" in v for _, v, _ in decl) and not re.search(r":(?:hover|active|focus)", seletor):
                        incerto = True
                    break
                tag = None if m[1] in (None, "*") else m[1]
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
    ident: str = ""
    classes: frozenset = frozenset()


class _Leitor(HTMLParser):
    """Lê a página como o navegador a mostra: (trecho, riscado) em ordem. O Planalto risca de dois modos, com
    <strike>, <s> ou <del> e com style="text-decoration:line-through"; este é o da LC 123/2006 e da LC 214/2025, e
    até 28/12/2026 passava sem marca, de modo que a redação antiga saía como vigente. Regra em folha de estilo da
    própria página também conta; vale a declaração que venceria no navegador."""

    def __init__(self, regras: list[tuple] = ()) -> None:
        super().__init__(convert_charrefs=True)
        self.regras = regras
        self.pilha: list[_Elemento] = []
        self.riscos = self.sumidos = 0
        self.saida: list[tuple[str, bool]] = []
        self.mudo: str | None = None
        self.cabeca = False

    def _empilhar(self, e: _Elemento) -> None:
        self.pilha.append(e)
        self.riscos += e.risca
        self.sumidos += e.some

    def _tirar(self, i: int) -> None:
        e = self.pilha.pop(i)
        self.riscos -= e.risca
        self.sumidos -= e.some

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
                reabrir.append(self.pilha[k])
        while len(self.pilha) > i:
            self._tirar(-1)
        for e in reabrir:
            self._empilhar(e)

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
        i, direto = len(self.pilha) - 1, partes[-1][3]
        for p in reversed(partes[:-1]):
            while i >= 0 and not serve(p, self.pilha[i]):
                if direto:
                    return False
                i -= 1
            if i < 0:
                return False
            i, direto = i - 1, p[3]
        return True

    def _elemento(self, tag: str, attrs: dict[str, str]) -> _Elemento:
        """O elemento com o estilo que vale: padrão da tag, folha da página, atributo style e, acima, !important."""
        e = _Elemento(tag, ident=attrs.get("id", "").lower(), classes=frozenset(attrs.get("class", "").lower().split()))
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
        if tag in ("script", "style", "title"):
            self.mudo = tag
            return
        if tag in _BLOCOS and (i := self._procurar({"p"}, _CELULAS)) is not None:
            self._fechar_ate(i)
        if tag in _FECHA_ANTES:
            while (i := self._procurar(*_FECHA_ANTES[tag])) is not None:
                self._fechar_ate(i)
        if tag in _BLOCOS or tag == "br":
            self._quebra("\n")
        elif tag in _CELULAS:
            self._quebra(" ")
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
            if (i := self._procurar({tag}, _CELULAS)) is not None:
                self._tirar(i)
        elif (i := self._procurar({tag}, _BLOCOS | _CELULAS)) is not None:
            self._fechar_ate(i)

    def handle_data(self, dados):
        if self.mudo or (self.cabeca and not dados.strip()):
            return
        self.cabeca = False
        if self._oculto():
            if re.search(r"\w", dados) and not (self.saida and self.saida[-1][0] == OCULTO):
                self.saida.append((OCULTO, False))
            return
        if dados.strip() in ("o", "a") and any(e.tag == "sup" for e in self.pilha[-4:]):
            dados = {"o": "º", "a": "ª"}[dados.strip()]                  # n<sup>o</sup>, 1<sup>a</sup>
        self.saida.append((re.sub(r"\s+", " ", dados), self.riscos > 0))


def limpar_planalto(h: str) -> str:
    """O texto da página, um parágrafo por linha, com o trecho riscado entre [[ ]] em cada linha que o tenha.
    Marca de formatação não vira espaço: o Planalto parte palavra e número no meio (R$ 4.800.000,<span>00)."""
    regras, incerto = [], False
    if re.search(r"(?is)<style\b.*?(?:line-through|none|hidden)", h):
        folhas = _Folhas()
        folhas.feed(h)
        folhas.close()
        regras, incerto = _regras_de_estilo(folhas.css)
    leitor = _Leitor(regras)
    leitor.feed(h)
    leitor.close()
    linhas: list[list[tuple[str, bool]]] = [[]]
    for trecho, riscado in leitor.saida:
        if trecho == "\n":
            linhas.append([])
        else:
            linhas[-1].append((trecho, riscado))
    texto = re.sub(r"\n{3,}", "\n\n", "\n".join(_montar_linha(linha) for linha in linhas)).strip()
    return f"{AVISO_ESTILO}\n\n{texto}" if incerto else texto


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
# "Art 3º", "Art. . 154", "Art..87" e risca só o número ("Art. [[...: 115"). O travessão do estilo antigo
# ("Art. 13 - A Carteira...") tem espaço depois do hífen e não é letra de artigo acrescido.
_M = r"(?:\[\[texto anterior ou revogado: )?"
_ORDINAL = r"(?:\s?(?:º|°|o(?![a-zà-ÿ])))?"
_ABRE_ARTIGO = re.compile(rf"(?m)^{_M}[ ]*(?:Art|ART|rt(?=\. \d))[ .]*{_M}(?<=[ .])(\d{{1,3}}(?:\.\d{{3}})+|\d+){_ORDINAL}"
                          r"(?:\s?[-‐‑–]([A-Z]{1,2})(?![A-Za-zà-ÿ]))?")
_FAIXA = re.compile(rf"(?m)^{_M}[ ]*(?:Art|ART)s?[ .]*(\d[\d.]*){_ORDINAL}\.?\s*(a|e)\s+(?:art\.\s*)?(\d[\d.]*){_ORDINAL}"
                    rf"[\s.\-–]*(?:\]\])?\s*{_M}\(?\s*(?i:revogad|vetad|suprimid)[^\n]*")
_PARTIDO = re.compile(r" (\d{1,2})(?=\s?[.\-–º])")
_ABRE_ASPA = re.compile(rf"^{_M}\s*[“\"]")
_FECHA_ASPA = re.compile(r"[”\"]\s*(?:\]\])?[\s.;,]*(?:\(\s*NR\s*\))?[\s.;,]*(?:\]\])?(?:\s*\([^()]*\))*[\s.;]*$")


def _numero_inteiro(n: str) -> int:
    return int(n.replace(".", "") or 0)


def _abertura_de_artigos(texto: str) -> list[dict]:
    """Cada linha que abre artigo: posição, rótulo ("1052-A") e se está dentro de transcrição entre aspas, isto é,
    se é artigo de outra lei, citado por lei que a altera ('passa a vigorar com a seguinte redação: “Art. ...” (NR)')."""
    citado_ate = []
    aberta: int | None = None
    for m in re.finditer(r"(?m)^[^\n]*$", texto):
        linha = m.group(0)
        if aberta is None and _ABRE_ASPA.match(linha):
            aberta = m.start()
            if _FECHA_ASPA.search(linha[_ABRE_ASPA.match(linha).end():]):
                aberta = None
        elif aberta is not None and _FECHA_ASPA.search(linha):
            citado_ate.append((aberta, m.end()))
            aberta = None
    saida, i = [], 0
    for m in _ABRE_ARTIGO.finditer(texto):
        if texto[m.end():m.end() + 2].lstrip(" ").startswith(","):          # "Art. 1º, art. 2º e..." é remissão
            continue
        while i < len(citado_ate) and citado_ate[i][1] < m.start():
            i += 1
        aspa = i if i < len(citado_ate) and citado_ate[i][0] <= m.start() else None
        numero = m.group(1).replace(".", "")
        partido = _PARTIDO.match(texto, m.end())                            # "Art. 5 7. (VETADO)" depois do 56
        if partido and saida and int(numero + partido.group(1)) == saida[-1]["n"] + 1:
            numero += partido.group(1)
        saida.append({"pos": m.start(), "n": int(numero), "rotulo": numero + (f"-{m.group(2)}" if m.group(2) else ""),
                      "aspa": aspa, "citado": False})
    _marcar_citados(saida)
    return saida


def _marcar_citados(abre: list[dict]) -> None:
    """Artigo de outra lei transcrito no meio desta. Dois sinais: estar entre aspas, ou saltar na numeração e ela
    depois voltar ao ponto (174, 341, 342, 175). A aspa sozinha não basta, porque o Planalto esquece de fechá-las
    (Lei 6.404/1976, art. 124): se a numeração segue contínua por dentro e depois dela, o artigo é da própria lei."""
    ultimo, i = 0, 0
    while i < len(abre):
        a = abre[i]
        fim = i + 1
        if a["aspa"] is not None:
            while fim < len(abre) and abre[fim]["aspa"] == a["aspa"]:
                fim += 1
            depois = abre[fim]["n"] if fim < len(abre) else None
            segue = a["n"] in (ultimo, ultimo + 1)
            if (not segue) if depois is None else (depois == 1 or ultimo <= depois <= ultimo + (1 if segue else 3)):
                for x in abre[i:fim]:
                    x["citado"] = True
                i = fim
                continue
        if ultimo and a["n"] not in (ultimo, ultimo + 1) and a["rotulo"] != "1":
            for j in range(i + 1, len(abre)):
                if abre[j]["rotulo"] == "1" and abre[j]["aspa"] is None:       # recomeço: outra parte do texto
                    break
                if abre[j]["n"] == ultimo + 1 and abre[j]["aspa"] is None:
                    for x in abre[i:j]:
                        x["citado"] = True
                    break
            if a["citado"]:
                i = j
                continue
        ultimo = a["n"]
        i += 1


def _rotulo(artigo: str) -> str:
    n = re.sub(r"(?i)^\s*art(?:igo)?\b\.?", "", str(artigo)).replace("º", "").replace("°", "")
    n = re.sub(r"[‐‑–]", "-", re.sub(r"[\s.]", "", n)).upper()
    return re.sub(r"^(\d+)O(?=$|-)", r"\1", n)                              # "5o", "5o-A"


_ASSINATURA = re.compile(r"(?m)^(?:Bras[ií]lia|Rio de Janeiro)\b[^\n\d]{0,20}\d{1,2}[^\n\d]{0,25}\d{4}\b")
LIMITE_ULTIMO_ARTIGO = 15000


def _sem_encerramento(bloco: str) -> str:
    """Depois do último artigo vêm a assinatura e, às vezes, anexos e tabelas longos, que não são texto dele."""
    m = _ASSINATURA.search(bloco)
    if m and m.start() > 0 and len(bloco) - m.start() > 1000:
        return bloco[:m.start()].strip()
    if len(bloco) > LIMITE_ULTIMO_ARTIGO:
        return bloco[:LIMITE_ULTIMO_ARTIGO] + ("\n[... cortado: é o último artigo e o que segue no Planalto inclui "
                                               "anexos; confira na fonte]")
    return bloco


def _ocorrencias(texto: str, artigo: str) -> tuple[list[str], list[str]]:
    """(blocos do próprio texto, blocos citados de outra lei) para o artigo. Redações sucessivas do mesmo artigo,
    uma logo depois da outra, formam um bloco só; o bloco vai até o próximo artigo do próprio texto."""
    n = _rotulo(artigo)
    abre = _abertura_de_artigos(texto)
    limites = [m.start() for m in _FAIXA.finditer(texto)]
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
        fim = min([fim] + [p for p in limites if p > a["pos"]])
        bloco = texto[a["pos"]:fim].strip()
        (citados if a["citado"] else proprios).append(_sem_encerramento(bloco) if fim == len(texto) else bloco)
    return proprios, citados


def _extrair_bloco(texto: str, artigo: str) -> str | None:
    proprios, _ = _ocorrencias(texto, artigo)
    if proprios:
        return proprios[0]
    n = _rotulo(artigo)
    if n.isdigit():                                     # "Arts. 52 a 58 (Revogados pelo Decreto-lei nº 406, de 1968)"
        for m in _FAIXA.finditer(texto):
            ini, fim = _numero_inteiro(m.group(1)), _numero_inteiro(m.group(3))
            if int(n) in (ini, fim) or (m.group(2) == "a" and ini < int(n) < fim):
                return m.group(0).strip()
    return None


def artigo_so_transcrito(texto: str, artigo: str) -> str | None:
    """O trecho, quando o número só aparece como artigo de outra lei, transcrito pela lei que a altera."""
    proprios, citados = _ocorrencias(texto, artigo)
    if proprios:
        return None
    if citados:
        return citados[0]
    n = _rotulo(artigo)                                  # a linha que já começa pela aspa: “Art. 50. ...
    for m in re.finditer(r"(?m)^[ ]*[“\"]\s*Art[ .]*(\d[\d.]*)(?:\s?[º°o])?(?:\s?[-‐‑–]([A-Z]{1,2})\b)?[^\n]*", texto):
        if m.group(1).replace(".", "") + (f"-{m.group(2)}" if m.group(2) else "") == n:
            return m.group(0).strip()
    return None


_SITUACAO = re.compile(r"(?i)(?:^|[(\s])((?:revogad[oa]|convertid[oa])\s+(?:pel[oa]|n[oa])\s+[^()\n]{5,90})")


def situacao_no_topo(texto: str) -> str | None:
    """O aviso do Planalto antes do art. 1º sobre a norma inteira: "Revogado pela Lei nº 14.133, de 2021"."""
    m = _ABRE_ARTIGO.search(texto)
    topo = re.sub(r"\[\[.*?\]\]", " ", texto[:min(m.start() if m else 5000, 5000)])
    achado = _SITUACAO.search(topo)
    return achado.group(1).strip() if achado else None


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
    return [(a["pos"], int(a["rotulo"].partition("-")[0]), "-" in a["rotulo"])
            for a in _abertura_de_artigos(texto) if not a["citado"]]


def partes(texto: str) -> list[dict]:
    """Divide o texto onde a numeração dos artigos recomeça (Art. 1 de novo, seguido de Art. 2) depois de um
    marco: a nota "Este texto não substitui o publicado..." ou um título (ANEXO, CONSOLIDAÇÃO, REGULAMENTO,
    ATO DAS DISPOSIÇÕES...). Sem recomeço com marco, uma parte só, e nada muda na extração."""
    cabs = _cabecalhos(texto)
    cortes: list[tuple[int, str]] = []
    maior, anterior = 0, 0
    for i, (pos, num, com_letra) in enumerate(cabs):
        if num == 1 and maior >= 1 and any(n == 2 for _, n, _ in cabs[i + 1:i + 25]) and not com_letra:
            marcos = list(_MARCO.finditer(texto, anterior, pos))
            if marcos:
                titulos = [m.group(0).strip() for m in marcos if not _NOTA_PUBLICACAO.match(m.group(0))]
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
    if len(ps) == 1:
        bloco = _extrair_bloco(texto, artigo)
        return {"texto": bloco} if bloco else None
    principal = parte_principal(texto, ps)
    ordem = {"ato": [0], "anexo": list(range(1, len(ps)))}.get(
        parte, [principal] + [j for j in range(len(ps)) if j != principal])
    achados = []
    for i in dict.fromkeys(ordem + list(range(len(ps)))):
        bloco = _extrair_bloco(texto[ps[i]["inicio"]:ps[i]["fim"]], artigo)
        if bloco:
            achados.append((i, bloco))
    escolhido = next((a for a in achados if a[0] in ordem), None)
    if escolhido is None:
        return None
    r = {"texto": escolhido[1], "parte": ps[escolhido[0]]["rotulo"], "partes_do_texto": [p["rotulo"] for p in ps]}
    if parte == "principal" and escolhido[0] != principal:
        r["aviso_parte"] = (f"O art. {artigo} não existe em '{ps[principal]['rotulo']}', a numeração principal "
                            f"deste texto; veio de '{r['parte']}'.")
    outros = [{"parte": ps[i]["rotulo"], "inicio_do_texto": b[:300]} for i, b in achados if i != escolhido[0]]
    if outros:
        r["mesmo_numero_em_outra_parte"] = outros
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
