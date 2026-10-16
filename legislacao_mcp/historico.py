"""
Histórico legislativo de uma norma ou proposição, para interpretação histórica.

- Câmara (dadosabertos.camara.leg.br/api/v2): a proposição, as tramitações e as
  proposições relacionadas (pareceres, substitutivos, redação final, mensagem,
  emendas), cada uma com o link oficial de inteiro teor (urlInteiroTeor). A
  lista de relacionadas não traz o link: ele vem do detalhe de cada uma.
- Senado (legis.senado.leg.br/dadosabertos/processo): o processo, que liga a
  norma à proposição de origem (tipoNorma, numeroNorma, anoNorma), os outros
  números do mesmo projeto na Câmara (outrosNumeros), os documentos e as
  emendas, todos com link. Em medida provisória, as emendas da comissão mista
  são do Congresso e vêm do Senado com autor e resumo; a Câmara repete a
  numeração (EMC 1 a 301 na MPV 881/2019).

Verificado em 16/10/2026 com a MPV 881/2019 (Câmara 2199763, Senado 7746723),
que gerou a Lei 13.874/2019: 107 tramitações e 311 relacionadas na Câmara;
362 documentos e 303 emendas no Senado.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import unicodedata
from collections import Counter
from typing import Any

import httpx

from . import fontes as F

CAMARA = "https://dadosabertos.camara.leg.br/api/v2"
FICHA_CAMARA = "https://www.camara.leg.br/proposicoesWeb/fichadetramitacao?idProposicao={}"
FICHA_SENADO = "https://www25.senado.leg.br/web/atividade/materias/-/materia/{}"
VALIDADE_S = 6 * 3600
CONCORRENCIA = 8

TIPO_NORMA_SENADO = {"lei": "LEI", "lc": "LCP"}
# siglas que só existem no Senado; as demais são procuradas nas duas Casas
SO_SENADO = {"PLS", "PLC", "SCD", "PLV"}
SIGLAS = {"MP": "MPV", "MPV": "MPV", "PL": "PL", "PLP": "PLP", "PLS": "PLS", "PLC": "PLC", "PEC": "PEC",
          "PDL": "PDL", "PDC": "PDC", "PLN": "PLN", "SCD": "SCD", "PLV": "PLV"}
_PROP = re.compile(r"^\s*(" + "|".join(sorted(SIGLAS, key=len, reverse=True)) +
                   r")\s*(?:n[º°o]?\.?\s*)?([\d.]+)\s*/\s*(\d{2,4})\s*$", re.I)
_NORMA_NA_CAMARA = re.compile(
    r"Transformad[oa] n[ao] (Lei Complementar|Lei Ordin[áa]ria|Lei)\s*(?:n[º°o]?\.?\s*)?([\d.]+)\s*/\s*(\d{4})", re.I)
_MARCO = re.compile(r"parecer|transformad|remessa|san[çc][ãa]o|veto|reda[çc][ãa]o final|aprova[çc][ãa]o|"
                    r"apresenta[çc][ãa]o de proposi|recebimento", re.I)


def ler_proposicao(s: str | None) -> tuple[str, str, str] | None:
    m = _PROP.match(s or "")
    if not m:
        return None
    a = m.group(3)
    if len(a) == 2:
        a = ("19" if int(a) > 30 else "20") + a
    return SIGLAS[m.group(1).upper()], m.group(2).replace(".", ""), a


def _sem_acento(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", (s or "").lower()) if not unicodedata.combining(c))


def _https(u: str | None) -> str | None:
    return u.replace("http://", "https://", 1) if u and u.startswith("http://") else u


def _curto(s: str | None, n: int = 300) -> str | None:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _numero(n: Any) -> str:
    return str(n or "").lstrip("0") or "0"


class Consulta:
    """Um cliente HTTP, um limite de concorrência e um cache em disco de 6 h por endereço."""

    def __init__(self) -> None:
        self.sem = asyncio.Semaphore(CONCORRENCIA)
        self.avisos: list[str] = []
        self.chamadas = 0

    async def __aenter__(self) -> Consulta:
        self.c = F._cliente(timeout=25)
        return self

    async def __aexit__(self, *exc) -> None:
        await self.c.aclose()

    async def json(self, url: str, params: dict | None = None, fonte: str = "Câmara") -> Any:
        chave = url + "?" + json.dumps(params or {}, sort_keys=True)
        cache = F._caminho_cache(chave, ".hist.json")
        if cache.exists() and time.time() - cache.stat().st_mtime < VALIDADE_S:
            return json.loads(cache.read_text(encoding="utf-8"))
        async with self.sem:
            for tentativa in range(3):
                self.chamadas += 1
                try:
                    r = await self.c.get(url, params=params, headers={"Accept": "application/json"})
                except httpx.HTTPError as e:
                    if tentativa == 2:
                        raise F.ErroLegislacao(f"{fonte} não respondeu: {type(e).__name__}.") from None
                    await asyncio.sleep(1 + tentativa)
                    continue
                if r.status_code == 429 or r.status_code >= 500:
                    if tentativa == 2:
                        raise F.ErroLegislacao(f"{fonte} recusou a consulta (HTTP {r.status_code}).")
                    await asyncio.sleep(1.5 * (tentativa + 1))
                    continue
                if r.status_code == 404:
                    return None
                if r.status_code >= 400:
                    raise F.ErroLegislacao(f"{fonte} recusou a consulta (HTTP {r.status_code}).")
                try:
                    dados = r.json()
                except ValueError:
                    raise F.ErroLegislacao(f"Resposta inesperada de {fonte}.") from None
                cache.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
                return dados

    async def camara(self, caminho: str, params: dict | None = None) -> Any:
        j = await self.json(f"{CAMARA}/{caminho}", params, "A Câmara")
        return (j or {}).get("dados")

    async def senado(self, caminho: str, params: dict | None = None) -> Any:
        return await self.json(f"{F.SENADO}/{caminho}", params, "O Senado")


async def _talvez(coro, q: Consulta, rotulo: str):
    """Uma fonte fora do ar não derruba a outra: vira aviso."""
    try:
        return await coro
    except F.ErroLegislacao as e:
        q.avisos.append(f"{rotulo}: {e}")
        return None


# ---------------- Câmara ----------------

def _eh_emenda_camara(sigla: str) -> bool:
    return sigla.startswith("EM") or sigla in {"ESB", "ERD", "SBE", "SBR", "SSP", "ESP"}


def _categoria_camara(descricao_tipo: str) -> str:
    d = _sem_acento(descricao_tipo)
    if "redacao final" in d:
        return "redacao_final"
    if "substitutivo" in d and "emenda" not in d:
        return "substitutivos_e_textos"
    if "conversao" in d or "autografo" in d:
        return "substitutivos_e_textos"
    if d.startswith("parecer") or "voto" in d or d.startswith("relatorio"):
        return "pareceres"
    if "mensagem" in d or "exposicao de motivos" in d:
        return "exposicao_de_motivos"
    return "outros_documentos"


async def _camara_autoria(q: Consulta, pid: int) -> str | None:
    autores = await q.camara(f"proposicoes/{pid}/autores") or []
    nomes = [a.get("nome") for a in autores if a.get("proponente") == 1] or [a.get("nome") for a in autores]
    return ", ".join(n for n in nomes if n)[:300] or None


async def _camara_item(q: Consulta, rel: dict, com_autoria: bool) -> dict:
    d = await q.camara(f"proposicoes/{rel['id']}") or {}
    st = d.get("statusProposicao") or {}
    item = {
        "casa": "Câmara",
        "identificacao": f"{rel.get('siglaTipo')} {rel.get('numero')}/{rel.get('ano')}".replace("/0", ""),
        "tipo": d.get("descricaoTipo") or rel.get("siglaTipo"),
        "data": (d.get("dataApresentacao") or rel.get("dataApresentacao") or "")[:10],
        "descricao": _curto(d.get("ementa") or rel.get("ementa")),
        "nota": _curto(st.get("despacho"), 250),
        "inteiro_teor": d.get("urlInteiroTeor") or st.get("url"),
        "ficha": FICHA_CAMARA.format(rel["id"]),
    }
    if com_autoria:
        item["autoria"] = await _camara_autoria(q, rel["id"])
    return item


async def camara_buscar(q: Consulta, sigla: str, numero: str, ano: str) -> dict | None:
    dados = await q.camara("proposicoes", {"siglaTipo": sigla, "numero": numero, "ano": ano})
    return (dados or [None])[0]


async def camara_pacote(q: Consulta, pid: int) -> dict:
    det, tram, rel, autoria = await asyncio.gather(
        q.camara(f"proposicoes/{pid}"), q.camara(f"proposicoes/{pid}/tramitacoes"),
        q.camara(f"proposicoes/{pid}/relacionadas"), _camara_autoria(q, pid))
    rel = rel or []
    docs = [r for r in rel if not _eh_emenda_camara(r.get("siglaTipo") or "") and r.get("siglaTipo") != "REQ"]
    itens = await asyncio.gather(*(_camara_item(q, r, com_autoria=True) for r in docs))
    norma = None
    for t in tram or []:
        m = _NORMA_NA_CAMARA.search(t.get("despacho") or "")
        if m:
            norma = ("lc" if "complementar" in m.group(1).lower() else "lei", m.group(2).replace(".", ""), m.group(3))
    return {"id": pid, "detalhe": det or {}, "autoria": autoria, "tramitacoes": tram or [], "relacionadas": rel,
            "documentos": list(itens), "norma_gerada": norma}


# ---------------- Senado ----------------

_CATEGORIA_SENADO = {
    "PARECER": "pareceres", "PARECER_LATO_SENSU": "pareceres", "PARECER_ORGAO_CONSELHO": "pareceres",
    "RELATORIO": "pareceres", "VOTO_SEPARADO": "pareceres", "DECLARACAO_VOTO": "pareceres",
    "DECISAO_COMISSAO": "pareceres", "AVULSO_PARECER": "pareceres",
    "PARECER_REDACAO": "redacao_final", "AVULSO_REDACAO": "redacao_final",
    "PROJETO_LEI_CONVERSAO": "substitutivos_e_textos", "AUTOGRAFO": "substitutivos_e_textos",
    "AVULSO_PLV": "substitutivos_e_textos", "PROJETO_LEI": "substitutivos_e_textos",
    "PROJETO_LEI_COMPLEMENTAR": "substitutivos_e_textos",
    "EXPOSICAO_MOTIVO": "exposicao_de_motivos",
    "MEDIDA_PROVISORIA": "texto_original", "AVULSO_INICIAL": "texto_original",
    "QUADRO_COMPARATIVO": "notas_tecnicas_e_quadros", "NOTA_TECNICA": "notas_tecnicas_e_quadros",
    "NOTA_INFORMATIVA": "notas_tecnicas_e_quadros", "ESTUDO": "notas_tecnicas_e_quadros",
    "SUMARIO_EXECUTIVO": "notas_tecnicas_e_quadros",
    # processos antigos: o dossiê digitalizado traz pareceres e emendas que não foram catalogados um a um
    "COPIA_PROCESSO": "copia_do_processo", "COPIA_PARTE_PROC": "copia_do_processo", "DIGIT_PROC": "copia_do_processo",
}


def _senado_item(d: dict, processo: str) -> dict:
    return {
        "casa": "Senado/Congresso", "processo": processo,
        "identificacao": d.get("identificacao"), "tipo": d.get("descricaoTipo"),
        "data": d.get("dataDocumento") or d.get("dataRecebimento"),
        "autoria": d.get("autoria"), "descricao": _curto(d.get("descricao")),
        "inteiro_teor": _https(d.get("urlDocumento")),
    }


async def senado_listar(q: Consulta, **params) -> list[dict]:
    return F._lista(await q.senado("processo", params))


async def senado_pacote(q: Consulta, item: dict) -> dict:
    pid = item["id"]
    det, docs, emendas = await asyncio.gather(
        q.senado(f"processo/{pid}"), q.senado("processo/documento", {"idProcesso": pid}),
        q.senado("processo/emenda", {"idProcesso": pid}))
    return {"id": pid, "identificacao": item.get("identificacao"), "detalhe": det or {},
            "documentos": F._lista(docs), "emendas": F._lista(emendas)}


def _numero_na_camara(sen: dict) -> tuple[str, str, str] | None:
    det = sen["detalhe"]
    if det.get("sigla") == "MPV":
        return "MPV", _numero(det.get("numero")), str(det.get("ano"))
    for o in det.get("outrosNumeros") or []:
        if o.get("casaIdentificadora") == "CD" and o.get("sigla") not in {"MSC", "MSG", "OF"}:
            return o["sigla"], _numero(o.get("numero")), str(o.get("ano"))
    return None


# ---------------- montagem ----------------

def _marcos_camara(tram: list[dict], completa: bool) -> list[dict]:
    saida = []
    for t in tram:
        evento = t.get("descricaoTramitacao") or ""
        if completa or (not re.search(r"requerimento", evento, re.I)
                        and (t.get("url") or _MARCO.search(evento))):
            saida.append({"data": (t.get("dataHora") or "")[:10], "orgao": t.get("siglaOrgao"),
                          "evento": t.get("descricaoTramitacao"), "despacho": _curto(t.get("despacho"), 300 if not completa else 600),
                          "inteiro_teor": t.get("url")})
    return saida


def _filtrar(emendas: list[dict], buscar: str | None) -> list[dict]:
    if not buscar:
        return emendas
    alvo = _sem_acento(buscar)
    return [e for e in emendas if alvo in _sem_acento(" ".join(str(v) for v in e.values() if v))]


async def historico(*, norma: tuple[str, str, str] | None = None, proposicao: tuple[str, str, str] | None = None,
                    emendas: bool = False, buscar_emendas: str | None = None, limite_emendas: int = 100,
                    deslocamento_emendas: int = 0, tramitacao_completa: bool = False) -> dict:
    if norma and norma[0] not in TIPO_NORMA_SENADO:
        raise F.ErroLegislacao(
            "Histórico legislativo só existe para lei ordinária e lei complementar: decreto e decreto-lei não "
            "passam pelo Congresso. Para emenda constitucional, informe a PEC de origem (ex.: 'PEC 45/2019').")
    async with Consulta() as q:
        cam_busca, sen_lista = None, []
        if proposicao:
            sigla, num, ano = proposicao
            cam_busca, sen_lista = await asyncio.gather(
                _talvez(camara_buscar(q, sigla, num, ano), q, "Câmara") if sigla not in SO_SENADO else _nada(),
                _talvez(senado_listar(q, sigla=sigla, numero=num, ano=ano), q, "Senado"))
            sen_lista = sen_lista or []
        else:
            t, n, a = norma
            sen_lista = await _talvez(senado_listar(q, tipoNorma=TIPO_NORMA_SENADO[t], numeroNorma=n, anoNorma=a),
                                      q, "Senado") or []

        sen_proc = [p for p in sen_lista if not (p.get("identificacao") or "").startswith("VET")]
        vetos = [p for p in sen_lista if (p.get("identificacao") or "").startswith("VET")]
        sen = [s for s in await asyncio.gather(*(_talvez(senado_pacote(q, p), q, "Senado") for p in sen_proc)) if s]

        if cam_busca is None:
            for s in sen:
                alvo = _numero_na_camara(s)
                if alvo:
                    cam_busca = await _talvez(camara_buscar(q, *alvo), q, "Câmara")
                    if cam_busca:
                        break
        cam = await _talvez(camara_pacote(q, cam_busca["id"]), q, "Câmara") if cam_busca else None

        # proposição achada só na Câmara: a norma gerada leva ao processo do Senado
        if cam and not sen and cam["norma_gerada"]:
            t, n, a = cam["norma_gerada"]
            lista = await _talvez(senado_listar(q, tipoNorma=TIPO_NORMA_SENADO[t], numeroNorma=n, anoNorma=a),
                                  q, "Senado") or []
            vetos = [p for p in lista if (p.get("identificacao") or "").startswith("VET")]
            sen = [s for s in await asyncio.gather(*(_talvez(senado_pacote(q, p), q, "Senado")
                                                    for p in lista if p not in vetos)) if s]
        if not cam and not sen:
            alvo = "{} {}/{}".format(*(proposicao or norma))
            raise F.ErroLegislacao(f"Nem a Câmara nem o Senado têm processo legislativo para {alvo}. "
                                   + (" ".join(q.avisos) or "Confira sigla, número e ano."))

        for s in sen:
            for r in s["detalhe"].get("processosRelacionados") or []:
                if r.get("tipoRelacao") == "VETO" and all(v["id"] != r.get("idOutroProcesso") for v in vetos):
                    vetos.append({"id": r["idOutroProcesso"], "identificacao": f"VET {r.get('numero')}/{r.get('ano')}"})
        veto_docs = await asyncio.gather(*(_talvez(q.senado("processo/documento", {"idProcesso": v["id"]}), q, "Senado")
                                           for v in vetos))
        r = _montar(cam, sen, vetos, veto_docs, tramitacao_completa)
        r["emendas"] = await _emendas(q, cam, sen, emendas, buscar_emendas, limite_emendas, deslocamento_emendas)
        r["avisos"] = q.avisos
        r["consultas_a_rede"] = q.chamadas
        return r


async def _nada():
    return None


def _montar(cam: dict | None, sen: list[dict], vetos: list[dict], veto_docs: list, completa: bool) -> dict:
    grupos: dict[str, list[dict]] = {k: [] for k in (
        "texto_original", "exposicao_de_motivos", "pareceres", "substitutivos_e_textos", "redacao_final",
        "notas_tecnicas_e_quadros", "copia_do_processo")}
    outros: Counter = Counter()
    origem: dict[str, Any] = {}
    norma = None

    if cam:
        d = cam["detalhe"]
        origem["camara"] = {
            "identificacao": f"{d.get('siglaTipo')} {d.get('numero')}/{d.get('ano')}", "tipo": d.get("descricaoTipo"),
            "ementa": _curto(d.get("ementa"), 1500), "autoria": cam["autoria"],
            "apresentacao": (d.get("dataApresentacao") or "")[:10],
            "situacao": (d.get("statusProposicao") or {}).get("descricaoSituacao"),
            "inteiro_teor": d.get("urlInteiroTeor"), "ficha": FICHA_CAMARA.format(cam["id"]),
            "id_camara": cam["id"]}
        grupos["texto_original"].append({"casa": "Câmara", "identificacao": origem["camara"]["identificacao"],
                                         "tipo": "Texto original", "data": origem["camara"]["apresentacao"],
                                         "inteiro_teor": d.get("urlInteiroTeor")})
        for it in cam["documentos"]:
            cat = _categoria_camara(it["tipo"] or "")
            if cat == "outros_documentos":
                outros[f"Câmara: {it['tipo']}"] += 1
            else:
                grupos[cat].append(it)
        outros.update("Câmara: Requerimento" for r in cam["relacionadas"] if r.get("siglaTipo") == "REQ")
        if cam["norma_gerada"]:
            norma = "{} {}/{}".format({"lei": "Lei", "lc": "Lei Complementar"}[cam["norma_gerada"][0]],
                                      *cam["norma_gerada"][1:])

    for s in sen:
        det = s["detalhe"]
        ng = det.get("normaGerada") or {}
        norma = ng.get("descricao") or norma
        origem.setdefault("senado", [])
        origem["senado"].append({
            "identificacao": det.get("identificacao") or s["identificacao"], "apelido": det.get("apelido"),
            "ementa": _curto((det.get("conteudo") or {}).get("ementa"), 1500),
            "autoria": ", ".join(a.get("autor") for a in det.get("autoriaIniciativa") or [] if a.get("autor")) or None,
            "processo_inicial": det.get("identificacaoProcessoInicial"),
            "casa_iniciadora": det.get("siglaCasaIniciadora"),
            "situacao": det.get("situacaoAtual"),
            "deliberacao": (det.get("deliberacao") or {}).get("tipoDeliberacao"),
            "inteiro_teor": _https((det.get("documento") or {}).get("url")),
            "ficha": FICHA_SENADO.format(det["codigoMateria"]) if det.get("codigoMateria") else None,
            "id_senado": s["id"]})
        for doc in s["documentos"]:
            sig = doc.get("siglaTipo") or ""
            if sig.startswith("EMENDA") or sig == "AVULSO_EMENDAS":
                continue
            cat = _CATEGORIA_SENADO.get(sig)
            if cat:
                grupos[cat].append(_senado_item(doc, s["identificacao"]))
            else:
                outros[f"Senado: {doc.get('descricaoTipo') or sig}"] += 1

    for g in grupos.values():
        g.sort(key=lambda x: x.get("data") or "")

    autoria = " ".join(filter(None, [(origem.get("camara") or {}).get("autoria")] +
                              [o.get("autoria") for o in origem.get("senado", [])]))
    observacoes = []
    if not grupos["exposicao_de_motivos"] and re.search(r"execut|presid[êe]ncia da rep", autoria, re.I):
        observacoes.append("Proposição do Poder Executivo: a exposição de motivos acompanha a mensagem presidencial "
                           "e costuma estar no inteiro teor do texto original (Câmara) ou no avulso inicial (Senado).")
    elif grupos["exposicao_de_motivos"]:
        observacoes.append("Em medida provisória e em projeto do Executivo, a exposição de motivos (EM ou EMI) vem "
                           "dentro do PDF da mensagem presidencial listada aqui.")

    if cam and not any(x["casa"] == "Câmara" for x in grupos["pareceres"]):
        observacoes.append("Os dados abertos da Câmara não ligam pareceres a esta proposição: procure-os nos marcos "
                           "da tramitação (campo inteiro_teor) ou na ficha da Câmara.")
    if grupos["copia_do_processo"]:
        observacoes.append("copia_do_processo: dossiê digitalizado pelo Senado; em processo antigo é onde estão "
                           "pareceres e emendas que não foram catalogados um a um.")

    tram = {}
    if cam:
        tram["camara_total"] = len(cam["tramitacoes"])
        tram["camara"] = _marcos_camara(cam["tramitacoes"], completa)
    for s in sen:
        det = s["detalhe"]
        informes = [i for a in det.get("autuacoes") or [] for i in a.get("informesLegislativos") or []]
        tram.setdefault("senado", []).append({
            "processo": s["identificacao"],
            "deliberacoes": [f"{x.get('dataEvento')}: {x.get('descricaoEvento')}, {x.get('descricaoResultado')}"
                             for x in det.get("deliberacoesMpv") or []] or None,
            "informes_total": len(informes),
            "informes": [{"data": (i.get("data") or "")[:10], "orgao": (i.get("colegiado") or {}).get("sigla"),
                          "descricao": _curto(i.get("descricao"), 500)} for i in informes] if completa else None})
    if not completa:
        tram["observacao"] = ("Câmara: só os marcos (apresentação, pareceres, votações, remessas, sanção). "
                              "Para a tramitação inteira e os informes do Senado, use tramitacao_completa=true.")

    return {
        "norma_gerada": norma,
        "proposicao_de_origem": origem,
        **grupos,
        "vetos": [{"identificacao": v.get("identificacao"),
                   "documentos": [_senado_item(d, v.get("identificacao")) for d in F._lista(docs)
                                  if d.get("siglaTipo") in {"MENSAGEM", "QUADRO_VETO", "DOCUMENTO_NORMA_ACESSORIA"}]}
                  for v, docs in zip(vetos, veto_docs)] or None,
        "outros_documentos": dict(outros.most_common()),
        "tramitacao": tram,
        "observacoes": observacoes,
        "fontes": "Câmara dos Deputados (dadosabertos.camara.leg.br) e Senado Federal (legis.senado.leg.br/dadosabertos)",
    }


def _emenda_senado(e: dict) -> dict:
    return {"casa": "Senado/Congresso", "identificacao": e.get("identificacao"), "tipo": e.get("tipo"),
            "data": e.get("dataApresentacao"), "autoria": e.get("autoria"), "colegiado": e.get("siglaColegiado"),
            "descricao": _curto(e.get("descricaoDocumentoEmenda"), 300),
            "inteiro_teor": _https(e.get("urlDocumentoEmenda")), "_texto": e.get("descricaoDocumentoEmenda")}


async def _emendas(q: Consulta, cam: dict | None, sen: list[dict], listar: bool, buscar: str | None,
                   limite: int, deslocamento: int) -> dict:
    lista = [_emenda_senado(e) for s in sen for e in s["emendas"]]
    eh_mpv = bool(cam and cam["detalhe"].get("siglaTipo") == "MPV")
    cam_em = [r for r in (cam["relacionadas"] if cam else []) if _eh_emenda_camara(r.get("siglaTipo") or "")]
    if eh_mpv and lista:
        # as emendas da comissão mista já vieram do Senado, com autor e resumo
        cam_em = [r for r in cam_em if r.get("siglaTipo") != "EMC"]
    lista += [{"casa": "Câmara", "identificacao": f"{r.get('siglaTipo')} {r.get('numero')}/{r.get('ano')}",
               "data": (r.get("dataApresentacao") or "")[:10], "descricao": _curto(r.get("ementa")),
               "_texto": r.get("ementa"), "_id": r["id"]} for r in cam_em]
    resumo = {
        "total": len(lista),
        "por_casa": dict(Counter(e["casa"] for e in lista)),
        "por_tipo": dict(Counter((e.get("tipo") or e["identificacao"].split()[0]) for e in lista).most_common()),
    }
    if cam:
        resumo["relacionadas_na_camara"] = len(cam["relacionadas"])
    if eh_mpv and lista:
        resumo["observacao"] = ("Medida provisória: as emendas da comissão mista contam uma vez, pelo Senado; a "
                                "Câmara as repete como EMC com a mesma numeração.")
    if not listar:
        resumo["como_listar"] = "Chame de novo com emendas=true; buscar_emendas filtra por texto, autor ou artigo."
        return resumo
    filtradas = _filtrar(lista, buscar)
    pagina = filtradas[deslocamento: deslocamento + limite]
    faltam = [e for e in pagina if e.get("_id")]
    detalhes = await asyncio.gather(*(_talvez(_camara_item(q, {"id": e["_id"], "siglaTipo": e["identificacao"]},
                                                           com_autoria=False), q, "Câmara") for e in faltam))
    for e, d in zip(faltam, detalhes):
        if d:
            e.update(tipo=d["tipo"], inteiro_teor=d["inteiro_teor"], ficha=d["ficha"], nota=d["nota"])
    for e in pagina:
        e.pop("_id", None)
        e.pop("_texto", None)
    resumo.update(filtro=buscar, encontradas=len(filtradas), deslocamento=deslocamento, lista=pagina,
                  proxima_pagina=(deslocamento + limite) if deslocamento + limite < len(filtradas) else None)
    return resumo
