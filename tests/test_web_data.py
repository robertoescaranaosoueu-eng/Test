"""Testes do pacote publicado — o que o navegador recebe para calcular tudo.

A regra que estes testes protegem é uma só: **o pacote leva dados, não
conclusões**. Um número já somado no servidor é um número que o navegador não
consegue recortar de outro jeito — e o painel publicado é um arquivo estático,
sem servidor para pedir a versão diferente.

Na prática isso quer dizer três coisas, e cada uma tem um teste aqui:

* as vendas vão **venda a venda**, para qualquer período poder ser recalculado;
* nada vem com moeda aplicada, para trocar de moeda no celular valer para o
  histórico inteiro;
* nada é duplicado por grupo — cada linha carrega o grupo de onde veio, e o
  navegador filtra.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.database import Database
from app.models import BalanceSnapshot, Sale
from app.settings import AppSettings
from app.utils import now_utc
from app.web_data import VERSAO_DO_PACOTE, agrupador, build_payload

AGORA = now_utc()
GRUPOS = {42: ("Silverloom", "Conta 1"), 77: ("Studio Norte", "Conta 2")}


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.money_currency = "BRL"
    config.usd_to_brl = 5.0
    config.daily_goal_robux = 20_000
    return config


@pytest.fixture()
def db(tmp_path: Path, settings: AppSettings):
    """Dois grupos, vendas dentro e fora da janela, e saldos."""
    database = Database(tmp_path / "pacote.db")
    inicio, fim = settings.current_window()

    def instante(passo: int):
        # Ancorado no fim da janela: logo depois do reinício das 21:00 ela tem
        # poucos minutos, e uma venda "início + N min" cairia no futuro.
        return max(inicio, fim - timedelta(seconds=60 - 10 * passo))

    vendas = []
    for k, (grupo, (nome, conta)) in enumerate(GRUPOS.items()):
        for i in range(3):
            vendas.append(
                Sale(
                    transaction_id=f"g{grupo}-{i}",
                    created_utc=instante(i),
                    item_name=f"Item {grupo}-{i}",
                    item_type="UGC" if i % 2 else "Game Pass",
                    robux=100 * (i + 1) * (2 if grupo == 42 else 1),
                    item_id=grupo * 10 + i,
                    item_url=f"https://www.roblox.com/catalog/{grupo * 10 + i}",
                    source_id=grupo,
                    source_name=nome,
                    account_label=conta,
                )
            )
    database.upsert_sales(vendas)
    database.record_balances(
        [
            BalanceSnapshot(
                source_kind="Group", source_id=42, source_name="Silverloom",
                robux=118_430, pending_robux=64_096, captured_utc=AGORA,
                account_label="Conta 1",
            ),
            BalanceSnapshot(
                source_kind="Group", source_id=77, source_name="Studio Norte",
                robux=41_205, pending_robux=12_740, captured_utc=AGORA,
                account_label="Conta 2",
            ),
        ]
    )
    yield database
    database.close()


class TestFormato:
    def test_versao_marcada(self, settings, db) -> None:
        """A página recusa versão desconhecida em vez de desenhar errado."""
        assert build_payload(settings, db)["versao"] == VERSAO_DO_PACOTE

    def test_vendas_sao_colunares(self, settings, db) -> None:
        """Listas de números, não objetos com chave repetida em cada linha.

        Num grupo grande as chaves repetidas pesam mais que os dados. É a
        diferença entre um painel que abre no 4G e um que não abre.
        """
        pacote = build_payload(settings, db)
        for linha in pacote["vendas"]["linhas"]:
            assert isinstance(linha, list) and len(linha) == 5
            assert all(isinstance(campo, int) for campo in linha)

    def test_soma_das_vendas_bate_com_o_banco(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        inicio, fim = settings.current_window()
        esperado, _ = db.period_total(inicio, fim)
        janela = [
            linha for linha in pacote["vendas"]["linhas"]
            if inicio.timestamp() <= linha[0] <= fim.timestamp()
        ]
        assert sum(linha[1] for linha in janela) == esperado


class TestNadaPronto:
    """O pacote não pode trazer decisão de exibição embutida."""

    def test_sem_dinheiro_formatado(self, settings, db) -> None:
        texto = json.dumps(build_payload(settings, db), default=str)
        for marca in ("R$", "US$"):
            assert marca not in texto

    def test_sem_percentual_calculado(self, settings, db) -> None:
        """Participação e variação são recorte — dependem do filtro do momento."""
        pacote = build_payload(settings, db)
        assert "share" not in json.dumps(pacote)
        assert "variacao" not in json.dumps(pacote)

    def test_config_e_sugestao(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        assert pacote["config"]["meta"] == 20_000
        assert pacote["config"]["moeda"] == "BRL"
        assert pacote["config"]["devex_usd_por_100k"] > 0


class TestUmPacoteSoParaTodosOsGrupos:
    """Nada é duplicado por grupo: cada linha diz de onde veio."""

    def test_nao_existe_bloco_por_grupo(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        assert "escopos" not in pacote, "duplicar por grupo dobra o arquivo à toa"

    def test_cada_venda_carrega_o_grupo(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        vistos = {linha[2] for linha in pacote["vendas"]["linhas"]}
        assert vistos == set(GRUPOS)

    def test_dias_e_mapa_vem_por_grupo(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        assert {linha[1] for linha in pacote["dias"]} == set(GRUPOS)
        assert set(pacote["mapa"]) == {str(g) for g in GRUPOS}

    def test_somar_os_grupos_da_o_total(self, settings, db) -> None:
        """A propriedade que faz o filtro no navegador ser confiável."""
        pacote = build_payload(settings, db)
        inicio, fim = settings.current_window()
        total, _ = db.period_total(inicio, fim)
        por_grupo = {}
        for linha in pacote["vendas"]["linhas"]:
            if inicio.timestamp() <= linha[0] <= fim.timestamp():
                por_grupo[linha[2]] = por_grupo.get(linha[2], 0) + linha[1]
        assert sum(por_grupo.values()) == total


class TestDicionarioDeItens:
    def test_item_com_id_zero_nao_duplica(self, tmp_path: Path, settings) -> None:
        """`item_id = 0` é falso em Python, e o SQL usa `IS NULL`.

        Confundir os dois criava duas entradas para o mesmo produto — uma vinda
        das vendas, outra do ranking — e a ficha mostrava metade das vendas.
        """
        base = Database(tmp_path / "zero.db")
        try:
            inicio, fim = settings.current_window()
            base.upsert_sales(
                [
                    Sale(
                        transaction_id=f"z{i}",
                        created_utc=max(inicio, fim - timedelta(seconds=30 - 5 * i)),
                        item_name="Produto Zero",
                        item_type="UGC",
                        robux=100,
                        item_id=0,
                        source_id=42,
                        source_name="Grupo",
                    )
                    for i in range(3)
                ]
            )
            pacote = build_payload(settings, base)
            nomes = [item[0] for item in pacote["itens"]]
            assert nomes.count("Produto Zero") == 1
        finally:
            base.close()

    def test_agrupador_segue_a_regra_do_sql(self) -> None:
        assert agrupador(0, "Nome") == "0"
        assert agrupador(77, "Nome") == "77"
        assert agrupador(None, "Nome") == "Nome"

    def test_indices_apontam_para_itens_reais(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        for linha in pacote["vendas"]["linhas"]:
            assert 0 <= linha[3] < len(pacote["itens"])
        for linha in pacote["ranking"]:
            assert 0 <= linha[0] < len(pacote["itens"])


class TestLimites:
    def test_truncamento_e_anunciado(self, settings, db, monkeypatch) -> None:
        import app.web_data as wd

        monkeypatch.setattr(wd, "_TETO_DE_VENDAS", 2)
        pacote = build_payload(settings, db)
        assert pacote["vendas"]["truncado"] is True
        assert pacote["vendas"]["total_no_periodo"] == 6
        assert len(pacote["vendas"]["linhas"]) == 2

    def test_sem_truncamento_diz_que_esta_completo(self, settings, db) -> None:
        pacote = build_payload(settings, db)
        assert pacote["vendas"]["truncado"] is False

    def test_limites_vao_declarados(self, settings, db) -> None:
        """A página precisa deles para dizer na tela o que é resumo."""
        limites = build_payload(settings, db)["limites"]
        for chave in ("dias_detalhados", "dias_de_historico", "semanas_do_mapa"):
            assert limites[chave] > 0


class TestTamanho:
    def test_o_pacote_cabe_no_celular(self, tmp_path: Path, settings) -> None:
        """Um dia grande de verdade não pode gerar um arquivo impraticável.

        3.000 vendas/dia é o volume real do usuário. O teste falha se alguma
        mudança futura (um campo a mais por venda, um bloco duplicado por
        grupo) fizer o pacote sair da faixa em que ele abre rápido no 4G.
        """
        import zlib

        base = Database(tmp_path / "grande.db")
        try:
            inicio, fim = settings.current_window()
            passo = (fim - inicio) / 3200
            base.upsert_sales(
                [
                    Sale(
                        transaction_id=f"b{i}",
                        created_utc=inicio + passo * i,
                        item_name=f"Item {i % 40}",
                        item_type="UGC",
                        robux=200 + (i % 300),
                        item_id=i % 40,
                        source_id=42 if i % 3 else 77,
                        source_name="Grupo",
                    )
                    for i in range(3200)
                ]
            )
            pacote = build_payload(settings, base)
            cru = json.dumps(pacote, separators=(",", ":"), default=str).encode()
            comprimido = zlib.compress(cru, 9)

            assert len(pacote["vendas"]["linhas"]) == 3200
            # Comprimido é o que trafega de verdade (o pacote é comprimido
            # antes de ser cifrado). 400 KB é um teto folgado: na prática fica
            # bem abaixo, e o teste existe para pegar uma regressão grosseira.
            assert len(comprimido) < 400_000, f"{len(comprimido)} bytes comprimidos"
            assert len(comprimido) < len(cru) / 2, "a compressão deixou de valer"
        finally:
            base.close()


class TestBancoVazio:
    def test_nao_quebra(self, tmp_path: Path, settings) -> None:
        vazio = Database(tmp_path / "vazio.db")
        try:
            pacote = build_payload(settings, vazio)
            assert pacote["versao"] == VERSAO_DO_PACOTE
            assert pacote["vendas"]["linhas"] == []
            assert pacote["grupos"] == []
            assert pacote["mapa"] == {}
        finally:
            vazio.close()
