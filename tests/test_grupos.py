"""Testes do filtro por grupo — "ver tudo junto" ou "ver um de cada vez".

Com duas contas olhando dois grupos, todo número da tela passou a ter duas
leituras possíveis. O que estes testes protegem não é "a consulta aceita o
parâmetro", e sim a **propriedade que torna o filtro confiável**: a soma dos
recortes tem de dar exatamente o total. Se um dia uma consulta esquecer o
``WHERE``, ou contar uma venda em dois grupos, é aqui que aparece — e não numa
tela onde 4 000 + 6 000 dá 12 000 e ninguém sabe qual dos três números crer.

Cada teste percorre as duas pontas: o total (``source_id=None``) e cada grupo.
"""

from __future__ import annotations

import itertools
from datetime import timedelta
from pathlib import Path

import pytest

from app.database import Database
from app.models import BalanceSnapshot, Sale
from app.settings import AppSettings, SettingsManager
from app.utils import now_utc, to_timezone

TZ = "America/Sao_Paulo"
AGORA = now_utc()

#: Os dois grupos do cenário. O primeiro vende mais caro, o segundo vende mais
#: vezes — assim nenhum teste passa por acaso comparando totais iguais.
GRUPOS = {42: ("Silverloom", "Conta 1"), 77: ("Segundo Grupo", "Conta 2")}


#: Contador de ``item_id``. Derivar o id do nome com ``hash()`` parece
#: inofensivo e não é: o hash de strings no Python é aleatorizado por processo,
#: então dois itens colidiriam de vez em quando — e o teste falharia uma vez a
#: cada tantas execuções, sem nada ter mudado no código.
_PROXIMO_ID = itertools.count(1)


def venda(tid: str, quando, *, grupo: int, robux: int, item: str = "Item") -> Sale:
    nome, conta = GRUPOS[grupo]
    return Sale(
        transaction_id=tid,
        created_utc=quando,
        item_name=item,
        item_type="UGC" if grupo == 42 else "Camisa",
        robux=robux,
        item_id=next(_PROXIMO_ID),
        source_id=grupo,
        source_name=nome,
        account_label=conta,
    )


@pytest.fixture()
def db(tmp_path: Path):
    """Banco com 4 vendas de 1 000 no grupo 42 e 10 de 200 no 77.

    Total: 4 000 + 2 000 = 6 000 Robux em 14 vendas. Os números são propositalmente
    diferentes entre si para que uma troca de grupo apareça no resultado.
    """
    database = Database(tmp_path / "grupos.db")

    # Meia-noite local de ontem: um ponto fixo que não escorrega conforme a hora
    # em que a suíte roda. Sem isso, um teste que passa às 15h falha às 00h30.
    base = to_timezone(AGORA, TZ).replace(
        hour=12, minute=0, second=0, microsecond=0
    ) - timedelta(days=1)

    vendas = [
        venda(f"a{i}", base + timedelta(minutes=7 * i), grupo=42, robux=1_000,
              item=f"Chapéu {i}")
        for i in range(4)
    ] + [
        venda(f"b{i}", base + timedelta(minutes=5 * i), grupo=77, robux=200,
              item=f"Camisa {i}")
        for i in range(10)
    ]
    database.upsert_sales(vendas)
    database.record_balances(
        [
            BalanceSnapshot(
                source_kind="Group", source_id=42, source_name="Silverloom",
                robux=50_000, pending_robux=7_000, captured_utc=AGORA,
                account_label="Conta 1",
            ),
            BalanceSnapshot(
                source_kind="Group", source_id=77, source_name="Segundo Grupo",
                robux=9_000, pending_robux=1_500, captured_utc=AGORA,
                account_label="Conta 2",
            ),
        ]
    )
    yield database
    database.close()


@pytest.fixture()
def janela():
    """Intervalo largo o bastante para conter tudo que o banco tem."""
    return AGORA - timedelta(days=3), AGORA + timedelta(hours=1)


