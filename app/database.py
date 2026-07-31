"""Camada de persistência em SQLite.

Tabelas
-------
``sales``
    Uma linha por venda. ``transaction_id`` tem índice ``UNIQUE``, e a
    gravação usa ``INSERT ... ON CONFLICT DO UPDATE`` — por isso reexecutar a
    coleta nunca duplica registros; ela apenas atualiza o que mudou (o campo
    ``is_pending``, por exemplo, muda quando o Roblox libera o valor).

``history``
    Uma linha por coleta executada: janela analisada, quantas vendas foram
    vistas, quantas eram novas, duração e status. Serve de auditoria e
    alimenta a aba "Histórico".

``settings``
    Armazenamento chave/valor para estado de execução (última coleta, versão
    do schema). As preferências do usuário ficam no JSON de
    :mod:`app.settings`, porque o caminho deste banco é uma delas.

Datas são gravadas em duas colunas: ``created_utc`` (ISO-8601, legível) e
``created_ts`` (epoch inteiro, indexado) — a segunda é o que torna as consultas
por janela rolante instantâneas.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .models import (
    BalanceSnapshot,
    DayStats,
    PeriodComparison,
    Sale,
    SaleStats,
    TransactionTarget,
    TrendSummary,
    TypeBreakdown,
)
from .utils import (
    UTC,
    day_label,
    get_timezone,
    now_utc,
    parse_clock,
    parse_roblox_datetime,
    to_timezone,
)

__all__ = ["Database", "SCHEMA_VERSION"]

_LOGGER = logging.getLogger(__name__)

#: v2 acrescentou as colunas de conta em ``sales`` e a tabela ``balances``;
#: v3 acrescentou ``balances.pending_robux`` (os Robux ainda retidos);
#: v4 acrescentou a tabela ``notifications`` (trava de envio único de alertas);
#: v5 acrescentou ``daily_stats`` — o fechamento consolidado de cada dia.
SCHEMA_VERSION = 5

#: Teto do cache de impressões digitais de vendas já gravadas (~2 MB).
_MAX_FINGERPRINTS = 100_000

#: Colunas de ``sales`` em ordem fixa. A leitura em massa usa posição em vez de
#: nome — a ordem daqui e os índices em :meth:`Database.sales_between` andam
#: juntos e precisam ser alterados em conjunto.
_SALE_COLUMNS = (
    "transaction_id, created_ts, created_utc, item_id, item_name, item_type, "     # 0-5
    "raw_type, asset_type_id, robux, is_pending, buyer_id, source_kind, "          # 6-11
    "source_id, source_name, buyer_name, item_url, place_id, "                      # 12-16
    "account_id, account_label"                                                     # 17-18
)

#: PRAGMAs de desempenho, aplicados a cada conexão.
#:
#: ``synchronous = NORMAL`` é seguro **em conjunto com WAL**: um desligamento
#: abrupto pode custar as transações do último instante, mas nunca corrompe o
#: arquivo. Para um monitor que recoleta a cada 5 minutos, trocar um fsync por
#: escrita por isso é um negócio excelente.
_PRAGMAS = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -16000;      -- 16 MB de cache de páginas
PRAGMA mmap_size = 134217728;    -- 128 MB mapeados, evita cópias de leitura
PRAGMA foreign_keys = ON;
"""

_SCHEMA = """

CREATE TABLE IF NOT EXISTS sales (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    transaction_id  TEXT    NOT NULL,
    created_utc     TEXT    NOT NULL,
    created_ts      INTEGER NOT NULL,
    item_id         INTEGER,
    item_name       TEXT    NOT NULL,
    item_type       TEXT    NOT NULL,
    raw_type        TEXT    NOT NULL DEFAULT '',
    asset_type_id   INTEGER,
    robux           INTEGER NOT NULL DEFAULT 0,
    is_pending      INTEGER NOT NULL DEFAULT 0,
    buyer_id        INTEGER,
    buyer_name      TEXT    NOT NULL DEFAULT '',
    source_kind     TEXT    NOT NULL DEFAULT 'Group',
    source_id       INTEGER NOT NULL DEFAULT 0,
    source_name     TEXT    NOT NULL DEFAULT '',
    item_url        TEXT,
    place_id        INTEGER,
    account_id      TEXT    NOT NULL DEFAULT '',
    account_label   TEXT    NOT NULL DEFAULT '',
    first_seen_utc  TEXT    NOT NULL,
    updated_utc     TEXT    NOT NULL
);

-- Chave anti-duplicata: é o que garante idempotência entre coletas.
CREATE UNIQUE INDEX IF NOT EXISTS ux_sales_transaction
    ON sales (transaction_id);
CREATE INDEX IF NOT EXISTS ix_sales_created_ts ON sales (created_ts DESC);
CREATE INDEX IF NOT EXISTS ix_sales_item_type  ON sales (item_type);
CREATE INDEX IF NOT EXISTS ix_sales_source     ON sales (source_kind, source_id);

-- Índice de cobertura das consultas por janela: o SQLite responde às
-- agregações (soma, contagem, por tipo) lendo só o índice, sem tocar na tabela.
CREATE INDEX IF NOT EXISTS ix_sales_janela
    ON sales (created_ts DESC, is_pending, robux, item_type);

CREATE TABLE IF NOT EXISTS history (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_utc       TEXT    NOT NULL,
    finished_utc      TEXT    NOT NULL,
    duration_ms       INTEGER NOT NULL DEFAULT 0,
    window_start_utc  TEXT    NOT NULL,
    window_end_utc    TEXT    NOT NULL,
    sales_found       INTEGER NOT NULL DEFAULT 0,
    new_sales         INTEGER NOT NULL DEFAULT 0,
    total_robux       INTEGER NOT NULL DEFAULT 0,
    strategy          TEXT    NOT NULL DEFAULT 'api',
    status            TEXT    NOT NULL DEFAULT 'ok',
    message           TEXT    NOT NULL DEFAULT '',
    targets_json      TEXT    NOT NULL DEFAULT '[]'
);

CREATE INDEX IF NOT EXISTS ix_history_finished ON history (finished_utc DESC);

CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

-- Histórico do saldo (Robux disponíveis) de cada grupo/conta.
-- Uma linha por leitura: permite ver a evolução do caixa ao longo do tempo.
CREATE TABLE IF NOT EXISTS balances (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_kind   TEXT    NOT NULL,
    source_id     INTEGER NOT NULL,
    source_name   TEXT    NOT NULL DEFAULT '',
    account_id    TEXT    NOT NULL DEFAULT '',
    account_label TEXT    NOT NULL DEFAULT '',
    robux         INTEGER NOT NULL DEFAULT 0,
    pending_robux INTEGER NOT NULL DEFAULT 0,
    captured_utc  TEXT    NOT NULL,
    captured_ts   INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_balances_source  ON balances (source_kind, source_id, captured_ts DESC);
CREATE INDEX IF NOT EXISTS ix_balances_capture ON balances (captured_ts DESC);

-- Alertas já enviados. O índice UNIQUE é o mecanismo de "manda uma vez só":
-- como o app recoleta a cada 5 minutos, sem ele a mesma venda viraria
-- notificação para sempre.
CREATE TABLE IF NOT EXISTS notifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    message     TEXT NOT NULL DEFAULT '',
    created_utc TEXT NOT NULL,
    UNIQUE (kind, key)
);

CREATE INDEX IF NOT EXISTS ix_notifications_created ON notifications (created_utc DESC);

-- Fechamento de cada dia. Uma linha por dia, no fuso e no horário de reinício
-- configurados. É o histórico de longo prazo: sobrevive à poda de vendas
-- antigas e não depende de a API do Roblox ainda devolver aquele período.
CREATE TABLE IF NOT EXISTS daily_stats (
    day           TEXT    PRIMARY KEY,   -- 'AAAA-MM-DD' no fuso local
    robux         INTEGER NOT NULL DEFAULT 0,
    sales_count   INTEGER NOT NULL DEFAULT 0,
    unique_items  INTEGER NOT NULL DEFAULT 0,
    best_sale     INTEGER NOT NULL DEFAULT 0,
    by_type_json  TEXT    NOT NULL DEFAULT '{}',
    balance_end   INTEGER,
    pending_end   INTEGER,
    released      INTEGER NOT NULL DEFAULT 0,
    is_closed     INTEGER NOT NULL DEFAULT 0,
    updated_utc   TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_daily_stats_day ON daily_stats (day DESC);
"""

#: Colunas acrescentadas depois da v1. Aplicadas com ``ALTER TABLE`` em bancos
#: já existentes — o SQLite não tem "ADD COLUMN IF NOT EXISTS".
_ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "sales": [
        ("account_id", "TEXT NOT NULL DEFAULT ''"),
        ("account_label", "TEXT NOT NULL DEFAULT ''"),
    ],
    "balances": [
        ("pending_robux", "INTEGER NOT NULL DEFAULT 0"),
    ],
}

