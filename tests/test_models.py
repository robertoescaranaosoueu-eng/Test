"""Testes do parser de transações e das estatísticas."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models import Sale, SaleStats, TransactionTarget, normalize_item_type

GRUPO = TransactionTarget(kind="Group", target_id=12345, name="Meu Grupo")


def payload(**overrides) -> dict:
    """JSON de transação no formato que a API do Roblox devolve."""
    base = {
        "id": 987654321,
        "created": "2026-07-24T18:37:12.123Z",
        "isPending": False,
        "agent": {"id": 42, "type": "User", "name": "Comprador"},
        "details": {"id": 555, "name": "Chapéu Legal", "type": "Asset"},
        "currency": {"amount": 1000, "type": "Robux"},
    }
    base.update(overrides)
    return base


class TestNormalizeItemType:
    def test_gamepass(self) -> None:
        assert normalize_item_type("GamePass") == "Game Pass"

    def test_bundle(self) -> None:
        assert normalize_item_type("Bundle") == "Bundle"

    def test_acessorio_vira_ugc(self) -> None:
        assert normalize_item_type("Asset", 41) == "UGC"  # cabelo
        assert normalize_item_type("Asset", 8) == "UGC"   # chapéu

    def test_camisa_classica_nao_e_ugc(self) -> None:
        assert normalize_item_type("Asset", 11) == "Camisa"
        assert normalize_item_type("Asset", 12) == "Calça"

    def test_asset_sem_enriquecimento(self) -> None:
        assert normalize_item_type("Asset") == "Item do Catálogo"

    def test_vazio(self) -> None:
        assert normalize_item_type(None) == "Outro"


class TestSaleFromApi:
    def test_campos_basicos(self) -> None:
        sale = Sale.from_api(payload(), GRUPO)
        assert sale.transaction_id == "987654321"
        assert sale.robux == 1000
        assert sale.item_name == "Chapéu Legal"
        assert sale.buyer_name == "Comprador"
        assert sale.source_id == 12345

    def test_data_convertida_para_utc_e_sp(self) -> None:
        sale = Sale.from_api(payload(), GRUPO)
        assert sale.created_utc.utcoffset() == timedelta(0)
        assert sale.created_utc.hour == 18
        assert sale.created_local("America/Sao_Paulo").hour == 15  # UTC-3

    def test_link_do_catalogo(self) -> None:
        sale = Sale.from_api(payload(), GRUPO)
        assert sale.item_url == "https://www.roblox.com/catalog/555/"

    def test_link_de_gamepass(self) -> None:
        sale = Sale.from_api(
            payload(details={"id": 77, "name": "VIP", "type": "GamePass"}), GRUPO
        )
        assert sale.item_url == "https://www.roblox.com/game-pass/77/"
        assert sale.item_type == "Game Pass"

    def test_produto_do_desenvolvedor_cai_no_jogo(self) -> None:
        sale = Sale.from_api(
            payload(
                details={
                    "id": 9,
                    "name": "100 Moedas",
                    "type": "DeveloperProduct",
                    "place": {"placeId": 4242, "name": "Meu Jogo"},
                }
            ),
            GRUPO,
        )
        assert sale.item_url == "https://www.roblox.com/games/4242/"
        assert sale.item_type == "Produto do Desenvolvedor"

    def test_campos_ausentes_nao_quebram(self) -> None:
        sale = Sale.from_api({"created": "2026-07-24T18:00:00Z"}, GRUPO)
        assert sale.robux == 0
        assert sale.item_name == "(sem nome)"
        assert sale.item_url is None

    def test_id_sintetico_e_deterministico(self) -> None:
        """Sem 'id' na API, o hash precisa ser estável entre execuções."""
        data = payload()
        data.pop("id")
        primeiro = Sale.from_api(data, GRUPO)
        segundo = Sale.from_api(data, GRUPO)
        assert primeiro.transaction_id == segundo.transaction_id
        assert primeiro.transaction_id.startswith("syn_")

    def test_id_sintetico_difere_entre_vendas(self) -> None:
        a = payload()
        b = payload(currency={"amount": 2000, "type": "Robux"})
        a.pop("id")
        b.pop("id")
        assert Sale.from_api(a, GRUPO).transaction_id != Sale.from_api(b, GRUPO).transaction_id

    def test_enriquecimento_reclassifica(self) -> None:
        sale = Sale.from_api(payload(), GRUPO)
        assert sale.item_type == "Item do Catálogo"
        assert sale.with_asset_type(41).item_type == "UGC"
        assert sale.with_asset_type(11).item_type == "Camisa"


class TestWithin:
    def test_dentro_e_fora_da_janela(self) -> None:
        agora = datetime(2026, 7, 24, 18, 37, tzinfo=timezone.utc)
        inicio = agora - timedelta(hours=24)

        dentro = Sale.from_api(payload(created="2026-07-24T10:00:00Z"), GRUPO)
        limite = Sale.from_api(payload(created="2026-07-23T18:37:00Z"), GRUPO)
        fora = Sale.from_api(payload(created="2026-07-23T18:00:00Z"), GRUPO)

        assert dentro.within(inicio, agora)
        assert limite.within(inicio, agora)
        assert not fora.within(inicio, agora)


class TestSaleStats:
    def _vendas(self) -> list[Sale]:
        return [
            Sale.from_api(
                payload(
                    id=1,
                    currency={"amount": 500, "type": "Robux"},
                    details={"id": 1, "name": "Cabelo", "type": "GamePass"},
                ),
                GRUPO,
            ),
            Sale.from_api(
                payload(
                    id=2,
                    currency={"amount": 1500, "type": "Robux"},
                    details={"id": 2, "name": "Chapéu", "type": "Bundle"},
                ),
                GRUPO,
            ),
            Sale.from_api(
                payload(
                    id=3,
                    currency={"amount": 1000, "type": "Robux"},
                    details={"id": 3, "name": "Passe", "type": "GamePass"},
                ),
                GRUPO,
            ),
        ]

    def test_totais(self) -> None:
        stats = SaleStats.from_sales(self._vendas())
        assert stats.total_robux == 3000
        assert stats.sale_count == 3
        assert stats.average_robux == 1000

    def test_maior_e_menor(self) -> None:
        stats = SaleStats.from_sales(self._vendas())
        assert stats.highest is not None and stats.highest.robux == 1500
        assert stats.lowest is not None and stats.lowest.robux == 500

    def test_agrupamento_por_tipo_ordenado(self) -> None:
        stats = SaleStats.from_sales(self._vendas())
        tipos = {b.item_type: b.total_robux for b in stats.by_type}
        assert tipos == {"Game Pass": 1500, "Bundle": 1500}
        assert stats.by_type[0].total_robux >= stats.by_type[-1].total_robux

    def test_lista_vazia(self) -> None:
        stats = SaleStats.from_sales([])
        assert stats.total_robux == 0 and stats.sale_count == 0
        assert stats.highest is None and stats.lowest is None

    def test_participacao_percentual(self) -> None:
        stats = SaleStats.from_sales(self._vendas())
        assert stats.by_type[0].share(stats.total_robux) == 50.0


class TestTransactionTarget:
    def test_caminho_de_grupo(self) -> None:
        assert GRUPO.api_path == "groups/12345"

    def test_caminho_de_usuario(self) -> None:
        alvo = TransactionTarget(kind="User", target_id=7, name="eu")
        assert alvo.api_path == "users/7"
