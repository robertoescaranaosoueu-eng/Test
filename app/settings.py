"""Configuração persistente da aplicação.

As opções ficam num JSON em ``~/.robux_monitor/config.json`` (o caminho do
banco de dados é uma delas, por isso a configuração não pode morar no próprio
banco). O arquivo é gravado com permissão ``0600`` porque guarda os cookies
``.ROBLOSECURITY``, que dão acesso total às contas do Roblox.

Múltiplas contas
----------------
A configuração é organizada em **contas** (:class:`AccountConfig`). Cada conta
tem o seu próprio cookie e a sua própria lista de grupos, porque um cookie só
enxerga os grupos da conta a que pertence. Todas as contas habilitadas são
coletadas na mesma rodada, em paralelo, e os totais aparecem somados na tela —
com a origem identificada em cada venda.

Configurações antigas (de versão única, com um cookie só) são migradas
automaticamente para uma conta chamada "Principal".

Ordem de precedência do cookie de uma conta:
    1. Variável de ambiente ``ROBLOSECURITY`` (só para a primeira conta) ou
       ``ROBLOSECURITY_<ID>`` (para uma conta específica).
    2. Valor salvo no arquivo de configuração.
    3. Importação automática do navegador (botão na interface).
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Final

from . import crypto
from .exceptions import ConfigurationError
from .utils import (
    CURRENCY_SYMBOLS,
    DEFAULT_TIMEZONE,
    WINDOW_MODES,
    compute_window,
    daily_window,
    format_money,
    get_timezone,
    next_reset,
    parse_clock,
)

#: Frequências aceitas no resumo automático.
REPORT_FREQUENCIES: Final[tuple[str, ...]] = ("off", "daily", "weekly")

__all__ = [
    "AccountConfig",
    "REPORT_FREQUENCIES",
    "AppSettings",
    "SettingsManager",
    "CookieProvider",
    "CONFIG_DIR",
    "CONFIG_PATH",
    "DEFAULT_DB_PATH",
    "LOG_PATH",
]

_LOGGER = logging.getLogger(__name__)

CONFIG_DIR: Final[Path] = Path.home() / ".robux_monitor"
CONFIG_PATH: Final[Path] = CONFIG_DIR / "config.json"
DEFAULT_DB_PATH: Final[Path] = CONFIG_DIR / "robux_monitor.db"
LOG_PATH: Final[Path] = CONFIG_DIR / "robux_monitor.log"

#: Prefixo obrigatório do cookie de sessão do Roblox.
COOKIE_PREFIX: Final[str] = "_|WARNING:-DO-NOT-SHARE-THIS."

ENV_COOKIE_VAR: Final[str] = "ROBLOSECURITY"


@dataclass
class AccountConfig:
    """Uma conta do Roblox monitorada, com o seu cookie e os seus grupos.

    Cada cookie ``.ROBLOSECURITY`` pertence a uma conta e só enxerga os grupos
    dessa conta — por isso a lista de grupos vive aqui dentro, e não solta nas
    configurações gerais.
    """

    #: Identificador interno estável (usado para casar vendas com a conta).
    account_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    #: Nome amigável escolhido pelo usuário ("Conta principal", "Alt UGC"…).
    label: str = "Nova conta"
    #: Cookie de sessão desta conta.
    cookie: str = ""
    #: Contas desabilitadas ficam salvas mas não são coletadas.
    enabled: bool = True
    #: Incluir também as vendas da conta pessoal (não só dos grupos).
    monitor_user_account: bool = False
    #: IDs dos grupos monitorados nesta conta.
    group_ids: list[int] = field(default_factory=list)
    #: Cache ``id -> nome`` dos grupos desta conta, só para exibição.
    group_names: dict[str, str] = field(default_factory=dict)
    #: Identidade descoberta no último "Testar conexão" (apenas informativo).
    user_id: int = 0
    user_name: str = ""

    def normalize(self) -> None:
        """Limpa valores inconsistentes (chamado antes de salvar)."""
        self.label = (self.label or "Conta").strip()[:60] or "Conta"
        self.account_id = (self.account_id or uuid.uuid4().hex[:8]).strip()
        self.group_ids = sorted({int(gid) for gid in self.group_ids if int(gid) > 0})
        self.group_names = {
            str(key): str(value) for key, value in (self.group_names or {}).items()
        }

    @property
    def has_targets(self) -> bool:
        """``True`` se a conta tem ao menos uma fonte selecionada."""
        return self.monitor_user_account or bool(self.group_ids)

    @property
    def display_name(self) -> str:
        """Rótulo com a identidade quando ela já é conhecida."""
        return f"{self.label} ({self.user_name})" if self.user_name else self.label

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AccountConfig":
        known = {f.name for f in fields(cls)}
        return cls(**{key: value for key, value in data.items() if key in known})


@dataclass
class AppSettings:
    """Todas as opções configuráveis da aplicação.

    Os valores padrão refletem o pedido original: janela rolante de 24 h,
    fuso ``America/Sao_Paulo`` e atualização automática a cada 5 minutos.
    """

    # --- Coleta ---------------------------------------------------------
    #: Intervalo da atualização automática, em minutos.
    refresh_interval_minutes: int = 5
    #: ``"daily"`` (zera no horário de reinício) ou ``"rolling"`` (últimas N h).
    window_mode: str = "daily"
    #: Horário em que a contagem diária zera, no formato ``"HH:MM"``.
    #:
    #: O padrão é **21:00** porque, no horário de Brasília (UTC−3), esse é o
    #: instante em que dá meia-noite em UTC — e é em UTC que o Roblox vira o
    #: dia. Zerar às 21h faz o total do app bater com o que o Creator Dashboard
    #: mostra; zerar à meia-noite local deixaria as duas contagens três horas
    #: fora de sincronia.
    daily_reset_time: str = "21:00"
    #: Tamanho da janela, em horas — usado apenas no modo ``rolling``.
    window_hours: float = 24.0
    #: Fuso usado para exibir datas e calcular a janela.
    timezone: str = DEFAULT_TIMEZONE
    #: Liga/desliga a atualização automática.
    auto_refresh_enabled: bool = True

    # --- Contas ---------------------------------------------------------
    #: Contas monitoradas, cada uma com o seu cookie e os seus grupos.
    accounts: list[AccountConfig] = field(default_factory=list)
    #: Navegador preferido na importação automática de cookies.
    preferred_browser: str = "auto"
    #: Buscar o saldo atual (Robux disponíveis) de cada grupo a cada coleta.
    fetch_balances: bool = True
    #: Cifrar os cookies em disco com a DPAPI do Windows (ver :mod:`app.crypto`).
    encrypt_cookies: bool = True

    # --- Alertas --------------------------------------------------------
    #: Mostrar notificações do sistema (requer ``winotify`` no Windows).
    desktop_notifications: bool = True
    #: URL do webhook do Discord para onde mandar os alertas ("" = desligado).
    discord_webhook_url: str = ""
    #: Avisar quando uma venda passar deste valor em Robux (0 = desligado).
    alert_sale_threshold: int = 0
    #: Meta de Robux do período; avisa ao bater (0 = sem meta).
    daily_goal_robux: int = 0
    #: Avisar quando o Roblox liberar Robux que estavam pendentes.
    alert_pending_released: bool = True
    #: Valor mínimo de liberação que gera aviso.
    alert_released_threshold: int = 100
    #: Avisar quando uma conta perder a sessão / o cookie expirar.
    alert_session_errors: bool = True
    #: Avisar quando o dia estiver muito abaixo do ritmo normal (ver
    #: :meth:`AlertEngine._rule_drop`). É o alerta que pega o problema que
    #: passa despercebido: não é uma venda estranha, é a **ausência** delas.
    alert_drop_enabled: bool = True
    #: Quanto abaixo do esperado, em %, dispara o aviso de queda.
    alert_drop_percent: int = 50
    #: Não avisa antes de N horas de dia decorridas — cedo demais o ruído
    #: natural de poucas vendas geraria alarme falso todo santo dia.
    alert_drop_min_hours: int = 4
    #: Quantos dias entram na média que serve de referência.
    alert_drop_baseline_days: int = 7
    #: Piso de Robux esperados; abaixo disso a queda não é significativa.
    alert_drop_min_expected: int = 200
    #: Avisar quando um item que vendia com regularidade parar de vender.
    alert_stalled_items: bool = True
    #: Dias de silêncio até um item ser considerado parado.
    alert_stalled_days: int = 5
    #: Vendas mínimas no período de referência para o item "contar" — sem
    #: isto, qualquer item vendido uma vez por acaso viraria alerta.
    alert_stalled_min_sales: int = 6

    # --- Resumo automático ----------------------------------------------
    #: ``"off"``, ``"daily"`` ou ``"weekly"``. O resumo sai pelos mesmos canais
    #: dos alertas (webhook do Discord e/ou notificação do sistema).
    report_frequency: str = "off"
    #: Dia da semana do resumo semanal (0 = segunda, como ``date.weekday()``).
    report_weekday: int = 0
    #: Só usado quando o modo de janela é rolante — no modo diário o resumo sai
    #: quando o dia fecha, que é o instante que de fato encerra a contagem.
    report_time: str = "09:00"
    #: Quantos itens entram na lista de destaques do resumo.
    report_top_items: int = 5

    # --- Filtro de exibição ---------------------------------------------
    #: Grupo em foco na interface. ``0`` = todos somados.
    #:
    #: É só de **exibição**: a coleta continua trazendo tudo, e o banco
    #: continua guardando tudo. Trocar o foco não perde histórico nenhum, e
    #: voltar para "todos" mostra os números completos na hora.
    focus_source_id: int = 0

    # --- Site (painel no navegador e no celular) -------------------------
    #: Subir o site junto com a janela do aplicativo.
    web_enabled: bool = False
    #: Porta do servidor local.
    web_port: int = 8000
    #: Senha do site. **Obrigatória** — o servidor se recusa a subir sem ela,
    #: porque a página mostra faturamento e o túnel a deixa pública.
    web_password: str = ""
    #: Abrir também um túnel do Cloudflare, para acessar de fora de casa.
    web_tunnel: bool = False
    #: Interface de escuta. ``0.0.0.0`` aceita conexões da rede local (é o que
    #: permite abrir do celular pelo Wi-Fi); ``127.0.0.1`` restringe à própria
    #: máquina — use com o túnel, que fala com o servidor por dentro.
    web_host: str = "0.0.0.0"

    # --- Conversão para dinheiro (DevEx) --------------------------------
    #: Mostrar o valor em dinheiro ao lado dos totais em Robux.
    show_money: bool = True
    #: Taxa do DevEx em dólares por 100.000 Robux. O padrão é a taxa vigente
    #: para Robux ganhos a partir de 05/09/2025 (US$ 380 por 100 mil, ou seja
    #: US$ 0,0038 por Robux). É configurável porque o Roblox já mudou esse
    #: número antes e tem faixas diferentes por país e idade.
    devex_usd_per_100k: float = 380.0
    #: Moeda exibida: ``"USD"`` ou ``"BRL"``.
    money_currency: str = "BRL"
    #: Cotação do dólar usada quando a moeda é BRL (0 = não converter).
    usd_to_brl: float = 5.40

    # --- Bandeja / janela ----------------------------------------------
    #: Ao fechar a janela, minimizar para a bandeja em vez de sair.
    minimize_to_tray: bool = True
    #: Iniciar já minimizado na bandeja.
    start_minimized: bool = False

    # --- Campos legados (migrados para `accounts` na primeira carga) -----
    roblosecurity_cookie: str = ""
    monitor_user_account: bool = False
    monitor_group_ids: list[int] = field(default_factory=list)
    group_names: dict[str, str] = field(default_factory=dict)

    # --- Banco / arquivos ----------------------------------------------
    database_path: str = str(DEFAULT_DB_PATH)
    export_directory: str = str(Path.home() / "Documents")

    # --- Comportamento do scraper --------------------------------------
    #: Itens por página (a API aceita 10, 25, 50 ou 100).
    page_size: int = 100
    #: Teto de páginas por alvo — trava de segurança contra loop infinito.
    max_pages: int = 40
    #: Threads usadas para alvos e enriquecimento em paralelo.
    parallel_workers: int = 6
    #: Intervalo mínimo entre requisições (anti rate limit), em segundos.
    min_request_interval: float = 0.35
    #: Buscar o ``AssetTypeId`` de cada item para separar UGC de camisa/calça.
    enrich_asset_types: bool = True
    #: Incluir transações marcadas como pendentes no total.
    include_pending: bool = True
    #: Usar Playwright automaticamente se a API direta falhar.
    use_playwright_fallback: bool = True
    #: Coleta incremental: para a paginação ao reencontrar a última transação
    #: conhecida, em vez de repaginar o período inteiro a cada atualização.
    incremental_collection: bool = True
    #: A cada N coletas, faz uma varredura completa para reconciliar mudanças
    #: em transações antigas (12 × 5 min ≈ 1 hora).
    full_sweep_every: int = 12
    #: Ao abrir, recuperar as vendas do período em que o app ficou fechado.
    backfill_on_start: bool = True
    #: Quantos dias, no máximo, o backfill volta no tempo.
    backfill_max_days: int = 7

    #: Versão do arquivo de configuração, para migrações pontuais.
    config_version: int = 0
    #: Timeout das requisições HTTP, em segundos.
    request_timeout: float = 20.0

    # --- Interface ------------------------------------------------------
    appearance_mode: str = "dark"
    color_theme: str = "blue"

    # -- Contas -----------------------------------------------------------

    #: Versão atual do formato de configuração (ver :meth:`migrate_config`).
    CURRENT_CONFIG_VERSION: Final[int] = 1

    def migrate_config(self) -> list[str]:
        """Aplica migrações pontuais na configuração já salva.

        Devolve a lista de mudanças feitas, para o chamador poder avisar o
        usuário — mexer no comportamento sem dizer nada seria pior do que não
        migrar.
        """
        mudancas: list[str] = []

        if self.config_version < 1:
            # v1: o reinício diário passou de meia-noite local para 21:00, que
            # é meia-noite em UTC no horário de Brasília — o instante em que o
            # Roblox vira o dia. Só migra quem estava no padrão antigo: quem
            # escolheu um horário próprio tem a escolha respeitada.
            if self.daily_reset_time == "00:00" and self.timezone == DEFAULT_TIMEZONE:
                self.daily_reset_time = "21:00"
                mudancas.append(
                    "O reinício diário passou de 00:00 para 21:00, que é quando o "
                    "Roblox vira o dia (meia-noite UTC). O histórico foi refeito "
                    "com o novo limite."
                )
            self.config_version = 1

        return mudancas

    def migrate_legacy(self) -> bool:
        """Move a configuração antiga (cookie único) para uma conta.

        Roda uma vez, na primeira carga após a atualização. Devolve ``True``
        se algo foi migrado — para o chamador saber que vale salvar de volta.
        """
        if self.accounts or not (self.roblosecurity_cookie or self.monitor_group_ids):
            return False

        self.accounts = [
            AccountConfig(
                label="Principal",
                cookie=self.roblosecurity_cookie,
                monitor_user_account=self.monitor_user_account,
                group_ids=list(self.monitor_group_ids),
                group_names=dict(self.group_names),
            )
        ]
        self.roblosecurity_cookie = ""
        self.monitor_group_ids = []
        self.group_names = {}
        self.monitor_user_account = False
        _LOGGER.info("Configuração antiga migrada para a conta 'Principal'.")
        return True

    @property
    def enabled_accounts(self) -> list[AccountConfig]:
        """Contas habilitadas que têm cookie e ao menos uma fonte marcada."""
        return [
            account
            for account in self.accounts
            if account.enabled and account.cookie.strip() and account.has_targets
        ]

    def account_by_id(self, account_id: str) -> AccountConfig | None:
        """Busca uma conta pelo identificador interno."""
        return next((a for a in self.accounts if a.account_id == account_id), None)

    def add_account(self, label: str = "") -> AccountConfig:
        """Cria e registra uma conta nova, com rótulo único."""
        existing = {account.label for account in self.accounts}
        name = label.strip() or "Nova conta"
        if name in existing:
            index = 2
            while f"{name} {index}" in existing:
                index += 1
            name = f"{name} {index}"
        account = AccountConfig(label=name)
        self.accounts.append(account)
        return account

    def remove_account(self, account_id: str) -> bool:
        """Remove uma conta. Devolve ``True`` se ela existia."""
        before = len(self.accounts)
        self.accounts = [a for a in self.accounts if a.account_id != account_id]
        return len(self.accounts) != before

    # -- Validação --------------------------------------------------------

    def validate(self) -> list[str]:
        """Corrige valores fora de faixa e devolve a lista de avisos gerados."""
        warnings: list[str] = []
        self.migrate_legacy()

        if self.refresh_interval_minutes < 1:
            warnings.append("Intervalo mínimo é 1 minuto; ajustado.")
            self.refresh_interval_minutes = 1
        elif self.refresh_interval_minutes > 720:
            warnings.append("Intervalo máximo é 720 minutos; ajustado.")
            self.refresh_interval_minutes = 720

        if not 0 < self.window_hours <= 24 * 30:
            warnings.append("Janela fora da faixa (0 < h <= 720); ajustada para 24 h.")
            self.window_hours = 24.0

        if self.window_mode not in WINDOW_MODES:
            warnings.append(
                f"Modo de janela {self.window_mode!r} desconhecido; usando 'daily'."
            )
            self.window_mode = "daily"

        # Normaliza para "HH:MM" — aceita "6", "6h30", "06.30" digitados na tela.
        hour, minute = parse_clock(self.daily_reset_time)
        normalized = f"{hour:02d}:{minute:02d}"
        if normalized != self.daily_reset_time:
            if not self.daily_reset_time.strip().startswith(f"{hour:02d}"):
                warnings.append(
                    f"Horário de reinício ajustado para {normalized}."
                )
            self.daily_reset_time = normalized

        try:
            get_timezone(self.timezone)
        except ConfigurationError:
            warnings.append(f"Fuso {self.timezone!r} inválido; usando {DEFAULT_TIMEZONE}.")
            self.timezone = DEFAULT_TIMEZONE

        if self.page_size not in (10, 25, 50, 100):
            warnings.append("page_size deve ser 10, 25, 50 ou 100; ajustado para 100.")
            self.page_size = 100

        self.alert_sale_threshold = max(0, int(self.alert_sale_threshold))
        self.daily_goal_robux = max(0, int(self.daily_goal_robux))
        self.alert_released_threshold = max(1, int(self.alert_released_threshold))
        self.alert_drop_percent = max(5, min(int(self.alert_drop_percent), 95))
        self.alert_drop_min_hours = max(1, min(int(self.alert_drop_min_hours), 23))
        self.alert_drop_baseline_days = max(2, min(int(self.alert_drop_baseline_days), 60))
        self.alert_drop_min_expected = max(0, int(self.alert_drop_min_expected))
        self.alert_stalled_days = max(2, min(int(self.alert_stalled_days), 60))
        self.alert_stalled_min_sales = max(2, int(self.alert_stalled_min_sales))
        self.report_time = f"{parse_clock(self.report_time)[0]:02d}:{parse_clock(self.report_time)[1]:02d}"
        self.report_weekday = max(0, min(int(self.report_weekday), 6))
        if self.report_frequency not in REPORT_FREQUENCIES:
            warnings.append(
                f"Frequência de relatório {self.report_frequency!r} desconhecida; desligada."
            )
            self.report_frequency = "off"

        self.focus_source_id = max(0, int(self.focus_source_id))

        self.web_port = max(1024, min(int(self.web_port), 65535))
        self.web_password = (self.web_password or "").strip()
        if self.web_host not in ("0.0.0.0", "127.0.0.1"):
            warnings.append(
                f"Interface {self.web_host!r} inválida para o site; usando 0.0.0.0."
            )
            self.web_host = "0.0.0.0"
        if self.web_enabled and not self.web_password:
            warnings.append(
                "O site precisa de uma senha para subir. Defina uma em Ajustes → Site."
            )
            self.web_enabled = False
        if self.web_enabled and len(self.web_password) < 6:
            warnings.append(
                "A senha do site tem menos de 6 caracteres — com o túnel ligado, "
                "o endereço é público. Vale usar uma senha maior."
            )

        self.devex_usd_per_100k = max(0.0, float(self.devex_usd_per_100k))
        self.usd_to_brl = max(0.0, float(self.usd_to_brl))
        self.money_currency = str(self.money_currency or "USD").upper()
        if self.money_currency not in CURRENCY_SYMBOLS:
            warnings.append(
                f"Moeda {self.money_currency!r} não suportada; usando USD."
            )
            self.money_currency = "USD"
        if self.money_currency == "BRL" and self.usd_to_brl <= 0:
            warnings.append(
                "Cotação do dólar não informada; os valores serão mostrados em USD."
            )
            self.money_currency = "USD"
        self.discord_webhook_url = (self.discord_webhook_url or "").strip()
        if self.discord_webhook_url and not self.discord_webhook_url.startswith("https://"):
            warnings.append("URL do webhook do Discord inválida; alerta desativado.")
            self.discord_webhook_url = ""

        self.full_sweep_every = max(1, min(int(self.full_sweep_every), 1000))
        self.max_pages = max(1, min(self.max_pages, 500))
        self.parallel_workers = max(1, min(self.parallel_workers, 16))
        self.min_request_interval = max(0.0, min(self.min_request_interval, 5.0))
        self.request_timeout = max(5.0, min(self.request_timeout, 120.0))

        seen_ids: set[str] = set()
        for account in self.accounts:
            account.normalize()
            if account.account_id in seen_ids:  # colisão: gera um novo
                account.account_id = uuid.uuid4().hex[:8]
            seen_ids.add(account.account_id)

        if not self.accounts:
            warnings.append("Nenhuma conta cadastrada. Adicione uma na aba Configurações.")
        elif not self.enabled_accounts:
            warnings.append(
                "Nenhuma conta ativa e completa: cada conta precisa de cookie e de "
                "ao menos um grupo (ou da conta pessoal marcada)."
            )
        return warnings

    # -- Conveniências ----------------------------------------------------

    @property
    def refresh_interval_ms(self) -> int:
        """Intervalo de atualização em milissegundos (para ``widget.after``)."""
        return int(self.refresh_interval_minutes * 60 * 1000)

    @property
    def is_daily(self) -> bool:
        """``True`` quando a contagem zera no horário de reinício."""
        return self.window_mode == "daily"

    @property
    def focus(self) -> int | None:
        """O ``source_id`` em foco, no formato que o banco espera.

        A configuração guarda ``0`` para "todos" porque é um inteiro simples de
        serializar em JSON; as consultas esperam ``None``. A conversão fica
        aqui, num lugar só, para não haver dois jeitos de dizer a mesma coisa
        espalhados pelo código.
        """
        return self.focus_source_id or None

    # -- Conversão para dinheiro (DevEx) ----------------------------------

    @property
    def devex_rate(self) -> float:
        """Dólares por **um** Robux (a taxa publicada é por 100 mil)."""
        return self.devex_usd_per_100k / 100_000.0

    def robux_to_money(self, robux: float | int | None) -> float:
        """Converte Robux para a moeda configurada.

        O caminho é sempre ``Robux → USD → moeda de exibição``, porque a taxa
        do DevEx é publicada em dólar. Converter para real é uma segunda
        multiplicação, com uma cotação que o usuário controla — nada aqui
        consulta a internet, então o número nunca fica travado esperando rede.
        """
        if not robux or self.devex_usd_per_100k <= 0:
            return 0.0
        usd = float(robux) * self.devex_rate
        if self.money_currency == "BRL" and self.usd_to_brl > 0:
            return usd * self.usd_to_brl
        return usd

    def money_text(
        self, robux: float | int | None, *, decimals: int | None = None
    ) -> str:
        """``robux`` já convertido e formatado (``US$ 47,50``).

        Devolve ``""`` quando a exibição em dinheiro está desligada, para o
        chamador poder concatenar sem precisar de ``if``.
        """
        if not self.show_money or self.devex_usd_per_100k <= 0:
            return ""
        valor = self.robux_to_money(robux)
        if decimals is None:
            # Acima de mil, os centavos só atrapalham a leitura do cartão.
            decimals = 0 if abs(valor) >= 1000 else 2
        return format_money(valor, self.money_currency, decimals=decimals)

    @property
    def money_symbol(self) -> str:
        """Símbolo da moeda de exibição (``US$`` / ``R$``)."""
        return CURRENCY_SYMBOLS.get(self.money_currency, self.money_currency)

    def current_window(self, reference: Any = None) -> tuple[Any, Any]:
        """Janela ``(início, fim)`` vigente, já no fuso configurado.

        Ponto único de verdade: interface, scraper e banco chamam este método,
        então nunca acontece de uma tela usar um critério e outra usar outro.
        """
        return compute_window(
            self.window_mode,
            self.window_hours,
            self.daily_reset_time,
            self.timezone,
            reference=reference,
        )

    def previous_window(self, reference: Any = None) -> tuple[Any, Any]:
        """Janela do período **anterior** — "ontem", pelo mesmo limite de hoje.

        Com reinício às 21:00, isto devolve das 21:00 de anteontem às 21:00 de
        ontem: exatamente o dia que o Roblox fechou.

        O cálculo parte do instante imediatamente antes do início de hoje e
        pergunta "que período contém isto?", em vez de simplesmente subtrair
        24 horas. A diferença aparece em fusos com horário de verão, onde um
        dia pode ter 23 ou 25 horas — subtrair 24 h fixas deslocaria o limite.
        """
        from datetime import timedelta

        inicio_atual, _ = self.current_window(reference=reference)

        if self.is_daily:
            # Pergunta "que período contém o instante logo antes de hoje?".
            inicio_anterior, _ = daily_window(
                self.daily_reset_time,
                self.timezone,
                reference=inicio_atual - timedelta(seconds=1),
            )
        else:
            inicio_anterior = inicio_atual - timedelta(hours=self.window_hours)

        return inicio_anterior, inicio_atual

    def next_reset_at(self, reference: Any = None) -> Any:
        """Próximo instante em que a contagem zera (``None`` no modo rolante)."""
        if not self.is_daily:
            return None
        return next_reset(self.daily_reset_time, self.timezone, reference=reference)

    @property
    def window_description(self) -> str:
        """Descrição curta do modo, para títulos e legendas."""
        if self.is_daily:
            return (
                "hoje" if self.daily_reset_time == "00:00"
                else f"desde {self.daily_reset_time}"
            )
        horas = f"{self.window_hours:g}"
        return f"últimas {horas} h"

    @property
    def database_file(self) -> Path:
        return Path(self.database_path).expanduser()

    @property
    def export_dir(self) -> Path:
        return Path(self.export_directory).expanduser()

    def to_dict(self) -> dict[str, Any]:
        """Serializa para JSON (``asdict`` já converte as contas aninhadas)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        """Cria uma instância ignorando chaves desconhecidas (compatibilidade)."""
        known = {f.name for f in fields(cls)}
        clean = {key: value for key, value in data.items() if key in known}
        # `accounts` vem do JSON como lista de dicionários.
        clean["accounts"] = [
            AccountConfig.from_dict(entry) if isinstance(entry, dict) else entry
            for entry in (clean.get("accounts") or [])
        ]
        settings = cls(**clean)
        settings.migrate_legacy()
        return settings


