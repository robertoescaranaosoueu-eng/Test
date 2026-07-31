"""Ponto de entrada da aplicação.

Modos de uso::

    python -m app.main                    # abre a interface gráfica
    python -m app.main --once             # coleta uma vez e imprime no terminal
    python -m app.main --once --export csv --output vendas.csv
    python -m app.main --list-groups      # descobre os IDs dos seus grupos
    python -m app.main --diagnose         # testa a API real endpoint por endpoint
    python -m app.main --web              # sobe o site (rede local)
    python -m app.main --web --tunel      # sobe o site com endereço público
    python -m app.main --config outro.json --db /caminho/base.db

O modo ``--once`` existe para automação: dá para agendar no Agendador de
Tarefas do Windows ou no cron sem abrir janela nenhuma.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import threading
from pathlib import Path

from . import APP_NAME, __version__
from .database import Database
from .exceptions import RobuxMonitorError
from .settings import CONFIG_PATH, LOG_PATH, SettingsManager
from .utils import format_datetime, format_robux, now_utc, setup_logging

_LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Monta o parser de argumentos de linha de comando."""
    parser = argparse.ArgumentParser(
        prog="robux-monitor",
        description=f"{APP_NAME} — monitor de Robux das últimas 24 horas (janela rolante).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument(
        "--config", type=Path, default=CONFIG_PATH, help="caminho do arquivo de configuração JSON"
    )
    parser.add_argument("--db", type=Path, default=None, help="sobrescreve o caminho do banco")
    parser.add_argument("--verbose", "-v", action="store_true", help="log em nível DEBUG")
    parser.add_argument("--no-log-file", action="store_true", help="não gravar log em arquivo")

    parser.add_argument(
        "--once", action="store_true", help="coleta uma vez no terminal e sai (sem interface)"
    )
    parser.add_argument(
        "--list-groups", action="store_true", help="lista os grupos da conta autenticada e sai"
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="testa cada endpoint da API real do Roblox e mostra o que divergiu",
    )
    parser.add_argument(
        "--export",
        choices=("csv", "xlsx", "json"),
        default=None,
        help="com --once, exporta o resultado no formato indicado",
    )
    parser.add_argument("--output", type=Path, default=None, help="arquivo de saída da exportação")

    web = parser.add_argument_group("site")
    web.add_argument(
        "--web",
        action="store_true",
        help="sobe o painel no navegador (coleta em segundo plano, sem janela)",
    )
    web.add_argument("--porta", type=int, default=None, help="porta do site")
    web.add_argument(
        "--senha", default=None, help="senha do site (sobrescreve a da configuração)"
    )
    web.add_argument(
        "--tunel",
        action="store_true",
        help="abre um endereço público com o cloudflared",
    )
    web.add_argument(
        "--tunel-nome",
        default="",
        help="nome de um túnel já configurado na sua conta Cloudflare (endereço fixo)",
    )

    nuvem = parser.add_argument_group("nuvem")
    nuvem.add_argument(
        "--cloud",
        action="store_true",
        help="coleta uma vez e publica o painel cifrado (para rodar num agendador)",
    )
    nuvem.add_argument(
        "--saida",
        type=Path,
        default=Path("docs"),
        help="pasta do site publicado (padrão: docs)",
    )
    nuvem.add_argument(
        "--base-cifrada",
        type=Path,
        default=None,
        help="arquivo do banco cifrado que sobrevive entre execuções",
    )
    return parser


