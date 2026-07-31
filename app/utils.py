"""Utilidades transversais: datas/timezone, formatação, rate limit e logging.

O ponto mais crítico deste módulo é o tratamento de datas.

Regras adotadas (nunca use "hoje"):
    1. O Roblox devolve timestamps em UTC (ISO-8601, normalmente com sufixo 'Z').
    2. Todo timestamp é convertido para um ``datetime`` *aware* em UTC assim que
       entra na aplicação, e é assim que fica gravado no banco.
    3. A exibição converte para o fuso configurado (padrão ``America/Sao_Paulo``).
    4. A janela de análise é SEMPRE rolante: ``agora - 24h`` até ``agora``,
       calculada no fuso configurado e comparada como instante absoluto.
       Ou seja: às 24/07/2026 15:37 (Brasília) a janela vai de
       23/07/2026 15:37 até 24/07/2026 15:37, atravessando a virada do dia.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import threading
import time
from collections.abc import Iterable, Iterator, Sequence
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .exceptions import ConfigurationError

__all__ = [
    "DEFAULT_TIMEZONE",
    "UTC",
    "WINDOW_MODES",
    "get_timezone",
    "now_utc",
    "now_in",
    "parse_roblox_datetime",
    "to_timezone",
    "rolling_window",
    "daily_window",
    "day_label",
    "compute_window",
    "next_reset",
    "parse_clock",
    "floor_to_hour",
    "hour_buckets",
    "format_robux",
    "format_money",
    "CURRENCY_SYMBOLS",
    "format_datetime",
    "format_time",
    "humanize_delta",
    "RateLimiter",
    "chunked",
    "safe_int",
    "setup_logging",
    "mask_secret",
]

T = TypeVar("T")

#: Fuso padrão da aplicação (horário oficial de Brasília).
DEFAULT_TIMEZONE = "America/Sao_Paulo"

UTC = timezone.utc

_LOGGER = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Timezone / datas
# ---------------------------------------------------------------------------

_TZ_CACHE: dict[str, ZoneInfo] = {}
_TZ_LOCK = threading.Lock()


def get_timezone(name: str = DEFAULT_TIMEZONE) -> ZoneInfo:
    """Devolve um :class:`ZoneInfo` para *name*, com cache.

    Levanta :class:`ConfigurationError` se o fuso não existir na base tzdata —
    isso costuma acontecer em Windows sem o pacote ``tzdata`` instalado
    (ver ``requirements.txt``).
    """
    with _TZ_LOCK:
        cached = _TZ_CACHE.get(name)
        if cached is not None:
            return cached
        try:
            tz = ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as exc:  # pragma: no cover
            raise ConfigurationError(
                f"Fuso horário desconhecido: {name!r}. "
                "No Windows instale o pacote 'tzdata' (pip install tzdata)."
            ) from exc
        _TZ_CACHE[name] = tz
        return tz


def now_utc() -> datetime:
    """Instante atual como ``datetime`` *aware* em UTC."""
    return datetime.now(UTC)


def now_in(tz_name: str = DEFAULT_TIMEZONE) -> datetime:
    """Instante atual já convertido para o fuso *tz_name*."""
    return datetime.now(get_timezone(tz_name))


# Aceita "2026-07-24T18:37:12.1234567Z", "...+00:00", "... 18:37:12" etc.
_ISO_CLEAN_RE = re.compile(r"(\.\d{1,6})\d*(?=[Z+\-]|$)")


def _fromisoformat_aceita_z() -> bool:
    """Descobre, uma vez só, se ``fromisoformat`` entende o sufixo ``Z``.

    O Python 3.11 passou a aceitar; o 3.10 rejeita. Como praticamente todo
    timestamp do Roblox termina em ``Z``, no 3.10 o caminho rápido nunca
    dispararia e **todas** as datas cairiam na regex — o parsing chega a ficar
    7× mais lento. Sabendo disso na carga do módulo, dá para aplicar a
    correção mais barata possível (uma fatia de string) em vez da regex.
    """
    try:
        datetime.fromisoformat("2026-01-01T00:00:00Z")
    except ValueError:
        return False
    return True


#: ``True`` no Python 3.11+; ``False`` no 3.10.
_ISO_NATIVO_Z: bool = _fromisoformat_aceita_z()


def parse_roblox_datetime(value: Any) -> datetime:
    """Converte um timestamp vindo da API do Roblox em ``datetime`` UTC *aware*.

    Aceita ISO-8601 (com ``Z`` ou offset), epoch em segundos ou milissegundos, e
    ``datetime`` já pronto. Qualquer valor *naive* é interpretado como UTC, que
    é o que o Roblox realmente envia.

    Desempenho
    ----------
    Esta função roda uma vez por transação — com milhares de vendas por coleta,
    ela aparece no perfil. Por isso a estrutura é **caminho rápido primeiro**:

    1. ``datetime.fromisoformat`` direto, que no Python 3.11+ já entende o
       sufixo ``Z`` e até 6 casas decimais. Resolve a esmagadora maioria dos
       casos com uma única chamada em C.
    2. Só quando isso falha é que entram a regex e as normalizações — o caso
       das **7 casas decimais** do formato .NET, que o Roblox às vezes devolve,
       e formatos fora do ISO.

    Antes o passo 2 rodava sempre, inclusive para os timestamps que o passo 1
    resolveria sozinho.

    Raises:
        ValueError: se o valor não puder ser interpretado como data.
    """
    if type(value) is str:  # noqa: E721 - `type is` evita o custo do isinstance
        texto = value
        if not _ISO_NATIVO_Z and texto[-1:] in ("Z", "z"):
            # No Python 3.10 esta fatia é o que mantém o caminho rápido vivo.
            texto = texto[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(texto)
        except ValueError:
            return _parse_datetime_lento(value)
        return parsed if parsed.tzinfo is UTC else _normalizar_tz(parsed)

    if isinstance(value, datetime):
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)

    if isinstance(value, (int, float)):
        # Heurística: valores muito grandes estão em milissegundos.
        seconds = float(value)
        if seconds > 1e11:
            seconds /= 1000.0
        return datetime.fromtimestamp(seconds, tz=UTC)

    if isinstance(value, str):
        return _parse_datetime_lento(value)

    raise ValueError(f"Timestamp inválido: {value!r}")


def _normalizar_tz(parsed: datetime) -> datetime:
    """Garante ``datetime`` *aware* em UTC (naive é tratado como UTC)."""
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_datetime_lento(value: str) -> datetime:
    """Caminho de contingência: normaliza o texto antes de tentar de novo.

    Cobre o formato .NET com 7 casas decimais, o sufixo ``Z`` em Pythons
    anteriores ao 3.11, espaço no lugar do ``T`` e alguns formatos fora do ISO.
    """
    text = (value or "").strip()
    if not text:
        raise ValueError(f"Timestamp inválido: {value!r}")

    text = _ISO_CLEAN_RE.sub(r"\1", text)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    if "T" not in text and " " in text:
        text = text.replace(" ", "T", 1)

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y %H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        else:
            raise ValueError(f"Timestamp inválido: {value!r}") from None

    return _normalizar_tz(parsed)


def to_timezone(moment: datetime, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
    """Converte *moment* (aware ou naive-UTC) para o fuso *tz_name*."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(get_timezone(tz_name))


