"""O pacote de dados que o navegador recebe — e do qual ele calcula tudo.

Por que os dados vão crus, e não prontos
----------------------------------------
A primeira versão do painel web mandava números já calculados: o total de hoje,
a série por hora, os 25 últimos itens. Funcionava para *olhar*, e travava para
qualquer outra coisa — trocar a moeda, mudar a meta, ver o ranking de 7 dias ou
abrir a ficha de um item exigia um servidor do outro lado para recalcular.

E não há servidor do outro lado. O painel publicado é um arquivo estático no
GitHub Pages: ele existe justamente para funcionar com o computador desligado.

A saída é inverter a divisão de trabalho — **mandar os dados e calcular no
navegador**. O celular tem processador de sobra para somar alguns milhares de
vendas, e a partir do momento em que ele tem as vendas, ele tem tudo: qualquer
período, qualquer recorte, qualquer moeda, sem uma requisição a mais.

Um pacote, não um por grupo
---------------------------
Cada venda carrega o grupo de onde veio. Não existe uma cópia do pacote por
grupo: o navegador filtra e soma. Com dois grupos isso é a diferença entre um
arquivo e três — e o número de grupos pode crescer sem o arquivo crescer junto.

Formato colunar
---------------
As vendas vão como listas de números, não como objetos::

    {"criado": "2026-07-30T18:22:11Z", "robux": 450, "item_nome": "Chapéu"}
    [1785...,  450, 42, 17, 0]

Os nomes das chaves repetidos milhares de vezes chegam a pesar mais que os
dados. Com o formato colunar e um dicionário de itens à parte, o mesmo conteúdo
ocupa cerca de um quinto — e num grupo que faz milhares de vendas por dia essa
diferença é o que separa um painel que abre no 4G de um que não abre.

Honestidade sobre o que foi cortado
-----------------------------------
Um grupo muito grande não cabe inteiro. Quando algo é resumido ou truncado, o
pacote **diz** (:data:`~app.web_data.build_payload` preenche ``limites``), e a
página mostra isso na tela. Um número menor sem aviso é pior que nenhum número.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Final

from .models import SaleStats
from .utils import UTC, now_utc, to_timezone

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = ["build_payload", "VERSAO_DO_PACOTE"]

_LOGGER = logging.getLogger(__name__)

#: Versão do formato. A página recusa um pacote de versão desconhecida em vez
#: de desenhar números errados a partir de campos que mudaram de significado.
VERSAO_DO_PACOTE: Final[int] = 2

#: Vendas detalhadas: quantos dias para trás vão venda a venda. Dois dias
#: cobrem o período atual e o anterior inteiro, que é o que as comparações
#: ("hoje vs. ontem até esta hora") precisam ler linha a linha.
_DIAS_DETALHADOS: Final[int] = 2

#: Teto absoluto de vendas detalhadas. Num grupo de 3.000 vendas/dia os dois
#: dias dão ~6.000 linhas; o teto existe para o caso extremo, e quando é
#: atingido a página avisa em vez de mostrar um total menor em silêncio.
_TETO_DE_VENDAS: Final[int] = 20_000

#: Histórico resumido: um registro por dia por grupo.
_DIAS_DE_HISTORICO: Final[int] = 90

#: Semanas do mapa de calor. Múltiplo de 7 para todo dia da semana aparecer o
#: mesmo número de vezes (senão a média de segunda não é comparável à de terça).
_SEMANAS_DO_MAPA: Final[int] = 12

#: Itens no ranking longo, por grupo.
_ITENS_DO_RANKING: Final[int] = 60

#: Pontos da evolução do saldo (agrupados por hora).
_DIAS_DE_SALDO: Final[int] = 30

#: Coletas no histórico.
_COLETAS: Final[int] = 60


def build_payload(settings: "AppSettings", database: "Database") -> dict[str, Any]:
    """Monta o pacote completo, numa passagem só de leitura pelo banco.

    Tudo que a página sabe desenhar sai daqui. Se um número aparece no
    aplicativo de mesa e não aparece no navegador, é porque falta um campo
    nesta função — não porque a página não dá conta.
    """
    tz = settings.timezone
    incluir = settings.include_pending
    inicio, fim = settings.current_window()
    agora = now_utc()

    catalogo = _Catalogo()
    vendas, truncado, total_no_periodo = _vendas_detalhadas(
        database, settings, catalogo, incluir=incluir
    )

    return {
        "versao": VERSAO_DO_PACOTE,
        "gerado_em": agora.isoformat(),
        "fuso": tz,
        "config": _config(settings),
        "periodo": {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "descricao": settings.window_description,
            "segundos_ate_reiniciar": _ate_reiniciar(settings),
        },
        "grupos": _grupos(database),
        "itens": catalogo.tabela(),
        "vendas": {
            "desde": int((agora - timedelta(days=_DIAS_DETALHADOS)).timestamp()),
            "campos": ["t", "robux", "grupo", "item", "pendente"],
            "linhas": vendas,
            "truncado": truncado,
            "teto": _TETO_DE_VENDAS,
            "total_no_periodo": total_no_periodo,
        },
        "dias": _dias_por_grupo(database, settings, incluir=incluir),
        "mapa": _mapa_de_calor(database, settings, incluir=incluir),
        "ranking": _ranking(database, settings, catalogo, incluir=incluir),
        "saldos": _saldos(database),
        "saldo_serie": _serie_de_saldo(database, agora),
        "parados": _parados(database, settings, incluir=incluir),
        "coletas": _coletas(database),
        "limites": {
            "dias_detalhados": _DIAS_DETALHADOS,
            "dias_de_historico": _DIAS_DE_HISTORICO,
            "semanas_do_mapa": _SEMANAS_DO_MAPA,
            "itens_do_ranking": _ITENS_DO_RANKING,
            "dias_de_saldo": _DIAS_DE_SALDO,
        },
    }


# ---------------------------------------------------------------------------
# Dicionário de itens
# ---------------------------------------------------------------------------


def agrupador(item_id: int | None, item_name: str) -> str:
    """A chave que identifica um item — a **mesma** que o banco usa.

    O SQL agrupa por ``COALESCE(CAST(item_id AS TEXT), item_name)``, ou seja:
    cai para o nome só quando o id é **nulo**. Escrever isso em Python como
    ``str(item_id) if item_id else item_name`` parece equivalente e não é —
    ``item_id = 0`` é falso em Python, e aquele item ganharia duas chaves
    diferentes: uma vinda das vendas e outra vinda do ranking.

    O sintoma seria discreto e feio: o mesmo produto aparecendo duas vezes no
    dicionário, com a ficha do item mostrando metade das vendas de cada vez.
    """
    return item_name if item_id is None else str(item_id)


class _Catalogo:
    """Tabela de itens única, referenciada por índice pelas vendas.

    O nome de um item se repete em cada venda dele. Num grupo grande, "Chapéu
    Dourado Raro" pode aparecer mil vezes no mesmo arquivo. Guardar o texto uma
    vez e repetir só o índice é o que mantém o pacote pequeno o bastante para
    abrir no celular.
    """

    __slots__ = ("_indices", "_linhas")

    def __init__(self) -> None:
        self._indices: dict[str, int] = {}
        self._linhas: list[list[Any]] = []

    def indice(
        self,
        chave: str,
        nome: str,
        tipo: str,
        item_id: int | None,
        url: str | None,
    ) -> int:
        """Índice de um item, cadastrando-o na primeira vez que aparece.

        Reencontrando um item já cadastrado, completa o que estiver faltando:
        o ranking chega sem ``item_id`` e as vendas chegam sem nada além do que
        a venda carrega, e a linha final precisa do melhor dos dois.
        """
        existente = self._indices.get(chave)
        if existente is not None:
            linha = self._linhas[existente]
            if linha[2] is None and item_id is not None:
                linha[2] = item_id
            if not linha[3] and url:
                linha[3] = url
            return existente
        indice = len(self._linhas)
        self._indices[chave] = indice
        self._linhas.append([nome, tipo, item_id, url or "", chave])
        return indice

    def tabela(self) -> list[list[Any]]:
        """``[[nome, tipo, item_id, url, chave]]`` na ordem dos índices."""
        return self._linhas


# ---------------------------------------------------------------------------
# Blocos
# ---------------------------------------------------------------------------


def _config(settings: "AppSettings") -> dict[str, Any]:
    """Os padrões da coleta, que o navegador pode sobrescrever localmente.

    Separar "o que a coleta usou" de "como você quer ver" é o que permite mudar
    moeda, meta ou taxa do DevEx no celular sem tocar em nada no servidor: são
    decisões de exibição, e a página as aplica sobre os Robux crus.

    O que **não** dá para mudar daqui é o que muda a coleta em si — quais
    grupos, o cookie, o horário de reinício. Esses continuam no repositório,
    porque é lá que a coleta roda.
    """
    return {
        "reinicio": settings.daily_reset_time if settings.is_daily else None,
        "modo": settings.window_mode,
        "janela_horas": settings.window_hours,
        "meta": settings.daily_goal_robux,
        "devex_usd_por_100k": settings.devex_usd_per_100k,
        "moeda": settings.money_currency,
        "usd_brl": settings.usd_to_brl,
        "incluir_pendentes": settings.include_pending,
        "mostrar_dinheiro": settings.show_money,
    }


def _grupos(database: "Database") -> list[dict[str, Any]]:
    return [
        {"id": f["source_id"], "nome": f["source_name"], "conta": f["account_label"]}
        for f in database.known_sources()
    ]


def _vendas_detalhadas(
    database: "Database",
    settings: "AppSettings",
    catalogo: _Catalogo,
    *,
    incluir: bool,
) -> tuple[list[list[Any]], bool, int]:
    """Vendas linha a linha dos últimos dias, em formato colunar.

    Este é o bloco que dá poder ao navegador: com as vendas em mãos ele calcula
    o total de qualquer recorte, a série por hora, a divisão por tipo, o ranking
    do período e a lista pesquisável — tudo sem pedir nada a ninguém.
    """
    agora = now_utc()
    desde = agora - timedelta(days=_DIAS_DETALHADOS)
    vendas = database.sales_between(desde, agora, include_pending=incluir)
    vendas.sort(key=lambda v: v.created_utc, reverse=True)

    total = len(vendas)
    truncado = total > _TETO_DE_VENDAS
    if truncado:
        # Corta as **mais antigas**: o período atual é o que a tela mostra
        # primeiro, e é ele que precisa estar completo.
        vendas = vendas[:_TETO_DE_VENDAS]
        _LOGGER.warning(
            "Pacote truncado: %s vendas em %s dias, teto de %s.",
            total,
            _DIAS_DETALHADOS,
            _TETO_DE_VENDAS,
        )

    linhas: list[list[Any]] = []
    for venda in vendas:
        indice = catalogo.indice(
            agrupador(venda.item_id, venda.item_name),
            venda.item_name,
            venda.item_type,
            venda.item_id,
            venda.item_url,
        )
        linhas.append(
            [
                int(venda.created_utc.timestamp()),
                venda.robux,
                venda.source_id or 0,
                indice,
                1 if venda.is_pending else 0,
            ]
        )
    return linhas, truncado, total


def _dias_por_grupo(
    database: "Database", settings: "AppSettings", *, incluir: bool
) -> list[list[Any]]:
    """Um registro por dia **por grupo** — a base do histórico longo.

    O total geral não é publicado à parte: o navegador soma as linhas dos
    grupos. Assim o recorte "todos" e o recorte "um grupo" saem exatamente da
    mesma fonte, e não há como um discordar do outro.
    """
    tz = settings.timezone
    reinicio = settings.daily_reset_time
    linhas: list[list[Any]] = []

    for fonte in database.known_sources():
        grupo = int(fonte["source_id"])
        try:
            historico = database.daily_history(
                days=_DIAS_DE_HISTORICO,
                source_id=grupo,
                tz_name=tz,
                reset_time=reinicio,
                include_pending=incluir,
            )
        except Exception:  # noqa: BLE001 - um grupo problemático não some com o resto
            _LOGGER.exception("Falha no histórico diário do grupo %s", grupo)
            continue
        for dia in historico:
            linhas.append(
                [
                    dia.day.isoformat(),
                    grupo,
                    dia.robux,
                    dia.sales_count,
                    dia.best_sale,
                    dia.unique_items,
                    dia.balance_end,
                    dia.pending_end,
                    1 if dia.is_closed else 0,
                ]
            )
    linhas.sort(key=lambda linha: (linha[0], linha[1]))
    return linhas


def _mapa_de_calor(
    database: "Database", settings: "AppSettings", *, incluir: bool
) -> dict[str, dict[str, list[list[int]]]]:
    """Matrizes dia-da-semana × hora, uma por grupo.

    Publicadas por grupo e **somadas no navegador**: somar 7×24 números é
    instantâneo, e evita mandar uma matriz "todos" que seria só a soma das
    outras — mais bytes para dizer a mesma coisa.
    """
    fim = now_utc()
    inicio = fim - timedelta(weeks=_SEMANAS_DO_MAPA)
    mapa: dict[str, dict[str, list[list[int]]]] = {}

    for fonte in database.known_sources():
        grupo = int(fonte["source_id"])
        try:
            robux, vendas, _ = database.weekday_hour_matrix(
                inicio, fim, settings.timezone, include_pending=incluir, source_id=grupo
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha no mapa de calor do grupo %s", grupo)
            continue
        mapa[str(grupo)] = {"robux": robux, "vendas": vendas}
    return mapa


def _ranking(
    database: "Database",
    settings: "AppSettings",
    catalogo: _Catalogo,
    *,
    incluir: bool,
) -> list[list[Any]]:
    """Itens que mais renderam em 90 dias, por grupo.

    Serve ao ranking de períodos longos e à ficha do item. Para períodos curtos
    (hoje, 7 dias) a página não usa isto: ela recalcula a partir das vendas
    detalhadas, que são mais precisas porque respeitam o horário de reinício.
    """
    fim = now_utc()
    inicio = fim - timedelta(days=_DIAS_DE_HISTORICO)
    linhas: list[list[Any]] = []

    for fonte in database.known_sources():
        grupo = int(fonte["source_id"])
        try:
            itens = database.top_items(
                inicio,
                fim,
                limit=_ITENS_DO_RANKING,
                include_pending=incluir,
                source_id=grupo,
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha no ranking do grupo %s", grupo)
            continue
        for item in itens:
            # `chave` vem do próprio SQL, então já é o agrupador correto —
            # inclusive para o item de `item_id = 0`.
            indice = catalogo.indice(
                str(item["chave"]),
                item["item_name"],
                item["item_type"],
                None,
                item.get("item_url"),
            )
            linhas.append(
                [
                    indice,
                    grupo,
                    int(item["robux"]),
                    int(item["vendas"]),
                    int(item["ultima_venda"]),
                ]
            )
    return linhas


def _saldos(database: "Database") -> list[dict[str, Any]]:
    return [
        {
            "grupo": s.source_id,
            "nome": s.source_name or str(s.source_id),
            "conta": s.account_label,
            "robux": s.robux if s.ok else None,
            "pendente": s.pending_robux if s.pending_ok else None,
            "quando": s.captured_utc.isoformat() if s.captured_utc else None,
            "erro": s.error or s.pending_error or "",
        }
        for s in database.latest_balances()
    ]


def _serie_de_saldo(database: "Database", agora: datetime) -> list[list[int]]:
    """Evolução do caixa por grupo, um ponto por hora."""
    inicio = agora - timedelta(days=_DIAS_DE_SALDO)
    linhas: list[list[int]] = []
    for fonte in database.known_sources():
        grupo = int(fonte["source_id"])
        try:
            serie = database.balance_series(inicio, agora, source_id=grupo)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Falha na série de saldo do grupo %s", grupo)
            continue
        # De minuto para hora: com coleta a cada 5 minutos são ~8.600 pontos em
        # 30 dias, e um gráfico de 300 px não mostra nem 1% disso.
        por_hora: dict[int, tuple[int, int]] = {}
        for epoch, robux, pendente in serie:
            por_hora[epoch - epoch % 3600] = (robux, pendente)
        for hora in sorted(por_hora):
            robux, pendente = por_hora[hora]
            linhas.append([hora, grupo, robux, pendente])
    return linhas


def _parados(
    database: "Database", settings: "AppSettings", *, incluir: bool
) -> list[dict[str, Any]]:
    try:
        parados = database.stalled_items(
            silent_days=settings.alert_stalled_days,
            min_sales=settings.alert_stalled_min_sales,
            tz_name=settings.timezone,
            include_pending=incluir,
        )
    except Exception:  # noqa: BLE001 - informativo, nunca derruba o pacote
        _LOGGER.exception("Falha ao listar itens parados")
        return []
    return [
        {
            "nome": item["item_name"],
            "tipo": item["item_type"],
            "url": item.get("item_url") or "",
            "grupo": item.get("source_name") or "",
            "robux": int(item["robux"]),
            "vendas": int(item["vendas"]),
            "dias_parado": int(item["dias_parado"]),
        }
        for item in parados
    ]


def _coletas(database: "Database") -> list[list[Any]]:
    """Histórico de coletas — a prova de que a nuvem está viva.

    Sem ele, um painel congelado por cookie expirado é indistinguível de um dia
    fraco de vendas: os dois mostram números que param de crescer.
    """
    linhas: list[list[Any]] = []
    for registro in database.history(limit=_COLETAS):
        try:
            quando = registro.get("finished_utc") or registro.get("started_utc") or ""
            momento = datetime.fromisoformat(str(quando)) if quando else None
        except ValueError:
            momento = None
        linhas.append(
            [
                int(momento.timestamp()) if momento else 0,
                int(registro.get("sales_found") or 0),
                int(registro.get("new_sales") or 0),
                int(registro.get("total_robux") or 0),
                str(registro.get("status") or ""),
                str(registro.get("message") or "")[:160],
            ]
        )
    return linhas


def _ate_reiniciar(settings: "AppSettings") -> int | None:
    """Segundos até a contagem zerar (só faz sentido no modo diário)."""
    if not settings.is_daily:
        return None
    try:
        return max(0, int((settings.next_reset_at() - now_utc()).total_seconds()))
    except Exception:  # noqa: BLE001 - o painel vale mesmo sem o contador
        return None
