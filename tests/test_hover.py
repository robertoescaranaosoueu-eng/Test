"""Testes da camada interativa dos gráficos (tooltip no mouse).

Não abrem janela: usam o backend Agg e eventos de mouse sintéticos, que é
suficiente para verificar a lógica de "qual índice está sob o cursor e o que
mostrar ali".
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import matplotlib

matplotlib.use("Agg")

from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from app.charts import (  # noqa: E402
    DARK_THEME,
    ChartHover,
    HoverSpec,
    draw_cumulative,
    draw_daily_totals,
    draw_robux_per_hour,
)

BASE = datetime(2026, 7, 25, 0, 0, tzinfo=timezone.utc)


def serie_horaria(valores: list[int]) -> list[tuple[datetime, int, int]]:
    return [(BASE + timedelta(hours=i), v, max(1, v // 50)) for i, v in enumerate(valores)]


class EventoFalso:
    """Imita o evento de movimento do matplotlib."""

    def __init__(self, ax, x=None, y=None) -> None:
        self.inaxes, self.xdata, self.ydata = ax, x, y


def montar(spec: HoverSpec) -> tuple[ChartHover, object]:
    figura = Figure(figsize=(4, 3))
    canvas = FigureCanvasAgg(figura)
    ax = figura.add_subplot(111)
    ax.plot(range(len(spec.labels)), [0] * len(spec.labels))
    return ChartHover(canvas, ax, spec, DARK_THEME), ax


class TestTooltip:
    def _spec(self) -> HoverSpec:
        return HoverSpec(
            labels=["00h", "01h", "02h"],
            series=[("Hoje", "#3987e5", [100, 250, 400]), ("Ontem", "#d95926", [80, 300, 350])],
        )

    def test_mostra_todas_as_series_do_ponto(self) -> None:
        hover, ax = montar(self._spec())
        hover._on_move(EventoFalso(ax, x=1))

        texto = hover._caixa.get_text()
        assert "01h" in texto
        assert "Hoje: 250 Robux" in texto
        assert "Ontem: 300 Robux" in texto
        assert hover._caixa.get_visible()

    def test_arredonda_para_o_indice_mais_proximo(self) -> None:
        hover, ax = montar(self._spec())
        hover._on_move(EventoFalso(ax, x=1.4))
        assert "01h" in hover._caixa.get_text()

        hover._on_move(EventoFalso(ax, x=1.6))
        assert "02h" in hover._caixa.get_text()

    def test_fora_do_intervalo_esconde(self) -> None:
        hover, ax = montar(self._spec())
        hover._on_move(EventoFalso(ax, x=1))
        hover._on_move(EventoFalso(ax, x=99))
        assert not hover._caixa.get_visible()

    def test_sair_do_grafico_esconde(self) -> None:
        hover, ax = montar(self._spec())
        hover._on_move(EventoFalso(ax, x=0))
        hover._on_leave(None)
        assert not hover._caixa.get_visible()

    def test_fora_dos_eixos_esconde(self) -> None:
        hover, ax = montar(self._spec())
        hover._on_move(EventoFalso(ax, x=0))
        hover._on_move(EventoFalso(None, x=0))
        assert not hover._caixa.get_visible()

    def test_serie_mais_curta_nao_quebra(self) -> None:
        """Hoje ainda não chegou nas horas finais — só ontem aparece lá."""
        spec = HoverSpec(
            labels=["00h", "01h", "02h"],
            series=[("Hoje", "#3987e5", [100]), ("Ontem", "#d95926", [80, 300, 350])],
        )
        hover, ax = montar(spec)
        hover._on_move(EventoFalso(ax, x=2))

        texto = hover._caixa.get_text()
        assert "Ontem: 350" in texto
        assert "Hoje" not in texto

    def test_serie_unica_omite_o_nome(self) -> None:
        spec = HoverSpec(labels=["A", "B"], series=[("Total", "#3987e5", [10, 20])])
        hover, ax = montar(spec)
        hover._on_move(EventoFalso(ax, x=0))
        assert hover._caixa.get_text() == "A\n10 Robux"

    def test_unidade_e_inteiro(self) -> None:
        spec = HoverSpec(
            labels=["A"], series=[("x", "#fff", [7])], unit="vendas", integer=True
        )
        hover, ax = montar(spec)
        hover._on_move(EventoFalso(ax, x=0))
        assert "7 vendas" in hover._caixa.get_text()

    def test_eixo_horizontal_usa_y(self) -> None:
        spec = HoverSpec(
            labels=["UGC", "Game Pass"],
            series=[("Total", "#3987e5", [500, 900])],
            horizontal=True,
        )
        hover, ax = montar(spec)
        hover._on_move(EventoFalso(ax, y=1))
        assert "Game Pass" in hover._caixa.get_text()

    def test_desconectar_nao_levanta(self) -> None:
        hover, _ = montar(self._spec())
        hover.disconnect()
        hover.disconnect()


class TestSpecsDosGraficos:
    """Cada função de desenho precisa descrever o que plotou."""

    def test_robux_por_hora(self) -> None:
        figura = Figure()
        spec = draw_robux_per_hour(figura, serie_horaria([10, 20, 30]), serie_horaria([5, 40, 15]))
        assert spec is not None
        assert [nome for nome, _, _ in spec.series] == ["Hoje", "Ontem"]
        assert len(spec.labels) == 3

    def test_sem_dados_nao_devolve_spec(self) -> None:
        assert draw_robux_per_hour(Figure(), serie_horaria([0, 0]), None) is None

    def test_acumulado_lista_as_tres_series(self) -> None:
        figura = Figure()
        momentos = [BASE + timedelta(hours=i) for i in range(3)]
        spec = draw_cumulative(
            figura, momentos, [10, 30, 60], serie_horaria([5, 5, 5]), [4.0, 4.0, 4.0]
        )
        assert spec is not None
        assert [nome for nome, _, _ in spec.series] == ["Hoje", "Ontem", "Média 7 dias"]

    def test_por_dia_inclui_a_contagem_no_rotulo(self) -> None:
        from datetime import date

        figura = Figure()
        dados = [(date(2026, 7, 24), 500, 3), (date(2026, 7, 25), 800, 5)]
        spec = draw_daily_totals(figura, dados)
        assert spec is not None
        assert "24/07" in spec.labels[0]
        assert "3 venda(s)" in spec.labels[0]
