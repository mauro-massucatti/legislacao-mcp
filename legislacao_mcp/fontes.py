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

import httpx

logging.getLogger("httpx").setLevel(logging.WARNING)

SENADO = "https://legis.senado.leg.br/dadosabertos"
PLANALTO = "https://www.planalto.gov.br/ccivil_03"
CACHE = Path(os.environ.get("LEGISLACAO_CACHE", "~/Library/Caches/legislacao-mcp")).expanduser()
VALIDADE_TEXTO_S = 3 * 24 * 3600
# O Planalto deixa pendurada a conexão de quem se apresenta como "curl/..." ou "python-httpx/..." (conferido em
# 10/12/2026: sem resposta em 20 s); com este cabeçalho, que identifica a ferramenta, responde 200 em 1,4 s.
UA = "Mozilla/5.0 (Macintosh) legislacao-mcp/0.1 (Massucatti e Advogados)"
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
    return CACHE / (hashlib.sha1(chave.encode()).hexdigest()[:16] + ext)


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


def _decodificar(b: bytes) -> str:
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
_VAZIOS = {"area", "base", "basefont", "br", "col", "hr", "img", "input", "link", "meta", "param", "wbr"}
_CORPO_RISCADO = re.compile(r"text-decoration(?:-line)?\s*:[^;]*line-through", re.I)
MARCA = "[[texto anterior ou revogado: "


