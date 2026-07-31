"""O ícone do aplicativo: um desenho, três lugares.

O mesmo símbolo aparece no executável (Explorador e barra de tarefas), no canto
da janela e na bandeja do sistema. Ter o desenho num lugar só evita o problema
clássico de mudar o ícone e descobrir semanas depois que a bandeja continuou
com o antigo.

Desenhado para o tamanho pequeno
--------------------------------
Um ``.ico`` guarda vários tamanhos dentro do mesmo arquivo, e o Windows escolhe
qual usar conforme o lugar: 256 px na visualização grande do Explorador, 32 px
na barra de tarefas, 16 px na bandeja. O tamanho que importa é o pequeno — é
nele que o ícone vive o dia inteiro.

Três decisões vêm daí, e todas foram aprendidas errando:

* **Formas retangulares, não diagonais.** Uma linha inclinada fina não cai em
  cima da grade de pixels, e o antialiasing a espalha em tons intermediários —
  em 32 px vira um borrão cinza. Barras verticais caem na grade e saem com a
  borda dura em qualquer resolução.
* **Fundo saturado, forma clara.** A primeira versão tinha fundo escuro e
  sumia contra a barra de tarefas do Windows 11, que também é escura.
* **Cada tamanho é desenhado do zero**, com as medidas arredondadas para pixel
  inteiro. Reduzir um desenho grande reintroduz exatamente o borrão que o
  formato das barras existe para evitar.

Arquivo primeiro, desenho depois
---------------------------------
Em execução, o ícone é lido de ``assets/`` — inclusive de dentro do ``.exe``,
onde o PyInstaller descompacta os dados numa pasta temporária apontada por
``sys._MEIPASS``. Se o arquivo não estiver lá (rodando do código-fonte sem ter
gerado os assets), ele é desenhado na hora. Assim nunca falta ícone.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Final

__all__ = [
    "desenhar_icone",
    "caminho_icone",
    "imagem_icone",
    "aplicar_icone_janela",
    "TAMANHOS_ICO",
]

_LOGGER = logging.getLogger(__name__)

# Paleta do ícone. Fundo **saturado** e formas claras, não o contrário: a
# primeira versão usava fundo escuro e sumia contra a barra de tarefas do
# Windows 11, que também é escura.
_FUNDO: Final = (47, 128, 237)      # azul cheio, destaca em barra clara e escura
_BARRA: Final = (255, 255, 255)     # branco puro — o máximo de contraste
_DESTAQUE: Final = (60, 220, 110)   # verde da última barra: a ideia de subir

#: Resoluções gravadas dentro do ``.ico``.
TAMANHOS_ICO: Final[tuple[int, ...]] = (16, 20, 24, 32, 48, 64, 128, 256)

#: Abaixo disto o brilho superior é omitido: em 16 px ele vira sujeira.
_LIMITE_BRILHO: Final[int] = 48


# ---------------------------------------------------------------------------
# Desenho
# ---------------------------------------------------------------------------


def _base(lado: int) -> Any:
    """Quadrado de cantos arredondados, sólido, com um brilho leve no topo."""
    from PIL import Image, ImageDraw

    imagem = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
    desenho = ImageDraw.Draw(imagem)
    raio = max(2, int(lado * 0.22))
    desenho.rounded_rectangle([0, 0, lado - 1, lado - 1], radius=raio, fill=_FUNDO)

    if lado >= _LIMITE_BRILHO:
        brilho = Image.new("RGBA", (lado, lado), (0, 0, 0, 0))
        pincel = ImageDraw.Draw(brilho)
        metade = lado // 2
        for linha in range(metade):
            pincel.line(
                [(0, linha), (lado, linha)],
                fill=(255, 255, 255, int(26 * (1 - linha / metade))),
            )
        mascara = Image.new("L", (lado, lado), 0)
        ImageDraw.Draw(mascara).rounded_rectangle(
            [0, 0, lado - 1, lado - 1], radius=raio, fill=255
        )
        imagem.paste(Image.alpha_composite(imagem, brilho), (0, 0), mascara)
    return imagem


def desenhar_icone(lado: int = 256) -> Any:
    """Três barras ascendentes, desenhadas **no tamanho final**.

    Por que barras e não uma linha
    ------------------------------
    O desenho anterior era uma linha diagonal com pontos e uma moeda. Ficava
    bonito em 256 px e virava um borrão cinza em 32 px — que é o tamanho em que
    o ícone realmente vive, na barra de tarefas.

    A causa é geométrica: uma diagonal fina não cai em cima da grade de pixels,
    então o antialiasing a espalha em tons intermediários. Retângulos verticais
    caem exatamente na grade e saem com a borda dura em qualquer resolução.

    Por que nada é reduzido
    -----------------------
    Cada tamanho é desenhado do zero, com as medidas arredondadas para pixel
    inteiro. Reduzir um desenho de 512 px para 16 px reintroduz exatamente o
    borrão que as barras existem para evitar.
    """
    from PIL import ImageDraw

    imagem = _base(lado)
    desenho = ImageDraw.Draw(imagem)
    u = lado / 16  # unidade de medida: 1 px na versão de 16

    largura = max(2, round(2.6 * u))
    espaco = max(1, round(1.2 * u))
    total = 3 * largura + 2 * espaco
    x = round((lado - total) / 2)
    base_y = round(lado - 3.3 * u)
    raio = max(0, round(0.7 * u))

    for altura, cor in zip((4.2, 6.6, 9.4), (_BARRA, _BARRA, _DESTAQUE)):
        topo = round(base_y - altura * u)
        # `- 1` porque as coordenadas do Pillow são inclusivas: sem isso as
        # barras saem um pixel mais largas que o pretendido e o vão entre elas
        # desaparece justamente em 16 px.
        desenho.rounded_rectangle([x, topo, x + largura - 1, base_y], radius=raio, fill=cor)
        x += largura + espaco
    return imagem


# ---------------------------------------------------------------------------
# Arquivos
# ---------------------------------------------------------------------------


def _pasta_assets() -> Path:
    """Onde estão os assets, funcionando também dentro do ``.exe``.

    O PyInstaller descompacta os dados numa pasta temporária e guarda o caminho
    em ``sys._MEIPASS``. Sem consultar isso, o executável procuraria os arquivos
    ao lado de si mesmo e não acharia nada.
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def caminho_icone(extensao: str = "ico") -> Path | None:
    """Caminho do arquivo do ícone, ou ``None`` se ele não existir."""
    caminho = _pasta_assets() / f"icone.{extensao}"
    return caminho if caminho.exists() else None


