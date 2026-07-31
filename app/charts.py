"""Gráficos matplotlib embutidos na interface.

Quatro visões do **período atual** (aba Gráficos):

1. **Robux por hora** — barras verticais, uma por hora do período.
2. **Vendas por hora** — barras verticais com a contagem.
3. **Distribuição por tipo** — barras horizontais ordenadas (mais legível que
   pizza/rosca para comparar valores próximos e para mais de 6 categorias).
4. **Evolução do total** — área acumulada ao longo do período.

E duas visões de **longo prazo** (aba Tendência), lendo o histórico que o banco
acumula desde a primeira coleta:

5. **Robux por dia** — barras com o total de cada dia.
6. **Saldo e pendentes ao longo do tempo** — duas linhas num eixo só.

Decisões de design aplicadas (consistência e acessibilidade):

* Onde há **uma série só**, há **uma cor só** — azul para Robux, verde-água
  para quantidade. Não usamos gradiente por valor: isso duplicaria a informação
  que o tamanho da barra já dá. No gráfico de duas séries, a legenda é
  obrigatória e cada linha ainda recebe rótulo direto: identidade nunca depende
  só da cor.
* Nunca dois eixos Y. "Disponível" e "pendente" medem a mesma coisa (Robux),
  então dividem a mesma escala honestamente.
* Grade e eixos são fios sólidos, discretos, um tom acima do fundo (nada
  tracejado, que lê como "projeção").
* Rótulo direto só onde importa (a hora de pico, o total final), nunca um
  número em cima de cada barra.
* O tema escuro é escolhido para o fundo escuro, não é uma inversão automática
  do claro.

A ``Figure`` é construída pela API orientada a objetos do matplotlib (sem
``pyplot``), o que evita o estado global — obrigatório em aplicações Tk.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Sequence

if TYPE_CHECKING:  # pragma: no cover
    # Só anotação: com `from __future__ import annotations` os tipos viram
    # texto, então o matplotlib (centenas de ms) não precisa ser carregado
    # para importar este módulo. Quem desenha já traz a Figure pronta.
    from matplotlib.figure import Figure

from .models import Sale
from .utils import UTC, DEFAULT_TIMEZONE, format_robux, hour_buckets, to_timezone

__all__ = [
    "ChartTheme",
    "DARK_THEME",
    "aggregate_hourly",
    "aggregate_by_type",
    "cumulative_series",
    "draw_daily_totals",
    "draw_balance_evolution",
    "draw_heatmap",
    "draw_item_history",
    "heatmap_insights",
    "WEEKDAYS",
    "HoverSpec",
    "ChartHover",
    "ChartsView",
    "TrendView",
    "HeatmapView",
    "ItemHistoryView",
]

_LOGGER = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tema
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChartTheme:
    """Cores e medidas usadas por todos os gráficos."""

    surface: str = "#1a1a19"        # fundo do gráfico
    page: str = "#0d0d0d"           # fundo da página
    ink_primary: str = "#ffffff"    # títulos
    ink_secondary: str = "#c3c2b7"  # rótulos diretos
    ink_muted: str = "#898781"      # eixos e ticks
    grid: str = "#2c2c2a"           # fio da grade
    axis: str = "#383835"           # linha de base
    value: str = "#3987e5"          # série 1 — Robux disponível (azul)
    pending: str = "#d95926"         # série 2 — Robux pendentes (laranja)
    count: str = "#199e70"          # série 3 — quantidade (verde-água)
    empty: str = "#52514e"


DARK_THEME: Final[ChartTheme] = ChartTheme()

#: Até quantas barras diárias recebem o valor escrito em cima de cada uma.
_MAX_ROTULOS_DIA: Final[int] = 16


# ---------------------------------------------------------------------------
# Agregações (funções puras — fáceis de testar)
# ---------------------------------------------------------------------------


def aggregate_hourly(
    sales: Sequence[Sale],
    window_start: datetime,
    window_end: datetime,
    tz_name: str = DEFAULT_TIMEZONE,
) -> list[tuple[datetime, int, int]]:
    """Agrega vendas por hora local: ``[(hora, robux, quantidade)]``.

    Todas as horas da janela aparecem, inclusive as sem venda (valor zero) —
    caso contrário o eixo X ficaria com buracos e enganaria a leitura.
    """
    local_start = to_timezone(window_start, tz_name)
    local_end = to_timezone(window_end, tz_name)

    totals: dict[datetime, int] = defaultdict(int)
    counts: dict[datetime, int] = defaultdict(int)
    for sale in sales:
        bucket = sale.created_local(tz_name).replace(minute=0, second=0, microsecond=0)
        totals[bucket] += sale.robux
        counts[bucket] += 1

    return [
        (bucket, totals.get(bucket, 0), counts.get(bucket, 0))
        for bucket in hour_buckets(local_start, local_end)
    ]


def aggregate_by_type(sales: Sequence[Sale], *, top: int = 8) -> list[tuple[str, int, int]]:
    """Agrega por tipo: ``[(tipo, robux, quantidade)]``, do maior para o menor.

    Acima de *top* categorias a cauda é somada em "Outros" — passar de ~8
    classes numa mesma visão só embaralha a leitura.
    """
    totals: dict[str, int] = defaultdict(int)
    counts: dict[str, int] = defaultdict(int)
    for sale in sales:
        totals[sale.item_type] += sale.robux
        counts[sale.item_type] += 1

    ordered = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ordered) <= top:
        return [(name, value, counts[name]) for name, value in ordered]

    head = ordered[: top - 1]
    tail = ordered[top - 1 :]
    result = [(name, value, counts[name]) for name, value in head]
    result.append(("Outros", sum(v for _, v in tail), sum(counts[n] for n, _ in tail)))
    return result


def cumulative_series(
    sales: Sequence[Sale],
    window_start: datetime,
    window_end: datetime,
    tz_name: str = DEFAULT_TIMEZONE,
) -> tuple[list[datetime], list[int]]:
    """Série acumulada de Robux ao longo da janela (eixo X em hora local)."""
    hourly = aggregate_hourly(sales, window_start, window_end, tz_name)
    moments: list[datetime] = []
    running = 0
    values: list[int] = []
    for bucket, robux, _ in hourly:
        running += robux
        moments.append(bucket)
        values.append(running)
    return moments, values


# ---------------------------------------------------------------------------
# Desenho
# ---------------------------------------------------------------------------


def _style_axes(ax, theme: ChartTheme, *, horizontal: bool = False) -> None:
    """Aplica o enxoval visual comum: fundo, spines, grade e ticks."""
    ax.set_facecolor(theme.surface)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(theme.axis)
        ax.spines[side].set_linewidth(0.8)
    ax.grid(
        axis="x" if horizontal else "y",
        color=theme.grid,
        linewidth=0.7,
        linestyle="-",
        alpha=1.0,
    )
    ax.set_axisbelow(True)
    ax.tick_params(colors=theme.ink_muted, labelsize=8, length=0)


def _empty_state(ax, theme: ChartTheme, message: str = "Sem vendas nesta janela") -> None:
    """Estado vazio explícito — melhor que um gráfico em branco sem explicação."""
    ax.text(
        0.5,
        0.5,
        message,
        ha="center",
        va="center",
        transform=ax.transAxes,
        color=theme.empty,
        fontsize=11,
    )
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)


def _hour_labels(buckets: Sequence[datetime]) -> tuple[list[int], list[str]]:
    """Posições e rótulos do eixo X, espaçados para não colidirem."""
    step = max(1, len(buckets) // 8)
    positions = list(range(0, len(buckets), step))
    labels = [buckets[i].strftime("%Hh") for i in positions]
    return positions, labels


def _draw_legend(ax, theme: ChartTheme) -> None:
    """Legenda discreta, sempre presente quando há mais de uma série."""
    legenda = ax.legend(loc="upper left", frameon=False, fontsize=9, ncols=3)
    for texto in legenda.get_texts():
        texto.set_color(theme.ink_secondary)


def _draw_per_hour(
    figure: Figure,
    hourly: Sequence[tuple[datetime, int, int]],
    previous: Sequence[tuple[datetime, int, int]] | None,
    *,
    index: int,
    title: str,
    color: str,
    theme: ChartTheme,
    integer_axis: bool = False,
) -> HoverSpec | None:
    """Motor comum de "X por hora": barras de hoje + curva do dia anterior.

    O eixo X cobre o **dia anterior inteiro**, e não só as horas já decorridas
    hoje. Assim a comparação responde duas perguntas de uma vez: "estou à
    frente ou atrás neste horário?" e "como foi o resto do dia ontem?".
    """
    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title(title, color=theme.ink_primary, fontsize=11, loc="left", pad=10)

    atual = [item[index] for item in hourly]
    anterior = [item[index] for item in (previous or [])]

    if not any(atual) and not any(anterior):
        _empty_state(ax, theme)
        figure.tight_layout()
        return None

    _style_axes(ax, theme)
    largura = max(len(atual), len(anterior))
    # O eixo segue a série mais longa — normalmente a de ontem, que tem o dia
    # inteiro enquanto hoje ainda está em curso.
    base = list(previous) if len(anterior) >= len(atual) else list(hourly)
    rotulos = [item[0] for item in base[:largura]]

    ax.bar(range(len(atual)), atual, width=0.78, color=color, linewidth=0, label="Hoje")

    if anterior:
        ax.plot(
            range(len(anterior)),
            anterior,
            color=theme.pending,
            linewidth=1.8,
            label="Ontem",
            zorder=3,
        )
        _draw_legend(ax, theme)

    if any(atual):
        pico = max(range(len(atual)), key=lambda i: atual[i])
        rotulo = format_robux(atual[pico]) if index == 1 else str(atual[pico])
        ax.annotate(
            rotulo,
            xy=(pico, atual[pico]),
            xytext=(0, 5),
            textcoords="offset points",
            ha="center",
            color=theme.ink_secondary,
            fontsize=9,
        )

    posicoes, textos = _hour_labels(rotulos)
    ax.set_xticks(posicoes)
    ax.set_xticklabels(textos)
    if integer_axis:
        ax.yaxis.get_major_locator().set_params(integer=True)
    ax.margins(x=0.01)
    figure.tight_layout()

    series: list[tuple[str, str, Sequence[float]]] = [("Hoje", color, atual)]
    if anterior:
        series.append(("Ontem", theme.pending, anterior))
    return HoverSpec(
        labels=[momento.strftime("%d/%m às %Hh") for momento in rotulos],
        series=series,
        unit="Robux" if index == 1 else "vendas",
        integer=integer_axis,
    )


def draw_robux_per_hour(
    figure: Figure,
    hourly: Sequence[tuple[datetime, int, int]],
    previous: Sequence[tuple[datetime, int, int]] | None = None,
    theme: ChartTheme = DARK_THEME,
) -> HoverSpec | None:
    """Robux por hora: barras de hoje com a curva de ontem sobreposta."""
    return _draw_per_hour(
        figure,
        hourly,
        previous,
        index=1,
        title="Robux por hora — hoje vs ontem",
        color=theme.value,
        theme=theme,
    )


def draw_sales_per_hour(
    figure: Figure,
    hourly: Sequence[tuple[datetime, int, int]],
    previous: Sequence[tuple[datetime, int, int]] | None = None,
    theme: ChartTheme = DARK_THEME,
) -> HoverSpec | None:
    """Quantidade de vendas por hora, com ontem como referência."""
    return _draw_per_hour(
        figure,
        hourly,
        previous,
        index=2,
        title="Vendas por hora — hoje vs ontem",
        color=theme.count,
        theme=theme,
        integer_axis=True,
    )


def draw_distribution_by_type(
    figure: Figure, by_type: Sequence[tuple[str, int, int]], theme: ChartTheme = DARK_THEME
) -> HoverSpec | None:
    """Barras horizontais por tipo, com valor e participação rotulados."""
    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title("Distribuição por tipo", color=theme.ink_primary, fontsize=11, loc="left", pad=10)

    if not by_type:
        _empty_state(ax, theme)
        figure.tight_layout()
        return None

    labels = [item[0] for item in by_type][::-1]  # maior no topo
    values = [item[1] for item in by_type][::-1]
    grand_total = sum(values) or 1

    _style_axes(ax, theme, horizontal=True)
    ax.barh(range(len(values)), values, height=0.68, color=theme.value, linewidth=0)
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels, color=theme.ink_secondary, fontsize=9)

    span = max(values) or 1
    for index, value in enumerate(values):
        ax.annotate(
            f"{format_robux(value)}  ({value / grand_total * 100:.0f}%)",
            xy=(value, index),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            color=theme.ink_secondary,
            fontsize=8,
        )
    ax.set_xlim(0, span * 1.32)  # espaço para o rótulo não estourar a área

    # Com poucas categorias, sobra altura e a barra viraria um bloco enorme.
    # O preenchimento vertical mantém a espessura da marca constante.
    padding = max(0.0, (3 - len(values)) / 2)
    ax.set_ylim(-0.5 - padding, len(values) - 0.5 + padding)
    figure.tight_layout()

    vendas = [item[2] for item in by_type][::-1]
    return HoverSpec(
        labels=[f"{nome} — {qtd} venda(s)" for nome, qtd in zip(labels, vendas)],
        series=[("Total", theme.value, values)],
        horizontal=True,
    )


def _acumular(valores: Sequence[float]) -> list[float]:
    """Soma corrida de uma série."""
    total = 0.0
    saida: list[float] = []
    for valor in valores:
        total += valor
        saida.append(total)
    return saida


def draw_cumulative(
    figure: Figure,
    moments: Sequence[datetime],
    values: Sequence[int],
    previous: Sequence[tuple[datetime, int, int]] | None = None,
    average: Sequence[float] | None = None,
    theme: ChartTheme = DARK_THEME,
) -> HoverSpec | None:
    """Acumulado de hoje contra o de ontem e o ritmo médio.

    É o gráfico de "estou adiantado ou atrasado?". Quando a área azul está
    acima da linha laranja no mesmo horário, o dia está rendendo mais que
    ontem; a linha verde-água mostra o ritmo típico dos últimos dias, que é uma
    referência mais estável do que um único dia anterior.
    """
    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title(
        "Acumulado do dia — hoje vs ontem", color=theme.ink_primary, fontsize=11,
        loc="left", pad=10,
    )

    acumulado_ontem = _acumular([item[1] for item in (previous or [])])
    acumulado_media = _acumular(average or [])

    if not any(values) and not any(acumulado_ontem):
        _empty_state(ax, theme)
        figure.tight_layout()
        return None

    _style_axes(ax, theme)

    if acumulado_ontem:
        ax.plot(
            range(len(acumulado_ontem)),
            acumulado_ontem,
            color=theme.pending,
            linewidth=1.8,
            label="Ontem",
        )
    if acumulado_media and any(acumulado_media):
        ax.plot(
            range(len(acumulado_media)),
            acumulado_media,
            color=theme.count,
            linewidth=1.4,
            label="Média 7 dias",
        )

    posicoes = range(len(values))
    ax.fill_between(posicoes, values, color=theme.value, alpha=0.18, linewidth=0)
    ax.plot(
        posicoes, values, color=theme.value, linewidth=2.2,
        solid_capstyle="round", label="Hoje", zorder=4,
    )

    if values:
        ultimo = len(values) - 1
        ax.plot([ultimo], [values[ultimo]], marker="o", markersize=6, color=theme.value, zorder=5)
        ax.annotate(
            format_robux(values[ultimo]),
            xy=(ultimo, values[ultimo]),
            xytext=(6, 6),
            textcoords="offset points",
            ha="left",
            color=theme.ink_secondary,
            fontsize=9,
            fontweight="bold",
        )

    # O fecho de ontem é a marca a bater: vale um rótulo próprio.
    if acumulado_ontem:
        fim = len(acumulado_ontem) - 1
        ax.annotate(
            format_robux(acumulado_ontem[fim]),
            xy=(fim, acumulado_ontem[fim]),
            xytext=(-4, 6),
            textcoords="offset points",
            ha="right",
            color=theme.pending,
            fontsize=9,
        )

    if acumulado_ontem or acumulado_media:
        _draw_legend(ax, theme)

    eixo = list(previous or []) or [(m, 0, 0) for m in moments]
    posicoes_ticks, textos = _hour_labels([item[0] for item in eixo])
    ax.set_xticks(posicoes_ticks)
    ax.set_xticklabels(textos)
    ax.margins(x=0.01)
    figure.tight_layout()

    series: list[tuple[str, str, Sequence[float]]] = [("Hoje", theme.value, list(values))]
    if acumulado_ontem:
        series.append(("Ontem", theme.pending, acumulado_ontem))
    if acumulado_media and any(acumulado_media):
        series.append(("Média 7 dias", theme.count, acumulado_media))
    return HoverSpec(
        labels=[f"acumulado até {item[0].strftime('%Hh')}" for item in eixo],
        series=series,
    )


#: Nomes curtos dos dias, com a segunda-feira na posição 0 — a mesma ordem de
#: ``datetime.weekday()``, para não precisar de conversão em lugar nenhum.
WEEKDAYS: Final[tuple[str, ...]] = ("Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom")

#: Rampa sequencial do mapa de calor: da superfície do gráfico até o azul de
#: destaque, passando por dois tons intermediários. É de matiz único de
#: propósito — num mapa de calor a cor codifica **intensidade**, e uma escala
#: com vários matizes faria o olho ler categorias onde só existe "mais" e
#: "menos".
_HEAT_RAMP: Final[tuple[str, ...]] = (
    "#1f2933", "#22405e", "#255a8a", "#2b74b8", "#3987e5", "#71aeef", "#a8cef6",
)


def _heat_color(fracao: float) -> str:
    """Cor da rampa para uma fração de 0 a 1."""
    if fracao <= 0:
        return _HEAT_RAMP[0]
    indice = min(len(_HEAT_RAMP) - 1, int(fracao * (len(_HEAT_RAMP) - 1) + 0.5))
    return _HEAT_RAMP[indice]


def heatmap_insights(
    matriz: Sequence[Sequence[float]], *, largura: int = 4
) -> dict[str, Any]:
    """Extrai do mapa a melhor e a pior faixa contínua de horas.

    Uma célula isolada não serve para decidir nada: ninguém programa um
    lançamento para "sábado às 15h em ponto". O que interessa é a **faixa** —
    e é por isso que a busca é por janelas de ``largura`` horas seguidas, e não
    pelo máximo célula a célula.
    """
    total = sum(sum(linha) for linha in matriz)
    if total <= 0:
        return {}

    melhor = pior = None
    for dia, linha in enumerate(matriz):
        for hora in range(24):
            # A janela dá a volta na meia-noite: madrugada de sábado para
            # domingo é uma faixa contínua de vendas, não duas metades.
            soma = sum(linha[(hora + passo) % 24] for passo in range(largura))
            atual = (soma, dia, hora)
            if melhor is None or soma > melhor[0]:
                melhor = atual
            if pior is None or soma < pior[0]:
                pior = atual

    def descrever(janela: tuple[float, int, int]) -> dict[str, Any]:
        soma, dia, hora = janela
        return {
            "dia": dia,
            "hora": hora,
            "robux": soma,
            "share": soma / total * 100.0,
            "texto": (
                f"{WEEKDAYS[dia]} {hora:02d}h–{(hora + largura) % 24:02d}h"
            ),
        }

    dia_totais = [sum(linha) for linha in matriz]
    melhor_dia = max(range(7), key=lambda d: dia_totais[d])
    return {
        "melhor": descrever(melhor),
        "pior": descrever(pior),
        "melhor_dia": {
            "dia": melhor_dia,
            "nome": WEEKDAYS[melhor_dia],
            "share": dia_totais[melhor_dia] / total * 100.0,
        },
        "total": total,
    }


def draw_heatmap(
    figure: Figure,
    matriz: Sequence[Sequence[float]],
    theme: ChartTheme = DARK_THEME,
    *,
    titulo: str = "Robux por dia da semana e hora",
    unidade: str = "Robux",
) -> HoverSpec | None:
    """Mapa de calor 7×24: quando as vendas realmente acontecem.

    Os outros gráficos mostram *este* dia ou *cada* dia. Nenhum deles responde
    "que horas eu vendo mais", porque isso só aparece quando várias semanas são
    empilhadas — que é exatamente o que este faz.
    """
    # Importado aqui, e não no topo: este módulo é carregado sempre, e o
    # matplotlib custa centenas de milissegundos. Quem chama um `draw_*` já
    # pagou esse custo ao criar a Figure.
    from matplotlib.patches import Rectangle

    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title(titulo, color=theme.ink_primary, fontsize=11, loc="left", pad=10)

    teto = max((max(linha) for linha in matriz), default=0.0)
    if teto <= 0:
        _empty_state(ax, theme, "Ainda não há semanas suficientes no histórico")
        figure.tight_layout()
        return None

    ax.set_facecolor(theme.surface)
    for spine in ax.spines.values():
        spine.set_visible(False)

    for dia in range(7):
        for hora in range(24):
            valor = matriz[dia][hora]
            ax.add_patch(
                Rectangle(
                    (hora, 6 - dia),
                    0.92,
                    0.92,
                    facecolor=_heat_color(valor / teto),
                    edgecolor=theme.page,
                    linewidth=0.6,
                )
            )

    ax.set_xlim(-0.2, 24.2)
    ax.set_ylim(-0.2, 7.2)
    ax.set_xticks([h + 0.46 for h in range(0, 24, 2)])
    ax.set_xticklabels([f"{h:02d}" for h in range(0, 24, 2)])
    ax.set_yticks([6 - d + 0.46 for d in range(7)])
    ax.set_yticklabels(list(WEEKDAYS))
    ax.tick_params(colors=theme.ink_muted, labelsize=8, length=0)
    ax.set_aspect("auto")

    # Legenda da escala, desenhada em coordenadas dos eixos para não brigar
    # com o layout automático da figura.
    for passo, cor in enumerate(_HEAT_RAMP):
        ax.add_patch(
            Rectangle(
                (0.80 + passo * 0.022, 1.02),
                0.020,
                0.03,
                facecolor=cor,
                edgecolor="none",
                transform=ax.transAxes,
                clip_on=False,
            )
        )
    ax.text(0.785, 1.035, "menos", transform=ax.transAxes, ha="right", va="center",
            color=theme.ink_muted, fontsize=7)
    ax.text(0.80 + len(_HEAT_RAMP) * 0.022 + 0.008, 1.035, f"mais ({unidade})",
            transform=ax.transAxes, va="center", color=theme.ink_muted, fontsize=7)

    figure.tight_layout()

    # O hover deste gráfico é por coluna (a hora), mostrando os sete dias.
    return HoverSpec(
        labels=[f"{hora:02d}h" for hora in range(24)],
        series=[
            (WEEKDAYS[dia], _heat_color(max(matriz[dia]) / teto if teto else 0),
             [matriz[dia][hora] for hora in range(24)])
            for dia in range(7)
        ],
        unit=unidade,
    )


def draw_item_history(
    figure: Figure,
    historico: Sequence[tuple[Any, int, int]],
    theme: ChartTheme = DARK_THEME,
    *,
    dias: int = 30,
    titulo: str = "Robux por dia",
) -> HoverSpec | None:
    """Barras diárias de um item, com os dias sem venda preenchidos com zero.

    Preencher os buracos é o ponto: um item que vendeu nos dias 1, 2 e 20
    desenhado só com os dias que existem vira três barras coladas e parece
    saudável. Com os zeros no meio, o buraco de dezessete dias aparece.
    """
    from matplotlib.ticker import FuncFormatter

    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title(titulo, color=theme.ink_primary, fontsize=10, loc="left", pad=8)

    if not historico:
        _empty_state(ax, theme, "Sem vendas registradas")
        figure.tight_layout()
        return None

    ultimo = max(item[0] for item in historico)
    por_dia = {item[0]: (item[1], item[2]) for item in historico}
    eixo = [ultimo - timedelta(days=passo) for passo in range(dias - 1, -1, -1)]
    valores = [por_dia.get(dia, (0, 0))[0] for dia in eixo]
    quantidades = [por_dia.get(dia, (0, 0))[1] for dia in eixo]

    _style_axes(ax, theme)
    ax.bar(range(len(valores)), valores, width=0.75, color=theme.value, linewidth=0)

    passo = max(1, len(eixo) // 8)
    ax.set_xticks(list(range(0, len(eixo), passo)))
    ax.set_xticklabels([eixo[i].strftime("%d/%m") for i in range(0, len(eixo), passo)])
    ax.set_ylim(0, (max(valores) or 1) * 1.18)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: format_robux(v)))

    figure.tight_layout()
    return HoverSpec(
        labels=[dia.strftime("%d/%m") for dia in eixo],
        series=[
            ("Robux", theme.value, [float(v) for v in valores]),
            ("Vendas", theme.count, [float(q) for q in quantidades]),
        ],
    )


def draw_daily_totals(
    figure: Figure,
    daily: Sequence[tuple[Any, int, int]],
    theme: ChartTheme = DARK_THEME,
    *,
    highlight_last: bool = True,
) -> HoverSpec | None:
    """Barras com o total de Robux por dia (histórico).

    O dia mais recente ganha destaque e rótulo direto; os demais ficam num tom
    recuado da mesma cor — é ênfase, não uma segunda série, então o azul
    continua sendo o único matiz do gráfico.
    """
    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    # O aviso do "parcial" evita a leitura errada mais comum destes gráficos:
    # achar que hoje despencou, quando o dia simplesmente ainda não acabou.
    titulo = "Robux por dia" + ("  ·  último dia ainda em curso" if highlight_last else "")
    ax.set_title(titulo, color=theme.ink_primary, fontsize=11, loc="left", pad=10)

    if not daily:
        _empty_state(ax, theme, "Sem histórico ainda")
        figure.tight_layout()
        return None

    valores = [item[1] for item in daily]
    ultimo = len(valores) - 1
    cores = [theme.value] * len(valores)
    if highlight_last:
        cores = ["#1c5cab"] * len(valores)  # azul recuado
        cores[ultimo] = theme.value

    _style_axes(ax, theme)
    ax.bar(range(len(valores)), valores, width=0.72, color=cores, linewidth=0)

    teto = max(valores) or 1

    # Com poucas barras cabe o valor em cima de cada uma; com muitas, isso
    # vira uma parede de números ilegível — aí ficam só os extremos e o atual.
    if len(valores) <= _MAX_ROTULOS_DIA:
        destaques = range(len(valores))
    else:
        destaques = {ultimo, valores.index(teto), valores.index(min(valores))}

    for indice in destaques:
        if valores[indice] <= 0 and indice != ultimo:
            continue
        ax.annotate(
            format_robux(valores[indice]),
            xy=(indice, valores[indice]),
            xytext=(0, 4),
            textcoords="offset points",
            ha="center",
            color=theme.ink_secondary if indice != ultimo else theme.ink_primary,
            fontsize=8 if len(valores) > 10 else 9,
            fontweight="bold" if indice == ultimo else "normal",
        )

    # Linha da média do período: separa dia bom de dia ruim de relance.
    # O rótulo vai na borda direita, onde não disputa espaço com as barras
    # iniciais nem com os valores escritos em cima delas.
    media = sum(valores) / len(valores)
    if media > 0:
        ax.axhline(media, color=theme.ink_muted, linewidth=1.0, zorder=1)
        # Coordenadas mistas: X em fração dos eixos (sempre visível na borda),
        # Y no valor real (grudado na linha). Ancorar o X ao último índice
        # jogava o texto para fora da área de plotagem.
        ax.annotate(
            f"média {format_robux(round(media))}",
            xy=(0.995, media),
            xycoords=ax.get_yaxis_transform(),
            xytext=(0, 4),
            textcoords="offset points",
            ha="right",
            color=theme.ink_muted,
            fontsize=8,
        )

    passo = max(1, len(daily) // 10)
    posicoes = list(range(0, len(daily), passo))
    ax.set_xticks(posicoes)
    ax.set_xticklabels([_format_day(daily[i][0]) for i in posicoes])
    ax.set_ylim(0, teto * 1.18)  # espaço para os rótulos não estourarem
    ax.margins(x=0.01)
    figure.tight_layout()

    vendas = [item[2] for item in daily]
    return HoverSpec(
        labels=[
            f"{_format_day(item[0])} — {qtd} venda(s)" for item, qtd in zip(daily, vendas)
        ],
        series=[("Total", theme.value, valores)],
    )


def _format_day(valor: Any) -> str:
    """Formata a data do eixo como ``dd/mm``."""
    if isinstance(valor, (datetime, date)):
        return valor.strftime("%d/%m")
    return str(valor)[-5:]


def draw_balance_evolution(
    figure: Figure,
    series: Sequence[tuple[int, int, int]],
    tz_name: str = DEFAULT_TIMEZONE,
    theme: ChartTheme = DARK_THEME,
) -> HoverSpec | None:
    """Evolução do saldo disponível e do pendente ao longo do tempo.

    Duas séries num único eixo Y — ambas medem Robux, então compartilham a
    escala sem distorcer nada. A legenda é obrigatória aqui, e cada linha ainda
    recebe rótulo direto no último ponto: a identidade nunca depende só da cor.
    """
    figure.clear()
    figure.patch.set_facecolor(theme.page)
    ax = figure.add_subplot(111)
    ax.set_title(
        "Saldo e pendentes ao longo do tempo",
        color=theme.ink_primary,
        fontsize=11,
        loc="left",
        pad=10,
    )

    if len(series) < 2:
        _empty_state(ax, theme, "Ainda não há leituras suficientes")
        figure.tight_layout()
        return None

    momentos = [to_timezone(datetime.fromtimestamp(ts, UTC), tz_name) for ts, _, _ in series]
    disponivel = [item[1] for item in series]
    pendente = [item[2] for item in series]

    _style_axes(ax, theme)
    posicoes = range(len(series))
    ax.plot(posicoes, disponivel, color=theme.value, linewidth=2.0, label="Disponível")
    ax.plot(posicoes, pendente, color=theme.pending, linewidth=2.0, label="Pendente")

    ultimo = len(series) - 1
    for valores, cor in ((disponivel, theme.value), (pendente, theme.pending)):
        ax.plot([ultimo], [valores[ultimo]], marker="o", markersize=6, color=cor)
        ax.annotate(
            format_robux(valores[ultimo]),
            xy=(ultimo, valores[ultimo]),
            xytext=(-6, 8),
            textcoords="offset points",
            ha="right",
            color=theme.ink_secondary,
            fontsize=9,
        )

    legenda = ax.legend(
        loc="upper left", frameon=False, fontsize=9, labelcolor=theme.ink_secondary
    )
    for texto in legenda.get_texts():
        texto.set_color(theme.ink_secondary)

    passo = max(1, len(series) // 6)
    posicoes_ticks = list(range(0, len(series), passo))
    ax.set_xticks(posicoes_ticks)
    ax.set_xticklabels([momentos[i].strftime("%d/%m %Hh") for i in posicoes_ticks])
    ax.margins(x=0.01)
    figure.tight_layout()

    return HoverSpec(
        labels=[momento.strftime("%d/%m às %H:%M") for momento in momentos],
        series=[
            ("Disponível", theme.value, disponivel),
            ("Pendente", theme.pending, pendente),
        ],
    )


# ---------------------------------------------------------------------------
# Interação com o mouse
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HoverSpec:
    """Dados que a camada de mouse precisa para responder ao cursor.

    Cada função de desenho devolve um destes descrevendo o que ela plotou; o
    painel usa isso para montar a caixa de valores sem ter que reinterpretar a
    figura.
    """

    labels: Sequence[str]
    series: Sequence[tuple[str, str, Sequence[float]]]  # (nome, cor, valores)
    unit: str = "Robux"
    horizontal: bool = False
    integer: bool = False


class ChartHover:
    """Linha-guia e caixa de valores que seguem o mouse sobre um gráfico.

    Ao passar o cursor, mostra o rótulo daquela posição (a hora, o dia, o tipo)
    e **quanto foi feito ali em cada série** — inclusive a de ontem e a da
    média, que é justamente o que torna a comparação legível ponto a ponto.

    Só redesenha quando o índice sob o cursor muda. Sem essa trava, cada pixel
    de movimento dispararia um `draw_idle` e a janela ficaria pesada.
    """

    def __init__(self, canvas: Any, ax: Any, spec: HoverSpec, theme: ChartTheme) -> None:
        self._canvas = canvas
        self._ax = ax
        self._spec = spec
        self._theme = theme
        self._indice: int | None = None

        eixo = ax.axhline if spec.horizontal else ax.axvline
        self._guia = eixo(0, color=theme.ink_muted, linewidth=1.0, visible=False, zorder=8)

        self._caixa = ax.annotate(
            "",
            xy=(0, 0),
            xytext=(12, 12),
            textcoords="offset points",
            visible=False,
            zorder=10,
            fontsize=9,
            color=theme.ink_primary,
            bbox={
                "boxstyle": "round,pad=0.5",
                "facecolor": theme.surface,
                "edgecolor": theme.axis,
                "linewidth": 0.8,
            },
        )

        self._cid_move = canvas.mpl_connect("motion_notify_event", self._on_move)
        self._cid_leave = canvas.mpl_connect("figure_leave_event", self._on_leave)

    # -- Eventos ----------------------------------------------------------

    def _on_move(self, event: Any) -> None:
        if event.inaxes is not self._ax:
            self._esconder()
            return

        posicao = event.ydata if self._spec.horizontal else event.xdata
        if posicao is None:
            self._esconder()
            return

        indice = int(round(posicao))
        if not 0 <= indice < len(self._spec.labels):
            self._esconder()
            return
        if indice == self._indice:
            return  # nada mudou: não vale um redesenho

        self._indice = indice
        self._mostrar(indice)

    def _on_leave(self, _event: Any) -> None:
        self._esconder()

    # -- Desenho ----------------------------------------------------------

    def _formatar(self, valor: float) -> str:
        return str(int(round(valor))) if self._spec.integer else format_robux(round(valor))

    def _mostrar(self, indice: int) -> None:
        linhas = [self._spec.labels[indice]]
        topo = 0.0
        for nome, _cor, valores in self._spec.series:
            if indice >= len(valores):
                continue
            valor = valores[indice]
            topo = max(topo, valor)
            rotulo = f"{nome}: " if len(self._spec.series) > 1 else ""
            linhas.append(f"{rotulo}{self._formatar(valor)} {self._spec.unit}".strip())

        if self._spec.horizontal:
            self._guia.set_ydata([indice, indice])
            self._caixa.xy = (topo, indice)
        else:
            self._guia.set_xdata([indice, indice])
            self._caixa.xy = (indice, topo)

        self._guia.set_visible(True)
        self._caixa.set_text("\n".join(linhas))
        self._caixa.set_visible(True)

        # Perto da borda direita a caixa sairia da área; então ela vira do
        # outro lado do cursor.
        metade = len(self._spec.labels) / 2
        self._caixa.set_ha("left")
        self._caixa.xyann = (12, 12) if indice <= metade else (-12, 12)
        self._caixa.set_ha("left" if indice <= metade else "right")

        self._canvas.draw_idle()

    def _esconder(self) -> None:
        if self._indice is None:
            return
        self._indice = None
        self._guia.set_visible(False)
        self._caixa.set_visible(False)
        self._canvas.draw_idle()

    def disconnect(self) -> None:
        """Solta os callbacks (chamado antes de redesenhar a figura)."""
        for cid in (self._cid_move, self._cid_leave):
            try:
                self._canvas.mpl_disconnect(cid)
            except Exception:  # noqa: BLE001 # pragma: no cover
                pass



# ---------------------------------------------------------------------------
# Compatibilidade
# ---------------------------------------------------------------------------


def __getattr__(name: str) -> Any:
    """Expõe os widgets sem carregá-los no import deste módulo (PEP 562).

    ``from app.charts import ChartsView`` continua funcionando, mas quem só
    precisa das funções de desenho não arrasta o CustomTkinter junto.
    """
    if name in ("ChartsView", "TrendView", "HeatmapView", "ItemHistoryView"):
        from . import chart_views

        return getattr(chart_views, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