def _print_report(result, tz_name: str, periodo: str = "últimas 24 h") -> None:
    """Imprime o relatório da coleta no terminal (modo ``--once``)."""
    stats = result.stats
    line = "─" * 68

    print(f"\n{line}")
    print(f" {APP_NAME} — período: {periodo} ({tz_name})")
    print(
        f" {format_datetime(result.window_start, tz_name)}"
        f"  →  {format_datetime(result.window_end, tz_name)}"
    )
    print(line)
    print(f" Total de Robux ......... {format_robux(stats.total_robux)}")
    print(f" Quantidade de vendas ... {stats.sale_count}")
    print(f" Média por venda ........ {format_robux(round(stats.average_robux))}")
    if stats.highest:
        print(f" Maior venda ............ {format_robux(stats.highest.robux)}  ({stats.highest.item_name})")
    if stats.lowest:
        print(f" Menor venda ............ {format_robux(stats.lowest.robux)}  ({stats.lowest.item_name})")
    print(line)
    print(" Por tipo:")
    for breakdown in stats.by_type:
        share = breakdown.share(stats.total_robux)
        print(
            f"   {breakdown.item_type:<28} {format_robux(breakdown.total_robux):>12} Robux"
            f"   ({breakdown.sale_count} vendas, {share:.1f}%)"
        )
    if not stats.by_type:
        print("   (nenhuma venda na janela)")

    if result.balances:
        print(line)
        print(f" {'Saldo por fonte':<32} {'Disponível':>13} {'Pendente':>13} {'Total':>13}")
        for balance in result.balances:
            conta = f"[{balance.account_label}] " if balance.account_label else ""
            nome = f"{conta}{balance.source_name}"[:32]
            disponivel = format_robux(balance.robux) if balance.ok else "—"
            pendente = format_robux(balance.pending_robux) if balance.pending_ok else "—"
            print(
                f"   {nome:<30} {disponivel:>13} {pendente:>13}"
                f" {format_robux(balance.total_robux):>13}"
            )
            if balance.error or balance.pending_error:
                print(f"      ! {balance.error or balance.pending_error}")
        print(
            f"   {'TOTAL':<30} {format_robux(result.total_balance):>13}"
            f" {format_robux(result.total_pending):>13}"
            f" {format_robux(result.total_with_pending):>13}"
        )

    print(line)
    print(f" Estratégia: {result.strategy} · duração: {result.duration_ms} ms")
    for warning in result.warnings:
        print(f" ! {warning}")
    print(f"{line}\n")


def run_once(manager: SettingsManager, args: argparse.Namespace) -> int:
    """Executa uma coleta sem interface. Devolve o código de saída."""
    from .scraper import SalesCollector
    from .ui import SalesExporter  # exportadores ficam junto da camada de saída

    settings = manager.settings
    collector = SalesCollector(settings)
    database = Database(settings.database_file)

    try:
        started = now_utc()
        result = collector.collect(
            progress=lambda message, fraction: print(f"  [{fraction * 100:3.0f}%] {message}"),
            asset_type_seed=database.asset_type_cache(),
        )
        new_sales = database.upsert_sales(result.sales)
        database.record_collection(
            started=started,
            finished=now_utc(),
            window_start=result.window_start,
            window_end=result.window_end,
            sales_found=len(result.sales),
            new_sales=new_sales,
            total_robux=result.stats.total_robux,
            strategy=result.strategy,
            status="ok" if result.ok else "avisos",
            message=" | ".join(result.warnings),
            targets=result.targets,
        )

        _print_report(result, settings.timezone, settings.window_description)
        print(f" {new_sales} venda(s) nova(s) gravada(s) em {database.path}\n")

        if args.export:
            exporter = SalesExporter(settings.timezone)
            stamp = now_utc().strftime("%Y%m%d_%H%M")
            output = args.output or settings.export_dir / f"robux_24h_{stamp}.{args.export}"
            output = Path(output).expanduser()
            output.parent.mkdir(parents=True, exist_ok=True)
            if args.export == "csv":
                exporter.to_csv(result.sales, output)
            elif args.export == "xlsx":
                exporter.to_excel(result.sales, output, result.stats)
            else:
                exporter.to_json(result.sales, output, result.stats)
            print(f" Exportado para {output}\n")
        return 0
    except RobuxMonitorError as exc:
        print(f"\n[ERRO] {exc.user_message}\n", file=sys.stderr)
        return 2
    finally:
        collector.close()
        database.close()


def list_groups(manager: SettingsManager) -> int:
    """Imprime os grupos de cada conta cadastrada (para preencher a config)."""
    from .scraper import SalesCollector

    settings = manager.settings
    if not settings.accounts:
        print(
            "\n[ERRO] Nenhuma conta cadastrada. Abra a interface e adicione uma conta,\n"
            "       ou copie o config.example.json para ~/.robux_monitor/config.json.\n",
            file=sys.stderr,
        )
        return 2

    collector = SalesCollector(settings)
    falhas = 0
    try:
        for account in settings.accounts:
            print(f"\n{'═' * 68}")
            try:
                user_id, name = collector.identity(account)
                print(f" Conta '{account.label}' — autenticada como {name} (ID {user_id})")
                print(f" account_id: {account.account_id}")
                print(f"{'═' * 68}")

                groups = collector.available_groups(account)
                if not groups:
                    print(" Nenhum grupo encontrado.")
                    continue
                print(f" {'ID':<14} Nome")
                print(f" {'-' * 12}   {'-' * 44}")
                for group in groups:
                    print(f" {group.target_id:<14} {group.name}")
            except RobuxMonitorError as exc:
                falhas += 1
                print(f" Conta '{account.label}': {exc.user_message}")

        print(
            "\n Marque os grupos desejados na aba Configurações da interface, ou preencha\n"
            " 'group_ids' dentro da conta correspondente no arquivo de configuração.\n"
        )
        return 2 if falhas == len(settings.accounts) else 0
    finally:
        collector.close()