class TestSomaDasPartes:
    """A propriedade central: recortar e somar de volta tem de fechar."""

    def test_period_total(self, db: Database, janela) -> None:
        inicio, fim = janela
        total, vendas = db.period_total(inicio, fim)
        partes = [db.period_total(inicio, fim, source_id=g) for g in GRUPOS]

        assert (total, vendas) == (6_000, 14)
        assert total == sum(robux for robux, _ in partes)
        assert vendas == sum(qtd for _, qtd in partes)

    def test_cada_grupo_tem_o_proprio_numero(self, db: Database, janela) -> None:
        """Não basta somar: os recortes precisam ser diferentes entre si."""
        inicio, fim = janela
        assert db.period_total(inicio, fim, source_id=42) == (4_000, 4)
        assert db.period_total(inicio, fim, source_id=77) == (2_000, 10)

    def test_sales_between(self, db: Database, janela) -> None:
        inicio, fim = janela
        todas = db.sales_between(inicio, fim)
        assert len(todas) == 14
        for grupo in GRUPOS:
            recorte = db.sales_between(inicio, fim, source_id=grupo)
            # Toda venda do recorte é daquele grupo — o filtro não vaza.
            assert {v.source_id for v in recorte} == {grupo}
        assert sum(
            len(db.sales_between(inicio, fim, source_id=g)) for g in GRUPOS
        ) == len(todas)

    def test_hourly_series(self, db: Database, janela) -> None:
        inicio, fim = janela
        soma_total = sum(r for _, r, _ in db.hourly_series(inicio, fim, TZ))
        soma_partes = sum(
            r
            for grupo in GRUPOS
            for _, r, _ in db.hourly_series(inicio, fim, TZ, source_id=grupo)
        )
        assert soma_total == soma_partes == 6_000

    def test_totals_by_type(self, db: Database, janela) -> None:
        """Os tipos também se separam: UGC é do 42, Camisa é do 77."""
        inicio, fim = janela
        tipos = {t: robux for t, robux, _ in db.totals_by_type(inicio, fim)}
        assert tipos == {"UGC": 4_000, "Camisa": 2_000}

        so42 = {t: robux for t, robux, _ in db.totals_by_type(inicio, fim, source_id=42)}
        assert so42 == {"UGC": 4_000}

    def test_top_items(self, db: Database, janela) -> None:
        inicio, fim = janela
        assert len(db.top_items(inicio, fim, limit=50)) == 14  # 14 itens distintos
        assert len(db.top_items(inicio, fim, limit=50, source_id=42)) == 4

    def test_daily_totals(self, db: Database, janela) -> None:
        soma_total = sum(r for _, r, _ in db.daily_totals(days=3, tz_name=TZ))
        soma_partes = sum(
            r
            for grupo in GRUPOS
            for _, r, _ in db.daily_totals(days=3, tz_name=TZ, source_id=grupo)
        )
        assert soma_total == soma_partes == 6_000

    def test_mapa_de_calor(self, db: Database, janela) -> None:
        inicio, fim = janela
        robux, _, _ = db.weekday_hour_matrix(inicio, fim, TZ)
        so42, _, _ = db.weekday_hour_matrix(inicio, fim, TZ, source_id=42)
        so77, _, _ = db.weekday_hour_matrix(inicio, fim, TZ, source_id=77)

        # Célula a célula: a matriz filtrada nunca pode ter mais que a inteira.
        for dia in range(7):
            for hora in range(24):
                assert robux[dia][hora] == so42[dia][hora] + so77[dia][hora]


class TestSaldos:
    def test_latest_balances_filtra(self, db: Database) -> None:
        assert len(db.latest_balances()) == 2
        assert [b.source_id for b in db.latest_balances(source_id=77)] == [77]
        assert db.latest_balances(source_id=77)[0].robux == 9_000

    def test_grupo_inexistente_devolve_vazio(self, db: Database) -> None:
        """Melhor uma lista vazia que o saldo errado de outro grupo."""
        assert db.latest_balances(source_id=999) == []

    def test_balance_series(self, db: Database, janela) -> None:
        inicio, fim = janela
        (_, todos, _), = db.balance_series(inicio, fim)
        (_, so42, _), = db.balance_series(inicio, fim, source_id=42)
        assert todos == 59_000
        assert so42 == 50_000


class TestFontesConhecidas:
    def test_lista_os_dois_grupos(self, db: Database) -> None:
        fontes = {f["source_id"]: f for f in db.known_sources()}
        assert set(fontes) == {42, 77}
        assert fontes[42]["source_name"] == "Silverloom"
        assert fontes[42]["account_label"] == "Conta 1"
        assert fontes[77]["vendas"] == 10

    def test_grupo_so_com_saldo_aparece(self, db: Database) -> None:
        """Um grupo recém-adicionado tem saldo antes de ter a primeira venda.

        Se ele não aparecesse no seletor, ficaria invisível justamente no
        período em que se quer conferir se está configurado certo.
        """
        db.record_balances(
            [
                BalanceSnapshot(
                    source_kind="Group", source_id=101, source_name="Grupo Novo",
                    robux=10, pending_robux=0, captured_utc=AGORA,
                    account_label="Conta 3",
                )
            ]
        )
        fontes = {f["source_id"]: f for f in db.known_sources()}
        assert 101 in fontes
        assert fontes[101]["source_name"] == "Grupo Novo"
        assert fontes[101]["vendas"] == 0


