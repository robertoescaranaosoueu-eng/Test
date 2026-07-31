"""Ponto de entrada para o executável (PyInstaller) e para uso direto.

Por que este arquivo existe
---------------------------
``app/main.py`` faz importações **relativas** (``from . import APP_NAME``), que
é o certo para um módulo dentro de um pacote. Só que elas exigem que o Python
saiba a qual pacote o arquivo pertence.

Quando o PyInstaller recebe ``app/main.py`` como script de entrada, ele executa
esse arquivo como ``__main__`` — sem pacote nenhum ao redor. Aí toda importação
relativa quebra com:

    ImportError: attempted relative import with no known parent package

E o erro só aparece **no executável pronto**, nunca durante o
desenvolvimento, porque ``python -m app.main`` importa o módulo como parte do
pacote ``app`` e as relativas funcionam normalmente.

A correção é apontar o empacotador para um script de fora do pacote — este —
que importa ``app.main`` do jeito normal. Assim ``app`` continua sendo um
pacote de verdade e nada dentro dele precisa mudar.

Também funciona para uso direto::

    python robux_monitor.py
    python robux_monitor.py --web --tunel
"""

from __future__ import annotations

import os
import sys


def _garantir_saida() -> None:
    """Dá um ``sys.stdout`` utilizável quando não existe console.

    Executáveis gerados com ``--windowed`` no Windows sobem **sem** console, e
    aí ``sys.stdout`` é ``None``. Qualquer ``print`` vira ``AttributeError`` —
    o que derrubaria o aplicativo por causa de uma mensagem de log, o motivo
    mais bobo possível para uma janela não abrir.

    Em vez de descartar as mensagens, elas vão para o arquivo de log, que é
    onde alguém iria procurar de qualquer forma.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return

    destino = None
    try:
        from pathlib import Path

        pasta = Path.home() / ".robux_monitor"
        pasta.mkdir(parents=True, exist_ok=True)
        destino = open(pasta / "saida.log", "a", encoding="utf-8", buffering=1)
    except Exception:  # noqa: BLE001 - sem log é melhor que sem aplicativo
        destino = open(os.devnull, "w", encoding="utf-8")

    if sys.stdout is None:
        sys.stdout = destino
    if sys.stderr is None:
        sys.stderr = destino


def main() -> int:
    _garantir_saida()

    # Importado aqui, e não no topo, para que `_garantir_saida` já tenha
    # rodado: um `print` durante a importação de qualquer módulo derrubaria o
    # executável antes de chegarmos a tratar isso.
    from app.main import main as executar

    return executar()


if __name__ == "__main__":
    raise SystemExit(main())
