"""Ícone na bandeja do sistema (área de notificação).

Para que serve
--------------
Um monitor que fica aberto ocupando a barra de tarefas incomoda. Com a bandeja,
fechar a janela apenas esconde: a coleta continua rodando, os alertas continuam
sendo enviados, e o total do período fica visível ao passar o mouse no ícone.

Concorrência
------------
O ``pystray`` roda o seu próprio laço de eventos, que **não pode** ser o mesmo
do Tkinter. Por isso o ícone vive numa thread separada, e todo clique de menu
volta para a thread da interface via ``root.after(0, ...)`` — que é a única
forma segura de tocar em widgets Tk de fora.

Dependências
------------
``pystray`` e ``Pillow`` são **opcionais**. Sem elas, :func:`create_tray`
devolve ``None`` e a aplicação simplesmente se comporta como antes: fechar a
janela encerra o programa.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:  # pragma: no cover
    import tkinter as tk

__all__ = ["TrayIcon", "create_tray", "is_available"]

_LOGGER = logging.getLogger(__name__)

#: Tamanho do ícone gerado em tempo de execução.
_ICON_SIZE = 64

#: Cores do ícone (azul da paleta sobre fundo escuro).
_ICON_BG = (26, 26, 25, 255)
_ICON_FG = (57, 135, 229, 255)


def is_available() -> bool:
    """``True`` se as dependências opcionais da bandeja estão instaladas."""
    try:
        import PIL  # noqa: F401
        import pystray  # noqa: F401
    except ImportError:
        return False
    return True


def _build_image() -> Any:
    """Ícone da bandeja — o mesmo do executável e da janela.

    Vem de :mod:`app.branding`, que lê o arquivo de ``assets/`` quando ele
    existe e desenha como reserva quando não. Antes o "R" era desenhado aqui
    com retângulos, o que dava três ícones diferentes no mesmo aplicativo
    conforme onde você olhasse.
    """
    from .branding import imagem_icone

    return imagem_icone(_ICON_SIZE)


class TrayIcon:
    """Controla o ícone da bandeja e a ponte com a janela do Tkinter."""

    def __init__(
        self,
        root: "tk.Misc",
        *,
        on_show: Callable[[], None],
        on_refresh: Callable[[], None],
        on_quit: Callable[[], None],
        title: str = "Robux Monitor",
    ) -> None:
        import pystray

        self._root = root
        self._title = title
        self._on_show = on_show
        self._on_refresh = on_refresh
        self._on_quit = on_quit
        self._status = "Iniciando…"

        self._icon = pystray.Icon(
            "robux_monitor",
            icon=_build_image(),
            title=title,
            menu=pystray.Menu(
                pystray.MenuItem("Abrir", self._menu_show, default=True),
                pystray.MenuItem(lambda _: self._status, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Atualizar agora", self._menu_refresh),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Sair", self._menu_quit),
            ),
        )
        self._thread: threading.Thread | None = None

    # -- Ciclo de vida ----------------------------------------------------

    def start(self) -> None:
        """Sobe o ícone numa thread própria (o laço do pystray é bloqueante)."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._icon.run, name="tray", daemon=True
        )
        self._thread.start()
        _LOGGER.info("Ícone da bandeja iniciado.")

    def stop(self) -> None:
        """Remove o ícone da bandeja."""
        try:
            self._icon.stop()
        except Exception:  # noqa: BLE001 # pragma: no cover
            _LOGGER.debug("Falha ao parar o ícone da bandeja.")
        self._thread = None

    # -- Estado -----------------------------------------------------------

    def update_status(self, texto: str, tooltip: str | None = None) -> None:
        """Atualiza a linha de status do menu e a dica do ícone."""
        self._status = texto
        try:
            self._icon.title = tooltip or f"{self._title} — {texto}"
            self._icon.update_menu()
        except Exception:  # noqa: BLE001 # pragma: no cover
            _LOGGER.debug("Falha ao atualizar o menu da bandeja.")

    def notify(self, title: str, message: str) -> None:
        """Balão nativo da bandeja (nem todo sistema suporta)."""
        try:
            self._icon.notify(message, title)
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Bandeja sem suporte a balão de notificação.")

    # -- Ponte para a thread do Tk ----------------------------------------

    def _dispatch(self, callback: Callable[[], None]) -> None:
        """Executa *callback* na thread da interface, nunca na do pystray."""
        try:
            self._root.after(0, callback)
        except Exception:  # noqa: BLE001 # pragma: no cover - janela já destruída
            _LOGGER.debug("Janela indisponível para receber o comando da bandeja.")

    def _menu_show(self, *_args: Any) -> None:
        self._dispatch(self._on_show)

    def _menu_refresh(self, *_args: Any) -> None:
        self._dispatch(self._on_refresh)

    def _menu_quit(self, *_args: Any) -> None:
        self.stop()
        self._dispatch(self._on_quit)


def create_tray(
    root: "tk.Misc",
    *,
    on_show: Callable[[], None],
    on_refresh: Callable[[], None],
    on_quit: Callable[[], None],
    title: str = "Robux Monitor",
) -> TrayIcon | None:
    """Cria e inicia o ícone da bandeja, ou ``None`` se não for possível.

    Nunca levanta exceção: sem as dependências (ou num ambiente sem área de
    notificação) o app segue funcionando com a janela normal.
    """
    if not is_available():
        _LOGGER.info(
            "Bandeja indisponível. Para ativar:  pip install pystray pillow"
        )
        return None
    try:
        icone = TrayIcon(
            root, on_show=on_show, on_refresh=on_refresh, on_quit=on_quit, title=title
        )
        icone.start()
        return icone
    except Exception as exc:  # noqa: BLE001
        _LOGGER.warning("Não foi possível iniciar o ícone da bandeja: %s", exc)
        return None
