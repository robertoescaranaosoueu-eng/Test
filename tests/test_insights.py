"""Testes do mapa de calor, da ficha do item e da detecção de item parado.

O que está sendo verificado aqui não é "a consulta roda". É que o **critério**
está certo: que a média do mapa divide pelo número real de ocorrências, que a
janela de referência do item parado não inclui os próprios dias de silêncio, e
que um item que vendeu uma vez por acaso não é confundido com um que parou.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from app.charts import WEEKDAYS, heatmap_insights
from app.database import Database
from app.models import Sale
from app.utils import now_utc, to_timezone

TZ = "America/Sao_Paulo"
AGORA = now_utc()


def venda(
    tid: str,
    quando,
    *,
    robux: int = 100,
    nome: str = "Item",
    item_id: int | None = 1,
) -> Sale:
    return Sale(
        transaction_id=tid,
        created_utc=quando,
        item_name=nome,
        item_type="UGC",
        robux=robux,
        item_id=item_id,
        source_id=42,
        source_name="Meu Grupo",
        item_url=f"https://www.roblox.com/catalog/{item_id}" if item_id else None,
    )


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "insights.db")
    yield database
    database.close()


class TestMapaDeCalor:
    def test_media_divide_pelas_ocorrencias(self, db: Database) -> None:
        """Quatro segundas com 100 Robux cada devem dar média 100, não 400."""
        inicio = AGORA - timedelta(days=28)
        vendas = []
        # Uma venda em cada dia do intervalo, sempre no mesmo instante local.
        for passo in range(28):
            momento = inicio + timedelta(days=passo)
            vendas.append(venda(f"d{passo}", momento, robux=100))
        db.upsert_sales(vendas)

        robux, _, ocorrencias = db.weekday_hour_matrix(inicio, AGORA, TZ)
        alvo = to_timezone(inicio, TZ)

        assert ocorrencias[alvo.weekday()][alvo.hour] == 4
        assert abs(robux[alvo.weekday()][alvo.hour] - 100.0) < 1e-6

    @pytest.mark.parametrize("semanas", [4, 8, 12])
    def test_toda_celula_tem_o_mesmo_divisor(self, db: Database, semanas: int) -> None:
        """É isso que torna a média comparável entre células.

        Se um dia da semana aparecesse cinco vezes e outro quatro, o de cinco
        pareceria mais forte só por causa do recorte — e o mapa inteiro
        passaria a mentir sem dar nenhum sinal disso.
        """
        dias = semanas * 7
        _, _, ocorrencias = db.weekday_hour_matrix(
            AGORA - timedelta(days=dias), AGORA, TZ
        )
        assert {valor for linha in ocorrencias for valor in linha} == {semanas}
        assert sum(sum(linha) for linha in ocorrencias) == dias * 24

    def test_hora_em_curso_fica_de_fora(self, db: Database) -> None:
        """Senão a hora atual apareceria sempre fraca — ela mal começou."""
        _, _, ocorrencias = db.weekday_hour_matrix(
            AGORA - timedelta(days=7), AGORA, TZ
        )
        agora_local = to_timezone(AGORA, TZ)
        # Sete dias cheios: cada célula uma vez. A hora em curso não é a oitava.
        assert ocorrencias[agora_local.weekday()][agora_local.hour] == 1

    def test_intervalo_menor_que_uma_hora(self, db: Database) -> None:
        robux, _, ocorrencias = db.weekday_hour_matrix(
            AGORA - timedelta(minutes=10), AGORA, TZ
        )
        assert sum(sum(linha) for linha in ocorrencias) == 0
        assert sum(sum(linha) for linha in robux) == 0

    def test_hora_sem_venda_conta_como_zero(self, db: Database) -> None:
        """Senão uma hora com uma venda única viraria a 'melhor' do mapa."""
        inicio = AGORA - timedelta(days=14)
        # Uma única venda, num único sábado, entre duas semanas.
        momento = inicio + timedelta(days=2)
        db.upsert_sales([venda("u1", momento, robux=1000)])

        robux, _, ocorrencias = db.weekday_hour_matrix(inicio, AGORA, TZ)
        alvo = to_timezone(momento, TZ)
        # Duas ocorrências no intervalo, uma delas sem venda: média 500.
        assert ocorrencias[alvo.weekday()][alvo.hour] == 2
        assert abs(robux[alvo.weekday()][alvo.hour] - 500.0) < 1e-6

    def test_matriz_vazia(self, db: Database) -> None:
        robux, vendas, _ = db.weekday_hour_matrix(AGORA - timedelta(days=7), AGORA, TZ)
        assert len(robux) == 7 and len(robux[0]) == 24
        assert sum(sum(linha) for linha in robux) == 0
        assert sum(sum(linha) for linha in vendas) == 0

    def test_matriz_de_vendas_e_independente(self, db: Database) -> None:
        # Ancorado no minuto 10 da hora: as duas vendas precisam cair no
        # **mesmo** balde. Sem isso, uma execução às 23h58 jogaria a segunda
        # para a hora seguinte e o teste falharia sozinho, sem nada ter mudado.
        momento = (AGORA - timedelta(days=3)).replace(
            minute=10, second=0, microsecond=0
        )
        db.upsert_sales(
            [venda("a", momento, robux=900), venda("b", momento + timedelta(minutes=5))]
        )
        robux, vendas, _ = db.weekday_hour_matrix(AGORA - timedelta(days=7), AGORA, TZ)
        alvo = to_timezone(momento, TZ)
        assert robux[alvo.weekday()][alvo.hour] == 1000.0
        assert vendas[alvo.weekday()][alvo.hour] == 2.0


class TestDestaquesDoMapa:
    def test_encontra_a_melhor_faixa(self) -> None:
        matriz = [[0.0] * 24 for _ in range(7)]
        for hora in range(14, 18):  # sábado, 14h–18h
            matriz[5][hora] = 100.0
        destaques = heatmap_insights(matriz, largura=4)

        assert destaques["melhor"]["dia"] == 5
        assert destaques["melhor"]["hora"] == 14
        assert destaques["melhor"]["texto"] == "Sáb 14h–18h"
        assert abs(destaques["melhor"]["share"] - 100.0) < 1e-6
        assert destaques["melhor_dia"]["nome"] == "Sáb"

    def test_faixa_atravessa_a_meia_noite(self) -> None:
        """Madrugada de sexta para sábado é uma faixa só, não duas metades."""
        matriz = [[0.0] * 24 for _ in range(7)]
        for hora in (22, 23, 0, 1):
            matriz[4][hora] = 50.0
        destaques = heatmap_insights(matriz, largura=4)
        assert destaques["melhor"]["hora"] == 22
        assert destaques["melhor"]["texto"] == "Sex 22h–02h"

    def test_mapa_vazio_nao_inventa_destaque(self) -> None:
        assert heatmap_insights([[0.0] * 24 for _ in range(7)]) == {}

    def test_nomes_dos_dias_seguem_weekday(self) -> None:
        """A ordem tem de casar com ``date.weekday()`` — 0 é segunda."""
        assert WEEKDAYS[date(2026, 7, 27).weekday()] == "Seg"
        assert WEEKDAYS[date(2026, 7, 25).weekday()] == "Sáb"


class TestFichaDoItem:
    def test_resumo_completo(self, db: Database) -> None:
        # Meio-dia local, e não "agora menos N dias": o histórico do item agrupa
        # por data local, e duas vendas separadas por 30 minutos cairiam em dias
        # diferentes se a suíte rodasse entre 00:00 e 00:30.
        meio_dia = to_timezone(AGORA, TZ).replace(
            hour=12, minute=0, second=0, microsecond=0
        )
        db.upsert_sales(
            [
                venda("a", meio_dia - timedelta(days=3), robux=250, nome="Chapéu"),
                venda("b", meio_dia - timedelta(days=3, minutes=30), robux=250,
                      nome="Chapéu"),
                venda("c", meio_dia - timedelta(days=1), robux=500, nome="Chapéu"),
            ]
        )
        ficha = db.item_summary("1", tz_name=TZ)

        assert ficha is not None
        assert ficha["item_name"] == "Chapéu"
        assert ficha["vendas"] == 3
        assert ficha["robux"] == 1000
        assert abs(ficha["preco_medio"] - 1000 / 3) < 1e-9
        assert (ficha["menor_preco"], ficha["maior_preco"]) == (250, 500)
        assert len(ficha["historico"]) == 2  # dois dias com venda
        assert ficha["melhor_dia"][1] == 500
        assert ficha["dias_parado"] <= 1

    def test_item_sem_id_agrupa_pelo_nome(self, db: Database) -> None:
        """Produtos do desenvolvedor às vezes chegam sem ``item_id``."""
        db.upsert_sales(
            [
                venda("a", AGORA - timedelta(hours=2), nome="Produto", item_id=None),
                venda("b", AGORA - timedelta(hours=3), nome="Produto", item_id=None),
            ]
        )
        ficha = db.item_summary("Produto", tz_name=TZ)
        assert ficha is not None and ficha["vendas"] == 2

    def test_chave_do_ranking_abre_a_ficha(self, db: Database) -> None:
        """O agrupador do ranking tem de ser o mesmo aceito pela ficha."""
        db.upsert_sales([venda("a", AGORA - timedelta(hours=1), nome="Chapéu")])
        linha = db.top_items(AGORA - timedelta(days=1), AGORA)[0]
        assert db.item_summary(linha["chave"], tz_name=TZ) is not None

    def test_item_inexistente(self, db: Database) -> None:
        assert db.item_summary("nao-existe") is None

    def test_historico_ordenado_por_data(self, db: Database) -> None:
        db.upsert_sales(
            [venda(f"h{d}", AGORA - timedelta(days=d)) for d in (5, 1, 3)]
        )
        historico = db.item_history("1", tz_name=TZ)
        assert [linha[0] for linha in historico] == sorted(
            linha[0] for linha in historico
        )


class TestItemParado:
    def _povoar(self, db: Database) -> None:
        vendas = []
        # Parado: vendia 2x/dia até 7 dias atrás.
        for dia in range(30, 6, -1):
            for k in range(2):
                vendas.append(
                    venda(f"p{dia}_{k}", AGORA - timedelta(days=dia, hours=k),
                          nome="Chapéu Parado", item_id=100)
                )
        # Ativo: vende todo dia, inclusive hoje.
        for dia in range(30, -1, -1):
            vendas.append(
                venda(f"a{dia}", AGORA - timedelta(days=dia, hours=3),
                      nome="Game Pass Ativo", item_id=200)
            )
        # Vendeu uma vez só, por acaso.
        vendas.append(
            venda("u1", AGORA - timedelta(days=20), nome="Acaso", item_id=300)
        )
        db.upsert_sales(vendas)

    def test_detecta_o_item_que_parou(self, db: Database) -> None:
        self._povoar(db)
        parados = db.stalled_items(tz_name=TZ)

        assert [item["item_name"] for item in parados] == ["Chapéu Parado"]
        assert parados[0]["dias_parado"] >= 5
        assert parados[0]["por_dia"] > 1

    def test_item_ativo_nao_entra(self, db: Database) -> None:
        self._povoar(db)
        nomes = {item["item_name"] for item in db.stalled_items(tz_name=TZ)}
        assert "Game Pass Ativo" not in nomes

    def test_venda_unica_nao_conta_como_parado(self, db: Database) -> None:
        """Esse item não parou — ele nunca andou."""
        self._povoar(db)
        nomes = {item["item_name"] for item in db.stalled_items(tz_name=TZ)}
        assert "Acaso" not in nomes

    def test_min_sales_filtra(self, db: Database) -> None:
        self._povoar(db)
        assert db.stalled_items(min_sales=1000, tz_name=TZ) == []

    def test_silencio_maior_que_o_real_nao_acusa(self, db: Database) -> None:
        """Com 30 dias de tolerância, um item parado há 7 ainda está dentro."""
        self._povoar(db)
        assert db.stalled_items(silent_days=30, lookback_days=60, tz_name=TZ) == []

    def test_banco_vazio(self, db: Database) -> None:
        assert db.stalled_items(tz_name=TZ) == []

    def test_leva_o_link_do_item(self, db: Database) -> None:
        self._povoar(db)
        assert db.stalled_items(tz_name=TZ)[0]["item_url"].endswith("/100")
