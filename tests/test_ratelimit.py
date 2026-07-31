"""Testes do caso "grupo que rende muito": rate limit no meio da varredura.

O problema que estes testes travam
----------------------------------
Um grupo grande tem dezenas de páginas de vendas na janela. O Roblox corta por
rate limit no meio da paginação — e, na versão antiga, tudo que já tinha sido
baixado até ali ia para o lixo junto com a exceção. O efeito na tela era
exatamente o que o usuário descreveu: "fica dizendo que deu ratelimited, mas
nunca carrega o total".

Pior que perder uma coleta: a coleta seguinte recomeçava do zero, batia no
mesmo limite mais ou menos na mesma página, e descartava tudo de novo. Nenhuma
quantidade de tentativas resolvia — o grupo simplesmente nunca era lido.

O que é verificado aqui, então, não é "trata 429". É que **o trabalho se
acumula**: cada coleta preserva o que leu, guarda onde parou, e a próxima
continua dali. A propriedade que importa é a convergência — depois de N
atualizações o grupo está inteiro no banco, mesmo que nenhuma delas sozinha
tenha conseguido percorrê-lo.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from app.exceptions import RateLimitError
from app.models import TransactionTarget
from app.scraper import RobloxEconomyClient, SalesCollector
from app.settings import AccountConfig, AppSettings
from app.utils import RateLimiter, now_utc

AGORA = now_utc()
GRUPO = TransactionTarget(
    kind="Group", target_id=42, name="Grupo Grande",
    account_id="conta1", account_label="Conta 1",
)

#: Tamanho do cenário: 8 páginas de 5 vendas dentro da janela.
PAGINAS = 8
POR_PAGINA = 5
TOTAL = PAGINAS * POR_PAGINA


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.page_size = 10
    config.min_request_interval = 0.0  # os testes não devem dormir
    config.enrich_asset_types = False
    config.use_playwright_fallback = False
    config.accounts = [
        AccountConfig(
            account_id="conta1", label="Conta 1", cookie="_|WARNING:x|abc",
            group_ids=[42], group_names={"42": "Grupo Grande"},
        )
    ]
    config.validate()
    return config


@pytest.fixture()
def janela(settings: AppSettings):
    return settings.current_window()


def _transacao(indice: int, quando) -> dict[str, Any]:
    return {
        "id": 100_000 + indice,
        "created": quando.isoformat().replace("+00:00", "Z"),
        "isPending": False,
        "agent": {"id": 7, "type": "User", "name": "Comprador"},
        "details": {"id": 500 + indice, "name": f"Item {indice}", "type": "GamePass"},
        "currency": {"amount": 50, "type": "Robux"},
    }


class RobloxComLimite:
    """API falsa com um orçamento de requisições que se renova por coleta.

    É o comportamento real do rate limit do Roblox: um teto de chamadas numa
    janela de tempo, que volta a valer quando a janela vira. Aqui a janela é
    controlada pelo teste, chamando :meth:`nova_coleta`.
    """

    def __init__(self, inicio, fim, *, orcamento: int, paginas: int = PAGINAS) -> None:
        self.orcamento = orcamento
        self.restante = orcamento
        self.paginas = paginas
        self.chamadas_de_transacao = 0
        self.chamadas_de_saldo = 0
        self.ordem: list[str] = []
        # Todas as vendas cabem na janela: assim "faltou alguma?" tem resposta
        # objetiva, sem depender da hora em que a suíte roda.
        passo = (fim - inicio) * 0.9 / (paginas * POR_PAGINA)
        self._quando = [fim - passo * i for i in range(paginas * POR_PAGINA)]

    def nova_coleta(self) -> None:
        self.restante = self.orcamento

    def economy_get(self, path: str, params: dict[str, Any] | None = None, **_: Any) -> dict:
        if "/transactions" in path and "transaction-totals" not in path:
            self.ordem.append("transacao")
            self.chamadas_de_transacao += 1
            if self.restante <= 0:
                raise RateLimitError(retry_after=0.0)
            self.restante -= 1
            cursor = (params or {}).get("cursor")
            pagina = 0 if cursor is None else int(str(cursor).lstrip("p"))
            base = pagina * POR_PAGINA
            return {
                "data": [
                    _transacao(base + k, self._quando[base + k]) for k in range(POR_PAGINA)
                ],
                "nextPageCursor": f"p{pagina + 1}" if pagina + 1 < self.paginas else None,
            }
        if "/currency" in path:
            self.ordem.append("saldo")
            self.chamadas_de_saldo += 1
            if self.restante <= 0:
                raise RateLimitError(retry_after=0.0)
            self.restante -= 1
            return {"robux": 118_430}
        if "/revenue/summary/" in path or "transaction-totals" in path:
            self.ordem.append("pendente")
            if self.restante <= 0:
                raise RateLimitError(retry_after=0.0)
            self.restante -= 1
            return {"pendingRobux": 64_096}
        return {}


class TestVarreduraParcial:
    """A correção central: o que já foi baixado não pode ser jogado fora."""

    def test_preserva_as_paginas_lidas_antes_do_429(self, settings, janela) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=3)
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)

        # 3 páginas passaram, a 4ª levou 429. As 15 vendas das três primeiras
        # têm de voltar — antes, esta chamada levantava exceção e devolvia zero.
        assert len(scan.sales) == 3 * POR_PAGINA
        assert scan.complete is False
        assert scan.reason, "a varredura parcial precisa dizer por que parou"

    def test_diz_de_onde_continuar(self, settings, janela) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=3)
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)

        # Leu p0, p1, p2 e morreu pedindo p3: é de p3 que a próxima continua.
        assert scan.resume_cursor == "p3"

    def test_avanca_o_cursor_incremental_mesmo_incompleta(self, settings, janela) -> None:
        """Sem isso, a passada do topo repagina tudo de novo toda vez.

        O trecho do topo até onde a varredura parou é contíguo — já foi lido.
        Guardar a transação mais nova deixa a próxima coleta parar na primeira
        página, e o esforço fica todo no atraso, que é onde ele é útil.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=2)
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)
        assert scan.newest_id == "100000", "a transação mais nova da primeira página"

    def test_varredura_completa_nao_deixa_atraso(self, settings, janela) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=99)
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)
        assert len(scan.sales) == TOTAL
        assert scan.complete is True
        assert scan.resume_cursor is None


