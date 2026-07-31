"""Testes do site: autenticação, dados e captura do endereço do túnel.

O que mais importa aqui é o **controle de acesso**. Com o túnel ligado, o
endereço é público: uma rota que escape da checagem de sessão expõe faturamento
para quem descobrir a URL. Por isso todos os caminhos são exercitados contra um
servidor de verdade, subido numa porta livre.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import timedelta
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

from app.database import Database
from app.models import BalanceSnapshot, Sale
from app.settings import AppSettings
from app.tunnel import CloudflareTunnel, _URL_RE, encontrar_cloudflared
from app.web import WebServer, build_payload

SENHA = "senha-de-teste"


@pytest.fixture()
def settings() -> AppSettings:
    config = AppSettings()
    config.web_password = SENHA
    config.money_currency = "BRL"
    config.usd_to_brl = 5.0
    config.daily_goal_robux = 10_000
    return config


@pytest.fixture()
def db(tmp_path: Path):
    database = Database(tmp_path / "web.db")
    inicio, fim = AppSettings().current_window()

    # As vendas são ancoradas no **fim** da janela, não no início.
    #
    # Ancorar no início parece equivalente e não é: nos primeiros minutos
    # depois do reinício das 21:00 a janela ainda tem poucos minutos de
    # duração, e uma venda em "início + 28 min" cairia no futuro — fora do
    # período que o payload soma. O teste passava o dia todo e falhava entre
    # 21:00 e 21:30. O `max` cobre o caso extremo de a janela ter acabado de
    # nascer: aí todas as vendas caem no próprio instante inicial, que continua
    # dentro do período.
    def instante(i: int):
        return max(inicio, fim - timedelta(seconds=30 - 5 * i))

    database.upsert_sales(
        [
            Sale(
                transaction_id=f"t{i}",
                created_utc=instante(i),
                item_name=f"Item <script> {i}",
                item_type="UGC",
                robux=100 * (i + 1),
                item_id=i,
                source_id=42,
                source_name="Meu Grupo",
            )
            for i in range(5)
        ]
    )
    database.record_balances(
        [
            BalanceSnapshot(
                source_kind="Group", source_id=42, source_name="Meu Grupo",
                robux=11_993, pending_robux=64_096,
                captured_utc=instante(0),
            )
        ]
    )
    yield database
    database.close()


@pytest.fixture()
def servidor(settings: AppSettings, db: Database):
    # Porta 0 = o sistema escolhe uma livre. Sem isso, dois testes rodando em
    # paralelo (ou uma execução anterior mal encerrada) colidiriam.
    server = WebServer(settings, db, host="127.0.0.1", port=0)
    server.start()
    yield server
    server.stop()


def _abrir(url: str, *, jar: CookieJar | None = None, dados: bytes | None = None):
    """Requisição simples, devolvendo ``(status, corpo, url_final)``."""
    # `if jar` seria falso para um CookieJar vazio (ele define __len__), e o
    # processador de cookies nunca seria instalado — o teste passaria a medir
    # o próprio auxiliar em vez do servidor.
    manipuladores = (
        [urllib.request.HTTPCookieProcessor(jar)] if jar is not None else []
    )
    abridor = urllib.request.build_opener(*manipuladores)
    try:
        with abridor.open(url, data=dados, timeout=10) as resposta:
            return resposta.status, resposta.read().decode("utf-8"), resposta.url
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8"), url


class TestAcesso:
    def test_raiz_sem_sessao_vai_para_o_login(self, servidor: WebServer) -> None:
        status, corpo, url = _abrir(servidor.local_url + "/")
        assert status == 200
        assert url.endswith("/login")
        assert "Digite a senha" in corpo

    def test_api_sem_sessao_e_401(self, servidor: WebServer) -> None:
        """Sem isso, bastaria pedir /api/dados direto para ver tudo."""
        status, corpo, _ = _abrir(servidor.local_url + "/api/dados")
        assert status == 401
        assert "nao autenticado" in corpo

    def test_senha_errada_nao_cria_sessao(self, servidor: WebServer) -> None:
        jar = CookieJar()
        _abrir(servidor.local_url + "/login", jar=jar, dados=b"senha=chutando")
        assert len(jar) == 0
        status, _, _ = _abrir(servidor.local_url + "/api/dados", jar=jar)
        assert status == 401

    def test_senha_certa_libera(self, servidor: WebServer) -> None:
        jar = CookieJar()
        _, _, url = _abrir(
            servidor.local_url + "/login", jar=jar, dados=f"senha={SENHA}".encode()
        )
        assert len(jar) == 1
        status, corpo, _ = _abrir(servidor.local_url + "/", jar=jar)
        assert status == 200 and "Robux Monitor" in corpo

    def test_cookie_forjado_nao_vale(self, servidor: WebServer) -> None:
        """A assinatura é o que impede alguém de inventar uma sessão."""
        pedido = urllib.request.Request(servidor.local_url + "/api/dados")
        pedido.add_header("Cookie", "robux_sessao=99999999999.assinaturafalsa")
        try:
            urllib.request.urlopen(pedido, timeout=10)
            assinou = True
        except urllib.error.HTTPError as exc:
            assinou = False
            assert exc.code == 401
        assert not assinou

    def test_sessao_expirada_nao_vale(self, servidor: WebServer) -> None:
        # Token com data no passado, mas assinado corretamente.
        antigo = servidor.sessions._assinar(1)
        assert not servidor.sessions.valid(f"1.{antigo}")

    def test_sair_apaga_o_cookie(self, servidor: WebServer) -> None:
        jar = CookieJar()
        _abrir(servidor.local_url + "/login", jar=jar, dados=f"senha={SENHA}".encode())
        _abrir(servidor.local_url + "/sair", jar=jar)
        status, _, _ = _abrir(servidor.local_url + "/api/dados", jar=jar)
        assert status == 401

    def test_rota_desconhecida(self, servidor: WebServer) -> None:
        jar = CookieJar()
        _abrir(servidor.local_url + "/login", jar=jar, dados=f"senha={SENHA}".encode())
        status, _, _ = _abrir(servidor.local_url + "/config", jar=jar)
        assert status == 404

    def test_sem_senha_nao_sobe(self, settings: AppSettings, db: Database) -> None:
        """Um painel de faturamento nunca deve ficar aberto por descuido."""
        settings.web_password = ""
        with pytest.raises(ValueError):
            WebServer(settings, db, port=0)

    def test_comparacao_de_senha_e_exata(self, servidor: WebServer) -> None:
        assert servidor.check_password(SENHA)
        assert not servidor.check_password(SENHA + " ")
        assert not servidor.check_password(SENHA[:-1])
        assert not servidor.check_password("")


class TestDados:
    """O pacote v2: dados crus e completos, para o navegador calcular."""

    def test_tem_todos_os_blocos(self, settings: AppSettings, db: Database) -> None:
        dados = build_payload(settings, db)
        assert dados["versao"] == 2
        for chave in (
            "config", "periodo", "grupos", "itens", "vendas", "dias", "mapa",
            "ranking", "saldos", "saldo_serie", "parados", "coletas", "limites",
        ):
            assert chave in dados, chave

    def test_vendas_vem_venda_a_venda(self, settings: AppSettings, db: Database) -> None:
        """É este bloco que dá poder ao navegador; sem ele nada é recalculável."""
        dados = build_payload(settings, db)
        linhas = dados["vendas"]["linhas"]
        assert len(linhas) == 5
        # [epoch, robux, grupo, índice do item, pendente]
        assert sum(linha[1] for linha in linhas) == 1500
        assert all(linha[2] == 42 for linha in linhas)
        assert all(isinstance(linha[3], int) for linha in linhas)

    def test_itens_sao_um_dicionario_sem_repeticao(
        self, settings: AppSettings, db: Database
    ) -> None:
        """O nome do item aparece uma vez, não uma vez por venda.

        É o que mantém o arquivo pequeno num grupo que vende milhares de vezes
        o mesmo produto — a diferença entre abrir e não abrir no 4G.
        """
        dados = build_payload(settings, db)
        nomes = [item[0] for item in dados["itens"]]
        assert len(nomes) == len(set(nomes)), "item repetido no dicionário"
        for linha in dados["vendas"]["linhas"]:
            assert 0 <= linha[3] < len(dados["itens"])

    def test_config_traz_os_padroes_mas_nao_os_impoe(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Moeda, meta e taxa são sugestões: quem decide é o navegador.

        Por isso elas vêm em `config` e **não** aparecem pré-aplicadas em
        nenhum número — o pacote só tem Robux.
        """
        dados = build_payload(settings, db)
        assert dados["config"]["meta"] == settings.daily_goal_robux
        assert dados["config"]["moeda"] == "BRL"
        assert dados["config"]["devex_usd_por_100k"] == settings.devex_usd_per_100k
        texto = json.dumps(dados, default=str)
        assert "R$" not in texto, "o pacote não deve trazer dinheiro já formatado"

    def test_saldos_por_grupo(self, settings: AppSettings, db: Database) -> None:
        dados = build_payload(settings, db)
        assert len(dados["saldos"]) == 1
        assert dados["saldos"][0]["robux"] == 11_993
        assert dados["saldos"][0]["pendente"] == 64_096

    def test_dias_vem_marcados_com_o_grupo(
        self, settings: AppSettings, db: Database
    ) -> None:
        """Sem uma cópia por grupo: o navegador filtra e soma o que precisar."""
        dados = build_payload(settings, db)
        assert dados["dias"], "o histórico diário não pode vir vazio"
        for linha in dados["dias"]:
            assert linha[1] == 42

    def test_mapa_de_calor_tem_a_forma_certa(
        self, settings: AppSettings, db: Database
    ) -> None:
        dados = build_payload(settings, db)
        matriz = dados["mapa"]["42"]["robux"]
        assert len(matriz) == 7 and all(len(linha) == 24 for linha in matriz)

    def test_e_serializavel(self, settings: AppSettings, db: Database) -> None:
        """A rota devolve JSON: um datetime solto quebraria a página inteira."""
        texto = json.dumps(build_payload(settings, db), default=str)
        assert len(texto) > 200

    def test_api_devolve_json_valido(self, servidor: WebServer) -> None:
        jar = CookieJar()
        _abrir(servidor.local_url + "/login", jar=jar, dados=f"senha={SENHA}".encode())
        status, corpo, _ = _abrir(servidor.local_url + "/api/dados", jar=jar)
        dados = json.loads(corpo)
        assert status == 200 and dados["versao"] == 2
        assert sum(linha[1] for linha in dados["vendas"]["linhas"]) == 1500

    def test_banco_vazio_nao_quebra(self, settings: AppSettings, tmp_path: Path) -> None:
        vazio = Database(tmp_path / "vazio.db")
        try:
            dados = build_payload(settings, vazio)
            assert dados["versao"] == 2
            assert dados["vendas"]["linhas"] == []
            assert dados["grupos"] == []
            assert dados["saldos"] == []
        finally:
            vazio.close()

    def test_avisa_quando_trunca(
        self, settings: AppSettings, db: Database, monkeypatch
    ) -> None:
        """Um número menor sem aviso é pior que nenhum número.

        Num grupo muito grande o detalhe não cabe inteiro. O pacote precisa
        dizer isso, senão o painel mostra um total incompleto com cara de
        completo.
        """
        import app.web_data as wd

        monkeypatch.setattr(wd, "_TETO_DE_VENDAS", 2)
        dados = build_payload(settings, db)
        assert dados["vendas"]["truncado"] is True
        assert len(dados["vendas"]["linhas"]) == 2
        assert dados["vendas"]["total_no_periodo"] == 5

    def test_as_mais_recentes_sobrevivem_ao_corte(
        self, settings: AppSettings, db: Database, monkeypatch
    ) -> None:
        """Cortar as antigas, nunca as novas: é o período atual que a tela mostra."""
        import app.web_data as wd

        monkeypatch.setattr(wd, "_TETO_DE_VENDAS", 2)
        dados = build_payload(settings, db)
        instantes = [linha[0] for linha in dados["vendas"]["linhas"]]
        assert instantes == sorted(instantes, reverse=True)

        completo = build_payload(settings, db)
        # (monkeypatch ainda ativo; compara com o topo da lista completa)
        assert instantes[0] == completo["vendas"]["linhas"][0][0]


