"""Resumo automático do período fechado, enviado pelos canais de alerta.

Por que existe
--------------
Os alertas avisam sobre **eventos** — uma venda grande, a meta batida, um
cookie vencido. Nenhum deles conta como o dia foi. Para isso ainda era preciso
abrir o aplicativo e ler a tela.

Este módulo fecha isso: quando o período encerra, ele monta um texto com o
total, a comparação com o período anterior, os itens que mais renderam e a
melhor hora, e manda pelo mesmo webhook do Discord (e/ou pela notificação do
sistema). Você recebe sem abrir nada.

Sobre o período
---------------
O resumo é sempre do período **já fechado**, nunca do que está em curso. Um
resumo do dia pela metade seria enganoso — a comparação com ontem estaria
comparando meio dia com um dia inteiro.

No modo diário isso é o dia que acabou de virar no horário de reinício (21:00
por padrão, que é a virada do dia do Roblox). No modo rolante, onde não existe
"fim de período", o resumo cobre as últimas 24 h a partir do horário
configurado em ``report_time``.

Envio único
-----------
A chave do resumo inclui a data do período, e o registro passa pelo mesmo
``claim_notification`` dos alertas. Recoletar cinco vezes depois da virada não
gera cinco resumos, e reabrir o aplicativo no dia seguinte também não reenvia o
de ontem.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Final, Sequence

from .notifications import Alert, Notifier
from .utils import (
    UTC,
    daily_window,
    day_label,
    format_robux,
    now_utc,
    parse_clock,
    to_timezone,
)

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = ["ReportPeriod", "ReportEngine", "build_report_text"]

_LOGGER = logging.getLogger(__name__)

#: Nomes dos dias, com a segunda-feira na posição 0 (igual a ``weekday()``).
WEEKDAY_NAMES: Final[tuple[str, ...]] = (
    "segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo",
)


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    """O intervalo que um resumo cobre, e contra o que ele se compara."""

    kind: str          # "daily" ou "weekly"
    start: datetime
    end: datetime
    previous_start: datetime
    previous_end: datetime
    label: date

    @property
    def key(self) -> str:
        """Chave de envio único: um resumo por tipo e por data de período."""
        return f"{self.kind}:{self.label.isoformat()}"


def _closed_period(settings: "AppSettings", reference: datetime) -> tuple[datetime, datetime]:
    """Último período **encerrado**, seja qual for o modo de janela.

    No modo diário isso é a janela anterior. No rolante não existe fechamento,
    então o corte é o horário configurado: das ``report_time`` de ontem às
    ``report_time`` de hoje.
    """
    if settings.is_daily:
        return settings.previous_window(reference=reference)

    hora, minuto = parse_clock(settings.report_time)
    return daily_window(f"{hora:02d}:{minuto:02d}", settings.timezone, reference=reference)


def due_period(settings: "AppSettings", reference: datetime | None = None) -> ReportPeriod | None:
    """O resumo que deveria estar pronto agora, ou ``None``.

    Não checa se já foi enviado: quem decide isso é o banco, no momento de
    reivindicar a chave. Assim o cálculo aqui fica sem estado e o mesmo
    resultado pode ser pedido quantas vezes for.
    """
    frequencia = settings.report_frequency
    if frequencia not in ("daily", "weekly"):
        return None

    agora = reference or now_utc()
    inicio, fim = _closed_period(settings, agora)
    rotulo = day_label(inicio, settings.timezone)

    if frequencia == "daily":
        return ReportPeriod(
            kind="daily",
            start=inicio,
            end=fim,
            previous_start=inicio - (fim - inicio),
            previous_end=inicio,
            label=rotulo,
        )

    # Semanal: só no dia escolhido, cobrindo os sete períodos já fechados.
    if rotulo.weekday() != settings.report_weekday:
        return None
    duracao = fim - inicio
    return ReportPeriod(
        kind="weekly",
        start=fim - duracao * 7,
        end=fim,
        previous_start=fim - duracao * 14,
        previous_end=fim - duracao * 7,
        label=rotulo,
    )


def _variacao(atual: int, anterior: int) -> str:
    """Texto da variação percentual, ou uma explicação de por que não há."""
    if anterior <= 0:
        return "sem base de comparação" if atual else "—"
    percentual = (atual - anterior) / anterior * 100
    seta = "▲" if percentual >= 0 else "▼"
    return f"{seta} {abs(percentual):.0f}%  (antes: {format_robux(anterior)})"


def _melhor_hora(
    horas: Sequence[tuple[int, int, int]], tz_name: str
) -> tuple[str, int] | None:
    """Hora local que mais rendeu no período, se houve alguma venda.

    O epoch é lido como UTC e só então convertido para o fuso configurado —
    ``fromtimestamp`` sem fuso usaria o do sistema operacional, e o horário
    sairia errado em qualquer máquina configurada fora de Brasília.
    """
    if not horas:
        return None
    hora_ts, robux, _ = max(horas, key=lambda item: item[1])
    if robux <= 0:
        return None
    local = to_timezone(datetime.fromtimestamp(hora_ts, UTC), tz_name)
    return local.strftime("%H:%M"), robux


def build_report_text(
    settings: "AppSettings", database: "Database", periodo: ReportPeriod
) -> tuple[str, str, str]:
    """Monta ``(título, mensagem, nível)`` do resumo.

    Separado do envio de propósito: assim dá para gerar o texto num teste (ou
    no botão "Enviar resumo agora") sem tocar em rede nenhuma.
    """
    incluir = settings.include_pending
    total, vendas = database.period_total(periodo.start, periodo.end, include_pending=incluir)
    anterior, _ = database.period_total(
        periodo.previous_start, periodo.previous_end, include_pending=incluir
    )

    tz_name = settings.timezone
    dia = to_timezone(periodo.start, tz_name)
    if periodo.kind == "daily":
        titulo = f"Resumo de {periodo.label.strftime('%d/%m')} ({WEEKDAY_NAMES[periodo.label.weekday()]})"
        comparado = "vs. o dia anterior"
    else:
        titulo = (
            f"Resumo da semana até {periodo.label.strftime('%d/%m')}"
        )
        comparado = "vs. a semana anterior"

    dinheiro = settings.money_text(total)
    linhas = [
        f"**{format_robux(total)} Robux**" + (f"  ·  {dinheiro}" if dinheiro else ""),
        f"{vendas} venda(s)"
        + (f"  ·  média de {format_robux(round(total / vendas))}" if vendas else ""),
        f"{comparado}: {_variacao(total, anterior)}",
    ]

    melhor = _melhor_hora(
        database.hourly_totals(periodo.start, periodo.end, include_pending=incluir), tz_name
    )
    if melhor is not None:
        linhas.append(f"Melhor hora: {melhor[0]} — {format_robux(melhor[1])} Robux")

    if periodo.kind == "weekly":
        # Os sete períodos são recortados com o mesmo limite de dia da
        # aplicação (21:00 por padrão) em vez de usar `daily_totals`, que
        # agrupa por data de calendário — misturar os dois critérios faria o
        # "melhor dia" da semana não bater com o total da semana logo acima.
        duracao = (periodo.end - periodo.start) / 7
        melhor_dia: tuple[date, int] | None = None
        for passo in range(7):
            fatia_inicio = periodo.start + duracao * passo
            fatia_fim = fatia_inicio + duracao
            robux, _ = database.period_total(
                fatia_inicio, fatia_fim, include_pending=incluir
            )
            rotulo_dia = day_label(fatia_inicio, tz_name)
            if melhor_dia is None or robux > melhor_dia[1]:
                melhor_dia = (rotulo_dia, robux)
        if melhor_dia is not None and melhor_dia[1] > 0:
            linhas.append(
                f"Melhor dia: {melhor_dia[0].strftime('%d/%m')} "
                f"({WEEKDAY_NAMES[melhor_dia[0].weekday()]}) — "
                f"{format_robux(melhor_dia[1])} Robux"
            )

    # Quebra por grupo — só quando há mais de um. Com um grupo só, a linha
    # repetiria o total que já está no topo do resumo.
    try:
        quebra = database.breakdown_by_source(
            periodo.start,
            periodo.end,
            include_pending=incluir,
            previous=(periodo.previous_start, periodo.previous_end),
        )
    except Exception:  # noqa: BLE001 - o resumo vale mesmo sem a quebra
        quebra = []
    if len(quebra) > 1:
        linhas.append("")
        linhas.append("**Por grupo**")
        for grupo in quebra:
            variacao = grupo["variacao"]
            seta = (
                ""
                if variacao is None
                else f"  ·  {'▲' if variacao >= 0 else '▼'} {abs(variacao):.0f}%"
            )
            linhas.append(
                f"{grupo['source_name'][:28]} — {format_robux(grupo['robux'])} "
                f"({grupo['share']:.0f}%){seta}"
            )

    itens = database.top_items(
        periodo.start, periodo.end, limit=settings.report_top_items, include_pending=incluir
    )
    if itens:
        linhas.append("")
        linhas.append("**Itens que mais renderam**")
        for posicao, item in enumerate(itens, start=1):
            linhas.append(
                f"{posicao}. {item['item_name'][:40]} — "
                f"{format_robux(item['robux'])} ({item['vendas']} vendas)"
            )

    try:
        saldos = database.latest_balances()
    except Exception:  # noqa: BLE001 - o resumo vale mesmo sem os saldos
        saldos = []
    if saldos:
        disponivel = sum(s.robux for s in saldos if s.ok)
        pendente = sum(s.pending_robux for s in saldos if s.pending_ok)
        linhas.append("")
        linhas.append(
            f"Saldo: {format_robux(disponivel)}  ·  "
            f"Pendente: {format_robux(pendente)}"
        )

    linhas.append("")
    linhas.append(
        f"Período: {dia.strftime('%d/%m %H:%M')} → "
        f"{to_timezone(periodo.end, tz_name).strftime('%d/%m %H:%M')} ({tz_name})"
    )

    nivel = "good" if total >= anterior else "warning"
    return titulo, "\n".join(linhas), nivel


class ReportEngine:
    """Decide quando o resumo sai e o envia uma única vez por período."""

    def __init__(
        self,
        settings: "AppSettings",
        database: "Database",
        notifier: Notifier | None = None,
    ) -> None:
        self._settings = settings
        self._database = database
        self._notifier = notifier or Notifier(settings)

    def process(self, reference: datetime | None = None) -> Alert | None:
        """Envia o resumo pendente, se houver um. Devolve o que foi enviado."""
        periodo = due_period(self._settings, reference)
        if periodo is None:
            return None
        return self.send(periodo, forcar=False)

    def send(self, periodo: ReportPeriod, *, forcar: bool = True) -> Alert | None:
        """Monta e envia o resumo de um período.

        Com ``forcar=False`` respeita a trava de envio único; com ``True``
        (o padrão do botão "Enviar resumo agora") manda de novo, porque aí o
        pedido veio de alguém que sabe o que está fazendo.
        """
        try:
            titulo, mensagem, nivel = build_report_text(
                self._settings, self._database, periodo
            )
        except Exception:  # noqa: BLE001 - um resumo não pode derrubar a coleta
            _LOGGER.exception("Falha ao montar o resumo do período")
            return None

        alerta = Alert(
            kind="report",
            key=periodo.key,
            title=titulo,
            message=mensagem,
            level=nivel,
            created_utc=periodo.end,
        )
        if not forcar and not self._database.claim_notification(
            alerta.kind, alerta.key, alerta.title, alerta.message
        ):
            return None

        self._notifier.send(alerta)
        _LOGGER.info("Resumo %s enviado.", periodo.key)
        return alerta

    def preview(self, reference: datetime | None = None) -> tuple[str, str]:
        """Texto do último período fechado, para o botão de teste na tela."""
        agora = reference or now_utc()
        inicio, fim = _closed_period(self._settings, agora)
        periodo = ReportPeriod(
            kind=self._settings.report_frequency if self._settings.report_frequency != "off" else "daily",
            start=inicio,
            end=fim,
            previous_start=inicio - (fim - inicio),
            previous_end=inicio,
            label=day_label(inicio, self._settings.timezone),
        )
        if periodo.kind == "weekly":
            duracao = fim - inicio
            periodo = ReportPeriod(
                kind="weekly",
                start=fim - duracao * 7,
                end=fim,
                previous_start=fim - duracao * 14,
                previous_end=fim - duracao * 7,
                label=periodo.label,
            )
        titulo, mensagem, _ = build_report_text(self._settings, self._database, periodo)
        return titulo, mensagem
