"""Interface gráfica em CustomTkinter.

Modelo de concorrência
----------------------
Tkinter não é thread-safe: só a thread principal pode tocar em widgets. Por
isso a coleta roda numa thread separada que **não** mexe na interface — ela
apenas publica mensagens numa :class:`queue.Queue`. A thread da UI drena essa
fila a cada 120 ms dentro de ``after()`` e é a única que atualiza widgets.

    thread de coleta  ──(fila de mensagens)──>  thread da UI (after loop)

Isso mantém a janela responsiva durante a coleta, faz a barra de progresso
andar de verdade e elimina qualquer condição de corrida com o Tk.

Abas
----
Vendas · Gráficos · Por Tipo · Histórico · Configurações
"""

from __future__ import annotations

import csv
import json
import logging
import queue
import threading
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import tkinter
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable, Final, Sequence

import customtkinter as ctk

from . import APP_NAME, __version__, crypto
from .branding import aplicar_icone_janela
from .charts import DARK_THEME, WEEKDAYS, heatmap_insights
from .chart_views import ChartsView, HeatmapView, ItemHistoryView, TrendView
from .notifications import AlertEngine
from .report import ReportEngine
from .database import Database
from .exceptions import RobuxMonitorError
from .models import (
    BalanceSnapshot,
    CollectionResult,
    PeriodComparison,
    Sale,
    SaleStats,
    TrendSummary,
)
from .scraper import SalesCollector
from .settings import CookieProvider, SettingsManager
from .tray import create_tray
from .utils import (
    format_datetime,
    format_money,
    format_robux,
    format_time,
    humanize_delta,
    now_utc,
    safe_int,
    to_timezone,
)

__all__ = ["RobuxMonitorApp", "SalesExporter", "run"]

_LOGGER = logging.getLogger(__name__)

# Paleta da interface, alinhada ao tema dos gráficos.
#
# Os tons são os mesmos do módulo de gráficos de propósito: assim a figura do
# matplotlib se funde ao cartão que a contém, em vez de aparecer como um
# retângulo de cor ligeiramente diferente colado no meio da tela.
BG_PAGE: Final[str] = "#0d0d0d"
#: Barra lateral — um degrau abaixo dos cartões, para o menu recuar e o
#: conteúdo vir à frente.
BG_SIDEBAR: Final[str] = "#141413"
BG_SURFACE: Final[str] = "#1a1a19"
BG_ELEVATED: Final[str] = "#242423"
#: Realce de passagem do mouse em itens clicáveis.
BG_HOVER: Final[str] = "#2e2e2c"
#: Linha divisória. É a mesma cor da grade dos gráficos.
BORDER: Final[str] = "#2c2c2a"
INK_PRIMARY: Final[str] = "#ffffff"
INK_SECONDARY: Final[str] = "#c3c2b7"
INK_MUTED: Final[str] = "#898781"
ACCENT: Final[str] = "#3987e5"
#: Fundo do item de menu ativo — o azul de destaque rebaixado até virar
#: superfície, para marcar a seção sem gritar.
ACCENT_SOFT: Final[str] = "#1c2c3f"
#: Cor dos Robux pendentes. É o slot 2 da paleta categórica — a mesma usada
#: para essa série nos gráficos, para o pendente ter uma identidade só no app.
ACCENT_PENDING: Final[str] = "#d95926"
ACCENT_GOOD: Final[str] = "#0ca30c"
ACCENT_WARN: Final[str] = "#fab219"
ACCENT_BAD: Final[str] = "#d03b3b"

#: Quantas vendas a lista curta do Início mostra.
_RECENT_SALES: Final[int] = 6

#: Largura da barra lateral. Dimensionada para o texto mais longo do rodapé
#: ("Próxima coleta em 04:12") caber sem ser cortado — a barra tem largura
#: travada, então o que não couber some em vez de empurrar o conteúdo.
_SIDEBAR_WIDTH: Final[int] = 228

#: Primeira opção do seletor de grupo: soma tudo, o comportamento de sempre.
_TODOS_OS_GRUPOS: Final[str] = "Todos os grupos"

#: Intervalo entre coletas enquanto ainda falta varrer um grupo grande. Bem
#: menor que os 5 minutos normais — não há motivo para esperar sabendo que há
#: dado faltando — e bem maior que a janela de rate limit do Roblox, para a
#: pressa não recriar o problema que ela está tentando resolver.
_INTERVALO_ALCANCANDO_MS: Final[int] = 90_000

#: Períodos da aba "Comparar". ``0`` significa "a janela atual do aplicativo",
#: que respeita o horário de reinício configurado — os outros são janelas
#: móveis simples, contadas para trás a partir de agora.
_BREAKDOWN_PERIODS: Final[tuple[str, ...]] = ("Período atual", "7 dias", "30 dias", "90 dias")
_BREAKDOWN_DAYS: Final[dict[str, int]] = {
    "Período atual": 0, "7 dias": 7, "30 dias": 30, "90 dias": 90,
}

#: Períodos do gráfico de barras por dia, na aba Comparativo.
_HISTORY_PERIODS: Final[tuple[str, ...]] = ("7 dias", "14 dias", "30 dias", "90 dias")
_HISTORY_DAYS: Final[dict[str, int]] = {"7 dias": 7, "14 dias": 14, "30 dias": 30, "90 dias": 90}

#: Rótulos do resumo automático <-> valor gravado na configuração.
_REPORT_LABELS: Final[tuple[str, ...]] = (
    "Desligado", "Todo dia, quando o período fecha", "Toda semana",
)
_LABEL_TO_REPORT: Final[dict[str, str]] = {
    _REPORT_LABELS[0]: "off",
    _REPORT_LABELS[1]: "daily",
    _REPORT_LABELS[2]: "weekly",
}
_REPORT_TO_LABEL: Final[dict[str, str]] = {v: k for k, v in _LABEL_TO_REPORT.items()}

#: Dias da semana, na ordem de ``date.weekday()`` (0 = segunda).
_WEEKDAY_LABELS: Final[tuple[str, ...]] = (
    "Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira",
    "Sexta-feira", "Sábado", "Domingo",
)

#: Quantos dias a ficha do item resume, e quantos o gráfico dela desenha.
_ITEM_SHEET_DAYS: Final[int] = 90
_ITEM_SHEET_CHART_DAYS: Final[int] = 45

#: Períodos do mapa de calor. Sempre múltiplos de 7 para que cada dia da
#: semana apareça o mesmo número de vezes — com 30 dias, por exemplo, dois dias
#: da semana teriam cinco ocorrências e os outros quatro.
_HEATMAP_PERIODS: Final[tuple[str, ...]] = ("4 semanas", "8 semanas", "12 semanas")
_HEATMAP_DAYS: Final[dict[str, int]] = {
    "4 semanas": 28, "8 semanas": 56, "12 semanas": 84,
}
_HEATMAP_METRICS: Final[tuple[str, ...]] = ("Robux", "Vendas")

#: Períodos do ranking e quantos dias cada um representa (0 = período atual).
_RANKING_PERIODS: Final[tuple[str, ...]] = ("Período atual", "7 dias", "30 dias", "Tudo")
_RANKING_DAYS: Final[dict[str, int]] = {
    "Período atual": 0,
    "7 dias": 7,
    "30 dias": 30,
    "Tudo": 3650,
}

#: Rótulos do seletor de modo <-> valor gravado na configuração.
_MODE_LABELS: Final[tuple[str, ...]] = (
    "Diário (zera no horário)",
    "Rolante (últimas N horas)",
)
_LABEL_TO_MODE: Final[dict[str, str]] = {
    _MODE_LABELS[0]: "daily",
    _MODE_LABELS[1]: "rolling",
}
_MODE_TO_LABEL: Final[dict[str, str]] = {v: k for k, v in _LABEL_TO_MODE.items()}

#: Seções da barra lateral: ``(chave, rótulo, subtítulo do cabeçalho)``.
#: O subtítulo existe para a tela dizer o que ela responde, em vez de deixar
#: o rótulo de uma palavra carregar esse peso sozinho.
_SECTIONS: Final[tuple[tuple[str, str, str], ...]] = (
    ("inicio", "Início", "Como está o seu dia"),
    ("vendas", "Vendas", "Cada venda, os itens que mais renderam e os tipos"),
    ("graficos", "Gráficos", "O ritmo de hoje e a comparação com os outros dias"),
    ("saldos", "Saldos", "Quanto há em cada grupo e o registro das coletas"),
    ("ajustes", "Ajustes", "Contas, alertas, dinheiro e diagnóstico"),
)

_TIMEZONES: Final[tuple[str, ...]] = (
    "America/Sao_Paulo",
    "America/Manaus",
    "America/Fortaleza",
    "America/New_York",
    "Europe/Lisbon",
    "Europe/London",
    "UTC",
)


# ---------------------------------------------------------------------------
# Exportação
# ---------------------------------------------------------------------------


