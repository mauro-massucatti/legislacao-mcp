"""
Tarefas em segundo plano.

O Claude Desktop e o Cowork cortam qualquer chamada de ferramenta em 60 s, e o
prazo é total: nenhum sinal de progresso o estende. O histórico de uma norma com
centenas de emendas pode passar disso. Então a consulta roda como tarefa: dentro
do orçamento (45 s) a resposta sai na hora; fora dele, a ferramenta devolve um
tarefa_id, o trabalho continua no processo e legislacao_tarefa recolhe o
resultado. É o desenho do stj (stj_tarefa) e do jusia (resume_answer).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

ORCAMENTO_S = 45.0
VALIDADE_S = 30 * 60
MAXIMO = 4


@dataclass
class Tarefa:
    id: str
    ferramenta: str
    resumo: str
    task: asyncio.Task
    criada_em: float
    concluida_em: float | None = None

    @property
    def estado(self) -> str:
        if not self.task.done():
            return "em_andamento"
        if self.task.cancelled() or self.task.exception() is not None:
            return "falhou"
        return "concluida"


@dataclass
class Gestor:
    orcamento_s: float = ORCAMENTO_S
    _tarefas: dict[str, Tarefa] = field(default_factory=dict)

    def _limpar(self) -> None:
        agora = time.time()
        for tid in [t.id for t in self._tarefas.values()
                    if t.concluida_em and agora - t.concluida_em > VALIDADE_S]:
            del self._tarefas[tid]

    async def executar(self, trabalho: Callable[[], Awaitable[Any]], ferramenta: str,
                       resumo: str) -> tuple[Any, str | None]:
        """Dentro do orçamento: (resultado, None); fora: (None, tarefa_id)."""
        self._limpar()
        if sum(1 for t in self._tarefas.values() if not t.task.done()) >= MAXIMO:
            raise RuntimeError(f"Já há {MAXIMO} consultas longas em andamento; recolha-as com legislacao_tarefa.")
        task = asyncio.create_task(trabalho())
        done, _ = await asyncio.wait({task}, timeout=self.orcamento_s)
        if task in done:
            return task.result(), None
        tid = uuid.uuid4().hex[:12]
        tarefa = Tarefa(tid, ferramenta, resumo, task, time.time())
        task.add_done_callback(lambda _t: setattr(tarefa, "concluida_em", time.time()))
        self._tarefas[tid] = tarefa
        return None, tid

    async def aguardar(self, tarefa_id: str, espera_s: float) -> Tarefa | None:
        self._limpar()
        t = self._tarefas.get((tarefa_id or "").strip())
        if t is not None and not t.task.done() and espera_s > 0:
            await asyncio.wait({t.task}, timeout=espera_s)
        return t