def rolling_window(
    hours: float = 24.0,
    tz_name: str = DEFAULT_TIMEZONE,
    *,
    reference: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Devolve a janela rolante ``(início, fim)`` no fuso *tz_name*.

    ``fim`` é o instante atual (ou *reference*) e ``início`` é exatamente
    ``fim - hours``. Nunca é o começo do dia.

    >>> ini, fim = rolling_window(24, "America/Sao_Paulo")
    >>> (fim - ini).total_seconds() == 24 * 3600
    True

    Como ambos são ``datetime`` *aware*, a subtração é feita em tempo absoluto:
    a janela continua tendo exatamente 24 h mesmo que haja mudança de horário
    de verão no meio do intervalo.
    """
    if hours <= 0:
        raise ConfigurationError("A janela precisa ser maior que zero.")
    tz = get_timezone(tz_name)
    end = (reference or now_utc()).astimezone(tz)
    start = end - timedelta(hours=hours)
    return start, end


#: Modos de janela suportados.
#:
#: ``daily``   — zera no horário de reinício (padrão 00:00). A conta vai do
#:               último reinício até agora; à meia-noite volta para zero.
#: ``rolling`` — janela rolante clássica: ``agora − N horas`` até ``agora``,
#:               que atravessa a virada do dia sem zerar.
WINDOW_MODES: tuple[str, ...] = ("daily", "rolling")


def parse_clock(text: str) -> tuple[int, int]:
    """Interpreta ``"HH:MM"`` e devolve ``(hora, minuto)``.

    Aceita ``"0"``, ``"6"``, ``"06:30"``, ``"6h30"``. Valores fora da faixa
    caem em meia-noite em vez de levantar exceção — é uma configuração de
    usuário, não vale derrubar a aplicação por causa de um typo.

    >>> parse_clock("00:00")
    (0, 0)
    >>> parse_clock("06:30")
    (6, 30)
    """
    cleaned = (text or "").strip().replace("h", ":").replace(".", ":")
    if not cleaned:
        return 0, 0
    parts = cleaned.split(":")
    try:
        hour = int(parts[0] or 0)
        minute = int(parts[1]) if len(parts) > 1 and parts[1] else 0
    except ValueError:
        _LOGGER.warning("Horário de reinício inválido (%r); usando 00:00.", text)
        return 0, 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        _LOGGER.warning("Horário de reinício fora da faixa (%r); usando 00:00.", text)
        return 0, 0
    return hour, minute


def daily_window(
    reset_time: str = "00:00",
    tz_name: str = DEFAULT_TIMEZONE,
    *,
    reference: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Janela do "dia corrente": do último reinício até agora.

    Diferente da janela rolante, esta **zera** no horário de reinício. Às
    23:59 de 24/07 a janela é ``24/07 00:00 → 24/07 23:59``; um minuto depois,
    às 00:00 de 25/07, ela vira ``25/07 00:00 → 25/07 00:00`` — ou seja, o
    total volta a zero e a contagem recomeça.

    Se o horário de reinício ainda não chegou hoje (ex.: reinício às 06:00 e
    agora são 03:00), a janela começa no reinício de **ontem** — assim nunca
    existe um intervalo vazio ou negativo.

    >>> ini, fim = daily_window("00:00", "America/Sao_Paulo")
    >>> ini.hour == 0 and ini.minute == 0
    True
    """
    tz = get_timezone(tz_name)
    now = (reference or now_utc()).astimezone(tz)
    hour, minute = parse_clock(reset_time)

    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if start > now:
        # O reinício de hoje ainda não aconteceu: vale o de ontem.
        # O `.replace()` depois do `- timedelta` reposiciona a hora de parede,
        # o que mantém o horário certo mesmo com mudança de horário de verão.
        start = (now - timedelta(days=1)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
    return start, now


def next_reset(
    reset_time: str = "00:00",
    tz_name: str = DEFAULT_TIMEZONE,
    *,
    reference: datetime | None = None,
) -> datetime:
    """Próximo instante em que a contagem diária zera."""
    tz = get_timezone(tz_name)
    now = (reference or now_utc()).astimezone(tz)
    hour, minute = parse_clock(reset_time)

    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate = (now + timedelta(days=1)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
    return candidate


def compute_window(
    mode: str = "daily",
    hours: float = 24.0,
    reset_time: str = "00:00",
    tz_name: str = DEFAULT_TIMEZONE,
    *,
    reference: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Devolve ``(início, fim)`` conforme o modo configurado.

    Ponto único de decisão da janela: interface, scraper e banco chamam esta
    função, então não existe risco de uma tela usar um critério e outra usar
    outro.
    """
    if (mode or "").lower() == "rolling":
        return rolling_window(hours, tz_name, reference=reference)
    return daily_window(reset_time, tz_name, reference=reference)


def day_label(day_start: datetime, tz_name: str = DEFAULT_TIMEZONE) -> "date":
    """Data que nomeia o período de 24 h iniciado em *day_start*.

    Com reinício à meia-noite a resposta é óbvia: o período de 00:00 a 00:00 do
    dia 25 é "dia 25". Com reinício às 21:00 não é: o período vai das 21:00 do
    dia 24 às 21:00 do dia 25, e passa **21 das 24 horas** dentro do dia 25.

    Por isso o rótulo vem do **meio do período** (início + 12 h), e não do
    início. Assim:

    * às 21:00 de Brasília, quando o Roblox vira o dia em UTC, o período novo
      já nasce com a data que o Creator Dashboard usa;
    * para quem mantém o reinício à meia-noite, nada muda — 00:00 + 12 h ainda
      cai no mesmo dia.
    """
    return to_timezone(day_start + timedelta(hours=12), tz_name).date()


def floor_to_hour(moment: datetime) -> datetime:
    """Trunca *moment* para o início da hora (minuto/segundo/micro = 0)."""
    return moment.replace(minute=0, second=0, microsecond=0)


def hour_buckets(start: datetime, end: datetime) -> list[datetime]:
    """Lista de horas cheias cobrindo ``[start, end]``, inclusive as pontas.

    Usada pelos gráficos para garantir que horas sem venda apareçam como zero
    em vez de simplesmente sumirem do eixo X.
    """
    if end < start:
        start, end = end, start
    current = floor_to_hour(start)
    buckets: list[datetime] = []
    limit = floor_to_hour(end)
    while current <= limit:
        buckets.append(current)
        current += timedelta(hours=1)
    return buckets


# ---------------------------------------------------------------------------
# Formatação (padrão pt-BR)
# ---------------------------------------------------------------------------


def format_robux(amount: float | int | None, *, decimals: int = 0) -> str:
    """Formata um valor de Robux no padrão brasileiro (12430 -> ``12.430``)."""
    if amount is None:
        return "0"
    text = f"{float(amount):,.{decimals}f}"
    # en-US -> pt-BR: troca separadores usando um marcador temporário.
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


#: Símbolos das moedas suportadas na conversão do DevEx.
CURRENCY_SYMBOLS: Final[dict[str, str]] = {"USD": "US$", "BRL": "R$"}


def format_money(value: float | None, currency: str = "USD", *, decimals: int = 2) -> str:
    """Formata um valor monetário no padrão brasileiro (``US$ 1.234,56``).

    Args:
        value: quantia já convertida na moeda de destino.
        currency: ``"USD"`` ou ``"BRL"`` (qualquer outro código vira prefixo).
        decimals: casas decimais. Use ``0`` quando o valor for grande e os
            centavos só poluírem a leitura.
    """
    if value is None:
        return "—"
    symbol = CURRENCY_SYMBOLS.get(currency.upper(), currency.upper())
    sign = "-" if value < 0 else ""
    text = f"{abs(float(value)):,.{decimals}f}"
    text = text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")
    return f"{sign}{symbol} {text}"


def format_datetime(moment: datetime | None, tz_name: str = DEFAULT_TIMEZONE) -> str:
    """Formata como ``dd/mm/aaaa HH:MM:SS`` no fuso informado."""
    if moment is None:
        return "—"
    return to_timezone(moment, tz_name).strftime("%d/%m/%Y %H:%M:%S")


def format_time(moment: datetime | None, tz_name: str = DEFAULT_TIMEZONE) -> str:
    """Formata apenas o horário (``HH:MM:SS``) no fuso informado."""
    if moment is None:
        return "—"
    return to_timezone(moment, tz_name).strftime("%H:%M:%S")


def humanize_delta(moment: datetime | None, *, reference: datetime | None = None) -> str:
    """Descreve há quanto tempo *moment* aconteceu (``há 3 min``)."""
    if moment is None:
        return "nunca"
    ref = reference or now_utc()
    seconds = int((ref - moment.astimezone(UTC)).total_seconds())
    if seconds < 5:
        return "agora mesmo"
    if seconds < 60:
        return f"há {seconds}s"
    if seconds < 3600:
        return f"há {seconds // 60} min"
    if seconds < 86400:
        return f"há {seconds // 3600} h"
    return f"há {seconds // 86400} d"


def mask_secret(secret: str | None, *, keep: int = 6) -> str:
    """Mascara um segredo para logs/telas (``_|WARN…3f8a``)."""
    if not secret:
        return "(vazio)"
    if len(secret) <= keep * 2:
        return "*" * len(secret)
    return f"{secret[:keep]}…{secret[-4:]} ({len(secret)} chars)"


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


#: Quanto o intervalo cresce a cada 429. Dobrar é o padrão de qualquer
#: *backoff* e tem a propriedade certa aqui: alcança um ritmo sustentável em
#: poucas tentativas, em vez de tatear com passos pequenos enquanto o Roblox
#: recusa tudo.
_FATOR_DE_FREIO: Final[float] = 2.0

#: Teto do intervalo. Acima disto a coleta ficaria tão lenta que o limite de
#: páginas chegaria antes — melhor parar e continuar na próxima atualização.
_INTERVALO_MAXIMO: Final[float] = 6.0

#: Tempo sem levar 429 até o limitador tentar acelerar de novo. Curto demais
#: e ele volta a bater no limite; longo demais e um pico isolado deixa a coleta
#: lenta pelo resto da sessão.
_TEMPO_PARA_ACELERAR: Final[float] = 45.0


class RateLimiter:
    """Limitador thread-safe por intervalo mínimo entre chamadas — que aprende.

    O Roblox aplica rate limit agressivo nos endpoints de economia. Em vez de
    reagir só ao HTTP 429, espaçamos proativamente as requisições.

    Por que o intervalo é adaptativo
    --------------------------------
    A primeira versão tinha um intervalo fixo e um :meth:`penalize` que só
    empurrava a **próxima** requisição. O efeito prático, num grupo grande, era
    este: leva 429, espera os 30 s que o Roblox pediu, e volta imediatamente ao
    ritmo que causou o 429 — batendo na parede de novo uma ou duas páginas
    depois. A coleta nunca terminava.

    Agora cada 429 **dobra** o intervalo (até um teto), e depois de um tempo
    sem incidentes ele volta a encolher pela metade. O ritmo converge para o que
    aquela conta consegue sustentar naquele momento, sem precisar de ajuste
    manual — e sem ficar lento para sempre por causa de um pico isolado.

    Args:
        min_interval: segundos mínimos entre duas chamadas consecutivas. É o
            **piso**: o limitador pode ficar mais lento que isto, nunca mais
            rápido.
    """

    __slots__ = ("_base", "_interval", "_lock", "_last_call", "_calmo_desde", "_freios")

    def __init__(self, min_interval: float = 0.35) -> None:
        self._base = max(0.0, min_interval)
        self._interval = self._base
        self._lock = threading.Lock()
        self._last_call = 0.0
        self._calmo_desde = 0.0
        self._freios = 0

    @property
    def interval(self) -> float:
        """Intervalo em uso agora (≥ ``min_interval``)."""
        return self._interval

    @property
    def brakes(self) -> int:
        """Quantas vezes o limitador teve de frear desde que foi criado."""
        return self._freios

    def acquire(self) -> None:
        """Bloqueia até que seja seguro fazer a próxima requisição."""
        with self._lock:
            agora = time.monotonic()

            # Recuperação: depois de um tempo sem 429, tenta acelerar. Metade
            # de cada vez, e não de volta ao piso, porque cair direto para o
            # ritmo original é o que causava o vaivém da versão anterior.
            if self._interval > self._base and agora - self._calmo_desde >= _TEMPO_PARA_ACELERAR:
                self._interval = max(self._base, self._interval / _FATOR_DE_FREIO)
                self._calmo_desde = agora

            espera = self._interval - (agora - self._last_call)
            if espera > 0:
                time.sleep(espera)
            self._last_call = time.monotonic()

    def penalize(self, seconds: float) -> None:
        """Reage a um 429: espera o que o Roblox pediu **e** desacelera.

        As duas coisas são necessárias. Só esperar resolve a requisição atual e
        deixa a próxima repetir o erro; só desacelerar ignora o ``Retry-After``,
        que é a única informação confiável sobre quando o servidor volta a
        aceitar.
        """
        with self._lock:
            agora = time.monotonic()
            self._freios += 1
            self._interval = min(
                _INTERVALO_MAXIMO, max(self._base, self._interval) * _FATOR_DE_FREIO
            )
            self._calmo_desde = agora
            # O próximo slot fica lá na frente; `acquire` já respeita isto.
            self._last_call = agora + max(0.0, seconds) - self._interval

    def reset(self) -> None:
        """Volta ao ritmo original. Usado ao começar uma coleta nova."""
        with self._lock:
            self._interval = self._base
            self._freios = 0
            self._calmo_desde = time.monotonic()

    def __enter__(self) -> "RateLimiter":
        self.acquire()
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


# ---------------------------------------------------------------------------
# Diversos
# ---------------------------------------------------------------------------


def chunked(items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    """Divide *items* em fatias de no máximo *size* elementos."""
    if size <= 0:
        raise ValueError("size precisa ser > 0")
    for index in range(0, len(items), size):
        yield items[index : index + size]


def safe_int(value: Any, default: int = 0) -> int:
    """Converte *value* para ``int`` sem levantar exceção."""
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def unique(items: Iterable[T]) -> list[T]:
    """Remove duplicatas preservando a ordem de aparição."""
    seen: set[T] = set()
    result: list[T] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def setup_logging(log_path: Path | None = None, *, verbose: bool = False) -> None:
    """Configura o logging da aplicação (console + arquivo rotativo)."""
    level = logging.DEBUG if verbose else logging.INFO
    root = logging.getLogger()
    root.setLevel(level)

    for handler in list(root.handlers):
        root.removeHandler(handler)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)-18s | %(message)s",
        datefmt="%d/%m/%Y %H:%M:%S",
    )

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.setLevel(level)
    root.addHandler(console)

    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        file_handler.setLevel(logging.DEBUG)
        root.addHandler(file_handler)

    # Bibliotecas de rede são muito verbosas em DEBUG.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("matplotlib").setLevel(logging.WARNING)
    logging.getLogger("PIL").setLevel(logging.WARNING)
    _LOGGER.debug("Logging configurado (nível=%s, arquivo=%s)", level, log_path)
