"""Testes do resumo automático.

O ponto sensível aqui é o **recorte do período**. Um resumo do dia em curso
compararia meio dia com um dia inteiro e daria a impressão de queda todo dia;
um resumo semanal que agrupasse por data de calendário não bateria com o total
que ele mesmo imprime, porque a aplicação corta o dia às 21:00. Os testes
abaixo fixam esses dois critérios.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from app.database import Database
from app.models import Sale
from app.notifications import Alert, Notifier
from app.report import ReportEngine, build_report_text, due_period
from app.settings import AppSettings
from app.utils import day_label, now_utc

AGORA = now_utc()


class NotifierFalso(Notifier):
    def __init__(self, settings: AppSettings) -> None:
        super().__init__(settings)
        self.enviados: list[Alert] = []

    def send(self, alert: Alert) -> bool:  # type: ignore[override]
        self.enviados.append(alert)
        return True


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "report.db")
    yield database
    database.close()


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.report_frequency = "daily"
    config.desktop_notifications = True
    config.money_currency = "BRL"
    config.usd_to_brl = 5.0
    return config


def povoar(db: Database, settings: AppSettings, *, dias: int = 16) -> None:
    """Uma venda por hora em cada período fechado, crescendo dia a dia."""
    vendas: list[Sale] = []
    for atras in range(dias, 0, -1):
        inicio, fim = settings.previous_window(
            reference=AGORA - timedelta(days=atras - 1)
        )
        # Dias mais recentes rendem mais: assim a variação do resumo é
        # previsivelmente positiva e o teste pode afirmar o nível "good".
        valor = 100 + (dias - atras)
        hora = inicio
        indice = 0
        while hora < fim:
            vendas.append(
                Sale(
                    transaction_id=f"d{atras}_{indice}",
                    created_utc=hora + timedelta(minutes=10),
                    item_name=f"Item {indice % 3}",
                    item_type="UGC",
                    robux=valor,
                    item_id=indice % 3,
                    source_id=42,
                )
            )
            hora += timedelta(hours=1)
            indice += 1
    db.upsert_sales(vendas)


def montar(settings: AppSettings, db: Database) -> tuple[ReportEngine, NotifierFalso]:
    notificador = NotifierFalso(settings)
    return ReportEngine(settings, db, notificador), notificador


class TestPeriodo:
    def test_desligado_nao_gera_nada(self, settings: AppSettings) -> None:
        settings.report_frequency = "off"
        assert due_period(settings) is None

    def test_diario_cobre_o_periodo_fechado(self, settings: AppSettings) -> None:
        """Nunca o dia em curso — a comparação sairia distorcida."""
        periodo = due_period(settings)
        inicio_atual, _ = settings.current_window()

        assert periodo is not None
        assert periodo.kind == "daily"
        assert periodo.end == inicio_atual  # termina onde hoje começa
        assert periodo.start == settings.previous_window()[0]
        assert periodo.label == day_label(periodo.start, settings.timezone)

    def test_diario_compara_com_o_dia_anterior(self, settings: AppSettings) -> None:
        periodo = due_period(settings)
        assert periodo is not None
        assert periodo.previous_end == periodo.start
        assert periodo.end - periodo.start == periodo.previous_end - periodo.previous_start

    def test_semanal_so_no_dia_escolhido(self, settings: AppSettings) -> None:
        settings.report_frequency = "weekly"
        rotulo = day_label(settings.previous_window()[0], settings.timezone)

        settings.report_weekday = rotulo.weekday()
        assert due_period(settings) is not None

        settings.report_weekday = (rotulo.weekday() + 3) % 7
        assert due_period(settings) is None

    def test_semanal_cobre_sete_periodos(self, settings: AppSettings) -> None:
        settings.report_frequency = "weekly"
        settings.report_weekday = day_label(
            settings.previous_window()[0], settings.timezone
        ).weekday()
        periodo = due_period(settings)

        assert periodo is not None
        diario = due_period(_como_diario(settings))
        assert diario is not None
        assert periodo.end == diario.end
        assert periodo.end - periodo.start == (diario.end - diario.start) * 7

    def test_chave_muda_a_cada_periodo(self, settings: AppSettings) -> None:
        hoje = due_period(settings, AGORA)
        ontem = due_period(settings, AGORA - timedelta(days=1))
        assert hoje is not None and ontem is not None
        assert hoje.key != ontem.key
        assert hoje.key.startswith("daily:")


def _como_diario(settings: AppSettings) -> AppSettings:
    import copy

    copia = copy.deepcopy(settings)
    copia.report_frequency = "daily"
    return copia


class TestTexto:
    def test_traz_total_variacao_e_itens(self, settings: AppSettings, db: Database) -> None:
        povoar(db, settings)
        periodo = due_period(settings)
        assert periodo is not None

        titulo, mensagem, nivel = build_report_text(settings, db, periodo)
        total, vendas = db.period_total(periodo.start, periodo.end)

        assert periodo.label.strftime("%d/%m") in titulo
        assert f"{total:,}".replace(",", ".") in mensagem
        assert f"{vendas} venda" in mensagem
        assert "vs. o dia anterior" in mensagem
        assert "Itens que mais renderam" in mensagem
        assert "Melhor hora" in mensagem
        assert nivel == "good"  # o povoamento faz cada dia render mais

    def test_um_grupo_nao_ganha_quebra_por_grupo(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Com um grupo só, a seção repetiria o total que já está no topo."""
        povoar(db, settings)
        _, mensagem, _ = build_report_text(settings, db, due_period(settings))
        assert "Por grupo" not in mensagem

    def test_dois_grupos_aparecem_com_participacao(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Quem acompanha dois grupos quer saber qual deles puxou o dia."""
        povoar(db, settings)
        periodo = due_period(settings)

        # Uma venda de um segundo grupo dentro do período do resumo.
        db.upsert_sales(
            [
                Sale(
                    transaction_id="outro",
                    created_utc=periodo.start + timedelta(minutes=5),
                    item_name="Camisa",
                    item_type="Camisa",
                    robux=500,
                    item_id=7777,
                    source_id=77,
                    source_name="Segundo Grupo",
                )
            ]
        )
        _, mensagem, _ = build_report_text(settings, db, periodo)
        assert "Por grupo" in mensagem
        assert "Segundo Grupo" in mensagem

        # As participações listadas têm de somar 100% — se uma fonte ficasse de
        # fora, o resumo diria que o dia foi menor do que foi.
        partes = [
            linha for linha in mensagem.splitlines() if linha.strip().endswith("%)")
            or "%)" in linha
        ]
        percentuais = [
            int(linha.split("(")[-1].split("%")[0])
            for linha in partes
            if "(" in linha and "%)" in linha
        ]
        assert sum(percentuais) == 100

    def test_traz_o_valor_em_dinheiro(self, settings: AppSettings, db: Database) -> None:
        povoar(db, settings)
        periodo = due_period(settings)
        _, mensagem, _ = build_report_text(settings, db, periodo)
        assert "R$" in mensagem

    def test_periodo_vazio_nao_quebra(self, settings: AppSettings, db: Database) -> None:
        periodo = due_period(settings)
        titulo, mensagem, nivel = build_report_text(settings, db, periodo)
        assert titulo and "0 venda" in mensagem
        assert "Itens que mais renderam" not in mensagem

    def test_queda_marca_nivel_de_atencao(self, settings: AppSettings, db: Database) -> None:
        """A cor do embed no Discord vem daqui."""
        inicio, fim = settings.previous_window()
        anterior_inicio = inicio - (fim - inicio)
        db.upsert_sales(
            [
                Sale("a", anterior_inicio + timedelta(hours=1), "X", "UGC", 5000,
                     item_id=1, source_id=42),
                Sale("b", inicio + timedelta(hours=1), "X", "UGC", 100,
                     item_id=1, source_id=42),
            ]
        )
        _, _, nivel = build_report_text(settings, db, due_period(settings))
        assert nivel == "warning"

    def test_limite_de_itens_e_configuravel(
        self, settings: AppSettings, db: Database
    ) -> None:
        settings.report_top_items = 2
        povoar(db, settings)
        _, mensagem, _ = build_report_text(settings, db, due_period(settings))
        assert "1. " in mensagem and "2. " in mensagem and "3. " not in mensagem

    def test_semanal_escolhe_o_melhor_dia_pelo_mesmo_corte(
        self, settings: AppSettings, db: Database
    ) -> None:
        """O melhor dia tem de usar o limite de 21:00, como o total da semana."""
        povoar(db, settings)
        settings.report_frequency = "weekly"
        settings.report_weekday = day_label(
            settings.previous_window()[0], settings.timezone
        ).weekday()
        periodo = due_period(settings)
        _, mensagem, _ = build_report_text(settings, db, periodo)

        # O povoamento faz o dia mais recente render mais que os anteriores.
        assert "Melhor dia" in mensagem
        assert periodo.label.strftime("%d/%m") in mensagem


class TestEnvio:
    def test_envia_uma_vez_por_periodo(self, settings: AppSettings, db: Database) -> None:
        """Recoletar de 5 em 5 minutos não pode gerar cinco resumos."""
        povoar(db, settings)
        engine, notificador = montar(settings, db)

        for _ in range(5):
            engine.process()
        assert len(notificador.enviados) == 1
        assert notificador.enviados[0].kind == "report"

    def test_periodo_novo_envia_de_novo(self, settings: AppSettings, db: Database) -> None:
        povoar(db, settings)
        engine, notificador = montar(settings, db)

        engine.process(AGORA)
        engine.process(AGORA + timedelta(days=1))
        assert len(notificador.enviados) == 2

    def test_desligado_nao_envia(self, settings: AppSettings, db: Database) -> None:
        settings.report_frequency = "off"
        engine, notificador = montar(settings, db)
        assert engine.process() is None
        assert notificador.enviados == []

    def test_envio_forcado_ignora_a_trava(self, settings: AppSettings, db: Database) -> None:
        """É o botão "Enviar agora": quem clicou sabe o que está fazendo."""
        povoar(db, settings)
        engine, notificador = montar(settings, db)
        periodo = due_period(settings)

        engine.send(periodo, forcar=False)
        engine.send(periodo, forcar=True)
        engine.send(periodo, forcar=True)
        assert len(notificador.enviados) == 3

    def test_previa_nao_envia(self, settings: AppSettings, db: Database) -> None:
        povoar(db, settings)
        engine, notificador = montar(settings, db)
        titulo, mensagem = engine.preview()
        assert titulo and mensagem
        assert notificador.enviados == []

    def test_previa_funciona_com_resumo_desligado(
        self, settings: AppSettings, db: Database
    ) -> None:
        settings.report_frequency = "off"
        engine, _ = montar(settings, db)
        titulo, _ = engine.preview()
        assert "Resumo" in titulo


class TestValidacao:
    def test_frequencia_invalida_desliga(self) -> None:
        config = AppSettings()
        config.report_frequency = "mensal"
        avisos = config.validate()
        assert config.report_frequency == "off"
        assert any("relatório" in aviso.lower() for aviso in avisos)

    def test_dia_da_semana_e_limitado(self) -> None:
        config = AppSettings()
        config.report_weekday = 99
        config.validate()
        assert config.report_weekday == 6

    def test_horario_e_normalizado(self) -> None:
        config = AppSettings()
        config.report_time = "9"
        config.validate()
        assert config.report_time == "09:00"
