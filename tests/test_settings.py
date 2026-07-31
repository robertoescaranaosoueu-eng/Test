"""Testes da configuração: contas múltiplas, migração e cookies."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.settings import (
    AccountConfig,
    AppSettings,
    CookieProvider,
    SettingsManager,
)

COOKIE = "_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow." + "a" * 120


class TestMigracaoDaConfigAntiga:
    def test_cookie_unico_vira_conta_principal(self) -> None:
        """Quem já usava a versão de um cookie só não perde nada ao atualizar."""
        antiga = {
            "roblosecurity_cookie": COOKIE,
            "monitor_group_ids": [123, 456],
            "group_names": {"123": "Alfa", "456": "Beta"},
            "monitor_user_account": True,
            "refresh_interval_minutes": 7,
        }
        settings = AppSettings.from_dict(antiga)

        assert len(settings.accounts) == 1
        conta = settings.accounts[0]
        assert conta.label == "Principal"
        assert conta.cookie == COOKIE
        assert conta.group_ids == [123, 456]
        assert conta.group_names == {"123": "Alfa", "456": "Beta"}
        assert conta.monitor_user_account is True
        assert settings.refresh_interval_minutes == 7

    def test_campos_legados_sao_limpos(self) -> None:
        settings = AppSettings.from_dict({"roblosecurity_cookie": COOKIE})
        assert settings.roblosecurity_cookie == ""
        assert settings.monitor_group_ids == []

    def test_nao_migra_duas_vezes(self) -> None:
        settings = AppSettings.from_dict({"roblosecurity_cookie": COOKIE})
        assert settings.migrate_legacy() is False
        assert len(settings.accounts) == 1

    def test_config_nova_passa_direto(self) -> None:
        nova = {"accounts": [{"account_id": "abc", "label": "X", "cookie": COOKIE}]}
        settings = AppSettings.from_dict(nova)
        assert len(settings.accounts) == 1
        assert settings.accounts[0].account_id == "abc"

    def test_config_vazia_nao_cria_conta(self) -> None:
        assert AppSettings.from_dict({}).accounts == []


class TestGerenciamentoDeContas:
    def test_adicionar_gera_id_unico(self) -> None:
        settings = AppSettings()
        a = settings.add_account("Principal")
        b = settings.add_account("Alt")
        assert a.account_id != b.account_id
        assert len(settings.accounts) == 2

    def test_rotulo_duplicado_ganha_sufixo(self) -> None:
        settings = AppSettings()
        settings.add_account("Conta")
        segunda = settings.add_account("Conta")
        assert segunda.label == "Conta 2"

    def test_remover(self) -> None:
        settings = AppSettings()
        conta = settings.add_account("X")
        assert settings.remove_account(conta.account_id) is True
        assert settings.accounts == []
        assert settings.remove_account("inexistente") is False

    def test_busca_por_id(self) -> None:
        settings = AppSettings()
        conta = settings.add_account("X")
        assert settings.account_by_id(conta.account_id) is conta
        assert settings.account_by_id("nada") is None

    def test_ids_duplicados_sao_corrigidos(self) -> None:
        settings = AppSettings()
        settings.accounts = [
            AccountConfig(account_id="igual", label="A", cookie=COOKIE, group_ids=[1]),
            AccountConfig(account_id="igual", label="B", cookie=COOKIE, group_ids=[2]),
        ]
        settings.validate()
        assert len({a.account_id for a in settings.accounts}) == 2


class TestContasAtivas:
    def _conta(self, **kwargs) -> AccountConfig:
        base = {"cookie": COOKIE, "group_ids": [1]}
        base.update(kwargs)
        return AccountConfig(**base)

    def test_somente_completas_e_habilitadas(self) -> None:
        settings = AppSettings()
        settings.accounts = [
            self._conta(label="ok"),
            self._conta(label="desligada", enabled=False),
            self._conta(label="sem cookie", cookie=""),
            self._conta(label="sem grupo", group_ids=[]),
            self._conta(label="só pessoal", group_ids=[], monitor_user_account=True),
        ]
        rotulos = [c.label for c in settings.enabled_accounts]
        assert rotulos == ["ok", "só pessoal"]

    def test_aviso_quando_nenhuma_ativa(self) -> None:
        settings = AppSettings()
        settings.accounts = [self._conta(label="desligada", enabled=False)]
        avisos = settings.validate()
        assert any("conta ativa" in aviso for aviso in avisos)

    def test_aviso_quando_nenhuma_conta(self) -> None:
        assert any("Nenhuma conta" in aviso for aviso in AppSettings().validate())


class TestModoDeJanela:
    def test_padrao_zera_as_21h(self) -> None:
        """21:00 em Brasília é meia-noite em UTC — o dia do Roblox."""
        settings = AppSettings()
        assert settings.window_mode == "daily"
        assert settings.daily_reset_time == "21:00"
        assert settings.is_daily is True

    def test_reinicio_padrao_bate_com_meia_noite_utc(self) -> None:
        from datetime import timezone as tzmod

        settings = AppSettings()
        agora = datetime(2026, 7, 25, 18, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
        inicio, _ = settings.current_window(reference=agora)
        em_utc = inicio.astimezone(tzmod.utc)
        assert (em_utc.hour, em_utc.minute) == (0, 0)

    def test_config_antiga_sem_modo_vira_diaria(self) -> None:
        """Quem já tinha config salva passa a zerar à meia-noite ao atualizar."""
        settings = AppSettings.from_dict({"refresh_interval_minutes": 10})
        assert settings.window_mode == "daily"

    def test_modo_invalido_cai_no_diario(self) -> None:
        settings = AppSettings()
        settings.window_mode = "quinzenal"
        avisos = settings.validate()
        assert settings.window_mode == "daily"
        assert any("Modo de janela" in aviso for aviso in avisos)

    def test_horario_e_normalizado(self) -> None:
        settings = AppSettings()
        settings.daily_reset_time = "6"
        settings.validate()
        assert settings.daily_reset_time == "06:00"

    def test_horario_invalido_vira_meia_noite(self) -> None:
        settings = AppSettings()
        settings.daily_reset_time = "banana"
        settings.validate()
        assert settings.daily_reset_time == "00:00"

    def test_current_window_segue_o_modo(self) -> None:
        agora = datetime(2026, 7, 25, 21, 30, tzinfo=ZoneInfo("America/Sao_Paulo"))
        settings = AppSettings()

        inicio, fim = settings.current_window(reference=agora)
        assert (fim - inicio).total_seconds() == 30 * 60  # zerou às 21:00

        settings.window_mode = "rolling"
        inicio, fim = settings.current_window(reference=agora)
        assert (fim - inicio).total_seconds() == 24 * 3600

    def test_next_reset_at(self) -> None:
        agora = datetime(2026, 7, 24, 15, 37, tzinfo=ZoneInfo("America/Sao_Paulo"))
        settings = AppSettings()
        proximo = settings.next_reset_at(reference=agora)
        assert proximo is not None and (proximo.day, proximo.hour) == (24, 21)

        settings.window_mode = "rolling"
        assert settings.next_reset_at(reference=agora) is None

    def test_descricao_do_periodo(self) -> None:
        settings = AppSettings()
        assert settings.window_description == "desde 21:00"

        settings.daily_reset_time = "06:00"
        assert settings.window_description == "desde 06:00"

        settings.window_mode = "rolling"
        assert settings.window_description == "últimas 24 h"

    def test_sobrevive_ao_salvar_e_recarregar(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.window_mode = "rolling"
        manager.settings.daily_reset_time = "03:30"
        manager.save()

        recarregado = SettingsManager(caminho).settings
        assert recarregado.window_mode == "rolling"
        assert recarregado.daily_reset_time == "03:30"


class TestCookieProvider:
    def test_sanitiza_formato_do_devtools(self) -> None:
        assert CookieProvider.sanitize(".ROBLOSECURITY=abc123;") == "abc123"
        assert CookieProvider.sanitize('  "abc123"  ') == "abc123"
        assert CookieProvider.sanitize("abc123") == "abc123"

    def test_resolve_da_conta(self, monkeypatch) -> None:
        monkeypatch.delenv("ROBLOSECURITY", raising=False)
        settings = AppSettings()
        conta = AccountConfig(cookie=COOKIE)
        settings.accounts = [conta]
        assert CookieProvider(settings).resolve_for(conta) == COOKIE

    def test_variavel_de_ambiente_especifica_vence(self, monkeypatch) -> None:
        settings = AppSettings()
        conta = AccountConfig(account_id="abc123", cookie="do-arquivo")
        settings.accounts = [conta]
        monkeypatch.setenv("ROBLOSECURITY_ABC123", "do-ambiente")
        assert CookieProvider(settings).resolve_for(conta) == "do-ambiente"

    def test_variavel_generica_so_vale_para_a_primeira(self, monkeypatch) -> None:
        settings = AppSettings()
        primeira = AccountConfig(account_id="um", cookie="cookie-um")
        segunda = AccountConfig(account_id="dois", cookie="cookie-dois")
        settings.accounts = [primeira, segunda]
        monkeypatch.setenv("ROBLOSECURITY", "generico")

        provider = CookieProvider(settings)
        assert provider.resolve_for(primeira) == "generico"
        assert provider.resolve_for(segunda) == "cookie-dois"

    def test_conta_sem_cookie_levanta(self, monkeypatch) -> None:
        from app.exceptions import InvalidCookieError

        monkeypatch.delenv("ROBLOSECURITY", raising=False)
        settings = AppSettings()
        conta = AccountConfig(label="Vazia")
        settings.accounts = [conta]
        with pytest.raises(InvalidCookieError):
            CookieProvider(settings).resolve_for(conta)


class TestPersistencia:
    def test_salva_e_recarrega_contas(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        conta = manager.settings.add_account("Principal")
        conta.cookie = COOKIE
        conta.group_ids = [999]
        manager.save()

        recarregado = SettingsManager(caminho).settings
        assert len(recarregado.accounts) == 1
        assert recarregado.accounts[0].label == "Principal"
        assert recarregado.accounts[0].group_ids == [999]
        assert recarregado.accounts[0].account_id == conta.account_id

    def test_json_e_legivel(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.add_account("Teste")
        manager.save()

        dados = json.loads(caminho.read_text(encoding="utf-8"))
        assert isinstance(dados["accounts"], list)
        assert dados["accounts"][0]["label"] == "Teste"

    def test_arquivo_corrompido_cai_no_padrao(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        caminho.write_text("{isso não é json", encoding="utf-8")
        assert SettingsManager(caminho).settings.refresh_interval_minutes == 5

    def test_migra_arquivo_antigo_no_disco(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        caminho.write_text(
            json.dumps({"roblosecurity_cookie": COOKIE, "monitor_group_ids": [5]}),
            encoding="utf-8",
        )
        settings = SettingsManager(caminho).settings
        assert len(settings.accounts) == 1
        assert settings.accounts[0].group_ids == [5]
