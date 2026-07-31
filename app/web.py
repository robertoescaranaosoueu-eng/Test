"""Servidor web: o mesmo painel, aberto no navegador e no celular.

Por que existe
--------------
A janela do CustomTkinter só existe na máquina onde o aplicativo roda. Este
módulo publica os mesmos números por HTTP, numa página pensada para tela de
celular — e, com o túnel do Cloudflare (:mod:`app.tunnel`), acessível de
qualquer lugar sem mexer no roteador.

Sem dependências novas
----------------------
Usa ``http.server`` da biblioteca padrão. Um Flask ou FastAPI daria mais
conforto, mas custaria uma dependência a mais para servir seis rotas — e o
aplicativo é distribuído como ``.exe``, onde cada pacote extra vira megabyte no
instalador.

Segurança
---------
O site mostra faturamento. Ele **nunca** sobe sem senha: se nenhuma estiver
configurada, o servidor se recusa a iniciar. A sessão é um cookie assinado com
HMAC-SHA256 sobre um segredo aleatório gerado na primeira execução — o cookie
não pode ser forjado sem esse segredo, e a comparação da senha é feita em tempo
constante (:func:`hmac.compare_digest`).

O que o site **não** faz
------------------------
Não mostra nem transporta o cookie do Roblox, e não tem nenhuma rota que mude
configuração. É um painel só de leitura: o pior que alguém com a senha
consegue é ver quanto você faturou.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import parse_qs, urlparse

from .web_page import PAGE_HTML as _PAGE_HTML
# ``build_payload`` mora em :mod:`app.web_data`, e não aqui, porque não é
# assunto de servidor: é o mesmo pacote de dados que o modo nuvem publica como
# arquivo estático, sem servidor nenhum. Reexportado para quem já importava
# daqui.
from .web_data import build_payload
from .utils import now_utc

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = ["WebServer", "build_payload", "PAGE_HTML"]

_LOGGER = logging.getLogger(__name__)

#: Validade do cookie de sessão. Trinta dias é o que faz o site parecer um
#: aplicativo: você digita a senha uma vez e não pensa mais nisso.
_SESSION_DAYS: Final[int] = 30

#: Nome do cookie. Prefixado para não colidir com nada de outro site que por
#: acaso esteja no mesmo domínio do túnel.
_COOKIE: Final[str] = "robux_sessao"


# ---------------------------------------------------------------------------
# Sessão
# ---------------------------------------------------------------------------


class _Sessions:
    """Cookies assinados com HMAC, sem estado no servidor.

    Guardar sessões numa lista em memória funcionaria, mas todas cairiam a cada
    reinício do aplicativo — e o objetivo é justamente você não ter de digitar a
    senha de novo. Um cookie assinado sobrevive ao reinício sem o servidor
    precisar lembrar de nada.
    """

    def __init__(self, secret: bytes) -> None:
        self._secret = secret

    def issue(self) -> str:
        """Cria um token válido por :data:`_SESSION_DAYS` dias."""
        expira = int((now_utc() + timedelta(days=_SESSION_DAYS)).timestamp())
        return f"{expira}.{self._assinar(expira)}"

    def valid(self, token: str | None) -> bool:
        if not token or "." not in token:
            return False
        cru, _, assinatura = token.partition(".")
        try:
            expira = int(cru)
        except ValueError:
            return False
        if expira < int(now_utc().timestamp()):
            return False
        return hmac.compare_digest(assinatura, self._assinar(expira))

    def _assinar(self, expira: int) -> str:
        return hmac.new(
            self._secret, str(expira).encode("ascii"), hashlib.sha256
        ).hexdigest()


# ---------------------------------------------------------------------------
# Servidor
# ---------------------------------------------------------------------------


class WebServer:
    """Sobe o painel HTTP numa thread própria.

    Não coleta nada: lê o mesmo banco que a coleta grava. Quem coleta é a
    janela do aplicativo (ou o laço do modo ``--web`` no terminal). Isso mantém
    o servidor sem estado e permite mais de um leitor ao mesmo tempo — o SQLite
    em modo WAL aceita leituras concorrentes sem travar a escrita.
    """

    def __init__(
        self,
        settings: "AppSettings",
        database: "Database",
        *,
        host: str = "0.0.0.0",
        port: int = 8000,
        password: str = "",
    ) -> None:
        senha = password or settings.web_password
        if not senha:
            raise ValueError(
                "O site precisa de uma senha. Defina uma em Ajustes → Site "
                "(ou use --senha na linha de comando)."
            )

        self._settings = settings
        self._database = database
        self._host = host
        self._port = port
        self._password = senha
        self._sessions = _Sessions(self._segredo())
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- Ciclo de vida ----------------------------------------------------

    def _segredo(self) -> bytes:
        """Segredo de assinatura, gerado uma vez e guardado no banco.

        Fica no banco e não na configuração porque a configuração é um JSON
        que o usuário edita à mão — um segredo lá dentro convidaria a ser
        copiado junto num backup e compartilhado sem querer.
        """
        guardado = self._database.get_setting("web_secret")
        if not guardado:
            guardado = secrets.token_hex(32)
            self._database.set_setting("web_secret", guardado)
        return guardado.encode("ascii")

    def start(self) -> None:
        """Sobe o servidor em segundo plano."""
        if self._server is not None:
            return
        handler = _make_handler(self)
        self._server = ThreadingHTTPServer((self._host, self._port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="web", daemon=True
        )
        self._thread.start()
        _LOGGER.info("Site no ar em http://%s:%s", self._host, self._port)

    def stop(self) -> None:
        if self._server is None:
            return
        self._server.shutdown()
        self._server.server_close()
        self._server = None
        self._thread = None
        _LOGGER.info("Site encerrado.")

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        """Porta de fato em uso (útil quando a configurada estava ocupada)."""
        if self._server is not None:
            return int(self._server.server_address[1])
        return self._port

    @property
    def local_url(self) -> str:
        return f"http://localhost:{self.port}"

    def lan_url(self) -> str:
        """Endereço acessível de outro aparelho na mesma rede."""
        import socket

        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sonda:
                # Não envia nada: só faz o sistema escolher a interface de saída
                # e revelar qual IP local ele usaria.
                sonda.connect(("10.255.255.255", 1))
                ip = sonda.getsockname()[0]
        except OSError:  # pragma: no cover - máquina sem rede
            ip = "127.0.0.1"
        return f"http://{ip}:{self.port}"

    # -- Uso pelo manipulador ---------------------------------------------

    def check_password(self, tentativa: str) -> bool:
        """Compara em tempo constante, para não vazar o tamanho pelo relógio."""
        return hmac.compare_digest(tentativa, self._password)

    @property
    def sessions(self) -> _Sessions:
        return self._sessions

    def payload(self) -> dict[str, Any]:
        return build_payload(self._settings, self._database)


def _make_handler(servidor: WebServer) -> type[BaseHTTPRequestHandler]:
    """Cria o manipulador já amarrado a esta instância do servidor."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "RobuxMonitor"
        sys_version = ""

        # -- Utilidades ---------------------------------------------------

        def log_message(self, formato: str, *args: Any) -> None:
            # O padrão escreve em stderr e polui o terminal a cada requisição.
            _LOGGER.debug("web: " + formato, *args)

        def _cookie(self) -> str | None:
            bruto = self.headers.get("Cookie", "")
            for parte in bruto.split(";"):
                nome, _, valor = parte.strip().partition("=")
                if nome == _COOKIE:
                    return valor
            return None

        @property
        def _autenticado(self) -> bool:
            return servidor.sessions.valid(self._cookie())

        def _responder(
            self,
            corpo: bytes,
            *,
            status: int = HTTPStatus.OK,
            tipo: str = "text/html; charset=utf-8",
            cabecalhos: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", tipo)
            self.send_header("Content-Length", str(len(corpo)))
            # O painel é privado: nada de cache em proxy nenhum.
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for chave, valor in (cabecalhos or {}).items():
                self.send_header(chave, valor)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(corpo)

        def _redirecionar(self, destino: str, cabecalhos: dict[str, str] | None = None) -> None:
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", destino)
            for chave, valor in (cabecalhos or {}).items():
                self.send_header(chave, valor)
            self.send_header("Content-Length", "0")
            self.end_headers()

        # -- Rotas --------------------------------------------------------

        def do_GET(self) -> None:  # noqa: N802 - nome exigido pela biblioteca
            rota = urlparse(self.path).path.rstrip("/") or "/"

            if rota == "/login":
                erro = "erro" in parse_qs(urlparse(self.path).query)
                self._responder(_login_html(erro).encode("utf-8"))
                return

            if rota == "/sair":
                self._redirecionar(
                    "/login",
                    {"Set-Cookie": f"{_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax"},
                )
                return

            if not self._autenticado:
                if rota.startswith("/api"):
                    self._responder(
                        b'{"erro":"nao autenticado"}',
                        status=HTTPStatus.UNAUTHORIZED,
                        tipo="application/json; charset=utf-8",
                    )
                else:
                    self._redirecionar("/login")
                return

            if rota == "/":
                self._responder(PAGE_HTML.encode("utf-8"))
                return

            if rota == "/api/dados":
                try:
                    corpo = json.dumps(
                        servidor.payload(), ensure_ascii=False, default=str
                    ).encode("utf-8")
                except Exception as exc:  # noqa: BLE001
                    _LOGGER.exception("Falha ao montar os dados do site")
                    corpo = json.dumps({"erro": str(exc)}).encode("utf-8")
                    self._responder(
                        corpo,
                        status=HTTPStatus.INTERNAL_SERVER_ERROR,
                        tipo="application/json; charset=utf-8",
                    )
                    return
                self._responder(corpo, tipo="application/json; charset=utf-8")
                return

            self._responder(b"Nao encontrado", status=HTTPStatus.NOT_FOUND,
                            tipo="text/plain; charset=utf-8")

        do_HEAD = do_GET  # noqa: N815

        def do_POST(self) -> None:  # noqa: N802
            if urlparse(self.path).path.rstrip("/") != "/login":
                self._responder(b"Nao encontrado", status=HTTPStatus.NOT_FOUND,
                                tipo="text/plain; charset=utf-8")
                return

            tamanho = min(int(self.headers.get("Content-Length") or 0), 4096)
            corpo = self.rfile.read(tamanho).decode("utf-8", "replace")
            senha = parse_qs(corpo).get("senha", [""])[0]

            if not servidor.check_password(senha):
                _LOGGER.warning("Tentativa de login com senha errada.")
                self._redirecionar("/login?erro=1")
                return

            self._redirecionar(
                "/",
                {
                    "Set-Cookie": (
                        f"{_COOKIE}={servidor.sessions.issue()}; Path=/; "
                        f"Max-Age={_SESSION_DAYS * 86400}; HttpOnly; SameSite=Lax"
                    )
                },
            )

    return Handler


def _login_html(erro: bool = False) -> str:
    aviso = (
        '<p class="erro">Senha incorreta.</p>' if erro else ""
    )
    return f"""<!DOCTYPE html>
<html lang="pt-BR"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex, nofollow">
<title>Robux Monitor</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; min-height:100vh; display:flex; align-items:center;
         justify-content:center; background:#0d0d0d; color:#fff;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; }}
  form {{ background:#1a1a19; padding:32px 26px; border-radius:16px; width:min(360px,90vw); }}
  h1 {{ font-size:20px; margin:0 0 4px; }}
  p.sub {{ color:#898781; font-size:13px; margin:0 0 22px; }}
  p.erro {{ color:#d03b3b; font-size:13px; margin:0 0 14px; font-weight:600; }}
  input {{ width:100%; padding:14px; font-size:16px; border-radius:10px;
           border:1px solid #2c2c2a; background:#242423; color:#fff; }}
  button {{ width:100%; margin-top:14px; padding:14px; font-size:15px; font-weight:700;
            border:0; border-radius:10px; background:#3987e5; color:#fff; }}
  button:active {{ background:#2f6fbd; }}
</style></head>
<body>
  <form method="post" action="/login">
    <h1>Robux Monitor</h1>
    <p class="sub">Digite a senha para ver o painel.</p>
    {aviso}
    <input type="password" name="senha" placeholder="Senha" autofocus
           autocomplete="current-password" inputmode="text">
    <button type="submit">Entrar</button>
  </form>
</body></html>"""


#: A página do painel. Vive em :mod:`app.web_page` porque são 500 linhas de
#: HTML, CSS e JavaScript — misturadas ao servidor, atrapalhariam a leitura dos
#: dois. Reexportada aqui para quem importa só ``app.web``.
PAGE_HTML: Final[str] = _PAGE_HTML
