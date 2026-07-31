"""Testes do empacotamento — o erro que só aparece no .exe pronto.

Um ``.exe`` gerado a partir de ``app/main.py`` quebra na abertura com
*"attempted relative import with no known parent package"*, e nada disso
aparece durante o desenvolvimento: ``python -m app.main`` importa o módulo
como parte do pacote e as relativas funcionam.

Como gerar o executável leva minutos e só roda no Windows, estes testes
verificam as duas condições que causaram a falha, sem empacotar nada.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


class TestPontoDeEntrada:
    def test_existe_um_script_fora_do_pacote(self) -> None:
        """É o arquivo que o PyInstaller precisa receber."""
        assert (RAIZ / "robux_monitor.py").exists()

    def test_entrada_nao_usa_import_relativo(self) -> None:
        """A causa exata do erro: relativo no arquivo executado como __main__."""
        codigo = (RAIZ / "robux_monitor.py").read_text(encoding="utf-8")
        for linha in codigo.splitlines():
            limpa = linha.strip()
            assert not limpa.startswith("from ."), limpa
            assert not limpa.startswith("import ."), limpa

    def test_roda_como_script(self) -> None:
        """Executado direto, como o PyInstaller faz — tem de funcionar."""
        saida = subprocess.run(
            [sys.executable, str(RAIZ / "robux_monitor.py"), "--version"],
            capture_output=True, text=True, timeout=60, cwd=RAIZ,
        )
        assert saida.returncode == 0, saida.stderr
        assert "Robux Monitor" in (saida.stdout + saida.stderr)

    def test_o_pacote_continua_usando_relativo(self) -> None:
        """Dentro do pacote o import relativo é o certo — não foi trocado."""
        codigo = (RAIZ / "app" / "main.py").read_text(encoding="utf-8")
        assert "from .database import" in codigo


class TestBuild:
    def test_aponta_para_o_script_certo(self) -> None:
        codigo = (RAIZ / "build_exe.py").read_text(encoding="utf-8")
        assert 'ENTRADA = "robux_monitor.py"' in codigo
        assert '"app" / "main.py"' not in codigo

    def test_inclui_todo_modulo_do_app(self) -> None:
        """A lista escrita à mão envelhecia: cada módulo novo ficava de fora.

        Vários módulos são importados dentro de funções, e o analisador do
        PyInstaller não os enxerga — ficariam ausentes do executável e o erro
        só apareceria quando alguém abrisse a tela que os usa.
        """
        sys.path.insert(0, str(RAIZ))
        import build_exe

        descobertos = set(build_exe.modulos_do_app())
        no_disco = {
            f"app.{arquivo.stem}"
            for arquivo in (RAIZ / "app").glob("*.py")
            if arquivo.stem != "__init__"
        }
        assert descobertos == no_disco
        # Os módulos novos, que a lista antiga não tinha:
        for recente in ("app.web", "app.web_page", "app.cloud", "app.tunnel"):
            assert recente in descobertos

    def test_traz_as_dependencias_opcionais_novas(self) -> None:
        sys.path.insert(0, str(RAIZ))
        import build_exe

        assert "cryptography" in build_exe.OPCIONAIS
        assert "qrcode" in build_exe.OPCIONAIS


class TestIcone:
    """O ícone é um só, e precisa ser nítido no tamanho em que ele vive."""

    def test_arquivos_existem(self) -> None:
        assert (RAIZ / "assets" / "icone.ico").exists()
        assert (RAIZ / "assets" / "icone.png").exists()

    def test_ico_tem_todas_as_resolucoes(self) -> None:
        """O Windows escolhe uma por contexto; faltando, ele improvisa mal."""
        from PIL import Image

        sys.path.insert(0, str(RAIZ))
        from app.branding import TAMANHOS_ICO

        with Image.open(RAIZ / "assets" / "icone.ico") as imagem:
            guardadas = {t[0] for t in imagem.info["sizes"]}
        assert guardadas == set(TAMANHOS_ICO)

    def test_e_nitido_em_16px(self) -> None:
        """O teste que existe por causa de um erro real: ficou borrado.

        Mede a proporção de pixels em tom **intermediário** — nem o azul do
        fundo, nem a barra clara. São eles que fazem o ícone parecer sujo. Uma
        diagonal fina espalha antialiasing por toda a imagem; barras verticais
        só o produzem nos cantos arredondados.
        """
        sys.path.insert(0, str(RAIZ))
        from app.branding import _BARRA, _FUNDO, desenhar_icone

        def perto(pixel, alvo, folga=42):
            return all(abs(a - b) <= folga for a, b in zip(pixel[:3], alvo))

        pixels = list(desenhar_icone(16).convert("RGBA").getdata())
        visiveis = [p for p in pixels if p[3] > 200]
        meio_termo = [
            p for p in visiveis
            if not perto(p, _FUNDO) and not perto(p, _BARRA) and p[1] < 190
        ]
        assert len(meio_termo) / len(visiveis) < 0.12, (
            f"{len(meio_termo)}/{len(visiveis)} pixels em tom intermediário"
        )

    def test_fundo_destaca_em_barra_escura(self) -> None:
        """A primeira versão era escura e sumia na barra do Windows 11."""
        sys.path.insert(0, str(RAIZ))
        from app.branding import _FUNDO

        # Contraste simples contra o cinza #202020 da barra de tarefas.
        assert sum(_FUNDO) - (32 * 3) > 200

    def test_todos_os_tamanhos_desenham(self) -> None:
        sys.path.insert(0, str(RAIZ))
        from app.branding import TAMANHOS_ICO, desenhar_icone

        for tamanho in TAMANHOS_ICO:
            imagem = desenhar_icone(tamanho)
            assert imagem.size == (tamanho, tamanho)
            # As três barras precisam existir mesmo no menor tamanho.
            assert len({p[:3] for p in imagem.convert("RGBA").getdata() if p[3] > 200}) >= 3

    def test_nao_redimensiona_para_a_bandeja(self) -> None:
        """Encolher o PNG de 256 px traria o borrão de volta."""
        sys.path.insert(0, str(RAIZ))
        from app.branding import desenhar_icone, imagem_icone

        for tamanho in (16, 32, 64):
            do_arquivo = list(imagem_icone(tamanho).convert("RGBA").getdata())
            desenhado = list(desenhar_icone(tamanho).convert("RGBA").getdata())
            assert do_arquivo == desenhado, f"divergiu em {tamanho}px"

    def test_bandeja_usa_o_mesmo_icone(self) -> None:
        """Antes a bandeja tinha um 'R' próprio — três ícones no mesmo app."""
        codigo = (RAIZ / "app" / "tray.py").read_text(encoding="utf-8")
        assert "from .branding import imagem_icone" in codigo

    def test_build_passa_o_icone_e_os_assets(self) -> None:
        codigo = (RAIZ / "build_exe.py").read_text(encoding="utf-8")
        assert '"--icon"' in codigo
        assert "assets" in codigo

    def test_encontra_o_icone_dentro_do_exe(self, monkeypatch) -> None:
        """No .exe os dados ficam em sys._MEIPASS, não ao lado do binário."""
        sys.path.insert(0, str(RAIZ))
        from app import branding

        monkeypatch.setattr(sys, "_MEIPASS", str(RAIZ), raising=False)
        assert branding._pasta_assets() == RAIZ / "assets"