class _Leitor(HTMLParser):
    """Lê a página como o navegador a mostra: (trecho, riscado) em ordem. O Planalto risca de dois modos, com
    <strike>, <s> ou <del> e com style="text-decoration:line-through"; este é o da LC 123/2006 e da LC 214/2025, e
    até 28/12/2026 passava sem marca, de modo que a redação antiga saía como vigente."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.pilha: list[tuple[str, bool]] = []
        self.riscos = 0
        self.saida: list[tuple[str, bool]] = []
        self.mudo: str | None = None

    def _abrir(self, tag: str, riscado: bool) -> None:
        self.pilha.append((tag, riscado))
        self.riscos += riscado

    def _tirar(self, i: int) -> None:
        self.riscos -= self.pilha.pop(i)[1]

    def _fechar_ate(self, i: int) -> None:
        """Fecha tudo da posição i para cima; a formatação que ficou aberta continua valendo."""
        reabrir = [e for e in self.pilha[i + 1:] if e[0] in _FORMATACAO]
        while len(self.pilha) > i:
            self._tirar(-1)
        for tag, riscado in reabrir:
            self._abrir(tag, riscado)

    def _procurar(self, tag: str, barreira: set[str]) -> int | None:
        for i in range(len(self.pilha) - 1, -1, -1):
            if self.pilha[i][0] == tag:
                return i
            if self.pilha[i][0] in barreira:
                return None
        return None

    def handle_starttag(self, tag, attrs):
        if self.mudo:
            if tag == "body":
                self.mudo = None
            else:
                return
        if tag in ("script", "style", "head", "title"):
            self.mudo = tag
            return
        if tag in _BLOCOS and (i := self._procurar("p", _CELULAS)) is not None:
            self._fechar_ate(i)
        if tag in _BLOCOS or tag == "br":
            self.saida.append(("\n", False))
        elif tag in _CELULAS:
            self.saida.append((" ", False))
        if tag in _VAZIOS:
            return
        estilo = next((v for k, v in attrs if k == "style" and v), "")
        self._abrir(tag, tag in ("strike", "s", "del") or bool(_CORPO_RISCADO.search(estilo)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)          # em HTML, a barra de <span/> não fecha nada

    def handle_endtag(self, tag):
        if self.mudo:
            if tag == self.mudo:
                self.mudo = None
            return
        if tag in _BLOCOS:
            self.saida.append(("\n", False))
            if (i := self._procurar(tag, _CELULAS if tag not in ("table", "tr", "tbody", "thead", "tfoot") else set())) is not None:
                self._fechar_ate(i)
        elif tag in _CELULAS:
            self.saida.append((" ", False))
            if (i := self._procurar(tag, {"table"})) is not None:       # formatação não atravessa célula
                while len(self.pilha) > i:
                    self._tirar(-1)
        elif tag in _FORMATACAO:
            if (i := self._procurar(tag, _CELULAS)) is not None:
                self._tirar(i)
        elif (i := self._procurar(tag, _BLOCOS | _CELULAS)) is not None:
            self._fechar_ate(i)

    def handle_data(self, dados):
        if self.mudo:
            return
        if dados.strip() in ("o", "a") and any(t == "sup" for t, _ in self.pilha[-4:]):
            dados = {"o": "º", "a": "ª"}[dados.strip()]                  # n<sup>o</sup>, 1<sup>a</sup>
        self.saida.append((re.sub(r"\s+", " ", dados), self.riscos > 0))


def limpar_planalto(h: str) -> str:
    """O texto da página, um parágrafo por linha, com o trecho riscado entre [[ ]] em cada linha que o tenha.
    Marca de formatação não vira espaço: o Planalto parte palavra e número no meio (R$ 4.800.000,<span>00)."""
    leitor = _Leitor()
    leitor.feed(h)
    leitor.close()
    linhas: list[list[tuple[str, bool]]] = [[]]
    for trecho, riscado in leitor.saida:
        if trecho == "\n":
            linhas.append([])
        else:
            linhas[-1].append((trecho, riscado))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(_montar_linha(linha) for linha in linhas)).strip()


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


def _extrair_bloco(texto: str, artigo: str) -> str | None:
    n = artigo.lower().replace("art.", "").replace("art", "").replace("º", "").replace("°", "").strip()
    n = re.sub(r"[\s.]", "", n)
    base_num, _, letra = n.upper().partition("-")
    if base_num.isdigit() and len(base_num) > 3:            # 1033 casa "1033" e "1.033"
        num = rf"{base_num[:-3]}\.?{base_num[-3:]}"
    else:
        num = re.escape(base_num)
    # Ordinal antes da letra, como no Planalto: "Art. 4 o -A.", "Art. 1º-A", "Art. 1.052-A". O travessão do
    # estilo antigo ("Art. 13 - A Carteira...") tem espaço depois do hífen e não é letra de artigo acrescido.
    ordinal = r"(?:\s?(?:º|°|o(?![a-zà-ÿ])))?"
    sufixo = rf"\s?-{re.escape(letra)}(?![a-zà-ÿ])" if letra else r"(?!\s?-[A-Z](?![a-zà-ÿ]))"
    # Só "Art." ou "ART." abrem artigo; "art." minúsculo é remissão dentro do texto
    inicio = re.compile(rf"(?m)^(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*{num}(?!\d){ordinal}{sufixo}\.?")
    proximo = re.compile(r"(?m)^(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*\d+")
    m = inicio.search(texto)
    if not m:
        return None
    resto = texto[m.end():]
    fim = None
    for p in proximo.finditer(resto):
        trecho_num = re.match(r".*?(?:Art|ART)\.\s*([\d.]+)\s?(?:º|°|o(?![a-zà-ÿ]))?(?:\s?-([A-Z])(?![a-zà-ÿ]))?",
                              resto[p.start():p.end() + 12])
        rotulo = (trecho_num.group(1).replace(".", "") + (f"-{trecho_num.group(2)}" if trecho_num.group(2) else "")
                  if trecho_num else "")
        if rotulo.upper() != n.upper():
            fim = p.start()
            break
    bloco = texto[m.start(): m.end() + (fim if fim is not None else min(len(resto), 15000))]
    return bloco.strip()


# ---------------- Partes do texto (ato de aprovação e corpo anexo) ----------------
# A CLT (DL 5.452/1943) e os decretos que aprovam regulamento (RIR, Decreto 9.580/2018) trazem no mesmo
# compilado duas numerações: a do ato de aprovação (Art. 1º "Fica aprovada...", Art. 2º "entra em vigor")
# e a do corpo anexo (Art. 1º ... Art. 922). A Constituição reinicia no ADCT. Conferido em 10/12/2026:
# Código Penal, CPP, LINDB, Código Civil, CPC, CTN e Lei 6.404/1976 têm uma numeração só.

_CABECALHO_ART = re.compile(r"(?m)^(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*(\d[\d.]*)\s*(?:º|°|o(?![a-z]))?\.?")
# linha que encerra o ato e abre o corpo anexo: a nota de publicação do Planalto ou um título curto
# (o Planalto às vezes escreve o título do anexo em caixa mista: "Anexo I", "Regulamento do ...")
_MARCO = re.compile(r"(?im)^(?:Este texto não substitui o publicado[^\n]*"
                    r"|(?:ANEXO|CONSOLIDAÇÃO|REGULAMENTO|REGIMENTO|CÓDIGO|ESTATUTO|ATO DAS DISPOSIÇÕES)\b[^\n]{0,200})$")
_COM_LETRA = re.compile(r"(?:\[\[texto anterior ou revogado: )?\s*(?:Art|ART)\.\s*1\s?(?:º|°|o(?![a-z]))?\s?-[A-Z](?![a-zà-ÿ])")
_NOTA_PUBLICACAO = re.compile(r"(?i)^Este texto não substitui")
_APROVACAO = re.compile(r"(?i)\b(?:ficam?\s+(?:aprovad|promulgad)[oa]s?|aprova\s+(?:o|a|os|as)\b|promulga\b"
                        r"|na\s+forma\s+do\s+texto\s+(?:anexo|apenso))")
_ADCT = re.compile(r"(?i)^ATO DAS DISPOSIÇÕES CONSTITUCIONAIS TRANSITÓRIAS")


def _cabecalhos(texto: str) -> list[tuple[int, int]]:
    """(posição, número) de cada linha que abre artigo; remissão em lista ("Art. 1º, art. 2º e...") não conta."""
    saida = []
    for m in _CABECALHO_ART.finditer(texto):
        if texto[m.end():m.end() + 2].lstrip(" ").startswith(","):
            continue
        saida.append((m.start(), int(m.group(1).replace(".", "") or 0)))
    return saida


def partes(texto: str) -> list[dict]:
    """Divide o texto onde a numeração dos artigos recomeça (Art. 1 de novo, seguido de Art. 2) depois de um
    marco: a nota "Este texto não substitui o publicado..." ou um título (ANEXO, CONSOLIDAÇÃO, REGULAMENTO,
    ATO DAS DISPOSIÇÕES...). Sem recomeço com marco, uma parte só, e nada muda na extração."""
    cabs = _cabecalhos(texto)
    cortes: list[tuple[int, str]] = []
    maior, anterior = 0, 0
    for i, (pos, num) in enumerate(cabs):
        if num == 1 and maior >= 1 and any(n == 2 for _, n in cabs[i + 1:i + 25]) and \
                not _COM_LETRA.match(texto, pos):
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
        n = sum(1 for p, _ in cabs if ini <= p < corte)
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
