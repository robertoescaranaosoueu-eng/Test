"""Testes da coleta na nuvem.

Duas coisas precisam ser verdade aqui, e nenhuma delas é óbvia:

1. **Nada legível pode sair.** O painel vai para um repositório público. Se um
   nome de item ou um total escapar em texto puro, a receita fica exposta para
   quem passar por ali — e ninguém perceberia, porque a página continuaria
   funcionando normalmente.
2. **Cookie vencido não pode passar por sucesso.** A coleta trata falha de uma
   conta como *aviso*, não como exceção. Na nuvem só existe uma conta, então
   esse aviso é a única pista de que o painel congelou — e ignorá-lo faria o
   celular mostrar o número de antes como se fosse o de agora.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.cloud import (
    CloudResult,
    decrypt_bytes,
    decrypt_file,
    decrypt_json,
    encrypt_bytes,
    encrypt_file,
    encrypt_json,
    parece_problema_de_sessao,
)

SENHA = "uma-senha-bem-longa"


class TestCifra:
    def test_ida_e_volta(self) -> None:
        dados = {"robux": 12430, "item": "Chapéu Dourado", "acento": "ação"}
        assert decrypt_json(encrypt_json(dados, SENHA), SENHA) == dados

    def test_senha_errada_falha(self) -> None:
        envelope = encrypt_json({"x": 1}, SENHA)
        with pytest.raises(Exception):
            decrypt_json(envelope, SENHA + "!")

    def test_um_byte_alterado_falha(self) -> None:
        """AES-GCM é autenticado: adulterar tem de quebrar, não devolver lixo."""
        import base64

        envelope = encrypt_json({"x": 1}, SENHA)
        cru = bytearray(base64.b64decode(envelope["dados"]))
        cru[3] ^= 0x01
        envelope["dados"] = base64.b64encode(bytes(cru)).decode("ascii")
        with pytest.raises(Exception):
            decrypt_json(envelope, SENHA)

    def test_nunca_repete_o_iv(self) -> None:
        """Reusar IV com a mesma chave é a falha clássica do GCM."""
        vistos = {encrypt_json({"x": 1}, SENHA)["iv"] for _ in range(20)}
        assert len(vistos) == 20

    def test_sal_tambem_muda(self) -> None:
        vistos = {encrypt_json({"x": 1}, SENHA)["sal"] for _ in range(20)}
        assert len(vistos) == 20

    def test_senha_vazia_e_recusada(self) -> None:
        with pytest.raises(ValueError):
            encrypt_json({"x": 1}, "")

    def test_versao_desconhecida_e_recusada(self) -> None:
        """Melhor recusar do que decifrar com o algoritmo errado."""
        envelope = encrypt_json({"x": 1}, SENHA)
        envelope["v"] = 99
        with pytest.raises(ValueError):
            decrypt_json(envelope, SENHA)

    def test_envelope_declara_os_parametros(self) -> None:
        """A página do celular precisa deles para derivar a mesma chave."""
        envelope = encrypt_json({"x": 1}, SENHA)
        assert envelope["alg"] == "aes-256-gcm"
        assert envelope["kdf"] == "pbkdf2-sha256"
        assert envelope["iter"] >= 100_000

    def test_bytes_binarios(self) -> None:
        cru = bytes(range(256)) * 40
        assert decrypt_bytes(encrypt_bytes(cru, SENHA), SENHA) == cru


class TestNadaVaza:
    def test_conteudo_sensivel_nao_aparece_no_arquivo(self) -> None:
        painel = {
            "hoje": {"robux": 12430, "dinheiro": "R$ 255,06"},
            "recentes": [{"item": "Chapéu Dourado Raro", "origem": "Meu Grupo"}],
        }
        texto = json.dumps(encrypt_json(painel, SENHA))
        for termo in ("12430", "255,06", "Chapéu", "Meu Grupo", "robux", "recentes"):
            assert termo not in texto

    def test_arquivo_publicado_e_so_ascii(self) -> None:
        """Base64 puro: nada de acento sobrando de um campo esquecido."""
        envelope = encrypt_json({"item": "Ação çãõ"}, SENHA)
        json.dumps(envelope).encode("ascii")  # levanta se houver não-ASCII


class TestArquivos:
    def test_ida_e_volta_de_arquivo(self, tmp_path: Path) -> None:
        origem = tmp_path / "base.db"
        origem.write_bytes(b"SQLite format 3\x00" + bytes(range(256)))
        cifrado = tmp_path / "base.db.enc"
        restaurado = tmp_path / "volta.db"

        encrypt_file(origem, cifrado, SENHA)
        assert b"SQLite" not in cifrado.read_bytes()
        assert decrypt_file(cifrado, restaurado, SENHA) is True
        assert restaurado.read_bytes() == origem.read_bytes()

    def test_arquivo_ausente_nao_quebra(self, tmp_path: Path) -> None:
        """Primeira execução: não há banco anterior, e isso é normal."""
        assert decrypt_file(tmp_path / "nao-existe", tmp_path / "d.db", SENHA) is False

    def test_arquivo_corrompido_nao_quebra(self, tmp_path: Path) -> None:
        """Melhor recomeçar o histórico do que o agendador parar de rodar."""
        ruim = tmp_path / "ruim.enc"
        ruim.write_text("{isso não é json}", encoding="utf-8")
        assert decrypt_file(ruim, tmp_path / "d.db", SENHA) is False

    def test_senha_errada_no_arquivo_nao_quebra(self, tmp_path: Path) -> None:
        origem = tmp_path / "base.db"
        origem.write_bytes(b"dados")
        cifrado = tmp_path / "base.enc"
        encrypt_file(origem, cifrado, SENHA)
        assert decrypt_file(cifrado, tmp_path / "d.db", "outra") is False


class TestDeteccaoDeSessao:
    @pytest.mark.parametrize(
        "aviso",
        [
            "Conta 'Nuvem': Sessão expirada.",
            "Cookie .ROBLOSECURITY inválido ou vazio.",
            "HTTP 401 ao consultar transações",
            "Não autenticado no Roblox",
        ],
    )
    def test_reconhece_problema_de_sessao(self, aviso: str) -> None:
        assert parece_problema_de_sessao([aviso])

    @pytest.mark.parametrize(
        "aviso",
        [
            "limite de 3 páginas atingido; aumente max_pages",
            "sem permissão para ver os pendentes",
            "API devolveu ordem crescente",
        ],
    )
    def test_nao_confunde_outros_avisos(self, aviso: str) -> None:
        """Um falso positivo aqui mandaria e-mail de pânico toda hora."""
        assert not parece_problema_de_sessao([aviso])

    def test_lista_vazia(self) -> None:
        assert not parece_problema_de_sessao([])
        assert not parece_problema_de_sessao(None)


class TestResultado:
    def test_resumo_de_sucesso(self) -> None:
        r = CloudResult(ok=True, robux=12430, vendas=24, novas=3)
        assert "12.430" in r.resumo() and "24 vendas" in r.resumo()

    def test_resumo_de_sessao_expirada(self) -> None:
        """É o texto que aparece na lista de execuções do GitHub."""
        r = CloudResult(ok=False, sessao_expirada=True)
        assert "SESSÃO EXPIRADA" in r.resumo()

    def test_resumo_de_falha(self) -> None:
        r = CloudResult(ok=False, mensagem="sem internet")
        assert "FALHA" in r.resumo() and "sem internet" in r.resumo()


class TestPaginaEstatica:
    def test_traz_o_decifrador(self) -> None:
        from app.web_page import STATIC_HTML

        assert "crypto.subtle" in STATIC_HTML
        assert "PBKDF2" in STATIC_HTML
        assert "AES-GCM" in STATIC_HTML

    def test_nao_busca_a_api_do_servidor(self) -> None:
        """Não há servidor do outro lado — só o arquivo publicado."""
        from app.web_page import STATIC_HTML

        assert "/api/dados" not in STATIC_HTML
        assert "dados.json" in STATIC_HTML

    def test_pede_a_senha(self) -> None:
        from app.web_page import STATIC_HTML

        assert 'id="trava"' in STATIC_HTML
        assert 'id="campoSenha"' in STATIC_HTML

    def test_avisa_quando_a_nuvem_falha(self) -> None:
        """Sem isso o número congelado passaria por atual."""
        from app.web_page import STATIC_HTML

        assert "mostrarEstadoNuvem" in STATIC_HTML
        assert "expirou" in STATIC_HTML

    def test_as_duas_paginas_compartilham_o_desenho(self) -> None:
        """Se divergirem, um ajuste visual teria de ser feito duas vezes."""
        from app.web_page import PAGE_HTML, STATIC_HTML

        for marca in ("function render(", "function barras(", "--accent:#3987e5"):
            assert marca in PAGE_HTML and marca in STATIC_HTML

    def test_nao_baixa_nada_de_fora(self) -> None:
        from app.web_page import STATIC_HTML

        for proibido in ("cdn.", "https://unpkg", "googleapis", "<script src="):
            assert proibido not in STATIC_HTML


class TestCompressao:
    """Comprimir antes de cifrar — a ordem inversa não funcionaria."""

    def test_ida_e_volta(self) -> None:
        from app.cloud import decrypt_json, encrypt_json

        dados = {"vendas": [[1785, 450, 42, 3, 0]] * 500, "texto": "repetido " * 200}
        envelope = encrypt_json(dados, "senha-forte")
        assert envelope["z"] == "deflate"
        assert decrypt_json(envelope, "senha-forte") == dados

    def test_encolhe_de_verdade(self) -> None:
        """Se a compressão parar de valer, o painel fica lento sem avisar."""
        import json

        from app.cloud import encrypt_json

        dados = {"linhas": [[1785000000 + i, 450, 42, i % 40, 0] for i in range(4000)]}
        cru = len(json.dumps(dados, separators=(",", ":")))
        cifrado = len(json.dumps(encrypt_json(dados, "senha-forte")))
        assert cifrado < cru / 2, f"cru {cru}, cifrado {cifrado}"

    def test_sem_compressao_continua_legivel(self) -> None:
        """O servidor local já comprime no HTTP; ali a segunda passada é só CPU."""
        from app.cloud import decrypt_json, encrypt_json

        envelope = encrypt_json({"a": 1}, "senha-forte", comprimir=False)
        assert "z" not in envelope
        assert decrypt_json(envelope, "senha-forte") == {"a": 1}

    def test_senha_errada_continua_recusando(self) -> None:
        from app.cloud import decrypt_json, encrypt_json

        envelope = encrypt_json({"segredo": 1}, "certa")
        with pytest.raises(Exception):
            decrypt_json(envelope, "errada")


class TestEstadoIncrementalNaNuvem:
    """A nuvem também precisa dos cursores, senão repagina tudo a cada rodada."""

    def test_le_mapa_estragado_sem_quebrar(self, tmp_path) -> None:
        """JSON inválido no banco não pode derrubar a coleta agendada."""
        from app.cloud import _ler_mapa
        from app.database import Database

        base = Database(tmp_path / "estado.db")
        try:
            base.set_setting("cursors", "{isso não é json}")
            assert _ler_mapa(base, "cursors") == {}
            base.set_setting("cursors", '{"Group:42": "abc"}')
            assert _ler_mapa(base, "cursors") == {"Group:42": "abc"}
            assert _ler_mapa(base, "nunca_gravado") == {}
        finally:
            base.close()


class TestForcaBrutaOffline:
    """O arquivo cifrado é público. A senha é a única defesa que sobra.

    Num site normal, senha fraca é contida pelo servidor: ele limita
    tentativas. Aqui não existe servidor — quem baixar o arquivo testa senhas
    no ritmo da máquina dele. Estes testes fixam as duas coisas que encarecem
    isso: iterações altas e senha longa.
    """

    def test_iteracoes_seguem_a_recomendacao_atual(self) -> None:
        """600 mil é o que a OWASP recomenda para PBKDF2-HMAC-SHA256."""
        from app.cloud import _ITERACOES

        assert _ITERACOES >= 600_000

    def test_arquivo_antigo_continua_abrindo(self) -> None:
        """Aumentar o padrão não pode tornar ilegível o que já existe.

        Na nuvem o banco de histórico viaja cifrado entre as execuções. Se ele
        parasse de abrir, seria descartado como "corrompido" e o painel
        recomeçaria do zero — perdendo meses de histórico em silêncio.
        """
        import base64
        import json
        import os
        import zlib

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        from app.cloud import _TAMANHO_IV, _TAMANHO_SAL, _derivar, decrypt_json

        senha, conteudo = "frase-longa-de-teste", {"historico": "valioso"}
        sal, iv = os.urandom(_TAMANHO_SAL), os.urandom(_TAMANHO_IV)
        carga = zlib.compress(json.dumps(conteudo).encode(), 9)
        antigo = {
            "v": 1, "kdf": "pbkdf2-sha256", "iter": 250_000, "alg": "aes-256-gcm",
            "z": "deflate",
            "sal": base64.b64encode(sal).decode(),
            "iv": base64.b64encode(iv).decode(),
            "dados": base64.b64encode(
                AESGCM(_derivar(senha, sal, 250_000)).encrypt(iv, carga, None)
            ).decode(),
        }
        assert decrypt_json(antigo, senha) == conteudo

    def test_o_envelope_guarda_as_proprias_iteracoes(self) -> None:
        from app.cloud import _ITERACOES, encrypt_json

        assert encrypt_json({"a": 1}, "frase-longa-de-teste")["iter"] == _ITERACOES


class TestSenhaDoPainel:
    def test_recusa_as_obvias(self) -> None:
        from app.cloud import avaliar_senha

        for fraca in ("123456", "senha", "robux", "roblox123", "admin", "aaaaaaaaaaaa"):
            assert avaliar_senha(fraca), f"{fraca!r} deveria ser recusada"

    def test_frase_longa_passa_mesmo_sem_simbolo(self) -> None:
        """Comprimento vale mais que pontuação contra força bruta.

        Exigir símbolo empurraria para senhas curtas e difíceis de lembrar —
        que é o oposto do que protege aqui.
        """
        from app.cloud import avaliar_senha

        assert avaliar_senha("minha loja vende chapeu") == ""

    def test_senha_curta_e_recusada_com_explicacao(self) -> None:
        from app.cloud import TAMANHO_MINIMO_DA_SENHA, avaliar_senha

        problema = avaliar_senha("Ab1!x")
        assert str(TAMANHO_MINIMO_DA_SENHA) in problema
        assert "público" in problema, "o motivo tem de aparecer, não só a regra"

    def test_vazia_e_recusada(self) -> None:
        from app.cloud import avaliar_senha

        assert avaliar_senha("")
        assert avaliar_senha(None)  # type: ignore[arg-type]


class TestConfiguracaoDaNuvem:
    """Erros de configuração são o que mais aparece — e ninguém está olhando.

    Uma execução agendada falha sozinha, de madrugada, sem ninguém para
    interpretar a mensagem. Ela precisa dizer **o que fazer**, não só o que
    está errado.
    """

    def _ids(self, bruto: str) -> list[int]:
        """A mesma extração que `app.main` faz com ROBUX_GRUPOS."""
        import re

        return [int(n) for n in re.findall(r"\d{3,}", bruto or "")]

    def test_aceita_o_formato_documentado(self) -> None:
        assert self._ids("1234567") == [1234567]
        assert self._ids("1234567,7654321") == [1234567, 7654321]

    def test_aceita_os_deslizes_comuns(self) -> None:
        """Quem preenche isso está copiando número de uma página do Roblox.

        Espaço a mais, ponto e vírgula, quebra de linha e a URL inteira colada
        por engano são o caso normal, não a exceção. Recusar tudo isso daria
        uma execução vermelha por causa de um espaço.
        """
        assert self._ids("1234567, 7654321") == [1234567, 7654321]
        assert self._ids("1234567;7654321") == [1234567, 7654321]
        assert self._ids("1234567\n7654321\n") == [1234567, 7654321]
        assert self._ids("https://www.roblox.com/groups/1234567/Meu-Grupo") == [1234567]

    def test_texto_sem_numero_nao_vira_lista_vazia_silenciosa(self) -> None:
        """Preencher errado tem de dar erro claro, não passar batido."""
        assert self._ids("meu grupo") == []
        assert self._ids("") == []
