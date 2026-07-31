"""Diagnóstico da integração com a API real do Roblox.

Por que isto existe
-------------------
A suíte de testes valida o comportamento do código contra uma sessão simulada
— ou seja, prova que ele faz o certo **com o formato de resposta que eu supus**.
Se o Roblox renomear um campo, mover um endpoint ou mudar a paginação, nenhum
teste acusa: o app simplesmente mostra zero, ou um número errado, sem explicar
por quê.

Este módulo fecha essa lacuna. Ele usa o seu cookie de verdade, chama cada
endpoint que o aplicativo depende e compara **os campos que chegaram** com os
**que o parser espera**. O resultado é um relatório que aponta exatamente onde
a realidade divergiu da expectativa.

Uso::

    python -m app.main --diagnose

Nenhum dado é enviado para lugar nenhum, e o cookie nunca aparece na saída.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

from .exceptions import RobuxMonitorError
from .models import Sale, TransactionTarget
from .utils import format_robux, now_utc

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = ["CheckResult", "DiagnosticReport", "ApiDiagnostics"]

_LOGGER = logging.getLogger(__name__)

#: Campos que cada resposta precisa ter para o aplicativo funcionar.
#: É a expectativa do parser escrita de forma explícita — quando um destes some
#: da resposta real, o diagnóstico aponta o nome exato.
CAMPOS_ESPERADOS: Mapping[str, tuple[str, ...]] = {
    "autenticacao": ("id", "name"),
    "grupos": ("data",),
    "transacoes": ("data",),
    "transacao_item": ("id", "created", "currency", "details"),
    "saldo": ("robux",),
    "pendentes": ("pendingRobux",),
    "asset": ("AssetTypeId",),
}

#: Quantos alvos são checados. Mais que isso só repetiria o mesmo resultado.
_MAX_ALVOS = 3


@dataclass(frozen=True, slots=True)
class CheckResult:
    """Resultado de uma verificação individual."""

    nome: str
    endpoint: str
    ok: bool
    detalhe: str = ""
    recebidos: tuple[str, ...] = ()
    faltando: tuple[str, ...] = ()
    amostra: str = ""

    @property
    def simbolo(self) -> str:
        return "OK  " if self.ok else "FALHA"


@dataclass
class DiagnosticReport:
    """Relatório completo, pronto para imprimir ou mostrar numa janela."""

    checks: list[CheckResult] = field(default_factory=list)
    resumo: str = ""

    @property
    def tudo_ok(self) -> bool:
        return all(check.ok for check in self.checks)

    @property
    def falhas(self) -> list[CheckResult]:
        return [check for check in self.checks if not check.ok]

    def to_text(self) -> str:
        """Relatório legível, em texto puro."""
        linha = "─" * 74
        partes = [f"\n{linha}", " DIAGNÓSTICO DA API DO ROBLOX", linha]

        for check in self.checks:
            partes.append(f" [{check.simbolo}] {check.nome}")
            partes.append(f"          {check.endpoint}")
            if check.detalhe:
                partes.append(f"          {check.detalhe}")
            if check.faltando:
                partes.append(
                    f"          CAMPOS AUSENTES: {', '.join(check.faltando)}"
                )
            if check.recebidos:
                recebidos = ", ".join(check.recebidos[:14])
                if len(check.recebidos) > 14:
                    recebidos += f", … (+{len(check.recebidos) - 14})"
                partes.append(f"          recebidos: {recebidos}")
            if check.amostra:
                partes.append(f"          amostra: {check.amostra}")
            partes.append("")

        partes.append(linha)
        partes.append(f" {self.resumo}")
        partes.append(linha + "\n")
        return "\n".join(partes)


class ApiDiagnostics:
    """Executa as verificações contra a API real."""

    def __init__(
        self, settings: "AppSettings", database: "Database | None" = None
    ) -> None:
        self._settings = settings
        #: Opcional. Quando presente, habilita a conferência do fechamento do
        #: dia — a única verificação que confronta o número do aplicativo com
        #: o número que o próprio Roblox calculou.
        self._database = database

    def run(self, progress: Callable[[str], None] | None = None) -> DiagnosticReport:
        """Roda todas as verificações e devolve o relatório."""
        from .scraper import SalesCollector

        avisar = progress or (lambda mensagem: _LOGGER.info(mensagem))
        relatorio = DiagnosticReport()
        collector = SalesCollector(self._settings)

        try:
            contas = self._settings.enabled_accounts
            if not contas:
                relatorio.checks.append(
                    CheckResult(
                        nome="Configuração",
                        endpoint="—",
                        ok=False,
                        detalhe=(
                            "Nenhuma conta ativa. Cadastre uma conta com cookie e "
                            "ao menos um grupo antes de diagnosticar."
                        ),
                    )
                )
                relatorio.resumo = "Não foi possível diagnosticar: sem conta ativa."
                return relatorio

            # Resolvido uma vez só: `resolve_targets` autentica cada conta
            # para descobrir o ID do usuário, e chamá-lo dentro do laço
            # repetiria essa ida à rede uma vez por conta cadastrada.
            try:
                alvos = collector.resolve_targets()
            except RobuxMonitorError as exc:
                alvos = []
                relatorio.checks.append(
                    CheckResult(
                        nome="Alvos monitorados",
                        endpoint="—",
                        ok=False,
                        detalhe=exc.user_message,
                    )
                )

            for conta in contas:
                avisar(f"Verificando a conta '{conta.label}'…")
                self._checar_conta(collector, conta, alvos, relatorio, avisar)

            relatorio.resumo = self._resumir(relatorio)
        finally:
            collector.close()

        return relatorio

    @staticmethod
    def _resumir(relatorio: DiagnosticReport) -> str:
        """Uma frase que diz o que fazer, não só quantas falhas houve.

        A causa muda a conduta: campo sumido significa que a API mudou e o
        código precisa ser ajustado; divergência de total significa que o
        horário de reinício está errado; erro de rede costuma ser cookie
        vencido. Um texto genérico obrigaria a reler o relatório inteiro para
        descobrir qual dos três é.
        """
        total = len(relatorio.checks)
        falhas = relatorio.falhas
        if not falhas:
            return (
                f"Tudo certo: {total} verificações, nenhuma falha. A integração "
                "está de acordo com o que o aplicativo espera."
            )

        motivos: list[str] = []
        if any(check.faltando for check in falhas):
            campos = sorted(
                {campo for check in falhas for campo in check.faltando}
            )
            motivos.append(
                "campos que o app precisa e não vieram na resposta ("
                + ", ".join(campos)
                + ") — sinal de que a API do Roblox mudou"
            )
        if any("Fechamento" in check.nome for check in falhas):
            motivos.append(
                "o total do app não bate com o do Roblox — confira o horário de "
                "reinício diário"
            )
        if any(not check.faltando and "Fechamento" not in check.nome for check in falhas):
            motivos.append(
                "endpoints que responderam com erro — normalmente cookie vencido "
                "ou falta de permissão no grupo"
            )

        return (
            f"{len(falhas)} de {total} verificações falharam: " + "; ".join(motivos) + "."
        )

    # -- Verificações por conta -------------------------------------------

    def _checar_conta(
        self,
        collector: Any,
        conta: Any,
        alvos_conhecidos: Sequence[TransactionTarget],
        relatorio: DiagnosticReport,
        avisar: Callable[[str], None],
    ) -> None:
        rotulo = conta.label

        # 1. Autenticação -------------------------------------------------
        try:
            cliente = collector.client_for(conta)
            user_id, nome = collector.identity(conta)
            relatorio.checks.append(
                CheckResult(
                    nome=f"[{rotulo}] Cookie e autenticação",
                    endpoint="GET users.roblox.com/v1/users/authenticated",
                    ok=True,
                    detalhe=f"autenticado como {nome} (ID {user_id})",
                    recebidos=CAMPOS_ESPERADOS["autenticacao"],
                )
            )
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome=f"[{rotulo}] Cookie e autenticação",
                    endpoint="GET users.roblox.com/v1/users/authenticated",
                    ok=False,
                    detalhe=exc.user_message,
                )
            )
            return  # sem sessão, o resto não tem como ser verificado

        # 2. Listagem de grupos -------------------------------------------
        try:
            grupos = cliente.list_groups(user_id)
            relatorio.checks.append(
                CheckResult(
                    nome=f"[{rotulo}] Listagem de grupos",
                    endpoint=f"GET groups.roblox.com/v1/users/{user_id}/groups/roles",
                    ok=True,
                    detalhe=f"{len(grupos)} grupo(s) visível(is)",
                    amostra=", ".join(g.name for g in grupos[:3]) or "(nenhum)",
                )
            )
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome=f"[{rotulo}] Listagem de grupos",
                    endpoint="GET groups.roblox.com/v1/users/{id}/groups/roles",
                    ok=False,
                    detalhe=exc.user_message,
                )
            )

        # 3. Alvos configurados -------------------------------------------
        alvos = [
            alvo for alvo in alvos_conhecidos if alvo.account_id == conta.account_id
        ][:_MAX_ALVOS]

        if not alvos:
            relatorio.checks.append(
                CheckResult(
                    nome=f"[{rotulo}] Alvos monitorados",
                    endpoint="—",
                    ok=False,
                    detalhe=(
                        "Nenhum grupo marcado nesta conta — não há de onde ler "
                        "vendas. Marque ao menos um em Configurações."
                    ),
                )
            )
            return

        for alvo in alvos:
            avisar(f"Verificando {alvo.name or alvo.target_id}…")
            self._checar_transacoes(cliente, alvo, relatorio)
            self._checar_saldo(cliente, alvo, relatorio)
            self._checar_pendentes(cliente, alvo, relatorio)

    # -- Endpoints ---------------------------------------------------------

    def _checar_transacoes(
        self, cliente: Any, alvo: TransactionTarget, relatorio: DiagnosticReport
    ) -> None:
        """A verificação mais importante: é daqui que vêm todas as vendas."""
        endpoint = f"GET economy.roblox.com/v2/{alvo.api_path}/transactions"
        try:
            resposta = cliente._session.economy_get(  # noqa: SLF001 - diagnóstico
                f"v2/{alvo.api_path}/transactions",
                {"transactionType": "Sale", "limit": 10, "sortOrder": "Desc"},
            )
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome=f"Transações — {alvo.name or alvo.target_id}",
                    endpoint=endpoint,
                    ok=False,
                    detalhe=exc.user_message,
                )
            )
            return

        chaves = tuple(resposta.keys())
        faltando = tuple(c for c in CAMPOS_ESPERADOS["transacoes"] if c not in resposta)
        itens = resposta.get("data") or []

        detalhe = f"{len(itens)} transação(ões) na primeira página"
        amostra = ""
        faltando_item: tuple[str, ...] = ()

        if itens:
            primeiro = itens[0]
            faltando_item = tuple(
                c for c in CAMPOS_ESPERADOS["transacao_item"] if c not in primeiro
            )
            # Prova real: o parser consegue transformar isto numa venda?
            try:
                venda = Sale.from_api(primeiro, alvo)
                amostra = (
                    f"{venda.item_name} · {venda.item_type} · "
                    f"{format_robux(venda.robux)} Robux · "
                    f"{venda.created_utc.isoformat()}"
                )
            except Exception as exc:  # noqa: BLE001
                faltando_item += ("<parser falhou>",)
                amostra = f"o parser não conseguiu ler: {exc}"
        elif not faltando:
            detalhe += " (sem vendas recentes — não dá para validar o formato do item)"

        relatorio.checks.append(
            CheckResult(
                nome=f"Transações — {alvo.name or alvo.target_id}",
                endpoint=endpoint,
                ok=not faltando and not faltando_item,
                detalhe=detalhe,
                recebidos=chaves + (tuple(itens[0].keys()) if itens else ()),
                faltando=faltando + faltando_item,
                amostra=amostra,
            )
        )

        # Enriquecimento de tipo, quando houver um item de catálogo na amostra.
        for item in itens:
            detalhes = item.get("details") or {}
            if str(detalhes.get("type", "")).lower() == "asset" and detalhes.get("id"):
                self._checar_asset(cliente, int(detalhes["id"]), relatorio)
                break

    def _checar_saldo(
        self, cliente: Any, alvo: TransactionTarget, relatorio: DiagnosticReport
    ) -> None:
        endpoint = f"GET economy.roblox.com/{alvo.balance_path}"
        try:
            resposta = cliente._session.economy_get(alvo.balance_path)  # noqa: SLF001
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome=f"Saldo — {alvo.name or alvo.target_id}",
                    endpoint=endpoint,
                    ok=False,
                    detalhe=exc.user_message,
                )
            )
            return

        faltando = tuple(c for c in CAMPOS_ESPERADOS["saldo"] if c not in resposta)
        relatorio.checks.append(
            CheckResult(
                nome=f"Saldo — {alvo.name or alvo.target_id}",
                endpoint=endpoint,
                ok=not faltando,
                detalhe=(
                    f"{format_robux(resposta.get('robux', 0))} Robux disponíveis"
                    if not faltando
                    else ""
                ),
                recebidos=tuple(resposta.keys()),
                faltando=faltando,
            )
        )

    def _checar_pendentes(
        self, cliente: Any, alvo: TransactionTarget, relatorio: DiagnosticReport
    ) -> None:
        caminho = (
            f"v1/groups/{alvo.target_id}/revenue/summary/Day"
            if alvo.kind == "Group"
            else f"v2/users/{alvo.target_id}/transaction-totals"
        )
        parametros = (
            None
            if alvo.kind == "Group"
            else {"timeFrame": "Day", "transactionType": "summary"}
        )
        try:
            resposta = cliente._session.economy_get(caminho, parametros)  # noqa: SLF001
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome=f"Pendentes — {alvo.name or alvo.target_id}",
                    endpoint=f"GET economy.roblox.com/{caminho}",
                    ok=False,
                    detalhe=exc.user_message,
                )
            )
            return

        esperado = "pendingRobux" if alvo.kind == "Group" else "pendingRobuxTotal"
        faltando = () if esperado in resposta else (esperado,)
        relatorio.checks.append(
            CheckResult(
                nome=f"Pendentes — {alvo.name or alvo.target_id}",
                endpoint=f"GET economy.roblox.com/{caminho}",
                ok=not faltando,
                detalhe=(
                    f"{format_robux(resposta.get(esperado, 0))} Robux pendentes"
                    if not faltando
                    else ""
                ),
                recebidos=tuple(resposta.keys()),
                faltando=faltando,
            )
        )

        # A mesma resposta já traz a receita do dia calculada pelo Roblox.
        self._checar_fechamento(alvo, resposta, relatorio)

    def _checar_fechamento(
        self,
        alvo: TransactionTarget,
        resumo: Mapping[str, Any],
        relatorio: DiagnosticReport,
    ) -> None:
        """Confere o total do app contra o total do próprio Roblox.

        Esta é a verificação que valida o horário de reinício. O resumo de
        receita do Roblox usa a virada do dia **em UTC**; o aplicativo zera às
        21:00 de Brasília justamente para cair no mesmo instante. Se as duas
        contas baterem, o limite está certo. Se divergirem por muito, o
        horário configurado está fora de sincronia — e nenhum outro teste
        conseguiria perceber isso, porque ambos os lados parecem plausíveis
        isoladamente.
        """
        if self._database is None or alvo.kind != "Group":
            return

        campo = "itemSaleRobux"
        if campo not in resumo:
            return  # nada a comparar; o próprio Roblox mudou o resumo

        inicio, fim = self._settings.current_window()
        nosso, vendas = self._database.period_total(
            inicio,
            fim,
            include_pending=self._settings.include_pending,
        )
        deles = int(resumo.get(campo) or 0)

        # Uma diferença pequena é esperada: o resumo do Roblox é atualizado em
        # lote e pode estar alguns minutos atrasado em relação às transações.
        margem = max(50, int(deles * 0.05))
        bate = abs(nosso - deles) <= margem
        horario = self._settings.daily_reset_time

        relatorio.checks.append(
            CheckResult(
                nome=f"Fechamento do dia — {alvo.name or alvo.target_id}",
                endpoint=f"GET economy.roblox.com/v1/groups/{alvo.target_id}"
                "/revenue/summary/Day",
                ok=bate,
                detalhe=(
                    f"app: {format_robux(nosso)} Robux em {vendas} "
                    f"venda{'s' if vendas != 1 else ''} desde "
                    f"{horario} · Roblox ({campo}): {format_robux(deles)}"
                    + (
                        ""
                        if bate
                        else f" · diferença de {format_robux(abs(nosso - deles))}. "
                        f"Se for grande e constante, o horário de reinício "
                        f"({horario}) não corresponde à virada do dia do Roblox."
                    )
                ),
            )
        )

    def _checar_asset(
        self, cliente: Any, asset_id: int, relatorio: DiagnosticReport
    ) -> None:
        """Sem isto, todo item de catálogo apareceria como "Item do Catálogo"."""
        endpoint = f"GET economy.roblox.com/v2/assets/{asset_id}/details"
        try:
            resposta = cliente._session.economy_get(  # noqa: SLF001
                f"v2/assets/{asset_id}/details", allow_403=True
            )
        except RobuxMonitorError as exc:
            relatorio.checks.append(
                CheckResult(
                    nome="Tipo do item (enriquecimento)",
                    endpoint=endpoint,
                    ok=False,
                    detalhe=exc.user_message,
                )
            )
            return

        faltando = tuple(c for c in CAMPOS_ESPERADOS["asset"] if c not in resposta)
        relatorio.checks.append(
            CheckResult(
                nome="Tipo do item (enriquecimento)",
                endpoint=endpoint,
                ok=not faltando,
                detalhe=(
                    f"AssetTypeId = {resposta.get('AssetTypeId')}"
                    if not faltando
                    else "sem o campo AssetTypeId: os itens ficariam sem tipo"
                ),
                recebidos=tuple(resposta.keys()),
                faltando=faltando,
            )
        )
