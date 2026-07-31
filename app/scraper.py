"""Coleta de vendas do Creator Dashboard do Roblox.

Estratégia
----------
A página ``https://create.roblox.com/dashboard/transactions?tab=virtual`` é um
SPA em React: o HTML vem praticamente vazio e os dados chegam por chamadas
XHR. Inspecionando o DevTools (aba Network) a página consome os endpoints de
economia abaixo — que é o que este módulo chama **diretamente**, sem renderizar
HTML. Isso é ordens de magnitude mais rápido e muito menos frágil do que
raspar o DOM.

    GET  https://economy.roblox.com/v2/groups/{groupId}/transactions
    GET  https://economy.roblox.com/v2/users/{userId}/transactions
         ?transactionType=Sale&limit=100&cursor=<cursor>&sortOrder=Desc
    GET  https://economy.roblox.com/v1/groups/{groupId}/currency          (saldo)
    GET  https://economy.roblox.com/v1/users/{userId}/currency            (saldo)
    GET  https://economy.roblox.com/v1/groups/{groupId}/revenue/summary/Day
                                                                   (pendentes)
    GET  https://economy.roblox.com/v2/users/{userId}/transaction-totals
                                                                   (pendentes)
    GET  https://economy.roblox.com/v2/assets/{assetId}/details
    GET  https://users.roblox.com/v1/users/authenticated
    GET  https://groups.roblox.com/v1/users/{userId}/groups/roles

Autenticação é feita apenas com o cookie ``.ROBLOSECURITY``, o mesmo que o
navegador usa. Se a chamada direta falhar (bloqueio por fingerprint, WAF,
mudança de domínio), o :class:`PlaywrightCollector` refaz as mesmas chamadas
de dentro de um Chromium real. Selenium não é utilizado.

Janela analisada
----------------
Quem decide o intervalo é :meth:`app.settings.AppSettings.current_window`, que
respeita o modo configurado — ``daily`` (zera no horário de reinício) ou
``rolling`` (últimas N horas). O scraper só recebe ``(início, fim)`` prontos e
filtra por instante absoluto, então os dois modos funcionam sem nenhum ``if``
espalhado pela coleta.

Múltiplas contas
----------------
O :class:`SalesCollector` mantém **uma sessão autenticada por conta**, porque um
cookie só enxerga os grupos da conta a que pertence. Todas as contas são
coletadas na mesma rodada, em paralelo, e os resultados chegam somados — com a
origem identificada em cada venda. Uma conta com cookie expirado vira aviso e
não derruba as outras.

Desempenho
----------
* Uma sessão HTTP por conta, reaproveitada entre atualizações
  (keep-alive + pool de conexões).
* Paginação por cursor com **parada antecipada**: como pedimos ordem
  decrescente, assim que uma página inteira fica fora da janela de 24 h a
  paginação para — não percorremos o histórico inteiro do grupo.
* Todos os alvos (de todas as contas) são coletados em paralelo, e os saldos
  também.
* O enriquecimento de tipo (``AssetTypeId``) é paralelo e usa um cache
  **compartilhado entre as contas**, semeado a partir do banco — um item já
  classificado nunca é consultado de novo.
"""

from __future__ import annotations

import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Final, Iterator, Mapping, Sequence

import requests
from requests.adapters import HTTPAdapter

from .exceptions import (
    ApiStructureError,
    InvalidCookieError,
    NetworkUnavailableError,
    PermissionDeniedError,
    RateLimitError,
    RobuxMonitorError,
    ScraperError,
    SessionExpiredError,
)
from .models import (
    BalanceSnapshot,
    CollectionResult,
    Sale,
    SaleStats,
    TransactionTarget,
)
from .settings import AccountConfig, AppSettings, CookieProvider
from .utils import RateLimiter, UTC, mask_secret, now_utc, safe_int

__all__ = [
    "RobloxSession",
    "RobloxEconomyClient",
    "PlaywrightCollector",
    "SalesCollector",
    "ProgressCallback",
    "SalesScan",
]

_LOGGER = logging.getLogger(__name__)

#: Domínios da API de economia, tentados nesta ordem. Ter mais de um candidato
#: é a defesa contra a migração de domínio que o Roblox vem fazendo aos poucos.
ECONOMY_BASES: Final[tuple[str, ...]] = (
    "https://economy.roblox.com",
    "https://apis.roblox.com/economy",
)

USERS_API: Final[str] = "https://users.roblox.com"
GROUPS_API: Final[str] = "https://groups.roblox.com"
DASHBOARD_URL: Final[str] = "https://create.roblox.com/dashboard/transactions?tab=virtual"

_USER_AGENT: Final[str] = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

#: Assinatura do callback de progresso: ``(mensagem, fração_0_a_1)``.
ProgressCallback = Callable[[str, float], None]

#: Quantas páginas um alvo pode consumir numa **única** coleta.
#:
#: Não é o mesmo que ``max_pages``, que é o teto de segurança de uma varredura
#: inteira. Este é o orçamento por atualização, e existe por um motivo concreto:
#: a primeira coleta de um grupo grande tentava engolir 40 páginas de uma vez —
#: 40 requisições em rajada, que é a receita exata do rate limit. Fatiando, cada
#: atualização avança um pedaço e o Roblox não reclama.
#:
#: Grupos pequenos não sentem: quem precisa de 5 páginas termina na primeira
#: coleta como sempre terminou.
_PAGINAS_POR_COLETA: Final[int] = 12

#: Quantos 429 seguidos uma **mesma** requisição aceita antes de desistir dela.
#: Poucos de propósito: insistir na mesma página trava a coleta inteira, e quem
#: continua o trabalho é a próxima atualização, do ponto onde parou.
_TENTATIVAS_APOS_429: Final[int] = 3

#: Teto de espera acumulada numa única requisição. Sem ele, um ``Retry-After``
#: generoso repetido três vezes deixaria a coleta parada por minutos — com a
#: janela de 5 minutos da atualização automática correndo por fora.
_ESPERA_MAXIMA_POR_REQUISICAO: Final[float] = 75.0


def _noop_progress(message: str, fraction: float) -> None:
    """Callback padrão quando a interface não fornece um."""
    _LOGGER.debug("Progresso %.0f%%: %s", fraction * 100, message)


@dataclass(frozen=True, slots=True)
class SalesScan:
    """Resultado de varrer as transações de um alvo — **inclusive incompleto**.

    Antes, a varredura era tudo-ou-nada: qualquer 429 no meio da paginação
    virava exceção e as páginas já baixadas iam para o lixo. Num grupo que rende
    muito, isso significava ler 700 vendas e entregar zero — e repetir o mesmo
    desperdício a cada 5 minutos, para sempre.

    Este objeto existe para que uma varredura interrompida ainda valha alguma
    coisa: as vendas que deu tempo de ler vêm em ``sales``, e ``resume_cursor``
    guarda **onde parar de recomeçar** — o ponto exato de onde a próxima coleta
    continua, em vez de repaginar tudo de novo e morrer na mesma página.

    Attributes:
        sales: vendas dentro da janela que foram efetivamente lidas.
        newest_id: id da transação mais recente vista (o cursor incremental).
        resume_cursor: de onde continuar, ou ``None`` se a varredura terminou.
        complete: ``True`` quando o alvo foi percorrido até o fim da janela.
        reason: por que parou, em texto, quando não terminou.
        pages: páginas efetivamente requisitadas.
    """

    sales: list[Sale] = field(default_factory=list)
    newest_id: str | None = None
    resume_cursor: str | None = None
    complete: bool = True
    reason: str = ""
    pages: int = 0


