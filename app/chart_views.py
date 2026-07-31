"""Widgets Tk que embutem os gráficos na interface.

Vive separado de :mod:`app.charts` de propósito. Aquele módulo é matemática e
matplotlib puros — dá para importar, testar e medir sem nenhuma janela. Este
aqui é a única parte que exige CustomTkinter e o backend Tk do matplotlib, que
juntos custam centenas de milissegundos para carregar.

A separação tem dois efeitos práticos: a suíte de testes roda num servidor sem
ambiente gráfico, e o aplicativo só paga o preço do matplotlib quando a aba de
gráficos é aberta de fato.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Sequence

import customtkinter as ctk
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from .charts import (
    DARK_THEME,
    ChartHover,
    ChartTheme,
    HoverSpec,
    aggregate_by_type,
    aggregate_hourly,
    cumulative_series,
    draw_balance_evolution,
    draw_cumulative,
    draw_daily_totals,
    draw_distribution_by_type,
    draw_heatmap,
    draw_item_history,
    draw_robux_per_hour,
    draw_sales_per_hour,
)
from .models import Sale
from .utils import DEFAULT_TIMEZONE

__all__ = ["ChartsView", "TrendView", "HeatmapView", "ItemHistoryView"]

_LOGGER = logging.getLogger(__name__)


def _wire_hovers(
    figures: dict[str, Figure],
    canvases: dict[str, Any],
    hovers: dict[str, ChartHover],
    specs: dict[str, HoverSpec | None],
    theme: ChartTheme,
) -> None:
    """(Re)liga a camada de mouse depois de cada redesenho.

    Os callbacks antigos apontam para eixos que acabaram de ser destruídos pelo
    ``figure.clear()``; sem desconectá-los, cada atualização deixaria mais um
    ouvinte pendurado no canvas.
    """
    for chave, spec in specs.items():
        anterior = hovers.pop(chave, None)
        if anterior is not None:
            anterior.disconnect()
        figura = figures.get(chave)
        if spec is None or figura is None or not figura.axes:
            continue
        try:
            hovers[chave] = ChartHover(canvases[chave], figura.axes[0], spec, theme)
        except Exception:  # noqa: BLE001 - interatividade é extra
            _LOGGER.debug("Não foi possível ligar o hover em %s", chave)


# ---------------------------------------------------------------------------
# Widget
# ---------------------------------------------------------------------------


class ChartsView(ctk.CTkFrame):
    """Painel 2x2 com os quatro gráficos, embutido na aba "Gráficos"."""

    def __init__(self, master: ctk.CTkBaseClass, theme: ChartTheme = DARK_THEME, **kwargs) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._theme = theme

        for index in range(2):
            self.grid_rowconfigure(index, weight=1)
            self.grid_columnconfigure(index, weight=1)

        self._figures: dict[str, Figure] = {}
        self._canvases: dict[str, FigureCanvasTkAgg] = {}
        self._hovers: dict[str, ChartHover] = {}

        layout = (
            ("robux_hour", 0, 0),
            ("sales_hour", 0, 1),
            ("by_type", 1, 0),
            ("cumulative", 1, 1),
        )
        for key, row, column in layout:
            container = ctk.CTkFrame(self, corner_radius=10, fg_color=theme.page)
            container.grid(row=row, column=column, padx=6, pady=6, sticky="nsew")

            figure = Figure(figsize=(4.6, 2.9), dpi=100, facecolor=theme.page)
            canvas = FigureCanvasTkAgg(figure, master=container)
            canvas.get_tk_widget().pack(fill="both", expand=True, padx=4, pady=4)

            self._figures[key] = figure
            self._canvases[key] = canvas

    def update_charts(
        self,
        sales: Sequence[Sale],
        window_start: datetime,
        window_end: datetime,
        tz_name: str = DEFAULT_TIMEZONE,
        previous: Sequence[tuple[datetime, int, int]] | None = None,
        average: Sequence[float] | None = None,
    ) -> None:
        """Redesenha os quatro gráficos do período.

        Args:
            previous: série horária do dia anterior, para sobrepor.
            average: Robux médios por posição de hora nos últimos dias.
        """
        try:
            hourly = aggregate_hourly(sales, window_start, window_end, tz_name)
            by_type = aggregate_by_type(sales)
            moments, cumulative = cumulative_series(sales, window_start, window_end, tz_name)

            specs = {
                "robux_hour": draw_robux_per_hour(
                    self._figures["robux_hour"], hourly, previous, self._theme
                ),
                "sales_hour": draw_sales_per_hour(
                    self._figures["sales_hour"], hourly, previous, self._theme
                ),
                "by_type": draw_distribution_by_type(
                    self._figures["by_type"], by_type, self._theme
                ),
                "cumulative": draw_cumulative(
                    self._figures["cumulative"], moments, cumulative, previous, average,
                    self._theme,
                ),
            }
            _wire_hovers(self._figures, self._canvases, self._hovers, specs, self._theme)

            for canvas in self._canvases.values():
                canvas.draw_idle()
        except Exception:  # noqa: BLE001 - um gráfico quebrado não derruba a app
            _LOGGER.exception("Falha ao desenhar gráficos")

    def figures(self) -> dict[str, Figure]:
        """Figuras internas — usado pela exportação em PNG."""
        return dict(self._figures)

    def export_png(self, directory: str, prefix: str = "grafico") -> list[str]:
        """Salva os quatro gráficos como PNG e devolve os caminhos gerados."""
        from pathlib import Path

        paths: list[str] = []
        base = Path(directory).expanduser()
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        for key, figure in self._figures.items():
            path = base / f"{prefix}_{key}_{stamp}.png"
            figure.savefig(path, facecolor=self._theme.page, dpi=140, bbox_inches="tight")
            paths.append(str(path))
        return paths


class TrendView(ctk.CTkFrame):
    """Painel da aba "Tendência": histórico diário e evolução do saldo.

    Diferente do :class:`ChartsView`, que olha só a janela atual, aqui a visão é
    de longo prazo — dados que já estão no banco desde a primeira coleta e que
    antes ficavam invisíveis.
    """

    def __init__(self, master: ctk.CTkBaseClass, theme: ChartTheme = DARK_THEME, **kwargs) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._theme = theme

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._figures: dict[str, Figure] = {}
        self._canvases: dict[str, FigureCanvasTkAgg] = {}
        self._hovers: dict[str, ChartHover] = {}

        for key, column in (("daily", 0), ("balance", 1)):
            container = ctk.CTkFrame(self, corner_radius=10, fg_color=theme.page)
            container.grid(row=0, column=column, padx=6, pady=6, sticky="nsew")

            figure = Figure(figsize=(5.4, 3.4), dpi=100, facecolor=theme.page)
            canvas = FigureCanvasTkAgg(figure, master=container)
            canvas.get_tk_widget().pack(fill="both", expand=True, padx=4, pady=4)

            self._figures[key] = figure
            self._canvases[key] = canvas

    def update_charts(
        self,
        daily: Sequence[tuple[Any, int, int]],
        balance_series: Sequence[tuple[int, int, int]],
        tz_name: str = DEFAULT_TIMEZONE,
    ) -> None:
        """Redesenha os dois gráficos de longo prazo."""
        try:
            specs = {
                "daily": draw_daily_totals(self._figures["daily"], daily, self._theme),
                "balance": draw_balance_evolution(
                    self._figures["balance"], balance_series, tz_name, self._theme
                ),
            }
            _wire_hovers(self._figures, self._canvases, self._hovers, specs, self._theme)
            for canvas in self._canvases.values():
                canvas.draw_idle()
        except Exception:  # noqa: BLE001 - gráfico quebrado não derruba a app
            _LOGGER.exception("Falha ao desenhar os gráficos de tendência")

    def figures(self) -> dict[str, Figure]:
        return dict(self._figures)


class HeatmapView(ctk.CTkFrame):
    """Mapa de calor dia da semana × hora, com um único gráfico grande.

    Ocupa a largura toda de propósito: uma grade de 7×24 células espremida em
    meia tela deixaria cada célula com poucos pixels, e o padrão que o gráfico
    existe para revelar sumiria.
    """

    def __init__(self, master: ctk.CTkBaseClass, theme: ChartTheme = DARK_THEME, **kwargs) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._theme = theme
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        container = ctk.CTkFrame(self, corner_radius=14, fg_color=theme.page)
        container.grid(row=0, column=0, sticky="nsew")

        self._figures = {"mapa": Figure(figsize=(11.0, 4.6), dpi=100, facecolor=theme.page)}
        self._canvases = {
            "mapa": FigureCanvasTkAgg(self._figures["mapa"], master=container)
        }
        self._canvases["mapa"].get_tk_widget().pack(
            fill="both", expand=True, padx=6, pady=6
        )
        self._hovers: dict[str, ChartHover] = {}

    def update_chart(
        self, matriz: Sequence[Sequence[float]], *, titulo: str = "", unidade: str = "Robux"
    ) -> None:
        try:
            spec = draw_heatmap(
                self._figures["mapa"],
                matriz,
                self._theme,
                titulo=titulo or "Robux por dia da semana e hora",
                unidade=unidade,
            )
            _wire_hovers(
                self._figures, self._canvases, self._hovers, {"mapa": spec}, self._theme
            )
            self._canvases["mapa"].draw_idle()
        except Exception:  # noqa: BLE001 - gráfico quebrado não derruba a app
            _LOGGER.exception("Falha ao desenhar o mapa de calor")

    def figures(self) -> dict[str, Figure]:
        return {"mapa_de_calor": self._figures["mapa"]}


class ItemHistoryView(ctk.CTkFrame):
    """Gráfico compacto do histórico de um item, usado na ficha."""

    def __init__(self, master: ctk.CTkBaseClass, theme: ChartTheme = DARK_THEME, **kwargs) -> None:
        super().__init__(master, fg_color=theme.page, corner_radius=12, **kwargs)
        self._theme = theme
        self._figure = Figure(figsize=(7.6, 2.5), dpi=100, facecolor=theme.page)
        self._canvas = FigureCanvasTkAgg(self._figure, master=self)
        self._canvas.get_tk_widget().pack(fill="both", expand=True, padx=6, pady=6)
        self._hover: ChartHover | None = None

    def update_chart(
        self, historico: Sequence[tuple[Any, int, int]], *, dias: int = 30
    ) -> None:
        try:
            spec = draw_item_history(self._figure, historico, self._theme, dias=dias)
            if self._hover is not None:
                self._hover.disconnect()
                self._hover = None
            if spec is not None and self._figure.axes:
                self._hover = ChartHover(
                    self._canvas, self._figure.axes[0], spec, self._theme
                )
            self._canvas.draw_idle()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao desenhar o histórico do item")