class TestVisaoPorGrupo:
    def test_participacao_soma_cem(self, db: Database, janela) -> None:
        inicio, fim = janela
        linhas = db.breakdown_by_source(inicio, fim)

        assert [l["source_id"] for l in linhas] == [42, 77]  # ordenado por robux
        assert sum(l["robux"] for l in linhas) == 6_000
        assert sum(l["share"] for l in linhas) == pytest.approx(100.0)
        assert linhas[0]["share"] == pytest.approx(4_000 / 6_000 * 100)

    def test_comparacao_com_periodo_anterior(self, db: Database, janela) -> None:
        """Um período anterior vazio não vira "caiu 100%", vira "sem base"."""
        inicio, fim = janela
        anterior = (inicio - timedelta(days=30), inicio)
        linhas = db.breakdown_by_source(inicio, fim, previous=anterior)

        assert all(l["anterior"] is None for l in linhas)
        assert all(l["variacao"] is None for l in linhas)

    def test_variacao_quando_ha_base(self, db: Database, janela) -> None:
        inicio, fim = janela
        # Uma venda antiga do grupo 42, para haver com o que comparar.
        db.upsert_sales(
            [venda("velha", AGORA - timedelta(days=10), grupo=42, robux=2_000,
                   item="Antigo")]
        )
        linhas = {
            l["source_id"]: l
            for l in db.breakdown_by_source(
                inicio, fim, previous=(AGORA - timedelta(days=12), inicio)
            )
        }
        assert linhas[42]["anterior"] == 2_000
        assert linhas[42]["variacao"] == pytest.approx(100.0)  # 2 000 -> 4 000
        assert linhas[77]["anterior"] is None


class TestHistoricoDiario:
    """O caso mais delicado: ``daily_stats`` não tem coluna de grupo."""

    def test_soma_dos_grupos_bate_com_o_total(self, db: Database) -> None:
        total = sum(
            robux for _, robux, _ in db.daily_totals(days=5, tz_name=TZ)
        )
        partes = sum(
            dia.robux
            for grupo in GRUPOS
            for dia in db.daily_history(
                days=5, source_id=grupo, tz_name=TZ, reset_time="21:00"
            )
        )
        assert partes == total == 6_000

    def test_respeita_o_horario_de_reinicio(self, db: Database) -> None:
        """Às 21:00 o dia vira: 20:30 e 22:30 do mesmo dia caem em dias diferentes.

        Este é o motivo de o caminho filtrado não poder usar ``date()`` do
        SQLite: nenhuma função de data sabe que o dia deste aplicativo começa
        às 21:00 de Brasília. Duas vendas separadas por duas horas, no mesmo
        dia do calendário, têm de acabar em linhas distintas do histórico.
        """
        dia_base = to_timezone(AGORA, TZ).replace(
            hour=0, minute=0, second=0, microsecond=0
        ) - timedelta(days=5)
        antes = dia_base.replace(hour=20, minute=30)   # ainda no dia que fecha
        depois = dia_base.replace(hour=22, minute=30)  # já no dia seguinte

        db.upsert_sales(
            [
                venda("cedo", antes, grupo=42, robux=111, item="Cedo"),
                venda("tarde", depois, grupo=42, robux=333, item="Tarde"),
            ]
        )
        historico = {
            dia.day: dia.robux
            for dia in db.daily_history(
                days=10, source_id=42, tz_name=TZ, reset_time="21:00"
            )
        }
        assert historico[dia_base.date()] == 111
        assert historico[(dia_base + timedelta(days=1)).date()] == 333

    def test_dia_em_curso_nao_conta_como_encerrado(self, db: Database) -> None:
        db.upsert_sales([venda("agora", AGORA, grupo=77, robux=99, item="Recente")])
        historico = db.daily_history(
            days=5, source_id=77, tz_name=TZ, reset_time="21:00"
        )
        assert historico[-1].is_closed is False

    def test_sem_filtro_le_a_tabela_agregada(self, db: Database, janela) -> None:
        """Sem grupo em foco o caminho antigo continua valendo, intacto."""
        inicio, fim = janela
        db.snapshot_day(inicio, fim, tz_name=TZ, close=True)
        historico = db.daily_history(days=5)
        assert len(historico) == 1
        assert historico[0].robux == 6_000
        assert historico[0].is_closed is True

    def test_campos_derivados(self, db: Database) -> None:
        """A linha reconstruída precisa das mesmas colunas que a tabela dá."""
        dia = db.daily_history(days=5, source_id=42, tz_name=TZ, reset_time="21:00")[-1]
        assert dia.robux == 4_000
        assert dia.sales_count == 4
        assert dia.unique_items == 4
        assert dia.best_sale == 1_000
        assert dia.top_type == "UGC"
        assert dia.average_sale == pytest.approx(1_000)

    def test_saldo_do_dia_e_o_que_havia_no_fim_dele(self, db: Database) -> None:
        """Nada de repetir o saldo de hoje em toda linha do passado.

        O saldo de um dia encerrado é a última leitura feita **até** o fim
        daquele dia. Se não houve leitura nenhuma (o aplicativo estava
        fechado), o campo fica vazio — mostrar o saldo de hoje ali daria a
        impressão de um histórico que nunca foi medido.
        """
        antigo = db.daily_history(
            days=5, source_id=42, tz_name=TZ, reset_time="21:00"
        )[-1]
        assert antigo.balance_end is None  # a única leitura é de agora

        # Uma venda de hoje cria a linha do dia em curso, que já alcança a leitura.
        db.upsert_sales([venda("hoje", AGORA, grupo=42, robux=10, item="Hoje")])
        atual = db.daily_history(
            days=5, source_id=42, tz_name=TZ, reset_time="21:00"
        )[-1]
        assert atual.is_closed is False
        assert atual.balance_end == 50_000
        assert atual.pending_end == 7_000