class TestConvergencia:
    """A propriedade que importa: o atraso encolhe até acabar."""

    def test_coletas_sucessivas_completam_o_grupo(self, settings, janela) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=3)
        cliente = RobloxEconomyClient(api, settings)

        no_banco: set[str] = set()
        cursor: str | None = None
        atraso: str | None = None
        rodadas = 0

        for rodadas in range(1, 11):
            api.nova_coleta()
            scan = cliente.fetch_sales(
                GRUPO, since=inicio, until=fim, stop_at_id=cursor, resume_cursor=atraso
            )
            no_banco.update(v.transaction_id for v in scan.sales)
            cursor = scan.newest_id or cursor
            atraso = scan.resume_cursor
            if scan.complete:
                break

        assert atraso is None, "o atraso precisa acabar, não ficar rolando para sempre"
        assert len(no_banco) == TOTAL, f"faltaram vendas depois de {rodadas} coletas"
        assert rodadas <= 5, "cada coleta tem de avançar um pedaço decente do atraso"

    def test_cada_coleta_avanca(self, settings, janela) -> None:
        """Nenhuma rodada pode ficar de mãos abanando enquanto há atraso.

        É a diferença entre "vai demorar" e "nunca termina" — e era exatamente
        aqui que a versão antiga travava, relendo as mesmas páginas até o 429.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=3)
        cliente = RobloxEconomyClient(api, settings)

        no_banco: set[str] = set()
        cursor = atraso = None
        for _ in range(4):
            api.nova_coleta()
            antes = len(no_banco)
            scan = cliente.fetch_sales(
                GRUPO, since=inicio, until=fim, stop_at_id=cursor, resume_cursor=atraso
            )
            no_banco.update(v.transaction_id for v in scan.sales)
            cursor = scan.newest_id or cursor
            atraso = scan.resume_cursor
            assert len(no_banco) > antes, "coleta sem progresso nenhum"
            if scan.complete:
                break

    def test_nao_abre_um_segundo_buraco(self, settings, janela) -> None:
        """Se a passada do topo falhar **com** atraso pendente, nada muda.

        Um único cursor não consegue representar dois trechos faltando. Em vez
        de perder silenciosamente o pedaço do meio, a coleta prefere não avançar
        e refazer a mesma passada na próxima vez.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=0)  # nem a primeira página
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(
            GRUPO, since=inicio, until=fim, stop_at_id="100000", resume_cursor="p4"
        )
        assert scan.newest_id == "100000", "o cursor antigo tem de ser preservado"
        assert scan.resume_cursor == "p4", "o atraso antigo tem de ser preservado"
        assert scan.complete is False


