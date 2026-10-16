# legislacao-mcp

Legislação federal para as skills do escritório: ficha e histórico de
alterações por dispositivo pelos dados abertos do Senado, e texto compilado
pelo Planalto (com o trecho revogado marcado). Resolve o defeito do NotebookLM,
que inventa redação de artigo, e o do normas.leg.br, parado em 2024 no Código Civil.

    uv run pytest            # sem rede
    uv run pytest -m live    # contra as fontes reais

## Ferramentas

| Ferramenta | Para quê | Fonte |
|---|---|---|
| `legislacao_artigo` | redação vigente de um artigo, com o texto anterior entre `[[ ]]` | Planalto e Senado |
| `legislacao_norma` | ficha da norma: nome, ementa, data, publicação, link | Senado |
| `legislacao_alteracoes` | normas posteriores que alteraram a norma ou um artigo | Senado |
| `legislacao_historico` | histórico legislativo, para interpretação histórica | Câmara e Senado |
| `legislacao_tarefa` | recolhe o resultado de uma consulta que passou de 45 s | |

## Histórico legislativo (`legislacao_historico`)

Entrada: a lei (`Lei 13.874/2019`, `LC 182/2021`, apelido como `lei da
liberdade econômica` ou `cpc`) ou a proposição (`MPV 881/2019`, `PL 6229/2005`,
`PLS 166/2010`, `PLP 146/2019`).

Saída, cada documento com o link oficial de inteiro teor:

- `proposicao_de_origem`: na Câmara e no Senado, com autoria, ementa, situação e ficha;
- `texto_original` e `exposicao_de_motivos` (em MPV e projeto do Executivo, a
  EM ou EMI vem dentro do PDF da mensagem presidencial);
- `pareceres` (pareceres, relatórios, votos em separado), `substitutivos_e_textos`
  (substitutivo, PLV, autógrafos), `redacao_final`, `notas_tecnicas_e_quadros`
  (quadros comparativos e notas técnicas das consultorias);
- `copia_do_processo`: em processo antigo, o dossiê digitalizado pelo Senado;
- `vetos`, com a mensagem de veto;
- `tramitacao`: os marcos (apresentação, pareceres, votações, remessas, sanção);
  com `tramitacao_completa=true`, a lista inteira da Câmara e os informes do Senado;
- `emendas`: contadas por Casa e por tipo; com `emendas=true`, listadas com
  autor, resumo e link, de 50 em 50 (`limite_emendas`, `deslocamento_emendas`),
  e `buscar_emendas` filtra por resumo, autor ou dispositivo.

Como as Casas se ligam: o Senado guarda a norma gerada por cada processo
(`/processo?tipoNorma=&numeroNorma=&anoNorma=`) e os números do mesmo projeto
na Câmara (`outrosNumeros`); a Câmara registra a norma no despacho
"Transformado na Lei ...". Em medida provisória, as emendas da comissão mista
são do Congresso e contam uma vez, pelo Senado; a Câmara repete a numeração.

Limites conhecidos: a Câmara nem sempre liga os pareceres à proposição (no
PL 8.046/2010, o CPC, só há emendas, requerimentos e a redação final); nesse
caso eles aparecem nos marcos da tramitação. Processo anterior à década de 1990
quase não tem documento catalogado. Decreto e decreto-lei não passam pelo
Congresso e são recusados.

Caso de referência (16/10/2026): MPV 881/2019 (Câmara 2199763, Senado
7746723), que gerou a Lei 13.874/2019. Câmara: 107 tramitações e 311
relacionadas; Senado: 362 documentos e 303 emendas. Resposta em 4 s sem cache.

Prazo: o Claude Desktop e o Cowork cortam a chamada em 60 s. A consulta tem
orçamento de 45 s; se passar, devolve `concluido=false` e um `tarefa_id`, segue
rodando no servidor, e `legislacao_tarefa` entrega o resultado. As respostas das
APIs ficam guardadas por 6 horas em `~/Library/Caches/legislacao-mcp`.