def run_diagnostics(manager: SettingsManager) -> int:
    """Bate em cada endpoint real e imprime o relatório. ``0`` se tudo passou.

    O código de saída existe para automação: dá para agendar isto e ser
    avisado quando o Roblox mudar alguma coisa, antes de o app começar a
    mostrar zero sem explicação.
    """
    from .diagnostics import ApiDiagnostics

    database = Database(manager.settings.database_file)
    try:
        diagnostico = ApiDiagnostics(manager.settings, database)
        relatorio = diagnostico.run(progress=lambda mensagem: print(f"  · {mensagem}"))
        print(relatorio.to_text())
        return 0 if relatorio.tudo_ok else 1
    except RobuxMonitorError as exc:
        print(f"\n[ERRO] {exc.user_message}\n", file=sys.stderr)
        return 2
    finally:
        database.close()


def run_cloud(manager: SettingsManager, args: argparse.Namespace) -> int:
    """Uma coleta e uma publicação — o que o agendador da nuvem executa.

    Tudo o que é sensível vem de variável de ambiente, nunca de arquivo:
    ``ROBLOSECURITY`` (o cookie) e ``ROBUX_SENHA`` (a senha do painel). Assim
    nenhum segredo pode ser commitado por engano junto com o código.

    O banco viaja entre as execuções como um arquivo cifrado. Sem ele, cada
    rodada começaria do zero e o painel perderia o histórico, a comparação com
    ontem e o gráfico dos últimos 30 dias.
    """
    from .cloud import (
        ENV_PASSWORD,
        avaliar_senha,
        cookie_do_ambiente,
        decrypt_file,
        encrypt_file,
        run_cloud_collection,
    )
    from .settings import AccountConfig
    from .web_page import STATIC_HTML

    settings = manager.settings
    senha = (os.environ.get(ENV_PASSWORD) or "").strip()
    cookie = cookie_do_ambiente()

    faltando = [
        nome
        for nome, valor in (("ROBLOSECURITY", cookie), (ENV_PASSWORD, senha))
        if not valor
    ]
    if faltando:
        print(
            f"\n[ERRO] Faltam as variáveis de ambiente: {', '.join(faltando)}.\n"
            "       No GitHub, elas ficam em Settings → Secrets and variables →\n"
            "       Actions → New repository secret.\n",
            file=sys.stderr,
        )
        return 2

    # A senha é conferida ANTES de coletar. Publicar um painel protegido por
    # uma senha fraca é pior que não publicar: o arquivo cifrado fica num
    # endereço público, e quem o baixar testa senhas offline, sem limite de
    # tentativas. Falhar aqui custa uma execução; descobrir depois custa o
    # faturamento exposto.
    problema = avaliar_senha(senha)
    if problema:
        print(
            f"\n[ERRO] Senha do painel recusada: {problema}\n"
            f"       Troque o segredo {ENV_PASSWORD} no GitHub e rode de novo.\n"
            "       (Settings → Secrets and variables → Actions)\n",
            file=sys.stderr,
        )
        return 2

    # A conta da nuvem é montada aqui, na memória, a partir do ambiente. O
    # config.json commitado no repositório continua sem cookie nenhum.
    if not settings.accounts:
        settings.accounts = [AccountConfig(label="Nuvem")]
    settings.accounts[0].cookie = cookie
    settings.encrypt_cookies = False  # não há DPAPI num runner Linux

    # Grupos pelo ambiente, para quem prefere não editar JSON. O valor do
    # arquivo continua valendo quando a variável não existe.
    #
    # A extração é tolerante de propósito: quem preenche isso está copiando
    # números de uma página do Roblox, e é natural colar a URL inteira, separar
    # com espaço, ou deixar uma quebra de linha no fim. Exigir o formato exato
    # transformaria um deslize de digitação numa execução vermelha com uma
    # mensagem que não explica nada.
    bruto = os.environ.get("ROBUX_GRUPOS") or ""
    encontrados = [int(n) for n in re.findall(r"\d{3,}", bruto)]
    if encontrados:
        settings.accounts[0].group_ids = encontrados
    elif bruto.strip():
        print(
            f"\n[ERRO] A variável ROBUX_GRUPOS foi preenchida ({bruto.strip()[:60]!r})\n"
            "       mas não achei nenhum número de grupo nela.\n"
            "       Esperado: só os IDs, separados por vírgula. Ex.: 1234567,7654321\n",
            file=sys.stderr,
        )
        return 2
    if os.environ.get("ROBUX_CONTA_PESSOAL", "").strip().lower() in ("1", "true", "sim"):
        settings.accounts[0].monitor_user_account = True

    webhook = (os.environ.get("DISCORD_WEBHOOK") or "").strip()
    if webhook:
        settings.discord_webhook_url = webhook
    settings.desktop_notifications = False  # não há área de trabalho no runner
    settings.validate()

    if not settings.accounts[0].has_targets:
        print(
            "\n[ERRO] Falta dizer QUAL grupo monitorar. O cookie e a senha estão\n"
            "       certos — só isto está faltando.\n"
            "\n"
            "       COMO RESOLVER (1 minuto):\n"
            "\n"
            "       1. Abra a página do seu grupo no Roblox. O endereço é assim:\n"
            "             roblox.com/groups/1234567/NomeDoGrupo\n"
            "                              ^^^^^^^ este número é o ID\n"
            "\n"
            "       2. No GitHub: Settings -> Secrets and variables -> Actions\n"
            "          -> New repository secret\n"
            "             Name:   ROBUX_GRUPOS\n"
            "             Secret: 1234567          (vários? separe por vírgula)\n"
            "\n"
            "       3. Actions -> Coletar Robux -> Run workflow\n"
            "\n"
            "       (No seu PC, 'python -m app.main --list-groups' também lista\n"
            "        os IDs de todos os grupos que o cookie enxerga.)\n",
            file=sys.stderr,
        )
        return 2

    saida = Path(args.saida)
    base_cifrada = args.base_cifrada or (saida / "base.db.enc")
    caminho_banco = Path(settings.database_file)

    restaurado = decrypt_file(base_cifrada, caminho_banco, senha)
    print(f" Banco anterior: {'restaurado' if restaurado else 'não havia — começando novo'}")

    database = Database(caminho_banco)
    try:
        resultado = run_cloud_collection(
            settings, database, saida=saida / "dados.json", senha=senha
        )
    finally:
        database.close()

    # A página é reescrita a cada rodada de propósito: assim uma atualização do
    # aplicativo chega ao celular sem exigir nenhum passo manual.
    (saida / "index.html").write_text(STATIC_HTML, encoding="utf-8")
    (saida / ".nojekyll").write_text("", encoding="ascii")
    encrypt_file(caminho_banco, base_cifrada, senha)

    print(f"\n {resultado.resumo()}")
    print(f" Publicado em {saida}/\n")

    if resultado.sessao_expirada:
        _avisar_sessao_expirada(settings, resultado)
        # Código 1 faz o GitHub marcar a execução em vermelho: fica visível na
        # lista de execuções que algo precisa de atenção, sem depender de você
        # abrir o painel para descobrir.
        return 1
    return 0 if resultado.ok else 1