class TestOrdemDaColeta:
    def test_saldo_vem_antes_das_transacoes(self, settings, janela, monkeypatch) -> None:
        """Duas requisições baratas não podem ficar reféns de dezenas de caras.

        O saldo é o número mais visível da tela. Consultá-lo depois da
        paginação significava perdê-lo sempre que o grupo era grande — o
        orçamento de rate limit já tinha acabado quando chegava a vez dele.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=99)
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        coletor.collect()

        assert api.ordem, "nenhuma requisição foi feita"
        assert api.ordem[0] == "saldo", f"a primeira foi {api.ordem[0]}"

    def test_saldo_sobrevive_ao_limite_nas_transacoes(
        self, settings, janela, monkeypatch
    ) -> None:
        inicio, fim = janela
        # Orçamento para saldo + pendente + duas páginas, e nada mais.
        api = RobloxComLimite(inicio, fim, orcamento=4)
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        resultado = coletor.collect()

        assert resultado.total_balance == 118_430, "o saldo tem de aparecer mesmo assim"
        assert resultado.total_pending == 64_096
        assert resultado.sales, "as páginas que couberam também têm de vir"


class TestResultadoDaColeta:
    def test_coleta_devolve_o_atraso(self, settings, janela, monkeypatch) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=4)
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        resultado = coletor.collect()

        assert resultado.backlog, "o ponto de retomada tem de chegar a quem grava"
        assert resultado.incomplete_targets == 1

    def test_aviso_diz_quanto_veio_e_o_que_acontece(
        self, settings, janela, monkeypatch
    ) -> None:
        """'Rate limit' sozinho faz o usuário ficar clicando em Atualizar.

        O que piora exatamente o problema. O aviso precisa dizer que veio dado,
        que está incompleto, e que o aplicativo continua sozinho.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=4)
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        resultado = coletor.collect()
        aviso = " ".join(resultado.warnings)

        assert "venda(s) lidas" in aviso
        assert "próxima atualização" in aviso

    def test_varredura_completa_nao_apaga_o_atraso(
        self, settings, janela, monkeypatch
    ) -> None:
        """A varredura periódica ignora os cursores — e ia zerar o progresso.

        Num grupo grande ela é o pior momento possível para recomeçar do zero:
        é justamente o que estoura o limite. Havendo atraso pendente, ela fica
        para depois.
        """
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=99)
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        resultado = coletor.collect(
            cursors={"Group:42": "100000"},
            backlog={"Group:42": "p5"},
            force_full=True,
        )
        # Com os cursores respeitados, a passada do topo para na 1ª página e o
        # esforço vai para o atraso — que é o que precisa ser drenado.
        assert resultado.backlog == {}, "o atraso deveria ter sido resolvido"
        assert api.chamadas_de_transacao <= PAGINAS