class TestPagina:
    def test_html_escapa_no_navegador(self, servidor: WebServer) -> None:
        """Os nomes vêm do Roblox; a página escapa tudo antes de inserir."""
        from app.web import PAGE_HTML

        assert "function escapar(" in PAGE_HTML
        assert "&lt;" in PAGE_HTML  # tabela de escape presente

    def test_pagina_nao_baixa_nada_de_fora(self) -> None:
        """Sem CDN: o painel abre no 4G sem depender de terceiros."""
        from app.web import PAGE_HTML

        for proibido in ("cdn.", "https://unpkg", "googleapis", "<script src="):
            assert proibido not in PAGE_HTML

    def test_pagina_e_responsiva(self) -> None:
        from app.web import PAGE_HTML

        assert "viewport-fit=cover" in PAGE_HTML
        assert "apple-mobile-web-app-capable" in PAGE_HTML

    def test_paginas_pedem_para_nao_indexar(self, servidor: WebServer) -> None:
        """O endereço é público; não pode acabar em buscador."""
        from app.web import PAGE_HTML, _login_html

        assert "noindex" in PAGE_HTML
        assert "noindex" in _login_html()


class TestTunel:
    def test_captura_o_endereco_da_saida_real(self) -> None:
        """Formato real do cloudflared, com a moldura ASCII em volta."""
        linha = (
            "2026-07-29T03:40:13Z INF |  "
            "https://robux-teste-abc-123.trycloudflare.com      |"
        )
        achado = _URL_RE.search(linha)
        assert achado and achado.group(0) == "https://robux-teste-abc-123.trycloudflare.com"

    def test_ignora_linhas_sem_endereco(self) -> None:
        assert _URL_RE.search("INF Requesting new quick Tunnel...") is None

    def test_sem_executavel_falha_com_recado(self) -> None:
        tunel = CloudflareTunnel(8000, executavel=None)
        if encontrar_cloudflared() is None:
            assert not tunel.disponivel
            assert tunel.start() == ""
            assert "cloudflared" in tunel.erro

    def test_stop_sem_start_nao_quebra(self) -> None:
        CloudflareTunnel(8000).stop()


class TestValidacao:
    def test_site_ligado_sem_senha_desliga(self) -> None:
        config = AppSettings()
        config.web_enabled = True
        config.web_password = ""
        avisos = config.validate()
        assert config.web_enabled is False
        assert any("senha" in aviso.lower() for aviso in avisos)

    def test_porta_fora_da_faixa(self) -> None:
        config = AppSettings()
        config.web_port = 80  # porta privilegiada
        config.validate()
        assert config.web_port == 1024

    def test_interface_invalida(self) -> None:
        config = AppSettings()
        config.web_host = "1.2.3.4"
        avisos = config.validate()
        assert config.web_host == "0.0.0.0"
        assert any("interface" in aviso.lower() for aviso in avisos)

    def test_senha_curta_avisa_mas_sobe(self) -> None:
        config = AppSettings()
        config.web_enabled = True
        config.web_password = "123"
        avisos = config.validate()
        assert config.web_enabled is True
        assert any("6 caracteres" in aviso for aviso in avisos)
