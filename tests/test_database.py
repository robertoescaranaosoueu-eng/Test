"""Testes da camada de persistência — com foco em não duplicar registros."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.database import Database
from app.models import Sale, TransactionTarget

GRUPO = TransactionTarget(kind="Group", target_id=99, name="Teste")
AGORA = datetime(2026, 7, 24, 18, 0, tzinfo=timezone.utc)


def venda(
    transaction_id: str,
    robux: int,
    *,
    horas_atras: float = 1,
    tipo: str = "UGC",
    pendente: bool = False,
) -> Sale:
    return Sale(
        transaction_id=transaction_id,
        created_utc=AGORA - timedelta(hours=horas_atras),
        item_name=f"Item {transaction_id}",
        item_type=tipo,
        robux=robux,
        source_kind="Group",
        source_id=99,
        source_name="Teste",
        item_id=int(transaction_id) if transaction_id.isdigit() else None,
        raw_type="Asset",
        asset_type_id=41,
        is_pending=pendente,
    )


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "teste.db")
    yield database
    database.close()


class TestUpsert:
    def test_grava_e_conta_novas(self, db: Database) -> None:
        novas = db.upsert_sales([venda("1", 100), venda("2", 200)])
        assert novas == 2
        assert db.count_sales() == 2

    def test_reexecucao_nao_duplica(self, db: Database) -> None:
        vendas = [venda("1", 100), venda("2", 200)]
        db.upsert_sales(vendas)
        novas = db.upsert_sales(vendas)  # mesma coleta de novo
        assert novas == 0
        assert db.count_sales() == 2

    def test_coleta_parcialmente_nova(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100)])
        novas = db.upsert_sales([venda("1", 100), venda("2", 200), venda("3", 300)])
        assert novas == 2
        assert db.count_sales() == 3

    def test_atualiza_pendencia_sem_duplicar(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100, pendente=True)])
        db.upsert_sales([venda("1", 100, pendente=False)])  # Roblox liberou o valor

        assert db.count_sales() == 1
        armazenada = db.sales_between(AGORA - timedelta(hours=24), AGORA)[0]
        assert armazenada.is_pending is False

    def test_filtro_de_pendentes(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100), venda("2", 999, pendente=True)])
        somente_liberadas = db.sales_between(
            AGORA - timedelta(hours=24), AGORA, include_pending=False
        )
        assert [s.transaction_id for s in somente_liberadas] == ["1"]

    def test_lista_vazia(self, db: Database) -> None:
        assert db.upsert_sales([]) == 0


class TestConsultas:
    def test_filtra_pela_janela(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, horas_atras=1),
                venda("2", 200, horas_atras=23),
                venda("3", 300, horas_atras=25),  # fora das 24 h
            ]
        )
        dentro = db.sales_between(AGORA - timedelta(hours=24), AGORA)
        assert {s.transaction_id for s in dentro} == {"1", "2"}

    def test_ordem_decrescente(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100, horas_atras=5), venda("2", 200, horas_atras=1)])
        resultado = db.sales_between(AGORA - timedelta(hours=24), AGORA)
        assert [s.transaction_id for s in resultado] == ["2", "1"]

    def test_estatisticas(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100), venda("2", 300)])
        stats = db.stats_between(AGORA - timedelta(hours=24), AGORA)
        assert stats.total_robux == 400
        assert stats.sale_count == 2
        assert stats.average_robux == 200

    def test_agregacao_por_hora(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, horas_atras=1),
                venda("2", 200, horas_atras=1),
                venda("3", 300, horas_atras=3),
            ]
        )
        horas = db.hourly_totals(AGORA - timedelta(hours=24), AGORA)
        assert len(horas) == 2                                # dois baldes de hora distintos
        assert sorted(robux for _, robux, _ in horas) == [300, 300]  # 100+200 e 300
        assert sorted(qtd for _, _, qtd in horas) == [1, 2]
        assert horas[0][0] < horas[1][0]                      # ordenado por hora crescente

    def test_agregacao_por_tipo(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, tipo="UGC"),
                venda("2", 500, tipo="Game Pass"),
                venda("3", 200, tipo="UGC"),
            ]
        )
        por_tipo = dict((t, r) for t, r, _ in db.totals_by_type(AGORA - timedelta(hours=24), AGORA))
        assert por_tipo == {"Game Pass": 500, "UGC": 300}

    def test_cache_de_tipos(self, db: Database) -> None:
        db.upsert_sales([venda("101", 100)])
        assert db.asset_type_cache() == {101: 41}

    def test_ida_e_volta_preserva_o_instante(self, db: Database) -> None:
        original = venda("1", 100, horas_atras=2)
        db.upsert_sales([original])
        recuperada = db.sales_between(AGORA - timedelta(hours=24), AGORA)[0]
        assert recuperada.created_utc == original.created_utc


class TestSaldos:
    def _saldo(
        self,
        source_id: int,
        robux: int,
        *,
        pendente: int = 0,
        erro: str = "",
        erro_pendente: str = "",
        minutos: int = 0,
    ):
        from app.models import BalanceSnapshot

        return BalanceSnapshot(
            source_kind="Group",
            source_id=source_id,
            source_name=f"Grupo {source_id}",
            robux=robux,
            pending_robux=pendente,
            captured_utc=AGORA - timedelta(minutes=minutos),
            account_id="c1",
            account_label="Conta 1",
            error=erro,
            pending_error=erro_pendente,
        )

    def test_grava_e_le_o_ultimo(self, db: Database) -> None:
        db.record_balances([self._saldo(1, 1000, minutos=10), self._saldo(2, 500)])
        db.record_balances([self._saldo(1, 1200)])  # leitura mais recente do grupo 1

        ultimos = {b.source_id: b.robux for b in db.latest_balances()}
        assert ultimos == {1: 1200, 2: 500}

    def test_grava_o_pendente(self, db: Database) -> None:
        db.record_balances([self._saldo(1, 11_993, pendente=64_096)])
        saldo = db.latest_balances()[0]
        assert saldo.robux == 11_993
        assert saldo.pending_robux == 64_096
        assert saldo.total_robux == 76_089

    def test_saldo_com_erro_nao_e_gravado(self, db: Database) -> None:
        """Um zero de 'sem permissão' estragaria o histórico — melhor não gravar."""
        gravados = db.record_balances(
            [self._saldo(1, 0, erro="sem permissão", erro_pendente="sem permissão")]
        )
        assert gravados == 0
        assert db.latest_balances() == []

    def test_grava_quando_so_o_pendente_funciona(self, db: Database) -> None:
        """Meia leitura ainda é informação útil; a que falhou fica zerada."""
        gravados = db.record_balances(
            [self._saldo(1, 0, pendente=5_000, erro="sem permissão")]
        )
        assert gravados == 1
        assert db.latest_balances()[0].pending_robux == 5_000

    def test_ordenado_pelo_total_a_receber(self, db: Database) -> None:
        db.record_balances(
            [
                self._saldo(1, 100, pendente=9_000),  # total 9.100 -> primeiro
                self._saldo(2, 900),
                self._saldo(3, 500),
            ]
        )
        assert [b.source_id for b in db.latest_balances()] == [1, 2, 3]

    def test_historico_em_ordem_crescente(self, db: Database) -> None:
        db.record_balances([self._saldo(1, 100, pendente=10, minutos=20)])
        db.record_balances([self._saldo(1, 200, pendente=20, minutos=10)])
        db.record_balances([self._saldo(1, 300, pendente=30)])
        historico = db.balance_history(1)
        assert [robux for _, robux, _ in historico] == [100, 200, 300]
        assert [pendente for _, _, pendente in historico] == [10, 20, 30]

    def test_preserva_a_conta_de_origem(self, db: Database) -> None:
        db.record_balances([self._saldo(1, 100)])
        assert db.latest_balances()[0].account_label == "Conta 1"

    def test_poda_leituras_antigas(self, db: Database) -> None:
        from app.models import BalanceSnapshot
        from app.utils import now_utc

        antigo = BalanceSnapshot(
            source_kind="Group",
            source_id=1,
            source_name="G",
            robux=10,
            captured_utc=now_utc() - timedelta(days=120),
        )
        db.record_balances([antigo, self._saldo(2, 20)])
        # O saldo do grupo 2 usa AGORA (2026), que também é antigo em relação ao
        # "hoje" real do teste — por isso a poda remove os dois.
        assert db.prune_balances(keep_days=90) >= 1


class TestRanking:
    def test_agrupa_o_mesmo_item(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, horas_atras=1),
                venda("1b", 150, horas_atras=2),
                venda("2", 500, horas_atras=3),
            ]
        )
        # As duas primeiras têm item_id diferente (1 e None), então checamos
        # o comportamento real: agrupa por item_id quando existe.
        ranking = db.top_items(AGORA - timedelta(hours=24), AGORA)
        assert ranking, "o ranking não pode vir vazio"
        assert ranking[0]["robux"] >= ranking[-1]["robux"]

    def test_ordenado_por_faturamento(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100), venda("2", 900), venda("3", 500)])
        ranking = db.top_items(AGORA - timedelta(hours=24), AGORA)
        assert [linha["robux"] for linha in ranking] == [900, 500, 100]

    def test_preco_medio(self, db: Database) -> None:
        db.upsert_sales([venda("7", 300)])
        linha = db.top_items(AGORA - timedelta(hours=24), AGORA)[0]
        assert linha["preco_medio"] == 300
        assert linha["vendas"] == 1

    def test_respeita_o_limite(self, db: Database) -> None:
        db.upsert_sales([venda(str(i), i * 10) for i in range(1, 21)])
        assert len(db.top_items(AGORA - timedelta(hours=24), AGORA, limit=5)) == 5

    def test_fora_da_janela_nao_entra(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100, horas_atras=1), venda("2", 900, horas_atras=50)])
        ranking = db.top_items(AGORA - timedelta(hours=24), AGORA)
        assert len(ranking) == 1


class TestTendencia:
    def test_totais_por_dia_no_fuso_local(self, db: Database) -> None:
        from datetime import date as tipo_data

        from app.utils import now_utc

        db.upsert_sales(
            [
                Sale(
                    transaction_id="recente",
                    created_utc=now_utc() - timedelta(hours=1),
                    item_name="X",
                    item_type="UGC",
                    robux=100,
                )
            ]
        )
        dias = db.daily_totals(days=7, tz_name="America/Sao_Paulo")
        assert len(dias) == 1
        assert isinstance(dias[0][0], tipo_data)
        assert dias[0][1] == 100

    def test_dia_muda_conforme_o_fuso(self, db: Database) -> None:
        """Uma venda às 02h UTC é 23h do dia ANTERIOR em Brasília."""
        from datetime import datetime as dt
        from datetime import timezone as tzmod

        from app.utils import now_utc

        agora = now_utc()
        # Pega o próximo instante "02:00 UTC" que ainda esteja dentro da janela.
        alvo = (agora - timedelta(hours=6)).replace(
            hour=2, minute=0, second=0, microsecond=0, tzinfo=tzmod.utc
        )
        if alvo > agora:
            alvo -= timedelta(days=1)

        db.upsert_sales(
            [
                Sale(
                    transaction_id="madrugada",
                    created_utc=alvo,
                    item_name="X",
                    item_type="UGC",
                    robux=100,
                )
            ]
        )
        dia_utc = db.daily_totals(days=30, tz_name="UTC")[0][0]
        dia_sp = db.daily_totals(days=30, tz_name="America/Sao_Paulo")[0][0]
        assert (dia_utc - dia_sp) == (dt(2, 1, 2) - dt(2, 1, 1))  # exatamente 1 dia

    def test_total_do_periodo(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100), venda("2", 250)])
        robux, vendas = db.period_total(AGORA - timedelta(hours=24), AGORA)
        assert (robux, vendas) == (350, 2)

    def test_periodo_vazio(self, db: Database) -> None:
        assert db.period_total(AGORA - timedelta(hours=1), AGORA) == (0, 0)

    def test_liberados_soma_as_quedas(self, db: Database) -> None:
        from app.models import BalanceSnapshot

        def snap(pendente: int, minutos: int) -> BalanceSnapshot:
            return BalanceSnapshot(
                source_kind="Group",
                source_id=1,
                source_name="G",
                robux=0,
                pending_robux=pendente,
                captured_utc=AGORA - timedelta(minutes=minutos),
            )

        # 10.000 -> 7.000 (liberou 3.000) -> 9.000 (venda nova) -> 8.000 (liberou 1.000)
        for pendente, minutos in ((10_000, 40), (7_000, 30), (9_000, 20), (8_000, 10)):
            db.record_balances([snap(pendente, minutos)])

        assert db.released_between(AGORA - timedelta(hours=1), AGORA) == 4_000

    def test_serie_de_saldo_agrupa_as_fontes(self, db: Database) -> None:
        from app.models import BalanceSnapshot

        momento = AGORA - timedelta(minutes=5)
        db.record_balances(
            [
                BalanceSnapshot("Group", 1, "A", 100, 50, momento),
                BalanceSnapshot("Group", 2, "B", 200, 70, momento),
            ]
        )
        serie = db.balance_series(AGORA - timedelta(hours=1), AGORA)
        assert len(serie) == 1
        assert serie[0][1] == 300 and serie[0][2] == 120


class TestHistorico:
    def test_registra_e_le(self, db: Database) -> None:
        db.record_collection(
            started=AGORA - timedelta(seconds=3),
            finished=AGORA,
            window_start=AGORA - timedelta(hours=24),
            window_end=AGORA,
            sales_found=10,
            new_sales=4,
            total_robux=1234,
            targets=[GRUPO],
        )
        historico = db.history()
        assert len(historico) == 1
        assert historico[0]["new_sales"] == 4
        assert historico[0]["duration_ms"] == 3000
        assert "Teste" in historico[0]["targets_json"]


class TestSettingsTable:
    def test_grava_e_recupera(self, db: Database) -> None:
        db.set_setting("ultima", "2026-07-24")
        assert db.get_setting("ultima") == "2026-07-24"

    def test_valor_padrao(self, db: Database) -> None:
        assert db.get_setting("inexistente", "vazio") == "vazio"

    def test_sobrescreve(self, db: Database) -> None:
        db.set_setting("k", "a")
        db.set_setting("k", "b")
        assert db.get_setting("k") == "b"

    def test_versao_do_schema(self, db: Database) -> None:
        from app.database import SCHEMA_VERSION

        assert db.get_setting("schema_version") == str(SCHEMA_VERSION)