@dataclass(slots=True)
class _EstadoDaVarredura:
    """Onde a paginação está agora — escrito pelo gerador, lido por quem chama.

    Um gerador não consegue devolver valor extra quando é interrompido por uma
    exceção, e é exatamente nesse momento que o dado mais importa: qual cursor
    estava prestes a ser buscado. Por isso o progresso é escrito aqui, num
    objeto que quem chama já tem em mãos.
    """

    pages: int = 0
    cursor_atual: str | None = None
    complete: bool = False


# ---------------------------------------------------------------------------
# Sessão HTTP
# ---------------------------------------------------------------------------


class RobloxSession:
    """Sessão HTTP autenticada e reaproveitável.

    Concentra tudo que é infraestrutura de rede: cookie, cabeçalhos, pool de
    conexões, rate limiting, *backoff* exponencial e a tradução de códigos HTTP
    para as exceções de :mod:`app.exceptions`.
    """

    def __init__(self, cookie: str, settings: AppSettings) -> None:
        if not cookie or len(cookie) < 30:
            raise InvalidCookieError()

        self._settings = settings
        self._cookie = cookie
        self._limiter = RateLimiter(settings.min_request_interval)
        self._csrf_token: str | None = None
        self._lock = threading.Lock()
        self._session = self._build_session(cookie, settings)
        #: Base de economia que funcionou por último (evita retestar sempre).
        self._economy_base: str = ECONOMY_BASES[0]

        _LOGGER.info("Sessão criada com cookie %s", mask_secret(cookie))

    @staticmethod
    def _build_session(cookie: str, settings: AppSettings) -> requests.Session:
        session = requests.Session()
        session.cookies.set(".ROBLOSECURITY", cookie, domain=".roblox.com", path="/")
        session.headers.update(
            {
                "User-Agent": _USER_AGENT,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
                "Referer": DASHBOARD_URL,
                "Origin": "https://create.roblox.com",
                "Sec-Fetch-Site": "same-site",
                "Sec-Fetch-Mode": "cors",
            }
        )
        # Pool grande o bastante para o enriquecimento paralelo não serializar.
        adapter = HTTPAdapter(
            pool_connections=settings.parallel_workers * 2,
            pool_maxsize=settings.parallel_workers * 4,
            max_retries=0,  # o retry é nosso, com semântica de rate limit
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        return session

    # -- Requisição com política de retry ---------------------------------

    def get_json(
        self,
        url: str,
        params: Mapping[str, Any] | None = None,
        *,
        max_attempts: int = 4,
        allow_403: bool = False,
    ) -> dict[str, Any]:
        """GET que devolve JSON, aplicando rate limit, retry e backoff.

        Raises:
            SessionExpiredError: HTTP 401 (cookie inválido/expirado).
            PermissionDeniedError: HTTP 403 sem ser problema de CSRF.
            RateLimitError: HTTP 429 persistente após todas as tentativas.
            NetworkUnavailableError: falha de DNS/conexão/timeout.
            ApiStructureError: corpo que não é JSON.
        """
        last_error: Exception | None = None
        esperas_429 = 0
        gasto = 0.0
        attempt = 0

        # Laço com contador manual, e não `for … in range(...)`: uma espera por
        # 429 **não** gasta tentativa. Elas medem coisas diferentes — as
        # tentativas existem para falhas nossas (rede, 5xx), enquanto o 429 é o
        # servidor pedindo ritmo, e tem o orçamento separado logo abaixo.
        while attempt < max_attempts:
            attempt += 1
            self._limiter.acquire()
            try:
                response = self._session.get(
                    url, params=params, timeout=self._settings.request_timeout
                )
            except requests.exceptions.SSLError as exc:
                raise NetworkUnavailableError(f"Erro de SSL ao acessar o Roblox: {exc}") from exc
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                last_error = exc
                if attempt == max_attempts:
                    raise NetworkUnavailableError(
                        "Não foi possível conectar ao Roblox. Verifique sua internet."
                    ) from exc
                self._sleep_backoff(attempt)
                continue

            status = response.status_code

            if status == 200:
                try:
                    return response.json()
                except ValueError as exc:
                    raise ApiStructureError(
                        f"Resposta não-JSON de {url} (status 200). "
                        "A API do Roblox pode ter mudado."
                    ) from exc

            if status == 401:
                raise SessionExpiredError()

            if status == 403:
                # O Roblox devolve 403 tanto para "falta CSRF" quanto para
                # "sem permissão". O cabeçalho diferencia os dois casos.
                token = response.headers.get("x-csrf-token")
                if token and token != self._csrf_token:
                    self._set_csrf(token)
                    continue  # repete já com o token; consome uma das tentativas
                if allow_403:
                    return {}
                raise PermissionDeniedError(
                    f"Acesso negado em {url}. Confira se a conta tem permissão "
                    "de ver as finanças deste grupo."
                )

            if status == 429:
                retry_after = self._parse_retry_after(response)
                self._limiter.penalize(retry_after)
                esperas_429 += 1
                _LOGGER.warning(
                    "Rate limit (429). Aguardando %.1fs (429 nº %s desta requisição, "
                    "intervalo agora %.1fs)",
                    retry_after,
                    esperas_429,
                    self._limiter.interval,
                )
                # O 429 tem orçamento próprio, e não divide o das outras falhas.
                # Motivo: um 429 não é um erro nosso, é o servidor dizendo
                # "mais devagar" — e ele responde isso rápido, então gastar uma
                # tentativa de rede aqui fazia a coleta desistir cedo demais.
                # Ainda assim o orçamento é pequeno: insistir muito na mesma
                # página trava toda a coleta. Quem persiste é a próxima
                # atualização, continuando de onde parou.
                if esperas_429 > _TENTATIVAS_APOS_429:
                    raise RateLimitError(retry_after=retry_after)
                gasto += retry_after
                if gasto > _ESPERA_MAXIMA_POR_REQUISICAO:
                    raise RateLimitError(retry_after=retry_after)
                time.sleep(retry_after)
                attempt -= 1  # o 429 não consome tentativa (ver o laço acima)
                continue

            if 500 <= status < 600:
                last_error = ScraperError(f"Erro {status} do servidor Roblox em {url}")
                if attempt == max_attempts:
                    raise ScraperError(
                        f"O Roblox respondeu com erro {status}. Tente novamente em instantes."
                    )
                self._sleep_backoff(attempt)
                continue

            if status == 404:
                raise ApiStructureError(f"Endpoint não encontrado (404): {url}")

            raise ScraperError(f"Resposta inesperada ({status}) de {url}")

        raise ScraperError(f"Falha ao consultar {url}: {last_error}")

    @staticmethod
    def _parse_retry_after(response: requests.Response) -> float:
        """Lê ``Retry-After``; usa 15 s com jitter quando ausente."""
        header = response.headers.get("Retry-After")
        if header:
            try:
                return min(120.0, max(1.0, float(header)))
            except ValueError:
                pass
        return 15.0 + random.uniform(0, 5)

    @staticmethod
    def _sleep_backoff(attempt: int) -> None:
        """Backoff exponencial com jitter: ~1s, 2s, 4s…"""
        time.sleep(min(8.0, 2 ** (attempt - 1)) + random.uniform(0, 0.4))

    def _set_csrf(self, token: str) -> None:
        with self._lock:
            self._csrf_token = token
            self._session.headers["X-CSRF-TOKEN"] = token
        _LOGGER.debug("Token CSRF atualizado.")

    # -- Base de economia com fallback de domínio -------------------------

    def economy_get(
        self, path: str, params: Mapping[str, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        """GET em ``{base}/{path}`` tentando cada domínio de economia."""
        bases = [self._economy_base] + [b for b in ECONOMY_BASES if b != self._economy_base]
        last_error: Exception | None = None

        for base in bases:
            url = f"{base}/{path.lstrip('/')}"
            try:
                data = self.get_json(url, params, **kwargs)
            except ApiStructureError as exc:  # domínio errado / rota movida
                last_error = exc
                _LOGGER.warning("Base %s falhou (%s); tentando a próxima.", base, exc)
                continue
            if base != self._economy_base:
                _LOGGER.info("Base de economia alterada para %s", base)
                self._economy_base = base
            return data

        raise last_error or ApiStructureError("Nenhum domínio de economia respondeu.")

    def reset_pace(self) -> None:
        """Devolve o limitador ao ritmo configurado (início de cada coleta)."""
        self._limiter.reset()

    @property
    def pace(self) -> tuple[float, int]:
        """``(intervalo_atual, quantas_vezes_freou)`` — para log e diagnóstico."""
        return self._limiter.interval, self._limiter.brakes

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> "RobloxSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Cliente de alto nível
# ---------------------------------------------------------------------------


class RobloxEconomyClient:
    """Operações de negócio sobre a API do Roblox.

    Args:
        session: sessão autenticada de **uma** conta.
        settings: configuração da aplicação.
        asset_cache: dicionário ``item_id -> AssetTypeId`` compartilhado entre
            todas as contas. O tipo de um item é global no Roblox, então não
            faz sentido cada conta descobrir de novo o que já foi descoberto.
        cache_lock: trava do dicionário acima (compartilhada junto com ele).
    """

    def __init__(
        self,
        session: RobloxSession,
        settings: AppSettings,
        *,
        asset_cache: dict[int, int | None] | None = None,
        cache_lock: threading.Lock | None = None,
    ) -> None:
        self._session = session
        self._settings = settings
        self._asset_type_cache: dict[int, int | None] = (
            asset_cache if asset_cache is not None else {}
        )
        self._cache_lock = cache_lock or threading.Lock()

    def reset_pace(self) -> None:
        """Repõe o ritmo de requisições da sessão desta conta."""
        self._session.reset_pace()

    # -- Identidade -------------------------------------------------------

    def authenticated_user(self) -> tuple[int, str]:
        """Devolve ``(user_id, nome)`` da sessão; valida o cookie de fato."""
        data = self._session.get_json(f"{USERS_API}/v1/users/authenticated")
        user_id = safe_int(data.get("id"))
        if not user_id:
            raise SessionExpiredError()
        name = str(data.get("name") or data.get("displayName") or f"user_{user_id}")
        _LOGGER.info("Autenticado como %s (id=%s)", name, user_id)
        return user_id, name

    def list_groups(self, user_id: int) -> list[TransactionTarget]:
        """Grupos dos quais o usuário participa (candidatos a monitoramento).

        A API não informa aqui se há permissão financeira; isso só se descobre
        ao consultar as transações — daí o tratamento de 403 no coletor.
        """
        data = self._session.get_json(f"{GROUPS_API}/v1/users/{user_id}/groups/roles")
        entries = data.get("data")
        if not isinstance(entries, list):
            raise ApiStructureError("Formato inesperado na listagem de grupos.")

        targets: list[TransactionTarget] = []
        for entry in entries:
            group = (entry or {}).get("group") or {}
            group_id = safe_int(group.get("id"))
            if group_id:
                targets.append(
                    TransactionTarget(
                        kind="Group", target_id=group_id, name=str(group.get("name") or group_id)
                    )
                )
        targets.sort(key=lambda t: t.name.lower())
        _LOGGER.info("%s grupos encontrados para o usuário %s", len(targets), user_id)
        return targets

    # -- Transações -------------------------------------------------------

    def iter_transactions(
        self,
        target: TransactionTarget,
        *,
        since: datetime,
        transaction_type: str = "Sale",
        stop_at_id: str | None = None,
        start_cursor: str | None = None,
        max_pages: int | None = None,
        state: "_EstadoDaVarredura | None" = None,
    ) -> Iterator[dict[str, Any]]:
        """Itera transações de *target*, da mais recente para a mais antiga.

        Existem **três** critérios de parada, em ordem de agressividade:

        1. ``stop_at_id`` — a transação mais recente que já conhecemos da coleta
           anterior. Como a ordem é decrescente, encontrá-la significa que tudo
           dali para trás já está no banco: pode parar na hora. É o que
           transforma uma varredura de dezenas de páginas em uma só.
        2. Página inteira anterior a *since* — saímos da janela analisada.
        3. Teto ``max_pages`` — trava de segurança contra laço infinito.

        Se a API devolver ordem crescente (comportamento que já variou entre
        versões), 1 e 2 são desativados e vale apenas o teto.

        Args:
            start_cursor: começa desta página em vez do topo. É o que permite
                **continuar** uma varredura que o rate limit interrompeu, em
                vez de repaginar tudo e morrer na mesma página.
            max_pages: teto só desta chamada (o padrão vem da configuração).
            state: objeto onde o progresso é anotado a cada página. Sem ele,
                uma interrupção levaria embora a informação de onde parar —
                que é a única coisa que torna a próxima tentativa útil.
        """
        estado = state if state is not None else _EstadoDaVarredura()
        cursor: str | None = start_cursor
        pages = 0
        teto = self._settings.max_pages if max_pages is None else max(1, max_pages)
        descending = True
        since_utc = since.astimezone(UTC)
        estado.cursor_atual = cursor
        estado.complete = False

        while pages < teto:
            params: dict[str, Any] = {
                "transactionType": transaction_type,
                "limit": self._settings.page_size,
                "sortOrder": "Desc",
            }
            if cursor:
                params["cursor"] = cursor

            # Anotado ANTES da requisição: se ela levar 429, é exatamente deste
            # ponto que a próxima coleta precisa recomeçar.
            estado.cursor_atual = cursor
            payload = self._session.economy_get(f"v2/{target.api_path}/transactions", params)
            items = payload.get("data")
            if items is None:
                raise ApiStructureError(
                    "A resposta de transações não contém a chave 'data'. "
                    "A API do Roblox provavelmente mudou."
                )
            if not isinstance(items, list):
                raise ApiStructureError("Campo 'data' das transações não é uma lista.")

            pages += 1
            estado.pages = pages
            if not items:
                estado.complete = True
                estado.cursor_atual = None
                return

            if pages == 1:
                descending = self._detect_descending(items)
                if not descending:
                    _LOGGER.warning(
                        "API devolveu ordem crescente; parada antecipada desativada "
                        "para %s.",
                        target.label,
                    )

            if descending and stop_at_id is not None:
                alcancou = False
                for item in items:
                    if str(item.get("id") or item.get("idHash") or "") == stop_at_id:
                        alcancou = True
                        break
                    yield item
                if alcancou:
                    _LOGGER.debug(
                        "%s: parada incremental na página %s (transação %s já conhecida).",
                        target.label,
                        pages,
                        stop_at_id,
                    )
                    estado.complete = True
                    estado.cursor_atual = None
                    return
            else:
                yield from items

            if descending and self._page_is_older_than(items, since_utc):
                _LOGGER.debug(
                    "%s: parada antecipada na página %s (fora da janela).", target.label, pages
                )
                estado.complete = True
                estado.cursor_atual = None
                return

            cursor = payload.get("nextPageCursor")
            if not cursor:
                estado.complete = True
                estado.cursor_atual = None
                return
            estado.cursor_atual = cursor

        # Teto de páginas: **não** é conclusão. O cursor fica guardado para a
        # próxima coleta continuar daqui — antes, este caso simplesmente perdia
        # o resto do período em silêncio.
        _LOGGER.warning(
            "%s: limite de %s páginas nesta passada; continua na próxima coleta.",
            target.label,
            teto,
        )

    @staticmethod
    def _detect_descending(items: Sequence[Mapping[str, Any]]) -> bool:
        """Descobre a ordenação real comparando o primeiro e o último item."""
        from .utils import parse_roblox_datetime

        if len(items) < 2:
            return True
        try:
            first = parse_roblox_datetime(items[0].get("created"))
            last = parse_roblox_datetime(items[-1].get("created"))
        except ValueError:
            return True
        return first >= last

    @staticmethod
    def _page_is_older_than(items: Sequence[Mapping[str, Any]], cutoff: datetime) -> bool:
        """``True`` se o item mais novo da página já é anterior a *cutoff*."""
        from .utils import parse_roblox_datetime

        newest: datetime | None = None
        for item in items:
            try:
                created = parse_roblox_datetime(item.get("created"))
            except ValueError:
                continue
            if newest is None or created > newest:
                newest = created
        return newest is not None and newest < cutoff

    def fetch_sales(
        self,
        target: TransactionTarget,
        *,
        since: datetime,
        until: datetime,
        stop_at_id: str | None = None,
        resume_cursor: str | None = None,
        page_budget: int | None = None,
    ) -> SalesScan:
        """Vendas de *target* em ``[since, until]``, em até duas passadas.

        Passada 1 — o novo
            Vai do topo até reencontrar ``stop_at_id``. Curta por natureza: só
            precisa cobrir o que apareceu desde a coleta anterior.

        Passada 2 — o atraso
            Só existe quando uma coleta anterior foi interrompida no meio.
            Continua de ``resume_cursor`` com o que sobrou do orçamento de
            páginas. É o que faz um grupo grande **convergir**: cada atualização
            avança um pedaço do que ficou para trás, em vez de recomeçar do zero
            e travar sempre no mesmo ponto.

        As duas dividem o mesmo orçamento (:data:`_PAGINAS_POR_COLETA`), porque
        o que o Roblox limita é o total de requisições — não adianta poupar numa
        passada para estourar na outra. E, em ambas, uma interrupção por rate
        limit **não** descarta o que já foi lido: as vendas voltam junto com o
        ponto de onde continuar.

        Args:
            page_budget: teto de páginas desta chamada. A recuperação de um
                período fechado usa um valor maior, porque roda uma vez só na
                abertura e não tem uma próxima coleta para continuar o serviço.
        """
        vistas: dict[str, Sale] = {}
        malformadas = 0
        newest_id: str | None = None
        orcamento = min(
            self._settings.max_pages,
            _PAGINAS_POR_COLETA if page_budget is None else max(1, page_budget),
        )

        def consumir(estado: _EstadoDaVarredura, **kwargs: Any) -> str:
            """Roda uma passada e recolhe o que der; devolve o motivo da parada."""
            nonlocal malformadas, newest_id
            try:
                for payload in self.iter_transactions(
                    target, since=since, state=estado, **kwargs
                ):
                    try:
                        venda = Sale.from_api(payload, target)
                    except (ValueError, TypeError, AttributeError) as exc:
                        malformadas += 1
                        if malformadas <= 3:
                            _LOGGER.warning("Transação ignorada por formato inválido: %s", exc)
                        continue
                    if newest_id is None and kwargs.get("start_cursor") is None:
                        # A primeira transação da primeira página é a mais
                        # recente — mas só quando a passada começou no topo.
                        newest_id = venda.transaction_id
                    if venda.within(since, until):
                        vistas[venda.transaction_id] = venda
            except (RateLimitError, NetworkUnavailableError) as exc:
                # O ponto do método: guardar o que já veio em vez de perder
                # tudo por causa da última página.
                _LOGGER.warning(
                    "%s: varredura interrompida na página %s (%s). "
                    "%s vendas preservadas; continua na próxima coleta.",
                    target.label,
                    estado.pages + 1,
                    type(exc).__name__,
                    len(vistas),
                )
                return exc.user_message
            return ""

        principal = _EstadoDaVarredura()
        motivo = consumir(principal, stop_at_id=stop_at_id, max_pages=orcamento)

        atraso = _EstadoDaVarredura(complete=True)
        sobra = orcamento - principal.pages
        if principal.complete and resume_cursor and sobra > 0:
            atraso = _EstadoDaVarredura()
            motivo = (
                consumir(atraso, start_cursor=resume_cursor, max_pages=sobra) or motivo
            )
        elif principal.complete and resume_cursor:
            # Sem orçamento sobrando: o atraso continua existindo, intacto,
            # para a próxima coleta. Não é falha — é a fatia de hoje ter sido
            # gasta inteira na passada do topo.
            atraso = _EstadoDaVarredura(complete=False, cursor_atual=resume_cursor)

        scan = self._montar_scan(
            target, vistas, newest_id, stop_at_id, resume_cursor, principal, atraso, motivo
        )
        if malformadas:
            _LOGGER.warning("%s transações ignoradas em %s.", malformadas, target.label)
        _LOGGER.info(
            "%s: %s vendas na janela (%s páginas, %s).",
            target.label,
            len(scan.sales),
            scan.pages,
            "completo" if scan.complete else f"parcial: {scan.reason}",
        )
        return scan

    @staticmethod
    def _montar_scan(
        target: TransactionTarget,
        vistas: Mapping[str, Sale],
        newest_id: str | None,
        stop_at_id: str | None,
        resume_cursor: str | None,
        principal: "_EstadoDaVarredura",
        atraso: "_EstadoDaVarredura",
        motivo: str,
    ) -> SalesScan:
        """Decide o que guardar depois das passadas — a parte delicada.

        A regra existe para nunca abrir um **buraco** no histórico. O cursor
        incremental (``newest_id``) só pode avançar quando a região entre o topo
        e o ponto de parada está garantidamente coberta:

        * Passada 1 completa → o topo alcançou território conhecido. Avança, e o
          atraso passa a ser o que a passada 2 deixou.
        * Passada 1 parou no meio, e **não havia** atraso anterior → o trecho do
          topo até onde paramos é contíguo. Avança, e esse ponto vira o atraso.
        * Passada 1 parou no meio e **já havia** atraso → avançar aqui criaria um
          segundo buraco, e um só cursor não consegue representar dois. Nada
          muda: a próxima coleta refaz esta mesma passada.
        """
        vendas = sorted(vistas.values(), key=lambda s: s.created_utc, reverse=True)
        paginas = principal.pages + atraso.pages

        if principal.complete:
            novo_atraso = None if atraso.complete else atraso.cursor_atual
            return SalesScan(
                sales=vendas,
                newest_id=newest_id or stop_at_id,
                resume_cursor=novo_atraso,
                complete=novo_atraso is None,
                reason=motivo,
                pages=paginas,
            )

        if resume_cursor is None:
            return SalesScan(
                sales=vendas,
                newest_id=newest_id,
                resume_cursor=principal.cursor_atual,
                complete=False,
                reason=motivo,
                pages=paginas,
            )

        _LOGGER.info(
            "%s: passada do topo incompleta com atraso pendente; "
            "mantendo os cursores para não abrir um segundo buraco.",
            target.label,
        )
        return SalesScan(
            sales=vendas,
            newest_id=stop_at_id,
            resume_cursor=resume_cursor,
            complete=False,
            reason=motivo,
            pages=paginas,
        )

    # -- Saldo ------------------------------------------------------------

    def fetch_balance(self, target: TransactionTarget) -> BalanceSnapshot:
        """Saldo disponível **e** Robux pendentes do grupo ou da conta.

        São dois endpoints diferentes, exatamente como a tela do Roblox mostra
        dois números diferentes:

        ``v1/{groups|users}/{id}/currency``
            ``{"robux": 11993}`` — o "Community Funds", já liberado.
        ``v1/groups/{id}/revenue/summary/Day``
            ``{"itemSaleRobux": …, "pendingRobux": 64096, …}`` — o
            "Pending Robux", vendas já feitas que o Roblox ainda segura.

        Os dois são consultados em sequência e falham de forma independente: se
        o pendente não puder ser lido (permissão mais restrita, por exemplo), o
        saldo disponível continua valendo, e vice-versa. Nada aqui interrompe a
        coleta de vendas.
        """
        snapshot_base = {
            "source_kind": target.kind,
            "source_id": target.target_id,
            "source_name": target.name or str(target.target_id),
            "account_id": target.account_id,
            "account_label": target.account_label,
        }

        robux = 0
        error = ""
        try:
            data = self._session.economy_get(target.balance_path)
            robux = safe_int(data.get("robux") or data.get("Robux"), -1)
            if robux < 0:
                raise ApiStructureError("resposta de saldo sem o campo 'robux'")
        except PermissionDeniedError:
            robux, error = 0, "sem permissão para ver o saldo"
        except (SessionExpiredError, InvalidCookieError):
            raise
        except RobuxMonitorError as exc:
            _LOGGER.warning("Falha ao ler saldo de %s: %s", target.label, exc)
            robux, error = 0, str(exc)[:120]

        pending, pending_error = self._fetch_pending(target)

        _LOGGER.info(
            "%s: %s Robux disponíveis, %s pendentes", target.label, robux, pending
        )
        return BalanceSnapshot(
            robux=robux,
            pending_robux=pending,
            error=error,
            pending_error=pending_error,
            **snapshot_base,
        )

    def _fetch_pending(self, target: TransactionTarget) -> tuple[int, str]:
        """Lê os Robux pendentes. Devolve ``(valor, mensagem_de_erro)``.

        Grupos usam o resumo de receita; contas de usuário usam o resumo de
        transações, que é o equivalente do lado pessoal. Ambos são
        *best effort*: um erro vira mensagem, nunca exceção.
        """
        try:
            if target.kind == "Group":
                data = self._session.economy_get(
                    f"v1/groups/{target.target_id}/revenue/summary/Day"
                )
                pending = data.get("pendingRobux")
            else:
                data = self._session.economy_get(
                    f"v2/users/{target.target_id}/transaction-totals",
                    {"timeFrame": "Day", "transactionType": "summary"},
                )
                pending = data.get("pendingRobuxTotal", data.get("pendingRobux"))

            if pending is None:
                return 0, "campo de pendentes ausente na resposta"
            return max(0, safe_int(pending, 0)), ""
        except PermissionDeniedError:
            return 0, "sem permissão para ver os pendentes"
        except (SessionExpiredError, InvalidCookieError):
            raise
        except RobuxMonitorError as exc:
            _LOGGER.warning("Pendentes de %s indisponíveis: %s", target.label, exc)
            return 0, str(exc)[:120]

    # -- Enriquecimento de tipo -------------------------------------------

    def seed_asset_cache(self, known: Mapping[int, int | None]) -> None:
        """Semeia o cache com pares ``item_id -> AssetTypeId`` já conhecidos.

        Chamado com dados do banco: itens vendidos antes não precisam de uma
        nova requisição só para descobrir que continuam sendo um chapéu.
        """
        with self._cache_lock:
            self._asset_type_cache.update(known)
        _LOGGER.debug("Cache de tipos semeado com %s itens.", len(known))

    def asset_type_id(self, asset_id: int) -> int | None:
        """``AssetTypeId`` do item, com cache. ``None`` se indisponível."""
        with self._cache_lock:
            if asset_id in self._asset_type_cache:
                return self._asset_type_cache[asset_id]

        result: int | None = None
        try:
            data = self._session.economy_get(f"v2/assets/{asset_id}/details", allow_403=True)
            result = safe_int(data.get("AssetTypeId") or data.get("assetTypeId")) or None
        except (ApiStructureError, PermissionDeniedError, ScraperError) as exc:
            _LOGGER.debug("Sem tipo para o asset %s: %s", asset_id, exc)
        except RateLimitError:
            raise
        finally:
            with self._cache_lock:
                self._asset_type_cache[asset_id] = result
        return result

    def enrich_types(self, sales: Sequence[Sale]) -> list[Sale]:
        """Resolve o subtipo dos itens de catálogo, em paralelo.

        Sem isso, toda venda de catálogo apareceria como "Item do Catálogo";
        com isso conseguimos separar UGC de Camisa, Calça, T-Shirt etc.
        """
        if not self._settings.enrich_asset_types:
            return list(sales)

        pending_ids = {
            sale.item_id
            for sale in sales
            if sale.item_id and (sale.raw_type or "").strip().lower() == "asset"
        }
        if not pending_ids:
            return list(sales)

        _LOGGER.info("Enriquecendo %s itens de catálogo…", len(pending_ids))
        workers = min(self._settings.parallel_workers, max(1, len(pending_ids)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="enrich") as pool:
            futures = {pool.submit(self.asset_type_id, aid): aid for aid in pending_ids}
            for future in as_completed(futures):
                try:
                    future.result()
                except RateLimitError as exc:
                    _LOGGER.warning("Rate limit no enriquecimento: %s", exc)
                    break
                except Exception as exc:  # noqa: BLE001 - enriquecimento é best effort
                    _LOGGER.debug("Falha ao enriquecer %s: %s", futures[future], exc)

        with self._cache_lock:
            cache = dict(self._asset_type_cache)
        return [
            sale.with_asset_type(cache.get(sale.item_id)) if sale.item_id else sale
            for sale in sales
        ]


# ---------------------------------------------------------------------------
# Fallback com Playwright
# ---------------------------------------------------------------------------


class PlaywrightCollector:
    """Plano B: executa as mesmas chamadas de dentro de um Chromium real.

    Só entra em ação quando a chamada HTTP direta falha por motivos que
    costumam ser bloqueio de *fingerprint* (WAF/Cloudflare). Em vez de raspar
    o DOM da SPA, reutilizamos ``context.request`` — assim as requisições
    saem do navegador (mesmo TLS, mesmos headers), mas continuamos lendo JSON
    limpo em vez de HTML. Playwright é importado sob demanda para não ser
    obrigatório na instalação.
    """

    def __init__(self, cookie: str, settings: AppSettings) -> None:
        self._cookie = cookie
        self._settings = settings

    def available(self) -> bool:
        """``True`` se o pacote ``playwright`` está instalado."""
        try:
            import playwright  # noqa: F401
        except ImportError:
            return False
        return True

    def fetch_sales(
        self, targets: Sequence[TransactionTarget], *, since: datetime, until: datetime
    ) -> list[Sale]:
        """Coleta as vendas dos *targets* usando um navegador headless."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise ScraperError(
                "Playwright não está instalado. Execute:\n"
                "    pip install playwright && playwright install chromium"
            ) from exc

        collected: list[Sale] = []
        since_utc = since.astimezone(UTC)

        with sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            try:
                context = browser.new_context(user_agent=_USER_AGENT, locale="pt-BR")
                context.add_cookies(
                    [
                        {
                            "name": ".ROBLOSECURITY",
                            "value": self._cookie,
                            "domain": ".roblox.com",
                            "path": "/",
                            "httpOnly": True,
                            "secure": True,
                            "sameSite": "Lax",
                        }
                    ]
                )
                # Abrir o dashboard resolve cookies de sessão/edge adicionais.
                page = context.new_page()
                page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45_000)
                page.wait_for_timeout(1500)

                for target in targets:
                    collected.extend(
                        self._fetch_target(context, target, since_utc=since_utc, until=until)
                    )
                page.close()
            finally:
                browser.close()

        _LOGGER.info("Playwright coletou %s vendas.", len(collected))
        return collected

    def _fetch_target(
        self,
        context: Any,
        target: TransactionTarget,
        *,
        since_utc: datetime,
        until: datetime,
    ) -> list[Sale]:
        """Pagina as transações de um alvo usando ``context.request``."""
        from .utils import parse_roblox_datetime

        sales: list[Sale] = []
        cursor: str | None = None

        for _ in range(self._settings.max_pages):
            url = (
                f"{ECONOMY_BASES[0]}/v2/{target.api_path}/transactions"
                f"?transactionType=Sale&limit={self._settings.page_size}&sortOrder=Desc"
            )
            if cursor:
                url += f"&cursor={cursor}"

            response = context.request.get(url, timeout=self._settings.request_timeout * 1000)
            if response.status == 401:
                raise SessionExpiredError()
            if response.status == 403:
                raise PermissionDeniedError(f"Sem acesso às finanças de {target.label}.")
            if response.status != 200:
                raise ScraperError(f"Playwright: status {response.status} em {target.label}.")

            payload = response.json()
            items = payload.get("data") or []
            if not items:
                break

            newest: datetime | None = None
            for item in items:
                try:
                    sale = Sale.from_api(item, target)
                except (ValueError, TypeError):
                    continue
                if newest is None or sale.created_utc > newest:
                    newest = sale.created_utc
                if sale.within(since_utc, until):
                    sales.append(sale)

            if newest is not None and newest < since_utc:
                break
            cursor = payload.get("nextPageCursor")
            if not cursor:
                break

        return sales


# ---------------------------------------------------------------------------
# Orquestrador

# ---------------------------------------------------------------------------
# Orquestrador
# ---------------------------------------------------------------------------


class SalesCollector:
    """Orquestra uma coleta completa de **todas as contas** configuradas.

    É a única classe que a interface precisa conhecer. Ela isola a UI de
    detalhes de rede, paralelismo, múltiplas sessões e fallback.

    Cada conta tem a sua própria :class:`RobloxSession` (um cookie só enxerga
    os grupos da sua conta), mas todas compartilham o mesmo cache de tipos de
    item — o tipo de um asset é global, não faz sentido redescobrir por conta.
    As sessões são criadas uma vez e reutilizadas entre as atualizações.
    """

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings
        self._sessions: dict[str, RobloxSession] = {}
        self._clients: dict[str, RobloxEconomyClient] = {}
        self._identities: dict[str, tuple[int, str]] = {}
        self._asset_cache: dict[int, int | None] = {}
        self._asset_cache_lock = threading.Lock()
        self._lock = threading.RLock()

    # -- Sessões ----------------------------------------------------------

    def client_for(self, account: AccountConfig) -> RobloxEconomyClient:
        """Cliente autenticado de *account*, criado sob demanda e reutilizado."""
        with self._lock:
            existing = self._clients.get(account.account_id)
            if existing is not None:
                return existing

            cookie = CookieProvider(self._settings).resolve_for(account)
            session = RobloxSession(cookie, self._settings)
            client = RobloxEconomyClient(
                session,
                self._settings,
                asset_cache=self._asset_cache,
                cache_lock=self._asset_cache_lock,
            )
            self._sessions[account.account_id] = session
            self._clients[account.account_id] = client
            _LOGGER.info("Sessão criada para a conta '%s'.", account.label)
            return client

    def invalidate_session(self, account_id: str | None = None) -> None:
        """Descarta a sessão de uma conta (ou de todas, se ``None``).

        Chamado ao trocar um cookie: a próxima coleta reautentica do zero.
        """
        with self._lock:
            ids = [account_id] if account_id else list(self._sessions)
            for key in ids:
                session = self._sessions.pop(key, None)
                if session is not None:
                    session.close()
                self._clients.pop(key, None)
                self._identities.pop(key, None)

    def identity(self, account: AccountConfig) -> tuple[int, str]:
        """``(user_id, nome)`` da conta autenticada, com cache."""
        cached = self._identities.get(account.account_id)
        if cached is None:
            cached = self.client_for(account).authenticated_user()
            self._identities[account.account_id] = cached
            # Guarda na configuração para a interface mostrar sem nova chamada.
            account.user_id, account.user_name = cached
        return cached

    def test_connection(self, account: AccountConfig) -> str:
        """Valida o cookie de uma conta e devolve mensagem pronta para a tela."""
        self.invalidate_session(account.account_id)
        user_id, name = self.identity(account)
        return f"'{account.label}': conectado como {name} (ID {user_id})."

    def available_groups(self, account: AccountConfig) -> list[TransactionTarget]:
        """Grupos visíveis pelo cookie de *account*."""
        user_id, _ = self.identity(account)
        return self.client_for(account).list_groups(user_id)

    # -- Alvos ------------------------------------------------------------

    def resolve_targets(self) -> list[TransactionTarget]:
        """Monta a lista de alvos de todas as contas habilitadas.

        Cada alvo carrega o ``account_id`` da conta que o enxerga, para que a
        coleta saiba qual sessão usar em cada requisição.
        """
        targets: list[TransactionTarget] = []
        accounts = self._settings.enabled_accounts

        if not accounts:
            raise ScraperError(
                "Nenhuma conta ativa. Vá em Configurações, adicione uma conta com o "
                "cookie dela e marque ao menos um grupo."
            )

        for account in accounts:
            if account.monitor_user_account:
                user_id, name = self.identity(account)
                targets.append(
                    TransactionTarget(
                        kind="User",
                        target_id=user_id,
                        name=name,
                        account_id=account.account_id,
                        account_label=account.label,
                    )
                )
            for group_id in account.group_ids:
                targets.append(
                    TransactionTarget(
                        kind="Group",
                        target_id=group_id,
                        name=account.group_names.get(str(group_id), f"Grupo {group_id}"),
                        account_id=account.account_id,
                        account_label=account.label,
                    )
                )

        if not targets:
            raise ScraperError(
                "Nenhuma fonte selecionada nas contas ativas. Marque ao menos um grupo."
            )
        _LOGGER.info("%s alvos em %s conta(s).", len(targets), len(accounts))
        return targets

    def _client_for_target(self, target: TransactionTarget) -> RobloxEconomyClient:
        """Cliente correspondente ao alvo (resolvido pelo ``account_id``)."""
        account = self._settings.account_by_id(target.account_id)
        if account is None:
            raise ScraperError(f"Conta {target.account_id!r} não existe mais na configuração.")
        return self.client_for(account)

    # -- Coleta -----------------------------------------------------------

    def collect(
        self,
        *,
        progress: ProgressCallback | None = None,
        asset_type_seed: Mapping[int, int | None] | None = None,
        cursors: Mapping[str, str] | None = None,
        known_sales: Sequence[Sale] = (),
        force_full: bool = False,
        backlog: Mapping[str, str] | None = None,
    ) -> CollectionResult:
        """Executa uma coleta completa do período, em todas as contas.

        Coleta incremental
        ------------------
        Sem ``cursors``, cada atualização repagina o período inteiro: num grupo
        com milhares de vendas por dia isso são dezenas de requisições a cada
        5 minutos, repetidas para sempre — e é o caminho mais curto para o
        *rate limit* do Roblox.

        Com ``cursors`` (o id da transação mais recente vista na coleta
        anterior), a paginação para assim que reencontra território conhecido.
        As vendas antigas do período vêm de ``known_sales``, que o chamador lê
        do banco. Resultado: **a rede passa a custar proporcional ao que é
        novo**, não ao tamanho do período.

        Quando o Roblox corta no meio
        -----------------------------
        Num grupo grande a varredura pode não caber numa coleta só. O que ficou
        para trás vai em ``backlog`` e volta na coleta seguinte, que continua
        exatamente de onde parou. Assim o atraso encolhe a cada atualização, em
        vez de a coleta recomeçar do zero e travar sempre na mesma página.

        Args:
            progress: callback ``(mensagem, fração)`` para a barra de progresso.
            asset_type_seed: cache ``item_id -> AssetTypeId`` vindo do banco.
            cursors: ``chave do alvo -> id da última transação conhecida``.
            known_sales: vendas do período já gravadas (lidas do banco).
            force_full: ignora os cursores e repagina tudo. Usado de tempos em
                tempos para reconciliar mudanças em transações antigas (uma
                venda pendente que foi liberada, por exemplo).
            backlog: ``chave do alvo -> cursor de onde continuar``, de uma
                coleta anterior que não chegou ao fim.

        Returns:
            :class:`~app.models.CollectionResult` com vendas, saldos, cursores
            atualizados e estatísticas.
        """
        report = progress or _noop_progress
        started = now_utc()
        warnings: list[str] = []
        strategy = "api"

        window_start, window_end = self._settings.current_window()
        _LOGGER.info(
            "Janela [%s]: %s -> %s (%s, %s)",
            self._settings.window_mode,
            window_start.isoformat(),
            window_end.isoformat(),
            self._settings.window_description,
            self._settings.timezone,
        )

        if asset_type_seed:
            with self._asset_cache_lock:
                self._asset_cache.update(asset_type_seed)

        report("Autenticando contas…", 0.05)
        targets = self.resolve_targets()
        contas = len({target.account_id for target in targets})

        # Cada coleta começa no ritmo original: o freio adaptativo é uma reação
        # ao estado do servidor agora, não uma punição permanente.
        for cliente in self._clientes_abertos():
            cliente.reset_pace()

        atraso_entrada: Mapping[str, str] = dict(backlog or {})

        # Saldo ANTES das transações, e não depois.
        #
        # São duas requisições por grupo, contra dezenas da paginação. Na ordem
        # antiga, um grupo grande gastava todo o orçamento de rate limit
        # varrendo vendas e o saldo — o número mais visível da tela — vinha
        # vazio junto. Agora o barato vem primeiro: mesmo que a varredura seja
        # cortada, saldo e pendentes aparecem.
        balances: list[BalanceSnapshot] = []
        if self._settings.fetch_balances:
            report("Consultando saldos…", 0.14)
            balances = self._collect_balances(targets)

        report(f"Consultando {len(targets)} fonte(s) em {contas} conta(s)…", 0.20)

        # Uma varredura completa não pode apagar um atraso pendente: ignorar os
        # cursores é justamente o que faz um grupo grande estourar o limite, e
        # sem o atraso ele voltaria a recomeçar do zero para sempre.
        cursores_entrada: Mapping[str, str] = {} if force_full else (cursors or {})
        if force_full and atraso_entrada:
            _LOGGER.info(
                "Varredura completa adiada: %s alvo(s) ainda têm atraso pendente.",
                len(atraso_entrada),
            )
            cursores_entrada = cursors or {}
        elif force_full:
            _LOGGER.info("Varredura completa solicitada: cursores ignorados.")

        sales, target_warnings, novos_cursores, atrasos = self._collect_from_targets(
            targets, window_start, window_end, report, cursores_entrada, atraso_entrada
        )
        warnings.extend(target_warnings)
        fetched = len(sales)

        # Se absolutamente tudo falhou, tenta o navegador antes de desistir.
        if not sales and warnings and self._settings.use_playwright_fallback:
            report("Tentando via navegador (Playwright)…", 0.68)
            sales, strategy, fallback_warnings = self._playwright_fallback(
                targets, window_start, window_end
            )
            warnings.extend(fallback_warnings)

        report("Identificando tipos dos itens…", 0.78)
        # Só o que veio da rede precisa de enriquecimento — o que saiu do banco
        # já tem o tipo resolvido de coletas anteriores.
        sales = self._enrich(sales, warnings)

        # As vendas do banco entram primeiro no dicionário e são sobrescritas
        # pelas recém-coletadas: em caso de conflito, o dado fresco vence.
        unique_sales: dict[str, Sale] = {s.transaction_id: s for s in known_sales}
        unique_sales.update({sale.transaction_id: sale for sale in sales})

        janela = [
            sale for sale in unique_sales.values() if sale.within(window_start, window_end)
        ]
        if not self._settings.include_pending:
            janela = [sale for sale in janela if not sale.is_pending]

        ordered = sorted(janela, key=lambda s: s.created_utc, reverse=True)

        report("Calculando estatísticas…", 0.92)
        stats = SaleStats.from_sales(ordered, window_start=window_start, window_end=window_end)
        finished = now_utc()

        report("Concluído.", 1.0)
        return CollectionResult(
            sales=tuple(ordered),
            stats=stats,
            window_start=window_start,
            window_end=window_end,
            collected_at_utc=finished,
            duration_ms=int((finished - started).total_seconds() * 1000),
            strategy=strategy,
            targets=tuple(targets),
            warnings=tuple(warnings),
            balances=tuple(balances),
            cursors=novos_cursores,
            backlog=atrasos,
            fetched_count=fetched,
        )

    def _clientes_abertos(self) -> list[RobloxEconomyClient]:
        """Os clientes já autenticados agora (um por conta)."""
        with self._lock:
            return list(self._clients.values())

    def backfill(
        self,
        since: datetime,
        until: datetime,
        *,
        progress: ProgressCallback | None = None,
    ) -> tuple[list[Sale], list[str]]:
        """Recupera as vendas de um intervalo arbitrário no passado.

        Serve para o caso em que o aplicativo ficou **fechado**: nenhuma coleta
        rodou, e as vendas daquele período nunca foram buscadas. A coleta
        normal não resolve isso sozinha, porque ela descarta tudo que está fora
        do período atual — as transações até chegavam da API, mas eram
        filtradas fora antes de serem gravadas.

        Aqui os cursores incrementais são **ignorados** de propósito e a
        paginação vai até *since*, mesmo que sejam vários dias.

        Returns:
            ``(vendas, avisos)`` — as vendas do intervalo, prontas para gravar.
        """
        report = progress or _noop_progress
        alvos = self.resolve_targets()
        vendas: list[Sale] = []
        avisos: list[str] = []
        concluidos = 0

        _LOGGER.info(
            "Backfill de %s até %s em %s alvo(s).",
            since.isoformat(),
            until.isoformat(),
            len(alvos),
        )

        def buscar(alvo: TransactionTarget) -> SalesScan:
            # Orçamento cheio: a recuperação acontece uma vez, na abertura do
            # aplicativo, e não tem uma "próxima coleta" para continuar de onde
            # parou. Fatiar aqui deixaria um buraco permanente no período em que
            # o aplicativo esteve fechado.
            return self._client_for_target(alvo).fetch_sales(
                alvo,
                since=since,
                until=until,
                stop_at_id=None,
                page_budget=self._settings.max_pages,
            )

        trabalhadores = min(self._settings.parallel_workers, max(1, len(alvos)))
        with ThreadPoolExecutor(max_workers=trabalhadores, thread_name_prefix="backfill") as pool:
            futuros = {pool.submit(buscar, alvo): alvo for alvo in alvos}
            for futuro in as_completed(futuros):
                alvo = futuros[futuro]
                concluidos += 1
                report(
                    f"Recuperando {alvo.name or alvo.target_id} ({concluidos}/{len(alvos)})",
                    concluidos / max(1, len(alvos)),
                )
                try:
                    scan = futuro.result()
                    vendas.extend(scan.sales)
                    if not scan.complete:
                        # Recuperação também aproveita o que deu tempo de ler.
                        # O que faltou volta na próxima abertura do aplicativo,
                        # que é quando a recuperação roda de novo.
                        avisos.append(self._aviso_parcial(alvo, scan))
                except PermissionDeniedError:
                    avisos.append(f"Sem permissão financeira em {alvo.label}.")
                except Exception as exc:  # noqa: BLE001 - recuperação é best effort
                    _LOGGER.exception("Falha ao recuperar %s", alvo.label)
                    avisos.append(f"{alvo.label}: {exc}")

        unicas = {venda.transaction_id: venda for venda in vendas}
        _LOGGER.info("Backfill trouxe %s vendas.", len(unicas))
        return list(unicas.values()), avisos

    def _collect_from_targets(
        self,
        targets: Sequence[TransactionTarget],
        window_start: datetime,
        window_end: datetime,
        report: ProgressCallback,
        cursors: Mapping[str, str],
        backlog: Mapping[str, str] | None = None,
    ) -> tuple[list[Sale], list[str], dict[str, str], dict[str, str]]:
        """Coleta todos os alvos em paralelo, isolando falhas por alvo.

        Um grupo sem permissão — ou uma conta inteira com cookie expirado — não
        pode derrubar a coleta das outras: cada exceção vira aviso. A única
        exceção é ficar sem nenhuma conta válida, e isso o chamador detecta
        pelo resultado vazio.

        Returns:
            ``(vendas, avisos, cursores, atrasos)``. *atrasos* aponta, para cada
            alvo que ficou pela metade, de onde a próxima coleta continua.
        """
        sales: list[Sale] = []
        warnings: list[str] = []
        # Começa com os cursores antigos: um alvo que falhou nesta rodada
        # mantém o cursor anterior, em vez de voltar a repaginar tudo.
        novos_cursores: dict[str, str] = dict(cursors)
        pendentes: Mapping[str, str] = backlog or {}
        novos_atrasos: dict[str, str] = {}
        workers = min(self._settings.parallel_workers, max(1, len(targets)))
        done = 0

        def fetch(target: TransactionTarget) -> SalesScan:
            client = self._client_for_target(target)
            return client.fetch_sales(
                target,
                since=window_start,
                until=window_end,
                stop_at_id=cursors.get(target.key),
                resume_cursor=pendentes.get(target.key),
            )

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="collect") as pool:
            futures = {pool.submit(fetch, target): target for target in targets}
            for future in as_completed(futures):
                target = futures[future]
                done += 1
                report(
                    f"{target.name or target.target_id} ({done}/{len(targets)})",
                    0.12 + 0.48 * (done / max(1, len(targets))),
                )
                try:
                    scan = future.result()
                    sales.extend(scan.sales)
                    if scan.newest_id:
                        novos_cursores[target.key] = scan.newest_id
                    if scan.resume_cursor:
                        novos_atrasos[target.key] = scan.resume_cursor
                        warnings.append(self._aviso_parcial(target, scan))
                except PermissionDeniedError:
                    warnings.append(f"Sem permissão financeira em {target.label}.")
                    _LOGGER.warning("403 em %s", target.label)
                except (SessionExpiredError, InvalidCookieError) as exc:
                    # Erro de sessão é da CONTA, não global: as outras seguem.
                    warnings.append(
                        f"Conta '{target.account_label}': {exc.user_message}"
                    )
                    self.invalidate_session(target.account_id)
                except (RateLimitError, NetworkUnavailableError) as exc:
                    # Só chega aqui o que `fetch_sales` não conseguiu absorver —
                    # falha já na primeira requisição, sem nenhuma página lida.
                    warnings.append(f"{target.label}: {exc.user_message}")
                    if pendentes.get(target.key):
                        novos_atrasos[target.key] = pendentes[target.key]
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.exception("Falha ao coletar %s", target.label)
                    warnings.append(f"{target.label}: {exc}")

        return sales, warnings, novos_cursores, novos_atrasos

    @staticmethod
    def _aviso_parcial(target: TransactionTarget, scan: SalesScan) -> str:
        """Mensagem de uma varredura interrompida — o que foi lido, e o que vem.

        "Rate limit" sozinho não diz nada sobre o que fazer nem sobre o que se
        perdeu. Quem vê a tela precisa saber três coisas: que **veio dado**, que
        ele está **incompleto**, e que o aplicativo **vai continuar sozinho** —
        senão a reação natural é ficar clicando em "Atualizar agora", que é
        exatamente o que piora o rate limit.
        """
        lidas = f"{len(scan.sales)} venda(s) lidas" if scan.sales else "nenhuma venda lida"
        return (
            f"{target.label}: o Roblox limitou as consultas — {lidas} até aqui, "
            f"o resto continua na próxima atualização."
        )

    def _collect_balances(self, targets: Sequence[TransactionTarget]) -> list[BalanceSnapshot]:
        """Lê o saldo de cada alvo em paralelo. Nunca levanta exceção."""
        balances: list[BalanceSnapshot] = []
        workers = min(self._settings.parallel_workers, max(1, len(targets)))

        def read(target: TransactionTarget) -> BalanceSnapshot:
            return self._client_for_target(target).fetch_balance(target)

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="balance") as pool:
            futures = {pool.submit(read, target): target for target in targets}
            for future in as_completed(futures):
                target = futures[future]
                try:
                    balances.append(future.result())
                except Exception as exc:  # noqa: BLE001 - saldo é informativo
                    _LOGGER.warning("Saldo de %s indisponível: %s", target.label, exc)
                    balances.append(
                        BalanceSnapshot(
                            source_kind=target.kind,
                            source_id=target.target_id,
                            source_name=target.name or str(target.target_id),
                            account_id=target.account_id,
                            account_label=target.account_label,
                            error=str(exc)[:120],
                        )
                    )

        balances.sort(key=lambda b: (-b.robux, b.source_name.lower()))
        return balances

    def _enrich(self, sales: list[Sale], warnings: list[str]) -> list[Sale]:
        """Resolve o subtipo dos itens usando qualquer sessão disponível.

        O tipo de um asset é global, então basta uma conta autenticada para
        descobrir — e o resultado vale para as vendas de todas elas.
        """
        if not sales or not self._settings.enrich_asset_types:
            return sales
        with self._lock:
            client = next(iter(self._clients.values()), None)
        if client is None:
            return sales
        try:
            return client.enrich_types(sales)
        except Exception as exc:  # noqa: BLE001 - nunca derruba a coleta
            _LOGGER.warning("Enriquecimento parcial: %s", exc)
            warnings.append("Não foi possível identificar o tipo de todos os itens.")
            return sales

    def _playwright_fallback(
        self,
        targets: Sequence[TransactionTarget],
        window_start: datetime,
        window_end: datetime,
    ) -> tuple[list[Sale], str, list[str]]:
        """Último recurso: refaz a coleta pelo navegador, conta por conta."""
        collected: list[Sale] = []
        warnings: list[str] = ["Coleta feita pelo fallback Playwright."]

        for account in self._settings.enabled_accounts:
            account_targets = [t for t in targets if t.account_id == account.account_id]
            if not account_targets:
                continue
            try:
                cookie = CookieProvider(self._settings).resolve_for(account)
                fallback = PlaywrightCollector(cookie, self._settings)
                if not fallback.available():
                    warnings.append(
                        "Playwright não instalado "
                        "(pip install playwright && playwright install chromium)."
                    )
                    break
                collected.extend(
                    fallback.fetch_sales(
                        account_targets, since=window_start, until=window_end
                    )
                )
            except Exception as exc:  # noqa: BLE001 - último recurso
                _LOGGER.error("Fallback Playwright falhou em '%s': %s", account.label, exc)
                warnings.append(f"Playwright falhou em '{account.label}': {exc}")

        return collected, ("playwright" if collected else "api"), warnings

    def close(self) -> None:
        """Fecha todas as sessões HTTP abertas."""
        self.invalidate_session()
