"""Testes do scraper com a API simulada.

Não fazem nenhuma requisição de rede: uma sessão falsa devolve páginas
pré-montadas. O que está sendo verificado é a lógica que mais importa e que
seria cara de testar contra o Roblox de verdade — paginação por cursor, parada
antecipada e filtro da janela rolante.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.models import TransactionTarget
from app.scraper import RobloxEconomyClient, SalesCollector
from app.settings import AccountConfig, AppSettings
from app.utils import now_utc

#: Ancorado no relógio real, e não numa data fixa: ``collect()`` calcula a
#: janela a partir de "agora", então uma data cravada faria os testes passarem
#: ou falharem dependendo da hora do dia em que a suíte roda. A lógica de
#: janela em si é testada com tempo congelado em ``test_utils.py``.
AGORA = now_utc()
GRUPO = TransactionTarget(
    kind="Group", target_id=42, name="Grupo Teste", account_id="conta1", account_label="Conta 1"
)


def transacao(indice: int, horas_atras: float, robux: int = 100) -> dict[str, Any]:
    return {
        "id": 1000 + indice,
        "created": (AGORA - timedelta(hours=horas_atras)).isoformat().replace("+00:00", "Z"),
        "isPending": False,
        "agent": {"id": 7, "type": "User", "name": "Comprador"},
        "details": {"id": 500 + indice, "name": f"Item {indice}", "type": "GamePass"},
        "currency": {"amount": robux, "type": "Robux"},
    }


class FakeSession:
    """Sessão falsa: devolve páginas fixas e conta as chamadas feitas."""

    def __init__(
        self,
        pages: list[dict[str, Any]],
        *,
        balance: int | None = 145_320,
        pending: int | None = 64_096,
    ) -> None:
        self._pages = pages
        self._balance = balance
        self._pending = pending
        self.calls: list[dict[str, Any]] = []

    def economy_get(self, path: str, params: dict[str, Any] | None = None, **_: Any) -> dict:
        from app.exceptions import PermissionDeniedError

        self.calls.append({"path": path, "params": dict(params or {})})
        if "/transactions" in path and "transaction-totals" not in path:
            index = len(
                [
                    c
                    for c in self.calls
                    if "/transactions" in c["path"] and "transaction-totals" not in c["path"]
                ]
            ) - 1
            return self._pages[min(index, len(self._pages) - 1)]
        if "/details" in path:
            return {"AssetTypeId": 41}  # acessório de cabelo -> UGC
        if "/currency" in path:
            if self._balance is None:
                raise PermissionDeniedError("sem acesso")
            return {"robux": self._balance}
        if "/revenue/summary/" in path or "transaction-totals" in path:
            if self._pending is None:
                raise PermissionDeniedError("sem acesso")
            # Resposta real do resumo de receita (campos do print do dashboard).
            return {
                "itemSaleRobux": 104,
                "publishingAdvanceRebates": 110,
                "commissionRobux": 0,
                "groupPayoutRobux": 0,
                "pendingRobux": self._pending,
                "pendingRobuxTotal": self._pending,
            }
        return {}

    def get_json(self, url: str, params: Any = None, **_: Any) -> dict:
        self.calls.append({"path": url, "params": params})
        if "authenticated" in url:
            return {"id": 99, "name": "Criador"}
        if "groups/roles" in url:
            return {"data": [{"group": {"id": 42, "name": "Grupo Teste"}}]}
        return {}


@pytest.fixture()
def settings() -> AppSettings:
    """Configuração com uma conta 'conta1' já pronta, sem rede e sem esperas."""
    config = AppSettings()
    # Modo rolante aqui de propósito: a janela fica sempre "últimas 24 h a
    # partir de agora", o que torna os cenários previsíveis a qualquer hora.
    config.window_mode = "rolling"
    config.window_hours = 24.0
    config.page_size = 3
    config.max_pages = 10
    config.parallel_workers = 2
    config.min_request_interval = 0.0
    config.enrich_asset_types = False
    config.fetch_balances = False
    config.use_playwright_fallback = False
    config.accounts = [
        AccountConfig(
            account_id="conta1",
            label="Conta 1",
            cookie="x" * 120,
            group_ids=[42],
            group_names={"42": "Grupo Teste"},
        )
    ]
    return config


class TestPaginacao:
    def test_para_quando_acaba_o_cursor(self, settings: AppSettings) -> None:
        pages = [
            {"data": [transacao(1, 1), transacao(2, 2), transacao(3, 3)], "nextPageCursor": "c2"},
            {"data": [transacao(4, 4), transacao(5, 5)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert len(scan.sales) == 5
        assert len(session.calls) == 2

    def test_parada_antecipada_fora_da_janela(self, settings: AppSettings) -> None:
        """A 2ª página já é toda anterior a 24 h: a 3ª não deve ser buscada."""
        pages = [
            {"data": [transacao(1, 1), transacao(2, 2)], "nextPageCursor": "c2"},
            {"data": [transacao(3, 30), transacao(4, 31)], "nextPageCursor": "c3"},
            {"data": [transacao(5, 60)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert [v.transaction_id for v in scan.sales] == ["1001", "1002"]
        assert len(session.calls) == 2, "não deveria ter buscado a terceira página"

    def test_respeita_o_teto_de_paginas(self, settings: AppSettings) -> None:
        settings.max_pages = 3
        pagina = {"data": [transacao(1, 1)], "nextPageCursor": "sempre"}
        session = FakeSession([pagina])
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        list(client.iter_transactions(GRUPO, since=AGORA - timedelta(hours=24)))
        assert len(session.calls) == 3

    def test_parametros_enviados(self, settings: AppSettings) -> None:
        session = FakeSession([{"data": [transacao(1, 1)], "nextPageCursor": None}])
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        params = session.calls[0]["params"]
        assert params["transactionType"] == "Sale"
        assert params["limit"] == 3
        assert params["sortOrder"] == "Desc"
        assert session.calls[0]["path"] == "v2/groups/42/transactions"

    def test_ordem_crescente_desativa_parada_antecipada(self, settings: AppSettings) -> None:
        """Se a API inverter a ordem, não podemos parar cedo — só o teto vale."""
        settings.max_pages = 2
        pages = [
            {"data": [transacao(1, 40), transacao(2, 2)], "nextPageCursor": "c2"},
            {"data": [transacao(3, 1)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert len(session.calls) == 2
        assert {v.transaction_id for v in scan.sales} == {"1002", "1003"}


class TestColetaIncremental:
    """A otimização que mais economiza rede: parar ao reencontrar o conhecido."""

    def test_devolve_o_id_mais_recente_como_cursor(self, settings: AppSettings) -> None:
        pages = [{"data": [transacao(1, 1), transacao(2, 2)], "nextPageCursor": None}]
        client = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert scan.newest_id == "1001", "o cursor é a transação mais nova da primeira página"

    def test_para_ao_reencontrar_o_cursor(self, settings: AppSettings) -> None:
        pages = [
            {"data": [transacao(9, 0.1), transacao(1, 1), transacao(2, 2)], "nextPageCursor": "c2"},
            {"data": [transacao(3, 3)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(
            GRUPO, since=AGORA - timedelta(hours=24), until=AGORA, stop_at_id="1001"
        )
        # Só a transação nova (1009) volta; 1001 em diante já é conhecido.
        assert [v.transaction_id for v in scan.sales] == ["1009"]
        assert scan.newest_id == "1009"
        assert len(session.calls) == 1, "a segunda página nem deveria ser pedida"

    def test_sem_novidade_nao_devolve_nada(self, settings: AppSettings) -> None:
        pages = [{"data": [transacao(1, 1), transacao(2, 2)], "nextPageCursor": "c2"}]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(
            GRUPO, since=AGORA - timedelta(hours=24), until=AGORA, stop_at_id="1001"
        )
        assert scan.sales == []
        assert len(session.calls) == 1

    def test_cursor_desconhecido_pagina_normalmente(self, settings: AppSettings) -> None:
        """Cursor de uma transação que sumiu não pode travar a coleta."""
        pages = [
            {"data": [transacao(1, 1)], "nextPageCursor": "c2"},
            {"data": [transacao(2, 2)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        scan = client.fetch_sales(
            GRUPO, since=AGORA - timedelta(hours=24), until=AGORA, stop_at_id="inexistente"
        )
        assert len(scan.sales) == 2
        assert len(session.calls) == 2


class TestFiltroDeJanela:
    def test_descarta_o_que_esta_fora(self, settings: AppSettings) -> None:
        pages = [
            {
                "data": [transacao(1, 1), transacao(2, 23.9), transacao(3, 24.5)],
                "nextPageCursor": None,
            }
        ]
        client = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert {v.transaction_id for v in scan.sales} == {"1001", "1002"}

    def test_transacao_malformada_nao_derruba(self, settings: AppSettings) -> None:
        pages = [
            {
                "data": [transacao(1, 1), {"id": 2, "created": "lixo"}, transacao(3, 2)],
                "nextPageCursor": None,
            }
        ]
        client = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert len(scan.sales) == 2


class TestEstruturaInesperada:
    def test_sem_a_chave_data(self, settings: AppSettings) -> None:
        from app.exceptions import ApiStructureError

        client = RobloxEconomyClient(FakeSession([{"resultado": []}]), settings)  # type: ignore[arg-type]
        with pytest.raises(ApiStructureError):
            client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)


class TestEnriquecimento:
    def test_classifica_como_ugc(self, settings: AppSettings) -> None:
        settings.enrich_asset_types = True
        pages = [
            {
                "data": [
                    {
                        "id": 1,
                        "created": AGORA.isoformat().replace("+00:00", "Z"),
                        "details": {"id": 777, "name": "Cabelo", "type": "Asset"},
                        "currency": {"amount": 50},
                        "agent": {"id": 1, "name": "C"},
                    }
                ],
                "nextPageCursor": None,
            }
        ]
        client = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        scan = client.fetch_sales(GRUPO, since=AGORA - timedelta(hours=24), until=AGORA)
        assert scan.sales[0].item_type == "Item do Catálogo"

        enriquecidas = client.enrich_types(scan.sales)
        assert enriquecidas[0].item_type == "UGC"
        assert enriquecidas[0].asset_type_id == 41

    def test_cache_evita_requisicao_repetida(self, settings: AppSettings) -> None:
        settings.enrich_asset_types = True
        session = FakeSession([{"data": [], "nextPageCursor": None}])
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        client.seed_asset_cache({777: 41})
        assert client.asset_type_id(777) == 41
        assert not any("/details" in call["path"] for call in session.calls)


class TestSaldo:
    def test_le_disponivel_e_pendente(self, settings: AppSettings) -> None:
        """O caso do print do dashboard: 11.993 disponíveis, 64.096 pendentes."""
        session = FakeSession([], balance=11_993, pending=64_096)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        saldo = client.fetch_balance(GRUPO)
        assert saldo.ok and saldo.pending_ok
        assert saldo.robux == 11_993
        assert saldo.pending_robux == 64_096
        assert saldo.total_robux == 76_089
        assert saldo.source_id == 42
        assert saldo.account_label == "Conta 1"

        caminhos = [c["path"] for c in session.calls]
        assert "v1/groups/42/currency" in caminhos
        assert "v1/groups/42/revenue/summary/Day" in caminhos

    def test_sem_permissao_vira_erro_nao_excecao(self, settings: AppSettings) -> None:
        client = RobloxEconomyClient(  # type: ignore[arg-type]
            FakeSession([], balance=None, pending=None), settings
        )
        saldo = client.fetch_balance(GRUPO)
        assert not saldo.ok and not saldo.pending_ok
        assert saldo.robux == 0 and saldo.pending_robux == 0
        assert "permissão" in saldo.error

    def test_pendente_falha_sozinho_sem_perder_o_saldo(self, settings: AppSettings) -> None:
        """São endpoints diferentes: um pode falhar sem levar o outro junto."""
        client = RobloxEconomyClient(  # type: ignore[arg-type]
            FakeSession([], balance=11_993, pending=None), settings
        )
        saldo = client.fetch_balance(GRUPO)
        assert saldo.ok and saldo.robux == 11_993
        assert not saldo.pending_ok
        assert saldo.pending_robux == 0
        assert saldo.total_robux == 11_993

    def test_saldo_falha_sozinho_sem_perder_o_pendente(self, settings: AppSettings) -> None:
        client = RobloxEconomyClient(  # type: ignore[arg-type]
            FakeSession([], balance=None, pending=64_096), settings
        )
        saldo = client.fetch_balance(GRUPO)
        assert not saldo.ok
        assert saldo.pending_ok and saldo.pending_robux == 64_096

    def test_usa_transaction_totals_para_usuario(self, settings: AppSettings) -> None:
        alvo = TransactionTarget(
            kind="User", target_id=99, name="eu", account_id="conta1", account_label="Conta 1"
        )
        session = FakeSession([], balance=500, pending=1_200)
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]

        saldo = client.fetch_balance(alvo)
        assert saldo.robux == 500 and saldo.pending_robux == 1_200
        caminhos = [c["path"] for c in session.calls]
        assert "v1/users/99/currency" in caminhos
        assert "v2/users/99/transaction-totals" in caminhos

    def test_endpoint_de_usuario(self, settings: AppSettings) -> None:
        alvo = TransactionTarget(kind="User", target_id=99, name="eu")
        assert alvo.balance_path == "v1/users/99/currency"

    def test_campo_ausente_nao_quebra(self, settings: AppSettings) -> None:
        class SemCampo(FakeSession):
            def economy_get(self, path, params=None, **_):
                self.calls.append({"path": path, "params": dict(params or {})})
                if "/currency" in path:
                    return {"robux": 100}
                return {}  # resumo sem 'pendingRobux'

        saldo = RobloxEconomyClient(SemCampo([]), settings).fetch_balance(GRUPO)  # type: ignore[arg-type]
        assert saldo.ok and saldo.robux == 100
        assert not saldo.pending_ok
        assert "ausente" in saldo.pending_error


class TestAlvos:
    def test_monta_alvos_de_grupos(self, settings: AppSettings) -> None:
        settings.accounts[0].group_ids = [42, 7]
        settings.accounts[0].group_names = {"42": "Grupo Teste", "7": "Outro"}

        alvos = SalesCollector(settings).resolve_targets()
        assert {a.target_id for a in alvos} == {42, 7}
        assert all(a.kind == "Group" for a in alvos)
        assert all(a.account_id == "conta1" for a in alvos)

    def test_normalize_ordena_e_remove_duplicatas(self, settings: AppSettings) -> None:
        """Ao salvar, os IDs são deduplicados e ordenados (saída determinística)."""
        settings.accounts[0].group_ids = [42, 7, 42, 0]
        settings.validate()
        assert settings.accounts[0].group_ids == [7, 42]

    def test_sem_conta_ativa(self, settings: AppSettings) -> None:
        from app.exceptions import ScraperError

        settings.accounts[0].enabled = False
        with pytest.raises(ScraperError):
            SalesCollector(settings).resolve_targets()

    def test_conta_sem_cookie_e_ignorada(self, settings: AppSettings) -> None:
        settings.accounts.append(
            AccountConfig(account_id="conta2", label="Sem cookie", group_ids=[7])
        )
        alvos = SalesCollector(settings).resolve_targets()
        assert {a.account_id for a in alvos} == {"conta1"}

    def test_varias_contas_geram_alvos_separados(self, settings: AppSettings) -> None:
        settings.accounts.append(
            AccountConfig(
                account_id="conta2",
                label="Conta 2",
                cookie="y" * 120,
                group_ids=[77, 88],
                group_names={"77": "Alfa", "88": "Beta"},
            )
        )
        alvos = SalesCollector(settings).resolve_targets()
        assert len(alvos) == 3
        assert {a.account_label for a in alvos} == {"Conta 1", "Conta 2"}
        assert {a.target_id for a in alvos} == {42, 77, 88}

    def test_lista_grupos_da_api(self, settings: AppSettings) -> None:
        session = FakeSession([])
        client = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]
        assert client.authenticated_user() == (99, "Criador")
        grupos = client.list_groups(99)
        assert [(g.target_id, g.name) for g in grupos] == [(42, "Grupo Teste")]


class TestColetaCompleta:
    def test_fluxo_ponta_a_ponta(self, settings: AppSettings, monkeypatch) -> None:
        """Coleta completa com a sessão simulada, incluindo deduplicação."""
        pages = [
            {
                "data": [
                    transacao(1, 1, robux=1500),
                    transacao(2, 5, robux=500),
                    transacao(1, 1, robux=1500),  # duplicata na mesma página
                    transacao(3, 40, robux=999),  # fora da janela
                ],
                "nextPageCursor": None,
            }
        ]
        collector = SalesCollector(settings)
        fake_client = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        monkeypatch.setattr(collector, "client_for", lambda account: fake_client)

        etapas: list[tuple[str, float]] = []
        resultado = collector.collect(progress=lambda m, f: etapas.append((m, f)))

        assert resultado.stats.sale_count == 2, "a duplicata deveria ter sumido"
        assert resultado.stats.total_robux == 2000
        assert resultado.stats.average_robux == 1000
        assert resultado.stats.highest.robux == 1500
        assert resultado.stats.lowest.robux == 500
        assert resultado.warnings == ()
        assert (resultado.window_end - resultado.window_start).total_seconds() == 86400
        assert etapas[-1][1] == 1.0, "o progresso precisa terminar em 100%"
        # A ordenação de saída é da venda mais nova para a mais antiga.
        assert resultado.sales[0].created_utc > resultado.sales[1].created_utc
        # Cada venda sabe de que conta e de que grupo veio.
        assert all(s.account_label == "Conta 1" for s in resultado.sales)
        assert all(s.source_name == "Grupo Teste" for s in resultado.sales)

    def test_combina_rede_com_o_que_ja_esta_no_banco(
        self, settings: AppSettings, monkeypatch
    ) -> None:
        """O período fica completo mesmo a rede trazendo só a novidade."""
        from app.models import Sale

        antiga = Sale(
            transaction_id="antiga",
            created_utc=AGORA - timedelta(hours=6),
            item_name="Item Antigo",
            item_type="UGC",
            robux=700,
            source_name="Grupo Teste",
            account_label="Conta 1",
        )
        pages = [{"data": [transacao(1, 0.5, robux=300)], "nextPageCursor": None}]

        collector = SalesCollector(settings)
        fake = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        monkeypatch.setattr(collector, "client_for", lambda account: fake)

        resultado = collector.collect(cursors={"Group:42": "x"}, known_sales=[antiga])

        assert resultado.fetched_count == 1, "só uma veio da rede"
        assert resultado.stats.sale_count == 2, "mas o período tem as duas"
        assert resultado.stats.total_robux == 1000
        assert resultado.cursors["Group:42"] == "1001"

    def test_dado_fresco_vence_o_do_banco(self, settings: AppSettings, monkeypatch) -> None:
        """Mesma venda em ambos: vale a versão recém-coletada."""
        from app.models import Sale

        desatualizada = Sale(
            transaction_id="1001",
            created_utc=AGORA - timedelta(hours=1),
            item_name="Nome Velho",
            item_type="Item do Catálogo",
            robux=100,
            is_pending=True,
        )
        pages = [{"data": [transacao(1, 1, robux=100)], "nextPageCursor": None}]

        collector = SalesCollector(settings)
        fake = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        monkeypatch.setattr(collector, "client_for", lambda account: fake)

        resultado = collector.collect(known_sales=[desatualizada])
        assert resultado.stats.sale_count == 1
        assert resultado.sales[0].item_name == "Item 1"
        assert resultado.sales[0].is_pending is False

    def test_conhecidas_fora_da_janela_sao_descartadas(
        self, settings: AppSettings, monkeypatch
    ) -> None:
        from app.models import Sale

        expirada = Sale(
            transaction_id="velha",
            created_utc=AGORA - timedelta(hours=40),
            item_name="X",
            item_type="UGC",
            robux=9999,
        )
        pages = [{"data": [transacao(1, 1)], "nextPageCursor": None}]

        collector = SalesCollector(settings)
        fake = RobloxEconomyClient(FakeSession(pages), settings)  # type: ignore[arg-type]
        monkeypatch.setattr(collector, "client_for", lambda account: fake)

        resultado = collector.collect(known_sales=[expirada])
        assert resultado.stats.sale_count == 1
        assert resultado.stats.total_robux == 100

    def test_force_full_ignora_os_cursores(self, settings: AppSettings, monkeypatch) -> None:
        pages = [
            {"data": [transacao(1, 1), transacao(2, 2)], "nextPageCursor": "c2"},
            {"data": [transacao(3, 3)], "nextPageCursor": None},
        ]
        session = FakeSession(pages)
        collector = SalesCollector(settings)
        fake = RobloxEconomyClient(session, settings)  # type: ignore[arg-type]
        monkeypatch.setattr(collector, "client_for", lambda account: fake)

        resultado = collector.collect(cursors={"Group:42": "1001"}, force_full=True)
        assert resultado.fetched_count == 3, "a varredura completa traz tudo de novo"

    def test_coleta_traz_os_saldos(self, settings: AppSettings, monkeypatch) -> None:
        settings.fetch_balances = True
        pages = [{"data": [transacao(1, 1, robux=700)], "nextPageCursor": None}]

        collector = SalesCollector(settings)
        fake_client = RobloxEconomyClient(
            FakeSession(pages, balance=88_000), settings  # type: ignore[arg-type]
        )
        monkeypatch.setattr(collector, "client_for", lambda account: fake_client)

        resultado = collector.collect()
        assert len(resultado.balances) == 1
        assert resultado.total_balance == 88_000
        assert resultado.total_pending == 64_096
        assert resultado.total_with_pending == 152_096
        assert resultado.balances[0].source_name == "Grupo Teste"

    def test_duas_contas_somam_no_mesmo_resultado(
        self, settings: AppSettings, monkeypatch
    ) -> None:
        """O ponto central do suporte a múltiplos cookies: totais combinados."""
        settings.fetch_balances = True
        settings.accounts.append(
            AccountConfig(
                account_id="conta2",
                label="Conta 2",
                cookie="y" * 120,
                group_ids=[77],
                group_names={"77": "Grupo Alfa"},
            )
        )

        clientes = {
            "conta1": RobloxEconomyClient(
                FakeSession(  # type: ignore[arg-type]
                    [{"data": [transacao(1, 1, robux=1000)], "nextPageCursor": None}],
                    balance=10_000,
                    pending=3_000,
                ),
                settings,
            ),
            "conta2": RobloxEconomyClient(
                FakeSession(  # type: ignore[arg-type]
                    [{"data": [transacao(2, 2, robux=250)], "nextPageCursor": None}],
                    balance=5_000,
                    pending=1_500,
                ),
                settings,
            ),
        }

        collector = SalesCollector(settings)
        monkeypatch.setattr(
            collector, "client_for", lambda account: clientes[account.account_id]
        )

        resultado = collector.collect()
        assert resultado.stats.sale_count == 2
        assert resultado.stats.total_robux == 1250
        assert resultado.total_balance == 15_000
        assert resultado.total_pending == 4_500
        assert resultado.total_with_pending == 19_500
        assert {b.source_name for b in resultado.balances} == {"Grupo Teste", "Grupo Alfa"}
        assert {s.account_label for s in resultado.sales} == {"Conta 1", "Conta 2"}

    def test_conta_com_cookie_expirado_nao_derruba_as_outras(
        self, settings: AppSettings, monkeypatch
    ) -> None:
        from app.exceptions import SessionExpiredError

        settings.accounts.append(
            AccountConfig(
                account_id="conta2",
                label="Conta Quebrada",
                cookie="z" * 120,
                group_ids=[77],
                group_names={"77": "Grupo Alfa"},
            )
        )

        bom = RobloxEconomyClient(
            FakeSession(  # type: ignore[arg-type]
                [{"data": [transacao(1, 1, robux=400)], "nextPageCursor": None}]
            ),
            settings,
        )

        class ClienteQuebrado:
            def fetch_sales(self, *_args, **_kwargs):
                raise SessionExpiredError()

            def fetch_balance(self, *_args, **_kwargs):
                raise SessionExpiredError()

        def escolher(account):
            return bom if account.account_id == "conta1" else ClienteQuebrado()

        collector = SalesCollector(settings)
        monkeypatch.setattr(collector, "client_for", escolher)

        resultado = collector.collect()
        assert resultado.stats.total_robux == 400, "a conta boa precisa continuar valendo"
        assert any("Conta Quebrada" in aviso for aviso in resultado.warnings)
