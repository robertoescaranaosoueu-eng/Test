"""Testes do histórico diário e dos comparativos.

O que está sendo verificado é a promessa central da funcionalidade: o número de
um dia encerrado **não muda mais**, e a comparação com ontem é justa (mesmo
intervalo de horas, não o dia inteiro).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.database import Database
from app.models import BalanceSnapshot, DayStats, PeriodComparison, Sale, TrendSummary

#: Meia-noite de Brasília em 25/07/2026 = 03:00 UTC.
DIA_INICIO = datetime(2026, 7, 25, 3, 0, tzinfo=timezone.utc)
SP = "America/Sao_Paulo"


def venda(tid: str, robux: int, *, momento: datetime, tipo: str = "UGC", item: int = 1) -> Sale:
    return Sale(
        transaction_id=tid,
        created_utc=momento,
        item_name=f"Item {item}",
        item_type=tipo,
        robux=robux,
        item_id=item,
        source_id=42,
        source_name="Grupo Teste",
    )


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "diario.db")
    yield database
    database.close()


class TestFechamentoDoDia:
    def test_consolida_o_dia(self, db: Database) -> None:
        fim = DIA_INICIO + timedelta(hours=20)
        db.upsert_sales(
            [
                venda("1", 100, momento=DIA_INICIO + timedelta(hours=2), item=1),
                venda("2", 400, momento=DIA_INICIO + timedelta(hours=5), item=2),
                venda("3", 100, momento=DIA_INICIO + timedelta(hours=9), item=1),
            ]
        )
        dia = db.snapshot_day(DIA_INICIO, fim, tz_name=SP)

        assert dia.day == date(2026, 7, 25)
        assert dia.robux == 600
        assert dia.sales_count == 3
        assert dia.unique_items == 2, "duas vendas do mesmo item contam como um item"
        assert dia.best_sale == 400
        assert dia.average_sale == 200

    def test_usa_o_fuso_local_para_nomear_o_dia(self, db: Database) -> None:
        """03:00 UTC é meia-noite em Brasília: o dia é 25, não 24."""
        db.upsert_sales([venda("1", 50, momento=DIA_INICIO + timedelta(minutes=30))])
        dia = db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=1), tz_name=SP)
        assert dia.day == date(2026, 7, 25)

    def test_ignora_vendas_de_fora_do_dia(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("dentro", 100, momento=DIA_INICIO + timedelta(hours=1)),
                venda("antes", 900, momento=DIA_INICIO - timedelta(hours=2)),
                venda("depois", 900, momento=DIA_INICIO + timedelta(hours=30)),
            ]
        )
        dia = db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=24), tz_name=SP)
        assert dia.robux == 100

    def test_tipo_que_mais_rendeu(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, momento=DIA_INICIO + timedelta(hours=1), tipo="UGC", item=1),
                venda("2", 900, momento=DIA_INICIO + timedelta(hours=2), tipo="Game Pass", item=2),
            ]
        )
        dia = db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=5), tz_name=SP)
        assert dia.top_type == "Game Pass"
        assert dia.by_type == {"UGC": 100, "Game Pass": 900}

    def test_dia_sem_venda(self, db: Database) -> None:
        dia = db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=24), tz_name=SP)
        assert dia.robux == 0 and dia.sales_count == 0
        assert dia.average_sale == 0 and dia.top_type == "—"

    def test_grava_saldo_de_fechamento(self, db: Database) -> None:
        dia = db.snapshot_day(
            DIA_INICIO,
            DIA_INICIO + timedelta(hours=24),
            tz_name=SP,
            balance_end=11_993,
            pending_end=64_096,
        )
        assert dia.balance_end == 11_993
        gravado = db.day_stats(date(2026, 7, 25))
        assert gravado is not None and gravado.pending_end == 64_096


class TestLimiteDoDiaAs21h:
    """21:00 em Brasília é meia-noite em UTC — o instante em que o Roblox vira."""

    def test_periodo_comeca_na_meia_noite_utc(self) -> None:
        from datetime import timezone as tzmod

        from app.utils import daily_window

        agora = datetime(2026, 7, 25, 18, 0, tzinfo=timezone.utc)
        inicio, _ = daily_window("21:00", SP, reference=agora)
        em_utc = inicio.astimezone(tzmod.utc)
        assert (em_utc.hour, em_utc.minute) == (0, 0)

    def test_rotulo_segue_o_dia_dominante(self) -> None:
        """O período 24/07 21h → 25/07 21h passa 21 das 24 h no dia 25."""
        from app.utils import day_label

        inicio = datetime(2026, 7, 25, 0, 0, tzinfo=timezone.utc)  # 24/07 21h em SP
        assert day_label(inicio, SP) == date(2026, 7, 25)

    def test_meia_noite_continua_igual(self) -> None:
        """Quem preferir o limite antigo não vê o rótulo mudar."""
        from app.utils import day_label

        inicio = datetime(2026, 7, 25, 3, 0, tzinfo=timezone.utc)  # 25/07 00h em SP
        assert day_label(inicio, SP) == date(2026, 7, 25)

    def test_snapshot_usa_o_rotulo_correto(self, db: Database) -> None:
        inicio = datetime(2026, 7, 25, 0, 0, tzinfo=timezone.utc)  # 24/07 21h em SP
        db.upsert_sales([venda("1", 500, momento=inicio + timedelta(hours=5))])
        dia = db.snapshot_day(inicio, inicio + timedelta(hours=24), tz_name=SP)
        assert dia.day == date(2026, 7, 25)
        assert dia.robux == 500


class TestJanelaDeOntem:
    """"Ontem" precisa ser o dia que o Roblox fechou, não 00h→00h local."""

    def _settings(self):
        from app.settings import AppSettings

        s = AppSettings()
        s.daily_reset_time = "21:00"
        s.timezone = SP
        return s

    def test_periodo_anterior_vai_de_21h_a_21h(self) -> None:
        from zoneinfo import ZoneInfo

        agora = datetime(2026, 7, 25, 18, 0, tzinfo=ZoneInfo(SP))
        inicio, fim = self._settings().previous_window(reference=agora)

        assert (inicio.day, inicio.hour) == (23, 21)
        assert (fim.day, fim.hour) == (24, 21)
        assert (fim - inicio).total_seconds() == 24 * 3600

    def test_encaixa_exatamente_antes_do_periodo_atual(self) -> None:
        from zoneinfo import ZoneInfo

        settings = self._settings()
        agora = datetime(2026, 7, 25, 18, 0, tzinfo=ZoneInfo(SP))
        inicio_hoje, _ = settings.current_window(reference=agora)
        _, fim_ontem = settings.previous_window(reference=agora)

        assert fim_ontem == inicio_hoje, "ontem termina onde hoje começa"

    def test_comeca_na_meia_noite_utc(self) -> None:
        from datetime import timezone as tzmod
        from zoneinfo import ZoneInfo

        agora = datetime(2026, 7, 25, 18, 0, tzinfo=ZoneInfo(SP))
        inicio, _ = self._settings().previous_window(reference=agora)
        assert inicio.astimezone(tzmod.utc).hour == 0

    def test_total_de_ontem_respeita_o_limite(self, db: Database) -> None:
        """Uma venda às 22h de ontem pertence ao dia seguinte, não a ontem."""
        from zoneinfo import ZoneInfo

        settings = self._settings()
        agora = datetime(2026, 7, 25, 18, 0, tzinfo=ZoneInfo(SP))
        ini_ontem, fim_ontem = settings.previous_window(reference=agora)

        db.upsert_sales(
            [
                # 23/07 às 22h: dentro do período que começou às 21h do dia 23.
                venda("dentro", 500, momento=ini_ontem + timedelta(hours=1)),
                # 24/07 às 22h: já é o período seguinte.
                venda("fora", 900, momento=fim_ontem + timedelta(hours=1)),
            ]
        )
        total, _ = db.period_total(ini_ontem, fim_ontem)
        assert total == 500

    def test_modo_rolante_tambem_responde(self) -> None:
        settings = self._settings()
        settings.window_mode = "rolling"
        inicio, fim = settings.previous_window()
        assert (fim - inicio).total_seconds() == 24 * 3600


class TestMigracaoDoHorario:
    def test_config_antiga_migra_para_21h(self) -> None:
        from app.settings import AppSettings

        settings = AppSettings.from_dict(
            {"daily_reset_time": "00:00", "timezone": "America/Sao_Paulo"}
        )
        mensagens = settings.migrate_config()

        assert settings.daily_reset_time == "21:00"
        assert settings.config_version == 1
        assert mensagens and "21:00" in mensagens[0]

    def test_horario_escolhido_pelo_usuario_e_respeitado(self) -> None:
        from app.settings import AppSettings

        settings = AppSettings.from_dict({"daily_reset_time": "06:00"})
        settings.migrate_config()
        assert settings.daily_reset_time == "06:00"

    def test_outro_fuso_nao_migra(self) -> None:
        """21:00 só equivale a meia-noite UTC no horário de Brasília."""
        from app.settings import AppSettings

        settings = AppSettings.from_dict(
            {"daily_reset_time": "00:00", "timezone": "Europe/Lisbon"}
        )
        settings.migrate_config()
        assert settings.daily_reset_time == "00:00"

    def test_migra_uma_vez_so(self) -> None:
        from app.settings import AppSettings

        settings = AppSettings.from_dict({"daily_reset_time": "00:00"})
        settings.migrate_config()
        settings.daily_reset_time = "00:00"  # usuário voltou de propósito
        assert settings.migrate_config() == []
        assert settings.daily_reset_time == "00:00"


class TestReconsolidacao:
    """Depois de recuperar dias fechados, o histórico precisa ser refeito."""

    def test_reabre_e_recalcula_dias_encerrados(self, db: Database) -> None:
        inicio = DIA_INICIO
        db.snapshot_day(inicio, inicio + timedelta(hours=24), tz_name=SP, close=True)
        assert db.day_stats(date(2026, 7, 25)).robux == 0

        # A recuperação traz vendas daquele dia depois do fechamento.
        db.upsert_sales([venda("tardia", 750, momento=inicio + timedelta(hours=10))])
        refeitos = db.resnapshot_range(
            inicio, inicio + timedelta(hours=24), tz_name=SP, reset_time="00:00"
        )

        assert refeitos >= 1
        assert db.day_stats(date(2026, 7, 25)).robux == 750

    def test_intervalo_de_varios_dias(self, db: Database) -> None:
        inicio = DIA_INICIO - timedelta(days=2)
        refeitos = db.resnapshot_range(
            inicio, DIA_INICIO, tz_name=SP, reset_time="00:00"
        )
        assert refeitos == 2


class TestDiaEncerradoNaoMuda:
    """A garantia mais importante: histórico encerrado é imutável."""

    def test_reescrita_e_bloqueada(self, db: Database) -> None:
        db.upsert_sales([venda("1", 500, momento=DIA_INICIO + timedelta(hours=1))])
        db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=24), tz_name=SP, close=True)

        # Simula a poda das vendas antigas e uma nova consolidação.
        with db._lock:
            db._conn.execute("DELETE FROM sales")
        db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=24), tz_name=SP)

        gravado = db.day_stats(date(2026, 7, 25))
        assert gravado is not None
        assert gravado.robux == 500, "o dia encerrado não pode voltar a zero"
        assert gravado.is_closed is True

    def test_dia_aberto_ainda_atualiza(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100, momento=DIA_INICIO + timedelta(hours=1))])
        db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=2), tz_name=SP)

        db.upsert_sales([venda("2", 250, momento=DIA_INICIO + timedelta(hours=3))])
        db.snapshot_day(DIA_INICIO, DIA_INICIO + timedelta(hours=4), tz_name=SP)

        gravado = db.day_stats(date(2026, 7, 25))
        assert gravado is not None and gravado.robux == 350


class TestHistorico:
    def test_ordem_crescente(self, db: Database) -> None:
        for offset in range(3):
            inicio = DIA_INICIO - timedelta(days=offset)
            db.upsert_sales([venda(f"v{offset}", 100 * (offset + 1), momento=inicio + timedelta(hours=1))])
            db.snapshot_day(inicio, inicio + timedelta(hours=24), tz_name=SP, close=True)

        historico = db.daily_history()
        assert [d.day for d in historico] == sorted(d.day for d in historico)
        assert len(historico) == 3

    def test_reconstroi_a_partir_das_vendas(self, db: Database) -> None:
        """Três dias locais distintos, ancorados ao meio-dia de cada um.

        A versão anterior usava ``agora - 2 h`` para representar "hoje". Entre
        00:00 e 02:00 no horário de Brasília isso cai no dia **anterior**, e aí
        "hoje" e "ontem" viravam o mesmo dia — o teste falhava sozinho de
        madrugada, sem nenhuma mudança no código.
        """
        from app.utils import get_timezone, now_utc

        agora_local = now_utc().astimezone(get_timezone(SP))
        # Meia-noite local de hoje: a âncora dos dias anteriores. Os dois dias
        # passados vão ao meio-dia deles, e o de hoje um minuto atrás — assim
        # os três instantes são passados e caem em datas locais distintas em
        # qualquer hora do dia em que a suíte rodar.
        meia_noite = agora_local.replace(hour=0, minute=0, second=0, microsecond=0)
        db.upsert_sales(
            [
                venda("hoje", 300, momento=agora_local - timedelta(minutes=1)),
                venda("ontem", 200, momento=meia_noite - timedelta(hours=12)),
                venda("anteontem", 100, momento=meia_noite - timedelta(days=1, hours=12)),
            ]
        )
        dias = db.rebuild_daily_stats(tz_name=SP, reset_time="00:00")
        assert dias >= 3

        historico = db.daily_history()
        assert sum(d.robux for d in historico) == 600
        # Dias no passado nascem já encerrados; o de hoje continua aberto.
        assert any(d.is_closed for d in historico)
        assert not historico[-1].is_closed

    def test_reconstrucao_sem_vendas(self, db: Database) -> None:
        assert db.rebuild_daily_stats(tz_name=SP) == 0


class TestSerieHoraria:
    """Séries alinhadas — é o que permite sobrepor dois dias no mesmo gráfico."""

    def test_preenche_horas_vazias(self, db: Database) -> None:
        db.upsert_sales(
            [
                venda("1", 100, momento=DIA_INICIO + timedelta(hours=1)),
                venda("2", 300, momento=DIA_INICIO + timedelta(hours=5)),
            ]
        )
        serie = db.hourly_series(DIA_INICIO, DIA_INICIO + timedelta(hours=7), SP)

        assert len(serie) == 8, "toda hora do intervalo precisa existir"
        valores = [robux for _, robux, _ in serie]
        assert valores == [0, 100, 0, 0, 0, 300, 0, 0]

    def test_dois_dias_ficam_alinhados(self, db: Database) -> None:
        """A mesma hora do dia cai no mesmo índice nas duas séries."""
        ontem = DIA_INICIO - timedelta(days=1)
        db.upsert_sales(
            [
                venda("hoje", 500, momento=DIA_INICIO + timedelta(hours=3)),
                venda("ontem", 200, momento=ontem + timedelta(hours=3)),
            ]
        )
        serie_hoje = db.hourly_series(DIA_INICIO, DIA_INICIO + timedelta(hours=6), SP)
        serie_ontem = db.hourly_series(ontem, ontem + timedelta(hours=6), SP)

        assert len(serie_hoje) == len(serie_ontem)
        assert serie_hoje[3][1] == 500
        assert serie_ontem[3][1] == 200

    def test_hora_local_no_eixo(self, db: Database) -> None:
        db.upsert_sales([venda("1", 100, momento=DIA_INICIO)])
        serie = db.hourly_series(DIA_INICIO, DIA_INICIO + timedelta(hours=2), SP)
        # 03:00 UTC é meia-noite em Brasília.
        assert serie[0][0].hour == 0

    def test_intervalo_vazio(self, db: Database) -> None:
        serie = db.hourly_series(DIA_INICIO, DIA_INICIO + timedelta(hours=3), SP)
        assert len(serie) == 4
        assert all(robux == 0 for _, robux, _ in serie)


class TestPerfilMedio:
    def test_media_por_posicao_de_hora(self, db: Database) -> None:
        """Duas manhãs de 100 e 300 na mesma hora dão média 200."""
        fim = DIA_INICIO
        db.upsert_sales(
            [
                venda("d1", 100, momento=fim - timedelta(days=1) + timedelta(hours=2)),
                venda("d2", 300, momento=fim - timedelta(days=2) + timedelta(hours=2)),
            ]
        )
        perfil = db.average_hourly_profile(fim, days=2, tz_name=SP, hours=24)

        assert len(perfil) == 24
        # A hora 2 do intervalo de 24 h que termina em `fim`.
        assert max(perfil) == 200.0

    def test_sem_dados(self, db: Database) -> None:
        perfil = db.average_hourly_profile(DIA_INICIO, days=7, tz_name=SP, hours=24)
        assert perfil == [0.0] * 24

    def test_dias_invalidos(self, db: Database) -> None:
        assert db.average_hourly_profile(DIA_INICIO, days=0, tz_name=SP) == []


class TestComparacao:
    def test_compara_o_mesmo_intervalo_de_horas(self, db: Database) -> None:
        """Às 15h, 'hoje' vale contra as primeiras 15h de ontem."""
        inicio = DIA_INICIO
        fim = DIA_INICIO + timedelta(hours=15)
        db.upsert_sales(
            [
                venda("hoje", 1000, momento=inicio + timedelta(hours=3)),
                venda("ontem_cedo", 500, momento=inicio - timedelta(days=1) + timedelta(hours=3)),
                # Esta caiu às 20h de ontem: fora das primeiras 15 h, não conta.
                venda("ontem_tarde", 9999, momento=inicio - timedelta(days=1) + timedelta(hours=20)),
            ]
        )
        comparacao = db.compare_with_previous(
            inicio, fim, label="Hoje vs ontem", offset=timedelta(days=1)
        )
        assert comparacao.current == 1000
        assert comparacao.previous == 500
        assert comparacao.percent == 100.0
        assert comparacao.direction == "up"

    def test_queda(self, db: Database) -> None:
        inicio, fim = DIA_INICIO, DIA_INICIO + timedelta(hours=10)
        db.upsert_sales(
            [
                venda("hoje", 400, momento=inicio + timedelta(hours=1)),
                venda("ontem", 1000, momento=inicio - timedelta(days=1) + timedelta(hours=1)),
            ]
        )
        comparacao = db.compare_with_previous(
            inicio, fim, label="x", offset=timedelta(days=1)
        )
        assert comparacao.direction == "down"
        assert comparacao.percent == -60.0
        assert comparacao.delta == -600

    def test_sem_base_de_comparacao(self, db: Database) -> None:
        inicio, fim = DIA_INICIO, DIA_INICIO + timedelta(hours=10)
        db.upsert_sales([venda("hoje", 400, momento=inicio + timedelta(hours=1))])
        comparacao = db.compare_with_previous(inicio, fim, label="x", offset=timedelta(days=1))
        assert comparacao.percent is None
        assert "primeiro período" in comparacao.describe()


class TestPeriodComparison:
    def test_variacao_pequena_e_estavel(self) -> None:
        assert PeriodComparison("x", current=1005, previous=1000).direction == "flat"

    def test_setas(self) -> None:
        assert PeriodComparison("x", 200, 100).arrow == "▲"
        assert PeriodComparison("x", 50, 100).arrow == "▼"

    def test_descricao(self) -> None:
        texto = PeriodComparison("x", 12_430, 10_000).describe()
        assert "▲" in texto and "24%" in texto


class TestTrendSummary:
    def _resumo(self, media7: float, media30: float, streak: int = 0, dias: int = 30) -> TrendSummary:
        vazio = PeriodComparison("x", 0, 0)
        return TrendSummary(
            today=vazio, week=vazio, month=vazio,
            average_7=media7, average_30=media30, streak=streak, days_recorded=dias,
        )

    def test_impulso_positivo(self) -> None:
        resumo = self._resumo(1200, 1000)
        assert abs(resumo.momentum - 20.0) < 1e-9
        assert "alta" in resumo.verdict()

    def test_impulso_negativo(self) -> None:
        assert "queda" in self._resumo(700, 1000).verdict()

    def test_estavel(self) -> None:
        assert "estáveis" in self._resumo(1010, 1000).verdict()

    def test_sequencia_aparece_no_veredito(self) -> None:
        assert "3 dias seguidos de alta" in self._resumo(1200, 1000, streak=3).verdict()

    def test_historico_curto(self) -> None:
        assert "juntando histórico" in self._resumo(0, 0, dias=1).verdict()


class TestSequenciaDeDias:
    def _dias(self, valores: list[int]) -> list[DayStats]:
        return [
            DayStats(day=date(2026, 7, 1) + timedelta(days=i), robux=v, is_closed=True)
            for i, v in enumerate(valores)
        ]

    def test_alta_seguida(self, db: Database) -> None:
        assert db._streak(self._dias([100, 200, 300, 400])) == 3

    def test_queda_seguida(self, db: Database) -> None:
        assert db._streak(self._dias([400, 300, 200])) == -2

    def test_sequencia_interrompida(self, db: Database) -> None:
        # …100, 200, 150, 300 -> só o último passo é alta
        assert db._streak(self._dias([100, 200, 150, 300])) == 1

    def test_dias_iguais_zeram(self, db: Database) -> None:
        assert db._streak(self._dias([200, 200])) == 0

    def test_historico_minimo(self, db: Database) -> None:
        assert db._streak(self._dias([100])) == 0


class TestResumoCompleto:
    def test_monta_o_panorama(self, db: Database) -> None:
        from app.utils import now_utc

        agora = now_utc()
        inicio = agora - timedelta(hours=6)
        db.upsert_sales(
            [
                venda("hoje", 800, momento=agora - timedelta(hours=1)),
                venda("ontem", 400, momento=agora - timedelta(days=1, hours=1)),
            ]
        )
        db.record_balances(
            [BalanceSnapshot("Group", 42, "G", 5_000, 1_000, agora - timedelta(minutes=5))]
        )
        db.rebuild_daily_stats(tz_name=SP, reset_time="00:00")

        resumo = db.trend_summary(inicio, agora)
        assert isinstance(resumo, TrendSummary)
        assert resumo.today.current == 800
        assert resumo.days_recorded >= 2
        assert resumo.best_day is not None