class TestTendencia:
    def test_trend_summary_filtrado(self, db: Database) -> None:
        inicio, fim = AGORA - timedelta(days=3), AGORA
        resumo = db.trend_summary(
            inicio, fim, source_id=42, tz_name=TZ, reset_time="21:00"
        )
        assert resumo.today.current == 4_000
        assert resumo.today.current_count == 4

        inteiro = db.trend_summary(inicio, fim)
        assert inteiro.today.current == 6_000


class TestFichaDoItem:
    def test_nome_repetido_em_dois_grupos_nao_se_mistura(self, db: Database) -> None:
        """Sem ``item_id``, a chave é o nome — e nomes se repetem entre grupos."""
        db.upsert_sales(
            [
                Sale(
                    transaction_id=f"dup{grupo}",
                    created_utc=AGORA - timedelta(hours=1),
                    item_name="Produto Sem ID",
                    item_type="Produto",
                    robux=500 if grupo == 42 else 800,
                    item_id=None,
                    source_id=grupo,
                    source_name=GRUPOS[grupo][0],
                    account_label=GRUPOS[grupo][1],
                )
                for grupo in GRUPOS
            ]
        )
        juntos = db.item_summary("Produto Sem ID", tz_name=TZ)
        assert juntos is not None and juntos["robux"] == 1_300

        so42 = db.item_summary("Produto Sem ID", tz_name=TZ, source_id=42)
        assert so42 is not None and so42["robux"] == 500
        assert so42["vendas"] == 1

    def test_item_de_outro_grupo_some(self, db: Database) -> None:
        assert db.item_summary("Chapéu 0", tz_name=TZ, source_id=77) is None


class TestPreferencia:
    def test_zero_significa_todos(self) -> None:
        s = AppSettings()
        assert s.focus_source_id == 0
        assert s.focus is None

    def test_valor_negativo_e_corrigido(self) -> None:
        """Um `-1` no arquivo viraria um filtro que nunca casa com nada."""
        s = AppSettings(focus_source_id=-5)
        s.validate()
        assert s.focus_source_id == 0

    def test_sobrevive_ao_salvar_e_reabrir(self, tmp_path: Path) -> None:
        caminho = tmp_path / "config.json"
        manager = SettingsManager(caminho)
        manager.settings.focus_source_id = 77
        manager.save()

        # Um objeto novo, lendo do disco: é o que acontece ao reabrir o app.
        assert SettingsManager(caminho).settings.focus == 77


class TestSeletor:
    """O rótulo de cada entrada do menu — a ponte entre texto e ``source_id``."""

    def test_rotulos_repetidos_ganham_o_numero(self, db: Database) -> None:
        """Dois grupos com nome e conta idênticos não podem virar um só.

        O menu devolve o **texto** escolhido, e a interface converte esse texto
        de volta em ``source_id`` procurando na lista. Com dois rótulos iguais,
        a busca acharia sempre o primeiro — clicar no segundo grupo filtraria
        pelo primeiro, silenciosamente.
        """
        db.upsert_sales(
            [
                Sale(
                    transaction_id=f"gemeo{grupo}",
                    created_utc=AGORA - timedelta(hours=1),
                    item_name="X",
                    item_type="UGC",
                    robux=10,
                    item_id=1,
                    source_id=grupo,
                    source_name="Mesmo Nome",
                    account_label="Mesma Conta",
                )
                for grupo in (301, 302)
            ]
        )
        rotulos: list[str] = []
        for fonte in db.known_sources():
            nome = str(fonte["source_name"])
            conta = str(fonte["account_label"])
            rotulo = f"{nome} · {conta}" if conta and conta != nome else nome
            if rotulo in rotulos:
                rotulo = f"{rotulo} (#{fonte['source_id']})"
            rotulos.append(rotulo)

        assert len(rotulos) == len(set(rotulos)), rotulos
