"""Testes das utilidades — em especial a janela rolante de 24 horas."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.utils import (
    compute_window,
    daily_window,
    format_robux,
    hour_buckets,
    next_reset,
    parse_clock,
    parse_roblox_datetime,
    rolling_window,
    to_timezone,
)

SP = ZoneInfo("America/Sao_Paulo")


class TestParseRobloxDatetime:
    def test_z_suffix_vira_utc(self) -> None:
        moment = parse_roblox_datetime("2026-07-24T18:37:12Z")
        assert moment.tzinfo is not None
        assert moment.utcoffset() == timedelta(0)
        assert moment.hour == 18

    def test_fracao_de_sete_digitos_do_dotnet(self) -> None:
        """O Roblox envia 7 casas decimais; fromisoformat só aceita 6."""
        moment = parse_roblox_datetime("2026-07-24T18:37:12.1234567Z")
        assert moment.year == 2026 and moment.minute == 37

    def test_offset_explicito(self) -> None:
        moment = parse_roblox_datetime("2026-07-24T15:37:12-03:00")
        assert moment.astimezone(timezone.utc).hour == 18

    def test_naive_e_tratado_como_utc(self) -> None:
        moment = parse_roblox_datetime("2026-07-24T18:37:12")
        assert moment.utcoffset() == timedelta(0)

    def test_epoch_em_segundos_e_milissegundos(self) -> None:
        segundos = parse_roblox_datetime(1_770_000_000)
        milis = parse_roblox_datetime(1_770_000_000_000)
        assert segundos == milis

    def test_valor_invalido_levanta(self) -> None:
        with pytest.raises(ValueError):
            parse_roblox_datetime("não é data")


class TestRollingWindow:
    def test_tem_exatamente_24_horas(self) -> None:
        start, end = rolling_window(24, "America/Sao_Paulo")
        assert (end - start).total_seconds() == 24 * 3600

    def test_atravessa_a_virada_do_dia(self) -> None:
        """Exemplo do enunciado: 24/07 15:37 -> janela começa em 23/07 15:37."""
        referencia = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        start, end = rolling_window(24, "America/Sao_Paulo", reference=referencia)

        assert (start.day, start.month, start.hour, start.minute) == (23, 7, 15, 37)
        assert (end.day, end.month, end.hour, end.minute) == (24, 7, 15, 37)

    def test_nao_e_meia_noite(self) -> None:
        """Garante que a janela NÃO é 'hoje' (que começaria 00:00)."""
        referencia = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        start, _ = rolling_window(24, "America/Sao_Paulo", reference=referencia)
        assert (start.hour, start.minute) != (0, 0)

    def test_janela_no_fuso_certo(self) -> None:
        start, end = rolling_window(24, "America/Sao_Paulo")
        assert str(start.tzinfo) == "America/Sao_Paulo"
        assert str(end.tzinfo) == "America/Sao_Paulo"

    def test_janela_customizada(self) -> None:
        start, end = rolling_window(6, "UTC")
        assert (end - start).total_seconds() == 6 * 3600

    def test_janela_invalida(self) -> None:
        from app.exceptions import ConfigurationError

        with pytest.raises(ConfigurationError):
            rolling_window(0)


class TestParseClock:
    @pytest.mark.parametrize(
        ("texto", "esperado"),
        [
            ("00:00", (0, 0)),
            ("06:30", (6, 30)),
            ("6", (6, 0)),
            ("6h30", (6, 30)),
            ("23:59", (23, 59)),
            ("", (0, 0)),
            ("banana", (0, 0)),
            ("99:99", (0, 0)),
        ],
    )
    def test_formatos_aceitos(self, texto: str, esperado: tuple[int, int]) -> None:
        assert parse_clock(texto) == esperado


class TestDailyWindow:
    """Contagem que ZERA no horário de reinício — tempo congelado nos testes."""

    def test_comeca_na_meia_noite_de_hoje(self) -> None:
        agora = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        inicio, fim = daily_window("00:00", "America/Sao_Paulo", reference=agora)
        assert (inicio.day, inicio.hour, inicio.minute) == (24, 0, 0)
        assert fim == agora

    def test_zera_na_virada_da_meia_noite(self) -> None:
        """O ponto central do modo diário: 23:59 tem o dia todo, 00:00 tem zero."""
        antes = datetime(2026, 7, 24, 23, 59, tzinfo=SP)
        depois = datetime(2026, 7, 25, 0, 0, tzinfo=SP)

        ini_antes, fim_antes = daily_window("00:00", "America/Sao_Paulo", reference=antes)
        ini_depois, fim_depois = daily_window("00:00", "America/Sao_Paulo", reference=depois)

        assert (fim_antes - ini_antes).total_seconds() == 23 * 3600 + 59 * 60
        assert (fim_depois - ini_depois).total_seconds() == 0  # recomeçou do zero
        assert ini_depois.day == 25 and ini_antes.day == 24

    def test_um_minuto_depois_da_virada(self) -> None:
        agora = datetime(2026, 7, 25, 0, 1, tzinfo=SP)
        inicio, fim = daily_window("00:00", "America/Sao_Paulo", reference=agora)
        assert (fim - inicio).total_seconds() == 60
        assert inicio.day == 25

    def test_reinicio_customizado_ainda_nao_chegou_hoje(self) -> None:
        """Reinício às 06:00 e agora são 03:00 -> a janela é do dia anterior."""
        agora = datetime(2026, 7, 25, 3, 0, tzinfo=SP)
        inicio, _ = daily_window("06:00", "America/Sao_Paulo", reference=agora)
        assert (inicio.day, inicio.hour) == (24, 6)

    def test_reinicio_customizado_ja_passou_hoje(self) -> None:
        agora = datetime(2026, 7, 25, 9, 0, tzinfo=SP)
        inicio, _ = daily_window("06:00", "America/Sao_Paulo", reference=agora)
        assert (inicio.day, inicio.hour) == (25, 6)

    def test_janela_nunca_e_negativa(self) -> None:
        for hora in range(24):
            agora = datetime(2026, 7, 25, hora, 30, tzinfo=SP)
            inicio, fim = daily_window("06:00", "America/Sao_Paulo", reference=agora)
            assert inicio <= fim
            assert (fim - inicio).total_seconds() <= 24 * 3600

    def test_usa_o_fuso_configurado(self) -> None:
        """Meia-noite em SP não é meia-noite em UTC."""
        agora = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        inicio, _ = daily_window("00:00", "America/Sao_Paulo", reference=agora)
        assert inicio.astimezone(timezone.utc).hour == 3  # 00:00 SP = 03:00 UTC


class TestNextReset:
    def test_proximo_reinicio_e_hoje_a_noite(self) -> None:
        agora = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        proximo = next_reset("00:00", "America/Sao_Paulo", reference=agora)
        assert (proximo.day, proximo.hour, proximo.minute) == (25, 0, 0)

    def test_proximo_reinicio_e_daqui_a_pouco(self) -> None:
        agora = datetime(2026, 7, 24, 5, 0, tzinfo=SP)
        proximo = next_reset("06:00", "America/Sao_Paulo", reference=agora)
        assert (proximo.day, proximo.hour) == (24, 6)

    def test_exatamente_no_reinicio_aponta_para_o_proximo(self) -> None:
        """Às 00:00 em ponto o próximo alvo já é o dia seguinte (não trava)."""
        agora = datetime(2026, 7, 24, 0, 0, tzinfo=SP)
        proximo = next_reset("00:00", "America/Sao_Paulo", reference=agora)
        assert proximo.day == 25

    def test_sempre_no_futuro(self) -> None:
        for hora in range(24):
            agora = datetime(2026, 7, 24, hora, 15, tzinfo=SP)
            assert next_reset("00:00", "America/Sao_Paulo", reference=agora) > agora


class TestComputeWindow:
    def test_modo_diario(self) -> None:
        agora = datetime(2026, 7, 25, 0, 30, tzinfo=SP)
        inicio, _ = compute_window("daily", 24.0, "00:00", "America/Sao_Paulo", reference=agora)
        assert (inicio.day, inicio.hour) == (25, 0)

    def test_modo_rolante_atravessa_o_dia(self) -> None:
        agora = datetime(2026, 7, 25, 0, 30, tzinfo=SP)
        inicio, _ = compute_window("rolling", 24.0, "00:00", "America/Sao_Paulo", reference=agora)
        assert (inicio.day, inicio.hour, inicio.minute) == (24, 0, 30)

    def test_modo_desconhecido_cai_no_diario(self) -> None:
        agora = datetime(2026, 7, 25, 10, 0, tzinfo=SP)
        assert compute_window("xpto", 24.0, "00:00", "America/Sao_Paulo", reference=agora) == (
            compute_window("daily", 24.0, "00:00", "America/Sao_Paulo", reference=agora)
        )

    def test_os_dois_modos_diferem_depois_da_virada(self) -> None:
        """00:30 do dia 25: o diário tem 30 min, o rolante tem 24 h."""
        agora = datetime(2026, 7, 25, 0, 30, tzinfo=SP)
        d_ini, d_fim = compute_window("daily", 24.0, "00:00", "America/Sao_Paulo", reference=agora)
        r_ini, r_fim = compute_window(
            "rolling", 24.0, "00:00", "America/Sao_Paulo", reference=agora
        )
        assert (d_fim - d_ini).total_seconds() == 30 * 60
        assert (r_fim - r_ini).total_seconds() == 24 * 3600


class TestTimezoneConversion:
    def test_utc_para_sao_paulo(self) -> None:
        utc_moment = datetime(2026, 7, 24, 18, 37, tzinfo=timezone.utc)
        local = to_timezone(utc_moment, "America/Sao_Paulo")
        assert (local.hour, local.minute) == (15, 37)  # UTC-3

    def test_naive_assume_utc(self) -> None:
        local = to_timezone(datetime(2026, 7, 24, 18, 37), "America/Sao_Paulo")
        assert local.hour == 15


class TestHourBuckets:
    def test_cobre_a_janela_inteira(self) -> None:
        start = datetime(2026, 7, 23, 15, 37, tzinfo=SP)
        end = datetime(2026, 7, 24, 15, 37, tzinfo=SP)
        buckets = hour_buckets(start, end)
        assert len(buckets) == 25  # 15h do dia 23 até 15h do dia 24, inclusive
        assert buckets[0].hour == 15 and buckets[0].day == 23
        assert buckets[-1].hour == 15 and buckets[-1].day == 24
        assert all(b.minute == 0 and b.second == 0 for b in buckets)


class TestFormatRobux:
    @pytest.mark.parametrize(
        ("valor", "esperado"),
        [(0, "0"), (999, "999"), (1000, "1.000"), (12430, "12.430"), (1234567, "1.234.567")],
    )
    def test_separador_de_milhar_brasileiro(self, valor: int, esperado: str) -> None:
        assert format_robux(valor) == esperado

    def test_none_vira_zero(self) -> None:
        assert format_robux(None) == "0"

    def test_com_decimais(self) -> None:
        assert format_robux(1234.5, decimals=2) == "1.234,50"