class TestRitmoAdaptativo:
    """O limitador tem de aprender com o 429, não repetir o mesmo ritmo."""

    def test_o_intervalo_dobra_a_cada_freada(self) -> None:
        limitador = RateLimiter(0.5)
        assert limitador.interval == 0.5

        limitador.penalize(0.0)
        assert limitador.interval == 1.0
        limitador.penalize(0.0)
        assert limitador.interval == 2.0

    def test_o_intervalo_tem_teto(self) -> None:
        """Lento demais é o mesmo que travado: o limite de páginas chegaria antes."""
        limitador = RateLimiter(1.0)
        for _ in range(20):
            limitador.penalize(0.0)
        assert limitador.interval <= 6.0

    def test_reset_volta_ao_ritmo_configurado(self) -> None:
        limitador = RateLimiter(0.25)
        limitador.penalize(0.0)
        limitador.penalize(0.0)
        assert limitador.interval > 0.25

        limitador.reset()
        assert limitador.interval == 0.25
        assert limitador.brakes == 0

    def test_conta_as_freadas(self) -> None:
        limitador = RateLimiter(0.1)
        for _ in range(3):
            limitador.penalize(0.0)
        assert limitador.brakes == 3

    def test_intervalo_nunca_fica_abaixo_do_piso(self) -> None:
        limitador = RateLimiter(0.4)
        limitador.penalize(0.0)
        for _ in range(10):
            limitador.reset()
        assert limitador.interval == 0.4


class TestOrcamentoDePaginas:
    """A primeira coleta de um grupo grande não pode virar rajada."""

    def test_nao_varre_tudo_de_uma_vez(self, settings, janela, monkeypatch) -> None:
        """40 páginas em rajada é a receita do rate limit — mesmo sem 429.

        Este teste roda com a API **sem limite nenhum**: mesmo assim a coleta
        tem de se conter. É a diferença entre reagir ao 429 e evitá-lo.
        """
        import app.scraper as scraper

        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=999, paginas=40)
        settings.max_pages = 40
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)

        assert api.chamadas_de_transacao <= scraper._PAGINAS_POR_COLETA
        assert scan.complete is False, "o resto fica para a próxima coleta"
        assert scan.resume_cursor, "e o ponto de retomada tem de estar guardado"

    def test_grupo_pequeno_termina_na_primeira(self, settings, janela) -> None:
        """Quem cabe no orçamento não sente nada: continua terminando de uma vez."""
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=999, paginas=3)
        cliente = RobloxEconomyClient(api, settings)

        scan = cliente.fetch_sales(GRUPO, since=inicio, until=fim)

        assert scan.complete is True
        assert scan.resume_cursor is None
        assert len(scan.sales) == 3 * POR_PAGINA

    def test_as_duas_passadas_dividem_o_mesmo_orcamento(
        self, settings, janela, monkeypatch
    ) -> None:
        """O Roblox limita requisições, não passadas.

        Poupar na varredura do topo para estourar na do atraso daria no mesmo —
        por isso o orçamento é um só, compartilhado.
        """
        import app.scraper as scraper

        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=999, paginas=40)
        settings.max_pages = 40
        cliente = RobloxEconomyClient(api, settings)

        cliente.fetch_sales(
            GRUPO, since=inicio, until=fim, stop_at_id="inexistente", resume_cursor="p20"
        )
        assert api.chamadas_de_transacao <= scraper._PAGINAS_POR_COLETA


class TestRecuperacaoDePeriodoFechado:
    """A recuperação da abertura não pode ser fatiada como as coletas."""

    def test_backfill_usa_o_orcamento_cheio(self, settings, janela, monkeypatch) -> None:
        """Ela roda uma vez só, e não tem "próxima coleta" para continuar.

        Fatiar aqui deixaria um buraco permanente justamente no período em que
        o aplicativo esteve fechado — que é a única coisa que a recuperação
        existe para preencher.
        """
        import app.scraper as scraper

        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=999, paginas=30)
        settings.max_pages = 30
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        vendas, _ = coletor.backfill(inicio, fim)

        assert api.chamadas_de_transacao > scraper._PAGINAS_POR_COLETA
        assert len(vendas) == 30 * POR_PAGINA

    def test_backfill_tambem_preserva_o_parcial(self, settings, janela, monkeypatch) -> None:
        inicio, fim = janela
        api = RobloxComLimite(inicio, fim, orcamento=4, paginas=30)
        settings.max_pages = 30
        coletor = SalesCollector(settings)
        cliente = RobloxEconomyClient(api, settings)
        monkeypatch.setattr(coletor, "client_for", lambda conta: cliente)

        vendas, avisos = coletor.backfill(inicio, fim)

        assert vendas, "o que deu tempo de ler tem de voltar"
        assert any("próxima atualização" in a for a in avisos)