def imagem_icone(lado: int = 256) -> Any:
    """Imagem PIL do ícone no tamanho pedido, sempre nítida.

    A bandeja precisa de uma imagem, não de um caminho.

    **Nunca redimensiona.** Ler o PNG de 256 px e encolher para 64 traria de
    volta o mesmo borrão que o desenho em barras existe para evitar. Se o
    ``.ico`` tiver aquela resolução exata, ela é lida de lá; caso contrário o
    ícone é desenhado no tamanho pedido, que dá no mesmo — é o mesmo código que
    gerou o arquivo.
    """
    if lado in TAMANHOS_ICO:
        caminho = caminho_icone("ico")
        if caminho is not None:
            try:
                from PIL import Image

                with Image.open(caminho) as arquivo:
                    arquivo.size = (lado, lado)
                    arquivo.load()
                    return arquivo.convert("RGBA")
            except Exception:  # noqa: BLE001 - cai para o desenho
                _LOGGER.debug("Não consegui ler %s em %s px.", caminho, lado)
    return desenhar_icone(lado)


def aplicar_icone_janela(janela: Any) -> bool:
    """Põe o ícone na janela (canto do título e barra de tarefas).

    No Windows o caminho que funciona é o ``.ico`` via ``iconbitmap``. No Linux
    e no macOS o Tk ignora ``.ico``, e a forma certa é uma ``PhotoImage`` — daí
    as duas tentativas. Nenhuma delas é essencial: sem ícone o aplicativo abre
    igual, então qualquer falha aqui é silenciosa de propósito.
    """
    ico = caminho_icone("ico")
    if ico is not None:
        try:
            janela.iconbitmap(default=str(ico))
            return True
        except Exception:  # noqa: BLE001 - Tk sem suporte a .ico (Linux/macOS)
            _LOGGER.debug("iconbitmap não funcionou; tentando PhotoImage.")

    try:
        import tkinter as tk

        imagem = imagem_icone(64)
        buffer = _para_png(imagem)
        foto = tk.PhotoImage(data=buffer)
        # A referência precisa sobreviver: o Tk não segura a imagem, e sem
        # isto o coletor de lixo a levaria e o ícone sumiria.
        janela._icone_tk = foto  # type: ignore[attr-defined]
        janela.iconphoto(True, foto)
        return True
    except Exception:  # noqa: BLE001
        _LOGGER.debug("Não foi possível aplicar o ícone da janela.")
        return False


def _para_png(imagem: Any) -> bytes:
    """PNG em memória — ``tk.PhotoImage`` aceita bytes, não objeto do Pillow."""
    import io

    memoria = io.BytesIO()
    imagem.save(memoria, format="PNG")
    return memoria.getvalue()
