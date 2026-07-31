"""Monta uma cópia limpa do projeto, pronta para subir no GitHub.

Por que este script existe
--------------------------
Para o painel funcionar 24 h o projeto precisa ir para um repositório
**público** — é o que o GitHub Pages gratuito exige. E na sua pasta existe um
arquivo que **nunca** pode ir junto: o ``config.json``, que guarda o seu cookie
do Roblox. Quem tem esse cookie entra na sua conta sem senha e sem a
verificação em duas etapas.

Confiar em "lembrar de não arrastar aquele arquivo" é um jeito ruim de proteger
uma credencial. Este script tira a lembrança da jogada: ele copia só o que a
nuvem precisa e, antes de terminar, **lê cada arquivo copiado** procurando a
assinatura de um cookie do Roblox. Se achar qualquer coisa parecida, apaga tudo
e para.

De quebra, evita subir o que só faria peso: o ``cloudflared.exe`` (55 MB), o
ambiente virtual, o banco de dados e os executáveis já construídos.

Uso::

    python preparar_nuvem.py

Ele cria a pasta ``_para_o_github`` ao lado do projeto. É o conteúdo **dela**
que você arrasta para o GitHub.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Final

#: O que a coleta na nuvem precisa. Tudo o que não estiver aqui fica de fora —
#: a lista é de inclusão, e não de exclusão, de propósito: um arquivo novo com
#: segredo dentro não vaza por esquecimento de alguém atualizar uma lista de
#: proibidos.
INCLUIR: Final[tuple[str, ...]] = (
    "app",
    ".github",
    "tests",
    "config.nuvem.json",
    "config.example.json",
    "requirements.txt",
    "robux_monitor.py",
    "README.md",
    "NUVEM.md",
    ".gitignore",
)

#: Pastas e padrões descartados mesmo dentro do que é incluído.
DESCARTAR: Final[tuple[str, ...]] = (
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
)

#: Extensões que nunca entram, onde quer que estejam.
EXTENSOES_PROIBIDAS: Final[tuple[str, ...]] = (
    ".db", ".db-wal", ".db-shm", ".log", ".exe", ".pyc", ".csv", ".xlsx",
)

#: A assinatura que todo cookie do Roblox carrega. Se isto aparecer em qualquer
#: arquivo copiado, alguma coisa deu muito errado e a cópia inteira é apagada.
MARCA_DE_COOKIE: Final[str] = "WARNING:-DO-NOT-SHARE-THIS"

#: Nomes que jamais podem ser copiados, nem por engano.
NUNCA: Final[frozenset[str]] = frozenset({"config.json", "config.yml"})


def _copiavel(caminho: Path) -> bool:
    if caminho.name in NUNCA:
        return False
    if any(parte in DESCARTAR for parte in caminho.parts):
        return False
    return caminho.suffix.lower() not in EXTENSOES_PROIBIDAS


def _copiar(origem: Path, destino: Path) -> int:
    """Copia um arquivo ou uma pasta inteira. Devolve quantos arquivos foram."""
    if origem.is_file():
        if not _copiavel(origem):
            return 0
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(origem, destino)
        return 1

    total = 0
    for item in sorted(origem.rglob("*")):
        if not item.is_file() or not _copiavel(item):
            continue
        alvo = destino / item.relative_to(origem)
        alvo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, alvo)
        total += 1
    return total


def _procurar_segredo(pasta: Path) -> list[Path]:
    """Devolve os arquivos que contêm algo parecido com um cookie.

    Só olha o que seria copiado. Um ``.pyc`` do ``__pycache__`` guarda pedaços
    das mensagens de erro do projeto — inclusive a marca do cookie, que aparece
    num texto explicativo — e acusaria falso positivo sem nunca ter chance de
    ir para o GitHub. Alarme falso é pior que alarme nenhum: a saída natural
    seria desligar a verificação, e aí a defesa some quando importa.
    """
    suspeitos: list[Path] = []
    for arquivo in pasta.rglob("*"):
        if not arquivo.is_file() or not _copiavel(arquivo):
            continue
        try:
            texto = arquivo.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        # O próprio código cita a marca em comentários e testes; o que importa
        # é ela aparecer junto com o formato de um cookie de verdade, que é
        # longo. Exigir tamanho evita alarme falso e ainda pega o caso real.
        for linha in texto.splitlines():
            if MARCA_DE_COOKIE in linha and len(linha) > 200:
                suspeitos.append(arquivo)
                break
    return suspeitos


def main() -> int:
    raiz = Path(__file__).resolve().parent
    destino = raiz / "_para_o_github"

    if destino.exists():
        shutil.rmtree(destino)
    destino.mkdir(parents=True)

    print(f"Montando a cópia limpa em {destino}\n")
    total = 0
    for nome in INCLUIR:
        origem = raiz / nome
        if not origem.exists():
            print(f"  (pulado, não existe) {nome}")
            continue
        quantos = _copiar(origem, destino / nome)
        total += quantos
        print(f"  {nome:<24} {quantos:>4} arquivo(s)")

    print(f"\n{total} arquivos copiados.")

    suspeitos = _procurar_segredo(destino)
    if suspeitos:
        shutil.rmtree(destino)
        print("\n" + "=" * 66)
        print("PAREI: encontrei o que parece um cookie do Roblox em:")
        for arquivo in suspeitos:
            print(f"   - {arquivo.relative_to(destino.parent)}")
        print("A cópia foi apagada inteira. Nada será enviado.")
        print("Me avise que eu vejo o que aconteceu — isto não deveria ocorrer.")
        print("=" * 66)
        return 1

    print("Conferido: nenhum cookie do Roblox na cópia.")
    print(f"\nAgora é só arrastar o CONTEÚDO de '{destino.name}' para o GitHub.")
    print("(o conteúdo, não a pasta — lá dentro tem que aparecer 'app' e")
    print(" '.github' na raiz do repositório)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