class SalesExporter:
    """Exporta uma lista de :class:`~app.models.Sale` para CSV, Excel ou JSON."""

    COLUMNS: Final[tuple[str, ...]] = (
        "id_venda",
        "data_hora",
        "data_hora_utc",
        "item",
        "tipo",
        "tipo_bruto",
        "robux",
        "pendente",
        "comprador",
        "conta",
        "origem",
        "origem_id",
        "link",
    )

    def __init__(self, tz_name: str) -> None:
        self._tz = tz_name

    def _rows(self, sales: Sequence[Sale]) -> list[dict[str, Any]]:
        return [
            {
                "id_venda": sale.transaction_id,
                "data_hora": format_datetime(sale.created_utc, self._tz),
                "data_hora_utc": sale.created_utc.isoformat(),
                "item": sale.item_name,
                "tipo": sale.item_type,
                "tipo_bruto": sale.raw_type,
                "robux": sale.robux,
                "pendente": "sim" if sale.is_pending else "não",
                "comprador": sale.buyer_name,
                "conta": sale.account_label,
                "origem": sale.source_name or sale.source_id,
                "origem_id": sale.source_id,
                "link": sale.item_url or "",
            }
            for sale in sales
        ]

    def to_csv(self, sales: Sequence[Sale], path: Path) -> Path:
        """CSV com BOM (``utf-8-sig``) para abrir certo no Excel brasileiro."""
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.COLUMNS, delimiter=";")
            writer.writeheader()
            writer.writerows(self._rows(sales))
        return path

    def to_json(self, sales: Sequence[Sale], path: Path, stats: SaleStats | None = None) -> Path:
        """JSON com metadados da janela + estatísticas + vendas."""
        payload: dict[str, Any] = {
            "gerado_em": datetime.now().astimezone().isoformat(),
            "fuso": self._tz,
            "total_vendas": len(sales),
            "total_robux": sum(sale.robux for sale in sales),
            "vendas": self._rows(sales),
        }
        if stats is not None:
            payload["estatisticas"] = {
                "total_robux": stats.total_robux,
                "quantidade_vendas": stats.sale_count,
                "media_robux": round(stats.average_robux, 2),
                "maior_venda": stats.highest.robux if stats.highest else 0,
                "menor_venda": stats.lowest.robux if stats.lowest else 0,
                "por_tipo": {b.item_type: b.total_robux for b in stats.by_type},
            }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def to_excel(self, sales: Sequence[Sale], path: Path, stats: SaleStats | None = None) -> Path:
        """Planilha .xlsx com abas "Vendas" e "Resumo" (requer openpyxl)."""
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError as exc:  # pragma: no cover
            raise RobuxMonitorError(
                "Exportação para Excel requer openpyxl:\n    pip install openpyxl"
            ) from exc

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Vendas"

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill("solid", fgColor="1F4E79")
        sheet.append([column.replace("_", " ").title() for column in self.COLUMNS])
        for cell in sheet[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center")

        for row in self._rows(sales):
            sheet.append([row[column] for column in self.COLUMNS])

        for index, column in enumerate(self.COLUMNS, start=1):
            width = max(12, min(46, max((len(str(column)),), default=12) + 14))
            sheet.column_dimensions[get_column_letter(index)].width = width
        sheet.freeze_panes = "A2"

        if stats is not None:
            summary = workbook.create_sheet("Resumo")
            summary.append(["Métrica", "Valor"])
            summary["A1"].font = header_font
            summary["B1"].font = header_font
            summary["A1"].fill = header_fill
            summary["B1"].fill = header_fill
            summary.append(["Total de Robux", stats.total_robux])
            summary.append(["Quantidade de vendas", stats.sale_count])
            summary.append(["Média por venda", round(stats.average_robux, 2)])
            summary.append(["Maior venda", stats.highest.robux if stats.highest else 0])
            summary.append(["Menor venda", stats.lowest.robux if stats.lowest else 0])
            summary.append([])
            summary.append(["Tipo", "Robux", "Vendas"])
            for breakdown in stats.by_type:
                summary.append([breakdown.item_type, breakdown.total_robux, breakdown.sale_count])
            summary.column_dimensions["A"].width = 28
            summary.column_dimensions["B"].width = 16
            summary.column_dimensions["C"].width = 12

        workbook.save(path)
        return path


# ---------------------------------------------------------------------------
# Componentes
# ---------------------------------------------------------------------------


class NavButton(ctk.CTkButton):
    """Item da barra lateral.

    A seção ativa é marcada por um bloco à esquerda mais o fundo azulado —
    dois sinais em vez de um. Só a cor do texto seria fraco demais num tema
    escuro, onde a diferença entre "cinza claro" e "branco" some de relance.
    """

    def __init__(self, master: Any, label: str, command: Any) -> None:
        super().__init__(
            master,
            text=f"      {label}",
            anchor="w",
            height=42,
            corner_radius=9,
            fg_color="transparent",
            hover_color=BG_HOVER,
            text_color=INK_SECONDARY,
            font=ctk.CTkFont(size=14),
            command=command,
        )
        self._label = label

    def set_active(self, active: bool) -> None:
        self.configure(
            text=(f"  ▌   {self._label}" if active else f"      {self._label}"),
            fg_color=ACCENT_SOFT if active else "transparent",
            text_color=INK_PRIMARY if active else INK_SECONDARY,
            font=ctk.CTkFont(size=14, weight="bold" if active else "normal"),
        )


class SubTabs(ctk.CTkFrame):
    """Sub-abas de uma seção: uma barra em cima e painéis empilhados embaixo.

    Os painéis ficam todos na mesma célula do grid e são trazidos à frente com
    ``tkraise``. Trocar de sub-aba não destrói nem recria widget nenhum, então
    a tabela mantém filtro, ordenação e posição de rolagem ao ir e voltar.
    """

    def __init__(
        self,
        master: Any,
        options: Sequence[tuple[str, str]],
        *,
        on_change: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._on_change = on_change
        self._by_label = {label: key for key, label in options}
        self.current: str = options[0][0]

        #: Barra da esquerda. Fica exposta para o chamador pendurar botões de
        #: ação à direita, na mesma linha das sub-abas.
        self.bar = ctk.CTkFrame(self, fg_color="transparent")
        self.bar.grid(row=0, column=0, sticky="ew", pady=(0, 14))

        self._var = ctk.StringVar(value=options[0][1])
        ctk.CTkSegmentedButton(
            self.bar,
            variable=self._var,
            values=[label for _, label in options],
            command=self._on_pick,
            height=34,
            corner_radius=9,
            font=ctk.CTkFont(size=13),
            fg_color=BG_SURFACE,
            selected_color=ACCENT,
            selected_hover_color=ACCENT,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
            text_color=INK_SECONDARY,
        ).pack(side="left")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        self.panels: dict[str, Any] = {}
        for key, _ in options:
            panel = ctk.CTkFrame(body, fg_color="transparent")
            panel.grid(row=0, column=0, sticky="nsew")
            panel.grid_rowconfigure(0, weight=1)
            panel.grid_columnconfigure(0, weight=1)
            self.panels[key] = panel
        self.panels[self.current].tkraise()

    def _on_pick(self, label: str) -> None:
        self.show(self._by_label[label])

    def show(self, key: str) -> None:
        self.panels[key].tkraise()
        self.current = key
        if self._on_change is not None:
            self._on_change(key)


class StatCard(ctk.CTkFrame):
    """Cartão de estatística: rótulo, número grande e legenda auxiliar.

    A barra colorida à esquerda dá identidade a cada número sem precisar
    colorir o valor inteiro — o que, com seis cartões lado a lado, viraria um
    arco-íris e faria todos gritarem ao mesmo tempo.
    """

    def __init__(
        self,
        master: Any,
        title: str,
        *,
        accent: str = INK_PRIMARY,
        **kwargs: Any,
    ) -> None:
        super().__init__(master, corner_radius=14, fg_color=BG_SURFACE, **kwargs)
        self.grid_columnconfigure(1, weight=1)

        faixa = ctk.CTkFrame(self, width=4, corner_radius=2, fg_color=accent)
        faixa.grid(row=0, column=0, sticky="ns", padx=(14, 0), pady=16)
        faixa.grid_propagate(False)

        corpo = ctk.CTkFrame(self, fg_color="transparent")
        corpo.grid(row=0, column=1, sticky="nsew", padx=(12, 16), pady=14)

        self._title = ctk.CTkLabel(
            corpo,
            text=title.upper(),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=INK_MUTED,
        )
        self._title.pack(anchor="w")

        self._value = ctk.CTkLabel(
            corpo, text="—", font=ctk.CTkFont(size=27, weight="bold"),
            text_color=INK_PRIMARY,
        )
        self._value.pack(anchor="w", pady=(4, 0))

        # Valor em dinheiro (DevEx). Nasce escondido: quando a conversão está
        # desligada o cartão volta a ter exatamente a altura de antes, em vez
        # de ficar com uma faixa vazia no rodapé.
        self._money = ctk.CTkLabel(
            corpo,
            text="",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=ACCENT_GOOD,
        )

        self._caption = ctk.CTkLabel(
            corpo, text="", font=ctk.CTkFont(size=11), text_color=INK_SECONDARY
        )
        self._caption.pack(anchor="w", pady=(4, 0))

    def update_values(self, value: str, caption: str = "", *, money: str = "") -> None:
        self._value.configure(text=value)
        self._caption.configure(text=caption)
        self._money.configure(text=money)
        if money and not self._money.winfo_ismapped():
            self._money.pack(anchor="w", pady=(3, 0), before=self._caption)
        elif not money and self._money.winfo_ismapped():
            self._money.pack_forget()

    def set_title(self, title: str) -> None:
        """Troca o rótulo do cartão (o período muda conforme o modo)."""
        self._title.configure(text=title.upper())


class SalesTable(ctk.CTkFrame):
    """Tabela de vendas com busca, filtros e ordenação por qualquer coluna.

    Usa ``ttk.Treeview`` (o CustomTkinter não tem widget de tabela) com um
    estilo escuro aplicado manualmente para combinar com o resto da janela.
    """

    #: ``(chave, título, largura, alinhamento)``
    COLUMNS: Final[tuple[tuple[str, str, int, str], ...]] = (
        ("datetime", "Data/Hora", 150, "w"),
        ("item", "Item", 280, "w"),
        ("type", "Tipo", 140, "w"),
        ("robux", "Robux", 95, "e"),
        ("origin", "Origem", 170, "w"),
        ("account", "Conta", 130, "w"),
        ("buyer", "Comprador", 140, "w"),
        ("link", "Link", 240, "w"),
    )

    #: Teto de linhas desenhadas de uma vez. Inserir no ``Treeview`` custa
    #: ~50 µs por linha: com 5.000 vendas a janela congelaria por ~¼ de segundo
    #: a cada filtro. O excedente continua contando nos totais e na exportação.
    MAX_LINHAS: Final[int] = 1000

    #: Espera antes de refiltrar enquanto o usuário digita (ms).
    DEBOUNCE_MS: Final[int] = 220

    def __init__(self, master: Any, tz_name: str, **kwargs: Any) -> None:
        super().__init__(master, fg_color="transparent", **kwargs)
        self._tz = tz_name
        self._sales: list[Sale] = []
        self._visible: list[Sale] = []
        self._sort_column = "datetime"
        self._sort_desc = True
        self._debounce_job: str | None = None

        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(0, weight=1)

        self._build_toolbar()
        self._build_tree()

    # -- Construção -------------------------------------------------------

    def _build_toolbar(self) -> None:
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(bar, text="Pesquisar:", text_color=INK_SECONDARY).grid(
            row=0, column=0, padx=(0, 8)
        )

        self._search_var = ctk.StringVar()
        self._search_var.trace_add("write", lambda *_: self._schedule_filter())
        entry = ctk.CTkEntry(
            bar, textvariable=self._search_var, placeholder_text="item, tipo ou comprador…"
        )
        entry.grid(row=0, column=1, sticky="ew", padx=(0, 12))

        ctk.CTkLabel(bar, text="Tipo:", text_color=INK_SECONDARY).grid(row=0, column=2, padx=(0, 8))
        self._type_var = ctk.StringVar(value="Todos")
        self._type_menu = ctk.CTkOptionMenu(
            bar, variable=self._type_var, values=["Todos"], command=lambda _: self.apply_filters(),
            width=150,
        )
        self._type_menu.grid(row=0, column=3, padx=(0, 12))

        # Com várias contas monitoradas ao mesmo tempo, poder isolar uma delas
        # (ou um grupo específico) é o filtro mais usado no dia a dia.
        ctk.CTkLabel(bar, text="Origem:", text_color=INK_SECONDARY).grid(
            row=0, column=4, padx=(0, 8)
        )
        self._origin_var = ctk.StringVar(value="Todas")
        self._origin_menu = ctk.CTkOptionMenu(
            bar,
            variable=self._origin_var,
            values=["Todas"],
            command=lambda _: self.apply_filters(),
            width=180,
        )
        self._origin_menu.grid(row=0, column=5, padx=(0, 12))

        self._pending_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(
            bar,
            text="Incluir pendentes",
            variable=self._pending_var,
            command=self.apply_filters,
            text_color=INK_SECONDARY,
        ).grid(row=0, column=6, padx=(0, 12))

        self._count_label = ctk.CTkLabel(
            bar, text="0 vendas", text_color=INK_MUTED,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self._count_label.grid(row=0, column=7)

    def _build_tree(self) -> None:
        container = ctk.CTkFrame(self, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=1, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._apply_tree_style()

        self._tree = ttk.Treeview(
            container,
            columns=[key for key, *_ in self.COLUMNS],
            show="headings",
            selectmode="browse",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in self.COLUMNS:
            self._tree.heading(key, text=title, command=lambda c=key: self._on_heading_click(c))
            self._tree.column(key, width=width, anchor=anchor, stretch=(key == "item"))

        vertical = ttk.Scrollbar(container, orient="vertical", command=self._tree.yview)
        horizontal = ttk.Scrollbar(container, orient="horizontal", command=self._tree.xview)
        self._tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)

        self._tree.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        vertical.grid(row=0, column=1, sticky="ns", pady=6)
        horizontal.grid(row=1, column=0, sticky="ew", padx=6)

        self._tree.tag_configure("pending", foreground=ACCENT_WARN)
        self._tree.tag_configure("odd", background="#1f1f1e")
        self._tree.bind("<Double-1>", self._on_double_click)

    @staticmethod
    def _apply_tree_style() -> None:
        """Aplica o tema escuro ao ``ttk.Treeview`` (o ttk ignora o CTk)."""
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:  # pragma: no cover - tema já ativo
            pass
        # Linhas mais altas e fonte um ponto maior: a tabela antiga cabia mais
        # dados por tela, mas exigia mirar para acertar a linha certa.
        style.configure(
            "Robux.Treeview",
            background=BG_SURFACE,
            fieldbackground=BG_SURFACE,
            foreground="#e6e5df",
            rowheight=31,
            borderwidth=0,
            font=("Segoe UI", 11),
        )
        style.configure(
            "Robux.Treeview.Heading",
            background=BG_SURFACE,
            foreground=INK_MUTED,
            relief="flat",
            padding=(8, 9),
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Robux.Treeview", background=[("selected", ACCENT_SOFT)])
        style.map("Robux.Treeview.Heading", background=[("active", BG_HOVER)])
        try:
            # Remove a borda padrão do ttk, que destoa do visual do CustomTkinter.
            style.layout("Robux.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        except Exception:  # pragma: no cover - depende do tema ttk disponível
            _LOGGER.debug("Não foi possível customizar o layout do Treeview.")

    # -- Dados ------------------------------------------------------------

    def set_sales(self, sales: Sequence[Sale], tz_name: str | None = None) -> None:
        """Substitui o conjunto de vendas e reaplica filtros/ordenação."""
        if tz_name:
            self._tz = tz_name
        self._sales = list(sales)

        types = sorted({sale.item_type for sale in self._sales})
        current = self._type_var.get()
        self._type_menu.configure(values=["Todos", *types])
        if current not in ("Todos", *types):
            self._type_var.set("Todos")

        origins = sorted({self._origin_of(sale) for sale in self._sales})
        current_origin = self._origin_var.get()
        self._origin_menu.configure(values=["Todas", *origins])
        if current_origin not in ("Todas", *origins):
            self._origin_var.set("Todas")

        self.apply_filters()

    @staticmethod
    def _origin_of(sale: Sale) -> str:
        """Rótulo de origem usado no filtro: ``Conta › Grupo``."""
        source = sale.source_name or str(sale.source_id)
        return f"{sale.account_label} › {source}" if sale.account_label else source

    def _schedule_filter(self) -> None:
        """Adia a filtragem enquanto o usuário ainda está digitando.

        Sem isto, digitar "chapéu" dispara seis reconstruções completas da
        tabela — uma por letra. Com o adiamento, só a última vale.
        """
        if self._debounce_job is not None:
            self.after_cancel(self._debounce_job)
        self._debounce_job = self.after(self.DEBOUNCE_MS, self._run_filter)

    def _run_filter(self) -> None:
        self._debounce_job = None
        self.apply_filters()

    def apply_filters(self) -> None:
        """Filtra por texto/tipo/origem/pendência, ordena e repopula a árvore."""
        needle = self._search_var.get().strip().lower()
        wanted_type = self._type_var.get()
        wanted_origin = self._origin_var.get()
        include_pending = self._pending_var.get()

        def matches(sale: Sale) -> bool:
            if not include_pending and sale.is_pending:
                return False
            if wanted_type != "Todos" and sale.item_type != wanted_type:
                return False
            if wanted_origin != "Todas" and self._origin_of(sale) != wanted_origin:
                return False
            if needle:
                haystack = (
                    f"{sale.item_name} {sale.item_type} {sale.buyer_name} "
                    f"{sale.source_name} {sale.account_label}"
                ).lower()
                if needle not in haystack:
                    return False
            return True

        self._visible = [sale for sale in self._sales if matches(sale)]
        self._sort_visible()
        self._render()

    def _sort_visible(self) -> None:
        """Ordena :attr:`_visible` pela coluna ativa (comparação tipada)."""
        keys: dict[str, Callable[[Sale], Any]] = {
            "datetime": lambda s: s.created_utc,
            "item": lambda s: s.item_name.lower(),
            "type": lambda s: s.item_type.lower(),
            "robux": lambda s: s.robux,
            "origin": lambda s: s.source_name.lower(),
            "account": lambda s: s.account_label.lower(),
            "buyer": lambda s: s.buyer_name.lower(),
            "link": lambda s: (s.item_url or "").lower(),
        }
        self._visible.sort(key=keys[self._sort_column], reverse=self._sort_desc)

    def _render(self) -> None:
        """Repopula a árvore, desenhando no máximo :attr:`MAX_LINHAS` linhas.

        O total exibido no rodapé considera **todas** as vendas filtradas, não
        só as desenhadas — cortar a renderização não pode falsear o número.
        """
        self._tree.delete(*self._tree.get_children())

        total = sum(sale.robux for sale in self._visible)
        mostradas = self._visible[: self.MAX_LINHAS]

        # Variáveis locais dentro do laço: em Tk cada `insert` já é caro, e a
        # busca de atributo repetida some no ruído — mas com milhares de linhas
        # ela aparece.
        inserir = self._tree.insert
        fuso = self._tz
        for index, sale in enumerate(mostradas):
            tags: tuple[str, ...] = ()
            if sale.is_pending:
                tags = ("pending", "odd") if index % 2 else ("pending",)
            elif index % 2:
                tags = ("odd",)
            inserir(
                "",
                "end",
                iid=sale.transaction_id,
                values=(
                    format_datetime(sale.created_utc, fuso),
                    sale.item_name + (" (pendente)" if sale.is_pending else ""),
                    sale.item_type,
                    format_robux(sale.robux),
                    sale.source_name or str(sale.source_id),
                    sale.account_label or "—",
                    sale.buyer_name or "—",
                    sale.item_url or "—",
                ),
                tags=tags,
            )

        resumo = f"{len(self._visible)} vendas · {format_robux(total)} Robux"
        if len(self._visible) > self.MAX_LINHAS:
            resumo += f"  (mostrando {self.MAX_LINHAS} — refine a busca)"
        self._count_label.configure(text=resumo)
        self._update_headings()

    def _update_headings(self) -> None:
        """Mostra a seta de ordenação no cabeçalho ativo."""
        arrow = " ▼" if self._sort_desc else " ▲"
        for key, title, *_ in self.COLUMNS:
            self._tree.heading(key, text=title + (arrow if key == self._sort_column else ""))

    # -- Eventos ----------------------------------------------------------

    def _on_heading_click(self, column: str) -> None:
        if column == self._sort_column:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = column
            self._sort_desc = column in ("datetime", "robux")  # padrão útil
        self._sort_visible()
        self._render()

    def _on_double_click(self, _event: Any) -> None:
        """Duplo clique abre o link do item no navegador padrão."""
        selection = self._tree.selection()
        if not selection:
            return
        sale = next((s for s in self._visible if s.transaction_id == selection[0]), None)
        if sale and sale.item_url:
            webbrowser.open(sale.item_url)

    @property
    def visible_sales(self) -> list[Sale]:
        """Vendas atualmente visíveis (respeitando filtros) — usado na exportação."""
        return list(self._visible)

    @property
    def all_sales(self) -> list[Sale]:
        """Todas as vendas carregadas, ignorando os filtros da tela."""
        return list(self._sales)


class AccountCard(ctk.CTkFrame):
    """Bloco de configuração de **uma** conta do Roblox.

    Cada conta tem cookie e grupos próprios, então tudo que diz respeito a ela
    fica dentro deste cartão: ativar/desativar, apelido, cookie, teste de
    conexão e a lista de grupos com as caixas de seleção.

    O cartão não salva nada sozinho — :meth:`apply_to_config` copia os valores
    dos widgets para o :class:`~app.settings.AccountConfig`, e quem chama
    decide quando persistir.
    """

    def __init__(
        self,
        master: Any,
        account: Any,
        *,
        on_test: Callable[[Any], None],
        on_import: Callable[[Any, "AccountCard"], None],
        on_load_groups: Callable[[Any], None],
        on_remove: Callable[[Any], None],
        **kwargs: Any,
    ) -> None:
        super().__init__(master, corner_radius=12, fg_color=BG_ELEVATED, **kwargs)
        self.account = account
        self._group_vars: dict[int, ctk.BooleanVar] = {}
        self.grid_columnconfigure(1, weight=1)

        # -- Linha 1: ativa / apelido / ações ----------------------------
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, columnspan=3, sticky="ew", padx=14, pady=(12, 6))
        header.grid_columnconfigure(2, weight=1)

        self._enabled_var = ctk.BooleanVar(value=account.enabled)
        ctk.CTkSwitch(header, text="Ativa", variable=self._enabled_var, width=70).grid(
            row=0, column=0, padx=(0, 14)
        )

        ctk.CTkLabel(header, text="Apelido:", text_color=INK_SECONDARY).grid(
            row=0, column=1, padx=(0, 6)
        )
        self._label_var = ctk.StringVar(value=account.label)
        ctk.CTkEntry(header, textvariable=self._label_var, width=220).grid(
            row=0, column=2, sticky="w"
        )

        self._identity_label = ctk.CTkLabel(
            header,
            text=f"({account.user_name})" if account.user_name else "",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        )
        self._identity_label.grid(row=0, column=3, padx=10)

        ctk.CTkButton(
            header, text="Testar", width=90, command=lambda: on_test(self.account)
        ).grid(row=0, column=4, padx=4)
        ctk.CTkButton(
            header,
            text="Remover",
            width=90,
            fg_color=ACCENT_BAD,
            hover_color="#a82f2f",
            command=lambda: on_remove(self.account),
        ).grid(row=0, column=5, padx=4)

        # -- Linha 2: cookie ---------------------------------------------
        ctk.CTkLabel(self, text="Cookie:", text_color=INK_SECONDARY).grid(
            row=1, column=0, sticky="w", padx=14, pady=6
        )
        self._cookie_var = ctk.StringVar(value=account.cookie)
        self._cookie_entry = ctk.CTkEntry(self, textvariable=self._cookie_var, show="•")
        self._cookie_entry.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=6)

        cookie_buttons = ctk.CTkFrame(self, fg_color="transparent")
        cookie_buttons.grid(row=1, column=2, sticky="e", padx=(0, 14), pady=6)
        ctk.CTkButton(
            cookie_buttons, text="Mostrar", width=80, command=self.toggle_cookie
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            cookie_buttons,
            text="Importar do navegador",
            width=180,
            command=lambda: on_import(self.account, self),
        ).pack(side="left", padx=3)

        # -- Linha 3: fontes ---------------------------------------------
        self._user_var = ctk.BooleanVar(value=account.monitor_user_account)
        ctk.CTkCheckBox(
            self,
            text="Incluir vendas da conta pessoal",
            variable=self._user_var,
            text_color=INK_SECONDARY,
        ).grid(row=2, column=0, columnspan=2, sticky="w", padx=14, pady=6)

        ctk.CTkButton(
            self,
            text="Carregar grupos desta conta",
            width=220,
            command=lambda: on_load_groups(self.account),
        ).grid(row=2, column=2, sticky="e", padx=14, pady=6)

        # -- Linha 4: grupos ---------------------------------------------
        self._groups_frame = ctk.CTkScrollableFrame(
            self, fg_color=BG_ELEVATED, height=150, label_text="Grupos"
        )
        self._groups_frame.grid(
            row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(4, 14)
        )
        self.render_groups()

    # -- Cookie -----------------------------------------------------------

    def toggle_cookie(self) -> None:
        """Alterna entre esconder e mostrar o cookie."""
        self._cookie_entry.configure(show="" if self._cookie_entry.cget("show") else "•")

    def set_cookie(self, cookie: str) -> None:
        """Preenche o campo de cookie (usado pela importação do navegador)."""
        self._cookie_var.set(cookie)

    def set_identity(self, text: str) -> None:
        """Mostra o nome da conta autenticada ao lado do apelido."""
        self._identity_label.configure(text=text)

    # -- Grupos -----------------------------------------------------------

    def render_groups(self) -> None:
        """Redesenha as caixas de seleção a partir de ``account.group_names``."""
        for child in self._groups_frame.winfo_children():
            child.destroy()
        self._group_vars.clear()

        names = self.account.group_names or {}
        if not names:
            ctk.CTkLabel(
                self._groups_frame,
                text="Clique em 'Carregar grupos desta conta' para listar os grupos.",
                text_color=INK_MUTED,
            ).pack(anchor="w", padx=10, pady=10)
            return

        selected = set(self.account.group_ids)
        for group_id_text, name in sorted(names.items(), key=lambda kv: kv[1].lower()):
            group_id = int(group_id_text)
            var = ctk.BooleanVar(value=group_id in selected)
            self._group_vars[group_id] = var
            ctk.CTkCheckBox(
                self._groups_frame,
                text=f"{name}  (ID {group_id})",
                variable=var,
                text_color=INK_SECONDARY,
            ).pack(anchor="w", padx=10, pady=3)

    # -- Persistência -----------------------------------------------------

    def apply_to_config(self) -> None:
        """Copia os valores dos widgets para o :class:`AccountConfig`."""
        from .settings import CookieProvider as _CookieProvider

        self.account.enabled = bool(self._enabled_var.get())
        self.account.label = self._label_var.get().strip() or self.account.label
        self.account.cookie = _CookieProvider.sanitize(self._cookie_var.get())
        self.account.monitor_user_account = bool(self._user_var.get())
        self.account.group_ids = [gid for gid, var in self._group_vars.items() if var.get()]


# ---------------------------------------------------------------------------
# Mensagens entre threads
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Message:
    """Mensagem publicada pela thread de coleta para a thread da UI."""

    kind: str  # "progress" | "result" | "error" | "groups" | "info"
    payload: Any = None
    fraction: float = 0.0


# ---------------------------------------------------------------------------
# Janela principal
# ---------------------------------------------------------------------------


class RobuxMonitorApp(ctk.CTk):
    """Janela principal do monitor."""

    def __init__(self, settings_manager: SettingsManager) -> None:
        super().__init__()

        self._settings_manager = settings_manager
        self._settings = settings_manager.settings

        ctk.set_appearance_mode(self._settings.appearance_mode)
        ctk.set_default_color_theme(self._settings.color_theme)

        self.title(f"{APP_NAME} v{__version__}")
        aplicar_icone_janela(self)
        self.geometry("1520x900")
        # Mínimo menor que antes: com o conteúdo do Início rolável, a janela
        # pode encolher sem cortar informação.
        self.minsize(1120, 720)
        self.configure(fg_color=BG_PAGE)

        self._database = Database(self._settings.database_file)
        self._collector = SalesCollector(self._settings)
        self._queue: queue.Queue[_Message] = queue.Queue()
        self._busy = threading.Event()
        self._auto_job: str | None = None
        self._tick_job: str | None = None
        self._next_refresh_at: datetime | None = None
        self._next_reset_at: datetime | None = None
        self._last_result: CollectionResult | None = None
        self._last_update_utc: datetime | None = None
        #: ``True`` enquanto algum grupo ainda tem varredura pela metade. Faz a
        #: próxima coleta ser antecipada, para o atraso não levar meia hora
        #: sendo drenado de 5 em 5 minutos.
        self._catching_up: bool = False
        self._account_cards: list[AccountCard] = []
        self._accounts_placeholder: Any = None
        self._comparison_caption: str = ""
        self._alerts = AlertEngine(self._settings, self._database)
        self._reports = ReportEngine(self._settings, self._database)
        self._tray: Any = None
        self._closing = False
        # Painéis pesados: só nascem quando a aba correspondente é aberta.
        self._charts: Any = None
        self._trend: Any = None
        self._heatmap: Any = None
        self._web_server: Any = None
        self._web_tunnel: Any = None
        self._web_status: Any = None
        self._chart_data: Any = None
        self._trend_data: Any = None

        self._build_layout()
        self._start_web_if_enabled()
        self._announce_migrations()
        self._rebuild_history_if_needed()
        self._load_from_database()
        self.after(1200, self._backfill_if_needed)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(120, self._drain_queue)
        self._tick_job = self.after(1000, self._tick)
        self._setup_tray()
        # Primeira coleta logo após a janela aparecer.
        self.after(600, self.refresh)

    # ------------------------------------------------------------------
    # Bandeja do sistema
    # ------------------------------------------------------------------

    def _setup_tray(self) -> None:
        """Cria o ícone da bandeja, se as dependências existirem."""
        if not self._settings.minimize_to_tray:
            return
        self._tray = create_tray(
            self,
            on_show=self._restore_window,
            on_refresh=self.refresh,
            on_quit=self._quit_application,
            title=APP_NAME,
        )
        if self._tray is not None and self._settings.start_minimized:
            self.after(800, self._hide_window)

    def _hide_window(self) -> None:
        """Esconde a janela — a coleta e os alertas continuam rodando."""
        self.withdraw()
        if self._tray is not None:
            self._tray.notify(
                APP_NAME, "Continuo monitorando aqui. Clique no ícone para reabrir."
            )

    def _restore_window(self) -> None:
        """Traz a janela de volta a partir do menu da bandeja."""
        self.deiconify()
        self.lift()
        self.focus_force()

    def _quit_application(self) -> None:
        """Encerra de verdade (opção "Sair" do menu da bandeja)."""
        self._closing = True
        self._on_close()

    # ------------------------------------------------------------------
    # Construção da interface
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        """Barra lateral fixa à esquerda, conteúdo trocado à direita.

        A versão anterior empilhava cabeçalho, faixa comparativa, meta,
        sete cartões e oito abas — tudo visível de uma vez, em qualquer tela.
        Aqui só a seção escolhida ocupa o espaço, e o menu lateral mostra
        onde você está sem precisar ler o rótulo de uma aba selecionada.
        """
        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(1, weight=1)

        self._build_sidebar()

        principal = ctk.CTkFrame(self, fg_color="transparent")
        principal.grid(row=0, column=1, sticky="nsew")
        principal.grid_rowconfigure(1, weight=1)
        principal.grid_columnconfigure(0, weight=1)

        self._build_topbar(principal)

        self._content = ctk.CTkFrame(principal, fg_color="transparent")
        self._content.grid(row=1, column=0, sticky="nsew", padx=26, pady=(4, 20))
        self._content.grid_rowconfigure(0, weight=1)
        self._content.grid_columnconfigure(0, weight=1)

        self._sections: dict[str, Any] = {}
        for chave, _, _ in _SECTIONS:
            painel = ctk.CTkFrame(self._content, fg_color="transparent")
            painel.grid(row=0, column=0, sticky="nsew")
            painel.grid_rowconfigure(0, weight=1)
            painel.grid_columnconfigure(0, weight=1)
            self._sections[chave] = painel

        self._build_home_section(self._sections["inicio"])
        self._build_sales_section(self._sections["vendas"])
        self._build_charts_section(self._sections["graficos"])
        self._build_balances_section(self._sections["saldos"])
        self._build_settings_tab(self._sections["ajustes"])

        self._show_section("inicio")
        self._apply_window_mode_labels()
        self._update_goal_bar(0)

    # -- Barra lateral -----------------------------------------------------

    def _build_sidebar(self) -> None:
        """Menu fixo: identidade em cima, navegação no meio, saldo embaixo.

        O saldo fica no rodapé porque é o único número que continua valendo
        em qualquer seção — não faz sentido ter de voltar ao Início só para
        conferir quanto há na conta.
        """
        barra = ctk.CTkFrame(self, width=_SIDEBAR_WIDTH, corner_radius=0, fg_color=BG_SIDEBAR)
        barra.grid(row=0, column=0, sticky="nsw")
        barra.grid_rowconfigure(2, weight=1)
        barra.grid_propagate(False)

        topo = ctk.CTkFrame(barra, fg_color="transparent")
        topo.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 6))

        self._title_label = ctk.CTkLabel(
            topo,
            text="Robux Monitor",
            font=ctk.CTkFont(size=17, weight="bold"),
            text_color=INK_PRIMARY,
        )
        self._title_label.pack(anchor="w")

        self._window_label = ctk.CTkLabel(
            topo, text="—", font=ctk.CTkFont(size=11), text_color=INK_MUTED,
            wraplength=_SIDEBAR_WIDTH - 36, justify="left", anchor="w",
        )
        self._window_label.pack(anchor="w")

        menu = ctk.CTkFrame(barra, fg_color="transparent")
        menu.grid(row=1, column=0, sticky="ew", padx=12, pady=(18, 0))

        self._nav_buttons: dict[str, NavButton] = {}
        for chave, rotulo, _ in _SECTIONS:
            botao = NavButton(
                menu, rotulo, lambda k=chave: self._show_section(k)
            )
            botao.pack(fill="x", pady=3)
            self._nav_buttons[chave] = botao

        self._build_source_picker(menu)

        rodape = ctk.CTkFrame(barra, fg_color="transparent")
        rodape.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 20))

        ctk.CTkFrame(rodape, height=1, fg_color=BORDER).pack(fill="x", pady=(0, 14))

        ctk.CTkLabel(
            rodape,
            text="SALDO DISPONÍVEL",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=INK_MUTED,
        ).pack(anchor="w")
        self._side_balance = ctk.CTkLabel(
            rodape, text="—", font=ctk.CTkFont(size=19, weight="bold"),
            text_color=ACCENT_GOOD,
        )
        self._side_balance.pack(anchor="w")
        self._side_balance_money = ctk.CTkLabel(
            rodape, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED
        )
        self._side_balance_money.pack(anchor="w")

        # Contador regressivo até a contagem zerar (só no modo diário).
        self._reset_label = ctk.CTkLabel(
            rodape, text="", font=ctk.CTkFont(size=11), text_color=ACCENT_PENDING
        )
        self._reset_label.pack(anchor="w", pady=(12, 0))

        self._countdown_label = ctk.CTkLabel(
            rodape, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED
        )
        self._countdown_label.pack(anchor="w")

    # -- Filtro de grupo ---------------------------------------------------

    def _build_source_picker(self, parent: Any) -> None:
        """Seletor de grupo, logo abaixo do menu.

        Fica na barra lateral, e não dentro de uma seção, porque vale para
        **todas** elas: escolher um grupo em "Vendas" e voltar ao Início com
        outro recorte seria a forma mais rápida de ler um número errado.
        """
        ctk.CTkFrame(parent, height=1, fg_color=BORDER).pack(fill="x", pady=(16, 12))

        ctk.CTkLabel(
            parent,
            text="MOSTRANDO",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=INK_MUTED,
        ).pack(anchor="w", padx=6)

        self._source_var = ctk.StringVar(value=_TODOS_OS_GRUPOS)
        self._source_menu = ctk.CTkOptionMenu(
            parent,
            variable=self._source_var,
            values=[_TODOS_OS_GRUPOS],
            command=self._on_source_change,
            width=_SIDEBAR_WIDTH - 36,
            height=32,
            corner_radius=8,
            font=ctk.CTkFont(size=12),
            dropdown_font=ctk.CTkFont(size=12),
            fg_color=BG_ELEVATED,
            button_color=BG_ELEVATED,
            button_hover_color=BORDER,
            text_color=INK_PRIMARY,
            dropdown_fg_color=BG_ELEVATED,
            dropdown_text_color=INK_PRIMARY,
        )
        self._source_menu.pack(anchor="w", padx=6, pady=(6, 0))

        # `source_id` de cada entrada do menu, na mesma ordem dos rótulos.
        # Guardar isto separado do texto evita ter de extrair o número de volta
        # de uma string — que quebraria no dia em que um grupo tiver um nome
        # com parênteses.
        self._source_ids: list[int] = [0]
        #: Nome curto de cada grupo (sem a conta), para o cabeçalho.
        self._source_names: dict[int, str] = {}

    def _refresh_source_picker(self) -> None:
        """Repõe as opções do seletor a partir do que existe no banco.

        Chamado depois de cada coleta: um grupo adicionado nos ajustes só
        aparece aqui quando já tem dado gravado, o que também evita listar um
        cookie que ainda nem foi validado.
        """
        try:
            fontes = self._database.known_sources()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao listar os grupos conhecidos")
            return

        rotulos = [_TODOS_OS_GRUPOS]
        ids = [0]
        nomes: dict[int, str] = {}
        for fonte in fontes:
            nome = str(fonte["source_name"])
            conta = str(fonte["account_label"])
            fonte_id = int(fonte["source_id"])
            # A conta entra no rótulo só quando ajuda a distinguir: com duas
            # contas vendo grupos diferentes, "Silverloom" sozinho já basta,
            # mas se o nome do grupo não veio da API o rótulo vira o número.
            rotulo = f"{nome} · {conta}" if conta and conta != nome else nome
            # Rótulos repetidos quebrariam a escolha: o menu devolve o texto, e
            # `.index()` acharia sempre o primeiro — clicar no segundo grupo
            # filtraria pelo primeiro. O ID no fim resolve e ainda diz qual é
            # qual. Só acontece se dois grupos tiverem nome e conta idênticos.
            if rotulo in rotulos:
                rotulo = f"{rotulo} (#{fonte_id})"
            rotulos.append(rotulo)
            ids.append(fonte_id)
            nomes[fonte_id] = nome

        self._source_names = nomes
        if rotulos == self._source_menu.cget("values"):
            return

        self._source_ids = ids
        self._source_menu.configure(values=rotulos)

        # Se o grupo em foco sumiu do banco, volta para "todos" em vez de
        # deixar a tela filtrando por algo que não está mais na lista.
        foco = self._settings.focus_source_id
        indice = ids.index(foco) if foco in ids else 0
        if indice == 0 and foco:
            self._settings.focus_source_id = 0
        self._source_var.set(rotulos[indice])
        self._update_scope_caption()

    def _on_source_change(self, _rotulo: str = "") -> None:
        """Aplica o grupo escolhido e redesenha tudo que depende dele."""
        try:
            indice = self._source_menu.cget("values").index(self._source_var.get())
        except (ValueError, AttributeError):
            indice = 0

        novo = self._source_ids[indice] if indice < len(self._source_ids) else 0
        if novo == self._settings.focus_source_id:
            return

        self._settings.focus_source_id = novo
        self._update_scope_caption()
        try:
            self._settings_manager.save(self._settings)
        except Exception:  # noqa: BLE001 - preferência não é motivo para parar
            _LOGGER.exception("Não consegui guardar o grupo em foco")

        # Os dados já estão no banco: recarregar dali é instantâneo e não gasta
        # uma chamada à API só para trocar o recorte da tela. O mapa de calor
        # fica de fora de `_load_from_database` (só recarrega quando visível),
        # então precisa do empurrão explícito.
        self._load_from_database()
        self._reload_heatmap()

    def _update_scope_caption(self) -> None:
        """Deixa o recorte visível no cabeçalho, não só no menu lateral.

        Sem isto, um número filtrado e um número somado são idênticos na tela —
        e a pergunta "isto é o total ou só um grupo?" só teria resposta olhando
        para a barra lateral.
        """
        if not hasattr(self, "_section_subtitle"):
            return
        base = next(
            (sub for chave, _, sub in _SECTIONS if chave == getattr(self, "_section", "inicio")),
            "",
        )
        foco = self._settings.focus
        if foco is None:
            self._section_subtitle.configure(text=base)
            return
        # Só o nome do grupo, sem a conta: o cabeçalho já tem o título da seção,
        # e "Como está o seu dia · somente Silverloom · Conta 1" vira uma linha
        # comprida demais para dizer uma coisa só.
        nome = self._source_names.get(foco, str(foco))
        self._section_subtitle.configure(text=f"{base} · somente {nome}" if base else nome)

    # -- Cabeçalho ---------------------------------------------------------

    def _build_topbar(self, parent: Any) -> None:
        """Título da seção, estado da coleta e o botão de atualizar."""
        topo = ctk.CTkFrame(parent, corner_radius=0, fg_color="transparent")
        topo.grid(row=0, column=0, sticky="ew")
        topo.grid_columnconfigure(0, weight=1)

        esquerda = ctk.CTkFrame(topo, fg_color="transparent")
        esquerda.grid(row=0, column=0, sticky="w", padx=(26, 12), pady=(22, 6))

        self._section_title = ctk.CTkLabel(
            esquerda,
            text="Início",
            font=ctk.CTkFont(size=24, weight="bold"),
            text_color=INK_PRIMARY,
        )
        self._section_title.pack(anchor="w")

        self._section_subtitle = ctk.CTkLabel(
            esquerda, text="", font=ctk.CTkFont(size=12), text_color=INK_MUTED
        )
        self._section_subtitle.pack(anchor="w")

        direita = ctk.CTkFrame(topo, fg_color="transparent")
        direita.grid(row=0, column=1, sticky="e", padx=(12, 26), pady=(22, 6))

        self._updated_label = ctk.CTkLabel(
            direita,
            text="Ainda não atualizado",
            font=ctk.CTkFont(size=11),
            text_color=INK_MUTED,
        )
        self._updated_label.pack(anchor="e", pady=(0, 6))

        self._refresh_button = ctk.CTkButton(
            direita,
            text="Atualizar agora",
            width=168,
            height=38,
            corner_radius=10,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self.refresh,
        )
        self._refresh_button.pack(anchor="e")

        # Linha fina de progresso, colada na divisória: informa que algo está
        # acontecendo sem ocupar uma faixa inteira da tela.
        self._progress = ctk.CTkProgressBar(
            topo, height=3, corner_radius=0, progress_color=ACCENT, fg_color=BORDER
        )
        self._progress.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        self._progress.set(0)

        self._status_label = ctk.CTkLabel(
            topo,
            text="Pronto.",
            font=ctk.CTkFont(size=12),
            text_color=INK_MUTED,
            anchor="w",
        )
        self._status_label.grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=26, pady=(8, 0)
        )

    # -- Navegação ---------------------------------------------------------

    def _show_section(self, chave: str) -> None:
        """Traz uma seção à frente e atualiza menu e cabeçalho."""
        self._section = chave
        self._sections[chave].tkraise()
        for outra, botao in self._nav_buttons.items():
            botao.set_active(outra == chave)

        for candidata, rotulo, _ in _SECTIONS:
            if candidata == chave:
                self._section_title.configure(text=rotulo)
                break
        self._update_scope_caption()
        self._on_section_change()

    def _is_visible(self, section: str, sub: str | None = None) -> bool:
        """``True`` se aquele painel está de fato na frente do usuário.

        É o que permite não redesenhar gráfico nenhum enquanto a seção está
        escondida: seis figuras do matplotlib custam caro e ninguém as vê.
        """
        if getattr(self, "_section", None) != section:
            return False
        if sub is None:
            return True
        abas = getattr(self, f"_{section}_sub", None)
        return abas is None or abas.current == sub

    def _on_section_change(self, _sub: str | None = None) -> None:
        """Constrói e redesenha sob demanda o painel que ficou visível."""
        try:
            if self._is_visible("graficos", "periodo") and self._ensure_charts():
                self._flush_chart_data()
            elif self._is_visible("graficos", "dias") and self._ensure_trend():
                self._flush_trend_data()
            elif self._is_visible("graficos", "mapa"):
                self._reload_heatmap()
            elif self._is_visible("saldos", "comparar"):
                self._reload_breakdown()
        except Exception:  # noqa: BLE001 # pragma: no cover
            _LOGGER.exception("Falha ao trocar de seção")

    # -- Seção Início ------------------------------------------------------

    def _build_home_section(self, container: Any) -> None:
        """A tela que responde "como está o meu dia" sem exigir um clique.

        O conteúdo fica dentro de uma área rolável porque a soma dos blocos
        (destaque, meta, comparação, seis cartões e as últimas vendas) passa da
        altura útil em telas menores. Com a rolagem, nada é cortado pela
        metade em notebook nenhum — e em tela grande a barra nem aparece.
        """
        parent = ctk.CTkScrollableFrame(container, fg_color="transparent")
        parent.grid(row=0, column=0, sticky="nsew")
        parent.grid_columnconfigure(0, weight=1)

        self._strip_blocks: dict[str, tuple[Any, Any, Any]] = {}

        # --- Destaque: o número do dia, em tamanho de manchete -----------
        destaque = ctk.CTkFrame(parent, corner_radius=16, fg_color=BG_SURFACE)
        destaque.grid(row=0, column=0, sticky="ew")
        destaque.grid_columnconfigure(1, weight=1)

        bloco = ctk.CTkFrame(destaque, fg_color="transparent")
        bloco.grid(row=0, column=0, sticky="w", padx=28, pady=24)

        self._hero_title = ctk.CTkLabel(
            bloco,
            text="HOJE ATÉ AGORA",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=INK_MUTED,
        )
        self._hero_title.pack(anchor="w")

        linha = ctk.CTkFrame(bloco, fg_color="transparent")
        linha.pack(anchor="w", pady=(2, 0))

        self._hero_value = ctk.CTkLabel(
            linha, text="—", font=ctk.CTkFont(size=46, weight="bold"), text_color=ACCENT
        )
        self._hero_value.pack(side="left")

        self._hero_delta = ctk.CTkLabel(
            linha, text="", font=ctk.CTkFont(size=15, weight="bold"), text_color=INK_MUTED
        )
        self._hero_delta.pack(side="left", padx=(14, 0), pady=(14, 0))

        self._hero_money = ctk.CTkLabel(
            bloco, text="", font=ctk.CTkFont(size=15, weight="bold"),
            text_color=ACCENT_GOOD,
        )
        self._hero_money.pack(anchor="w")

        self._hero_caption = ctk.CTkLabel(
            bloco, text="", font=ctk.CTkFont(size=12), text_color=INK_SECONDARY
        )
        self._hero_caption.pack(anchor="w", pady=(6, 0))

        self._strip_blocks["hoje"] = (
            self._hero_value, self._hero_delta, self._hero_money
        )

        self._range_label = ctk.CTkLabel(
            destaque, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED
        )
        self._range_label.grid(row=0, column=1, sticky="se", padx=24, pady=20)

        # --- Barra da meta (some quando não há meta) ---------------------
        self._goal_frame = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=12)
        self._goal_label = ctk.CTkLabel(
            self._goal_frame, text="", font=ctk.CTkFont(size=12),
            text_color=INK_SECONDARY,
        )
        self._goal_label.pack(side="left", padx=(20, 14), pady=10)
        self._goal_bar = ctk.CTkProgressBar(
            self._goal_frame, height=10, corner_radius=5, progress_color=ACCENT_GOOD,
            fg_color=BG_ELEVATED,
        )
        self._goal_bar.pack(side="left", fill="x", expand=True, padx=(0, 20), pady=10)
        self._goal_bar.set(0)

        # --- Comparação com ontem ----------------------------------------
        comparativo = ctk.CTkFrame(parent, fg_color="transparent")
        comparativo.grid(row=2, column=0, sticky="ew", pady=(14, 0))

        for coluna, (chave, titulo, cor) in enumerate(
            (
                ("ontem", "Ontem (dia completo)", INK_PRIMARY),
                ("ontem_agora", "Até esta hora, ontem", INK_SECONDARY),
                ("projecao", "Projeção do dia", ACCENT_WARN),
            )
        ):
            comparativo.grid_columnconfigure(coluna, weight=1)
            cartao = ctk.CTkFrame(comparativo, corner_radius=14, fg_color=BG_SURFACE)
            cartao.grid(row=0, column=coluna, sticky="nsew", padx=(0 if not coluna else 7, 0))

            corpo = ctk.CTkFrame(cartao, fg_color="transparent")
            corpo.pack(anchor="w", padx=20, pady=16, fill="x")

            ctk.CTkLabel(
                corpo,
                text=titulo.upper(),
                font=ctk.CTkFont(size=10, weight="bold"),
                text_color=INK_MUTED,
            ).pack(anchor="w")

            faixa = ctk.CTkFrame(corpo, fg_color="transparent")
            faixa.pack(anchor="w", pady=(3, 0))
            valor = ctk.CTkLabel(
                faixa, text="—", font=ctk.CTkFont(size=24, weight="bold"), text_color=cor
            )
            valor.pack(side="left")
            extra = ctk.CTkLabel(
                faixa, text="", font=ctk.CTkFont(size=12, weight="bold"),
                text_color=INK_MUTED,
            )
            extra.pack(side="left", padx=(10, 0), pady=(8, 0))

            dinheiro = ctk.CTkLabel(
                corpo, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED
            )
            dinheiro.pack(anchor="w")
            self._strip_blocks[chave] = (valor, extra, dinheiro)

        # --- Cartões do dia ----------------------------------------------
        grade = ctk.CTkFrame(parent, fg_color="transparent")
        grade.grid(row=3, column=0, sticky="ew", pady=(14, 0))
        for coluna in range(3):
            grade.grid_columnconfigure(coluna, weight=1)

        self._card_balance = StatCard(grade, "Saldo disponível", accent=ACCENT_GOOD)
        self._card_pending = StatCard(grade, "Robux pendentes", accent=ACCENT_PENDING)
        self._card_count = StatCard(grade, "Vendas", accent=ACCENT)
        self._card_average = StatCard(grade, "Média por venda", accent=INK_MUTED)
        self._card_highest = StatCard(grade, "Maior venda", accent=INK_MUTED)
        self._card_lowest = StatCard(grade, "Menor venda", accent=INK_MUTED)

        for indice, cartao in enumerate(
            (
                self._card_balance, self._card_pending, self._card_count,
                self._card_average, self._card_highest, self._card_lowest,
            )
        ):
            cartao.grid(
                row=indice // 3,
                column=indice % 3,
                sticky="nsew",
                padx=(0 if indice % 3 == 0 else 7, 0),
                pady=(0 if indice < 3 else 14, 0),
            )

        # --- Últimas vendas ----------------------------------------------
        recentes = ctk.CTkFrame(parent, corner_radius=14, fg_color=BG_SURFACE)
        recentes.grid(row=4, column=0, sticky="nsew", pady=(14, 0))
        recentes.grid_columnconfigure(0, weight=1)

        cabecalho = ctk.CTkFrame(recentes, fg_color="transparent")
        cabecalho.grid(row=0, column=0, sticky="ew", padx=20, pady=(14, 6))
        ctk.CTkLabel(
            cabecalho,
            text="ÚLTIMAS VENDAS",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=INK_MUTED,
        ).pack(side="left")
        ctk.CTkButton(
            cabecalho,
            text="ver todas  →",
            width=110,
            height=26,
            corner_radius=8,
            fg_color="transparent",
            hover_color=BG_HOVER,
            text_color=ACCENT,
            font=ctk.CTkFont(size=12),
            command=lambda: self._show_section("vendas"),
        ).pack(side="right")

        self._recent_rows: list[tuple[Any, Any, Any, Any]] = []
        lista = ctk.CTkFrame(recentes, fg_color="transparent")
        lista.grid(row=1, column=0, sticky="nsew", padx=20, pady=(0, 16))
        lista.grid_columnconfigure(1, weight=1)

        for indice in range(_RECENT_SALES):
            hora = ctk.CTkLabel(
                lista, text="", font=ctk.CTkFont(size=12), text_color=INK_MUTED, anchor="w"
            )
            hora.grid(row=indice, column=0, sticky="w", pady=3, padx=(0, 16))
            item = ctk.CTkLabel(
                lista, text="", font=ctk.CTkFont(size=12), text_color=INK_PRIMARY,
                anchor="w",
            )
            item.grid(row=indice, column=1, sticky="w", pady=3)
            tipo = ctk.CTkLabel(
                lista, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED,
                anchor="w", width=130,
            )
            tipo.grid(row=indice, column=2, sticky="w", pady=3, padx=(16, 16))
            robux = ctk.CTkLabel(
                lista, text="", font=ctk.CTkFont(size=12, weight="bold"),
                text_color=ACCENT_GOOD, anchor="e", width=110,
            )
            robux.grid(row=indice, column=3, sticky="e", pady=3)
            self._recent_rows.append((hora, item, tipo, robux))

        self._recent_empty = ctk.CTkLabel(
            lista,
            text="Nenhuma venda no período ainda.",
            font=ctk.CTkFont(size=12),
            text_color=INK_MUTED,
        )

    def _render_recent_sales(self, sales: Sequence[Sale]) -> None:
        """Preenche a lista curta do Início com as vendas mais recentes."""
        recentes = sorted(sales, key=lambda venda: venda.created_utc, reverse=True)
        tz_name = self._settings.timezone

        for indice, (hora, item, tipo, robux) in enumerate(self._recent_rows):
            if indice < len(recentes):
                venda = recentes[indice]
                hora.configure(text=format_time(venda.created_utc, tz_name)[:5])
                item.configure(text=venda.item_name[:44])
                tipo.configure(text=venda.item_type[:18])
                robux.configure(text=format_robux(venda.robux))
            else:
                for widget in (hora, item, tipo, robux):
                    widget.configure(text="")

        if recentes and self._recent_empty.winfo_ismapped():
            self._recent_empty.grid_forget()
        elif not recentes and not self._recent_empty.winfo_ismapped():
            self._recent_empty.grid(row=0, column=0, columnspan=4, sticky="w", pady=6)

    # -- Seções com sub-abas ------------------------------------------------

    def _build_sales_section(self, parent: Any) -> None:
        self._vendas_sub = SubTabs(
            parent,
            (("lista", "Lista"), ("ranking", "Ranking"), ("tipos", "Por tipo")),
            on_change=self._on_section_change,
        )
        self._vendas_sub.grid(row=0, column=0, sticky="nsew")
        self._build_sales_tab(self._vendas_sub.panels["lista"])
        self._build_ranking_tab(self._vendas_sub.panels["ranking"])
        self._build_types_tab(self._vendas_sub.panels["tipos"])

    def _build_charts_section(self, parent: Any) -> None:
        self._graficos_sub = SubTabs(
            parent,
            (("periodo", "Do dia"), ("dias", "Dia a dia"), ("mapa", "Mapa de calor")),
            on_change=self._on_section_change,
        )
        self._graficos_sub.grid(row=0, column=0, sticky="nsew")
        self._build_charts_tab(self._graficos_sub.panels["periodo"])
        self._build_trend_tab(self._graficos_sub.panels["dias"])
        self._build_heatmap_tab(self._graficos_sub.panels["mapa"])

    # -- Mapa de calor -----------------------------------------------------

    def _build_heatmap_tab(self, parent: Any) -> None:
        """Quando as vendas acontecem, empilhando várias semanas."""
        parent.grid_rowconfigure(1, weight=1)

        barra = ctk.CTkFrame(parent, fg_color="transparent")
        barra.grid(row=0, column=0, sticky="ew", pady=(0, 12))

        ctk.CTkLabel(
            barra, text="Período:", text_color=INK_SECONDARY, font=ctk.CTkFont(size=12)
        ).pack(side="left", padx=(0, 8))

        self._heatmap_period = ctk.StringVar(value=_HEATMAP_PERIODS[1])
        ctk.CTkSegmentedButton(
            barra,
            variable=self._heatmap_period,
            values=list(_HEATMAP_PERIODS),
            command=lambda _: self._reload_heatmap(),
            height=32,
            corner_radius=9,
            fg_color=BG_SURFACE,
            selected_color=ACCENT,
            selected_hover_color=ACCENT,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
        ).pack(side="left")

        ctk.CTkLabel(
            barra, text="Medida:", text_color=INK_SECONDARY, font=ctk.CTkFont(size=12)
        ).pack(side="left", padx=(20, 8))

        self._heatmap_metric = ctk.StringVar(value=_HEATMAP_METRICS[0])
        ctk.CTkSegmentedButton(
            barra,
            variable=self._heatmap_metric,
            values=list(_HEATMAP_METRICS),
            command=lambda _: self._reload_heatmap(),
            height=32,
            corner_radius=9,
            fg_color=BG_SURFACE,
            selected_color=ACCENT,
            selected_hover_color=ACCENT,
            unselected_color=BG_SURFACE,
            unselected_hover_color=BG_HOVER,
        ).pack(side="left")

        # Destaques em texto. O mapa mostra o padrão; a frase diz o que fazer
        # com ele — que é o motivo de alguém abrir esta aba.
        self._heatmap_insight = ctk.CTkLabel(
            parent,
            text="Juntando semanas…",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=INK_SECONDARY,
            anchor="w",
            justify="left",
        )
        self._heatmap_insight.grid(row=2, column=0, sticky="ew", pady=(12, 0))

        self._heatmap_parent = parent
        self._heatmap_placeholder = ctk.CTkLabel(
            parent, text="Carregando mapa de calor…", text_color=INK_MUTED
        )
        self._heatmap_placeholder.grid(row=1, column=0)

    def _ensure_heatmap(self) -> bool:
        """Cria o painel do mapa na primeira vez que a sub-aba é aberta."""
        if self._heatmap is not None:
            return True
        try:
            self._heatmap_placeholder.destroy()
            self._heatmap = HeatmapView(self._heatmap_parent, DARK_THEME)
            self._heatmap.grid(row=1, column=0, sticky="nsew")
            return True
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao criar o mapa de calor")
            return False

    def _reload_heatmap(self) -> None:
        """Recalcula a matriz e redesenha — só se a sub-aba estiver à vista."""
        if not self._is_visible("graficos", "mapa") or not self._ensure_heatmap():
            return
        try:
            dias = _HEATMAP_DAYS[self._heatmap_period.get()]
            por_robux = self._heatmap_metric.get() == _HEATMAP_METRICS[0]
            fim = now_utc()
            robux, vendas, _ = self._database.weekday_hour_matrix(
                fim - timedelta(days=dias),
                fim,
                self._settings.timezone,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
            matriz = robux if por_robux else vendas
            self._heatmap.update_chart(
                matriz,
                titulo=(
                    f"{'Robux' if por_robux else 'Vendas'} por dia da semana e hora"
                    f"  ·  média das últimas {dias // 7} semanas"
                ),
                unidade="Robux" if por_robux else "vendas",
            )
            self._render_heatmap_insight(matriz, dias, por_robux)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao montar o mapa de calor")

    def _render_heatmap_insight(
        self, matriz: Sequence[Sequence[float]], dias: int, por_robux: bool
    ) -> None:
        """Traduz o mapa em uma frase acionável."""
        destaques = heatmap_insights(matriz)
        if not destaques:
            self._heatmap_insight.configure(
                text=(
                    f"Ainda não há vendas suficientes nos últimos {dias} dias para "
                    "encontrar um padrão."
                ),
                text_color=INK_MUTED,
            )
            return

        melhor, pior = destaques["melhor"], destaques["pior"]
        dia = destaques["melhor_dia"]
        unidade = "Robux" if por_robux else "vendas"
        media = (
            f"  ·  média de {format_robux(round(melhor['robux']))} {unidade} nessa faixa"
        )
        self._heatmap_insight.configure(
            text=(
                f"Melhor faixa: {melhor['texto']} — {melhor['share']:.0f}% de tudo{media}.\n"
                f"Dia mais forte: {dia['nome']} ({dia['share']:.0f}% da semana).  "
                f"Faixa mais fraca: {pior['texto']} ({pior['share']:.1f}%)."
            ),
            text_color=INK_SECONDARY,
        )

    def _build_balances_section(self, parent: Any) -> None:
        self._saldos_sub = SubTabs(
            parent,
            (("grupos", "Por grupo"), ("comparar", "Comparar"), ("coletas", "Coletas")),
            on_change=self._on_section_change,
        )
        self._saldos_sub.grid(row=0, column=0, sticky="nsew")
        self._build_balances_tab(self._saldos_sub.panels["grupos"])
        self._build_breakdown_tab(self._saldos_sub.panels["comparar"])
        self._build_history_tab(self._saldos_sub.panels["coletas"])

    def _build_breakdown_tab(self, parent: Any) -> None:
        """Quanto cada grupo rendeu no período — a visão de conjunto.

        Esta é a única tela que **ignora** o filtro da barra lateral, de
        propósito: filtrar por um grupo aqui deixaria uma linha só, e a resposta
        que ela existe para dar ("qual dos meus grupos está puxando o resultado")
        depende de ver todos lado a lado.
        """
        parent.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 10))

        ctk.CTkLabel(
            bar, text="Período:", text_color=INK_SECONDARY, font=ctk.CTkFont(size=12)
        ).pack(side="left", padx=(0, 8))
        self._breakdown_period = ctk.StringVar(value=_BREAKDOWN_PERIODS[0])
        ctk.CTkSegmentedButton(
            bar,
            variable=self._breakdown_period,
            values=list(_BREAKDOWN_PERIODS),
            command=lambda _: self._reload_breakdown(),
        ).pack(side="left")

        self._breakdown_summary = ctk.CTkLabel(bar, text="", text_color=INK_MUTED)
        self._breakdown_summary.pack(side="left", padx=16)

        ctk.CTkLabel(
            bar,
            text="Duplo clique foca o grupo em todo o aplicativo.",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        ).pack(side="right")

        container = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=1, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._breakdown_tree = ttk.Treeview(
            container,
            columns=("source", "account", "robux", "money", "vendas", "medio",
                     "share", "antes", "var", "saldo"),
            show="headings",
            style="Robux.Treeview",
        )
        # Dez colunas somam largura depressa. Estes valores cabem numa janela de
        # 1280 px — abaixo disso o Tk encolhe as colunas em vez de cortar a
        # última, que é o comportamento que se quer aqui: melhor um nome
        # abreviado que uma coluna invisível.
        for key, title, width, anchor in (
            ("source", "Grupo / Usuário", 185, "w"),
            ("account", "Conta", 110, "w"),
            ("robux", "Robux", 105, "e"),
            ("money", "Valor", 105, "e"),
            ("vendas", "Vendas", 75, "e"),
            ("medio", "Preço médio", 100, "e"),
            ("share", "% do total", 85, "e"),
            ("antes", "Período anterior", 115, "e"),
            ("var", "Variação", 95, "e"),
            ("saldo", "Saldo atual", 105, "e"),
        ):
            self._breakdown_tree.heading(key, text=title)
            self._breakdown_tree.column(key, width=width, anchor=anchor)
        self._breakdown_tree.tag_configure("odd", background="#1f1f1e")
        self._breakdown_tree.tag_configure("alta", foreground=ACCENT_GOOD)
        self._breakdown_tree.tag_configure("queda", foreground=ACCENT_BAD)
        self._breakdown_tree.tag_configure("total", foreground=INK_MUTED)
        self._breakdown_tree.bind("<Double-1>", self._on_breakdown_double_click)
        self._breakdown_tree.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        self._breakdown_rows: list[dict[str, Any]] = []

    def _reload_breakdown(self) -> None:
        """Recalcula a comparação entre grupos do período escolhido."""
        if not hasattr(self, "_breakdown_tree"):
            return
        try:
            dias = _BREAKDOWN_DAYS[self._breakdown_period.get()]
            if dias == 0:  # "Período atual" — a mesma janela do resto da tela
                inicio, fim = self._settings.current_window()
                anterior = self._settings.previous_window()
            else:
                fim = now_utc()
                inicio = fim - timedelta(days=dias)
                anterior = (inicio - timedelta(days=dias), inicio)

            linhas = self._database.breakdown_by_source(
                inicio,
                fim,
                include_pending=self._settings.include_pending,
                previous=anterior,
            )
            saldos = {s.source_id: s for s in self._database.latest_balances()}
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao comparar os grupos")
            return

        self._breakdown_rows = linhas
        self._breakdown_tree.delete(*self._breakdown_tree.get_children())

        for indice, linha in enumerate(linhas):
            antes = linha["anterior"]
            variacao = linha["variacao"]
            if variacao is None:
                texto_var, marca = ("novo" if antes in (None, 0) else "—"), ""
            else:
                texto_var = f"{'▲' if variacao >= 0 else '▼'} {abs(variacao):.0f}%"
                marca = "alta" if variacao >= 0 else "queda"

            saldo = saldos.get(linha["source_id"])
            vendas = max(1, int(linha["vendas"]))
            self._breakdown_tree.insert(
                "",
                "end",
                values=(
                    linha["source_name"],
                    linha["account_label"] or "—",
                    format_robux(linha["robux"]),
                    self._settings.money_text(linha["robux"]) or "—",
                    linha["vendas"],
                    format_robux(round(linha["robux"] / vendas)),
                    f"{linha['share']:.1f}%",
                    format_robux(antes) if antes is not None else "—",
                    texto_var,
                    format_robux(saldo.robux) if saldo and saldo.ok else "—",
                ),
                tags=(marca,) if marca else (("odd",) if indice % 2 else ()),
            )

        total = sum(l["robux"] for l in linhas)
        vendas = sum(l["vendas"] for l in linhas)
        if linhas:
            self._breakdown_tree.insert(
                "",
                "end",
                values=(
                    "TODOS OS GRUPOS", "", format_robux(total),
                    self._settings.money_text(total) or "—", vendas,
                    format_robux(round(total / max(1, vendas))),
                    "100.0%", "", "", "",
                ),
                tags=("total",),
            )
        self._breakdown_summary.configure(
            text=(
                f"{len(linhas)} grupo(s) · {format_robux(total)} Robux · {vendas} vendas"
                if linhas
                else "Sem vendas neste período."
            )
        )

    def _on_breakdown_double_click(self, _event: Any = None) -> None:
        """Duplo clique numa linha põe aquele grupo em foco no aplicativo todo."""
        selecao = self._breakdown_tree.selection()
        if not selecao:
            return
        indice = self._breakdown_tree.index(selecao[0])
        if not (0 <= indice < len(self._breakdown_rows)):
            return  # a linha "TODOS OS GRUPOS" do rodapé

        alvo = int(self._breakdown_rows[indice]["source_id"])
        try:
            posicao = self._source_ids.index(alvo)
        except ValueError:
            return
        self._source_var.set(self._source_menu.cget("values")[posicao])
        self._on_source_change()

    def _build_ranking_tab(self, parent: Any) -> None:
        """Itens que mais renderam, com seletor de período independente."""
        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", pady=(12, 0))

        ctk.CTkLabel(
            bar, text="Período:", text_color=INK_SECONDARY, font=ctk.CTkFont(size=12)
        ).pack(side="left", padx=(0, 8))
        self._ranking_period = ctk.StringVar(value=_RANKING_PERIODS[0])
        ctk.CTkSegmentedButton(
            bar,
            variable=self._ranking_period,
            values=list(_RANKING_PERIODS),
            command=lambda _: self._reload_ranking(),
        ).pack(side="left")

        self._ranking_summary = ctk.CTkLabel(bar, text="", text_color=INK_MUTED)
        self._ranking_summary.pack(side="left", padx=16)

        ctk.CTkLabel(
            bar,
            text="Duplo clique abre o item.",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        ).pack(side="right")

        container = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=0, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._ranking_tree = ttk.Treeview(
            container,
            columns=("pos", "item", "type", "robux", "vendas", "medio", "origem", "link"),
            show="headings",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in (
            ("pos", "#", 50, "e"),
            ("item", "Item", 280, "w"),
            ("type", "Tipo", 130, "w"),
            ("robux", "Robux", 120, "e"),
            ("vendas", "Vendas", 90, "e"),
            ("medio", "Preço médio", 120, "e"),
            ("origem", "Origem", 170, "w"),
            ("link", "Link", 230, "w"),
        ):
            self._ranking_tree.heading(key, text=title)
            self._ranking_tree.column(key, width=width, anchor=anchor)
        self._ranking_tree.tag_configure("odd", background="#1f1f1e")
        self._ranking_tree.tag_configure("topo", foreground=ACCENT_GOOD)
        self._ranking_tree.bind("<Double-1>", self._on_ranking_double_click)
        self._ranking_tree.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        self._ranking_rows: list[dict[str, Any]] = []

    def _build_trend_tab(self, parent: Any) -> None:
        """Aba Comparativo: veredito, comparações, gráficos e histórico por dia."""
        parent.grid_rowconfigure(0, weight=0)
        parent.grid_rowconfigure(1, weight=0)
        parent.grid_rowconfigure(2, weight=3)
        parent.grid_rowconfigure(3, weight=2)

        # --- Veredito -------------------------------------------------
        faixa = ctk.CTkFrame(parent, fg_color=BG_ELEVATED, corner_radius=10)
        faixa.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        self._verdict_label = ctk.CTkLabel(
            faixa,
            text="Juntando histórico…",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=INK_PRIMARY,
            anchor="w",
        )
        self._verdict_label.pack(side="left", padx=16, pady=10)

        ctk.CTkButton(
            faixa,
            text="Exportar histórico diário",
            width=180,
            command=self._export_daily_history,
        ).pack(side="right", padx=(6, 12), pady=8)

        ctk.CTkButton(
            faixa,
            text="Recuperar dias anteriores",
            width=190,
            fg_color=BG_SURFACE,
            command=self._manual_backfill,
        ).pack(side="right", padx=6, pady=8)

        # Quantos dias o gráfico de barras mostra. Com poucos dias cabe o valor
        # escrito em cada barra; com muitos, a visão fica panorâmica.
        self._history_days = ctk.StringVar(value=_HISTORY_PERIODS[1])
        ctk.CTkSegmentedButton(
            faixa,
            variable=self._history_days,
            values=list(_HISTORY_PERIODS),
            command=lambda _: self._reload_trend(),
            width=260,
        ).pack(side="right", padx=6, pady=8)
        ctk.CTkLabel(faixa, text="Mostrar:", text_color=INK_SECONDARY).pack(
            side="right", padx=(12, 4)
        )

        # --- Blocos de comparação -------------------------------------
        blocos = ctk.CTkFrame(parent, fg_color="transparent")
        blocos.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 6))

        self._comparison_blocks: dict[str, tuple[Any, Any, Any]] = {}
        for coluna, (chave, titulo) in enumerate(
            (("hoje", "Hoje vs ontem"), ("semana", "7 dias vs 7 anteriores"),
             ("mes", "30 dias vs 30 anteriores"))
        ):
            blocos.grid_columnconfigure(coluna, weight=1)
            cartao = ctk.CTkFrame(blocos, fg_color=BG_SURFACE, corner_radius=10)
            cartao.grid(row=0, column=coluna, padx=5, sticky="nsew")

            ctk.CTkLabel(
                cartao,
                text=titulo.upper(),
                font=ctk.CTkFont(size=10, weight="bold"),
                text_color=INK_MUTED,
            ).pack(anchor="w", padx=14, pady=(10, 0))
            valor = ctk.CTkLabel(
                cartao, text="—", font=ctk.CTkFont(size=22, weight="bold"),
                text_color=INK_PRIMARY,
            )
            valor.pack(anchor="w", padx=14)
            variacao = ctk.CTkLabel(
                cartao, text="", font=ctk.CTkFont(size=12, weight="bold"),
                text_color=INK_SECONDARY,
            )
            variacao.pack(anchor="w", padx=14)
            detalhe = ctk.CTkLabel(
                cartao, text="", font=ctk.CTkFont(size=11), text_color=INK_MUTED
            )
            detalhe.pack(anchor="w", padx=14, pady=(0, 10))
            self._comparison_blocks[chave] = (valor, variacao, detalhe)

        # --- Gráficos (sob demanda) -----------------------------------
        self._trend_parent = parent
        self._trend_placeholder = ctk.CTkLabel(
            parent, text="Carregando gráficos…", text_color=INK_MUTED
        )
        self._trend_placeholder.grid(row=2, column=0)

        # --- Histórico por dia ----------------------------------------
        tabela = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=10)
        tabela.grid(row=3, column=0, sticky="nsew", padx=12, pady=(6, 12))
        tabela.grid_rowconfigure(0, weight=1)
        tabela.grid_columnconfigure(0, weight=1)

        self._days_tree = ttk.Treeview(
            tabela,
            columns=(
                "dia", "robux", "dinheiro", "variacao", "vendas",
                "media", "maior", "tipo", "saldo",
            ),
            show="headings",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in (
            ("dia", "Dia", 150, "w"),
            ("robux", "Robux", 120, "e"),
            ("dinheiro", "Em dinheiro", 120, "e"),
            ("variacao", "vs dia anterior", 130, "e"),
            ("vendas", "Vendas", 90, "e"),
            ("media", "Média/venda", 110, "e"),
            ("maior", "Maior venda", 110, "e"),
            ("tipo", "Tipo que mais rendeu", 180, "w"),
            ("saldo", "Saldo no fim", 120, "e"),
        ):
            self._days_tree.heading(key, text=title)
            self._days_tree.column(key, width=width, anchor=anchor)
        self._days_tree.tag_configure("alta", foreground=ACCENT_GOOD)
        self._days_tree.tag_configure("queda", foreground=ACCENT_BAD)
        self._days_tree.tag_configure("hoje", foreground=ACCENT)
        self._days_tree.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)

        barra = ttk.Scrollbar(tabela, orient="vertical", command=self._days_tree.yview)
        self._days_tree.configure(yscrollcommand=barra.set)
        barra.grid(row=0, column=1, sticky="ns", pady=8)

    def _build_balances_tab(self, parent: Any) -> None:
        """Saldo atual de cada grupo/conta, com o total somado no rodapé."""
        container = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=0, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._balances_tree = ttk.Treeview(
            container,
            columns=(
                "account",
                "source",
                "balance",
                "pending",
                "total",
                "share",
                "updated",
                "status",
            ),
            show="headings",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in (
            ("account", "Conta", 150, "w"),
            ("source", "Grupo / Usuário", 220, "w"),
            ("balance", "Disponível", 130, "e"),
            ("pending", "Pendente", 130, "e"),
            ("total", "Total a receber", 150, "e"),
            ("share", "% do total", 100, "e"),
            ("updated", "Atualizado", 150, "w"),
            ("status", "Situação", 230, "w"),
        ):
            self._balances_tree.heading(key, text=title)
            self._balances_tree.column(key, width=width, anchor=anchor)
        self._balances_tree.tag_configure("erro", foreground=ACCENT_WARN)
        self._balances_tree.tag_configure("odd", background="#1f1f1e")
        self._balances_tree.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        footer = ctk.CTkFrame(parent, fg_color="transparent")
        footer.grid(row=1, column=0, sticky="ew", pady=(12, 0))

        self._balance_total_label = ctk.CTkLabel(
            footer,
            text="Saldo total: —",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=ACCENT_GOOD,
        )
        self._balance_total_label.pack(side="left")

        ctk.CTkLabel(
            footer,
            text=(
                "  'Disponível' é o que já dá para gastar ou sacar; 'Pendente' são as "
                "vendas que o Roblox ainda segura por alguns dias antes de liberar."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        ).pack(side="left")

    def _build_sales_tab(self, parent: Any) -> None:
        parent.grid_rowconfigure(0, weight=1)
        self._table = SalesTable(parent, self._settings.timezone)
        self._table.grid(row=0, column=0, sticky="nsew")

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", pady=(12, 0))

        ctk.CTkLabel(
            bar,
            text="Duplo clique numa linha abre o link do item.",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        ).pack(side="left")

        for text, command in (
            ("Exportar CSV", lambda: self._export("csv")),
            ("Exportar Excel", lambda: self._export("xlsx")),
            ("Exportar JSON", lambda: self._export("json")),
        ):
            ctk.CTkButton(
                bar, text=text, width=130, height=34, corner_radius=9,
                fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=command,
            ).pack(side="right", padx=4)

    def _build_charts_tab(self, parent: Any) -> None:
        """Prepara a aba, mas **não** cria os gráficos ainda.

        Instanciar ``ChartsView`` puxa o matplotlib inteiro (centenas de
        milissegundos) e desenha quatro figuras. Fazer isso na abertura atrasa
        a janela para todo mundo, inclusive para quem nunca abre esta aba. Os
        gráficos nascem no primeiro clique — ver :meth:`_on_section_change`.
        """
        self._charts_parent = parent
        self._charts_placeholder = ctk.CTkLabel(
            parent, text="Carregando gráficos…", text_color=INK_MUTED
        )
        self._charts_placeholder.grid(row=0, column=0)

        ctk.CTkButton(
            parent,
            text="Salvar gráficos em PNG",
            width=200,
            height=34,
            corner_radius=9,
            fg_color=BG_ELEVATED,
            hover_color=BG_HOVER,
            command=self._export_charts,
        ).grid(row=1, column=0, sticky="e", pady=(12, 0))

    def _ensure_charts(self) -> bool:
        """Cria o painel de gráficos na primeira vez que a aba é aberta."""
        if self._charts is not None:
            return True
        try:
            self._charts_placeholder.destroy()
            self._charts = ChartsView(self._charts_parent, DARK_THEME)
            self._charts.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
            return True
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao criar o painel de gráficos")
            return False

    def _ensure_trend(self) -> bool:
        """Cria o painel de tendência na primeira vez que a aba é aberta."""
        if self._trend is not None:
            return True
        try:
            self._trend_placeholder.destroy()
            self._trend = TrendView(self._trend_parent, DARK_THEME)
            self._trend.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
            return True
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao criar o painel de tendência")
            return False

    def _flush_chart_data(self) -> None:
        """Desenha os gráficos do período com os dados pendentes, se houver."""
        if self._charts is None or self._chart_data is None:
            return
        vendas, inicio, fim, fuso, ontem, media = self._chart_data
        self._charts.update_charts(vendas, inicio, fim, fuso, ontem, media)
        self._chart_data = None

    def _flush_trend_data(self) -> None:
        """Desenha os gráficos de tendência com os dados pendentes, se houver."""
        if self._trend is None or self._trend_data is None:
            return
        diario, serie, fuso = self._trend_data
        self._trend.update_charts(diario, serie, fuso)
        self._trend_data = None

    def _queue_charts(
        self, sales: Sequence[Sale], inicio: datetime, fim: datetime
    ) -> None:
        """Guarda os dados dos gráficos; desenha só se a aba estiver à vista.

        Junto com as vendas do período vão as séries de comparação: o dia
        anterior **inteiro** (para se ver também como ele terminou) e o ritmo
        médio dos últimos dias.
        """
        tz_name = self._settings.timezone
        try:
            horas = max(1, int((fim - inicio).total_seconds() // 3600) + 1)
            ontem = self._database.hourly_series(
                inicio - timedelta(days=1),
                inicio,
                tz_name,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
            media = self._database.average_hourly_profile(
                inicio,
                days=7,
                tz_name=tz_name,
                include_pending=self._settings.include_pending,
                hours=max(horas, len(ontem)),
                source_id=self._settings.focus,
            )
        except Exception:  # noqa: BLE001 - comparação é extra, nunca essencial
            _LOGGER.exception("Falha ao montar as séries de comparação")
            ontem, media = [], []

        self._chart_data = (list(sales), inicio, fim, tz_name, ontem, media)
        try:
            if self._is_visible("graficos", "periodo") and self._ensure_charts():
                self._flush_chart_data()
        except Exception:  # noqa: BLE001 # pragma: no cover
            pass

    def _build_types_tab(self, parent: Any) -> None:
        container = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=0, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._types_tree = ttk.Treeview(
            container,
            columns=("type", "robux", "sales", "share", "average"),
            show="headings",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in (
            ("type", "Tipo", 240, "w"),
            ("robux", "Robux", 150, "e"),
            ("sales", "Vendas", 110, "e"),
            ("share", "Participação", 130, "e"),
            ("average", "Média/venda", 140, "e"),
        ):
            self._types_tree.heading(key, text=title)
            self._types_tree.column(key, width=width, anchor=anchor)
        self._types_tree.tag_configure("odd", background="#1f1f1e")
        self._types_tree.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

    def _build_history_tab(self, parent: Any) -> None:
        container = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        container.grid(row=0, column=0, sticky="nsew")
        container.grid_rowconfigure(0, weight=1)
        container.grid_columnconfigure(0, weight=1)

        self._history_tree = ttk.Treeview(
            container,
            columns=("when", "window", "found", "new", "robux", "duration", "status"),
            show="headings",
            style="Robux.Treeview",
        )
        for key, title, width, anchor in (
            ("when", "Coleta", 160, "w"),
            ("window", "Janela analisada", 300, "w"),
            ("found", "Vendas", 90, "e"),
            ("new", "Novas", 90, "e"),
            ("robux", "Robux", 120, "e"),
            ("duration", "Duração", 100, "e"),
            ("status", "Status", 240, "w"),
        ):
            self._history_tree.heading(key, text=title)
            self._history_tree.column(key, width=width, anchor=anchor)
        self._history_tree.tag_configure("odd", background="#1f1f1e")
        self._history_tree.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)

        ctk.CTkButton(
            parent, text="Recarregar histórico", width=180, height=34, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=self._reload_history,
        ).grid(row=1, column=0, sticky="e", pady=(12, 0))

    # -- Aba de configurações --------------------------------------------

    def _build_settings_tab(self, parent: Any) -> None:
        """Ajustes: blocos empilhados, com os botões de ação sempre à vista.

        A barra de ações fica **fora** da área rolável de propósito: com seis
        blocos, "Salvar configurações" desaparecia no fim da rolagem e dava
        para mexer em tudo e sair sem salvar.
        """
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.grid(row=0, column=0, sticky="nsew")
        scroll.grid_columnconfigure(0, weight=1)

        self._build_accounts_section(scroll)
        self._build_general_section(scroll)
        self._build_web_section(scroll)
        self._build_alerts_section(scroll)
        self._build_report_section(scroll)
        self._build_money_section(scroll)
        self._build_diagnostics_section(scroll)
        self._build_paths_section(scroll)

        actions = ctk.CTkFrame(parent, fg_color="transparent")
        actions.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        ctk.CTkButton(
            actions,
            text="Salvar configurações",
            width=200,
            height=38,
            corner_radius=10,
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._save_settings,
        ).pack(side="right", padx=(6, 0))
        ctk.CTkButton(
            actions,
            text="Testar todas as contas",
            width=190,
            height=38,
            corner_radius=10,
            fg_color=BG_ELEVATED,
            hover_color=BG_HOVER,
            command=self._test_all_connections,
        ).pack(side="right", padx=6)

    @staticmethod
    def _section(parent: Any, title: str) -> ctk.CTkFrame:
        """Cria um bloco de configurações com título."""
        frame = ctk.CTkFrame(parent, fg_color=BG_SURFACE, corner_radius=14)
        frame.pack(fill="x", padx=4, pady=(0, 14))
        frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            frame,
            text=title,
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=INK_PRIMARY,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=18, pady=(16, 10))
        return frame

    def _build_accounts_section(self, parent: Any) -> None:
        """Gerenciador de contas: cada cookie vira um cartão independente."""
        frame = self._section(parent, "Contas monitoradas (um cookie por conta)")

        ctk.CTkLabel(
            frame,
            text=(
                "Adicione quantas contas quiser: cada uma tem o seu próprio cookie e os "
                "seus próprios grupos, e todas são coletadas juntas na mesma atualização. "
                "Os cookies ficam apenas no seu computador "
                "(~/.robux_monitor/config.json, permissão 600) — nunca compartilhe esses valores."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        ctk.CTkButton(
            frame, text="+ Adicionar conta", width=190, command=self._add_account
        ).grid(row=2, column=2, sticky="e", padx=16, pady=(0, 8))

        self._accounts_container = ctk.CTkFrame(frame, fg_color="transparent")
        self._accounts_container.grid(
            row=3, column=0, columnspan=3, sticky="ew", padx=10, pady=(0, 12)
        )
        self._accounts_container.grid_columnconfigure(0, weight=1)

        self._account_cards: list[AccountCard] = []
        self._render_account_cards()

    def _render_account_cards(self) -> None:
        """Recria os cartões de conta a partir da configuração atual."""
        for card in self._account_cards:
            card.destroy()
        self._account_cards.clear()

        if not self._settings.accounts:
            placeholder = ctk.CTkLabel(
                self._accounts_container,
                text="Nenhuma conta cadastrada. Clique em '+ Adicionar conta'.",
                text_color=INK_MUTED,
            )
            placeholder.grid(row=0, column=0, sticky="w", padx=16, pady=16)
            self._accounts_placeholder = placeholder
            return

        if getattr(self, "_accounts_placeholder", None) is not None:
            self._accounts_placeholder.destroy()
            self._accounts_placeholder = None

        for index, account in enumerate(self._settings.accounts):
            card = AccountCard(
                self._accounts_container,
                account,
                on_test=self._test_connection,
                on_import=self._import_cookie,
                on_load_groups=self._load_groups,
                on_remove=self._remove_account,
            )
            card.grid(row=index, column=0, sticky="ew", padx=4, pady=6)
            self._account_cards.append(card)

    def _card_for(self, account_id: str) -> AccountCard | None:
        """Cartão correspondente a uma conta, se ainda estiver na tela."""
        return next(
            (card for card in self._account_cards if card.account.account_id == account_id),
            None,
        )

    def _build_general_section(self, parent: Any) -> None:
        frame = self._section(parent, "Período contabilizado")

        ctk.CTkLabel(frame, text="Modo de contagem:", text_color=INK_SECONDARY).grid(
            row=1, column=0, sticky="w", padx=16, pady=6
        )
        self._mode_var = ctk.StringVar(value=_MODE_TO_LABEL[self._settings.window_mode])
        ctk.CTkSegmentedButton(
            frame,
            variable=self._mode_var,
            values=list(_MODE_LABELS),
            command=lambda _: self._on_mode_change(),
            width=380,
        ).grid(row=1, column=1, columnspan=2, sticky="w", pady=6)

        ctk.CTkLabel(frame, text="Zera às (HH:MM):", text_color=INK_SECONDARY).grid(
            row=2, column=0, sticky="w", padx=16, pady=6
        )
        self._reset_time_var = ctk.StringVar(value=self._settings.daily_reset_time)
        self._reset_time_entry = ctk.CTkEntry(
            frame, textvariable=self._reset_time_var, width=110
        )
        self._reset_time_entry.grid(row=2, column=1, sticky="w", pady=6)

        ctk.CTkLabel(frame, text="Janela rolante (horas):", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._window_var = ctk.StringVar(value=str(self._settings.window_hours))
        self._window_entry = ctk.CTkEntry(frame, textvariable=self._window_var, width=110)
        self._window_entry.grid(row=3, column=1, sticky="w", pady=6)

        self._mode_hint = ctk.CTkLabel(
            frame,
            text="",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=900,
            justify="left",
        )
        self._mode_hint.grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 10))
        self._on_mode_change()

        frame = self._section(parent, "Coleta e exibição")

        ctk.CTkLabel(frame, text="Intervalo de atualização (min):", text_color=INK_SECONDARY).grid(
            row=1, column=0, sticky="w", padx=16, pady=6
        )
        self._interval_var = ctk.StringVar(value=str(self._settings.refresh_interval_minutes))
        ctk.CTkEntry(frame, textvariable=self._interval_var, width=110).grid(
            row=1, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(frame, text="Fuso horário:", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._timezone_var = ctk.StringVar(value=self._settings.timezone)
        ctk.CTkComboBox(
            frame, variable=self._timezone_var, values=list(_TIMEZONES), width=240
        ).grid(row=3, column=1, sticky="w", pady=6)

        self._auto_var = ctk.BooleanVar(value=self._settings.auto_refresh_enabled)
        ctk.CTkSwitch(
            frame,
            text="Atualização automática",
            variable=self._auto_var,
            text_color=INK_SECONDARY,
        ).grid(row=4, column=0, sticky="w", padx=16, pady=6)

        self._pending_setting_var = ctk.BooleanVar(value=self._settings.include_pending)
        ctk.CTkSwitch(
            frame,
            text="Incluir vendas pendentes",
            variable=self._pending_setting_var,
            text_color=INK_SECONDARY,
        ).grid(row=4, column=1, sticky="w", pady=6)

        self._enrich_var = ctk.BooleanVar(value=self._settings.enrich_asset_types)
        ctk.CTkSwitch(
            frame,
            text="Identificar tipo real do item (UGC, camisa…)",
            variable=self._enrich_var,
            text_color=INK_SECONDARY,
        ).grid(row=5, column=0, sticky="w", padx=16, pady=6)

        self._playwright_var = ctk.BooleanVar(value=self._settings.use_playwright_fallback)
        ctk.CTkSwitch(
            frame,
            text="Usar Playwright se a API falhar",
            variable=self._playwright_var,
            text_color=INK_SECONDARY,
        ).grid(row=5, column=1, sticky="w", pady=6)

        self._balance_var = ctk.BooleanVar(value=self._settings.fetch_balances)
        ctk.CTkSwitch(
            frame,
            text="Consultar o saldo atual dos grupos",
            variable=self._balance_var,
            text_color=INK_SECONDARY,
        ).grid(row=6, column=0, sticky="w", padx=16, pady=6)

        self._incremental_var = ctk.BooleanVar(value=self._settings.incremental_collection)
        ctk.CTkSwitch(
            frame,
            text="Coleta incremental (recomendado)",
            variable=self._incremental_var,
            text_color=INK_SECONDARY,
        ).grid(row=6, column=1, sticky="w", pady=6)

        ctk.CTkLabel(
            frame,
            text=(
                "Com a coleta incremental, cada atualização busca apenas as vendas novas "
                "em vez de repaginar o período inteiro — o que reduz drasticamente o número "
                "de requisições e o risco de rate limit. Uma varredura completa acontece "
                "periodicamente para reconciliar mudanças em vendas antigas."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=7, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 14))

    def _build_alerts_section(self, parent: Any) -> None:
        """Regras de alerta, canais de envio e opções de janela/bandeja."""
        frame = self._section(parent, "Alertas")

        ctk.CTkLabel(
            frame,
            text=(
                "Deixe zerado para desligar cada regra. Os avisos são enviados uma única "
                "vez por evento — a mesma venda nunca gera dois alertas."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        ctk.CTkLabel(frame, text="Avisar em venda acima de:", text_color=INK_SECONDARY).grid(
            row=2, column=0, sticky="w", padx=16, pady=6
        )
        self._alert_sale_var = ctk.StringVar(value=str(self._settings.alert_sale_threshold))
        ctk.CTkEntry(frame, textvariable=self._alert_sale_var, width=120).grid(
            row=2, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(frame, text="Meta de Robux do período:", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._goal_var = ctk.StringVar(value=str(self._settings.daily_goal_robux))
        ctk.CTkEntry(frame, textvariable=self._goal_var, width=120).grid(
            row=3, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(frame, text="Aviso de liberação a partir de:", text_color=INK_SECONDARY).grid(
            row=4, column=0, sticky="w", padx=16, pady=6
        )
        self._released_var = ctk.StringVar(value=str(self._settings.alert_released_threshold))
        ctk.CTkEntry(frame, textvariable=self._released_var, width=120).grid(
            row=4, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(frame, text="Webhook do Discord:", text_color=INK_SECONDARY).grid(
            row=5, column=0, sticky="w", padx=16, pady=6
        )
        self._webhook_var = ctk.StringVar(value=self._settings.discord_webhook_url)
        ctk.CTkEntry(
            frame,
            textvariable=self._webhook_var,
            placeholder_text="https://discord.com/api/webhooks/…",
        ).grid(row=5, column=1, sticky="ew", padx=(0, 8), pady=6)
        ctk.CTkButton(
            frame, text="Testar alerta", width=130, command=self._test_alert
        ).grid(row=5, column=2, padx=(0, 16), pady=6)

        self._desktop_notif_var = ctk.BooleanVar(value=self._settings.desktop_notifications)
        ctk.CTkSwitch(
            frame,
            text="Notificação na área de trabalho",
            variable=self._desktop_notif_var,
            text_color=INK_SECONDARY,
        ).grid(row=6, column=0, sticky="w", padx=16, pady=6)

        self._alert_released_var = ctk.BooleanVar(value=self._settings.alert_pending_released)
        ctk.CTkSwitch(
            frame,
            text="Avisar quando o Roblox liberar pendentes",
            variable=self._alert_released_var,
            text_color=INK_SECONDARY,
        ).grid(row=6, column=1, sticky="w", pady=6)

        self._alert_session_var = ctk.BooleanVar(value=self._settings.alert_session_errors)
        ctk.CTkSwitch(
            frame,
            text="Avisar quando um cookie expirar",
            variable=self._alert_session_var,
            text_color=INK_SECONDARY,
        ).grid(row=7, column=0, sticky="w", padx=16, pady=6)

        self._tray_var = ctk.BooleanVar(value=self._settings.minimize_to_tray)
        ctk.CTkSwitch(
            frame,
            text="Ao fechar, minimizar para a bandeja",
            variable=self._tray_var,
            text_color=INK_SECONDARY,
        ).grid(row=7, column=1, sticky="w", pady=6)

        # -- Queda anômala ------------------------------------------------
        self._alert_drop_var = ctk.BooleanVar(value=self._settings.alert_drop_enabled)
        ctk.CTkSwitch(
            frame,
            text="Avisar quando o dia estiver fraco",
            variable=self._alert_drop_var,
            text_color=INK_SECONDARY,
        ).grid(row=8, column=0, sticky="w", padx=16, pady=(12, 4))

        linha_queda = ctk.CTkFrame(frame, fg_color="transparent")
        linha_queda.grid(row=8, column=1, columnspan=2, sticky="w", pady=(12, 4))
        ctk.CTkLabel(linha_queda, text="a partir de", text_color=INK_SECONDARY).pack(
            side="left"
        )
        self._drop_percent_var = ctk.StringVar(value=str(self._settings.alert_drop_percent))
        ctk.CTkEntry(linha_queda, textvariable=self._drop_percent_var, width=60).pack(
            side="left", padx=6
        )
        ctk.CTkLabel(
            linha_queda, text="% abaixo da média, depois de", text_color=INK_SECONDARY
        ).pack(side="left")
        self._drop_hours_var = ctk.StringVar(value=str(self._settings.alert_drop_min_hours))
        ctk.CTkEntry(linha_queda, textvariable=self._drop_hours_var, width=50).pack(
            side="left", padx=6
        )
        ctk.CTkLabel(linha_queda, text="h de dia", text_color=INK_SECONDARY).pack(side="left")

        ctk.CTkLabel(
            frame,
            text=(
                "Este é o único aviso sobre algo que NÃO aconteceu: ele compara o "
                "acumulado de hoje com o que os últimos "
                f"{self._settings.alert_drop_baseline_days} dias renderam até a mesma "
                "hora. Serve para perceber item despublicado, jogo fora do ar ou uma "
                "conta que parou de coletar — situações em que o app continua "
                "mostrando números, só que menores."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=9, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

        # -- Item que parou de vender -------------------------------------
        self._alert_stalled_var = ctk.BooleanVar(value=self._settings.alert_stalled_items)
        ctk.CTkSwitch(
            frame,
            text="Avisar quando um item parar de vender",
            variable=self._alert_stalled_var,
            text_color=INK_SECONDARY,
        ).grid(row=10, column=0, sticky="w", padx=16, pady=(0, 4))

        linha_item = ctk.CTkFrame(frame, fg_color="transparent")
        linha_item.grid(row=10, column=1, columnspan=2, sticky="w", pady=(0, 4))
        ctk.CTkLabel(linha_item, text="depois de", text_color=INK_SECONDARY).pack(side="left")
        self._stalled_days_var = ctk.StringVar(value=str(self._settings.alert_stalled_days))
        ctk.CTkEntry(linha_item, textvariable=self._stalled_days_var, width=50).pack(
            side="left", padx=6
        )
        ctk.CTkLabel(
            linha_item, text="dias em silêncio", text_color=INK_SECONDARY
        ).pack(side="left")

        ctk.CTkLabel(
            frame,
            text=(
                "O aviso de dia fraco enxerga o total; este enxerga um item. Com dez "
                "itens vendendo, um deles sair do ar mal mexe no total do dia e passa "
                "despercebido — mas é receita indo embora todo dia até alguém notar. "
                "Só entram itens que vendiam com regularidade antes de parar."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=11, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 12))

        self._encrypt_var = ctk.BooleanVar(value=self._settings.encrypt_cookies)
        ctk.CTkSwitch(
            frame,
            text="Criptografar os cookies em disco",
            variable=self._encrypt_var,
            text_color=INK_SECONDARY,
        ).grid(row=12, column=0, sticky="w", padx=16, pady=(0, 6))

        ctk.CTkLabel(
            frame,
            text=crypto.describe(),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=13, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 14))

    def _build_web_section(self, parent: Any) -> None:
        """Painel no navegador e no celular."""
        frame = self._section(parent, "Site (ver do celular)")

        ctk.CTkLabel(
            frame,
            text=(
                "Publica o mesmo painel numa página web. Sem o túnel, o endereço só "
                "funciona na sua rede (celular no mesmo Wi-Fi). Com o túnel ligado, a "
                "Cloudflare cria um endereço https que abre de qualquer lugar, sem "
                "mexer no roteador — e ele muda toda vez que o site sobe. "
                "O site fica no ar enquanto este computador estiver ligado."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        self._web_var = ctk.BooleanVar(value=self._settings.web_enabled)
        ctk.CTkSwitch(
            frame,
            text="Ligar o site",
            variable=self._web_var,
            command=self._on_web_toggle,
            text_color=INK_SECONDARY,
        ).grid(row=2, column=0, sticky="w", padx=16, pady=6)

        self._tunnel_var = ctk.BooleanVar(value=self._settings.web_tunnel)
        ctk.CTkSwitch(
            frame,
            text="Abrir para a internet (túnel Cloudflare)",
            variable=self._tunnel_var,
            command=self._on_web_toggle,
            text_color=INK_SECONDARY,
        ).grid(row=2, column=1, sticky="w", pady=6)

        ctk.CTkLabel(frame, text="Senha do site:", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._web_pass_var = ctk.StringVar(value=self._settings.web_password)
        self._web_pass_entry = ctk.CTkEntry(
            frame, textvariable=self._web_pass_var, show="•",
            placeholder_text="obrigatória — o site mostra o seu faturamento",
        )
        self._web_pass_entry.grid(row=3, column=1, sticky="ew", padx=(0, 8), pady=6)
        ctk.CTkButton(
            frame, text="Mostrar", width=110, fg_color=BG_ELEVATED,
            hover_color=BG_HOVER, command=self._toggle_web_password,
        ).grid(row=3, column=2, padx=(0, 16), pady=6)

        ctk.CTkLabel(frame, text="Porta:", text_color=INK_SECONDARY).grid(
            row=4, column=0, sticky="w", padx=16, pady=6
        )
        self._web_port_var = ctk.StringVar(value=str(self._settings.web_port))
        ctk.CTkEntry(frame, textvariable=self._web_port_var, width=110).grid(
            row=4, column=1, sticky="w", pady=6
        )

        self._web_status = ctk.CTkLabel(
            frame,
            text="",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=12),
            wraplength=700,
            justify="left",
            anchor="w",
        )
        self._web_status.grid(row=5, column=0, columnspan=2, sticky="ew", padx=16, pady=(8, 4))

        botoes = ctk.CTkFrame(frame, fg_color="transparent")
        botoes.grid(row=6, column=0, columnspan=3, sticky="w", padx=16, pady=(4, 16))
        self._web_copy_button = ctk.CTkButton(
            botoes, text="Copiar link", width=140, height=32, corner_radius=9,
            state="disabled", command=self._copy_web_url,
        )
        self._web_copy_button.pack(side="left", padx=(0, 8))
        self._web_qr_button = ctk.CTkButton(
            botoes, text="Mostrar QR Code", width=160, height=32, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, state="disabled",
            command=self._show_web_qr,
        )
        self._web_qr_button.pack(side="left", padx=8)
        ctk.CTkButton(
            botoes, text="Abrir no navegador", width=170, height=32, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=self._open_web,
        ).pack(side="left", padx=8)

        self._refresh_web_status()

    def _toggle_web_password(self) -> None:
        mostrando = self._web_pass_entry.cget("show") == ""
        self._web_pass_entry.configure(show="•" if mostrando else "")

    def _on_web_toggle(self) -> None:
        """Liga/desliga o site sem exigir "Salvar configurações"."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)
        self._apply_web_state()

    def _apply_web_state(self) -> None:
        """Sobe ou derruba servidor e túnel conforme a configuração atual."""
        from .tunnel import INSTRUCOES, CloudflareTunnel
        from .web import WebServer

        quer_site = self._settings.web_enabled
        quer_tunel = quer_site and self._settings.web_tunnel

        # -- Servidor -----------------------------------------------------
        precisa_recriar = self._web_server is not None and (
            self._web_server.port != self._settings.web_port
        )
        if (not quer_site or precisa_recriar) and self._web_server is not None:
            self._stop_tunnel()
            self._web_server.stop()
            self._web_server = None

        if quer_site and self._web_server is None:
            try:
                self._web_server = WebServer(
                    self._settings,
                    self._database,
                    host=self._settings.web_host,
                    port=self._settings.web_port,
                )
                self._web_server.start()
            except (OSError, ValueError) as exc:
                self._web_server = None
                self._web_var.set(False)
                self._settings.web_enabled = False
                messagebox.showerror(
                    APP_NAME,
                    f"Não consegui subir o site:\n\n{exc}\n\n"
                    "Se a porta estiver em uso, troque para 8080 e tente de novo.",
                )
                self._refresh_web_status()
                return

        # -- Túnel --------------------------------------------------------
        if not quer_tunel:
            self._stop_tunnel()
        elif self._web_tunnel is None and self._web_server is not None:
            # `on_url` cobre o caso do endereço demorar mais que a espera
            # inicial: a leitura da saída continua, e quando ele aparecer a
            # tela se atualiza sozinha, sem religar nada.
            tunel = CloudflareTunnel(
                self._web_server.port,
                on_url=lambda url: self._queue.put(_Message("tunel", url)),
            )
            if not tunel.disponivel:
                self._tunnel_var.set(False)
                self._settings.web_tunnel = False
                messagebox.showinfo(APP_NAME, INSTRUCOES)
            else:
                self._web_tunnel = tunel
                self._set_status("Abrindo o endereço público…", INK_MUTED)

                def worker() -> None:
                    url = tunel.start()
                    self._queue.put(_Message("tunel", url or tunel.erro))

                threading.Thread(target=worker, name="tunel", daemon=True).start()

        self._refresh_web_status()

    def _on_tunnel_error(self, detalhe: str) -> None:
        """Mostra por que o túnel não subiu, com a saída do cloudflared."""
        self._set_status("O túnel não subiu — veja os detalhes.", ACCENT_WARN)
        messagebox.showwarning(
            APP_NAME,
            "Não consegui abrir o endereço público.\n\n"
            f"{detalhe}\n\n"
            "O site continua funcionando na sua rede — o endereço local está "
            "em Ajustes → Site.",
        )

    def _stop_tunnel(self) -> None:
        if self._web_tunnel is not None:
            self._web_tunnel.stop()
            self._web_tunnel = None

    def _refresh_web_status(self) -> None:
        """Reescreve o texto de estado e habilita os botões conforme o caso."""
        if getattr(self, "_web_status", None) is None:
            return

        if self._web_server is None:
            self._web_status.configure(
                text="O site está desligado.", text_color=INK_MUTED
            )
            self._web_copy_button.configure(state="disabled")
            self._web_qr_button.configure(state="disabled")
            return

        linhas = [
            f"Neste computador:  {self._web_server.local_url}",
            f"Na sua rede:  {self._web_server.lan_url()}",
        ]
        cor = ACCENT_GOOD
        if self._settings.web_tunnel:
            if self._web_tunnel is not None and self._web_tunnel.url:
                linhas.append(f"De qualquer lugar:  {self._web_tunnel.url}")
            elif self._web_tunnel is not None and self._web_tunnel.erro:
                linhas.append(f"Túnel: {self._web_tunnel.erro}")
                cor = ACCENT_WARN
            else:
                linhas.append("De qualquer lugar:  abrindo o túnel…")
                cor = INK_SECONDARY
        self._web_status.configure(text="\n".join(linhas), text_color=cor)

        tem_link = bool(self.web_url)
        self._web_copy_button.configure(state="normal" if tem_link else "disabled")
        self._web_qr_button.configure(state="normal" if tem_link else "disabled")

    @property
    def web_url(self) -> str:
        """O melhor endereço disponível: o público, se houver; senão o da rede."""
        if self._web_tunnel is not None and self._web_tunnel.url.startswith("http"):
            return self._web_tunnel.url
        if self._web_server is not None:
            return self._web_server.lan_url()
        return ""

    def _copy_web_url(self) -> None:
        endereco = self.web_url
        if endereco:
            self._copy_to_clipboard(endereco)

    def _open_web(self) -> None:
        endereco = self.web_url or (
            self._web_server.local_url if self._web_server else ""
        )
        if endereco:
            webbrowser.open(endereco)
        else:
            messagebox.showinfo(APP_NAME, "Ligue o site primeiro.")

    def _show_web_qr(self) -> None:
        """QR Code do endereço — apontar a câmera é mais rápido que digitar."""
        endereco = self.web_url
        if not endereco:
            return
        try:
            import qrcode  # type: ignore[import-untyped]
        except ImportError:
            messagebox.showinfo(
                APP_NAME,
                "O QR Code precisa de uma biblioteca extra:\n\n"
                "    pip install qrcode\n\n"
                f"Enquanto isso, o endereço é:\n{endereco}",
            )
            return

        janela = ctk.CTkToplevel(self)
        janela.title(f"{APP_NAME} — abrir no celular")
        janela.configure(fg_color=BG_PAGE)
        janela.after(120, janela.lift)

        ctk.CTkLabel(
            janela,
            text="Aponte a câmera do celular",
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=INK_PRIMARY,
        ).pack(padx=30, pady=(22, 4))

        # Desenhado num Canvas do Tk, módulo a módulo: assim o QR aparece sem
        # depender do Pillow nem de gravar imagem em disco.
        codigo = qrcode.QRCode(border=2, box_size=1)
        codigo.add_data(endereco)
        codigo.make(fit=True)
        matriz = codigo.get_matrix()
        lado = max(4, min(9, 360 // max(1, len(matriz))))
        tela = tkinter.Canvas(
            janela,
            width=len(matriz) * lado,
            height=len(matriz) * lado,
            bg="#ffffff",
            highlightthickness=0,
        )
        tela.pack(padx=30, pady=12)
        for y, linha in enumerate(matriz):
            for x, escuro in enumerate(linha):
                if escuro:
                    tela.create_rectangle(
                        x * lado, y * lado, (x + 1) * lado, (y + 1) * lado,
                        fill="#000000", outline="",
                    )

        ctk.CTkLabel(
            janela, text=endereco, font=ctk.CTkFont(size=12), text_color=INK_SECONDARY,
            wraplength=380,
        ).pack(padx=30, pady=(0, 6))
        ctk.CTkLabel(
            janela,
            text="Depois de entrar, use 'Adicionar à tela de início'\npara virar um ícone no celular.",
            font=ctk.CTkFont(size=11),
            text_color=INK_MUTED,
            justify="center",
        ).pack(padx=30, pady=(0, 8))
        ctk.CTkButton(
            janela, text="Fechar", width=120, height=34, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=janela.destroy,
        ).pack(pady=(0, 22))

    def _build_report_section(self, parent: Any) -> None:
        """Resumo automático do período fechado."""
        frame = self._section(parent, "Resumo automático")

        ctk.CTkLabel(
            frame,
            text=(
                "Os alertas avisam sobre eventos isolados; nenhum deles conta como o "
                "dia foi. Quando o período fecha, o resumo sai pelos mesmos canais "
                "(webhook do Discord e notificação do sistema) com o total, a "
                "comparação com o período anterior, os itens que mais renderam e a "
                "melhor hora. É sempre do período já encerrado — um resumo do dia "
                "pela metade compararia meio dia com um dia inteiro."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        ctk.CTkLabel(frame, text="Frequência:", text_color=INK_SECONDARY).grid(
            row=2, column=0, sticky="w", padx=16, pady=6
        )
        self._report_freq_var = ctk.StringVar(
            value=_REPORT_TO_LABEL.get(self._settings.report_frequency, _REPORT_LABELS[0])
        )
        ctk.CTkOptionMenu(
            frame,
            variable=self._report_freq_var,
            values=list(_REPORT_LABELS),
            width=220,
            command=lambda _: self._on_report_change(),
        ).grid(row=2, column=1, sticky="w", pady=6)

        ctk.CTkLabel(frame, text="Dia do resumo semanal:", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._report_weekday_var = ctk.StringVar(
            value=_WEEKDAY_LABELS[self._settings.report_weekday]
        )
        self._report_weekday_menu = ctk.CTkOptionMenu(
            frame, variable=self._report_weekday_var, values=list(_WEEKDAY_LABELS), width=220
        )
        self._report_weekday_menu.grid(row=3, column=1, sticky="w", pady=6)

        ctk.CTkLabel(
            frame, text="Itens no ranking do resumo:", text_color=INK_SECONDARY
        ).grid(row=4, column=0, sticky="w", padx=16, pady=6)
        self._report_top_var = ctk.StringVar(value=str(self._settings.report_top_items))
        ctk.CTkEntry(frame, textvariable=self._report_top_var, width=80).grid(
            row=4, column=1, sticky="w", pady=6
        )

        self._report_hint = ctk.CTkLabel(
            frame,
            text="",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=700,
            justify="left",
        )
        self._report_hint.grid(row=5, column=0, columnspan=2, sticky="w", padx=16, pady=(4, 14))

        ctk.CTkButton(
            frame, text="Ver e enviar agora", width=180, command=self._preview_report
        ).grid(row=5, column=2, padx=(0, 16), pady=(4, 14))

        self._on_report_change()

    def _on_report_change(self) -> None:
        """Habilita o seletor de dia só no modo semanal e explica o efeito."""
        modo = _LABEL_TO_REPORT.get(self._report_freq_var.get(), "off")
        self._report_weekday_menu.configure(
            state="normal" if modo == "weekly" else "disabled"
        )

        if modo == "off":
            texto = "Nenhum resumo é enviado."
        elif modo == "daily":
            quando = (
                f"às {self._settings.daily_reset_time}, quando o dia zera"
                if self._settings.is_daily
                else f"às {self._settings.report_time}"
            )
            texto = f"Um resumo por dia, enviado {quando}, cobrindo o dia que fechou."
        else:
            texto = (
                f"Um resumo por semana, enviado na {self._report_weekday_var.get().lower()}, "
                "cobrindo os sete dias fechados anteriores."
            )
        if modo != "off" and not self._settings.discord_webhook_url:
            texto += (
                "  Sem webhook do Discord configurado, o resumo sai só como "
                "notificação do sistema."
            )
        self._report_hint.configure(text=texto)

    def _preview_report(self) -> None:
        """Mostra o resumo do último período fechado e oferece enviá-lo."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)

        try:
            titulo, mensagem = self._reports.preview()
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("Falha ao montar a prévia do resumo")
            messagebox.showerror(APP_NAME, f"Não foi possível montar o resumo:\n{exc}")
            return

        janela = ctk.CTkToplevel(self)
        janela.title(f"{APP_NAME} — prévia do resumo")
        janela.geometry("720x520")
        janela.configure(fg_color=BG_PAGE)
        janela.grid_columnconfigure(0, weight=1)
        janela.grid_rowconfigure(1, weight=1)
        janela.after(120, janela.lift)

        ctk.CTkLabel(
            janela,
            text=titulo,
            font=ctk.CTkFont(size=16, weight="bold"),
            text_color=INK_PRIMARY,
            anchor="w",
            wraplength=660,
            justify="left",
        ).grid(row=0, column=0, sticky="w", padx=20, pady=(18, 8))

        caixa = ctk.CTkTextbox(janela, font=("Segoe UI", 12), wrap="word")
        caixa.grid(row=1, column=0, sticky="nsew", padx=16, pady=(0, 8))
        caixa.insert("1.0", mensagem)
        caixa.configure(state="disabled")

        acoes = ctk.CTkFrame(janela, fg_color="transparent")
        acoes.grid(row=2, column=0, sticky="ew", padx=16, pady=(0, 16))
        ctk.CTkButton(
            acoes, text="Fechar", width=110, height=34, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=janela.destroy,
        ).pack(side="right", padx=4)
        ctk.CTkButton(
            acoes,
            text="Enviar agora",
            width=150,
            height=34,
            corner_radius=9,
            command=lambda: (self._send_report_now(), janela.destroy()),
        ).pack(side="right", padx=4)

    def _send_report_now(self) -> None:
        """Envia o resumo do último período fechado, ignorando a trava."""
        from .report import ReportPeriod, _closed_period
        from .utils import day_label

        def worker() -> None:
            try:
                inicio, fim = _closed_period(self._settings, now_utc())
                modo = self._settings.report_frequency
                periodo = ReportPeriod(
                    kind="weekly" if modo == "weekly" else "daily",
                    start=fim - (fim - inicio) * (7 if modo == "weekly" else 1),
                    end=fim,
                    previous_start=fim - (fim - inicio) * (14 if modo == "weekly" else 2),
                    previous_end=fim - (fim - inicio) * (7 if modo == "weekly" else 1),
                    label=day_label(inicio, self._settings.timezone),
                )
                enviado = self._reports.send(periodo, forcar=True)
                self._queue.put(
                    _Message(
                        "info",
                        "Resumo enviado."
                        if enviado
                        else (
                            "Nenhum canal aceitou o resumo.\n\n"
                            "Configure o webhook do Discord ou instale o winotify."
                        ),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("Falha ao enviar o resumo")
                self._queue.put(_Message("error", exc))

        threading.Thread(target=worker, name="send-report", daemon=True).start()

    def _build_money_section(self, parent: Any) -> None:
        """Conversão de Robux para dinheiro pela taxa do DevEx."""
        frame = self._section(parent, "Conversão para dinheiro (DevEx)")

        ctk.CTkLabel(
            frame,
            text=(
                "Mostra ao lado de cada total quanto aquilo vale em dinheiro pelo "
                "programa DevEx. A taxa fica aqui, e não cravada no código, porque o "
                "Roblox já mudou esse número antes e ele varia por país e por idade — "
                "confira a sua no site do DevEx e ajuste. O valor é uma estimativa "
                "bruta: não desconta imposto, taxa de câmbio do banco nem o mínimo de "
                "resgate, e só Robux ganhos (não comprados) são elegíveis."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 8))

        self._show_money_var = ctk.BooleanVar(value=self._settings.show_money)
        ctk.CTkSwitch(
            frame,
            text="Mostrar valores em dinheiro",
            variable=self._show_money_var,
            text_color=INK_SECONDARY,
        ).grid(row=2, column=0, sticky="w", padx=16, pady=6)

        ctk.CTkLabel(frame, text="Moeda exibida:", text_color=INK_SECONDARY).grid(
            row=3, column=0, sticky="w", padx=16, pady=6
        )
        self._currency_var = ctk.StringVar(value=self._settings.money_currency)
        ctk.CTkOptionMenu(
            frame, variable=self._currency_var, values=["BRL", "USD"], width=120
        ).grid(row=3, column=1, sticky="w", pady=6)

        ctk.CTkLabel(
            frame, text="Taxa do DevEx (US$ por 100.000 Robux):", text_color=INK_SECONDARY
        ).grid(row=4, column=0, sticky="w", padx=16, pady=6)
        self._devex_var = ctk.StringVar(value=f"{self._settings.devex_usd_per_100k:g}")
        ctk.CTkEntry(frame, textvariable=self._devex_var, width=120).grid(
            row=4, column=1, sticky="w", pady=6
        )

        ctk.CTkLabel(frame, text="Cotação do dólar (R$):", text_color=INK_SECONDARY).grid(
            row=5, column=0, sticky="w", padx=16, pady=6
        )
        self._usd_brl_var = ctk.StringVar(value=f"{self._settings.usd_to_brl:g}")
        ctk.CTkEntry(frame, textvariable=self._usd_brl_var, width=120).grid(
            row=5, column=1, sticky="w", pady=6
        )

        self._money_preview = ctk.CTkLabel(
            frame, text="", text_color=ACCENT_GOOD, font=ctk.CTkFont(size=12, weight="bold")
        )
        self._money_preview.grid(row=6, column=0, columnspan=3, sticky="w", padx=16, pady=(4, 14))
        self._update_money_preview()

        for variavel in (self._devex_var, self._usd_brl_var, self._currency_var):
            variavel.trace_add("write", lambda *_: self._update_money_preview())

    def _update_money_preview(self) -> None:
        """Prévia ao vivo, para conferir a taxa sem precisar salvar."""
        if getattr(self, "_money_preview", None) is None:
            return
        try:
            taxa = float(self._devex_var.get().replace(",", "."))
            cambio = float(self._usd_brl_var.get().replace(",", ".") or 0)
        except ValueError:
            self._money_preview.configure(text="Valor inválido.", text_color=ACCENT_BAD)
            return

        # A taxa já é cotada por 100.000 Robux, então ela própria é o valor
        # em dólar da prévia.
        em_real = self._currency_var.get() == "BRL" and cambio > 0
        valor = taxa * cambio if em_real else taxa
        self._money_preview.configure(
            text=f"100.000 Robux  ≈  {format_money(valor, 'BRL' if em_real else 'USD')}",
            text_color=ACCENT_GOOD,
        )

    def _build_diagnostics_section(self, parent: Any) -> None:
        """Botão do diagnóstico contra a API real."""
        frame = self._section(parent, "Diagnóstico da API")

        ctk.CTkLabel(
            frame,
            text=(
                "Os testes automáticos provam que o app faz o certo com o formato de "
                "resposta que ele espera. Não provam que o Roblox ainda usa esse "
                "formato. O diagnóstico chama cada endpoint com o seu cookie de "
                "verdade e compara os campos que chegaram com os que o app precisa — "
                "se o Roblox renomear algo, aqui aparece o nome exato do campo que "
                "sumiu, em vez de o app simplesmente mostrar zero. Nada é enviado "
                "para fora e o cookie não aparece no relatório."
            ),
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
            wraplength=980,
            justify="left",
        ).grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(0, 10))

        self._diag_button = ctk.CTkButton(
            frame, text="Diagnosticar agora", width=190, command=self._run_diagnostics
        )
        self._diag_button.grid(row=2, column=0, sticky="w", padx=16, pady=(0, 14))

        ctk.CTkLabel(
            frame,
            text="Pela linha de comando:  python -m app.main --diagnose",
            text_color=INK_MUTED,
            font=ctk.CTkFont(size=11),
        ).grid(row=2, column=1, columnspan=2, sticky="w", pady=(0, 14))

    def _run_diagnostics(self) -> None:
        """Roda o diagnóstico em background e mostra o relatório numa janela."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)
        self._diag_button.configure(state="disabled", text="Diagnosticando…")

        from .diagnostics import ApiDiagnostics

        def worker() -> None:
            try:
                relatorio = ApiDiagnostics(self._settings, self._database).run(
                    progress=lambda mensagem: self._queue.put(_Message("status", mensagem))
                )
                self._queue.put(_Message("diagnostic", relatorio))
            except Exception as exc:  # noqa: BLE001 - nada pode derrubar a janela
                _LOGGER.exception("Diagnóstico falhou.")
                self._queue.put(_Message("diagnostic_error", str(exc)))

        threading.Thread(target=worker, name="diagnostics", daemon=True).start()

    def _show_diagnostic_report(self, relatorio: Any) -> None:
        """Janela com o relatório, em fonte monoespaçada e pronto para copiar."""
        self._diag_button.configure(state="normal", text="Diagnosticar agora")

        janela = ctk.CTkToplevel(self)
        janela.title(f"{APP_NAME} — diagnóstico da API")
        janela.geometry("900x620")
        janela.grid_columnconfigure(0, weight=1)
        janela.grid_rowconfigure(1, weight=1)
        # No Windows a Toplevel nasce atrás da principal sem isto.
        janela.after(120, janela.lift)

        cor = ACCENT_GOOD if relatorio.tudo_ok else ACCENT_BAD
        ctk.CTkLabel(
            janela,
            text=relatorio.resumo,
            text_color=cor,
            font=ctk.CTkFont(size=13, weight="bold"),
            wraplength=860,
            justify="left",
        ).grid(row=0, column=0, sticky="w", padx=16, pady=(14, 8))

        texto = ctk.CTkTextbox(janela, font=("Consolas", 11), wrap="none")
        texto.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 8))
        texto.insert("1.0", relatorio.to_text())
        texto.configure(state="disabled")

        acoes = ctk.CTkFrame(janela, fg_color="transparent")
        acoes.grid(row=2, column=0, sticky="ew", padx=12, pady=(0, 12))
        ctk.CTkButton(acoes, text="Fechar", width=120, command=janela.destroy).pack(
            side="right", padx=4
        )
        ctk.CTkButton(
            acoes,
            text="Copiar relatório",
            width=160,
            fg_color=BG_ELEVATED,
            command=lambda: self._copy_to_clipboard(relatorio.to_text()),
        ).pack(side="right", padx=4)
        ctk.CTkButton(
            acoes,
            text="Salvar em arquivo",
            width=160,
            fg_color=BG_ELEVATED,
            command=lambda: self._save_diagnostic(relatorio),
        ).pack(side="right", padx=4)

    def _copy_to_clipboard(self, texto: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(texto)
        self._set_status("Relatório copiado para a área de transferência.", ACCENT_GOOD)

    def _save_diagnostic(self, relatorio: Any) -> None:
        destino = filedialog.asksaveasfilename(
            title="Salvar diagnóstico",
            defaultextension=".txt",
            initialfile=f"diagnostico_{now_utc().strftime('%Y%m%d_%H%M')}.txt",
            initialdir=str(self._settings.export_dir),
            filetypes=[("Texto", "*.txt")],
        )
        if not destino:
            return
        Path(destino).write_text(relatorio.to_text(), encoding="utf-8")
        self._set_status(f"Diagnóstico salvo em {destino}", ACCENT_GOOD)

    def _test_alert(self) -> None:
        """Dispara um alerta de teste pelos canais configurados."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)

        from .notifications import Alert, Notifier

        def worker() -> None:
            alerta = Alert(
                kind="teste",
                key=now_utc().isoformat(),
                title="Alerta de teste",
                message="Se você está lendo isto, os alertas estão funcionando.",
                level="info",
            )
            entregue = Notifier(self._settings).send(alerta)
            self._queue.put(
                _Message(
                    "info",
                    "Alerta de teste enviado."
                    if entregue
                    else (
                        "Nenhum canal aceitou o alerta.\n\n"
                        "Para notificação no Windows:  pip install winotify\n"
                        "Para Discord: cole a URL do webhook no campo acima."
                    ),
                )
            )

        threading.Thread(target=worker, name="test-alert", daemon=True).start()

    def _build_paths_section(self, parent: Any) -> None:
        frame = self._section(parent, "Arquivos")

        ctk.CTkLabel(frame, text="Banco de dados:", text_color=INK_SECONDARY).grid(
            row=1, column=0, sticky="w", padx=16, pady=6
        )
        self._db_var = ctk.StringVar(value=self._settings.database_path)
        ctk.CTkEntry(frame, textvariable=self._db_var).grid(
            row=1, column=1, sticky="ew", padx=(0, 8), pady=6
        )
        ctk.CTkButton(frame, text="Escolher…", width=110, command=self._choose_db).grid(
            row=1, column=2, padx=(0, 16), pady=6
        )

        ctk.CTkLabel(frame, text="Pasta de exportação:", text_color=INK_SECONDARY).grid(
            row=2, column=0, sticky="w", padx=16, pady=(6, 14)
        )
        self._export_var = ctk.StringVar(value=self._settings.export_directory)
        ctk.CTkEntry(frame, textvariable=self._export_var).grid(
            row=2, column=1, sticky="ew", padx=(0, 8), pady=(6, 14)
        )
        ctk.CTkButton(frame, text="Escolher…", width=110, command=self._choose_export_dir).grid(
            row=2, column=2, padx=(0, 16), pady=(6, 14)
        )

    # ------------------------------------------------------------------
    # Coleta
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Dispara uma coleta em background (ignora se já houver uma rodando)."""
        if self._busy.is_set():
            _LOGGER.debug("Coleta já em andamento; pedido ignorado.")
            return

        self._busy.set()
        self._refresh_button.configure(state="disabled", text="Atualizando…")
        self._progress.set(0.02)
        self._set_status("Iniciando coleta…", INK_MUTED)

        thread = threading.Thread(target=self._collect_worker, name="collector", daemon=True)
        thread.start()

    def _collect_worker(self) -> None:
        """Roda na thread de coleta. Nunca toca em widgets — só publica na fila."""
        started = now_utc()
        try:
            # Estado da coleta incremental: os cursores dizem até onde já
            # sabemos, e as vendas já gravadas completam o período sem rede.
            contador = safe_int(self._database.get_setting("collect_count", "0")) + 1
            varredura_completa = (
                not self._settings.incremental_collection
                or contador % max(1, self._settings.full_sweep_every) == 0
            )
            cursores: dict[str, str] = {}
            conhecidas: list[Sale] = []
            if self._settings.incremental_collection:
                try:
                    cursores = json.loads(self._database.get_setting("cursors", "{}"))
                except (json.JSONDecodeError, TypeError):
                    cursores = {}
                inicio, fim = self._settings.current_window()
                conhecidas = self._database.sales_between(inicio, fim)

            # O atraso vale mesmo com a coleta incremental desligada: ele não é
            # uma otimização, é o registro de uma varredura que o Roblox cortou
            # no meio. Sem ele, um grupo grande recomeça do zero toda vez.
            try:
                atraso = json.loads(self._database.get_setting("backlog", "{}"))
            except (json.JSONDecodeError, TypeError):
                atraso = {}

            result = self._collector.collect(
                progress=lambda message, fraction: self._queue.put(
                    _Message("progress", message, fraction)
                ),
                asset_type_seed=self._database.asset_type_cache(),
                cursors=cursores,
                known_sales=conhecidas,
                force_full=varredura_completa,
                backlog=atraso,
            )
            new_sales = self._database.upsert_sales(result.sales)
            self._database.set_setting("collect_count", str(contador))
            if result.cursors:
                self._database.set_setting("cursors", json.dumps(dict(result.cursors)))
            # Gravado sempre, inclusive vazio: é assim que o atraso é **dado
            # como resolvido** quando a varredura enfim termina.
            self._database.set_setting("backlog", json.dumps(dict(result.backlog)))
            self._database.record_balances(result.balances)
            self._database.record_collection(
                started=started,
                finished=now_utc(),
                window_start=result.window_start,
                window_end=result.window_end,
                sales_found=len(result.sales),
                new_sales=new_sales,
                total_robux=result.stats.total_robux,
                strategy=result.strategy,
                status="ok" if result.ok else "avisos",
                message=" | ".join(result.warnings),
                targets=result.targets,
            )
            self._database.set_setting("last_collection_utc", now_utc().isoformat())

            # Os alertas rodam aqui, na thread de coleta, porque o webhook do
            # Discord faz rede — e depois de gravar, para a regra de "Robux
            # liberados" poder comparar com a leitura anterior no banco.
            try:
                self._alerts.process(result)
            except Exception:  # noqa: BLE001 - alerta nunca derruba a coleta
                _LOGGER.exception("Falha ao processar alertas")

            # O resumo do período fechado sai daqui pelo mesmo motivo: é rede,
            # e a trava de envio único vive no banco que acabou de ser gravado.
            try:
                self._reports.process()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Falha ao enviar o resumo do período")

            self._queue.put(_Message("result", result))
        except RobuxMonitorError as exc:
            _LOGGER.error("Coleta falhou: %s", exc)
            self._safe_record_failure(started, exc)
            self._queue.put(_Message("error", exc))
        except Exception as exc:  # noqa: BLE001 - a UI precisa saber de tudo
            _LOGGER.exception("Erro inesperado na coleta")
            self._safe_record_failure(started, exc)
            self._queue.put(_Message("error", exc))

    def _safe_record_failure(self, started: datetime, error: BaseException) -> None:
        """Registra a falha no histórico sem deixar um erro secundário escapar."""
        try:
            window_start, window_end = self._settings.current_window()
            self._database.record_collection(
                started=started,
                finished=now_utc(),
                window_start=window_start,
                window_end=window_end,
                sales_found=0,
                new_sales=0,
                total_robux=0,
                status="erro",
                message=str(error),
            )
        except Exception:  # noqa: BLE001 # pragma: no cover
            _LOGGER.debug("Não foi possível registrar a falha no histórico.")

    def _drain_queue(self) -> None:
        """Consome as mensagens da thread de coleta (roda na thread da UI)."""
        try:
            while True:
                message = self._queue.get_nowait()
                if message.kind == "progress":
                    self._progress.set(max(0.02, min(1.0, message.fraction)))
                    self._set_status(str(message.payload), INK_MUTED)
                elif message.kind == "result":
                    self._on_result(message.payload)
                elif message.kind == "groups":
                    self._on_groups(message.payload)
                elif message.kind == "identity":
                    self._on_identity(str(message.payload))
                elif message.kind == "backfill":
                    self._on_backfill_done(message.payload)
                elif message.kind == "info":
                    self._set_status(str(message.payload), ACCENT_GOOD)
                    messagebox.showinfo(APP_NAME, str(message.payload))
                elif message.kind == "status":
                    self._set_status(str(message.payload), INK_MUTED)
                elif message.kind == "tunel":
                    self._refresh_web_status()
                    if str(message.payload).startswith("http"):
                        self._set_status(
                            f"Site público em {message.payload}", ACCENT_GOOD
                        )
                    else:
                        self._on_tunnel_error(str(message.payload))
                elif message.kind == "diagnostic":
                    self._show_diagnostic_report(message.payload)
                elif message.kind == "diagnostic_error":
                    self._diag_button.configure(state="normal", text="Diagnosticar agora")
                    self._on_error(str(message.payload))
                elif message.kind == "error":
                    self._on_error(message.payload)
        except queue.Empty:
            pass
        finally:
            self.after(120, self._drain_queue)

    def _on_result(self, result: CollectionResult) -> None:
        """Atualiza toda a interface com o resultado de uma coleta."""
        self._last_result = result
        self._busy.clear()
        self._refresh_button.configure(state="normal", text="Atualizar agora")
        self._progress.set(1.0)

        tz_name = self._settings.timezone
        self._refresh_source_picker()

        # A coleta traz **todos** os grupos (é o que ela vai buscar na API).
        # Com um grupo em foco, os cartões e a tabela precisam do recorte — e a
        # coleta já gravou tudo no banco, então filtrar de lá é uma leitura
        # local, não uma segunda ida à rede.
        vendas, stats = self._recortar_resultado(result)

        self._render_balances(result.balances)
        self._update_comparison_strip(stats.total_robux)
        self._reload_trend(stats.total_robux)
        self._reload_ranking()
        self._update_goal_bar(stats.total_robux)

        self._hero_caption.configure(text=self._comparison_caption)
        self._card_count.update_values(
            str(stats.sale_count),
            f"{result.fetched_count} novas da API · {result.duration_ms} ms",
        )
        self._card_average.update_values(
            format_robux(round(stats.average_robux)), "Robux por venda"
        )
        self._card_highest.update_values(
            format_robux(stats.highest.robux if stats.highest else 0),
            (stats.highest.item_name[:34] if stats.highest else "—"),
        )
        self._card_lowest.update_values(
            format_robux(stats.lowest.robux if stats.lowest else 0),
            (stats.lowest.item_name[:34] if stats.lowest else "—"),
        )

        rotulo = "Dia" if self._settings.is_daily else "Janela"
        self._range_label.configure(
            text=(
                f"{rotulo}: {format_datetime(result.window_start, tz_name)}  →  "
                f"{format_datetime(result.window_end, tz_name)}\n{tz_name}"
            )
        )
        self._apply_window_mode_labels()
        self._last_update_utc = result.collected_at_utc
        self._updated_label.configure(
            text=f"Última atualização: {format_time(result.collected_at_utc, tz_name)}"
        )

        self._table.set_sales(vendas, tz_name)
        self._render_recent_sales(vendas)
        self._queue_charts(vendas, result.window_start, result.window_end)
        self._render_type_breakdown(stats)
        self._reload_history()
        if self._is_visible("saldos", "comparar"):
            self._reload_breakdown()

        resumo = (
            f"{stats.sale_count} vendas · {format_robux(stats.total_robux)} Robux "
            f"({self._settings.window_description})"
        )

        # "Ainda alcançando" não é erro, é trabalho em andamento — e por isso
        # tem cor e texto próprios. Marcá-lo como falha faria o usuário ficar
        # clicando em "Atualizar agora", que é exatamente o que agrava o rate
        # limit e o que fazia o número nunca fechar.
        self._catching_up = bool(result.backlog)
        if self._catching_up:
            self._set_status(
                f"{resumo} — o Roblox limita o quanto dá para ler de uma vez; "
                f"buscando o restante automaticamente ({result.incomplete_targets} "
                f"grupo(s) faltando).",
                ACCENT_PENDING,
            )
        elif result.warnings:
            self._set_status(" | ".join(result.warnings)[:180], ACCENT_WARN)
        else:
            self._set_status(resumo + ".", ACCENT_GOOD)

        if self._tray is not None:
            self._tray.update_status(resumo)

        self._schedule_auto_refresh()

    def _recortar_resultado(self, result: Any) -> tuple[Sequence[Sale], SaleStats]:
        """Aplica o filtro de grupo ao resultado de uma coleta.

        Sem foco, devolve o que veio — nem uma consulta a mais. Com foco, relê
        a janela do banco: a coleta já gravou tudo lá, e reaproveitar a mesma
        consulta que o resto da interface usa evita que a tela mostre um número
        depois da coleta e outro ao reabrir o aplicativo.

        Se a releitura falhar por qualquer motivo, o resultado original é
        mostrado inteiro: um número somado a mais é melhor que uma tela vazia.
        """
        if self._settings.focus is None:
            return result.sales, result.stats
        try:
            vendas = self._database.sales_between(
                result.window_start,
                result.window_end,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao filtrar o resultado por grupo")
            return result.sales, result.stats
        return vendas, SaleStats.from_sales(
            vendas, window_start=result.window_start, window_end=result.window_end
        )

    def _on_error(self, error: BaseException) -> None:
        """Mostra o erro sem derrubar o app e reprograma a próxima tentativa."""
        self._busy.clear()
        # Uma coleta que falhou inteira não sabe nada sobre o atraso. Manter a
        # pressa aqui faria o aplicativo insistir de 90 em 90 segundos contra
        # algo que já está quebrado — de volta ao ritmo normal.
        self._catching_up = False
        self._refresh_button.configure(state="normal", text="Atualizar agora")
        self._progress.set(0)

        message = (
            error.user_message if isinstance(error, RobuxMonitorError) else str(error)
        )
        self._set_status(message[:180], ACCENT_BAD)
        messagebox.showerror(APP_NAME, message)
        self._schedule_auto_refresh()

    def _render_balances(self, balances: Sequence[BalanceSnapshot]) -> None:
        """Atualiza os cards de saldo/pendente e a aba "Saldos".

        O filtro de grupo é aplicado **aqui**, e não em quem chama: os saldos
        chegam de dois lugares (a coleta recém-terminada e o banco), e filtrar
        num ponto só garante que os dois caminhos mostrem a mesma coisa.
        """
        foco = self._settings.focus
        if foco is not None:
            balances = [b for b in balances if b.source_id == foco]

        self._balances_tree.delete(*self._balances_tree.get_children())
        tz_name = self._settings.timezone

        lidos = [balance for balance in balances if balance.ok]
        disponivel = sum(balance.robux for balance in lidos)
        pendente = sum(balance.pending_robux for balance in balances if balance.pending_ok)
        somado = disponivel + pendente
        falhas = len(balances) - len(lidos)

        for indice, balance in enumerate(balances):
            # A participação usa o total a receber (disponível + pendente),
            # que é a medida real do peso de cada grupo.
            share = (balance.total_robux / somado * 100.0) if somado else 0.0
            situacao = "ok"
            if balance.error and balance.pending_error:
                situacao = balance.error
            elif balance.error:
                situacao = f"disponível: {balance.error}"
            elif balance.pending_error:
                situacao = f"pendente: {balance.pending_error}"

            self._balances_tree.insert(
                "",
                "end",
                values=(
                    balance.account_label or "—",
                    balance.source_name or str(balance.source_id),
                    format_robux(balance.robux) if balance.ok else "—",
                    format_robux(balance.pending_robux) if balance.pending_ok else "—",
                    format_robux(balance.total_robux),
                    f"{share:.1f}%" if somado else "—",
                    format_datetime(balance.captured_utc, tz_name),
                    situacao,
                ),
                tags=(
                    ("erro",)
                    if situacao != "ok"
                    else (("odd",) if indice % 2 else ())
                ),
            )

        if not balances:
            self._card_balance.update_values("—", "saldo não consultado")
            self._card_pending.update_values("—", "não consultado")
            self._side_balance.configure(text="—")
            self._side_balance_money.configure(text="")
            self._balance_total_label.configure(text="Saldo total: —")
            return

        # O saldo aparece também no rodapé da barra lateral: é o único número
        # que continua valendo em qualquer seção.
        self._side_balance.configure(text=format_robux(disponivel))
        self._side_balance_money.configure(text=self._settings.money_text(disponivel))

        legenda = f"{len(lidos)} fonte(s)" + (f" · {falhas} sem acesso" if falhas else "")
        self._card_balance.update_values(
            format_robux(disponivel), legenda, money=self._settings.money_text(disponivel)
        )
        self._card_pending.update_values(
            format_robux(pendente),
            "aguardando liberação do Roblox",
            money=self._settings.money_text(pendente),
        )
        total_dinheiro = self._settings.money_text(somado)
        self._balance_total_label.configure(
            text=(
                f"Disponível: {format_robux(disponivel)}  ·  "
                f"Pendente: {format_robux(pendente)}  ·  "
                f"Total a receber: {format_robux(somado)} Robux"
                + (f"  ≈  {total_dinheiro}" if total_dinheiro else "")
                + f"   ({legenda})"
            )
        )

    # ------------------------------------------------------------------
    # Meta, ranking e tendência
    # ------------------------------------------------------------------

    def _update_comparison_strip(self, hoje: int) -> None:
        """Recalcula a faixa: ontem, mesmo horário de ontem, hoje e a projeção.

        O "ontem" segue o mesmo limite de dia configurado (21:00 por padrão),
        então é o dia que o Roblox fechou — não um recorte de meia-noite a
        meia-noite que não existiria em lugar nenhum.
        """
        try:
            tz = self._settings.timezone
            inicio, fim = self._settings.current_window()
            ini_ontem, fim_ontem = self._settings.previous_window()

            total_ontem, _ = self._database.period_total(
                ini_ontem,
                fim_ontem,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
            # Mesma quantidade de horas decorridas, um dia antes.
            decorrido = fim - inicio
            ontem_ate_agora, _ = self._database.period_total(
                ini_ontem,
                ini_ontem + decorrido,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )

            data_ontem = to_timezone(ini_ontem, tz)
            self._set_strip(
                "ontem",
                format_robux(total_ontem),
                data_ontem.strftime("%d/%m"),
                INK_MUTED,
                robux=total_ontem,
            )
            self._set_strip(
                "ontem_agora",
                format_robux(ontem_ate_agora),
                "",
                INK_MUTED,
                robux=ontem_ate_agora,
            )

            comparacao = PeriodComparison(
                label="hoje", current=hoje, previous=ontem_ate_agora
            )
            cores = {"up": ACCENT_GOOD, "down": ACCENT_BAD, "flat": INK_SECONDARY}
            if comparacao.percent is None:
                selo, cor = ("primeiro dia" if hoje else ""), INK_MUTED
            else:
                selo = f"{comparacao.arrow} {abs(comparacao.percent):.0f}%"
                cor = cores[comparacao.direction]
            self._set_strip("hoje", format_robux(hoje), selo, cor, robux=hoje)

            valor, selo_proj, cor_proj, projetado = self._projetar(
                hoje, inicio, fim, total_ontem
            )
            self._set_strip("projecao", valor, selo_proj, cor_proj, robux=projetado)
        except Exception:  # noqa: BLE001 - a faixa é informativa, nunca crítica
            _LOGGER.exception("Falha ao montar a faixa comparativa")

    def _projetar(
        self, hoje: int, inicio: datetime, fim: datetime, total_ontem: int
    ) -> tuple[str, str, str, int | None]:
        """Estima o total do dia mantido o ritmo atual.

        A projeção é uma regra de três simples sobre a fração do dia já
        decorrida. Nas primeiras horas ela é instável por natureza — uma venda
        grande às 21h05 projetaria um dia irreal —, por isso só aparece depois
        de 2 horas de período.

        Returns:
            ``(texto, legenda, cor, robux_projetados)``. O último item é
            ``None`` quando não há projeção — aí a linha de dinheiro some em
            vez de mostrar um valor sem significado.
        """
        duracao = (fim - inicio).total_seconds()
        periodo = 24 * 3600 if self._settings.is_daily else self._settings.window_hours * 3600

        if duracao < 2 * 3600:
            return "—", "cedo demais", INK_MUTED, None
        if duracao >= periodo:
            return format_robux(hoje), "dia completo", INK_SECONDARY, hoje

        projetado = round(hoje * periodo / duracao)
        if total_ontem > 0:
            variacao = (projetado - total_ontem) / total_ontem * 100
            seta = "▲" if variacao >= 0 else "▼"
            legenda = f"{seta} {abs(variacao):.0f}% vs ontem"
            cor = ACCENT_GOOD if variacao >= 0 else ACCENT_BAD
        else:
            legenda, cor = "no ritmo atual", INK_MUTED
        return format_robux(projetado), legenda, cor, projetado

    def _set_strip(
        self,
        chave: str,
        valor: str,
        extra: str,
        cor: str = INK_MUTED,
        robux: int | None = None,
    ) -> None:
        """Atualiza um bloco da faixa comparativa."""
        rotulo, complemento, dinheiro = self._strip_blocks[chave]
        rotulo.configure(text=valor)
        complemento.configure(text=extra, text_color=cor)
        dinheiro.configure(
            text=self._settings.money_text(robux) if robux is not None else ""
        )

    def _update_goal_bar(self, total: int) -> None:
        """Mostra (ou esconde) a barra de progresso da meta do período."""
        meta = self._settings.daily_goal_robux
        if meta <= 0:
            self._goal_frame.grid_forget()
            return

        self._goal_frame.grid(row=1, column=0, sticky="ew", pady=(14, 0))
        fracao = min(1.0, total / meta)
        self._goal_bar.set(fracao)
        self._goal_bar.configure(progress_color=ACCENT_GOOD if fracao >= 1 else ACCENT)

        if fracao >= 1:
            texto = (
                f"Meta batida: {format_robux(total)} de {format_robux(meta)} "
                f"({fracao * 100:.0f}%)"
            )
        else:
            texto = (
                f"Meta: {format_robux(total)} de {format_robux(meta)} "
                f"({fracao * 100:.0f}%) — faltam {format_robux(meta - total)}"
            )
        self._goal_label.configure(text=texto)

    def _reload_ranking(self) -> None:
        """Recarrega a aba Ranking conforme o período selecionado."""
        try:
            dias = _RANKING_DAYS.get(self._ranking_period.get(), 0)
            if dias == 0:
                inicio, fim = self._settings.current_window()
            else:
                fim = now_utc()
                inicio = fim - timedelta(days=dias)

            self._ranking_rows = self._database.top_items(
                inicio,
                fim,
                limit=100,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
            self._ranking_tree.delete(*self._ranking_tree.get_children())

            total = sum(linha["robux"] for linha in self._ranking_rows)
            for posicao, linha in enumerate(self._ranking_rows, start=1):
                tags: list[str] = []
                if posicao <= 3:
                    tags.append("topo")
                elif posicao % 2 == 0:
                    tags.append("odd")
                self._ranking_tree.insert(
                    "",
                    "end",
                    iid=str(posicao),
                    values=(
                        posicao,
                        linha["item_name"],
                        linha["item_type"],
                        format_robux(linha["robux"]),
                        linha["vendas"],
                        format_robux(round(linha["preco_medio"])),
                        linha["source_name"] or "—",
                        linha["item_url"] or "—",
                    ),
                    tags=tags,
                )

            self._ranking_summary.configure(
                text=(
                    f"{len(self._ranking_rows)} itens · {format_robux(total)} Robux"
                    if self._ranking_rows
                    else "nenhuma venda neste período"
                )
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao montar o ranking")

    def _on_ranking_double_click(self, _event: Any) -> None:
        """Duplo clique abre a ficha do item, não mais o link direto.

        O link continua a um clique dentro da ficha. A troca é proposital: o
        que você quer saber ao clicar num item do ranking quase nunca é "como é
        a página dele", e sim "isso ainda está vendendo?".
        """
        selecao = self._ranking_tree.selection()
        if not selecao:
            return
        indice = int(selecao[0]) - 1
        if 0 <= indice < len(self._ranking_rows):
            self._show_item_sheet(self._ranking_rows[indice])

    # ------------------------------------------------------------------
    # Ficha do item
    # ------------------------------------------------------------------

    def _show_item_sheet(self, linha: dict[str, Any]) -> None:
        """Janela com a história de um item: histórico, preço e situação."""
        chave = linha.get("chave") or linha.get("item_name", "")
        try:
            ficha = self._database.item_summary(
                chave,
                days=_ITEM_SHEET_DAYS,
                tz_name=self._settings.timezone,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao montar a ficha do item")
            ficha = None

        if ficha is None:
            messagebox.showinfo(
                APP_NAME,
                f"Não há vendas de '{linha.get('item_name', '')}' nos últimos "
                f"{_ITEM_SHEET_DAYS} dias.",
            )
            return

        janela = ctk.CTkToplevel(self)
        janela.title(f"{APP_NAME} — {ficha['item_name']}")
        janela.geometry("860x600")
        janela.configure(fg_color=BG_PAGE)
        janela.grid_columnconfigure(0, weight=1)
        janela.grid_rowconfigure(2, weight=1)
        # No Windows a Toplevel nasce atrás da principal sem isto.
        janela.after(120, janela.lift)

        # -- Cabeçalho ---------------------------------------------------
        topo = ctk.CTkFrame(janela, fg_color="transparent")
        topo.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 6))

        ctk.CTkLabel(
            topo,
            text=ficha["item_name"],
            font=ctk.CTkFont(size=20, weight="bold"),
            text_color=INK_PRIMARY,
            anchor="w",
            wraplength=800,
            justify="left",
        ).pack(anchor="w")

        origem = " · ".join(
            parte
            for parte in (
                ficha["item_type"],
                ficha["source_name"],
                f"ID {ficha['item_id']}" if ficha["item_id"] else "",
            )
            if parte
        )
        ctk.CTkLabel(
            topo, text=origem, font=ctk.CTkFont(size=12), text_color=INK_MUTED, anchor="w"
        ).pack(anchor="w")

        # -- Situação ----------------------------------------------------
        parado = ficha["dias_parado"]
        limite = self._settings.alert_stalled_days
        if parado >= limite:
            aviso = (
                f"Sem vendas há {parado} dias. Vale conferir se o item continua "
                "publicado e à venda no catálogo."
            )
            cor, fundo = ACCENT_WARN, "#3a2f12"
        elif parado <= 1:
            aviso, cor, fundo = "Vendendo normalmente.", ACCENT_GOOD, "#12301a"
        else:
            aviso = f"Última venda há {parado} dias."
            cor, fundo = INK_SECONDARY, BG_ELEVATED

        faixa = ctk.CTkFrame(janela, fg_color=fundo, corner_radius=10)
        faixa.grid(row=1, column=0, sticky="ew", padx=22, pady=(10, 0))
        ctk.CTkLabel(
            faixa,
            text=aviso,
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color=cor,
            anchor="w",
            wraplength=780,
            justify="left",
        ).pack(anchor="w", padx=16, pady=10)

        # -- Gráfico -----------------------------------------------------
        corpo = ctk.CTkFrame(janela, fg_color="transparent")
        corpo.grid(row=2, column=0, sticky="nsew", padx=22, pady=(14, 0))
        corpo.grid_columnconfigure(0, weight=1)
        corpo.grid_rowconfigure(0, weight=1)

        try:
            grafico = ItemHistoryView(corpo, DARK_THEME)
            grafico.grid(row=0, column=0, sticky="nsew")
            grafico.update_chart(ficha["historico"], dias=_ITEM_SHEET_CHART_DAYS)
        except Exception:  # noqa: BLE001 - a ficha vale mesmo sem o gráfico
            _LOGGER.exception("Falha ao desenhar o histórico do item")

        # -- Números -----------------------------------------------------
        numeros = ctk.CTkFrame(janela, fg_color=BG_SURFACE, corner_radius=12)
        numeros.grid(row=3, column=0, sticky="ew", padx=22, pady=(14, 0))

        melhor = ficha["melhor_dia"]
        faixa_preco = (
            format_robux(ficha["menor_preco"])
            if ficha["menor_preco"] == ficha["maior_preco"]
            else f"{format_robux(ficha['menor_preco'])} – {format_robux(ficha['maior_preco'])}"
        )
        blocos = (
            (f"{_ITEM_SHEET_DAYS} DIAS", format_robux(ficha["robux"]),
             self._settings.money_text(ficha["robux"]) or f"{ficha['vendas']} vendas"),
            ("VENDAS", str(ficha["vendas"]),
             f"{ficha['vendas'] / max(1, len(ficha['historico'])):.1f} por dia ativo"),
            ("PREÇO MÉDIO", format_robux(round(ficha["preco_medio"])), f"faixa {faixa_preco}"),
            ("MELHOR DIA",
             format_robux(melhor[1]) if melhor else "—",
             melhor[0].strftime("%d/%m/%Y") if melhor else "—"),
            ("PRIMEIRA VENDA", "", format_datetime(ficha["primeira_venda"],
                                                   self._settings.timezone)[:10]),
            ("ÚLTIMA VENDA", "", format_datetime(ficha["ultima_venda"],
                                                 self._settings.timezone)),
        )
        for coluna, (titulo, valor, legenda) in enumerate(blocos):
            numeros.grid_columnconfigure(coluna, weight=1)
            bloco = ctk.CTkFrame(numeros, fg_color="transparent")
            bloco.grid(row=0, column=coluna, sticky="w", padx=(16, 8), pady=14)
            ctk.CTkLabel(
                bloco, text=titulo, font=ctk.CTkFont(size=10, weight="bold"),
                text_color=INK_MUTED, anchor="w",
            ).pack(anchor="w")
            if valor:
                ctk.CTkLabel(
                    bloco, text=valor, font=ctk.CTkFont(size=19, weight="bold"),
                    text_color=INK_PRIMARY, anchor="w",
                ).pack(anchor="w")
            ctk.CTkLabel(
                bloco, text=legenda, font=ctk.CTkFont(size=11),
                text_color=INK_SECONDARY, anchor="w",
            ).pack(anchor="w", pady=(2, 0))

        # -- Ações -------------------------------------------------------
        acoes = ctk.CTkFrame(janela, fg_color="transparent")
        acoes.grid(row=4, column=0, sticky="ew", padx=22, pady=(14, 18))
        ctk.CTkButton(
            acoes, text="Fechar", width=110, height=34, corner_radius=9,
            fg_color=BG_ELEVATED, hover_color=BG_HOVER, command=janela.destroy,
        ).pack(side="right", padx=4)
        if ficha["item_url"]:
            ctk.CTkButton(
                acoes,
                text="Abrir no Roblox",
                width=160,
                height=34,
                corner_radius=9,
                command=lambda: webbrowser.open(ficha["item_url"]),
            ).pack(side="right", padx=4)

    def _reload_trend(self, current_total: int = 0) -> None:
        """Recarrega comparativos, veredito, gráficos e histórico por dia."""
        try:
            tz_name = self._settings.timezone
            inicio, fim = self._settings.current_window()

            # Consolida o dia corrente antes de comparar: assim a linha de hoje
            # na tabela e os blocos de comparação falam do mesmo número.
            self._snapshot_today(inicio, fim)

            resumo = self._database.trend_summary(
                inicio,
                fim,
                include_pending=self._settings.include_pending,
                **self._escopo_diario(),
            )
            self._render_comparisons(resumo)
            self._render_day_history()

            dias = _HISTORY_DAYS.get(self._history_days.get(), 30)
            historico = self._database.daily_history(
                days=dias,
                include_pending=self._settings.include_pending,
                **self._escopo_diario(),
            )
            agora = now_utc()
            serie_saldo = self._database.balance_series(
                agora - timedelta(days=min(dias, 30)),
                agora,
                source_id=self._settings.focus,
            )
            self._trend_data = (
                [(dia.day, dia.robux, dia.sales_count) for dia in historico],
                serie_saldo,
                tz_name,
            )
            if self._is_visible("graficos", "dias") and self._ensure_trend():
                self._flush_trend_data()

            # Legenda do cartão do total, na tela principal.
            self._comparison_caption = resumo.today.describe()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao montar o comparativo")
            self._comparison_caption = ""

    def _escopo_diario(self) -> dict[str, Any]:
        """Argumentos que levam o filtro de grupo ao histórico diário.

        ``daily_stats`` guarda o total somado, sem coluna de grupo. Quando há um
        grupo em foco, o banco precisa recalcular os dias a partir das vendas —
        e para isso precisa saber onde o dia começa (fuso + horário de
        reinício). Sem foco, os dois extras são ignorados e a tabela agregada é
        lida direto, como sempre.
        """
        return {
            "source_id": self._settings.focus,
            "tz_name": self._settings.timezone,
            "reset_time": self._settings.daily_reset_time,
        }

    def _snapshot_today(self, inicio: datetime, fim: datetime) -> None:
        """Grava o fechamento parcial do dia corrente.

        Sempre com **todos** os grupos, independente do filtro da tela: o
        histórico gravado é do conjunto, e deixar o filtro influenciar aqui
        gravaria um dia incompleto que ninguém conseguiria distinguir depois.
        """
        saldos = self._database.latest_balances()
        self._database.snapshot_day(
            inicio,
            fim,
            tz_name=self._settings.timezone,
            include_pending=self._settings.include_pending,
            balance_end=sum(s.robux for s in saldos if s.ok) if saldos else None,
            pending_end=sum(s.pending_robux for s in saldos if s.pending_ok) if saldos else None,
        )

    def _close_previous_day(self) -> None:
        """Fecha o dia que acabou de terminar, na virada.

        Depois disto a linha vira histórico definitivo: nem uma coleta tardia
        nem uma poda de vendas antigas conseguem reescrevê-la.
        """
        try:
            inicio_hoje, _ = self._settings.current_window()
            self._database.snapshot_day(
                inicio_hoje - timedelta(days=1),
                inicio_hoje,
                tz_name=self._settings.timezone,
                include_pending=self._settings.include_pending,
                close=True,
            )
            _LOGGER.info("Dia anterior encerrado no histórico.")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao encerrar o dia anterior")

    def _render_comparisons(self, resumo: TrendSummary) -> None:
        """Preenche o veredito e os três blocos de comparação."""
        self._verdict_label.configure(text=resumo.verdict())

        cores = {"up": ACCENT_GOOD, "down": ACCENT_BAD, "flat": INK_SECONDARY}
        for chave, comparacao in (
            ("hoje", resumo.today),
            ("semana", resumo.week),
            ("mes", resumo.month),
        ):
            valor, variacao, detalhe = self._comparison_blocks[chave]
            valor.configure(text=format_robux(comparacao.current))
            variacao.configure(
                text=comparacao.describe(), text_color=cores[comparacao.direction]
            )
            if comparacao.previous or comparacao.current:
                sinal = "+" if comparacao.delta >= 0 else "−"
                detalhe.configure(
                    text=(
                        f"{sinal}{format_robux(abs(comparacao.delta))} Robux · "
                        f"{comparacao.current_count} vendas "
                        f"(antes {comparacao.previous_count})"
                    )
                )
            else:
                detalhe.configure(text="sem vendas no período")

    def _render_day_history(self) -> None:
        """Preenche a tabela com um registro por dia, do mais recente ao antigo."""
        self._days_tree.delete(*self._days_tree.get_children())
        historico = self._database.daily_history(
            days=90,
            include_pending=self._settings.include_pending,
            **self._escopo_diario(),
        )
        if not historico:
            return

        # A variação compara com o dia imediatamente anterior, por isso o
        # cálculo acontece em ordem crescente e só a exibição é invertida.
        linhas: list[tuple[tuple[Any, ...], str]] = []
        for indice, dia in enumerate(historico):
            anterior = historico[indice - 1].robux if indice else 0
            if anterior > 0:
                variacao = (dia.robux - anterior) / anterior * 100
                texto_var = f"{'▲' if variacao >= 0 else '▼'} {abs(variacao):.0f}%"
                marca = "alta" if variacao >= 0 else "queda"
            else:
                texto_var, marca = "—", ""
            if not dia.is_closed:
                texto_var += " (parcial)"
                marca = "hoje"

            linhas.append(
                (
                    (
                        dia.day.strftime("%d/%m/%Y"),
                        format_robux(dia.robux),
                        self._settings.money_text(dia.robux) or "—",
                        texto_var,
                        dia.sales_count,
                        format_robux(round(dia.average_sale)),
                        format_robux(dia.best_sale),
                        dia.top_type,
                        format_robux(dia.balance_end) if dia.balance_end is not None else "—",
                    ),
                    marca,
                )
            )

        for valores, marca in reversed(linhas):
            self._days_tree.insert("", "end", values=valores, tags=(marca,) if marca else ())

    def _export_daily_history(self) -> None:
        """Exporta o histórico diário em CSV — um registro por dia."""
        historico = self._database.daily_history(
            days=3650,
            include_pending=self._settings.include_pending,
            **self._escopo_diario(),
        )
        if not historico:
            messagebox.showinfo(APP_NAME, "Ainda não há histórico diário gravado.")
            return

        stamp = to_timezone(now_utc(), self._settings.timezone).strftime("%Y%m%d")
        caminho = filedialog.asksaveasfilename(
            title="Exportar histórico diário",
            defaultextension=".csv",
            initialdir=str(self._settings.export_dir),
            initialfile=f"robux_historico_diario_{stamp}.csv",
            filetypes=[("CSV", "*.csv")],
        )
        if not caminho:
            return

        try:
            with Path(caminho).open("w", encoding="utf-8-sig", newline="") as arquivo:
                escritor = csv.writer(arquivo, delimiter=";")
                moeda = self._settings.money_currency
                escritor.writerow(
                    [
                        "dia", "robux", f"valor_{moeda.lower()}", "vendas",
                        "media_por_venda", "maior_venda",
                        "itens_distintos", "tipo_top", "saldo_fim", "pendente_fim",
                        "liberado", "encerrado",
                    ]
                )
                for dia in historico:
                    escritor.writerow(
                        [
                            dia.day.isoformat(),
                            dia.robux,
                            round(self._settings.robux_to_money(dia.robux), 2),
                            dia.sales_count,
                            round(dia.average_sale, 2),
                            dia.best_sale,
                            dia.unique_items,
                            dia.top_type,
                            dia.balance_end if dia.balance_end is not None else "",
                            dia.pending_end if dia.pending_end is not None else "",
                            dia.released,
                            "sim" if dia.is_closed else "não",
                        ]
                    )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, f"Falha ao exportar:\n{exc}")
            return

        messagebox.showinfo(APP_NAME, f"{len(historico)} dias exportados para:\n{caminho}")

    def _render_type_breakdown(self, stats: SaleStats) -> None:
        """Preenche a aba "Por Tipo"."""
        self._types_tree.delete(*self._types_tree.get_children())
        for indice, breakdown in enumerate(stats.by_type):
            average = breakdown.total_robux / breakdown.sale_count if breakdown.sale_count else 0
            self._types_tree.insert(
                "",
                "end",
                values=(
                    breakdown.item_type,
                    format_robux(breakdown.total_robux),
                    breakdown.sale_count,
                    f"{breakdown.share(stats.total_robux):.1f}%",
                    format_robux(round(average)),
                ),
                tags=("odd",) if indice % 2 else (),
            )

    def _reload_history(self) -> None:
        """Recarrega a aba "Histórico" a partir do banco."""
        self._history_tree.delete(*self._history_tree.get_children())
        tz_name = self._settings.timezone
        for indice, entry in enumerate(self._database.history(limit=200)):
            try:
                window = (
                    f"{format_datetime(datetime.fromisoformat(entry['window_start_utc']), tz_name)}"
                    f"  →  "
                    f"{format_datetime(datetime.fromisoformat(entry['window_end_utc']), tz_name)}"
                )
                when = format_datetime(datetime.fromisoformat(entry["finished_utc"]), tz_name)
            except (ValueError, KeyError):  # pragma: no cover
                window, when = "—", "—"
            self._history_tree.insert(
                "",
                "end",
                values=(
                    when,
                    window,
                    entry.get("sales_found", 0),
                    entry.get("new_sales", 0),
                    format_robux(entry.get("total_robux", 0)),
                    f"{entry.get('duration_ms', 0) / 1000:.1f}s",
                    (entry.get("message") or entry.get("status") or "ok")[:120],
                ),
                tags=("odd",) if indice % 2 else (),
            )

    def _announce_migrations(self) -> None:
        """Conta ao usuário o que uma migração mudou no comportamento dele.

        Mexer no horário de reinício sem avisar seria pior do que não migrar:
        os números do dia mudariam do nada.
        """
        mensagens = self._settings_manager.pending_messages
        if not mensagens:
            return
        # A mudança de limite de dia refaz todo o histórico diário.
        self._database.set_setting("needs_daily_rebuild", "1")
        messagebox.showinfo(APP_NAME, "\n\n".join(mensagens))

    def _backfill_if_needed(self) -> None:
        """Recupera as vendas do tempo em que o aplicativo ficou fechado.

        Sem isto, um dia em que o app não estava aberto no fim da noite fica
        com o total truncado para sempre: a coleta seguinte só olha o período
        corrente e descarta tudo que é mais antigo. Aqui a lacuna entre a
        última coleta e agora é detectada e buscada de propósito.
        """
        if not self._settings.backfill_on_start:
            return

        ultima = self._database.get_setting("last_collection_utc")
        if not ultima:
            return  # primeira execução: não há lacuna a recuperar

        try:
            desde = datetime.fromisoformat(ultima)
        except ValueError:
            return

        agora = now_utc()
        lacuna = agora - desde
        # Menos de 20 minutos é o intervalo normal entre coletas, não uma lacuna.
        if lacuna < timedelta(minutes=20):
            return

        teto = timedelta(days=self._settings.backfill_max_days)
        inicio = max(desde - timedelta(hours=1), agora - teto)
        horas = int(lacuna.total_seconds() // 3600)
        self._run_backfill(inicio, agora, motivo=f"{horas}h sem coletar")

    def _run_backfill(self, inicio: datetime, fim: datetime, *, motivo: str = "") -> None:
        """Dispara a recuperação numa thread separada."""
        if self._busy.is_set():
            return
        self._busy.set()
        self._refresh_button.configure(state="disabled", text="Recuperando…")
        self._set_status(
            f"Recuperando vendas de {format_datetime(inicio, self._settings.timezone)} "
            f"em diante ({motivo})…",
            ACCENT_PENDING,
        )

        def worker() -> None:
            try:
                vendas, avisos = self._collector.backfill(
                    inicio,
                    fim,
                    progress=lambda m, f: self._queue.put(_Message("progress", m, f)),
                )
                novas = self._database.upsert_sales(vendas)
                dias = self._database.resnapshot_range(
                    inicio,
                    fim,
                    tz_name=self._settings.timezone,
                    reset_time=self._settings.daily_reset_time,
                    include_pending=self._settings.include_pending,
                )
                self._queue.put(
                    _Message(
                        "backfill",
                        (len(vendas), novas, dias, avisos),
                    )
                )
            except Exception as exc:  # noqa: BLE001
                _LOGGER.exception("Falha na recuperação")
                self._queue.put(_Message("error", exc))

        threading.Thread(target=worker, name="backfill", daemon=True).start()

    def _on_backfill_done(self, payload: tuple[int, int, int, list[str]]) -> None:
        """Fecha a recuperação e recarrega as telas com o histórico corrigido."""
        encontradas, novas, dias, avisos = payload
        self._busy.clear()
        self._refresh_button.configure(state="normal", text="Atualizar agora")
        self._progress.set(0)

        if novas:
            texto = (
                f"Recuperadas {novas} venda(s) que faltavam · "
                f"{dias} dia(s) recalculado(s)."
            )
            cor = ACCENT_GOOD
        else:
            texto = f"Nada faltando: {encontradas} venda(s) conferida(s)."
            cor = INK_MUTED
        if avisos:
            texto += " | " + " | ".join(avisos)[:120]
            cor = ACCENT_WARN

        self._set_status(texto, cor)
        self._load_from_database()
        self.refresh()

    def _manual_backfill(self) -> None:
        """Botão "Recuperar dias anteriores" da aba Comparativo."""
        dias = self._settings.backfill_max_days
        if not messagebox.askyesno(
            APP_NAME,
            f"Buscar no Roblox todas as vendas dos últimos {dias} dias e "
            "recalcular o histórico?\n\n"
            "Use isto se o aplicativo ficou fechado e algum dia ficou com o "
            "total incompleto. Pode levar um pouco, dependendo do volume.",
        ):
            return
        agora = now_utc()
        self._run_backfill(agora - timedelta(days=dias), agora, motivo="pedido manual")

    def _rebuild_history_if_needed(self) -> None:
        """Reconstrói o histórico diário depois de uma migração de schema.

        Quem já usava o app não deve abrir a aba Comparativo e encontrar tudo
        vazio: todas as vendas que já estão no banco viram fechamento diário
        retroativamente, uma vez só.
        """
        if self._database.get_setting("needs_daily_rebuild") != "1":
            return
        try:
            self._set_status("Reconstruindo o histórico diário…", INK_MUTED)
            dias = self._database.rebuild_daily_stats(
                tz_name=self._settings.timezone,
                reset_time=self._settings.daily_reset_time,
                include_pending=self._settings.include_pending,
            )
            self._database.set_setting("needs_daily_rebuild", "0")
            self._set_status(f"Histórico diário reconstruído ({dias} dias).", ACCENT_GOOD)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao reconstruir o histórico diário")

    def _load_from_database(self) -> None:
        """Mostra os dados já gravados antes da primeira coleta on-line.

        Evita a janela ficar vazia enquanto a rede responde — e permite
        consultar o histórico mesmo offline.
        """
        try:
            window_start, window_end = self._settings.current_window()
            sales = self._database.sales_between(
                window_start,
                window_end,
                include_pending=self._settings.include_pending,
                source_id=self._settings.focus,
            )
            stats = SaleStats.from_sales(
                sales, window_start=window_start, window_end=window_end
            )
            # Sempre repopula, inclusive com lista vazia: ao virar o dia (ou ao
            # trocar de modo) a tela precisa limpar o período anterior.
            self._table.set_sales(sales, self._settings.timezone)
            self._render_recent_sales(sales)
            self._queue_charts(sales, window_start, window_end)
            self._render_type_breakdown(stats)
            self._hero_caption.configure(
                text="Dados salvos no computador — atualizando…"
                if sales
                else "Período novo. Nenhuma venda ainda."
            )
            self._card_count.update_values(
                str(stats.sale_count), "dados salvos" if sales else "novo período"
            )
            self._card_average.update_values(
                format_robux(round(stats.average_robux)), "Robux por venda"
            )
            self._card_highest.update_values(
                format_robux(stats.highest.robux if stats.highest else 0),
                (stats.highest.item_name[:34] if stats.highest else "—"),
            )
            self._card_lowest.update_values(
                format_robux(stats.lowest.robux if stats.lowest else 0),
                (stats.lowest.item_name[:34] if stats.lowest else "—"),
            )
            self._render_balances(self._database.latest_balances())
            self._update_comparison_strip(stats.total_robux)
            self._reload_trend(stats.total_robux)
            self._reload_ranking()
            self._update_goal_bar(stats.total_robux)
            self._reload_history()
            self._refresh_source_picker()
            if self._is_visible("saldos", "comparar"):
                self._reload_breakdown()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao carregar dados locais")

    # ------------------------------------------------------------------
    # Atualização automática
    # ------------------------------------------------------------------

    def _apply_window_mode_labels(self) -> None:
        """Ajusta os rótulos que dependem do modo de janela."""
        periodo = self._settings.window_description
        self._window_label.configure(
            text=(
                f"Dia · zera às {self._settings.daily_reset_time}"
                if self._settings.is_daily
                else f"Janela rolante · {periodo}"
            )
        )
        self._hero_title.configure(text=periodo.upper())

    def _schedule_auto_refresh(self) -> None:
        """(Re)agenda a próxima coleta automática.

        Quando um grupo ficou pela metade (grande demais para uma coleta só), a
        próxima é antecipada: não faz sentido esperar 5 minutos parados sabendo
        que há dado faltando. O intervalo curto é maior que a janela típica de
        rate limit do Roblox, então ele dá tempo do limite se renovar sem
        transformar a espera num tempo morto.

        Assim que a varredura fecha, o ritmo normal volta sozinho.
        """
        if self._auto_job is not None:
            self.after_cancel(self._auto_job)
            self._auto_job = None

        if not self._settings.auto_refresh_enabled:
            self._next_refresh_at = None
            self._countdown_label.configure(text="Coleta automática desligada")
            return

        interval_ms = self._settings.refresh_interval_ms
        if self._catching_up:
            interval_ms = min(interval_ms, _INTERVALO_ALCANCANDO_MS)

        self._next_refresh_at = now_utc() + timedelta(milliseconds=interval_ms)
        self._auto_job = self.after(interval_ms, self.refresh)
        _LOGGER.debug("Próxima coleta automática em %.0f s", interval_ms / 1000)

    def _tick(self) -> None:
        """Roda a cada segundo: contadores e o disparo do reinício diário."""
        if self._busy.is_set():
            self._countdown_label.configure(text="Coletando…")
        elif self._next_refresh_at is not None:
            remaining = max(0, int((self._next_refresh_at - now_utc()).total_seconds()))
            self._countdown_label.configure(
                text=f"Próxima coleta em {remaining // 60:02d}:{remaining % 60:02d}"
            )

        self._check_daily_reset()

        if self._last_update_utc is not None:
            self._updated_label.configure(
                text=(
                    f"Última atualização: "
                    f"{format_time(self._last_update_utc, self._settings.timezone)} "
                    f"({humanize_delta(self._last_update_utc)})"
                )
            )
        self._tick_job = self.after(1000, self._tick)

    def _check_daily_reset(self) -> None:
        """Zera a contagem no instante do reinício e recoleta na hora.

        Sem isso, logo depois da meia-noite a tela continuaria mostrando o
        total do dia anterior até o ciclo automático rodar (até 5 minutos
        depois). Aqui a virada é detectada com no máximo 1 segundo de atraso:
        os cartões vão a zero imediatamente e uma coleta é disparada.
        """
        proximo = self._settings.next_reset_at()
        if proximo is None:  # modo rolante: não existe reinício
            self._reset_label.configure(text="")
            self._next_reset_at = None
            return

        agora = now_utc()
        if self._next_reset_at is not None and agora >= self._next_reset_at:
            _LOGGER.info("Reinício diário atingido — zerando a contagem.")
            # Antes de zerar, congela o dia que acabou no histórico.
            self._close_previous_day()
            self._clear_period_cards()
            self._set_status("Novo dia iniciado — recoletando…", ACCENT_PENDING)
            self.refresh()

        self._next_reset_at = proximo
        restante = max(0, int((proximo - agora).total_seconds()))
        horas, resto = divmod(restante, 3600)
        self._reset_label.configure(
            text=f"Zera em {horas:02d}:{resto // 60:02d}:{resto % 60:02d}"
        )

    def _clear_period_cards(self) -> None:
        """Zera os números do período (o saldo não muda: ele não é do período)."""
        # A faixa é recalculada junto: o que era "hoje" virou "ontem".
        self._update_comparison_strip(0)
        self._hero_caption.configure(text="Período novo — a contagem recomeçou.")
        self._card_count.update_values("0", "novo período")
        self._card_average.update_values("0", "—")
        self._card_highest.update_values("0", "—")
        self._card_lowest.update_values("0", "—")
        self._table.set_sales([], self._settings.timezone)
        self._render_recent_sales([])

    # ------------------------------------------------------------------
    # Ações da aba Configurações
    # ------------------------------------------------------------------

    def _on_mode_change(self) -> None:
        """Habilita só o campo que faz sentido no modo escolhido e explica o efeito."""
        modo = _LABEL_TO_MODE.get(self._mode_var.get(), "daily")
        diario = modo == "daily"

        self._reset_time_entry.configure(state="normal" if diario else "disabled")
        self._window_entry.configure(state="disabled" if diario else "normal")

        if diario:
            hora = self._reset_time_var.get().strip() or "00:00"
            texto = (
                f"A contagem vai do último reinício até agora e ZERA todo dia às {hora}. "
                "Ex.: às 23:59 o total é do dia inteiro; um minuto depois, às 00:00, "
                "volta a zero e começa de novo. O app detecta a virada em até 1 segundo, "
                "zera os cartões e já faz uma coleta nova."
            )
        else:
            texto = (
                "A contagem é sempre das últimas N horas a partir de agora, atravessando "
                "a virada do dia sem zerar. Ex.: às 00:30 de 25/07 com 24 h, a janela vai "
                "de 24/07 00:30 até 25/07 00:30."
            )
        self._mode_hint.configure(text=texto)

    def _add_account(self) -> None:
        """Cria uma conta vazia e desenha o cartão dela."""
        self._apply_form_to_settings()
        account = self._settings.add_account()
        self._settings_manager.save(self._settings)
        self._render_account_cards()
        self._set_status(f"Conta '{account.label}' criada. Cole o cookie dela.", ACCENT_GOOD)

    def _remove_account(self, account: Any) -> None:
        """Remove uma conta após confirmação."""
        if not messagebox.askyesno(
            APP_NAME,
            f"Remover a conta '{account.label}'?\n\n"
            "As vendas já gravadas no banco continuam lá; só a configuração é apagada.",
        ):
            return
        self._apply_form_to_settings()
        self._settings.remove_account(account.account_id)
        self._collector.invalidate_session(account.account_id)
        self._settings_manager.save(self._settings)
        self._render_account_cards()
        self._set_status(f"Conta '{account.label}' removida.", ACCENT_WARN)

    def _import_cookie(self, account: Any, card: AccountCard) -> None:
        """Importa o cookie do navegador local para uma conta (browser_cookie3).

        Só consegue trazer a conta que está logada no navegador no momento —
        para uma segunda conta, faça login nela em outro navegador (ou copie o
        cookie manualmente pelo DevTools).
        """
        try:
            cookie = CookieProvider(self._settings).from_browser()
        except RobuxMonitorError as exc:
            messagebox.showerror(APP_NAME, exc.user_message)
            return
        card.set_cookie(cookie)
        messagebox.showinfo(
            APP_NAME,
            f"Cookie importado para '{account.label}'.\n\n"
            "Clique em 'Testar' para confirmar de qual conta ele é, e depois em "
            "'Salvar configurações'.",
        )

    def _test_connection(self, account: Any) -> None:
        """Valida o cookie de uma conta numa thread separada."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)
        self._collector.invalidate_session(account.account_id)

        def worker() -> None:
            try:
                message = self._collector.test_connection(account)
                self._queue.put(_Message("identity", account.account_id))
                self._queue.put(_Message("info", message))
            except Exception as exc:  # noqa: BLE001
                self._queue.put(_Message("error", exc))

        self._set_status(f"Testando '{account.label}'…", INK_MUTED)
        threading.Thread(target=worker, name="test-conn", daemon=True).start()

    def _test_all_connections(self) -> None:
        """Testa todas as contas cadastradas, uma a uma, em background."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)
        accounts = list(self._settings.accounts)
        if not accounts:
            messagebox.showinfo(APP_NAME, "Nenhuma conta cadastrada.")
            return

        def worker() -> None:
            linhas: list[str] = []
            for account in accounts:
                try:
                    self._collector.invalidate_session(account.account_id)
                    linhas.append("✓ " + self._collector.test_connection(account))
                    self._queue.put(_Message("identity", account.account_id))
                except RobuxMonitorError as exc:
                    linhas.append(f"✗ '{account.label}': {exc.user_message}")
                except Exception as exc:  # noqa: BLE001
                    linhas.append(f"✗ '{account.label}': {exc}")
            self._queue.put(_Message("info", "\n".join(linhas)))

        self._set_status(f"Testando {len(accounts)} conta(s)…", INK_MUTED)
        threading.Thread(target=worker, name="test-all", daemon=True).start()

    def _load_groups(self, account: Any) -> None:
        """Busca os grupos visíveis pelo cookie de uma conta."""
        self._apply_form_to_settings()
        self._settings_manager.save(self._settings)

        def worker() -> None:
            try:
                grupos = self._collector.available_groups(account)
                self._queue.put(_Message("groups", (account.account_id, grupos)))
            except Exception as exc:  # noqa: BLE001
                self._queue.put(_Message("error", exc))

        self._set_status(f"Buscando grupos de '{account.label}'…", INK_MUTED)
        threading.Thread(target=worker, name="load-groups", daemon=True).start()

    def _on_groups(self, payload: tuple[str, Sequence[Any]]) -> None:
        """Atualiza o cache de nomes da conta e redesenha as caixas."""
        account_id, groups = payload
        account = self._settings.account_by_id(account_id)
        if account is None:
            return
        account.group_names = {str(g.target_id): g.name for g in groups}
        self._settings_manager.save(self._settings)

        card = self._card_for(account_id)
        if card is not None:
            card.render_groups()
        self._set_status(
            f"{len(groups)} grupos encontrados em '{account.label}'.", ACCENT_GOOD
        )

    def _on_identity(self, account_id: str) -> None:
        """Mostra no cartão o nome da conta descoberto no teste de conexão."""
        account = self._settings.account_by_id(account_id)
        card = self._card_for(account_id)
        if account is not None and card is not None and account.user_name:
            card.set_identity(f"({account.user_name} · ID {account.user_id})")

    def _choose_db(self) -> None:
        path = filedialog.asksaveasfilename(
            title="Escolher banco de dados",
            defaultextension=".db",
            initialfile=Path(self._db_var.get()).name or "robux_monitor.db",
            filetypes=[("SQLite", "*.db"), ("Todos", "*.*")],
        )
        if path:
            self._db_var.set(path)

    def _choose_export_dir(self) -> None:
        path = filedialog.askdirectory(title="Pasta de exportação")
        if path:
            self._export_var.set(path)

    def _apply_form_to_settings(self) -> None:
        """Copia os valores dos widgets para o objeto de configuração."""
        settings = self._settings
        for card in getattr(self, "_account_cards", []):
            card.apply_to_config()

        settings.fetch_balances = bool(self._balance_var.get())
        settings.incremental_collection = bool(self._incremental_var.get())
        settings.desktop_notifications = bool(self._desktop_notif_var.get())
        settings.alert_pending_released = bool(self._alert_released_var.get())
        settings.alert_session_errors = bool(self._alert_session_var.get())
        settings.minimize_to_tray = bool(self._tray_var.get())
        settings.encrypt_cookies = bool(self._encrypt_var.get())
        settings.alert_drop_enabled = bool(self._alert_drop_var.get())
        settings.alert_stalled_items = bool(self._alert_stalled_var.get())
        settings.web_enabled = bool(self._web_var.get())
        settings.web_tunnel = bool(self._tunnel_var.get())
        settings.web_password = self._web_pass_var.get().strip()
        settings.report_frequency = _LABEL_TO_REPORT.get(
            self._report_freq_var.get(), settings.report_frequency
        )
        if self._report_weekday_var.get() in _WEEKDAY_LABELS:
            settings.report_weekday = _WEEKDAY_LABELS.index(self._report_weekday_var.get())
        settings.show_money = bool(self._show_money_var.get())
        settings.money_currency = self._currency_var.get().strip().upper() or "USD"
        settings.discord_webhook_url = self._webhook_var.get().strip()
        for atributo, variavel in (
            ("alert_sale_threshold", self._alert_sale_var),
            ("daily_goal_robux", self._goal_var),
            ("alert_released_threshold", self._released_var),
            ("alert_drop_percent", self._drop_percent_var),
            ("alert_drop_min_hours", self._drop_hours_var),
            ("alert_stalled_days", self._stalled_days_var),
            ("report_top_items", self._report_top_var),
            ("web_port", self._web_port_var),
        ):
            try:
                setattr(settings, atributo, int(float(variavel.get() or 0)))
            except ValueError:
                variavel.set(str(getattr(settings, atributo)))

        for atributo, variavel in (
            ("devex_usd_per_100k", self._devex_var),
            ("usd_to_brl", self._usd_brl_var),
        ):
            try:
                setattr(settings, atributo, float(variavel.get().replace(",", ".") or 0))
            except ValueError:
                variavel.set(f"{getattr(settings, atributo):g}")

        settings.window_mode = _LABEL_TO_MODE.get(self._mode_var.get(), settings.window_mode)
        settings.daily_reset_time = self._reset_time_var.get().strip() or "00:00"
        settings.timezone = self._timezone_var.get().strip() or settings.timezone
        settings.auto_refresh_enabled = bool(self._auto_var.get())
        settings.include_pending = bool(self._pending_setting_var.get())
        settings.enrich_asset_types = bool(self._enrich_var.get())
        settings.use_playwright_fallback = bool(self._playwright_var.get())
        settings.database_path = self._db_var.get().strip() or settings.database_path
        settings.export_directory = self._export_var.get().strip() or settings.export_directory

        try:
            settings.refresh_interval_minutes = int(float(self._interval_var.get()))
        except ValueError:
            self._interval_var.set(str(settings.refresh_interval_minutes))
        try:
            settings.window_hours = float(self._window_var.get().replace(",", "."))
        except ValueError:
            self._window_var.set(str(settings.window_hours))

    def _save_settings(self) -> None:
        """Persiste as configurações e reaplica o que muda em tempo de execução."""
        previous_db = self._settings.database_path
        self._apply_form_to_settings()
        warnings = self._settings_manager.save(self._settings)

        # Trocar o cookie invalida a sessão; trocar o banco exige reabrir.
        self._collector.invalidate_session()
        if previous_db != self._settings.database_path:
            self._database.close()
            self._database = Database(self._settings.database_file)
            self._alerts = AlertEngine(self._settings, self._database)
            self._reports = ReportEngine(self._settings, self._database)
            self._load_from_database()

        self._schedule_auto_refresh()
        self._render_account_cards()
        # A validação pode ter normalizado o horário ("6" -> "06:00").
        self._reset_time_var.set(self._settings.daily_reset_time)
        self._mode_var.set(_MODE_TO_LABEL[self._settings.window_mode])
        self._on_mode_change()
        self._apply_window_mode_labels()
        # Trocar de modo muda a janela: recarrega do banco e recoleta.
        self._next_reset_at = None
        self._load_from_database()
        # Reaplica o fuso na tabela sem perder as vendas escondidas pelos filtros.
        self._table.set_sales(self._table.all_sales, self._settings.timezone)

        if warnings:
            messagebox.showwarning(APP_NAME, "Configurações salvas com avisos:\n\n" + "\n".join(warnings))
        else:
            messagebox.showinfo(APP_NAME, "Configurações salvas.")
        self._set_status("Configurações salvas.", ACCENT_GOOD)

    # ------------------------------------------------------------------
    # Exportação
    # ------------------------------------------------------------------

    def _export(self, kind: str) -> None:
        """Exporta as vendas visíveis (respeitando os filtros da tabela)."""
        sales = self._table.visible_sales
        if not sales:
            messagebox.showinfo(APP_NAME, "Não há vendas para exportar.")
            return

        extensions = {
            "csv": (".csv", [("CSV", "*.csv")]),
            "xlsx": (".xlsx", [("Excel", "*.xlsx")]),
            "json": (".json", [("JSON", "*.json")]),
        }
        extension, filetypes = extensions[kind]
        stamp = to_timezone(now_utc(), self._settings.timezone).strftime("%Y%m%d_%H%M")
        path_text = filedialog.asksaveasfilename(
            title="Exportar vendas",
            defaultextension=extension,
            initialdir=str(self._settings.export_dir),
            initialfile=f"robux_24h_{stamp}{extension}",
            filetypes=filetypes,
        )
        if not path_text:
            return

        path = Path(path_text)
        exporter = SalesExporter(self._settings.timezone)

        # O resumo do arquivo é calculado a partir das vendas que estão saindo,
        # e não do total da última coleta. Se um grupo está em foco (ou a tabela
        # tem um filtro aplicado), o arquivo levaria uma folha de resumo falando
        # de um conjunto maior que a lista logo ao lado dela.
        janela = self._settings.current_window()
        stats = SaleStats.from_sales(sales, window_start=janela[0], window_end=janela[1])
        try:
            if kind == "csv":
                exporter.to_csv(sales, path)
            elif kind == "xlsx":
                exporter.to_excel(sales, path, stats)
            else:
                exporter.to_json(sales, path, stats)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.exception("Falha ao exportar")
            messagebox.showerror(APP_NAME, f"Falha ao exportar:\n{exc}")
            return

        self._set_status(f"Exportado para {path}", ACCENT_GOOD)
        messagebox.showinfo(APP_NAME, f"Arquivo salvo em:\n{path}")

    def _export_charts(self) -> None:
        directory = filedialog.askdirectory(
            title="Onde salvar os gráficos", initialdir=str(self._settings.export_dir)
        )
        if not directory:
            return
        try:
            if not self._ensure_charts():
                messagebox.showerror(APP_NAME, "Os gráficos ainda não foram carregados.")
                return
            self._flush_chart_data()
            paths = self._charts.export_png(directory)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(APP_NAME, f"Falha ao salvar gráficos:\n{exc}")
            return
        messagebox.showinfo(APP_NAME, "Gráficos salvos:\n" + "\n".join(paths))

    # ------------------------------------------------------------------
    # Diversos
    # ------------------------------------------------------------------

    def _set_status(self, message: str, color: str = INK_MUTED) -> None:
        self._status_label.configure(text=message, text_color=color)

    def _start_web_if_enabled(self) -> None:
        """Sobe o site na abertura, se ele estava ligado da última vez."""
        if not self._settings.web_enabled:
            return
        try:
            self._apply_web_state()
        except Exception:  # noqa: BLE001 - o app vale mesmo sem o site
            _LOGGER.exception("Falha ao subir o site na abertura")

    def _on_close(self) -> None:
        """Fecha a janela — ou apenas esconde, se a bandeja estiver ativa."""
        if self._tray is not None and not getattr(self, "_closing", False):
            self._hide_window()
            return

        _LOGGER.info("Encerrando aplicação…")
        if self._tray is not None:
            self._tray.stop()
        for job in (self._auto_job, self._tick_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:  # noqa: BLE001 # pragma: no cover
                    pass
        # O túnel é um processo externo: se não for encerrado aqui, ele
        # continua vivo depois da janela fechar, com o endereço público no ar
        # apontando para um servidor que não existe mais.
        try:
            self._stop_tunnel()
            if self._web_server is not None:
                self._web_server.stop()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha ao encerrar o site")
        try:
            self._collector.close()
            self._database.close()
        finally:
            self.destroy()


def run(settings_manager: SettingsManager) -> None:
    """Cria e roda a janela principal."""
    app = RobuxMonitorApp(settings_manager)
    app.mainloop()
