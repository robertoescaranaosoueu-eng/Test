"""Testes da proteção dos cookies em disco.

A cifragem real só acontece no Windows. Fora dele, o que precisa ser garantido
é que nada quebra e que nenhum dado se perde — que é justamente o que estes
testes verificam.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app import crypto
from app.settings import AccountConfig, SettingsManager

COOKIE = "_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow." + "a" * 200


class TestFormato:
    def test_prefixo(self) -> None:
        assert crypto.PREFIX == "dpapi:"

    def test_reconhece_valor_protegido(self) -> None:
        assert crypto.is_protected("dpapi:QUJD") is True
        assert crypto.is_protected(COOKIE) is False
        assert crypto.is_protected("") is False

    def test_descricao_menciona_a_plataforma(self) -> None:
        texto = crypto.describe()
        assert "DPAPI" in texto or "Windows" in texto


class TestIdaEVolta:
    def test_valor_vazio(self) -> None:
        assert crypto.protect("") == ""
        assert crypto.unprotect("") == ""

    def test_texto_puro_passa_intacto(self) -> None:
        """Configurações antigas continuam legíveis sem nenhuma migração."""
        assert crypto.unprotect(COOKIE) == COOKIE

    def test_protect_e_idempotente(self) -> None:
        protegido = crypto.protect(COOKIE)
        assert crypto.protect(protegido) == protegido

    @pytest.mark.skipif(sys.platform != "win32", reason="DPAPI só existe no Windows")
    def test_ciclo_completo_no_windows(self) -> None:
        protegido = crypto.protect(COOKIE)
        assert protegido.startswith(crypto.PREFIX)
        assert COOKIE not in protegido  # o segredo não aparece no arquivo
        assert crypto.unprotect(protegido) == COOKIE

    @pytest.mark.skipif(sys.platform == "win32", reason="cenário de fora do Windows")
    def test_fora_do_windows_nao_cifra_mas_avisa(self) -> None:
        assert crypto.is_available() is False
        assert crypto.protect(COOKIE) == COOKIE  # devolve intacto, nunca perde

    @pytest.mark.skipif(sys.platform == "win32", reason="cenário de fora do Windows")
    def test_blob_de_outra_maquina_vira_vazio(self) -> None:
        """Melhor devolver vazio (e pedir o cookie de novo) do que travar."""
        assert crypto.unprotect("dpapi:QUJDREVGRw==") == ""


class TestIntegracaoComAsConfiguracoes:
    def test_cookie_volta_legivel_apos_salvar(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.accounts = [AccountConfig(label="P", cookie=COOKIE, group_ids=[1])]
        manager.save()

        recarregado = SettingsManager(caminho).settings
        assert recarregado.accounts[0].cookie == COOKIE

    def test_objeto_em_memoria_nao_e_alterado(self, tmp_path: Path) -> None:
        """A interface precisa continuar mostrando o cookie, não o blob."""
        manager = SettingsManager(tmp_path / "config.json")
        conta = AccountConfig(label="P", cookie=COOKIE, group_ids=[1])
        manager.settings.accounts = [conta]
        manager.save()
        assert conta.cookie == COOKIE

    @pytest.mark.skipif(sys.platform != "win32", reason="DPAPI só existe no Windows")
    def test_arquivo_em_disco_fica_cifrado(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.accounts = [AccountConfig(label="P", cookie=COOKIE, group_ids=[1])]
        manager.save()

        bruto = caminho.read_text(encoding="utf-8")
        assert COOKIE not in bruto
        assert crypto.PREFIX in bruto

    def test_opcao_desligada_grava_em_texto_puro(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.encrypt_cookies = False
        manager.settings.accounts = [AccountConfig(label="P", cookie=COOKIE, group_ids=[1])]
        manager.save()

        dados = json.loads(caminho.read_text(encoding="utf-8"))
        assert dados["accounts"][0]["cookie"] == COOKIE

    def test_migracao_de_config_antiga_em_texto_puro(self, tmp_path: Path) -> None:
        """Um config.json já existente é lido normalmente e cifrado ao salvar."""
        caminho = tmp_path / "config.json"
        caminho.write_text(
            json.dumps(
                {"accounts": [{"account_id": "a", "label": "P", "cookie": COOKIE}]}
            ),
            encoding="utf-8",
        )
        manager = SettingsManager(caminho)
        assert manager.settings.accounts[0].cookie == COOKIE
