"""Túnel do Cloudflare: um endereço público sem mexer no roteador.

O problema
----------
O servidor de :mod:`app.web` escuta na máquina onde o aplicativo roda. Isso
resolve o celular em casa (mesmo Wi-Fi), mas não resolve o 4G nem qualquer
outra rede: de fora, o seu IP é o do roteador, e o roteador não sabe para onde
mandar a conexão.

O caminho tradicional é redirecionamento de porta — abrir uma porta no
roteador e apontar para o PC. É trabalhoso, muda a cada roteador, exige IP fixo
ou DNS dinâmico, e deixa a porta exposta à internet inteira.

Como o túnel resolve
--------------------
O ``cloudflared`` faz uma conexão **de dentro para fora** até a Cloudflare e
mantém ela aberta. Quem acessa o endereço público fala com a Cloudflare, que
devolve o tráfego por essa conexão já estabelecida. Nada é aberto no roteador,
e o servidor continua escutando só localmente.

O túnel rápido (``--url``) não pede conta nem cadastro: a Cloudflare sorteia um
endereço ``*.trycloudflare.com`` a cada execução. O preço disso é que o
endereço **muda toda vez** que o túnel sobe. Para um endereço fixo é preciso
uma conta gratuita e um domínio — o módulo aceita um túnel nomeado para esse
caso.

Este módulo nunca baixa nada sozinho
-------------------------------------
Se o ``cloudflared`` não estiver instalado, ele diz onde obter e para. Baixar e
executar um binário sem o usuário pedir seria exatamente o tipo de coisa que um
programa não deve fazer nas costas de quem o usa.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Final

__all__ = ["CloudflareTunnel", "encontrar_cloudflared", "INSTRUCOES"]

_LOGGER = logging.getLogger(__name__)

#: A Cloudflare imprime o endereço no stderr, dentro de uma moldura ASCII.
_URL_RE: Final[re.Pattern[str]] = re.compile(
    r"https://[a-z0-9][a-z0-9.-]*\.(?:trycloudflare|cfargotunnel)\.com",
    re.IGNORECASE,
)

#: Quanto esperar pelo endereço antes de desistir. O túnel rápido costuma
#: responder em 2–5 s; 45 s cobre uma internet ruim sem travar a interface.
_TIMEOUT: Final[float] = 45.0

#: Onde procurar o executável além do ``PATH``. A primeira entrada é a pasta do
#: próprio projeto: é para lá que a instrução manda copiar o arquivo, e assim
#: quem não quer mexer em variável de ambiente não precisa.
_CANDIDATOS: Final[tuple[str, ...]] = (
    "cloudflared.exe",
    "cloudflared",
    r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
    r"C:\Program Files\cloudflared\cloudflared.exe",
    "/usr/local/bin/cloudflared",
    "/usr/bin/cloudflared",
)

INSTRUCOES: Final[str] = (
    "O túnel precisa do programa 'cloudflared', da Cloudflare — um arquivo só, "
    "sem instalador.\n\n"
    "1. Baixe em:\n"
    "   https://github.com/cloudflare/cloudflared/releases/latest\n"
    "   (no Windows, o arquivo chamado cloudflared-windows-amd64.exe)\n\n"
    "2. Renomeie para 'cloudflared.exe'.\n\n"
    "3. Coloque na pasta do Robux Monitor, ao lado de run.bat.\n\n"
    "Depois disso, marque 'Abrir para a internet' de novo — o app encontra "
    "sozinho."
)


def encontrar_cloudflared(base: Path | None = None) -> str | None:
    """Caminho do executável, ou ``None`` se ele não estiver na máquina."""
    raiz = base or Path(__file__).resolve().parent.parent
    for candidato in _CANDIDATOS:
        caminho = Path(candidato)
        if not caminho.is_absolute():
            local = raiz / candidato
            if local.exists():
                return str(local)
            achado = shutil.which(candidato)
            if achado:
                return achado
        elif caminho.exists():
            return str(caminho)
    return None


class CloudflareTunnel:
    """Sobe o ``cloudflared`` e entrega o endereço público.

    O processo fica vivo enquanto o túnel existir. A saída dele é lida numa
    thread própria, e não com ``communicate()``, porque precisamos do endereço
    **enquanto** ele continua rodando — esperar o processo terminar significaria
    esperar para sempre.
    """

    def __init__(
        self,
        port: int,
        *,
        executavel: str | None = None,
        nome: str = "",
        on_url: Callable[[str], None] | None = None,
    ) -> None:
        self._port = port
        self._executavel = executavel or encontrar_cloudflared()
        #: Nome de um túnel já configurado na conta Cloudflare (endereço fixo).
        #: Vazio = túnel rápido, com endereço sorteado.
        self._nome = nome.strip()
        self._on_url = on_url
        self._processo: subprocess.Popen[str] | None = None
        self._url: str = ""
        self._erro: str = ""
        self._pronto = threading.Event()
        self._linhas: list[str] = []

    # -- Estado -----------------------------------------------------------

    @property
    def disponivel(self) -> bool:
        return self._executavel is not None

    @property
    def url(self) -> str:
        return self._url

    @property
    def erro(self) -> str:
        return self._erro

    @property
    def running(self) -> bool:
        return self._processo is not None and self._processo.poll() is None

    @property
    def log(self) -> str:
        """Últimas linhas do cloudflared — o que mostrar quando algo falha."""
        return "\n".join(self._linhas[-25:])

    # -- Ciclo de vida ----------------------------------------------------

    def start(self, timeout: float = _TIMEOUT) -> str:
        """Sobe o túnel e devolve o endereço público (``""`` se falhar)."""
        if self._executavel is None:
            self._erro = "cloudflared não encontrado"
            return ""
        if self.running:
            return self._url

        comando = [self._executavel, "tunnel", "--no-autoupdate"]
        if self._nome:
            comando += ["run", "--url", f"http://127.0.0.1:{self._port}", self._nome]
        else:
            comando += ["--url", f"http://127.0.0.1:{self._port}"]

        _LOGGER.info("Abrindo o túnel: %s", " ".join(comando))
        try:
            self._processo = subprocess.Popen(
                comando,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                # No Windows, sem isto uma janela de console pisca na tela toda
                # vez que o túnel sobe.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            self._erro = f"não consegui executar o cloudflared: {exc}"
            _LOGGER.exception("Falha ao iniciar o túnel")
            return ""

        threading.Thread(target=self._ler_saida, name="tunel", daemon=True).start()

        if self._nome:
            # Túnel nomeado tem endereço fixo, definido na conta: não há URL
            # para capturar da saída.
            self._url = f"(túnel '{self._nome}')"
            self._pronto.set()
            return self._url

        # Se o endereço não vier a tempo, a thread de leitura **continua**
        # procurando e avisa pelo callback quando ele aparecer. Numa internet
        # lenta, o túnel às vezes leva um minuto — e desistir de vez faria o
        # usuário desligar e religar sem necessidade.
        if not self._pronto.wait(timeout):
            morreu = self._processo is not None and self._processo.poll() is not None
            self._erro = (
                "o cloudflared encerrou sem abrir o túnel"
                if morreu
                else f"o cloudflared não devolveu um endereço em {timeout:.0f} s"
            )
            # A saída dele vai junto: sem isso, um erro de rede, um antivírus
            # bloqueando ou uma versão incompatível viram todos a mesma
            # mensagem genérica, e não há por onde começar a investigar.
            if self.log:
                self._erro += f".\n\nO que o cloudflared disse:\n{self.log}"
            _LOGGER.warning("Túnel não subiu: %s", self._erro)
        return self._url

    def _ler_saida(self) -> None:
        """Lê a saída do processo procurando o endereço público."""
        processo = self._processo
        if processo is None or processo.stdout is None:  # pragma: no cover
            return
        for linha in processo.stdout:
            texto = linha.rstrip()
            if not texto:
                continue
            self._linhas.append(texto)
            _LOGGER.debug("cloudflared: %s", texto)
            if not self._url:
                achado = _URL_RE.search(texto)
                if achado:
                    self._url = achado.group(0)
                    _LOGGER.info("Túnel no ar: %s", self._url)
                    self._pronto.set()
                    if self._on_url is not None:
                        try:
                            self._on_url(self._url)
                        except Exception:  # noqa: BLE001
                            _LOGGER.exception("Callback do túnel falhou")
        # O processo terminou: se ninguém estava esperando, isto libera.
        self._pronto.set()

    def stop(self) -> None:
        """Encerra o túnel. O endereço rápido morre junto — é sorteado."""
        processo = self._processo
        if processo is None:
            return
        self._processo = None
        if processo.poll() is not None:
            return
        processo.terminate()
        try:
            processo.wait(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover
            processo.kill()
        _LOGGER.info("Túnel encerrado.")

    # -- Conveniência -----------------------------------------------------

    def wait_ready(self, timeout: float = _TIMEOUT) -> bool:
        """Bloqueia até o endereço aparecer (ou o tempo acabar)."""
        return self._pronto.wait(timeout) and bool(self._url)

    def __enter__(self) -> "CloudflareTunnel":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()


def esperar_processo(tunel: CloudflareTunnel) -> None:  # pragma: no cover
    """Mantém o programa vivo enquanto o túnel existir (modo terminal)."""
    try:
        while tunel.running:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        tunel.stop()