# A gravação é feita em DUAS instruções, e não numa só com ON CONFLICT.
#
# O caso dominante é a recoleta: a cada 5 minutos quase todas as vendas já estão
# no banco e nada mudou nelas. Com um upsert único, o SQLite reescreveria as
# páginas de todas as linhas a cada ciclo — trabalho de disco puro, sem
# nenhuma informação nova.
#
# Aqui o INSERT OR IGNORE grava só o que é inédito (e o `rowcount` já entrega a
# contagem de novidades, dispensando o SELECT que existia antes), e o UPDATE só
# toca nas linhas em que algum campo realmente mudou, graças ao WHERE.
_INSERT_SALE = """
INSERT OR IGNORE INTO sales (
    transaction_id, created_utc, created_ts, item_id, item_name, item_type,
    raw_type, asset_type_id, robux, is_pending, buyer_id, buyer_name,
    source_kind, source_id, source_name, item_url, place_id,
    account_id, account_label, first_seen_utc, updated_utc
) VALUES (
    :transaction_id, :created_utc, :created_ts, :item_id, :item_name, :item_type,
    :raw_type, :asset_type_id, :robux, :is_pending, :buyer_id, :buyer_name,
    :source_kind, :source_id, :source_name, :item_url, :place_id,
    :account_id, :account_label, :now, :now
)
"""

_UPDATE_SALE = """
UPDATE sales SET
    robux         = :robux,
    is_pending    = :is_pending,
    item_name     = :item_name,
    item_type     = :item_type,
    asset_type_id = COALESCE(:asset_type_id, asset_type_id),
    item_url      = COALESCE(:item_url, item_url),
    account_id    = :account_id,
    account_label = :account_label,
    updated_utc   = :now
 WHERE transaction_id = :transaction_id
   AND (   robux      <> :robux
        OR is_pending <> :is_pending
        OR item_type  <> :item_type
        OR item_name  <> :item_name
        OR (asset_type_id IS NULL AND :asset_type_id IS NOT NULL)
        OR (item_url      IS NULL AND :item_url      IS NOT NULL)
        OR account_id <> :account_id)
"""


