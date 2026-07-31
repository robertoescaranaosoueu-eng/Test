"""Testes da conversão de Robux para dinheiro (DevEx).

A conta é simples, mas errar aqui é caro de perceber: um número plausível na
tela não denuncia uma taxa dividida pelo fator errado. Por isso os valores
esperados abaixo são fechados na mão, e não recalculados com a mesma fórmula
que está sendo testada.
"""

from __future__ import annotations

import pytest

from app.settings import AppSettings
from app.utils import format_money


class TestFormatMoney:
    def test_padrao_brasileiro(self) -> None:
        assert format_money(1234.56, "USD") == "US$ 1.234,56"
        assert format_money(1234.56, "BRL") == "R$ 1.234,56"

    def test_sem_centavos(self) -> None:
        assert format_money(61560.0, "BRL", decimals=0) == "R$ 61.560"

    def test_negativo_e_nulo(self) -> None:
        assert format_money(-12.5, "USD") == "-US$ 12,50"
        assert format_money(None) == "—"

    def test_moeda_desconhecida_vira_prefixo(self) -> None:
        assert format_money(10, "EUR") == "EUR 10,00"


class TestTaxaDevEx:
    def test_taxa_por_robux(self) -> None:
        config = AppSettings()
        # US$ 380 por 100 mil Robux é a taxa vigente desde 05/09/2025.
        assert config.devex_usd_per_100k == 380.0
        assert abs(config.devex_rate - 0.0038) < 1e-12

    def test_cem_mil_robux_valem_a_taxa_cheia(self) -> None:
        config = AppSettings()
        config.money_currency = "USD"
        assert abs(config.robux_to_money(100_000) - 380.0) < 1e-9

    def test_conversao_para_real(self) -> None:
        config = AppSettings()
        config.money_currency = "BRL"
        config.usd_to_brl = 5.0
        # 100 mil Robux -> US$ 380 -> R$ 1.900.
        assert abs(config.robux_to_money(100_000) - 1900.0) < 1e-9
        assert config.money_text(100_000) == "R$ 1.900"

    def test_taxa_configuravel(self) -> None:
        """O Roblox já mudou a taxa antes; ela não pode estar cravada."""
        config = AppSettings()
        config.money_currency = "USD"
        config.devex_usd_per_100k = 350.0  # taxa antiga
        assert abs(config.robux_to_money(100_000) - 350.0) < 1e-9

    @pytest.mark.parametrize(
        "robux, esperado",
        [
            (0, "R$ 0,00"),
            (250, "R$ 5,13"),  # 250 * 0,0038 * 5,40 = 5,13
            (12_430, "R$ 255,06"),
        ],
    )
    def test_valores_pequenos_mostram_centavos(self, robux: int, esperado: str) -> None:
        config = AppSettings()
        config.money_currency = "BRL"
        config.usd_to_brl = 5.40
        assert config.money_text(robux) == esperado

    def test_valores_grandes_omitem_centavos(self) -> None:
        config = AppSettings()
        config.money_currency = "BRL"
        config.usd_to_brl = 5.40
        assert config.money_text(1_000_000) == "R$ 20.520"

    def test_desligado_devolve_vazio(self) -> None:
        """Quem concatena o texto não deveria precisar de um ``if``."""
        config = AppSettings()
        config.show_money = False
        assert config.money_text(100_000) == ""

    def test_taxa_zerada_nao_mostra_nada(self) -> None:
        config = AppSettings()
        config.devex_usd_per_100k = 0.0
        assert config.money_text(100_000) == ""
        assert config.robux_to_money(100_000) == 0.0


class TestValidacao:
    def test_moeda_invalida_cai_para_usd(self) -> None:
        config = AppSettings()
        config.money_currency = "xpto"
        avisos = config.validate()
        assert config.money_currency == "USD"
        assert any("moeda" in aviso.lower() for aviso in avisos)

    def test_minusculas_sao_aceitas(self) -> None:
        config = AppSettings()
        config.money_currency = "brl"
        config.validate()
        assert config.money_currency == "BRL"

    def test_real_sem_cotacao_cai_para_usd(self) -> None:
        """Sem cotação, mostrar 'R$ 380' seria simplesmente mentira."""
        config = AppSettings()
        config.money_currency = "BRL"
        config.usd_to_brl = 0.0
        avisos = config.validate()
        assert config.money_currency == "USD"
        assert any("cotação" in aviso.lower() for aviso in avisos)

    def test_taxa_negativa_vira_zero(self) -> None:
        config = AppSettings()
        config.devex_usd_per_100k = -10
        config.validate()
        assert config.devex_usd_per_100k == 0.0
