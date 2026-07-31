"""Testes de migração do banco: um arquivo criado pela v1 continua funcionando."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import SCHEMA_VERSION, Database
from app.models import Sale

AGORA = datetime(2026, 7, 24, 18, 0, tzinfo=timezone.utc)

#: Schema exato da v1, sem as colunas de conta e sem a tabela `balances`.
_SCHEMA_V1 = """
CREATE TABLE sales (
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
    first_seen_utc  TEXT    NOT NULL,
    updated_utc     TEXT    NOT NULL
);
CREATE UNIQUE INDEX ux_sales_transaction ON sales (transaction_id);
CREATE TABLE settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_utc TEXT NOT NULL
);
INSERT INTO settings VALUES ('schema_version', '1', '2026-07-24T18:00:00+00:00');
INSERT INTO sales (
    transaction_id, created_utc, created_ts, item_name, item_type,
    robux, source_id, source_name, first_seen_utc, updated_utc
) VALUES (
    'antiga-1', '2026-07-24T17:00:00+00:00', 1784916000, 'Item Antigo', 'UGC',
    777, 42, 'Grupo Velho', '2026-07-24T17:00:00+00:00', '2026-07-24T17:00:00+00:00'
);
"""


def criar_banco_v1(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(_SCHEMA_V1)
    conn.commit()
    conn.close()


class TestMigracaoV1ParaV2:
    def test_abre_sem_erro(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho) as db:
            assert db.count_sales() == 1

    def test_colunas_novas_sao_adicionadas(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho):
            pass

        conn = sqlite3.connect(caminho)
        colunas = {row[1] for row in conn.execute("PRAGMA table_info(sales)")}
        conn.close()
        assert {"account_id", "account_label"} <= colunas

    def test_tabela_de_saldos_e_criada(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho) as db:
            assert db.latest_balances() == []

    def test_dados_antigos_sobrevivem(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho) as db:
            vendas = db.sales_between(AGORA - timedelta(hours=24), AGORA)
            assert len(vendas) == 1
            assert vendas[0].item_name == "Item Antigo"
            assert vendas[0].robux == 777
            assert vendas[0].account_label == ""  # ainda não pertence a conta nenhuma

    def test_versao_e_atualizada(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho) as db:
            assert db.get_setting("schema_version") == str(SCHEMA_VERSION)

    def test_grava_venda_nova_com_conta(self, tmp_path: Path) -> None:
        """Depois de migrado, o banco antigo aceita os campos novos."""
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        with Database(caminho) as db:
            nova = Sale(
                transaction_id="nova-1",
                created_utc=AGORA - timedelta(hours=1),
                item_name="Item Novo",
                item_type="UGC",
                robux=100,
                source_id=42,
                source_name="Grupo Velho",
                account_id="c1",
                account_label="Conta 1",
            )
            assert db.upsert_sales([nova]) == 1
            gravada = next(
                s
                for s in db.sales_between(AGORA - timedelta(hours=24), AGORA)
                if s.transaction_id == "nova-1"
            )
            assert gravada.account_label == "Conta 1"

    def test_migracao_e_idempotente(self, tmp_path: Path) -> None:
        caminho = tmp_path / "antigo.db"
        criar_banco_v1(caminho)
        for _ in range(3):
            with Database(caminho) as db:
                assert db.count_sales() == 1


#: Schema da v2: já tinha `balances`, mas sem a coluna de pendentes.
_BALANCES_V2 = """
CREATE TABLE balances (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source_kind   TEXT    NOT NULL,
    source_id     INTEGER NOT NULL,
    source_name   TEXT    NOT NULL DEFAULT '',
    account_id    TEXT    NOT NULL DEFAULT '',
    account_label TEXT    NOT NULL DEFAULT '',
    robux         INTEGER NOT NULL DEFAULT 0,
    captured_utc  TEXT    NOT NULL,
    captured_ts   INTEGER NOT NULL
);
INSERT INTO balances (source_kind, source_id, source_name, robux, captured_utc, captured_ts)
VALUES ('Group', 42, 'Grupo Velho', 11993, '2026-07-24T17:00:00+00:00', 1784916000);
"""


class TestMigracaoV2ParaV3:
    """A coluna `pending_robux` entra em bancos que já tinham saldos gravados."""

    def _criar_v2(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        conn.executescript(_SCHEMA_V1 + _BALANCES_V2)
        conn.execute("UPDATE settings SET value = '2' WHERE key = 'schema_version'")
        conn.commit()
        conn.close()

    def test_coluna_de_pendentes_e_adicionada(self, tmp_path: Path) -> None:
        caminho = tmp_path / "v2.db"
        self._criar_v2(caminho)
        with Database(caminho):
            pass

        conn = sqlite3.connect(caminho)
        colunas = {row[1] for row in conn.execute("PRAGMA table_info(balances)")}
        conn.close()
        assert "pending_robux" in colunas

    def test_saldo_antigo_sobrevive_com_pendente_zero(self, tmp_path: Path) -> None:
        caminho = tmp_path / "v2.db"
        self._criar_v2(caminho)
        with Database(caminho) as db:
            saldos = db.latest_balances()
            assert len(saldos) == 1
            assert saldos[0].robux == 11_993
            assert saldos[0].pending_robux == 0

    def test_grava_pendente_depois_de_migrar(self, tmp_path: Path) -> None:
        from app.models import BalanceSnapshot

        caminho = tmp_path / "v2.db"
        self._criar_v2(caminho)
        with Database(caminho) as db:
            db.record_balances(
                [
                    BalanceSnapshot(
                        source_kind="Group",
                        source_id=42,
                        source_name="Grupo Velho",
                        robux=11_993,
                        pending_robux=64_096,
                    )
                ]
            )
            assert db.latest_balances()[0].pending_robux == 64_096