def _avisar_sessao_expirada(settings, resultado) -> None:
    """Manda o aviso pelo Discord — a falha não pode passar despercebida.

    Uma sessão vencida na nuvem é silenciosa por natureza: o site continua no
    ar, mostrando o último número que deu certo. Sem aviso, dá para passar dias
    olhando um valor congelado achando que as vendas pararam.
    """
    if not settings.discord_webhook_url:
        return
    try:
        from .notifications import Alert, Notifier

        Notifier(settings).send(
            Alert(
                kind="session",
                key=f"nuvem:{now_utc():%Y-%m-%d}",
                title="O cookie da nuvem expirou",
                message=(
                    "A coleta na nuvem parou de funcionar: o Roblox não aceita "
                    "mais o cookie guardado no segredo ROBLOSECURITY.\n\n"
                    "O painel continua no ar, mas com os últimos números que "
                    "deram certo. Gere um cookie novo e atualize o segredo no "
                    "GitHub para voltar a atualizar."
                ),
                level="bad",
            )
        )
    except Exception:  # noqa: BLE001 - o aviso é extra, não pode derrubar o job
        _LOGGER.exception("Falha ao avisar sobre a sessão expirada")


def run_web(manager: SettingsManager, args: argparse.Namespace) -> int:
    """Sobe o site e coleta em segundo plano, sem abrir janela nenhuma.

    Diferente do site que a janela liga, este modo **também coleta**: é o que
    permite deixar o painel no ar num computador sem interface gráfica, ou
    minimizado num terminal.
    """
    import time

    from .scraper import SalesCollector
    from .tunnel import INSTRUCOES, CloudflareTunnel
    from .web import WebServer

    settings = manager.settings
    if args.porta:
        settings.web_port = int(args.porta)
    senha = args.senha or settings.web_password
    if not senha:
        print(
            "\n[ERRO] O site precisa de uma senha.\n"
            "       Use --senha SUA_SENHA, ou defina uma em Ajustes → Site.\n",
            file=sys.stderr,
        )
        return 2

    database = Database(settings.database_file)
    collector = SalesCollector(settings)
    parar = threading.Event()

    try:
        servidor = WebServer(
            settings,
            database,
            host=settings.web_host,
            port=settings.web_port,
            password=senha,
        )
        servidor.start()
    except OSError as exc:
        print(
            f"\n[ERRO] Não consegui abrir a porta {settings.web_port}: {exc}\n"
            "       Provavelmente ela já está em uso. Tente --porta 8080.\n",
            file=sys.stderr,
        )
        database.close()
        collector.close()
        return 2

    tunel: CloudflareTunnel | None = None
    if args.tunel:
        tunel = CloudflareTunnel(
            servidor.port, nome=args.tunel_nome
        )
        if not tunel.disponivel:
            print(f"\n[AVISO] {INSTRUCOES}\n")
            tunel = None
        else:
            print("\n Abrindo o túnel público…")
            if not tunel.start():
                print(f"\n [AVISO] {tunel.erro}\n")
                print(" O site continua no ar na sua rede local.\n")

    linha = "─" * 68
    print(f"\n{linha}")
    print(f" {APP_NAME} — site no ar")
    print(linha)
    print(f" Neste computador ... {servidor.local_url}")
    print(f" Na sua rede ........ {servidor.lan_url()}")
    if tunel is not None and tunel.url:
        print(f" De qualquer lugar .. {tunel.url}")
    print(f" Senha .............. {'*' * len(senha)}  ({len(senha)} caracteres)")
    print(linha)
    print(" Ctrl+C encerra.\n")

    def coletar() -> None:
        """Laço de coleta: mesma cadência da janela."""
        while not parar.is_set():
            inicio = now_utc()
            try:
                resultado = collector.collect(asset_type_seed=database.asset_type_cache())
                novas = database.upsert_sales(resultado.sales)
                database.record_collection(
                    started=inicio,
                    finished=now_utc(),
                    window_start=resultado.window_start,
                    window_end=resultado.window_end,
                    sales_found=len(resultado.sales),
                    new_sales=novas,
                    total_robux=resultado.stats.total_robux,
                    strategy=resultado.strategy,
                    status="ok" if resultado.ok else "avisos",
                    message=" | ".join(resultado.warnings),
                    targets=resultado.targets,
                )
                if resultado.balances:
                    database.record_balances(resultado.balances)
                print(
                    f" [{format_datetime(now_utc(), settings.timezone)[11:19]}] "
                    f"{format_robux(resultado.stats.total_robux)} Robux · "
                    f"{resultado.stats.sale_count} vendas · {novas} nova(s)"
                )
            except RobuxMonitorError as exc:
                print(f" [ERRO] {exc.user_message}", file=sys.stderr)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Falha na coleta")
            parar.wait(max(60, settings.refresh_interval_minutes * 60))

    threading.Thread(target=coletar, name="coleta-web", daemon=True).start()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n Encerrando…")
    finally:
        parar.set()
        if tunel is not None:
            tunel.stop()
        servidor.stop()
        collector.close()
        database.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Função principal. Devolve o código de saída do processo."""
    args = build_parser().parse_args(argv)
    setup_logging(None if args.no_log_file else LOG_PATH, verbose=args.verbose)
    _LOGGER.info("%s v%s iniciando…", APP_NAME, __version__)

    manager = SettingsManager(args.config)
    if args.db:
        manager.settings.database_path = str(args.db)

    if args.list_groups:
        return list_groups(manager)
    if args.diagnose:
        return run_diagnostics(manager)
    if args.web:
        return run_web(manager, args)
    if args.cloud:
        return run_cloud(manager, args)
    if args.once:
        return run_once(manager, args)

    # Modo padrão: interface gráfica.
    try:
        from .ui import run
    except ImportError as exc:  # pragma: no cover - ambiente sem Tk
        print(
            "\n[ERRO] Não foi possível carregar a interface gráfica.\n"
            f"       Detalhe: {exc}\n"
            "       No Linux instale o Tk:  sudo apt install python3-tk\n"
            "       Ou use o modo terminal:  python -m app.main --once\n",
            file=sys.stderr,
        )
        return 3

    try:
        run(manager)
    except KeyboardInterrupt:  # pragma: no cover
        _LOGGER.info("Interrompido pelo usuário.")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
