"""Configuração do pytest: coloca a raiz do projeto no ``sys.path``.

Permite rodar ``pytest`` de qualquer diretório sem instalar o pacote.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