class Database:
    """Fachada de acesso ao SQLite.

    Uma única conexão é compartilhada entre threads (``check_same_thread=False``)
    protegida por um :class:`threading.RLock`, o que é suficiente e simples para
    o volume desta aplicação (dezenas a milhares de linhas por coleta).

    Pode ser usada como context manager::

        with Database(path) as db:
            db.upsert_sales(sales)
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path).expanduser()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        #: ``transaction_id -> impressão digital`` do que já foi gravado nesta
        #: execução. É o que permite pular por completo as vendas inalteradas
        #: (ver :meth:`upsert_sales`).
        self._fingerprints: dict[str, int] = {}
        self._conn = sqlite3.connect(
            self._path, check_same_thread=False, timeout=15.0, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._initialize()
        _LOGGER.info("Banco de dados pronto em %s", self._path)

    # -- Ciclo de vida ----------------------------------------------------

    @property
    def path(self) -> Path:
        return self._path

    def _initialize(self) -> None:
        with self._lock:
            self._conn.executescript(_PRAGMAS)
            self._conn.executescript(_SCHEMA)
        self._migrate_columns()
        current = self.get_setting("schema_version")
        if current is None:
            self.set_setting("schema_version", str(SCHEMA_VERSION))
        elif int(current) != SCHEMA_VERSION:
            _LOGGER.info("Migrando schema %s -> %s", current, SCHEMA_VERSION)
            self.set_setting("schema_version", str(SCHEMA_VERSION))
            self.set_setting("needs_daily_rebuild", "1")

    def _migrate_columns(self) -> None:
        """Acrescenta colunas novas a bancos criados por versões anteriores.

        O ``CREATE TABLE IF NOT EXISTS`` não altera uma tabela que já existe,
        então as colunas adicionadas depois da v1 precisam entrar por
        ``ALTER TABLE``. É idempotente: verifica antes o que já está lá.
        """
        with self._lock:
            for table, columns in _ADDED_COLUMNS.items():
                existing = {
                    row["name"]
                    for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                if not existing:  # tabela ainda não criada nesta conexão
                    continue
                for name, definition in columns:
                    if name in existing:
                        continue
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                    _LOGGER.info("Coluna %s.%s adicionada na migração.", table, name)

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:  # pragma: no cover
                pass

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Transação explícita com commit/rollback automáticos."""
        with self._lock:
            try:
                self._conn.execute("BEGIN")
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # -- Escrita ----------------------------------------------------------

    def upsert_sales(self, sales: Iterable[Sale]) -> int:
        """Grava/atualiza vendas e devolve quantas eram inéditas.

        Duas instruções em vez de um upsert único (ver comentário em
        :data:`_INSERT_SALE`): o ``INSERT OR IGNORE`` já devolve a contagem de
        novidades pelo ``rowcount``, e o ``UPDATE`` só escreve nas linhas que
        de fato mudaram. Na recoleta — o caso que acontece o tempo todo — isso
        significa praticamente nenhuma escrita em disco.
        """
        items = list(sales)
        if not items:
            return 0

        # Filtro em memória: uma venda cuja impressão digital é idêntica à da
        # última gravação não tem nada de novo a dizer ao banco. Numa recoleta
        # típica isso elimina quase 100% das linhas ANTES de tocar no disco —
        # o SQLite nem chega a sondar o índice.
        pendentes: list[Sale] = []
        digitais: dict[str, int] = {}
        for sale in items:
            digital = hash(
                (
                    sale.robux,
                    sale.is_pending,
                    sale.item_type,
                    sale.item_name,
                    sale.asset_type_id,
                    sale.item_url,
                    sale.account_id,
                )
            )
            if self._fingerprints.get(sale.transaction_id) == digital:
                continue
            pendentes.append(sale)
            digitais[sale.transaction_id] = digital

        if not pendentes:
            _LOGGER.debug("upsert_sales: %s vendas, nenhuma mudança.", len(items))
            return 0

        now_iso = now_utc().isoformat()

        rows = [
            {
                "transaction_id": sale.transaction_id,
                "created_utc": sale.created_utc.astimezone(UTC).isoformat(),
                "created_ts": sale.created_ts,
                "item_id": sale.item_id,
                "item_name": sale.item_name,
                "item_type": sale.item_type,
                "raw_type": sale.raw_type,
                "asset_type_id": sale.asset_type_id,
                "robux": sale.robux,
                "is_pending": int(sale.is_pending),
                "buyer_id": sale.buyer_id,
                "buyer_name": sale.buyer_name,
                "source_kind": sale.source_kind,
                "source_id": sale.source_id,
                "source_name": sale.source_name,
                "item_url": sale.item_url,
                "place_id": sale.place_id,
                "account_id": sale.account_id,
                "account_label": sale.account_label,
                "now": now_iso,
            }
            for sale in pendentes
        ]

        with self._transaction() as conn:
            novas = conn.executemany(_INSERT_SALE, rows).rowcount
            atualizadas = conn.executemany(_UPDATE_SALE, rows).rowcount

        self._registrar_digitais(digitais)
        _LOGGER.debug(
            "upsert_sales: %s recebidas, %s gravadas (%s novas, %s atualizadas)",
            len(items),
            len(rows),
            novas,
            atualizadas,
        )
        return max(0, novas)

    def _registrar_digitais(self, digitais: dict[str, int]) -> None:
        """Guarda as impressões digitais gravadas, com o cache limitado.

        Sem o teto, um grupo muito movimentado acumularia o histórico inteiro
        em memória. Ao estourar, o cache é simplesmente esvaziado: o custo é
        uma única recoleta mais lenta, nunca um erro.
        """
        self._fingerprints.update(digitais)
        if len(self._fingerprints) > _MAX_FINGERPRINTS:
            _LOGGER.debug("Cache de impressões digitais reiniciado (teto atingido).")
            self._fingerprints = dict(digitais)

    def record_collection(
        self,
        *,
        started: datetime,
        finished: datetime,
        window_start: datetime,
        window_end: datetime,
        sales_found: int,
        new_sales: int,
        total_robux: int,
        strategy: str = "api",
        status: str = "ok",
        message: str = "",
        targets: Iterable[TransactionTarget] = (),
    ) -> int:
        """Registra uma execução na tabela ``history``; devolve o ``id`` criado."""
        payload = json.dumps(
            [{"kind": t.kind, "id": t.target_id, "name": t.name} for t in targets],
            ensure_ascii=False,
        )
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO history (
                    started_utc, finished_utc, duration_ms, window_start_utc,
                    window_end_utc, sales_found, new_sales, total_robux,
                    strategy, status, message, targets_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    started.astimezone(UTC).isoformat(),
                    finished.astimezone(UTC).isoformat(),
                    int((finished - started).total_seconds() * 1000),
                    window_start.astimezone(UTC).isoformat(),
                    window_end.astimezone(UTC).isoformat(),
                    sales_found,
                    new_sales,
                    total_robux,
                    strategy,
                    status,
                    message[:2000],
                    payload,
                ),
            )
            return int(cursor.lastrowid or 0)

    # -- Saldos -----------------------------------------------------------

    def record_balances(self, balances: Iterable[BalanceSnapshot]) -> int:
        """Grava um instantâneo de saldo por grupo/conta. Devolve quantos foram.

        Uma leitura é gravada se **pelo menos um** dos dois números (disponível
        ou pendente) veio com sucesso. Registrar um zero de "não tive permissão"
        estragaria o histórico e os gráficos, então o campo que falhou entra
        como zero apenas quando o outro é válido.
        """
        rows = [
            (
                balance.source_kind,
                balance.source_id,
                balance.source_name,
                balance.account_id,
                balance.account_label,
                balance.robux,
                balance.pending_robux,
                balance.captured_utc.astimezone(UTC).isoformat(),
                int(balance.captured_utc.timestamp()),
            )
            for balance in balances
            if balance.ok or balance.pending_ok
        ]
        if not rows:
            return 0
        with self._transaction() as conn:
            conn.executemany(
                """
                INSERT INTO balances (
                    source_kind, source_id, source_name, account_id, account_label,
                    robux, pending_robux, captured_utc, captured_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def latest_balances(self, *, source_id: int | None = None) -> list[BalanceSnapshot]:
        """Último saldo conhecido de cada grupo/conta, do maior para o menor.

        Com *source_id*, devolve só aquele grupo — no máximo uma linha.
        """
        clause = " WHERE b.source_id = ?" if source_id is not None else ""
        extra = (int(source_id),) if source_id is not None else ()
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT b.*
                  FROM balances b
                  JOIN (
                       SELECT source_kind, source_id, MAX(captured_ts) AS ts
                         FROM balances
                        GROUP BY source_kind, source_id
                  ) ultimo
                    ON b.source_kind = ultimo.source_kind
                   AND b.source_id   = ultimo.source_id
                   AND b.captured_ts = ultimo.ts
                {clause}
                 ORDER BY (b.robux + b.pending_robux) DESC
                """,
                extra,
            ).fetchall()
        return [self._row_to_balance(row) for row in rows]

    def balance_history(
        self, source_id: int, *, limit: int = 500
    ) -> list[tuple[int, int, int]]:
        """Histórico de um grupo: ``[(epoch, disponível, pendente)]``, crescente."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT captured_ts, robux, pending_robux
                  FROM balances
                 WHERE source_id = ?
                 ORDER BY captured_ts DESC
                 LIMIT ?
                """,
                (int(source_id), int(limit)),
            ).fetchall()
        return [
            (int(r["captured_ts"]), int(r["robux"]), int(r["pending_robux"]))
            for r in reversed(rows)
        ]

    def prune_balances(self, keep_days: int = 90) -> int:
        """Remove leituras de saldo mais antigas que *keep_days*.

        Com coleta a cada 5 minutos são ~288 linhas por grupo por dia; sem poda
        a tabela cresceria para sempre sem trazer informação nova.
        """
        cutoff = int(now_utc().timestamp()) - keep_days * 86400
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM balances WHERE captured_ts < ?", (cutoff,))
            return cursor.rowcount or 0

    def previous_pending(self, source_id: int, before: datetime) -> int | None:
        """Valor pendente da leitura **anterior** a *before*, ou ``None``.

        É o outro lado da comparação que detecta liberação de Robux: se o
        pendente caiu entre uma leitura e a seguinte, a diferença foi liberada.
        """
        with self._lock:
            row = self._conn.execute(
                """
                SELECT pending_robux
                  FROM balances
                 WHERE source_id = ? AND captured_ts < ?
                 ORDER BY captured_ts DESC
                 LIMIT 1
                """,
                (int(source_id), int(before.timestamp())),
            ).fetchone()
        return int(row["pending_robux"]) if row else None

    def released_between(self, start: datetime, end: datetime) -> int:
        """Total de Robux liberados no intervalo (soma das quedas do pendente).

        Percorre as leituras em ordem e soma cada queda do valor pendente. Altas
        (vendas novas entrando em pendência) são ignoradas — só interessa o que
        saiu da retenção.
        """
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT source_id, pending_robux
                  FROM balances
                 WHERE captured_ts BETWEEN ? AND ?
                 ORDER BY source_id, captured_ts
                """,
                (int(start.timestamp()), int(end.timestamp())),
            ).fetchall()

        total = 0
        anterior: dict[int, int] = {}
        for row in rows:
            origem, pendente = int(row["source_id"]), int(row["pending_robux"])
            if origem in anterior and anterior[origem] > pendente:
                total += anterior[origem] - pendente
            anterior[origem] = pendente
        return total

    # -- Histórico diário -------------------------------------------------

    def snapshot_day(
        self,
        day_start: datetime,
        day_end: datetime,
        *,
        tz_name: str = "UTC",
        include_pending: bool = True,
        balance_end: int | None = None,
        pending_end: int | None = None,
        close: bool = False,
    ) -> DayStats:
        """Consolida o intervalo de um dia e grava em ``daily_stats``.

        Chamado a cada coleta para o dia corrente (sobrescrevendo o parcial) e
        uma última vez na virada, com ``close=True``. A partir daí a linha é
        considerada definitiva e a interface para de recalculá-la.

        Args:
            day_start/day_end: limites do dia, já no fuso e no horário de
                reinício configurados.
            close: marca o dia como encerrado (não muda mais).
        """
        rotulo = day_label(day_start, tz_name)
        clause = "" if include_pending else " AND is_pending = 0"
        params = (int(day_start.timestamp()), int(day_end.timestamp()))

        with self._lock:
            resumo = self._conn.execute(
                f"""
                SELECT COUNT(*)                                       AS vendas,
                       COALESCE(SUM(robux), 0)                        AS robux,
                       COALESCE(MAX(robux), 0)                        AS maior,
                       COUNT(DISTINCT COALESCE(CAST(item_id AS TEXT), item_name)) AS itens
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                """,
                params,
            ).fetchone()

            tipos = self._conn.execute(
                f"""
                SELECT item_type, SUM(robux) AS robux
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY item_type
                """,
                params,
            ).fetchall()

        por_tipo = {str(r["item_type"]): int(r["robux"]) for r in tipos}
        liberado = self.released_between(day_start, day_end)

        estatistica = DayStats(
            day=rotulo,
            robux=int(resumo["robux"]),
            sales_count=int(resumo["vendas"]),
            unique_items=int(resumo["itens"]),
            best_sale=int(resumo["maior"]),
            by_type=por_tipo,
            balance_end=balance_end,
            pending_end=pending_end,
            released=liberado,
            is_closed=close,
        )
        self.save_day_stats(estatistica)
        return estatistica

    def save_day_stats(self, stats: DayStats) -> None:
        """Grava (ou atualiza) o fechamento de um dia.

        Um dia já marcado como encerrado nunca é reaberto: o ``WHERE`` do
        ``DO UPDATE`` protege o histórico de ser reescrito por uma coleta
        tardia ou por uma poda de vendas antigas.
        """
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO daily_stats (
                    day, robux, sales_count, unique_items, best_sale, by_type_json,
                    balance_end, pending_end, released, is_closed, updated_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (day) DO UPDATE SET
                    robux        = excluded.robux,
                    sales_count  = excluded.sales_count,
                    unique_items = excluded.unique_items,
                    best_sale    = excluded.best_sale,
                    by_type_json = excluded.by_type_json,
                    balance_end  = COALESCE(excluded.balance_end, daily_stats.balance_end),
                    pending_end  = COALESCE(excluded.pending_end, daily_stats.pending_end),
                    released     = MAX(excluded.released, daily_stats.released),
                    is_closed    = MAX(excluded.is_closed, daily_stats.is_closed),
                    updated_utc  = excluded.updated_utc
                 WHERE daily_stats.is_closed = 0
                """,
                (
                    stats.day.isoformat(),
                    stats.robux,
                    stats.sales_count,
                    stats.unique_items,
                    stats.best_sale,
                    json.dumps(dict(stats.by_type), ensure_ascii=False),
                    stats.balance_end,
                    stats.pending_end,
                    stats.released,
                    int(stats.is_closed),
                    now_utc().isoformat(),
                ),
            )

    def daily_history(
        self,
        days: int = 90,
        *,
        source_id: int | None = None,
        tz_name: str = "UTC",
        reset_time: str = "00:00",
        include_pending: bool = True,
    ) -> list[DayStats]:
        """Fechamentos por dia, do mais antigo para o mais recente.

        Sem filtro, lê a tabela ``daily_stats`` — que é o ponto: um dia
        encerrado vira 1 linha, e comparar 90 dias custa 90 leituras.

        Com *source_id*, esse atalho não serve. ``daily_stats`` guarda o
        **total somado** de todos os grupos; não existe uma linha por grupo por
        dia, e criar uma reescreveria o histórico já gravado. Então o caminho
        filtrado recalcula os dias a partir de ``sales``, que é a única tabela
        que sabe de qual grupo veio cada venda.

        O preço disso é honesto: mais lento (soma vendas em vez de ler
        agregados) e limitado ao que ainda está em ``sales`` — dias podados
        aparecem no total mas somem do recorte por grupo.
        """
        if source_id is not None:
            return self._daily_history_por_fonte(
                int(source_id),
                days=days,
                tz_name=tz_name,
                reset_time=reset_time,
                include_pending=include_pending,
            )
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM daily_stats ORDER BY day DESC LIMIT ?", (int(days),)
            ).fetchall()
        return [self._row_to_day(row) for row in reversed(rows)]

    def _daily_history_por_fonte(
        self,
        source_id: int,
        *,
        days: int,
        tz_name: str,
        reset_time: str,
        include_pending: bool,
    ) -> list[DayStats]:
        """Reconstrói o histórico diário de **um** grupo a partir das vendas.

        O agrupamento é feito em Python, e não com ``date(created_utc)`` no SQL,
        pelo mesmo motivo de :meth:`daily_totals` — mas aqui pesa duas vezes:
        além do fuso, o dia começa no horário de reinício configurado. Com
        reinício às 21:00, uma venda das 22h de terça pertence ao dia de
        quarta, e nenhuma função de data do SQLite sabe disso.
        """
        clause, extra = self._filtro(include_pending, source_id)
        limite = now_utc() - timedelta(days=days + 1)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT created_ts, robux, item_type, item_id, item_name
                  FROM sales
                 WHERE created_ts >= ?{clause}
                """,
                (int(limite.timestamp()), *extra),
            ).fetchall()

        tz = get_timezone(tz_name)
        hora, minuto = parse_clock(reset_time)
        agora = now_utc()

        inicios: dict[date, datetime] = {}
        robux: dict[date, int] = defaultdict(int)
        vendas: dict[date, int] = defaultdict(int)
        maior: dict[date, int] = defaultdict(int)
        itens: dict[date, set[str]] = defaultdict(set)
        tipos: dict[date, dict[str, int]] = defaultdict(lambda: defaultdict(int))

        for row in rows:
            local = datetime.fromtimestamp(int(row["created_ts"]), tz)
            inicio = local.replace(hour=hora, minute=minuto, second=0, microsecond=0)
            if inicio > local:
                inicio -= timedelta(days=1)
            rotulo = day_label(inicio, tz_name)
            inicios.setdefault(rotulo, inicio)

            valor = int(row["robux"])
            robux[rotulo] += valor
            vendas[rotulo] += 1
            maior[rotulo] = max(maior[rotulo], valor)
            itens[rotulo].add(str(row["item_id"] or row["item_name"]))
            tipos[rotulo][str(row["item_type"])] += valor

        historico = [
            DayStats(
                day=rotulo,
                robux=robux[rotulo],
                sales_count=vendas[rotulo],
                unique_items=len(itens[rotulo]),
                best_sale=maior[rotulo],
                by_type=dict(tipos[rotulo]),
                balance_end=self._saldo_no_fim(source_id, inicios[rotulo] + timedelta(days=1)),
                pending_end=self._saldo_no_fim(
                    source_id, inicios[rotulo] + timedelta(days=1), pendente=True
                ),
                # "Encerrado" aqui é uma dedução, não um registro: o dia acabou
                # se o próximo reinício já passou. É o mesmo critério que a
                # coleta usa para gravar `is_closed` no caminho não filtrado.
                is_closed=(inicios[rotulo] + timedelta(days=1)) <= agora,
            )
            for rotulo in sorted(robux)
        ]
        return historico[-days:] if days > 0 else historico

    def _saldo_no_fim(
        self, source_id: int, momento: datetime, *, pendente: bool = False
    ) -> int | None:
        """Último saldo lido de *source_id* antes de *momento*, ou ``None``."""
        coluna = "pending_robux" if pendente else "robux"
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT {coluna} AS valor
                  FROM balances
                 WHERE source_id = ? AND captured_ts <= ?
                 ORDER BY captured_ts DESC
                 LIMIT 1
                """,
                (int(source_id), int(momento.timestamp())),
            ).fetchone()
        return int(row["valor"]) if row else None

    def day_stats(self, day: date) -> DayStats | None:
        """Fechamento de um dia específico, se existir."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM daily_stats WHERE day = ?", (day.isoformat(),)
            ).fetchone()
        return self._row_to_day(row) if row else None

    def resnapshot_range(
        self,
        since: datetime,
        until: datetime,
        *,
        tz_name: str = "UTC",
        reset_time: str = "00:00",
        include_pending: bool = True,
    ) -> int:
        """Refaz o fechamento dos dias que tocam o intervalo ``[since, until]``.

        Usado depois de uma recuperação: as vendas de dias passados acabaram de
        entrar no banco, então os fechamentos daqueles dias estão
        desatualizados. Dias já encerrados são **reabertos** aqui de propósito —
        é o único momento em que isso acontece, e a alternativa seria manter um
        histórico que sabemos estar incompleto.
        """
        tz = get_timezone(tz_name)
        hora, minuto = parse_clock(reset_time)

        cursor = to_timezone(since, tz_name).replace(
            hour=hora, minute=minuto, second=0, microsecond=0
        )
        if cursor > since:
            cursor = (cursor - timedelta(days=1)).replace(hour=hora, minute=minuto)

        agora = now_utc()
        refeitos = 0
        while cursor < until and refeitos < 400:
            fim = (cursor + timedelta(days=1)).replace(hour=hora, minute=minuto)
            rotulo = day_label(cursor, tz_name)

            # Libera a trava do dia encerrado só para esta reescrita.
            with self._transaction() as conn:
                conn.execute(
                    "UPDATE daily_stats SET is_closed = 0 WHERE day = ?", (rotulo.isoformat(),)
                )
            self.snapshot_day(
                cursor,
                min(fim, agora),
                tz_name=tz_name,
                include_pending=include_pending,
                close=fim <= agora,
            )
            refeitos += 1
            cursor = fim

        _LOGGER.info("%s dia(s) reconsolidado(s) após recuperação.", refeitos)
        return refeitos

    def rebuild_daily_stats(
        self,
        *,
        tz_name: str = "UTC",
        reset_time: str = "00:00",
        days: int = 400,
        include_pending: bool = True,
    ) -> int:
        """Reconstrói o histórico diário a partir das vendas já gravadas.

        Roda uma vez, na migração: quem já usava o app não começa com a tela de
        comparação vazia — todo o histórico que existe na tabela ``sales`` vira
        fechamento diário retroativamente.

        Devolve quantos dias foram gravados.
        """
        with self._lock:
            limites = self._conn.execute(
                "SELECT MIN(created_ts) AS inicio, MAX(created_ts) AS fim FROM sales"
            ).fetchone()
        if not limites or limites["inicio"] is None:
            return 0

        tz = get_timezone(tz_name)
        hora, minuto = parse_clock(reset_time)
        primeiro = datetime.fromtimestamp(int(limites["inicio"]), tz)
        ultimo = datetime.fromtimestamp(int(limites["fim"]), tz)

        # Começa no reinício do dia da venda mais antiga.
        cursor = primeiro.replace(hour=hora, minute=minuto, second=0, microsecond=0)
        if cursor > primeiro:
            cursor = (primeiro - timedelta(days=1)).replace(
                hour=hora, minute=minuto, second=0, microsecond=0
            )

        agora = now_utc()
        gravados = 0
        while cursor <= ultimo and gravados < days:
            fim = (cursor + timedelta(days=1)).replace(
                hour=hora, minute=minuto, second=0, microsecond=0
            )
            # Dias inteiramente no passado já podem nascer encerrados.
            encerrado = fim <= agora
            self.snapshot_day(
                cursor,
                min(fim, agora),
                tz_name=tz_name,
                include_pending=include_pending,
                close=encerrado,
            )
            gravados += 1
            cursor = fim

        _LOGGER.info("Histórico diário reconstruído: %s dias.", gravados)
        return gravados

    @staticmethod
    def _row_to_day(row: sqlite3.Row) -> DayStats:
        """Converte uma linha de ``daily_stats`` em :class:`DayStats`."""
        try:
            por_tipo = json.loads(row["by_type_json"] or "{}")
        except (json.JSONDecodeError, TypeError):  # pragma: no cover
            por_tipo = {}
        return DayStats(
            day=date.fromisoformat(row["day"]),
            robux=int(row["robux"]),
            sales_count=int(row["sales_count"]),
            unique_items=int(row["unique_items"]),
            best_sale=int(row["best_sale"]),
            by_type=por_tipo,
            balance_end=row["balance_end"],
            pending_end=row["pending_end"],
            released=int(row["released"]),
            is_closed=bool(row["is_closed"]),
        )

    # -- Comparativos -----------------------------------------------------

    def compare_with_previous(
        self,
        start: datetime,
        end: datetime,
        *,
        label: str,
        offset: timedelta,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> PeriodComparison:
        """Compara ``[start, end]`` com o mesmo intervalo deslocado por *offset*.

        Deslocar a janela inteira (e não só a data) é o que torna a comparação
        justa: às 15h, "hoje" tem 15 horas de vendas e precisa ser comparado
        com as **primeiras 15 horas** de ontem, não com o dia inteiro.
        """
        atual, atual_qtd = self.period_total(
            start, end, include_pending=include_pending, source_id=source_id
        )
        anterior, anterior_qtd = self.period_total(
            start - offset,
            end - offset,
            include_pending=include_pending,
            source_id=source_id,
        )
        return PeriodComparison(
            label=label,
            current=atual,
            previous=anterior,
            current_count=atual_qtd,
            previous_count=anterior_qtd,
        )

    def trend_summary(
        self,
        window_start: datetime,
        window_end: datetime,
        *,
        include_pending: bool = True,
        source_id: int | None = None,
        tz_name: str = "UTC",
        reset_time: str = "00:00",
    ) -> TrendSummary:
        """Monta o panorama de tendência: hoje, semana, mês e ritmo.

        As médias usam apenas **dias encerrados**: incluir o dia em andamento
        puxaria a média para baixo e faria toda tarde parecer uma queda.

        *tz_name* e *reset_time* só têm efeito quando *source_id* é informado —
        são o que permite reconstruir os dias daquele grupo a partir das vendas
        (veja :meth:`daily_history`).
        """
        hoje = self.compare_with_previous(
            window_start,
            window_end,
            label="Hoje vs ontem",
            offset=timedelta(days=1),
            include_pending=include_pending,
            source_id=source_id,
        )
        semana = self.compare_with_previous(
            window_end - timedelta(days=7),
            window_end,
            label="7 dias vs 7 anteriores",
            offset=timedelta(days=7),
            include_pending=include_pending,
            source_id=source_id,
        )
        mes = self.compare_with_previous(
            window_end - timedelta(days=30),
            window_end,
            label="30 dias vs 30 anteriores",
            offset=timedelta(days=30),
            include_pending=include_pending,
            source_id=source_id,
        )

        historico = self.daily_history(
            days=90,
            source_id=source_id,
            tz_name=tz_name,
            reset_time=reset_time,
            include_pending=include_pending,
        )
        encerrados = [dia for dia in historico if dia.is_closed]
        ultimos7 = encerrados[-7:]
        ultimos30 = encerrados[-30:]

        media7 = sum(d.robux for d in ultimos7) / len(ultimos7) if ultimos7 else 0.0
        media30 = sum(d.robux for d in ultimos30) / len(ultimos30) if ultimos30 else 0.0
        melhor = max(historico, key=lambda d: d.robux) if historico else None

        return TrendSummary(
            today=hoje,
            week=semana,
            month=mes,
            average_7=media7,
            average_30=media30,
            best_day=melhor,
            streak=self._streak(encerrados),
            days_recorded=len(historico),
        )

    @staticmethod
    def _streak(days: Sequence[DayStats]) -> int:
        """Dias seguidos de alta (positivo) ou de queda (negativo).

        Conta de trás para frente enquanto a direção não mudar. Dois dias
        iguais interrompem a sequência — não é alta nem queda.
        """
        if len(days) < 2:
            return 0

        sequencia = 0
        for atual, anterior in zip(reversed(days), reversed(days[:-1])):
            if atual.robux > anterior.robux:
                passo = 1
            elif atual.robux < anterior.robux:
                passo = -1
            else:
                break
            if sequencia and (passo > 0) != (sequencia > 0):
                break
            sequencia += passo
        return sequencia

    # -- Notificações -----------------------------------------------------

    def claim_notification(self, kind: str, key: str, title: str = "", message: str = "") -> bool:
        """Reivindica o direito de enviar um alerta. ``True`` = pode enviar.

        O ``INSERT ... ON CONFLICT DO NOTHING`` sobre o índice ``UNIQUE`` faz o
        teste e o registro na **mesma** instrução, então duas threads não
        conseguem reivindicar o mesmo alerta.
        """
        with self._transaction() as conn:
            cursor = conn.execute(
                """
                INSERT INTO notifications (kind, key, title, message, created_utc)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (kind, key) DO NOTHING
                """,
                (kind, key, title[:200], message[:500], now_utc().isoformat()),
            )
            return bool(cursor.rowcount)

    def recent_notifications(self, limit: int = 100) -> list[dict[str, Any]]:
        """Últimos alertas enviados, do mais recente para o mais antigo."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM notifications ORDER BY created_utc DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]

    def prune_notifications(self, keep_days: int = 30) -> int:
        """Remove registros antigos de alertas já enviados."""
        cutoff = (now_utc() - timedelta(days=keep_days)).isoformat()
        with self._transaction() as conn:
            cursor = conn.execute("DELETE FROM notifications WHERE created_utc < ?", (cutoff,))
            return cursor.rowcount or 0

    # -- Ranking e tendência ----------------------------------------------

    def top_items(
        self,
        start: datetime,
        end: datetime,
        *,
        limit: int = 50,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Itens que mais renderam no intervalo, do maior faturamento ao menor.

        Agrupa por item (``item_id`` quando existe, senão pelo nome — produtos
        do desenvolvedor às vezes vêm sem id) para não dividir o mesmo produto
        em várias linhas.
        """
        clause, extra = self._filtro(include_pending, source_id)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT COALESCE(CAST(item_id AS TEXT), item_name) AS agrupador,
                       MAX(item_name)  AS item_name,
                       MAX(item_type)  AS item_type,
                       MAX(item_url)   AS item_url,
                       MAX(source_name) AS source_name,
                       MAX(account_label) AS account_label,
                       COUNT(*)        AS vendas,
                       SUM(robux)      AS robux,
                       MAX(created_ts) AS ultima_venda
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY agrupador
                 ORDER BY robux DESC, vendas DESC
                 LIMIT ?
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra, int(limit)),
            ).fetchall()

        return [
            {
                # `chave` é o agrupador — é ele que a ficha do item usa para
                # reencontrar exatamente as vendas que geraram esta linha.
                "chave": row["agrupador"],
                "item_name": row["item_name"],
                "item_type": row["item_type"],
                "item_url": row["item_url"],
                "source_name": row["source_name"],
                "account_label": row["account_label"],
                "vendas": int(row["vendas"]),
                "robux": int(row["robux"]),
                "preco_medio": int(row["robux"]) / max(1, int(row["vendas"])),
                "ultima_venda": int(row["ultima_venda"]),
            }
            for row in rows
        ]

    # -- Filtro de fonte ---------------------------------------------------

    @staticmethod
    def _filtro(
        include_pending: bool, source_id: int | None = None
    ) -> tuple[str, tuple[Any, ...]]:
        """Cláusula extra do ``WHERE`` e os parâmetros dela.

        Existe para que **todas** as consultas apliquem o filtro de grupo do
        mesmo jeito. Com duas contas monitoradas, ver o total somado é útil,
        mas às vezes você quer só um grupo — e o pior resultado possível seria
        um filtro que pega no cartão do total e não pega no gráfico ao lado,
        deixando os dois números se contradizerem na mesma tela.

        Os trechos são acrescentados no fim do ``WHERE``, então os parâmetros
        também vão no fim da tupla de cada consulta.
        """
        partes: list[str] = []
        params: list[Any] = []
        if not include_pending:
            partes.append(" AND is_pending = 0")
        if source_id is not None:
            partes.append(" AND source_id = ?")
            params.append(int(source_id))
        return "".join(partes), tuple(params)

    def known_sources(self) -> list[dict[str, Any]]:
        """Fontes que já apareceram em alguma venda ou leitura de saldo.

        Serve para o seletor da interface continuar mostrando um grupo que foi
        removido da configuração mas ainda tem histórico — sem isso, filtrar
        por ele viraria impossível e os dados ficariam inacessíveis.

        Inclui também grupos que só aparecem em ``balances``: um grupo recém
        adicionado tem saldo desde a primeira coleta, mas pode levar dias até a
        primeira venda. Sem o ``UNION`` ele ficaria fora do seletor justamente
        no período em que se quer conferir se está configurado certo.
        """
        with self._lock:
            linhas = self._conn.execute(
                """
                SELECT source_id,
                       MAX(source_name)   AS source_name,
                       MAX(account_label) AS account_label,
                       SUM(vendas)        AS vendas
                  FROM (
                       SELECT source_id, source_name, account_label, 1 AS vendas
                         FROM sales
                        UNION ALL
                       SELECT source_id, source_name, account_label, 0 AS vendas
                         FROM balances
                  )
                 GROUP BY source_id
                 ORDER BY vendas DESC, source_name
                """
            ).fetchall()
        return [
            {
                "source_id": int(linha["source_id"]),
                "source_name": linha["source_name"] or str(linha["source_id"]),
                "account_label": linha["account_label"] or "",
                "vendas": int(linha["vendas"]),
            }
            for linha in linhas
        ]

    def breakdown_by_source(
        self,
        start: datetime,
        end: datetime,
        *,
        include_pending: bool = True,
        previous: tuple[datetime, datetime] | None = None,
    ) -> list[dict[str, Any]]:
        """Total de cada grupo no intervalo, para a visão comparativa.

        Com *previous*, traz também quanto o mesmo grupo fez no período
        anterior — é o que transforma uma lista de números numa informação
        acionável: qual grupo subiu e qual caiu.
        """
        clause, extra = self._filtro(include_pending)
        with self._lock:
            linhas = self._conn.execute(
                f"""
                SELECT source_id,
                       MAX(source_name)   AS source_name,
                       MAX(account_label) AS account_label,
                       SUM(robux)         AS robux,
                       COUNT(*)           AS vendas
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY source_id
                 ORDER BY robux DESC
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra),
            ).fetchall()

            anteriores: dict[int, int] = {}
            if previous is not None:
                ini_ant, fim_ant = previous
                anteriores = {
                    int(linha["source_id"]): int(linha["robux"])
                    for linha in self._conn.execute(
                        f"""
                        SELECT source_id, SUM(robux) AS robux
                          FROM sales
                         WHERE created_ts BETWEEN ? AND ?{clause}
                         GROUP BY source_id
                        """,
                        (int(ini_ant.timestamp()), int(fim_ant.timestamp()), *extra),
                    ).fetchall()
                }

        total = sum(int(linha["robux"]) for linha in linhas) or 1
        resultado: list[dict[str, Any]] = []
        for linha in linhas:
            fonte = int(linha["source_id"])
            robux = int(linha["robux"])
            antes = anteriores.get(fonte)
            resultado.append(
                {
                    "source_id": fonte,
                    "source_name": linha["source_name"] or str(fonte),
                    "account_label": linha["account_label"] or "",
                    "robux": robux,
                    "vendas": int(linha["vendas"]),
                    "share": robux / total * 100.0,
                    "anterior": antes,
                    "variacao": (
                        (robux - antes) / antes * 100.0
                        if antes not in (None, 0)
                        else None
                    ),
                }
            )
        return resultado

    # -- Mapa de calor: dia da semana × hora ------------------------------

    def weekday_hour_matrix(
        self,
        start: datetime,
        end: datetime,
        tz_name: str = "UTC",
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> tuple[list[list[float]], list[list[float]], list[list[int]]]:
        """Média de Robux e de vendas por dia da semana e hora **local**.

        Devolve ``(robux_medio, vendas_medias, ocorrencias)``, cada um uma
        matriz 7×24 com a segunda-feira na linha 0.

        A média divide pelo número de vezes que aquela combinação apareceu no
        intervalo, e não por um divisor fixo: num recorte de 30 dias existem 4
        ou 5 sábados dependendo de onde ele começa, e usar 4 para todos faria o
        dia com 5 ocorrências parecer mais forte do que é.

        O agrupamento por hora acontece em SQL; a conversão para o fuso local é
        feita aqui, uma vez por balde de hora. Fazer o corte de dia da semana
        direto no SQL exigiria assumir um deslocamento fixo — o que quebraria
        em qualquer fuso com horário de verão.
        """
        tz = get_timezone(tz_name)
        robux = [[0.0] * 24 for _ in range(7)]
        vendas = [[0.0] * 24 for _ in range(7)]
        ocorrencias = [[0] * 24 for _ in range(7)]

        # As duas pontas são alinhadas à hora cheia, e a hora **em curso** fica
        # de fora. Sem isso o mapa mostraria a hora atual sempre fraca — ela
        # entraria como uma ocorrência inteira tendo acontecido só em parte.
        inicio_ts = int(start.timestamp()) // 3600 * 3600
        fim_ts = int(end.timestamp()) // 3600 * 3600
        # Alinhar o início para trás alarga a janela: num intervalo de dez
        # minutos que cruze a virada da hora, sobraria uma hora inteira de
        # dados anteriores ao pedido. Como o mapa só faz sentido com semanas
        # inteiras, qualquer pedido menor que uma hora devolve vazio.
        if fim_ts <= inicio_ts or (end - start) < timedelta(hours=1):
            return robux, vendas, ocorrencias

        # Toda hora do intervalo conta como uma ocorrência, mesmo sem venda:
        # senão uma hora com uma única venda alta viraria a "melhor" do mapa.
        cursor_ts = inicio_ts
        while cursor_ts < fim_ts:
            momento = datetime.fromtimestamp(cursor_ts, tz)
            ocorrencias[momento.weekday()][momento.hour] += 1
            cursor_ts += 3600

        for hora_ts, total, quantidade in self.hourly_totals(
            datetime.fromtimestamp(inicio_ts, UTC),
            datetime.fromtimestamp(fim_ts - 1, UTC),
            include_pending=include_pending,
            source_id=source_id,
        ):
            momento = datetime.fromtimestamp(hora_ts, tz)
            robux[momento.weekday()][momento.hour] += total
            vendas[momento.weekday()][momento.hour] += quantidade

        for dia in range(7):
            for hora in range(24):
                divisor = ocorrencias[dia][hora] or 1
                robux[dia][hora] /= divisor
                vendas[dia][hora] /= divisor
        return robux, vendas, ocorrencias

    # -- Ficha de um item -------------------------------------------------

    def item_summary(
        self, chave: str, *, days: int = 90, tz_name: str = "UTC",
        include_pending: bool = True, source_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Resumo de um item. *chave* é o ``item_id`` ou, na falta dele, o nome.

        É o mesmo agrupador de :meth:`top_items`, então a ficha aberta a partir
        do ranking mostra exatamente o conjunto de vendas que gerou aquela
        linha — inclusive para produtos do desenvolvedor, que às vezes chegam
        sem ``item_id``.

        *source_id* importa mais do que parece: quando a chave é o **nome** (o
        caso dos produtos sem ``item_id``), dois grupos com um item de mesmo
        nome cairiam na mesma ficha. Passar o grupo em foco mantém a ficha
        coerente com a linha do ranking que a abriu.
        """
        clause, extra = self._filtro(include_pending, source_id)
        limite = int((now_utc() - timedelta(days=days)).timestamp())
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT MAX(item_name)     AS item_name,
                       MAX(item_type)     AS item_type,
                       MAX(item_url)      AS item_url,
                       MAX(source_name)   AS source_name,
                       MAX(account_label) AS account_label,
                       MAX(item_id)       AS item_id,
                       COUNT(*)           AS vendas,
                       SUM(robux)         AS robux,
                       MIN(robux)         AS menor,
                       MAX(robux)         AS maior,
                       MIN(created_ts)    AS primeira,
                       MAX(created_ts)    AS ultima
                  FROM sales
                 WHERE COALESCE(CAST(item_id AS TEXT), item_name) = ?
                   AND created_ts >= ?{clause}
                """,
                (chave, limite, *extra),
            ).fetchone()

        if row is None or not row["vendas"]:
            return None

        historico = self.item_history(
            chave,
            days=days,
            tz_name=tz_name,
            include_pending=include_pending,
            source_id=source_id,
        )
        melhor_dia = max(historico, key=lambda linha: linha[1], default=None)
        return {
            "chave": chave,
            "item_id": row["item_id"],
            "item_name": row["item_name"],
            "item_type": row["item_type"],
            "item_url": row["item_url"],
            "source_name": row["source_name"] or "",
            "account_label": row["account_label"] or "",
            "vendas": int(row["vendas"]),
            "robux": int(row["robux"]),
            "preco_medio": int(row["robux"]) / max(1, int(row["vendas"])),
            "menor_preco": int(row["menor"]),
            "maior_preco": int(row["maior"]),
            "primeira_venda": datetime.fromtimestamp(int(row["primeira"]), UTC),
            "ultima_venda": datetime.fromtimestamp(int(row["ultima"]), UTC),
            "historico": historico,
            "melhor_dia": melhor_dia,
            "dias_parado": self._dias_parado(int(row["ultima"]), tz_name),
        }

    def item_history(
        self, chave: str, *, days: int = 90, tz_name: str = "UTC",
        include_pending: bool = True, source_id: int | None = None,
    ) -> list[tuple[date, int, int]]:
        """Histórico diário de um item: ``[(data_local, robux, vendas)]``.

        Só aparecem os dias com venda; quem desenha o gráfico preenche os
        buracos com zero — assim uma consulta de 90 dias não devolve 90 linhas
        para um item que vendeu em três.
        """
        clause, extra = self._filtro(include_pending, source_id)
        limite = int((now_utc() - timedelta(days=days)).timestamp())
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT created_ts, robux
                  FROM sales
                 WHERE COALESCE(CAST(item_id AS TEXT), item_name) = ?
                   AND created_ts >= ?{clause}
                """,
                (chave, limite, *extra),
            ).fetchall()

        tz = get_timezone(tz_name)
        totais: dict[date, int] = defaultdict(int)
        contagens: dict[date, int] = defaultdict(int)
        for row in rows:
            dia = datetime.fromtimestamp(int(row["created_ts"]), tz).date()
            totais[dia] += int(row["robux"])
            contagens[dia] += 1
        return [(dia, totais[dia], contagens[dia]) for dia in sorted(totais)]

    @staticmethod
    def _dias_parado(ultima_ts: int, tz_name: str) -> int:
        """Dias inteiros, no fuso local, desde a última venda do item.

        O "hoje" vem de :func:`now_utc`, e não de ``datetime.now``, para que o
        módulo inteiro leia o relógio por um caminho só — é o que torna possível
        testar "como fica isto às 3h da manhã" sem esperar as 3h.
        """
        tz = get_timezone(tz_name)
        ultima = datetime.fromtimestamp(ultima_ts, tz).date()
        return (to_timezone(now_utc(), tz_name).date() - ultima).days

    def stalled_items(
        self,
        *,
        silent_days: int = 5,
        lookback_days: int = 30,
        min_sales: int = 6,
        tz_name: str = "UTC",
        include_pending: bool = True,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Itens que vendiam com regularidade e pararam.

        O critério tem duas partes, e as duas importam. *Vendia com
        regularidade* (``min_sales`` no período de referência) descarta o item
        que vendeu uma vez por acaso há três semanas — esse não "parou", ele
        nunca andou. *Está calado há N dias* é o sinal de fato.

        A janela de referência exclui os dias de silêncio, senão as vendas
        recentes do próprio item entrariam na contagem e o item que acabou de
        parar levaria mais tempo para ser detectado.
        """
        clause = "" if include_pending else " AND is_pending = 0"
        agora = now_utc()
        fim_referencia = int((agora - timedelta(days=silent_days)).timestamp())
        inicio_referencia = int((agora - timedelta(days=lookback_days)).timestamp())

        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT COALESCE(CAST(item_id AS TEXT), item_name) AS chave,
                       MAX(item_name)  AS item_name,
                       MAX(item_type)  AS item_type,
                       MAX(item_url)   AS item_url,
                       MAX(source_name) AS source_name,
                       COUNT(*)        AS vendas,
                       SUM(robux)      AS robux,
                       MAX(created_ts) AS ultima
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY chave
                HAVING vendas >= ?
                 ORDER BY robux DESC
                """,
                (inicio_referencia, fim_referencia, int(min_sales)),
            ).fetchall()

            if not rows:
                return []

            # Uma segunda consulta responde "vendeu alguma coisa desde então?"
            # para todos de uma vez, em vez de uma consulta por item.
            marcador = ",".join("?" * len(rows))
            recentes = {
                linha["chave"]
                for linha in self._conn.execute(
                    f"""
                    SELECT DISTINCT COALESCE(CAST(item_id AS TEXT), item_name) AS chave
                      FROM sales
                     WHERE created_ts > ?{clause}
                       AND COALESCE(CAST(item_id AS TEXT), item_name) IN ({marcador})
                    """,
                    (fim_referencia, *[row["chave"] for row in rows]),
                ).fetchall()
            }

        dias_referencia = max(1, lookback_days - silent_days)
        parados: list[dict[str, Any]] = []
        for row in rows:
            if row["chave"] in recentes:
                continue
            parados.append(
                {
                    "chave": row["chave"],
                    "item_name": row["item_name"],
                    "item_type": row["item_type"],
                    "item_url": row["item_url"],
                    "source_name": row["source_name"] or "",
                    "vendas": int(row["vendas"]),
                    "robux": int(row["robux"]),
                    "por_dia": int(row["vendas"]) / dias_referencia,
                    "ultima_venda": datetime.fromtimestamp(int(row["ultima"]), UTC),
                    "dias_parado": self._dias_parado(int(row["ultima"]), tz_name),
                }
            )
            if len(parados) >= limit:
                break
        return parados

    def daily_totals(
        self,
        days: int = 30,
        tz_name: str = "UTC",
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> list[tuple[date, int, int]]:
        """Totais por dia **no fuso local**: ``[(data, robux, vendas)]``.

        O agrupamento acontece em Python, e não com ``date(created_utc)``, de
        propósito: no SQL a data sairia em UTC, e para o Brasil (UTC−3) tudo que
        foi vendido depois das 21h cairia no dia seguinte.
        """
        limite = now_utc() - timedelta(days=days)
        clause, extra = self._filtro(include_pending, source_id)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT created_ts, robux
                  FROM sales
                 WHERE created_ts >= ?{clause}
                """,
                (int(limite.timestamp()), *extra),
            ).fetchall()

        tz = get_timezone(tz_name)
        totais: dict[date, int] = defaultdict(int)
        contagens: dict[date, int] = defaultdict(int)
        for row in rows:
            dia = datetime.fromtimestamp(int(row["created_ts"]), tz).date()
            totais[dia] += int(row["robux"])
            contagens[dia] += 1

        return [(dia, totais[dia], contagens[dia]) for dia in sorted(totais)]

    def balance_series(
        self, start: datetime, end: datetime, *, source_id: int | None = None
    ) -> list[tuple[int, int, int]]:
        """Evolução somada de todas as fontes: ``[(epoch, disponível, pendente)]``.

        Como cada grupo é lido no mesmo ciclo, agrupar por minuto junta as
        leituras de uma mesma coleta numa linha só do gráfico.
        """
        clause = " AND source_id = ?" if source_id is not None else ""
        extra = (int(source_id),) if source_id is not None else ()
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT (captured_ts / 60) * 60 AS bucket,
                       SUM(robux)         AS robux,
                       SUM(pending_robux) AS pendente
                  FROM balances
                 WHERE captured_ts BETWEEN ? AND ?{clause}
                 GROUP BY bucket
                 ORDER BY bucket
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra),
            ).fetchall()
        return [
            (int(r["bucket"]), int(r["robux"]), int(r["pendente"])) for r in rows
        ]

    def period_total(
        self,
        start: datetime,
        end: datetime,
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> tuple[int, int]:
        """``(robux, vendas)`` de um intervalo — usado nos comparativos."""
        clause, extra = self._filtro(include_pending, source_id)
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT COALESCE(SUM(robux), 0) AS robux, COUNT(*) AS vendas
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra),
            ).fetchone()
        return int(row["robux"]), int(row["vendas"])

    # -- Chave/valor ------------------------------------------------------

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_utc) VALUES (?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET
                    value = excluded.value, updated_utc = excluded.updated_utc
                """,
                (key, value, now_utc().isoformat()),
            )

    # -- Leitura ----------------------------------------------------------

    def sales_between(
        self,
        start: datetime,
        end: datetime,
        *,
        include_pending: bool = True,
        source_ids: Sequence[int] | None = None,
        source_id: int | None = None,
    ) -> list[Sale]:
        """Vendas no intervalo ``[start, end]`` (comparação em epoch/UTC).

        Como o filtro usa ``created_ts``, o fuso em que *start* e *end* foram
        construídos é irrelevante — o que vale é o instante absoluto, que é
        exatamente o comportamento desejado para a janela rolante de 24 h.
        """
        query = [f"SELECT {_SALE_COLUMNS} FROM sales WHERE created_ts BETWEEN ? AND ?"]
        params: list[Any] = [int(start.timestamp()), int(end.timestamp())]

        if not include_pending:
            query.append("AND is_pending = 0")
        if source_id is not None:
            query.append("AND source_id = ?")
            params.append(int(source_id))
        elif source_ids:
            placeholders = ",".join("?" * len(source_ids))
            query.append(f"AND source_id IN ({placeholders})")
            params.extend(int(sid) for sid in source_ids)
        query.append("ORDER BY created_ts DESC")

        with self._lock:
            # `fetchall` numa lista de tuplas: sem row_factory, sem busca de
            # coluna por nome. Com milhares de linhas, cada acesso nomeado é
            # uma consulta a dicionário — são centenas de milhares delas.
            cursor = self._conn.execute(" ".join(query), params)
            cursor.row_factory = None
            rows = cursor.fetchall()

        criar = Sale
        de_epoch = datetime.fromtimestamp
        utc = UTC
        return [
            criar(
                transaction_id=linha[0],
                created_utc=de_epoch(linha[1], utc),
                item_name=linha[4],
                item_type=linha[5],
                robux=linha[8],
                source_kind=linha[11],
                source_id=linha[12],
                source_name=linha[13],
                item_id=linha[3],
                raw_type=linha[6] or "",
                asset_type_id=linha[7],
                is_pending=bool(linha[9]),
                buyer_id=linha[10],
                buyer_name=linha[14] or "",
                item_url=linha[15],
                place_id=linha[16],
                account_id=linha[17] or "",
                account_label=linha[18] or "",
            )
            for linha in rows
        ]

    def stats_between(
        self, start: datetime, end: datetime, *, include_pending: bool = True
    ) -> SaleStats:
        """Estatísticas do intervalo, agregadas **em SQL**.

        A versão anterior carregava todas as vendas em objetos ``Sale`` e
        somava em Python. Com alguns milhares de linhas isso significa criar
        milhares de objetos só para produzir sete números. Aqui o SQLite faz as
        somas lendo o índice de cobertura, e só as duas vendas que interessam
        (a maior e a menor) viram objetos.
        """
        clause = "" if include_pending else " AND is_pending = 0"
        params = (int(start.timestamp()), int(end.timestamp()))

        with self._lock:
            resumo = self._conn.execute(
                f"""
                SELECT COUNT(*)                                        AS vendas,
                       COALESCE(SUM(robux), 0)                         AS total,
                       COALESCE(SUM(CASE WHEN is_pending THEN robux END), 0) AS pendente,
                       MAX(robux)                                      AS maior,
                       MIN(robux)                                      AS menor
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                """,
                params,
            ).fetchone()

            if not resumo or not int(resumo["vendas"]):
                return SaleStats(window_start=start, window_end=end)

            tipos = self._conn.execute(
                f"""
                SELECT item_type, SUM(robux) AS robux, COUNT(*) AS vendas
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY item_type
                 ORDER BY robux DESC, item_type
                """,
                params,
            ).fetchall()

            extremos = {}
            for rotulo, valor in (("maior", resumo["maior"]), ("menor", resumo["menor"])):
                linha = self._conn.execute(
                    f"""
                    SELECT * FROM sales
                     WHERE created_ts BETWEEN ? AND ? AND robux = ?{clause}
                     LIMIT 1
                    """,
                    (*params, int(valor)),
                ).fetchone()
                extremos[rotulo] = self._row_to_sale(linha) if linha else None

        quantidade = int(resumo["vendas"])
        total = int(resumo["total"])
        return SaleStats(
            total_robux=total,
            sale_count=quantidade,
            average_robux=total / quantidade,
            highest=extremos["maior"],
            lowest=extremos["menor"],
            by_type=tuple(
                TypeBreakdown(
                    item_type=str(r["item_type"]),
                    total_robux=int(r["robux"]),
                    sale_count=int(r["vendas"]),
                )
                for r in tipos
            ),
            window_start=start,
            window_end=end,
            pending_robux=int(resumo["pendente"]),
        )

    def hourly_totals(
        self,
        start: datetime,
        end: datetime,
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> list[tuple[int, int, int]]:
        """Agregação por hora: ``[(epoch_da_hora, robux, qtd_vendas)]``.

        O agrupamento é feito em SQL (``created_ts / 3600``) para não trazer
        todas as linhas à memória; a conversão para o fuso local acontece na
        camada de gráficos.
        """
        clause, extra = self._filtro(include_pending, source_id)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT (created_ts / 3600) * 3600 AS hour_ts,
                       SUM(robux)                 AS robux,
                       COUNT(*)                   AS sales
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY hour_ts
                 ORDER BY hour_ts
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra),
            ).fetchall()
        return [(int(r["hour_ts"]), int(r["robux"]), int(r["sales"])) for r in rows]

    def hourly_series(
        self,
        start: datetime,
        end: datetime,
        tz_name: str = "UTC",
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> list[tuple[datetime, int, int]]:
        """Série horária de qualquer intervalo, com as horas vazias zeradas.

        Diferente de :meth:`hourly_totals`, que devolve só as horas com venda,
        aqui **toda** hora do intervalo aparece. É isso que permite sobrepor
        dois dias no mesmo gráfico: as séries ficam alinhadas posição a
        posição, e uma hora sem venda vira zero em vez de sumir e deslocar a
        curva.

        Returns:
            ``[(hora_local, robux, vendas)]`` em ordem crescente.
        """
        brutos = {
            hora: (robux, vendas)
            for hora, robux, vendas in self.hourly_totals(
                start, end, include_pending=include_pending, source_id=source_id
            )
        }
        tz = get_timezone(tz_name)
        serie: list[tuple[datetime, int, int]] = []

        # Alinha ao início da hora para o primeiro balde não nascer cortado.
        cursor = int(start.timestamp()) // 3600 * 3600
        limite = int(end.timestamp())
        while cursor <= limite:
            robux, vendas = brutos.get(cursor, (0, 0))
            serie.append((datetime.fromtimestamp(cursor, tz), robux, vendas))
            cursor += 3600
        return serie

    def average_hourly_profile(
        self,
        end: datetime,
        *,
        days: int = 7,
        tz_name: str = "UTC",
        include_pending: bool = True,
        hours: int = 24,
        source_id: int | None = None,
    ) -> list[float]:
        """Média de Robux por posição de hora nos últimos *days* dias.

        Devolve uma lista de *hours* valores: quanto foi faturado, em média, na
        1ª hora do dia, na 2ª, e assim por diante. Serve de linha de referência
        — "o dia está acima ou abaixo do meu ritmo normal?" — sem depender de um
        único dia anterior, que pode ter sido atípico.
        """
        if days < 1:
            return []

        somas = [0.0] * hours
        for deslocamento in range(1, days + 1):
            # O dia N atrás é ``[end - N dias, end - (N-1) dias]``. Ancorar o
            # fim em ``end - N dias`` deslocaria toda a média em um dia — o
            # que passa despercebido no gráfico, porque a curva continua com
            # cara de plausível.
            dia_inicio = end - timedelta(days=deslocamento)
            dia_fim = end - timedelta(days=deslocamento - 1)
            serie = self.hourly_series(
                dia_inicio, dia_fim, tz_name,
                include_pending=include_pending, source_id=source_id,
            )
            for posicao, (_, robux, _) in enumerate(serie[:hours]):
                somas[posicao] += robux
        return [total / days for total in somas]

    def totals_by_type(
        self,
        start: datetime,
        end: datetime,
        *,
        include_pending: bool = True,
        source_id: int | None = None,
    ) -> list[tuple[str, int, int]]:
        """Agregação por tipo: ``[(tipo, robux, qtd_vendas)]`` já ordenada."""
        clause, extra = self._filtro(include_pending, source_id)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT item_type, SUM(robux) AS robux, COUNT(*) AS sales
                  FROM sales
                 WHERE created_ts BETWEEN ? AND ?{clause}
                 GROUP BY item_type
                 ORDER BY robux DESC
                """,
                (int(start.timestamp()), int(end.timestamp()), *extra),
            ).fetchall()
        return [(str(r["item_type"]), int(r["robux"]), int(r["sales"])) for r in rows]

    def history(self, limit: int = 100) -> list[dict[str, Any]]:
        """Últimas coletas registradas, da mais recente para a mais antiga."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM history ORDER BY finished_utc DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]

    def asset_type_cache(self, limit: int = 5000) -> dict[int, int | None]:
        """Pares ``item_id -> asset_type_id`` já descobertos em coletas anteriores.

        Serve de semente para o cache do scraper: um item já classificado antes
        não gera nova requisição de enriquecimento (requisito de performance
        "evitar requisições desnecessárias").
        """
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT item_id, asset_type_id
                  FROM sales
                 WHERE item_id IS NOT NULL AND asset_type_id IS NOT NULL
                 GROUP BY item_id
                 ORDER BY MAX(created_ts) DESC
                 LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return {int(r["item_id"]): int(r["asset_type_id"]) for r in rows}

    def count_sales(self) -> int:
        """Total de vendas armazenadas (todas as janelas)."""
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS total FROM sales").fetchone()
        return int(row["total"]) if row else 0

    def vacuum(self) -> None:
        """Compacta o arquivo do banco (uso manual/manutenção)."""
        with self._lock:
            self._conn.execute("VACUUM")

    # -- Conversões -------------------------------------------------------

    @staticmethod
    def _row_to_balance(row: sqlite3.Row) -> BalanceSnapshot:
        """Converte uma linha de ``balances`` em :class:`BalanceSnapshot`."""
        return BalanceSnapshot(
            source_kind=row["source_kind"],
            source_id=int(row["source_id"]),
            source_name=row["source_name"] or "",
            robux=int(row["robux"]),
            pending_robux=int(row["pending_robux"] or 0),
            captured_utc=parse_roblox_datetime(row["captured_utc"]),
            account_id=row["account_id"] or "",
            account_label=row["account_label"] or "",
        )

    @staticmethod
    def _row_to_sale(row: sqlite3.Row) -> Sale:
        """Converte uma linha de ``sales`` de volta para :class:`Sale`.

        A data vem de ``created_ts`` (epoch inteiro) e não do texto ISO: é o
        mesmo instante, mas ``fromtimestamp`` é uma conversão numérica direta,
        enquanto reinterpretar a string passaria por regex e parsing a cada
        linha — com milhares de linhas por consulta, a diferença é grande.
        """
        return Sale(
            transaction_id=row["transaction_id"],
            created_utc=datetime.fromtimestamp(row["created_ts"], UTC),
            item_name=row["item_name"],
            item_type=row["item_type"],
            robux=int(row["robux"]),
            source_kind=row["source_kind"],
            source_id=int(row["source_id"]),
            source_name=row["source_name"],
            item_id=row["item_id"],
            raw_type=row["raw_type"] or "",
            asset_type_id=row["asset_type_id"],
            is_pending=bool(row["is_pending"]),
            buyer_id=row["buyer_id"],
            buyer_name=row["buyer_name"] or "",
            item_url=row["item_url"],
            place_id=row["place_id"],
            account_id=(row["account_id"] if "account_id" in row.keys() else "") or "",
            account_label=(row["account_label"] if "account_label" in row.keys() else "") or "",
        )
