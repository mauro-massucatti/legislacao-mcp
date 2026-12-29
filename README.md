# legislacao-mcp

Legislação federal para as skills do escritório: ficha e histórico de
alterações por dispositivo pelos dados abertos do Senado, e texto compilado
pelo Planalto (com o trecho revogado marcado). Resolve o defeito do NotebookLM,
que inventa redação de artigo, e o do normas.leg.br, parado em 2024 no Código Civil.

## Fonte e aviso

O texto dos artigos vem da versão compilada publicada pelo Planalto
(planalto.gov.br). As alterações e o histórico vêm dos dados abertos do Senado
e da Câmara. Este projeto não é oficial nem substitui o texto publicado no
Diário Oficial: confira na fonte antes de usar.

## Instalação

Requer Python 3.12 ou mais novo e o [uv](https://docs.astral.sh/uv/). Na pasta
do projeto clonado:

    uv sync --locked
    uv run legislacao-mcp    # servidor MCP por stdio

No cliente MCP, registre o comando `uv` com os argumentos
`run --directory /caminho/do/legislacao-mcp legislacao-mcp`.

## Testes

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

## Texto do Planalto (`legislacao_artigo`)

**Duas numerações no mesmo texto.** O compilado da CLT traz primeiro o
Decreto-Lei 5.452/1943 que a aprova (art. 1º "Fica aprovada...", art. 2º "entra
em vigor") e só depois a Consolidação, com numeração própria; o mesmo acontece
nos decretos que aprovam regulamento (Decreto 9.580/2018, o RIR) e na
Constituição, que recomeça no ADCT. O texto é dividido onde a numeração volta ao
art. 1º depois de um marco ("Este texto não substitui o publicado no DOU" ou um
título como ANEXO, CONSOLIDAÇÃO, REGULAMENTO, ATO DAS DISPOSIÇÕES). A parte
principal é o anexo quando o ato tem até 15 artigos e diz "fica aprovado"; nos
demais casos, o próprio ato (na Constituição, o texto permanente). Parâmetro
`parte`: `principal` (padrão), `ato` ou `anexo`. Quando o número existe nas duas
partes, a resposta traz `parte`, `mesmo_numero_em_outra_parte` e
`aviso_numeracao`; nas normas com numeração única, a resposta não muda, e pedir
`anexo` dá erro em vez de devolver o artigo do próprio ato. Código
Penal, CPP, LINDB, Código Civil, CPC, CTN e Lei 6.404/1976 têm numeração única
(conferido em 10/12/2026).

**Decreto-lei.** Além da raiz `decreto-lei/`, o Planalto tem uma pasta por
período (`decreto-lei/1937-1946/`, `decreto-lei/1965-1988/`), com nome de
arquivo de 4 ou 3 dígitos (`del2398`, `del093`), e um índice de cada período
(`_quadro.htm`, cerca de 1 MB, guardado 3 dias) que dá o endereço exato; é por
ele que se busca primeiro, e os padrões ficam de reserva. A numeração recomeçou
em 1965: `decreto-lei/del0025.htm` é o DL 25/1937 e
`decreto-lei/1965-1988/del0025.htm`, o DL 25/1966.

**Conferência do cabeçalho.** Toda página (e todo texto guardado) só é aceita se
o título não disser outro número ou outro ano ("DECRETO-LEI Nº 25, DE 30 DE
NOVEMBRO DE 1937" é recusado para o DL 25/1966). Se só houver a norma trocada,
o erro diz isso, em vez de devolver o texto. Título que não se consegue ler
passa, com `aviso_cabecalho` na resposta.

**Rede.** O Planalto deixa pendurado quem se apresenta como `curl/...` ou
`python-httpx/...`; o servidor se identifica (`Mozilla/5.0 (Macintosh)
legislacao-mcp/0.1`) com `Accept` e `Accept-Language`
de navegador. Pedidos em fila, 0,3 s entre um e outro; 8 s para conectar e 20 s
para a página chegar; a busca inteira tem 35 s. Erro de conexão (inclusive
reset) repete uma vez, 1 s depois; 429 e 5xx, uma vez, até 4 s depois; página
que não chega no prazo não se repete. Rede instável vira "O Planalto não
respondeu de forma estável", e não "não achei".

**Artigo com letra e faixas.** `Art. 4 o -A.` (Lei 6.404/1976), `Art. 3º-A` (LC
123) e a letra sem hífen, `Art. 22A.` (Lei 8.212/1991), são achados, e o artigo
anterior não os arrasta junto; o travessão antigo (`Art. 13 - A Carteira...`,
CLT) não vira letra. `Arts. 52 a 58 (Revogados...)`, com ou sem letras, responde
por cada artigo da faixa, e também `Art. 561. e Art. 562.` (CPP) e `Art. 144. a
Art. 147.` (Lei 8.213/1991). Se o artigo existe sozinho e outra linha revoga a
faixa que o inclui, vem `aviso_revogacao_em_conjunto`. Pedido ambíguo (`5º II`,
`1.2`, `5º - CF`) vira instrução, inclusive `337O`: sem o hífen, a letra O se
confunde com o ordinal, e o art. 337-O do Código Penal sairia como o 337. O
ordinal solto do texto copiado da página (`4 o -A`) é aceito.

**Apelidos.** Além de `código civil`, `cpc`, `clt`, `lei das sa` e outros, valem
pelo nome exato `código penal` (`cp`), `código de processo penal` (`cpp`), `lei
de recuperação judicial`, `estatuto da advocacia`, `lei do inquilinato`, `lei de
propriedade industrial`, `lei de liberdade econômica`, `código comercial` (Lei
556/1850) e `constituição federal`. `lrf` e `lei do mercado de capitais` servem a
mais de uma lei, e o conector pede o número.

**Texto riscado.** Tudo o que a página mostra riscado (por `<strike>`, `<s>`,
`<del>`, por estilo ou por classe) sai entre `[[texto anterior ou revogado:
...]]`, linha a linha. Trecho que a página esconde é omitido, com indicação no
lugar. Quando o conector não sabe aplicar a regra de estilo, há trecho escondido
ou a página usa folha de estilo externa que ele não leu, a resposta traz
`aviso_marcacao`. As folhas que as páginas do Planalto usavam em 28/12/2026 foram
lidas uma a uma, nenhuma risca nem esconde texto, e não geram o aviso.

**Artigo de outra lei.** Lei que altera outra transcreve artigos dela. O número
que só aparece na transcrição vira erro, com o trecho em `trecho_de_outra_lei`;
o reconhecimento usa a frase que anuncia a alteração, as aspas e a volta da
numeração, e é heurístico. Sem sinal suficiente, o artigo vem com
`aviso_recorte`.

**Avisos na resposta.** `consultado_em` é o dia em que a página foi baixada do
Planalto (o texto fica guardado até 3 dias). `aviso_copia_guardada`: o texto veio
da cópia guardada, sem nova leitura da fonte nesta chamada; cite a data de
`consultado_em`, não a de hoje. `aviso_norma`: norma revogada por inteiro, MP
convertida, ou MP que perdeu a vigência ou foi rejeitada (MP 927/2020, MP
1.045/2021); `aviso_mencao_no_topo`: o alto da página fala em revogação, mas de um
dispositivo. `aviso_alteracao_nao_incorporada`: o Senado registra, nos dois
últimos anos ou no atual, mudança em um dispositivo do artigo cuja nota o
Planalto ainda não traz naquele dispositivo (vigência futura ou atraso).
A nota de um parágrafo não vale para o inciso dele, e a redação com vigência
futura não encobre a anterior.
`aviso_vigencia`: há nota de vigência ou de produção de efeitos no artigo.
`aviso_vigencia_da_norma`: a cláusula de vigência da própria norma, ou a nota do
alto, traz data ou prazo que pode não ter chegado (MP 1.399/2026, art. 19; LC
214/2025, art. 544); vai em todo artigo da norma, porque o conector não decide
quais a cláusula alcança. Prazo contado da publicação é estimado com folga, e o
aviso pode durar alguns dias além do fim; o dia é o de Brasília. `consultado_em` vazio quer dizer que o texto guardado
mudou durante a leitura: repita. `aviso_anexo`:
depois do último artigo há anexo, não reproduzido. Os avisos são calculados sobre
o artigo inteiro, mesmo quando o texto exibido é cortado. A falta de aviso não
prova que nada mudou.

**Limites.** `Art. (Revogado...)` sem número na página (Lei 11.196/2005, arts.
84 a 87) dá "não localizei"; o título da seção seguinte pode vir no fim do
artigo; o Senado não é consultado para a Constituição, e às vezes responde lista
vazia para lei que tem (a consulta se repete uma vez, e o erro diz que a resposta
pode ter falhado); norma de artigo único se lê na fonte. O cruzamento com o
Senado compara notas, não redações: a nota de um inciso pode encobrir mudança do
caput feita pela mesma lei, e a data de vigência escrita na linha seguinte à nota
não é ligada a ela. Vigência que depende de um acontecimento, e não de data, não
gera aviso. O aviso de vigência da norma também depende de o prazo estar escrito do modo
usual ("após decorridos N dias de sua publicação", em dias corridos, na mesma
linha): prazo só por extenso com ordinal composto, em dias úteis, em etapas
sucessivas, partido em duas linhas ou contado de data expressa do Diário Oficial
pode não gerar aviso, e o mesmo vale para o encerramento de medida provisória
anotado em duas linhas ou com data. Em norma publicada há menos de um ano, leia
a cláusula de vigência na fonte.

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
