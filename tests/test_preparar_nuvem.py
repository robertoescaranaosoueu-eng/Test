"""Testes do script que monta a cópia para o GitHub.

Por que estes testes existem
----------------------------
O repositório da nuvem tem de ser **público** — é o que o GitHub Pages gratuito
exige. E na pasta do projeto mora o `config.json`, com o cookie `.ROBLOSECURITY`
dentro. Quem tem esse cookie entra na conta do Roblox sem senha e sem a
verificação em duas etapas.

Ou seja: um erro aqui não é um bug de conveniência, é o vazamento de uma
credencial que não dá para "trocar depois" sem consequência. Por isso o script
tem duas defesas independentes, e cada uma tem teste próprio:

1. a cópia é por **lista de inclusão** — um arquivo novo com segredo dentro não
   escapa porque alguém esqueceu de atualizar uma lista de proibidos;
2. antes de terminar, o conteúdo copiado é **relido** procurando a assinatura de
   um cookie; achando qualquer coisa, a cópia inteira é apagada.

Os testes plantam um cookie de verdade (formato real, tamanho real) em cada
caminho possível e exigem que ele não chegue do outro lado.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent

#: Formato real de um cookie do Roblox — prefixo de aviso + carga longa.
COOKIE_FALSO = (
    "_|WARNING:-DO-NOT-SHARE-THIS.--Sharing-this-will-allow-someone-to-log-in-as-you"
    "-and-to-steal-your-ROBUX-and-items.|_" + "F" * 320
)


def _carregar():
    """Importa `preparar_nuvem.py`, que vive na raiz e não dentro do pacote."""
    caminho = RAIZ / "preparar_nuvem.py"
    spec = importlib.util.spec_from_file_location("preparar_nuvem", caminho)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture()
def projeto(tmp_path: Path):
    """Um projeto de mentira com a mesma forma do de verdade."""
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("print('oi')", encoding="utf-8")
    (tmp_path / "app" / "__pycache__").mkdir()
    (tmp_path / "app" / "__pycache__" / "main.pyc").write_bytes(b"\x00lixo")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "coletar.yml").write_text("name: x", encoding="utf-8")
    (tmp_path / "config.nuvem.json").write_text('{"accounts": []}', encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("requests", encoding="utf-8")

    # O que NÃO pode subir.
    (tmp_path / "config.json").write_text(
        json.dumps({"accounts": [{"cookie": COOKIE_FALSO}]}), encoding="utf-8"
    )
    (tmp_path / "cloudflared.exe").write_bytes(b"MZ" + b"\x00" * 500)
    (tmp_path / "robux_monitor.db").write_bytes(b"SQLite format 3\x00")
    (tmp_path / "app.log").write_text("registro", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr", encoding="utf-8")
    return tmp_path


def _rodar(modulo, projeto: Path) -> tuple[int, Path]:
    """Executa o script apontado para o projeto de teste."""
    original = Path(modulo.__file__)
    copia = projeto / "preparar_nuvem.py"
    shutil.copy2(RAIZ / "preparar_nuvem.py", copia)
    spec = importlib.util.spec_from_file_location("preparar_nuvem_teste", copia)
    local = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(local)
    assert original  # só para deixar claro de onde veio
    return local.main(), projeto / "_para_o_github"


class TestOQueSobe:
    def test_leva_o_que_a_nuvem_precisa(self, projeto: Path) -> None:
        codigo, destino = _rodar(_carregar(), projeto)
        assert codigo == 0
        assert (destino / "app" / "main.py").exists()
        assert (destino / ".github" / "workflows" / "coletar.yml").exists()
        assert (destino / "config.nuvem.json").exists()
        assert (destino / "requirements.txt").exists()

    def test_deixa_o_peso_para_tras(self, projeto: Path) -> None:
        """55 MB de cloudflared e um banco inteiro não têm o que fazer lá."""
        _, destino = _rodar(_carregar(), projeto)
        assert not (destino / "cloudflared.exe").exists()
        assert not (destino / "robux_monitor.db").exists()
        assert not (destino / "app.log").exists()
        assert not (destino / ".venv").exists()
        assert not (destino / "app" / "__pycache__").exists()


class TestOCookieNuncaSobe:
    """A parte que realmente importa."""

    def test_config_json_jamais_e_copiado(self, projeto: Path) -> None:
        codigo, destino = _rodar(_carregar(), projeto)
        assert codigo == 0
        assert not (destino / "config.json").exists()

    def test_nenhum_arquivo_copiado_contem_o_cookie(self, projeto: Path) -> None:
        _, destino = _rodar(_carregar(), projeto)
        for arquivo in destino.rglob("*"):
            if arquivo.is_file():
                texto = arquivo.read_text(encoding="utf-8", errors="ignore")
                assert COOKIE_FALSO not in texto, arquivo

    def test_cookie_dentro_de_arquivo_permitido_aborta_tudo(
        self, projeto: Path
    ) -> None:
        """A segunda defesa: e se o segredo estiver onde ninguém espera?

        A lista de inclusão não ajuda aqui — o arquivo é legítimo. Só a
        releitura do conteúdo pega, e a resposta certa é apagar a cópia
        inteira, não só aquele arquivo.
        """
        (projeto / "config.nuvem.json").write_text(
            json.dumps({"accounts": [{"cookie": COOKIE_FALSO}]}), encoding="utf-8"
        )
        codigo, destino = _rodar(_carregar(), projeto)
        assert codigo == 1, "o script tinha de falhar"
        assert not destino.exists(), "a cópia tinha de ser apagada inteira"

    def test_cookie_escondido_em_pasta_funda_tambem_aborta(
        self, projeto: Path
    ) -> None:
        (projeto / "app" / "anotacoes.py").write_text(
            f'COOKIE = "{COOKIE_FALSO}"', encoding="utf-8"
        )
        codigo, destino = _rodar(_carregar(), projeto)
        assert codigo == 1
        assert not destino.exists()

    def test_o_codigo_do_projeto_nao_e_falso_positivo(self) -> None:
        """A marca aparece em comentários e testes; isso não pode travar tudo.

        Se travasse, a saída natural seria desligar a verificação — e aí a
        defesa some justamente quando importa.
        """
        modulo = _carregar()
        assert modulo._procurar_segredo(RAIZ / "app") == []
        assert modulo._procurar_segredo(RAIZ / "tests") == []


class TestRepetivel:
    def test_rodar_duas_vezes_da_no_mesmo(self, projeto: Path) -> None:
        """Atualizar o repositório é rodar o script de novo — sem sujeira."""
        modulo = _carregar()
        _rodar(modulo, projeto)
        primeira = sorted(
            p.relative_to(projeto / "_para_o_github").as_posix()
            for p in (projeto / "_para_o_github").rglob("*")
        )
        _rodar(modulo, projeto)
        segunda = sorted(
            p.relative_to(projeto / "_para_o_github").as_posix()
            for p in (projeto / "_para_o_github").rglob("*")
        )
        assert primeira == segunda
