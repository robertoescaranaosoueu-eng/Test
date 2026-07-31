"""Modelos de domínio tipados.

Todas as estruturas são ``dataclasses`` imutáveis (``frozen=True``) sempre que
possível, o que evita mutações acidentais entre a thread de coleta e a thread
da interface.

Convenção de datas: :attr:`Sale.created_utc` é SEMPRE um ``datetime`` *aware*
em UTC. A conversão para ``America/Sao_Paulo`` acontece só na exibição, via
:meth:`Sale.created_local`.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import lru_cache
from typing import Any, Iterable, Literal, Mapping

from .utils import UTC, format_robux, now_utc, parse_roblox_datetime, safe_int, to_timezone

__all__ = [
    "TargetKind",
    "TransactionTarget",
    "Sale",
    "BalanceSnapshot",
    "DayStats",
    "PeriodComparison",
    "TrendSummary",
    "TypeBreakdown",
    "SaleStats",
    "CollectionResult",
    "ASSET_TYPE_NAMES",
    "UGC_ASSET_TYPE_IDS",
    "TYPE_DISPLAY_ORDER",
    "normalize_item_type",
]

TargetKind = Literal["User", "Group"]

# ---------------------------------------------------------------------------
# Tabelas de tipos do Roblox
# ---------------------------------------------------------------------------

#: ``AssetTypeId`` -> nome legível. Usado no enriquecimento opcional feito pelo
#: scraper (``economy.roblox.com/v2/assets/{id}/details``), já que o endpoint de
#: transações devolve apenas ``details.type == "Asset"`` para itens do catálogo.
ASSET_TYPE_NAMES: dict[int, str] = {
    1: "Imagem",
    2: "T-Shirt",
    3: "Áudio",
    4: "Mesh",
    5: "Script",
    8: "Chapéu",
    9: "Lugar",
    10: "Modelo",
    11: "Camisa",
    12: "Calça",
    13: "Decal",
    17: "Cabeça",
    18: "Rosto",
    19: "Gear",
    21: "Badge",
    24: "Animação",
    32: "Pacote",
    34: "Game Pass",
    38: "Plugin",
    40: "MeshPart",
    41: "Acessório de Cabelo",
    42: "Acessório de Rosto",
    43: "Acessório de Pescoço",
    44: "Acessório de Ombro",
    45: "Acessório Frontal",
    46: "Acessório nas Costas",
    47: "Acessório de Cintura",
    59: "Emote",
    61: "Pacote de Texturas",
    62: "T-Shirt (UGC)",
    63: "Camisa (UGC)",
    64: "Calça (UGC)",
    65: "Jaqueta (UGC)",
    66: "Suéter (UGC)",
    67: "Shorts (UGC)",
    68: "Sapato Esquerdo",
    69: "Sapato Direito",
    70: "Vestido/Saia",
    71: "Família de Fonte",
    72: "Fonte",
    74: "Sobrancelha",
    75: "Cílios",
    76: "Animação de Humor",
    77: "Cabeça Dinâmica",
    78: "Personagem",
    79: "Cabeça Dinâmica",
}

#: ``AssetTypeId`` considerados UGC (itens de avatar criados por usuários).
UGC_ASSET_TYPE_IDS: frozenset[int] = frozenset(
    {8, 17, 18, 41, 42, 43, 44, 45, 46, 47, 59, 62, 63, 64, 65, 66, 67, 68, 69, 70, 74, 75, 76, 77, 78, 79}
)

#: Ordem fixa de exibição/cor dos tipos. A cor de cada tipo nos gráficos é
#: derivada desta lista, e não do ranking do momento — assim, ao filtrar, os
#: tipos que sobram mantêm exatamente a mesma cor de antes.
TYPE_DISPLAY_ORDER: tuple[str, ...] = (
    "UGC",
    "Game Pass",
    "Camisa",
    "Calça",
    "T-Shirt",
    "Bundle",
    "Produto do Desenvolvedor",
    "Assinatura",
    "Servidor Privado",
    "Lugar",
    "Áudio",
    "Plugin",
    "Modelo",
    "Outro",
)

#: ``details.type`` devolvido pela API -> rótulo normalizado da aplicação.
_RAW_TYPE_MAP: dict[str, str] = {
    "gamepass": "Game Pass",
    "game pass": "Game Pass",
    "bundle": "Bundle",
    "developerproduct": "Produto do Desenvolvedor",
    "developer product": "Produto do Desenvolvedor",
    "product": "Produto do Desenvolvedor",
    "place": "Lugar",
    "subscription": "Assinatura",
    "usersubscription": "Assinatura",
    "privateserver": "Servidor Privado",
    "privateservers": "Servidor Privado",
    "shirt": "Camisa",
    "pants": "Calça",
    "tshirt": "T-Shirt",
    "t-shirt": "T-Shirt",
    "audio": "Áudio",
    "plugin": "Plugin",
    "model": "Modelo",
    "badge": "Badge",
    "group": "Grupo",
}

#: Rótulos que, vindos do enriquecimento por ``AssetTypeId``, são agrupados
#: como "UGC" na visão por tipo (o usuário pensa em UGC, não em "Acessório de
#: Cintura"). O nome detalhado continua guardado em :attr:`Sale.raw_type`.
_UGC_LABELS: frozenset[str] = frozenset(
    ASSET_TYPE_NAMES[type_id] for type_id in UGC_ASSET_TYPE_IDS if type_id in ASSET_TYPE_NAMES
)


@lru_cache(maxsize=512)
def normalize_item_type(raw_type: str | None, asset_type_id: int | None = None) -> str:
    """Converte o tipo bruto da API em um rótulo estável para agrupamento.

    A função é chamada uma vez por venda — milhares por coleta — mas o
    espaço de entradas é minúsculo: existem poucas dezenas de combinações
    ``(tipo bruto, AssetTypeId)`` no Roblox inteiro. O ``lru_cache`` transforma
    as buscas em dicionário e as operações de string numa única consulta de
    cache a partir da segunda ocorrência.

    Args:
        raw_type: valor de ``details.type`` (ex.: ``"Asset"``, ``"GamePass"``).
        asset_type_id: ``AssetTypeId`` obtido no enriquecimento, quando houver.

    Returns:
        Um dos rótulos de :data:`TYPE_DISPLAY_ORDER`.

    >>> normalize_item_type("GamePass")
    'Game Pass'
    >>> normalize_item_type("Asset", 41)   # Acessório de Cabelo
    'UGC'
    >>> normalize_item_type("Asset", 11)   # Camisa clássica
    'Camisa'
    """
    if asset_type_id is not None:
        if asset_type_id in UGC_ASSET_TYPE_IDS:
            return "UGC"
        label = ASSET_TYPE_NAMES.get(asset_type_id)
        if label:
            return "UGC" if label in _UGC_LABELS else label

    key = (raw_type or "").strip().lower()
    if not key:
        return "Outro"
    if key in _RAW_TYPE_MAP:
        return _RAW_TYPE_MAP[key]
    if key == "asset":
        # Sem enriquecimento não dá para saber o subtipo; "UGC" é a hipótese
        # mais provável para vendas de catálogo, mas marcamos como genérico
        # para não mentir na estatística.
        return "Item do Catálogo"
    return (raw_type or "Outro").strip() or "Outro"


# ---------------------------------------------------------------------------
# Alvos de coleta
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TransactionTarget:
    """Uma origem de transações: a conta do usuário ou um grupo.

    Carrega o ``account_id`` porque, com várias contas monitoradas ao mesmo
    tempo, é ele que diz qual sessão autenticada deve consultar este alvo.
    """

    kind: TargetKind
    target_id: int
    name: str = ""
    account_id: str = ""
    account_label: str = ""

    @property
    def api_path(self) -> str:
        """Trecho de caminho usado nos endpoints de economia."""
        return f"users/{self.target_id}" if self.kind == "User" else f"groups/{self.target_id}"

    @property
    def balance_path(self) -> str:
        """Endpoint de saldo (Robux disponíveis) deste alvo."""
        return f"v1/{self.api_path}/currency"

    @property
    def key(self) -> str:
        """Chave estável do alvo, usada para guardar o cursor incremental."""
        return f"{self.kind}:{self.target_id}"

    @property
    def label(self) -> str:
        """Rótulo amigável para logs e interface."""
        prefix = "Usuário" if self.kind == "User" else "Grupo"
        base = f"{prefix}: {self.name or self.target_id}"
        return f"{base} [{self.account_label}]" if self.account_label else base

    def __str__(self) -> str:  # pragma: no cover - conveniência
        return self.label


# ---------------------------------------------------------------------------
# Venda
# ---------------------------------------------------------------------------

#: Mapa vazio reutilizado no lugar de ``{}`` em campos ausentes.
_VAZIO: Mapping[str, Any] = {}

_TIPOS_GAMEPASS: frozenset[str] = frozenset({"gamepass", "game pass"})
_TIPOS_CATALOGO: frozenset[str] = frozenset(
    {"asset", "shirt", "pants", "tshirt", "t-shirt", "audio", "model", "plugin"}
)


@dataclass(frozen=True, slots=True)
class Sale:
    """Uma venda individual normalizada.

    Attributes:
        transaction_id: identificador estável da transação. Se a API não
            devolver um ``id``, geramos um hash determinístico dos campos —
            garantindo que a mesma venda nunca seja gravada duas vezes.
        created_utc: momento da venda, sempre *aware* em UTC.
        robux: Robux líquidos recebidos pelo criador.
    """

    transaction_id: str
    created_utc: datetime
    item_name: str
    item_type: str
    robux: int
    source_kind: TargetKind = "Group"
    source_id: int = 0
    source_name: str = ""
    item_id: int | None = None
    raw_type: str = ""
    asset_type_id: int | None = None
    is_pending: bool = False
    buyer_id: int | None = None
    buyer_name: str = ""
    item_url: str | None = None
    place_id: int | None = None
    account_id: str = ""
    account_label: str = ""

    # -- Conversões -------------------------------------------------------

    def created_local(self, tz_name: str) -> datetime:
        """Data/hora da venda no fuso *tz_name* (padrão da aplicação: SP)."""
        return to_timezone(self.created_utc, tz_name)

    @property
    def created_ts(self) -> int:
        """Epoch em segundos — usado como índice no SQLite."""
        return int(self.created_utc.timestamp())

    def within(self, start: datetime, end: datetime) -> bool:
        """``True`` se a venda está no intervalo ``[start, end]``.

        A comparação é feita em UTC, portanto é indiferente ao fuso em que
        *start* e *end* foram construídos — o que importa é o instante.
        """
        moment = self.created_utc
        return start.astimezone(UTC) <= moment <= end.astimezone(UTC)

    # -- Fábrica ----------------------------------------------------------

    @classmethod
    def from_api(
        cls,
        payload: Mapping[str, Any],
        target: TransactionTarget,
        *,
        asset_type_id: int | None = None,
    ) -> "Sale":
        """Constrói uma :class:`Sale` a partir do JSON da API de transações.

        Formato esperado (``economy.roblox.com/v2/{users|groups}/{id}/transactions``)::

            {
              "id": 123456789,
              "created": "2026-07-24T18:37:12.123Z",
              "isPending": false,
              "agent":   {"id": 1, "type": "User", "name": "Comprador"},
              "details": {"id": 987, "name": "Item", "type": "Asset",
                          "place": {"placeId": 5, "name": "Jogo"}},
              "currency": {"amount": 1000, "type": "Robux"}
            }

        O parser é tolerante: campos ausentes viram valores neutros em vez de
        quebrar a coleta inteira (requisito "mudanças na estrutura da página").
        """
        # `or _VAZIO` em vez de `or {}` evita alocar um dicionário novo por
        # campo ausente — são milhares de vendas por coleta.
        details: Mapping[str, Any] = payload.get("details") or _VAZIO
        currency: Mapping[str, Any] = payload.get("currency") or _VAZIO
        agent: Mapping[str, Any] = payload.get("agent") or _VAZIO
        place: Mapping[str, Any] = details.get("place") or _VAZIO

        created = parse_roblox_datetime(
            payload.get("created") or payload.get("createdUtc") or payload.get("date")
        )
        # Caminho rápido: na prática a API já manda inteiros aqui. `safe_int`
        # só entra quando o valor vem em outro formato — evita 3 chamadas de
        # função (com try/except dentro) por venda.
        valor = currency.get("amount")
        robux = valor if type(valor) is int else safe_int(valor, 0)  # noqa: E721
        valor = details.get("id")
        item_id = (valor if type(valor) is int else safe_int(valor, 0)) or None  # noqa: E721
        valor = place.get("placeId")
        place_id = (valor if type(valor) is int else safe_int(valor, 0)) or None  # noqa: E721

        bruto = details.get("type") or payload.get("transactionType") or ""
        raw_type = bruto.strip() if type(bruto) is str else str(bruto).strip()  # noqa: E721
        nome = details.get("name")
        item_name = (nome.strip() if type(nome) is str else str(nome or "").strip()) or "(sem nome)"  # noqa: E721

        raw_id = payload.get("id") or payload.get("idHash")
        transaction_id = (
            str(raw_id)
            if raw_id not in (None, "", 0)
            else cls._synthetic_id(target, created, item_id, item_name, robux, agent)
        )

        return cls(
            transaction_id=transaction_id,
            created_utc=created,
            item_name=item_name,
            item_type=normalize_item_type(raw_type, asset_type_id),
            robux=robux,
            source_kind=target.kind,
            source_id=target.target_id,
            source_name=target.name,
            item_id=item_id,
            raw_type=raw_type,
            asset_type_id=asset_type_id,
            is_pending=bool(payload.get("isPending", False)),
            buyer_id=safe_int(agent.get("id"), 0) or None,
            buyer_name=str(agent.get("name") or "").strip(),
            item_url=cls._build_url(raw_type, item_id, place_id),
            place_id=place_id,
            account_id=target.account_id,
            account_label=target.account_label,
        )

    def with_asset_type(self, asset_type_id: int | None) -> "Sale":
        """Cópia da venda com o subtipo de asset resolvido (pós-enriquecimento).

        Usa ``dataclasses.replace`` de propósito: assim, campos novos entram
        automaticamente na cópia sem precisar lembrar de atualizar este método.
        """
        if asset_type_id is None:
            return self
        return replace(
            self,
            asset_type_id=asset_type_id,
            item_type=normalize_item_type(self.raw_type, asset_type_id),
        )

    # -- Auxiliares privados ----------------------------------------------

    @staticmethod
    def _build_url(raw_type: str, item_id: int | None, place_id: int | None) -> str | None:
        """Monta o link público do item, quando existir um.

        Os conjuntos são constantes de módulo (``frozenset``) e a montagem usa
        concatenação em vez de ``str.format``: chamado uma vez por venda, o
        ``format`` sozinho respondia por uma fatia visível do parsing.
        """
        if item_id:
            key = raw_type.lower()
            if key in _TIPOS_GAMEPASS:
                return f"https://www.roblox.com/game-pass/{item_id}/"
            if key == "bundle":
                return f"https://www.roblox.com/bundles/{item_id}/"
            if key == "place":
                return f"https://www.roblox.com/games/{item_id}/"
            if key in _TIPOS_CATALOGO:
                return f"https://www.roblox.com/catalog/{item_id}/"
        # Produtos do desenvolvedor e servidores privados não têm página
        # própria: caímos no jogo em que foram vendidos.
        if place_id:
            return f"https://www.roblox.com/games/{place_id}/"
        return None

    @staticmethod
    def _synthetic_id(
        target: TransactionTarget,
        created: datetime,
        item_id: int | None,
        item_name: str,
        robux: int,
        agent: Mapping[str, Any],
    ) -> str:
        """Gera um ID determinístico quando a API não fornece um.

        Determinístico é essencial: a mesma venda coletada em execuções
        diferentes precisa produzir a mesma chave para o ``UNIQUE`` do SQLite
        impedir duplicatas.
        """
        seed = "|".join(
            (
                target.kind,
                str(target.target_id),
                created.astimezone(UTC).isoformat(),
                str(item_id or ""),
                item_name,
                str(robux),
                str(agent.get("id") or ""),
            )
        )
        return "syn_" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]


# ---------------------------------------------------------------------------
# Saldo
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BalanceSnapshot:
    """Saldo de Robux de um grupo (ou conta) num instante.

    São **dois números diferentes**, que a tela do Roblox mostra separados:

    * :attr:`robux` — o "Community Funds"/saldo disponível, de
      ``economy.roblox.com/v1/{groups|users}/{id}/currency``. É o que já dá
      para gastar ou sacar.
    * :attr:`pending_robux` — o "Pending Robux", de
      ``economy.roblox.com/v1/groups/{id}/revenue/summary/Day``. São as vendas
      já feitas que o Roblox ainda segura (normalmente alguns dias) antes de
      liberar. Costuma ser bem maior que o saldo disponível em grupos ativos.

    Quando a leitura falha (falta de permissão, por exemplo), o objeto ainda é
    criado com :attr:`error` preenchido: a interface mostra o motivo em vez de
    simplesmente omitir a linha. O pendente tem o seu próprio
    :attr:`pending_error`, porque ele vem de outro endpoint e pode falhar
    sozinho.
    """

    source_kind: TargetKind
    source_id: int
    source_name: str
    robux: int = 0
    pending_robux: int = 0
    captured_utc: datetime = field(default_factory=now_utc)
    account_id: str = ""
    account_label: str = ""
    error: str = ""
    pending_error: str = ""

    @property
    def ok(self) -> bool:
        """``True`` quando o saldo disponível foi lido com sucesso."""
        return not self.error

    @property
    def pending_ok(self) -> bool:
        """``True`` quando o valor pendente foi lido com sucesso."""
        return not self.pending_error

    @property
    def total_robux(self) -> int:
        """Disponível + pendente: o que o grupo tem a receber no total."""
        return self.robux + self.pending_robux

    @property
    def formatted(self) -> str:
        """Ex.: ``Meu Grupo: 11.993 Robux (+64.096 pendentes)``."""
        if self.error:
            return f"{self.source_name}: — ({self.error})"
        texto = f"{self.source_name}: {format_robux(self.robux)} Robux"
        if self.pending_robux:
            texto += f" (+{format_robux(self.pending_robux)} pendentes)"
        return texto


# ---------------------------------------------------------------------------
# Histórico diário
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DayStats:
    """Consolidado de **um dia**, gravado na tabela ``daily_stats``.

    Por que guardar isso, se dá para somar a tabela ``sales``? Três motivos
    práticos:

    * o número de um dia encerrado **não muda mais** — congelá-lo evita que uma
      poda de vendas antigas reescreva o passado sem avisar;
    * a API do Roblox não devolve histórico ilimitado, então o que não for
      guardado agora se perde para sempre;
    * comparar 90 dias vira uma leitura de 90 linhas, em vez de somar dezenas
      de milhares de vendas a cada atualização da tela.

    O "dia" segue o horário de reinício configurado, não a meia-noite fixa:
    quem zera a contagem às 06:00 tem dias que vão das 06:00 às 06:00.
    """

    day: date
    robux: int = 0
    sales_count: int = 0
    unique_items: int = 0
    best_sale: int = 0
    by_type: Mapping[str, int] = field(default_factory=dict)
    balance_end: int | None = None
    pending_end: int | None = None
    released: int = 0
    is_closed: bool = False

    @property
    def average_sale(self) -> float:
        """Robux médios por venda no dia."""
        return self.robux / self.sales_count if self.sales_count else 0.0

    @property
    def top_type(self) -> str:
        """Tipo que mais rendeu no dia (``"—"`` se não houve venda)."""
        if not self.by_type:
            return "—"
        return max(self.by_type.items(), key=lambda kv: kv[1])[0]


@dataclass(frozen=True, slots=True)
class PeriodComparison:
    """Comparação entre um período e o equivalente anterior.

    Usada para responder, de forma direta, "estou vendendo mais?" — em vez de
    deixar o usuário comparar dois números de cabeça.
    """

    label: str
    current: int
    previous: int
    current_count: int = 0
    previous_count: int = 0

    @property
    def delta(self) -> int:
        """Diferença absoluta em Robux (negativa quando caiu)."""
        return self.current - self.previous

    @property
    def percent(self) -> float | None:
        """Variação percentual. ``None`` quando não há base de comparação."""
        if self.previous <= 0:
            return None
        return (self.current - self.previous) / self.previous * 100.0

    @property
    def direction(self) -> str:
        """``"up"``, ``"down"`` ou ``"flat"`` — usado para cor e seta."""
        if self.previous <= 0:
            return "up" if self.current > 0 else "flat"
        variacao = self.percent or 0.0
        if variacao > 1.0:
            return "up"
        if variacao < -1.0:
            return "down"
        return "flat"

    @property
    def arrow(self) -> str:
        return {"up": "▲", "down": "▼", "flat": "="}[self.direction]

    def describe(self) -> str:
        """Frase curta: ``▲ 23% vs 12.430``."""
        if self.percent is None:
            return "sem base de comparação" if not self.current else "primeiro período"
        return f"{self.arrow} {abs(self.percent):.0f}% vs {format_robux(self.previous)}"


@dataclass(frozen=True, slots=True)
class TrendSummary:
    """Leitura de tendência a partir do histórico diário."""

    today: PeriodComparison
    week: PeriodComparison
    month: PeriodComparison
    average_7: float = 0.0
    average_30: float = 0.0
    best_day: DayStats | None = None
    streak: int = 0
    days_recorded: int = 0

    @property
    def momentum(self) -> float | None:
        """Quanto a média de 7 dias está acima (ou abaixo) da de 30, em %.

        É o indicador mais honesto de "está aumentando?": compara o ritmo
        recente com o ritmo de fundo, sem se deixar levar por um único dia
        excepcional.
        """
        if self.average_30 <= 0:
            return None
        return (self.average_7 - self.average_30) / self.average_30 * 100.0

    def verdict(self) -> str:
        """Frase única resumindo a tendência, para exibir em destaque."""
        if self.days_recorded < 3:
            return (
                f"Ainda juntando histórico ({self.days_recorded} "
                f"{'dia' if self.days_recorded == 1 else 'dias'} registrados)."
            )
        impulso = self.momentum
        if impulso is None:
            return "Histórico insuficiente para medir a tendência."

        if impulso > 5:
            base = f"Vendas em alta: os últimos 7 dias estão {impulso:.0f}% acima da média de 30."
        elif impulso < -5:
            base = f"Vendas em queda: os últimos 7 dias estão {abs(impulso):.0f}% abaixo da média de 30."
        else:
            base = "Vendas estáveis: a média de 7 dias acompanha a de 30."

        if self.streak >= 2:
            base += f" São {self.streak} dias seguidos de alta."
        elif self.streak <= -2:
            base += f" São {abs(self.streak)} dias seguidos de queda."
        return base


# ---------------------------------------------------------------------------
# Estatísticas
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TypeBreakdown:
    """Total agregado de um tipo de item."""

    item_type: str
    total_robux: int
    sale_count: int

    def share(self, grand_total: int) -> float:
        """Participação percentual (0–100) sobre *grand_total*."""
        return (self.total_robux / grand_total * 100.0) if grand_total else 0.0

    @property
    def formatted(self) -> str:
        """Ex.: ``UGC: 12.430 Robux``."""
        return f"{self.item_type}: {format_robux(self.total_robux)} Robux"


@dataclass(frozen=True, slots=True)
class SaleStats:
    """Estatísticas agregadas de um conjunto de vendas."""

    total_robux: int = 0
    sale_count: int = 0
    average_robux: float = 0.0
    highest: Sale | None = None
    lowest: Sale | None = None
    by_type: tuple[TypeBreakdown, ...] = field(default_factory=tuple)
    window_start: datetime | None = None
    window_end: datetime | None = None
    pending_robux: int = 0

    @classmethod
    def from_sales(
        cls,
        sales: Iterable[Sale],
        *,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> "SaleStats":
        """Calcula todas as estatísticas em uma única passada."""
        items = list(sales)
        if not items:
            return cls(window_start=window_start, window_end=window_end)

        total = sum(sale.robux for sale in items)
        pending = sum(sale.robux for sale in items if sale.is_pending)
        highest = max(items, key=lambda sale: sale.robux)
        lowest = min(items, key=lambda sale: sale.robux)

        totals: dict[str, int] = defaultdict(int)
        counts: dict[str, int] = defaultdict(int)
        for sale in items:
            totals[sale.item_type] += sale.robux
            counts[sale.item_type] += 1

        breakdown = tuple(
            TypeBreakdown(item_type=name, total_robux=value, sale_count=counts[name])
            for name, value in sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))
        )

        return cls(
            total_robux=total,
            sale_count=len(items),
            average_robux=total / len(items),
            highest=highest,
            lowest=lowest,
            by_type=breakdown,
            window_start=window_start,
            window_end=window_end,
            pending_robux=pending,
        )


# ---------------------------------------------------------------------------
# Resultado de uma coleta
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CollectionResult:
    """Retorno de uma execução do coletor, consumido pela interface."""

    sales: tuple[Sale, ...]
    stats: SaleStats
    window_start: datetime
    window_end: datetime
    collected_at_utc: datetime
    new_sales: int = 0
    duration_ms: int = 0
    strategy: str = "api"
    targets: tuple[TransactionTarget, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)
    balances: tuple[BalanceSnapshot, ...] = field(default_factory=tuple)
    #: ``chave do alvo -> id da transação mais recente vista``. Guardado pelo
    #: chamador e devolvido na próxima coleta para a paginação incremental.
    cursors: Mapping[str, str] = field(default_factory=dict)
    #: ``chave do alvo -> cursor de onde continuar``, para os alvos cuja
    #: varredura não coube nesta coleta (grupo grande + rate limit do Roblox).
    #: Vazio significa que todo mundo foi percorrido até o fim.
    backlog: Mapping[str, str] = field(default_factory=dict)
    #: Quantas transações vieram da rede (as demais saíram do banco).
    fetched_count: int = 0

    @property
    def ok(self) -> bool:
        """``True`` quando a coleta terminou sem avisos."""
        return not self.warnings

    @property
    def incomplete_targets(self) -> int:
        """Quantos alvos ficaram pela metade e continuam na próxima coleta."""
        return len(self.backlog)

    @property
    def total_balance(self) -> int:
        """Soma dos saldos **disponíveis** lidos com sucesso."""
        return sum(balance.robux for balance in self.balances if balance.ok)

    @property
    def total_pending(self) -> int:
        """Soma dos Robux **pendentes** lidos com sucesso."""
        return sum(
            balance.pending_robux for balance in self.balances if balance.pending_ok
        )

    @property
    def total_with_pending(self) -> int:
        """Disponível + pendente somados em todas as fontes."""
        return self.total_balance + self.total_pending

    @property
    def balances_ok(self) -> tuple["BalanceSnapshot", ...]:
        """Apenas os saldos que puderam ser lidos."""
        return tuple(balance for balance in self.balances if balance.ok)
