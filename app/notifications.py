"""Alertas: notificação do Windows e webhook do Discord.

Motivação
---------
Sem isto o aplicativo só informa quando você olha para ele. Com alertas, ele
avisa — e aí dá para deixar rodando minimizado na bandeja e só reagir quando
algo acontece de fato.

Quatro regras, todas opcionais e configuráveis:

============== =========================================================
Regra          Quando dispara
============== =========================================================
``sale``       Uma venda acima do valor configurado.
``goal``       O total do período atingiu a meta.
``released``   O Roblox liberou Robux que estavam pendentes.
``session``    Uma conta perdeu a sessão / o cookie expirou.
``drop``       O dia está muito abaixo do ritmo normal para esta hora.
``stalled``    Um item que vendia com regularidade parou de vender.
``report``     Resumo do período fechado (ver :mod:`app.report`).
============== =========================================================

A regra ``drop`` é a única que avisa sobre algo que **não** aconteceu. As
outras reagem a um evento; esta compara o acumulado do dia com o que os
últimos dias renderam até a mesma hora e reclama quando a diferença é grande.
É o que pega item despublicado, jogo fora do ar ou cookie de uma das contas
silenciosamente parado — situações em que o app continua mostrando números,
só que menores, e ninguém percebe olhando um valor isolado.

Envio único
-----------
Todo alerta tem uma **chave** estável (``kind`` + ``key``). Antes de enviar, a
chave é registrada na tabela ``notifications`` com ``INSERT OR IGNORE``: se a
linha já existia, o alerta não é reenviado. Isso resolve o problema real de um
app que recoleta a cada 5 minutos — sem essa trava, a mesma venda geraria um
aviso a cada ciclo, para sempre.

Como a checagem e o registro acontecem na mesma instrução SQL, duas threads
concorrentes também não conseguem enviar em duplicidade.

Dependências
------------
O webhook do Discord usa só ``requests`` (já obrigatório). A notificação da
área de trabalho tenta ``winotify`` e depois ``plyer``; se nenhuma estiver
instalada, o alerta continua indo para o Discord e para o log — nada quebra.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Final, Sequence

from .models import BalanceSnapshot, CollectionResult, Sale
from .utils import format_robux, now_utc

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = ["Alert", "Notifier", "AlertEngine", "ALERT_KINDS"]

_LOGGER = logging.getLogger(__name__)

ALERT_KINDS: Final[tuple[str, ...]] = (
    "sale", "goal", "released", "session", "drop", "stalled", "report",
)

#: Cores dos embeds do Discord, alinhadas à paleta da interface.
_DISCORD_COLORS: Final[dict[str, int]] = {
    "info": 0x3987E5,
    "good": 0x0CA30C,
    "warning": 0xFAB219,
    "bad": 0xD03B3B,
}

_APP_NAME: Final[str] = "Robux Monitor"


@dataclass(frozen=True, slots=True)
class Alert:
    """Um aviso pronto para ser enviado.

    Attributes:
        kind: categoria (:data:`ALERT_KINDS`), usada também para ligar/desligar.
        key: identificador estável do evento. É o que garante envio único —
            para uma venda é o ``transaction_id``; para a meta, a data do
            período; para uma liberação, grupo + instante.
    """

    kind: str
    key: str
    title: str
    message: str
    level: str = "info"
    url: str | None = None
    created_utc: datetime = field(default_factory=now_utc)

    @property
    def unique_id(self) -> str:
        return f"{self.kind}:{self.key}"


class Notifier:
    """Entrega um :class:`Alert` nos canais habilitados."""

    def __init__(self, settings: "AppSettings") -> None:
        self._settings = settings
        self._lock = threading.Lock()
        self._desktop_backend: str | None = None  # descoberto na primeira vez

    # -- Fachada ----------------------------------------------------------

    def send(self, alert: Alert) -> bool:
        """Envia o alerta. Devolve ``True`` se ao menos um canal aceitou."""
        entregue = False
        if self._settings.desktop_notifications:
            entregue = self._send_desktop(alert) or entregue
        if self._settings.discord_webhook_url:
            entregue = self._send_discord(alert) or entregue

        _LOGGER.info("[%s] %s — %s", alert.kind, alert.title, alert.message)
        return entregue

    # -- Área de trabalho -------------------------------------------------

    def _send_desktop(self, alert: Alert) -> bool:
        """Notificação nativa. Tenta ``winotify`` e depois ``plyer``."""
        if self._desktop_backend != "none" and self._try_winotify(alert):
            return True
        if self._desktop_backend != "none" and self._try_plyer(alert):
            return True

        if self._desktop_backend is None:
            self._desktop_backend = "none"
            _LOGGER.info(
                "Sem backend de notificação da área de trabalho. Para ativar: "
                "pip install winotify   (ou plyer)"
            )
        return False

    def _try_winotify(self, alert: Alert) -> bool:
        try:
            from winotify import Notification  # type: ignore[import-untyped]
        except ImportError:
            return False
        try:  # pragma: no cover - depende do Windows
            toast = Notification(
                app_id=_APP_NAME,
                title=alert.title,
                msg=alert.message,
                duration="short",
            )
            if alert.url:
                toast.add_actions(label="Abrir item", launch=alert.url)
            toast.show()
            self._desktop_backend = "winotify"
            return True
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("winotify falhou: %s", exc)
            return False

    def _try_plyer(self, alert: Alert) -> bool:
        try:
            from plyer import notification  # type: ignore[import-untyped]
        except ImportError:
            return False
        try:  # pragma: no cover
            notification.notify(
                title=alert.title, message=alert.message, app_name=_APP_NAME, timeout=8
            )
            self._desktop_backend = "plyer"
            return True
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("plyer falhou: %s", exc)
            return False

    # -- Discord ----------------------------------------------------------

    def _send_discord(self, alert: Alert) -> bool:
        """Publica o alerta como *embed* num canal do Discord."""
        import requests

        payload = {
            "username": _APP_NAME,
            "embeds": [
                {
                    "title": alert.title,
                    "description": alert.message,
                    "color": _DISCORD_COLORS.get(alert.level, _DISCORD_COLORS["info"]),
                    "timestamp": alert.created_utc.isoformat(),
                    "footer": {"text": _APP_NAME},
                    **({"url": alert.url} if alert.url else {}),
                }
            ],
        }
        try:
            resposta = requests.post(
                self._settings.discord_webhook_url, json=payload, timeout=10
            )
            if resposta.status_code in (200, 204):
                return True
            _LOGGER.warning(
                "Webhook do Discord respondeu %s: %s",
                resposta.status_code,
                resposta.text[:200],
            )
        except Exception as exc:  # noqa: BLE001 - alerta nunca derruba a coleta
            _LOGGER.warning("Falha ao enviar para o Discord: %s", exc)
        return False


class AlertEngine:
    """Decide **quais** alertas gerar e garante que cada um saia uma vez só."""

    def __init__(
        self, settings: "AppSettings", database: "Database", notifier: Notifier | None = None
    ) -> None:
        self._settings = settings
        self._database = database
        self._notifier = notifier or Notifier(settings)
        #: Cache do perfil horário médio: ``((início, dias), perfil)``.
        self._profile_cache: tuple[tuple[datetime, int], list[float]] | None = None

    # -- Fachada ----------------------------------------------------------

    def process(self, result: CollectionResult) -> list[Alert]:
        """Avalia a coleta e envia o que for novo. Devolve o que foi enviado.

        Chamado logo depois de gravar vendas e saldos, porque a regra de
        "Robux liberados" compara a leitura atual com a anterior no banco.
        """
        if not self._enabled:
            return []

        enviados: list[Alert] = []
        for alerta in self.evaluate(result):
            # `claim_notification` é atômico: só o primeiro a reivindicar envia.
            if self._database.claim_notification(
                alerta.kind, alerta.key, alerta.title, alerta.message
            ):
                self._notifier.send(alerta)
                enviados.append(alerta)
        if enviados:
            _LOGGER.info("%s alerta(s) enviado(s).", len(enviados))
        return enviados

    @property
    def _enabled(self) -> bool:
        """``True`` se existe ao menos um canal de saída configurado."""
        return bool(
            self._settings.desktop_notifications or self._settings.discord_webhook_url
        )

    # -- Regras -----------------------------------------------------------

    def evaluate(self, result: CollectionResult) -> list[Alert]:
        """Aplica todas as regras e devolve os alertas candidatos."""
        alertas: list[Alert] = []
        alertas.extend(self._rule_large_sales(result.sales))
        alertas.extend(self._rule_goal(result))
        alertas.extend(self._rule_released(result.balances))
        alertas.extend(self._rule_session(result.warnings))
        alertas.extend(self._rule_drop(result))
        alertas.extend(self._rule_stalled())
        return alertas

    def _rule_stalled(self) -> list[Alert]:
        """Item que vendia com regularidade e ficou calado.

        O aviso de queda (``drop``) enxerga o total do dia; este enxerga **um
        item**. São situações diferentes: com dez itens vendendo, um deles sair
        do ar mal mexe no total do dia e passa despercebido — mas é receita
        indo embora todo dia até alguém notar.

        A checagem só roda uma vez por dia por item, e a chave inclui a data,
        então um item que continuar parado gera no máximo um aviso diário.
        """
        config = self._settings
        if not config.alert_stalled_items:
            return []

        try:
            parados = self._database.stalled_items(
                silent_days=config.alert_stalled_days,
                min_sales=config.alert_stalled_min_sales,
                tz_name=config.timezone,
                include_pending=config.include_pending,
            )
        except Exception:  # noqa: BLE001 - um alerta não pode derrubar a coleta
            _LOGGER.exception("Falha ao procurar itens parados")
            return []

        hoje = now_utc().strftime("%Y-%m-%d")
        alertas: list[Alert] = []
        for item in parados:
            dinheiro = config.money_text(item["robux"])
            rendia = f"{format_robux(item['robux'])} Robux"
            if dinheiro:
                rendia += f" ({dinheiro})"
            alertas.append(
                Alert(
                    kind="stalled",
                    key=f"{hoje}:{item['chave']}",
                    title=f"'{item['item_name'][:40]}' parou de vender",
                    message=(
                        f"Sem vendas há {item['dias_parado']} dias. Antes disso vendia "
                        f"{item['por_dia']:.1f} vez(es) por dia e rendeu {rendia} no "
                        "período. Vale conferir se o item continua publicado e à venda."
                    ),
                    level="warning",
                    url=item["item_url"],
                )
            )
        return alertas

    def _rule_large_sales(self, sales: Sequence[Sale]) -> list[Alert]:
        """Vendas acima do valor configurado."""
        limite = self._settings.alert_sale_threshold
        if limite <= 0:
            return []
        return [
            Alert(
                kind="sale",
                key=venda.transaction_id,
                title=f"Venda de {format_robux(venda.robux)} Robux",
                message=(
                    f"{venda.item_name} ({venda.item_type})"
                    + (f" — {venda.source_name}" if venda.source_name else "")
                ),
                level="good",
                url=venda.item_url,
                created_utc=venda.created_utc,
            )
            for venda in sales
            if venda.robux >= limite
        ]

    def _rule_goal(self, result: CollectionResult) -> list[Alert]:
        """Meta do período atingida — uma vez por período, não por coleta."""
        meta = self._settings.daily_goal_robux
        total = result.stats.total_robux
        if meta <= 0 or total < meta:
            return []

        # A chave é a data de início do período: no dia seguinte ela muda e a
        # meta pode ser comemorada de novo.
        periodo = result.window_start.strftime("%Y-%m-%d_%H%M")
        return [
            Alert(
                kind="goal",
                key=periodo,
                title=f"Meta batida: {format_robux(total)} Robux",
                message=(
                    f"A meta de {format_robux(meta)} foi alcançada com "
                    f"{result.stats.sale_count} vendas."
                ),
                level="good",
            )
        ]

    def _rule_released(self, balances: Sequence[BalanceSnapshot]) -> list[Alert]:
        """Robux que saíram de "pendente" desde a leitura anterior.

        O sinal é a **queda** do valor pendente entre duas leituras
        consecutivas do mesmo grupo. É informação que o dashboard do Roblox não
        entrega mastigada — ele só mostra o número atual, nunca a variação.
        """
        if not self._settings.alert_pending_released:
            return []

        limite = self._settings.alert_released_threshold
        alertas: list[Alert] = []

        for saldo in balances:
            if not saldo.pending_ok:
                continue
            anterior = self._database.previous_pending(saldo.source_id, saldo.captured_utc)
            if anterior is None:
                continue  # primeira leitura deste grupo: não há com o que comparar
            liberado = anterior - saldo.pending_robux
            if liberado < limite:
                continue

            alertas.append(
                Alert(
                    kind="released",
                    key=f"{saldo.source_id}:{int(saldo.captured_utc.timestamp())}",
                    title=f"{format_robux(liberado)} Robux liberados",
                    message=(
                        f"{saldo.source_name}: pendente caiu de "
                        f"{format_robux(anterior)} para {format_robux(saldo.pending_robux)}. "
                        f"Saldo disponível agora: {format_robux(saldo.robux)}."
                    ),
                    level="good",
                    created_utc=saldo.captured_utc,
                )
            )
        return alertas

    def _rule_drop(self, result: CollectionResult) -> list[Alert]:
        """Dia muito abaixo do ritmo histórico para esta hora.

        A comparação não é contra o total do dia anterior — seria injusta às
        10 h da manhã. É contra o **acumulado esperado até esta mesma hora**,
        calculado a partir da média dos últimos dias hora a hora. Se em média
        já teriam entrado 4.000 Robux às 6 h de dia e entraram 900, algo
        quebrou; se entraram 3.800, é variação normal e nada é enviado.

        Três travas evitam alarme falso:

        * ``alert_drop_min_hours`` — nas primeiras horas o acumulado é pequeno
          e qualquer atraso vira uma queda percentual enorme.
        * ``alert_drop_min_expected`` — sem uma base decente, a média não diz
          nada. Um dia parado seguido de outro não deve gerar alerta.
        * A chave inclui a hora, então no máximo um aviso por hora do dia,
          mesmo com a coleta rodando de 5 em 5 minutos.
        """
        config = self._settings
        if not config.alert_drop_enabled:
            return []

        inicio, fim = result.window_start, result.window_end
        decorrido = (fim - inicio).total_seconds() / 3600.0
        if decorrido < config.alert_drop_min_hours:
            return []

        esperado = self._expected_by_now(inicio, decorrido)
        if esperado < config.alert_drop_min_expected:
            return []

        total = result.stats.total_robux
        queda = (esperado - total) / esperado * 100.0
        if queda < config.alert_drop_percent:
            return []

        dinheiro = config.money_text(esperado - total)
        faltando = f"{format_robux(round(esperado - total))} Robux"
        if dinheiro:
            faltando += f" ({dinheiro})"

        return [
            Alert(
                kind="drop",
                key=f"{inicio:%Y-%m-%d_%H%M}:{int(decorrido)}h",
                title=f"Queda de {queda:.0f}% no ritmo de vendas",
                message=(
                    f"Com {int(decorrido)} h de dia já teriam entrado "
                    f"{format_robux(round(esperado))} Robux, na média dos últimos "
                    f"{config.alert_drop_baseline_days} dias. Entraram "
                    f"{format_robux(total)} — faltam {faltando}. "
                    "Vale conferir se os itens continuam à venda e se todas as "
                    "contas ainda estão autenticadas."
                ),
                level="warning",
                created_utc=fim,
            )
        ]

    def _expected_by_now(self, inicio: datetime, decorrido: float) -> float:
        """Acumulado médio esperado *decorrido* horas depois de *inicio*.

        Interpola a hora em curso: às 6 h 30 conta a 7ª hora pela metade, em
        vez de ignorá-la (o que subestimaria o esperado e escondia quedas) ou
        contá-la inteira (o que criaria uma falsa queda a cada virada de hora).
        """
        perfil = self._profile(inicio)
        if not perfil:
            return 0.0

        cheias = min(int(decorrido), len(perfil))
        esperado = sum(perfil[:cheias])
        if cheias < len(perfil):
            esperado += perfil[cheias] * (decorrido - cheias)
        return esperado

    def _profile(self, inicio: datetime) -> list[float]:
        """Perfil horário médio dos últimos dias, memorizado por período.

        Sem o cache, cada coleta refaria uma consulta por dia da base — sete
        agregações a cada 5 minutos para responder sempre a mesma coisa, já
        que o histórico dos dias fechados não muda no meio do dia de hoje.
        """
        chave = (inicio, self._settings.alert_drop_baseline_days)
        if self._profile_cache and self._profile_cache[0] == chave:
            return self._profile_cache[1]

        perfil = self._database.average_hourly_profile(
            inicio,
            days=self._settings.alert_drop_baseline_days,
            tz_name=self._settings.timezone,
            include_pending=self._settings.include_pending,
        )
        self._profile_cache = (chave, perfil)
        return perfil

    def _rule_session(self, warnings: Sequence[str]) -> list[Alert]:
        """Cookie expirado ou sessão perdida — o erro que trava tudo em silêncio."""
        if not self._settings.alert_session_errors:
            return []

        hoje = now_utc().strftime("%Y-%m-%d")
        alertas: list[Alert] = []
        for aviso in warnings:
            texto = aviso.lower()
            if "sessão expirada" not in texto and "cookie" not in texto:
                continue
            alertas.append(
                Alert(
                    kind="session",
                    # Uma vez por dia por aviso: reavisar a cada 5 min seria ruído.
                    key=f"{hoje}:{aviso[:60]}",
                    title="Sessão do Roblox precisa de atenção",
                    message=aviso,
                    level="warning",
                )
            )
        return alertas