class SettingsManager:
    """Carrega, valida e persiste :class:`AppSettings` em disco.

    É thread-safe: a UI pode salvar enquanto a thread de coleta lê.
    """

    def __init__(self, config_path: Path | None = None) -> None:
        self._path = Path(config_path or CONFIG_PATH).expanduser()
        self._lock = threading.RLock()
        self._settings = self.load()

    # -- Acesso -----------------------------------------------------------

    @property
    def path(self) -> Path:
        return self._path

    @property
    def settings(self) -> AppSettings:
        """Instância atual (mutável; chame :meth:`save` após alterar)."""
        with self._lock:
            return self._settings

    # -- Persistência -----------------------------------------------------

    @property
    def pending_messages(self) -> list[str]:
        """Avisos de migração gerados na última carga, para a interface mostrar."""
        return list(self._messages)

    def load(self) -> AppSettings:
        """Lê o JSON de configuração; devolve os padrões se não existir."""
        self._messages: list[str] = []
        with self._lock:
            if not self._path.exists():
                _LOGGER.info("Configuração não encontrada; usando padrões (%s)", self._path)
                settings = AppSettings()
            else:
                try:
                    raw = json.loads(self._path.read_text(encoding="utf-8"))
                    settings = AppSettings.from_dict(raw)
                    self._decrypt_cookies(settings)
                    _LOGGER.info("Configuração carregada de %s", self._path)
                except (json.JSONDecodeError, OSError, TypeError) as exc:
                    _LOGGER.error("Falha ao ler configuração (%s); usando padrões.", exc)
                    settings = AppSettings()

            self._messages = settings.migrate_config()
            for mensagem in self._messages:
                _LOGGER.info("Migração de configuração: %s", mensagem)

            for warning in settings.validate():
                _LOGGER.warning("Configuração: %s", warning)

            self._settings = settings
            if self._messages and self._path.exists():
                self.save(settings)
            return settings

    def save(self, settings: AppSettings | None = None) -> list[str]:
        """Valida e grava a configuração. Devolve os avisos da validação."""
        with self._lock:
            target = settings or self._settings
            warnings = target.validate()
            self._path.parent.mkdir(parents=True, exist_ok=True)

            temp = self._path.with_suffix(".tmp")
            temp.write_text(
                json.dumps(self._serializable(target), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            temp.replace(self._path)
            self._harden_permissions()

            self._settings = target
            _LOGGER.info("Configuração salva em %s", self._path)
            return warnings

    def update(self, **changes: Any) -> list[str]:
        """Aplica alterações pontuais e salva de uma vez."""
        with self._lock:
            for key, value in changes.items():
                if hasattr(self._settings, key):
                    setattr(self._settings, key, value)
                else:
                    _LOGGER.warning("Opção desconhecida ignorada: %s", key)
            return self.save()

    @staticmethod
    def _decrypt_cookies(settings: AppSettings) -> None:
        """Traz os cookies para texto puro **em memória**, logo após ler o disco.

        A partir daí o resto da aplicação nunca precisa saber que existe
        criptografia: quem lida com isso é só esta classe, nas bordas.
        """
        for account in settings.accounts:
            if crypto.is_protected(account.cookie):
                aberto = crypto.unprotect(account.cookie)
                if not aberto:
                    _LOGGER.warning(
                        "Cookie da conta '%s' não pôde ser decifrado nesta máquina.",
                        account.label,
                    )
                account.cookie = aberto

    @staticmethod
    def _serializable(settings: AppSettings) -> dict[str, Any]:
        """Dicionário pronto para o JSON, com os cookies cifrados.

        Só a cópia serializada é cifrada — o objeto em memória continua com o
        valor legível, senão a interface mostraria o blob no lugar do cookie.
        """
        data = settings.to_dict()
        if not settings.encrypt_cookies or not crypto.is_available():
            return data
        for entrada in data.get("accounts", []):
            cookie = entrada.get("cookie") or ""
            if cookie:
                entrada["cookie"] = crypto.protect(cookie)
        return data

    def _harden_permissions(self) -> None:
        """Restringe o arquivo ao usuário atual (o cookie mora aqui)."""
        try:
            os.chmod(self._path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:  # pragma: no cover - Windows/FS sem suporte
            _LOGGER.debug("Não foi possível ajustar permissões de %s", self._path)


class CookieProvider:
    """Resolve o cookie ``.ROBLOSECURITY`` de cada conta."""

    #: Navegadores tentados na importação automática, em ordem.
    BROWSERS: Final[tuple[str, ...]] = (
        "chrome",
        "edge",
        "brave",
        "firefox",
        "opera",
        "chromium",
        "vivaldi",
    )

    def __init__(self, settings: AppSettings) -> None:
        self._settings = settings

    def resolve_for(self, account: AccountConfig) -> str:
        """Cookie efetivo de *account*, seguindo a ordem de precedência.

        A variável ``ROBLOSECURITY_<ID>`` (onde ``<ID>`` é o ``account_id``, em
        maiúsculas) tem prioridade sobre o valor salvo. Para a primeira conta da
        lista, ``ROBLOSECURITY`` sozinha também vale — mantendo compatibilidade
        com quem já usava a variável antes do suporte a múltiplas contas.

        Raises:
            InvalidCookieError: se nenhuma fonte tiver um cookie utilizável.
        """
        from .exceptions import InvalidCookieError  # import local: evita ciclo

        specific = os.environ.get(f"{ENV_COOKIE_VAR}_{account.account_id.upper()}", "").strip()
        if specific:
            _LOGGER.debug("Cookie de %s obtido de variável de ambiente.", account.label)
            return self.sanitize(specific)

        is_first = bool(self._settings.accounts) and self._settings.accounts[0] is account
        if is_first:
            generic = os.environ.get(ENV_COOKIE_VAR, "").strip()
            if generic:
                _LOGGER.debug("Cookie obtido da variável de ambiente %s", ENV_COOKIE_VAR)
                return self.sanitize(generic)

        stored = (account.cookie or "").strip()
        if stored:
            return self.sanitize(stored)

        raise InvalidCookieError(
            f"A conta '{account.label}' está sem cookie. Cole o .ROBLOSECURITY dela "
            "na aba Configurações ou use o botão 'Importar do navegador'."
        )

    @staticmethod
    def sanitize(raw: str) -> str:
        """Limpa o valor colado pelo usuário.

        Aceita tanto o valor puro quanto o formato ``.ROBLOSECURITY=valor;``
        copiado do DevTools, e remove aspas/espaços acidentais.
        """
        value = (raw or "").strip().strip('"').strip("'")
        if value.lower().startswith(".roblosecurity="):
            value = value.split("=", 1)[1]
        return value.strip().rstrip(";").strip()

    @staticmethod
    def looks_valid(cookie: str) -> bool:
        """Checagem barata de formato antes de gastar uma requisição."""
        cookie = (cookie or "").strip()
        return len(cookie) > 100 and cookie.startswith(COOKIE_PREFIX[:20])

    def from_browser(self, browser: str | None = None) -> str:
        """Importa o cookie do navegador local usando ``browser_cookie3``.

        A dependência é opcional e importada só aqui: quem preferir colar o
        cookie manualmente não precisa instalá-la.

        Raises:
            ConfigurationError: biblioteca ausente ou cookie não encontrado.
        """
        try:
            import browser_cookie3  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ConfigurationError(
                "Para importar cookies automaticamente instale a dependência opcional:\n"
                "    pip install browser-cookie3"
            ) from exc

        choice = (browser or self._settings.preferred_browser or "auto").lower()
        candidates = self.BROWSERS if choice == "auto" else (choice,)
        errors: list[str] = []

        for name in candidates:
            loader = getattr(browser_cookie3, name, None)
            if loader is None:
                continue
            try:
                jar = loader(domain_name=".roblox.com")
                for cookie in jar:
                    if cookie.name == ".ROBLOSECURITY" and cookie.value:
                        _LOGGER.info("Cookie importado do navegador: %s", name)
                        return self.sanitize(cookie.value)
            except Exception as exc:  # noqa: BLE001 - cada navegador falha à sua maneira
                errors.append(f"{name}: {exc}")
                continue

        detail = "\n".join(errors[:4]) or "nenhum navegador retornou o cookie"
        raise ConfigurationError(
            "Não foi possível importar o cookie do navegador.\n"
            "Verifique se você está logado em roblox.com e se o navegador está fechado.\n"
            f"Detalhes: {detail}"
        )
