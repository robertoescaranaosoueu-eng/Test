"""Testes do modo diagnóstico.

O diagnóstico existe para pegar mudanças na API real, então o que precisa ser
testado aqui não é o caminho feliz — é o que ele faz quando a resposta **não**
é a esperada: campo renomeado, endpoint sem permissão, payload que o parser
não consegue ler. Cada teste abaixo simula uma dessas falhas e verifica que o
relatório aponta o nome exato do problema em vez de só dizer "deu erro".
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app.database import Database
from app.diagnostics import ApiDiagnostics, DiagnosticReport
from app.exceptions import PermissionDeniedError, SessionExpiredError
from app.models import Sale, TransactionTarget
from app.settings import AccountConfig, AppSettings
from app.utils import now_utc

AGORA = now_utc()

GRUPO = TransactionTarget(
    kind="Group",
    target_id=42,
    name="Grupo Teste",
    account_id="conta1",
    account_label="Conta 1",
)


def transacao(indice: int = 1, robux: int = 250) -> dict[str, Any]:
    return {
        "id": 9000 + indice,
        "created": (AGORA - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        "isPending": False,
        "agent": {"id": 7, "type": "User", "name": "Comprador"},
        "details": {"id": 555, "name": f"Item {indice}", "type": "Asset"},
        "currency": {"amount": robux, "type": "Robux"},
    }


class SessaoFalsa:
    """Devolve respostas fixas por endpoint; qualquer uma pode ser sabotada."""

    def __init__(self, **sobrescritas: Any) -> None:
        self.respostas: dict[str, Any] = {
            "transactions": {"data": [transacao()], "nextPageCursor": None},
            "currency": {"robux": 11_993},
            "summary": {"pendingRobux": 64_096, "itemSaleRobux": 12_000},
            "details": {"AssetTypeId": 41, "Name": "Chapéu"},
        }
        self.respostas.update(sobrescritas)
        self.chamadas: list[str] = []

    def economy_get(self, path: str, params: Any = None, **_: Any) -> dict[str, Any]:
        self.chamadas.append(path)
        if "/transactions" in path and "transaction-totals" not in path:
            chave = "transactions"
        elif "/currency" in path:
            chave = "currency"
        elif "/revenue/summary/" in path or "transaction-totals" in path:
            chave = "summary"
        elif "/details" in path:
            chave = "details"
        else:  # pragma: no cover - nenhum outro endpoint é usado
            raise AssertionError(f"endpoint inesperado: {path}")

        resposta = self.respostas[chave]
        if isinstance(resposta, Exception):
            raise resposta
        return resposta


class ClienteFalso:
    def __init__(self, sessao: SessaoFalsa) -> None:
        self._session = sessao

    def list_groups(self, user_id: int) -> list[TransactionTarget]:
        return [GRUPO]


class CollectorFalso:
    def __init__(self, sessao: SessaoFalsa, *, alvos: list[TransactionTarget] | None = None,
                 identidade: Any = (777, "DevTeste")) -> None:
        self._cliente = ClienteFalso(sessao)
        self._alvos = [GRUPO] if alvos is None else alvos
        self._identidade = identidade
        self.fechado = False

    def client_for(self, account: AccountConfig) -> ClienteFalso:
        return self._cliente

    def identity(self, account: AccountConfig) -> tuple[int, str]:
        if isinstance(self._identidade, Exception):
            raise self._identidade
        return self._identidade

    def resolve_targets(self) -> list[TransactionTarget]:
        return self._alvos

    def close(self) -> None:
        self.fechado = True


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.accounts = [
        AccountConfig(
            account_id="conta1",
            label="Conta 1",
            cookie="_|WARNING:-DO-NOT-SHARE-THIS.|abcdef123456",
            group_ids=[42],
        )
    ]
    return config


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "diag.db")
    yield database
    database.close()


def rodar(
    settings: AppSettings,
    sessao: SessaoFalsa,
    monkeypatch: Any,
    *,
    database: Database | None = None,
    alvos: list[TransactionTarget] | None = None,
    identidade: Any = (777, "DevTeste"),
) -> tuple[DiagnosticReport, CollectorFalso]:
    import app.scraper as scraper

    collector = CollectorFalso(sessao, alvos=alvos, identidade=identidade)
    monkeypatch.setattr(scraper, "SalesCollector", lambda _settings: collector)
    relatorio = ApiDiagnostics(settings, database).run()
    return relatorio, collector


def achar(relatorio: DiagnosticReport, trecho: str):
    for check in relatorio.checks:
        if trecho.lower() in check.nome.lower():
            return check
    raise AssertionError(
        f"verificação {trecho!r} não encontrada em {[c.nome for c in relatorio.checks]}"
    )


class TestCaminhoFeliz:
    def test_tudo_ok(self, settings: AppSettings, monkeypatch: Any) -> None:
        relatorio, collector = rodar(settings, SessaoFalsa(), monkeypatch)

        assert relatorio.tudo_ok, relatorio.to_text()
        assert relatorio.falhas == []
        assert "nenhuma falha" in relatorio.resumo
        assert collector.fechado, "a sessão HTTP precisa ser fechada"

    def test_valida_o_parser_com_payload_real(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        """A amostra é a prova de que `Sale.from_api` leu a resposta de fato."""
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch)
        check = achar(relatorio, "Transações")
        assert "250 Robux" in check.amostra
        assert "Item 1" in check.amostra

    def test_cobre_todos_os_endpoints(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        sessao = SessaoFalsa()
        rodar(settings, sessao, monkeypatch)
        caminhos = " ".join(sessao.chamadas)
        for esperado in ("/transactions", "/currency", "/revenue/summary/", "/details"):
            assert esperado in caminhos

    def test_cookie_nunca_aparece_no_relatorio(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        """Um relatório serve para ser colado num chat de suporte."""
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch)
        texto = relatorio.to_text()
        assert "abcdef123456" not in texto
        assert "WARNING:-DO-NOT-SHARE" not in texto


class TestCamposAusentes:
    def test_transacoes_sem_data(self, settings: AppSettings, monkeypatch: Any) -> None:
        sessao = SessaoFalsa(transactions={"items": []})  # 'data' virou 'items'
        relatorio, _ = rodar(settings, sessao, monkeypatch)

        check = achar(relatorio, "Transações")
        assert not check.ok
        assert "data" in check.faltando
        assert not relatorio.tudo_ok

    def test_item_sem_campo_obrigatorio(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        item = transacao()
        item.pop("currency")  # o campo de onde sai o valor da venda
        relatorio, _ = rodar(
            settings, SessaoFalsa(transactions={"data": [item]}), monkeypatch
        )

        check = achar(relatorio, "Transações")
        assert not check.ok
        assert "currency" in check.faltando

    def test_saldo_sem_robux(self, settings: AppSettings, monkeypatch: Any) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(currency={"total": 1}), monkeypatch)
        check = achar(relatorio, "Saldo")
        assert not check.ok
        assert "robux" in check.faltando
        assert "total" in check.recebidos  # mostra o que chegou no lugar

    def test_pendentes_sem_o_campo(self, settings: AppSettings, monkeypatch: Any) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(summary={"outro": 1}), monkeypatch)
        check = achar(relatorio, "Pendentes")
        assert not check.ok
        assert "pendingRobux" in check.faltando

    def test_asset_sem_tipo(self, settings: AppSettings, monkeypatch: Any) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(details={"Name": "x"}), monkeypatch)
        check = achar(relatorio, "Tipo do item")
        assert not check.ok
        assert "AssetTypeId" in check.faltando


class TestFalhasDeRede:
    def test_cookie_invalido_para_a_verificacao(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        """Sem sessão, insistir nos outros endpoints só geraria ruído."""
        relatorio, _ = rodar(
            settings,
            SessaoFalsa(),
            monkeypatch,
            identidade=SessionExpiredError("Sessão expirada."),
        )

        check = achar(relatorio, "Cookie")
        assert not check.ok
        assert len(relatorio.checks) == 1

    def test_sem_permissao_no_saldo(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        """Uma falha isolada não pode interromper as demais verificações."""
        relatorio, _ = rodar(
            settings,
            SessaoFalsa(currency=PermissionDeniedError("sem acesso")),
            monkeypatch,
        )

        assert not achar(relatorio, "Saldo").ok
        assert achar(relatorio, "Transações").ok  # as outras seguiram

    def test_parser_que_quebra_e_reportado(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        item = transacao()
        item["created"] = "não é uma data"
        relatorio, _ = rodar(
            settings, SessaoFalsa(transactions={"data": [item]}), monkeypatch
        )

        check = achar(relatorio, "Transações")
        assert not check.ok
        assert "<parser falhou>" in check.faltando
        assert "não conseguiu ler" in check.amostra


class TestConfiguracao:
    def test_sem_conta_ativa(self, monkeypatch: Any) -> None:
        relatorio = ApiDiagnostics(AppSettings()).run()
        assert not relatorio.tudo_ok
        assert "sem conta ativa" in relatorio.resumo.lower()

    def test_conta_sem_alvo(self, settings: AppSettings, monkeypatch: Any) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch, alvos=[])
        check = achar(relatorio, "Alvos")
        assert not check.ok
        assert "grupo" in check.detalhe.lower()


class TestFechamentoDoDia:
    """A verificação que valida o horário de reinício contra o próprio Roblox."""

    def _preencher(self, settings: AppSettings, db: Database, robux: int) -> None:
        inicio, fim = settings.current_window()
        db.upsert_sales(
            [
                Sale(
                    transaction_id="v1",
                    created_utc=inicio + (fim - inicio) / 2,
                    item_name="Item",
                    item_type="UGC",
                    robux=robux,
                    source_id=42,
                )
            ]
        )

    def test_totais_batendo(
        self, settings: AppSettings, db: Database, monkeypatch: Any
    ) -> None:
        self._preencher(settings, db, 12_000)
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch, database=db)

        check = achar(relatorio, "Fechamento")
        assert check.ok
        assert "12.000" in check.detalhe

    def test_divergencia_aponta_o_horario(
        self, settings: AppSettings, db: Database, monkeypatch: Any
    ) -> None:
        self._preencher(settings, db, 3_000)  # Roblox diz 12.000
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch, database=db)

        check = achar(relatorio, "Fechamento")
        assert not check.ok
        assert settings.daily_reset_time in check.detalhe
        assert "9.000" in check.detalhe  # a diferença

    def test_diferenca_pequena_e_tolerada(
        self, settings: AppSettings, db: Database, monkeypatch: Any
    ) -> None:
        """O resumo do Roblox é atualizado em lote e atrasa alguns minutos."""
        self._preencher(settings, db, 11_800)  # 1,7% abaixo
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch, database=db)
        assert achar(relatorio, "Fechamento").ok

    def test_sem_banco_nao_compara(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch)
        assert all("Fechamento" not in c.nome for c in relatorio.checks)


class TestRelatorio:
    def test_texto_lista_campos_ausentes(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(currency={"total": 1}), monkeypatch)
        texto = relatorio.to_text()
        assert "CAMPOS AUSENTES: robux" in texto
        assert "FALHA" in texto and "verificações falharam" in texto

    def test_conta_quantas_falharam(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(
            settings,
            SessaoFalsa(currency={"total": 1}, summary={"outro": 2}),
            monkeypatch,
        )
        assert len(relatorio.falhas) == 2
        assert relatorio.resumo.startswith("2 de ")


class TestResumo:
    """O resumo precisa dizer o que fazer, não só quantas falhas houve."""

    def test_campo_sumido_aponta_a_api(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(currency={"total": 1}), monkeypatch)
        assert "robux" in relatorio.resumo
        assert "API do Roblox mudou" in relatorio.resumo

    def test_erro_de_rede_aponta_o_cookie(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(
            settings,
            SessaoFalsa(currency=PermissionDeniedError("sem acesso")),
            monkeypatch,
        )
        assert "cookie vencido" in relatorio.resumo

    def test_divergencia_aponta_o_horario(
        self, settings: AppSettings, db: Database, monkeypatch: Any
    ) -> None:
        db.upsert_sales(
            [
                Sale(
                    transaction_id="v1",
                    created_utc=settings.current_window()[0] + timedelta(minutes=1),
                    item_name="Item",
                    item_type="UGC",
                    robux=10,
                    source_id=42,
                )
            ]
        )
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch, database=db)
        assert "horário de reinício" in relatorio.resumo

    def test_sucesso_nao_sugere_nada(
        self, settings: AppSettings, monkeypatch: Any
    ) -> None:
        relatorio, _ = rodar(settings, SessaoFalsa(), monkeypatch)
        assert "nenhuma falha" in relatorio.resumo
        assert "mudou" not in relatorio.resumo
