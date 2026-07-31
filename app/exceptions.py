"""Hierarquia de exceções da aplicação.

Cada erro previsto no fluxo de coleta tem um tipo próprio para que a UI possa
exibir uma mensagem amigável e decidir se vale a pena tentar novamente.
"""

from __future__ import annotations

__all__ = [
    "RobuxMonitorError",
    "ConfigurationError",
    "AuthenticationError",
    "SessionExpiredError",
    "InvalidCookieError",
    "PermissionDeniedError",
    "NetworkUnavailableError",
    "RateLimitError",
    "ApiStructureError",
    "ScraperError",
]


class RobuxMonitorError(Exception):
    """Erro base. Toda exceção da aplicação herda daqui."""

    #: Mensagem amigável exibida ao usuário final na interface.
    user_message: str = "Ocorreu um erro inesperado."

    def __init__(self, message: str = "", *, user_message: str | None = None) -> None:
        super().__init__(message or self.user_message)
        if user_message is not None:
            self.user_message = user_message
        elif message:
            self.user_message = message


class ConfigurationError(RobuxMonitorError):
    """Configuração ausente ou inválida (ex.: nenhum grupo selecionado)."""

    user_message = "Configuração inválida. Revise a aba Configurações."


class AuthenticationError(RobuxMonitorError):
    """Falha genérica de autenticação (HTTP 401)."""

    user_message = "Falha de autenticação no Roblox. Verifique seu cookie."


class SessionExpiredError(AuthenticationError):
    """O cookie era válido, mas a sessão expirou/foi invalidada."""

    user_message = (
        "Sessão expirada. Faça login novamente no Roblox e reimporte o cookie "
        ".ROBLOSECURITY nas Configurações."
    )


class InvalidCookieError(AuthenticationError):
    """O cookie informado está mal formatado ou não pertence a nenhuma sessão."""

    user_message = (
        "Cookie .ROBLOSECURITY inválido ou vazio. Cole o valor completo do cookie "
        "(ele começa com '_|WARNING:-DO-NOT-SHARE-THIS...')."
    )


class PermissionDeniedError(RobuxMonitorError):
    """HTTP 403: a conta não pode ver as finanças do alvo (grupo)."""

    user_message = (
        "Sem permissão para ver as finanças deste grupo. É necessário ter a "
        "permissão 'Ver finanças do grupo' (geralmente dono ou admin)."
    )


class NetworkUnavailableError(RobuxMonitorError):
    """Sem internet, DNS falhando ou timeout de conexão."""

    user_message = "Sem conexão com a internet. Verifique sua rede e tente novamente."


class RateLimitError(RobuxMonitorError):
    """HTTP 429: excesso de requisições."""

    user_message = "O Roblox limitou as requisições (rate limit). Aguarde alguns instantes."

    def __init__(self, message: str = "", *, retry_after: float = 30.0) -> None:
        super().__init__(message)
        #: Segundos sugeridos de espera antes de nova tentativa.
        self.retry_after = retry_after


class ApiStructureError(RobuxMonitorError):
    """A resposta da API não tem o formato esperado (a página/API mudou)."""

    user_message = (
        "A estrutura da API do Roblox parece ter mudado. O aplicativo continuará "
        "funcionando com os campos que conseguiu reconhecer."
    )


class ScraperError(RobuxMonitorError):
    """Erro genérico durante a coleta."""

    user_message = "Não foi possível coletar as vendas."
