"""Testes das regras de alerta e da trava de envio único."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.database import Database
from app.models import BalanceSnapshot, CollectionResult, Sale, SaleStats
from app.notifications import Alert, AlertEngine, Notifier
from app.settings import AppSettings

AGORA = datetime(2026, 7, 24, 18, 0, tzinfo=timezone.utc)


class NotifierFalso(Notifier):
    """Captura os alertas em vez de enviar para lugar nenhum."""

    def __init__(self, settings: AppSettings) -> None:
        super().__init__(settings)
        self.enviados: list[Alert] = []

    def send(self, alert: Alert) -> bool:  # type: ignore[override]
        self.enviados.append(alert)
        return True


def venda(tid: str, robux: int, *, nome: str = "Item", minutos: int = 5) -> Sale:
    return Sale(
        transaction_id=tid,
        created_utc=AGORA - timedelta(minutes=minutos),
        item_name=nome,
        item_type="UGC",
        robux=robux,
        source_id=42,
        source_name="Grupo Teste",
        account_label="Conta 1",
    )


def saldo(pendente: int, *, disponivel: int = 1000, minutos: int = 0) -> BalanceSnapshot:
    return BalanceSnapshot(
        source_kind="Group",
        source_id=42,
        source_name="Grupo Teste",
        robux=disponivel,
        pending_robux=pendente,
        captured_utc=AGORA - timedelta(minutes=minutos),
        account_label="Conta 1",
    )


def resultado(
    vendas: list[Sale] | None = None,
    saldos: list[BalanceSnapshot] | None = None,
    avisos: tuple[str, ...] = (),
    *,
    horas: float = 24.0,
) -> CollectionResult:
    vendas = vendas or []
    fim = AGORA if horas == 24.0 else INICIO_DIA + timedelta(hours=horas)
    inicio = INICIO_DIA
    return CollectionResult(
        sales=tuple(vendas),
        stats=SaleStats.from_sales(vendas, window_start=inicio, window_end=fim),
        window_start=inicio,
        window_end=fim,
        collected_at_utc=fim,
        warnings=avisos,
        balances=tuple(saldos or []),
    )


#: Início do "dia" usado nos testes de ritmo — 24 h antes de :data:`AGORA`.
INICIO_DIA = AGORA - timedelta(hours=24)


def semear_historico(
    db: Database, *, dias: int = 7, robux_por_hora: int = 500, horas: int = 24
) -> None:
    """Preenche *dias* anteriores com um faturamento constante por hora.

    Constante de propósito: com um perfil plano dá para calcular o esperado de
    cabeça e conferir o número do alerta sem repetir a fórmula do código.
    """
    vendas: list[Sale] = []
    for dia in range(1, dias + 1):
        base = INICIO_DIA - timedelta(days=dia)
        for hora in range(horas):
            vendas.append(
                Sale(
                    transaction_id=f"h{dia}_{hora}",
                    created_utc=base + timedelta(hours=hora, minutes=30),
                    item_name="Item",
                    item_type="UGC",
                    robux=robux_por_hora,
                    source_id=42,
                    source_name="Grupo Teste",
                )
            )
    db.upsert_sales(vendas)


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "alertas.db")
    yield database
    database.close()


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.desktop_notifications = True
    config.discord_webhook_url = ""
    config.alert_sale_threshold = 500
    config.daily_goal_robux = 0
    config.alert_pending_released = True
    config.alert_released_threshold = 100
    return config


def montar(settings: AppSettings, db: Database) -> tuple[AlertEngine, NotifierFalso]:
    notificador = NotifierFalso(settings)
    return AlertEngine(settings, db, notificador), notificador


class TestVendaGrande:
    def test_avisa_acima_do_limite(self, settings: AppSettings, db: Database) -> None:
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 900, nome="Chapéu Raro"), venda("2", 100)]))

        assert len(notificador.enviados) == 1
        assert "900" in notificador.enviados[0].title
        assert "Chapéu Raro" in notificador.enviados[0].message

    def test_limite_zero_desliga(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 99999)]))
        assert notificador.enviados == []

    def test_valor_exato_conta(self, settings: AppSettings, db: Database) -> None:
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 500)]))
        assert len(notificador.enviados) == 1

    def test_nao_repete_entre_coletas(self, settings: AppSettings, db: Database) -> None:
        """O caso que mais importa: recoletar a cada 5 min não pode virar spam."""
        engine, notificador = montar(settings, db)
        mesma = resultado([venda("1", 900)])

        for _ in range(5):
            engine.process(mesma)

        assert len(notificador.enviados) == 1

    def test_venda_nova_avisa(self, settings: AppSettings, db: Database) -> None:
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 900)]))
        engine.process(resultado([venda("1", 900), venda("2", 800)]))
        assert [a.key for a in notificador.enviados] == ["1", "2"]


class TestMeta:
    def test_avisa_ao_bater(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        settings.daily_goal_robux = 1000
        engine, notificador = montar(settings, db)

        engine.process(resultado([venda("1", 600), venda("2", 500)]))
        assert len(notificador.enviados) == 1
        assert "Meta batida" in notificador.enviados[0].title

    def test_nao_avisa_abaixo(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        settings.daily_goal_robux = 5000
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 600)]))
        assert notificador.enviados == []

    def test_avisa_uma_vez_por_periodo(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        settings.daily_goal_robux = 500
        engine, notificador = montar(settings, db)

        engine.process(resultado([venda("1", 600)]))
        engine.process(resultado([venda("1", 600), venda("2", 900)]))
        assert len(notificador.enviados) == 1


class TestRobuxLiberados:
    def test_avisa_quando_pendente_cai(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        db.record_balances([saldo(10_000, minutos=10)])
        engine, notificador = montar(settings, db)

        atual = saldo(4_000, disponivel=7_000)
        db.record_balances([atual])
        engine.process(resultado(saldos=[atual]))

        assert len(notificador.enviados) == 1
        assert "6.000" in notificador.enviados[0].title

    def test_ignora_queda_pequena(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        settings.alert_released_threshold = 1000
        db.record_balances([saldo(10_000, minutos=10)])
        engine, notificador = montar(settings, db)

        atual = saldo(9_900)
        db.record_balances([atual])
        engine.process(resultado(saldos=[atual]))
        assert notificador.enviados == []

    def test_primeira_leitura_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        """Sem leitura anterior não há como saber se algo foi liberado."""
        settings.alert_sale_threshold = 0
        engine, notificador = montar(settings, db)
        engine.process(resultado(saldos=[saldo(5_000)]))
        assert notificador.enviados == []

    def test_pendente_subindo_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        db.record_balances([saldo(1_000, minutos=10)])
        engine, notificador = montar(settings, db)

        atual = saldo(5_000)
        db.record_balances([atual])
        engine.process(resultado(saldos=[atual]))
        assert notificador.enviados == []

    def test_desligado_por_configuracao(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        settings.alert_pending_released = False
        db.record_balances([saldo(10_000, minutos=10)])
        engine, notificador = montar(settings, db)

        atual = saldo(0)
        db.record_balances([atual])
        engine.process(resultado(saldos=[atual]))
        assert notificador.enviados == []


class TestSessao:
    def test_avisa_sessao_expirada(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        engine, notificador = montar(settings, db)
        engine.process(resultado(avisos=("Conta 'Alt': Sessão expirada. Faça login…",)))

        assert len(notificador.enviados) == 1
        assert notificador.enviados[0].level == "warning"

    def test_ignora_aviso_comum(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        engine, notificador = montar(settings, db)
        engine.process(resultado(avisos=("Sem permissão financeira em Grupo: X.",)))
        assert notificador.enviados == []

    def test_nao_repete_no_mesmo_dia(self, settings: AppSettings, db: Database) -> None:
        settings.alert_sale_threshold = 0
        engine, notificador = montar(settings, db)
        aviso = ("Conta 'Alt': Sessão expirada.",)
        for _ in range(4):
            engine.process(resultado(avisos=aviso))
        assert len(notificador.enviados) == 1


class TestQuedaAnomala:
    """A única regra que avisa sobre algo que **não** aconteceu."""

    @staticmethod
    def quedas(notificador: NotifierFalso) -> list[Alert]:
        """Só os avisos de ritmo — a mesma coleta pode gerar outros tipos."""
        return [a for a in notificador.enviados if a.kind == "drop"]

    def test_avisa_quando_o_dia_esta_muito_abaixo(
        self, settings: AppSettings, db: Database
    ) -> None:
        # 7 dias a 500 Robux/hora => 12.000 esperados em 24 h.
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)

        engine.process(resultado([venda("1", 1_000)]))

        enviados = self.quedas(notificador)
        assert len(enviados) == 1
        alerta = enviados[0]
        assert alerta.level == "warning"
        assert "92%" in alerta.title  # (12000 - 1000) / 12000
        assert "12.000" in alerta.message and "1.000" in alerta.message

    def test_dia_normal_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)

        engine.process(resultado([venda("1", 11_000)]))  # 8% abaixo: normal
        assert self.quedas(notificador) == []

    def test_dia_acima_da_media_nao_avisa(
        self, settings: AppSettings, db: Database
    ) -> None:
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 30_000)]))
        assert self.quedas(notificador) == []

    def test_desligado(self, settings: AppSettings, db: Database) -> None:
        settings.alert_drop_enabled = False
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 10)]))
        assert self.quedas(notificador) == []

    def test_cedo_demais_no_dia_nao_avisa(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Com 2 h de dia, um atraso normal viraria uma queda de 90%."""
        settings.alert_drop_min_hours = 4
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)
        engine.process(resultado([], horas=2))
        assert self.quedas(notificador) == []

    def test_base_fraca_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        """Dois dias parados seguidos não devem gerar alarme."""
        settings.alert_drop_min_expected = 200
        semear_historico(db, robux_por_hora=5)  # 120 esperados em 24 h
        engine, notificador = montar(settings, db)
        engine.process(resultado([]))
        assert self.quedas(notificador) == []

    def test_sem_historico_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        engine, notificador = montar(settings, db)
        engine.process(resultado([]))
        assert notificador.enviados == []

    def test_esperado_interpola_a_hora_em_curso(
        self, settings: AppSettings, db: Database
    ) -> None:
        semear_historico(db, robux_por_hora=500)
        engine, _ = montar(settings, db)

        assert abs(engine._expected_by_now(INICIO_DIA, 6.0) - 3_000.0) < 1e-6
        # 6 h 30 conta a 7ª hora pela metade: 3.000 + 250.
        assert abs(engine._expected_by_now(INICIO_DIA, 6.5) - 3_250.0) < 1e-6

    def test_um_aviso_por_hora_do_dia(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Coleta de 5 em 5 min não pode virar 12 avisos por hora."""
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)

        for _ in range(5):
            engine.process(resultado([venda("1", 100)]))
        assert len(self.quedas(notificador)) == 1

        # Uma hora depois, o quadro continua ruim: aí sim reavisa.
        engine.process(resultado([venda("1", 100)], horas=25))
        assert len(self.quedas(notificador)) == 2

    def test_mensagem_traz_o_valor_em_dinheiro(
        self, settings: AppSettings, db: Database
    ) -> None:
        settings.money_currency = "BRL"
        settings.usd_to_brl = 5.0
        semear_historico(db, robux_por_hora=500)
        engine, notificador = montar(settings, db)

        engine.process(resultado([]))
        # 12.000 Robux faltando -> US$ 45,60 -> R$ 228,00.
        assert "R$ 228,00" in self.quedas(notificador)[0].message

    def test_perfil_e_memorizado(self, settings: AppSettings, db: Database) -> None:
        """Sete agregações a cada 5 min para responder sempre a mesma coisa."""
        semear_historico(db, robux_por_hora=500)
        engine, _ = montar(settings, db)

        chamadas = {"n": 0}
        original = db.average_hourly_profile

        def contar(*args: object, **kwargs: object):
            chamadas["n"] += 1
            return original(*args, **kwargs)

        db.average_hourly_profile = contar  # type: ignore[method-assign]
        for _ in range(4):
            engine.evaluate(resultado([venda("1", 100)]))
        assert chamadas["n"] == 1


class TestItemParado:
    """Enxerga um item; o alerta de queda enxerga o total do dia."""

    @staticmethod
    def parados(notificador: NotifierFalso) -> list[Alert]:
        return [a for a in notificador.enviados if a.kind == "stalled"]

    def _povoar(self, db: Database) -> None:
        vendas = [
            Sale(
                transaction_id=f"p{dia}_{k}",
                created_utc=AGORA - timedelta(days=dia, hours=k),
                item_name="Chapéu Parado",
                item_type="UGC",
                robux=250,
                item_id=100,
                source_id=42,
            )
            for dia in range(30, 6, -1)
            for k in range(2)
        ]
        db.upsert_sales(vendas)

    def test_avisa_uma_vez_por_dia(self, settings: AppSettings, db: Database) -> None:
        self._povoar(db)
        engine, notificador = montar(settings, db)

        for _ in range(4):
            engine.process(resultado())
        enviados = self.parados(notificador)
        assert len(enviados) == 1
        assert "Chapéu Parado" in enviados[0].title
        assert "parou de vender" in enviados[0].title
        assert enviados[0].level == "warning"

    def test_mensagem_diz_o_que_se_perdeu(
        self, settings: AppSettings, db: Database
    ) -> None:
        settings.money_currency = "BRL"
        settings.usd_to_brl = 5.0
        self._povoar(db)
        engine, notificador = montar(settings, db)
        engine.process(resultado())

        mensagem = self.parados(notificador)[0].message
        assert "Sem vendas há" in mensagem
        assert "por dia" in mensagem
        assert "R$" in mensagem

    def test_desligado(self, settings: AppSettings, db: Database) -> None:
        settings.alert_stalled_items = False
        self._povoar(db)
        engine, notificador = montar(settings, db)
        engine.process(resultado())
        assert self.parados(notificador) == []

    def test_banco_vazio_nao_avisa(self, settings: AppSettings, db: Database) -> None:
        engine, notificador = montar(settings, db)
        engine.process(resultado())
        assert self.parados(notificador) == []

    def test_tolerancia_maior_nao_acusa(
        self, settings: AppSettings, db: Database
    ) -> None:
        settings.alert_stalled_days = 30
        self._povoar(db)
        engine, notificador = montar(settings, db)
        engine.process(resultado())
        assert self.parados(notificador) == []


class TestCanaisDesligados:
    def test_sem_canal_nao_processa(self, settings: AppSettings, db: Database) -> None:
        settings.desktop_notifications = False
        settings.discord_webhook_url = ""
        engine, notificador = montar(settings, db)
        engine.process(resultado([venda("1", 9999)]))
        assert notificador.enviados == []


class TestTravaDeEnvio:
    def test_claim_so_funciona_uma_vez(self, db: Database) -> None:
        assert db.claim_notification("sale", "abc", "t", "m") is True
        assert db.claim_notification("sale", "abc", "t", "m") is False

    def test_chaves_diferentes_sao_independentes(self, db: Database) -> None:
        assert db.claim_notification("sale", "abc") is True
        assert db.claim_notification("goal", "abc") is True
        assert db.claim_notification("sale", "xyz") is True

    def test_historico_de_alertas(self, db: Database) -> None:
        db.claim_notification("sale", "1", "Venda", "mensagem")
        registros = db.recent_notifications()
        assert len(registros) == 1
        assert registros[0]["title"] == "Venda"
