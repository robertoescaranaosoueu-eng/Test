"""Coleta na nuvem: o painel continua vivo com o computador desligado.

O que muda em relação ao modo normal
------------------------------------
No modo normal quem coleta é a sua máquina, e o site só responde enquanto ela
estiver ligada. Aqui a coleta roda num agendador na nuvem (o GitHub Actions,
por padrão) e o resultado é publicado como um arquivo estático. O painel passa
a ficar no ar 24 horas, com número novo mesmo com o PC desligado por dias.

Por que tudo sai cifrado
------------------------
Hospedagem estática gratuita significa repositório **público**: qualquer pessoa
consegue baixar os arquivos. Publicar o faturamento em texto puro seria expor a
sua receita para a internet inteira.

Então nada sai legível daqui. O painel e o banco de dados são cifrados com
**AES-256-GCM**, com a chave derivada da sua senha por PBKDF2-SHA256. O que
fica hospedado é um bloco de bytes sem sentido; quem decifra é o **seu
navegador**, na hora em que você digita a senha. A senha em si nunca é enviada
para lugar nenhum — nem para o GitHub, nem para mim.

O AES-GCM é autenticado: se alguém alterar um byte do arquivo, a decifragem
falha em vez de devolver dado adulterado.

Sobre o cookie
--------------
Para coletar na nuvem, o ``.ROBLOSECURITY`` precisa estar acessível ao
agendador. Ele é lido **só** da variável de ambiente ``ROBLOSECURITY`` — nunca
de arquivo commitado, nunca gravado em disco por este módulo, e nunca incluído
em nada que seja publicado. Nos segredos do GitHub ele fica cifrado em repouso
e só é exposto ao processo do próprio job.

Isso não elimina o risco, e o README diz isso com todas as letras: esse cookie
dá acesso total à conta, e passar a guardá-lo fora da sua máquina é uma troca
consciente.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from .exceptions import InvalidCookieError, RobuxMonitorError, SessionExpiredError
from .utils import format_robux, now_utc

if TYPE_CHECKING:  # pragma: no cover
    from .database import Database
    from .settings import AppSettings

__all__ = [
    "parece_problema_de_sessao",
    "encrypt_json",
    "decrypt_json",
    "encrypt_bytes",
    "decrypt_bytes",
    "CloudResult",
    "run_cloud_collection",
    "ENV_PASSWORD",
    "avaliar_senha",
    "TAMANHO_MINIMO_DA_SENHA",
]

_LOGGER = logging.getLogger(__name__)

#: Variável de ambiente com a senha do painel publicado.
ENV_PASSWORD: Final[str] = "ROBUX_SENHA"

#: Iterações do PBKDF2.
#:
#: Este número importa mais aqui do que na maioria dos lugares. O arquivo
#: cifrado fica num endereço **público** — qualquer um que o descubra pode
#: baixá-lo e tentar senhas à vontade, no computador dele, sem limite de
#: tentativas e sem ninguém para barrar. É o cenário mais favorável possível
#: para força bruta, e a única defesa é cada tentativa custar caro.
#:
#: 600.000 é a recomendação atual da OWASP para PBKDF2-HMAC-SHA256. A versão
#: anterior usava 250.000, que era o número de alguns anos atrás.
#:
#: O custo para você é uma vez por sessão, ao digitar a senha: cerca de meio
#: segundo num celular modesto. O custo para quem tenta adivinhar é o mesmo
#: meio segundo **por palpite**.
#:
#: Arquivos antigos continuam abrindo: cada envelope guarda o número com que
#: foi gravado, e a decifragem usa aquele valor.
_ITERACOES: Final[int] = 600_000

#: Versão do formato. Se o esquema mudar, a página sabe recusar em vez de
#: tentar decifrar com o algoritmo errado e mostrar lixo.
_VERSAO: Final[int] = 1

_TAMANHO_SAL: Final[int] = 16
_TAMANHO_IV: Final[int] = 12  # 96 bits, o recomendado para GCM


#: Marcas de que o problema foi de autenticação, e não de rede ou permissão.
#: A coleta não levanta exceção quando **uma** conta falha — ela registra um
#: aviso e segue com as outras. Na nuvem só existe uma conta, então esse aviso
#: é a única pista de que o cookie morreu, e ignorá-lo faria o painel congelar
#: em silêncio.
_MARCAS_DE_SESSAO: Final[tuple[str, ...]] = (
    "sessão expirada",
    "sessao expirada",
    "cookie",
    "não autenticad",
    "nao autenticad",
    "401",
)


def parece_problema_de_sessao(avisos: "Any") -> bool:
    """``True`` se algum aviso da coleta indica cookie vencido ou inválido."""
    texto = " ".join(str(aviso) for aviso in (avisos or [])).lower()
    return any(marca in texto for marca in _MARCAS_DE_SESSAO)


#: Tamanho mínimo da senha do painel publicado.
#:
#: Não é frescura de política de senha. Num site normal, senha fraca é contida
#: pelo servidor: ele limita tentativas, bloqueia, avisa. Aqui não existe
#: servidor — o arquivo cifrado está num endereço público e quem o baixar testa
#: senhas offline, no ritmo que a máquina dele aguentar. Uma senha de 6
#: caracteres cai em minutos mesmo com 600 mil iterações; uma frase de 16 não
#: cai nunca.
TAMANHO_MINIMO_DA_SENHA: Final[int] = 12


def avaliar_senha(senha: str) -> str:
    """Devolve o problema da senha, ou ``""`` se ela serve.

    A verificação é deliberadamente simples — tamanho e variedade — porque o que
    ela precisa pegar são as senhas obviamente fracas, não medir entropia com
    precisão. "robux123" tem de ser recusada; "meu grupo vende bastante" tem de
    passar, mesmo sem símbolo nenhum, porque comprimento vale mais que
    pontuação contra força bruta.
    """
    senha = senha or ""
    if len(senha) < TAMANHO_MINIMO_DA_SENHA:
        return (
            f"a senha do painel tem {len(senha)} caractere(s); use pelo menos "
            f"{TAMANHO_MINIMO_DA_SENHA}. O arquivo publicado é público, e quem o "
            "baixar pode testar senhas sem limite no computador dele — "
            "comprimento é o que torna isso inviável. Uma frase que você lembre "
            "('minha loja vende chapeu') já resolve."
        )

    comuns = {
        "senha", "password", "123456", "roblox", "robux", "qwerty", "admin",
        "12345678", "123456789", "1234567890", "abcdefgh",
    }
    simples = senha.lower().replace(" ", "")
    if simples in comuns or any(simples == c * (len(simples) // max(1, len(c))) for c in comuns):
        return "essa senha está em qualquer lista de tentativas; escolha outra."

    if len(set(senha)) <= 3:
        return "a senha repete poucos caracteres diferentes; escolha outra."

    return ""


def _derivar(senha: str, sal: bytes, iteracoes: int = _ITERACOES) -> bytes:
    """Chave de 256 bits a partir da senha, com PBKDF2-SHA256.

    O número de iterações é **parâmetro**, e não a constante do módulo, porque
    ele está gravado dentro de cada envelope. Se a decifragem usasse sempre o
    valor atual, aumentar a segurança das gravações novas quebraria a leitura
    de tudo o que já existe — e na nuvem isso significaria o banco de histórico
    virar ilegível, ser descartado como "corrompido" e o painel recomeçar do
    zero, sem ninguém entender por quê.
    """
    import hashlib

    return hashlib.pbkdf2_hmac("sha256", senha.encode("utf-8"), sal, iteracoes, 32)


def encrypt_bytes(dados: bytes, senha: str) -> dict[str, Any]:
    """Cifra bytes com AES-256-GCM. Devolve um envelope pronto para virar JSON.

    Cada chamada sorteia um sal e um IV novos. Reaproveitar o IV com a mesma
    chave é a falha clássica do GCM — e aqui o mesmo arquivo é recifrado a cada
    coleta, o que tornaria essa falha frequente em vez de rara.
    """
    if not senha:
        raise ValueError("a senha do painel publicado não pode ser vazia")

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    sal = os.urandom(_TAMANHO_SAL)
    iv = os.urandom(_TAMANHO_IV)
    cifra = AESGCM(_derivar(senha, sal)).encrypt(iv, dados, None)
    return {
        "v": _VERSAO,
        "kdf": "pbkdf2-sha256",
        "iter": _ITERACOES,
        "alg": "aes-256-gcm",
        "sal": base64.b64encode(sal).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "dados": base64.b64encode(cifra).decode("ascii"),
    }


def decrypt_bytes(envelope: dict[str, Any], senha: str) -> bytes:
    """Inverso de :func:`encrypt_bytes`. Levanta se a senha estiver errada."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if int(envelope.get("v", 0)) != _VERSAO:
        raise ValueError(f"formato de arquivo desconhecido (v={envelope.get('v')})")

    sal = base64.b64decode(envelope["sal"])
    iv = base64.b64decode(envelope["iv"])
    cifra = base64.b64decode(envelope["dados"])
    # Lê o `iter` **do envelope**: é ele que diz com quantas iterações aquele
    # arquivo foi gravado. Arquivos antigos continuam abrindo depois de o
    # padrão subir.
    chave = _derivar(senha, sal, int(envelope.get("iter", _ITERACOES)))
    return AESGCM(chave).decrypt(iv, cifra, None)


def encrypt_json(dados: Any, senha: str, *, comprimir: bool = True) -> dict[str, Any]:
    """Cifra um objeto serializável, comprimindo antes.

    A ordem importa: **comprimir e depois cifrar**. O contrário não funciona —
    dados cifrados são estatisticamente indistinguíveis de ruído, e ruído não
    comprime. É por isso também que o gzip do servidor web não ajuda aqui: ele
    vê o arquivo já cifrado.

    O ganho é grande porque o pacote é repetitivo por natureza (listas de
    números, nomes de itens que se repetem): na prática ele cai para cerca de
    um quinto do tamanho. Num painel aberto pelo 4G, isso é a diferença entre
    abrir na hora e esperar.

    ``comprimir=False`` existe para o servidor local, onde o próprio HTTP já
    comprime o texto puro e uma segunda passada só gastaria CPU.
    """
    cru = json.dumps(dados, ensure_ascii=False, default=str).encode("utf-8")
    if not comprimir:
        return encrypt_bytes(cru, senha)

    import zlib

    envelope = encrypt_bytes(zlib.compress(cru, 9), senha)
    envelope["z"] = "deflate"
    envelope["bruto"] = len(cru)
    return envelope


def decrypt_json(envelope: dict[str, Any], senha: str) -> Any:
    dados = decrypt_bytes(envelope, senha)
    if envelope.get("z") == "deflate":
        import zlib

        dados = zlib.decompress(dados)
    return json.loads(dados.decode("utf-8"))


# ---------------------------------------------------------------------------
# Arquivos
# ---------------------------------------------------------------------------


def encrypt_file(origem: Path, destino: Path, senha: str) -> int:
    """Cifra um arquivo inteiro (usado no banco). Devolve o tamanho gravado."""
    envelope = encrypt_bytes(origem.read_bytes(), senha)
    texto = json.dumps(envelope, separators=(",", ":"))
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_text(texto, encoding="ascii")
    return len(texto)


def decrypt_file(origem: Path, destino: Path, senha: str) -> bool:
    """Restaura um arquivo cifrado. Devolve ``False`` se não havia o que ler.

    Uma falha aqui não é fatal: sem o banco anterior a coleta simplesmente
    recomeça o histórico, o que é melhor do que o agendador parar de rodar.
    """
    if not origem.exists() or origem.stat().st_size == 0:
        return False
    try:
        # `errors="replace"` para um arquivo corrompido falhar como JSON
        # inválido (que é o que ele é) em vez de estourar na decodificação.
        envelope = json.loads(origem.read_text(encoding="ascii", errors="replace"))
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(decrypt_bytes(envelope, senha))
        return True
    except Exception:  # noqa: BLE001
        _LOGGER.exception("Não consegui decifrar %s; começando um banco novo", origem)
        return False


# ---------------------------------------------------------------------------
# Coleta
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CloudResult:
    """O que aconteceu numa rodada na nuvem."""

    ok: bool
    robux: int = 0
    vendas: int = 0
    novas: int = 0
    sessao_expirada: bool = False
    mensagem: str = ""
    momento: datetime = None  # type: ignore[assignment]

    def resumo(self) -> str:
        if self.sessao_expirada:
            return "SESSÃO EXPIRADA — o cookie da nuvem precisa ser renovado"
        if not self.ok:
            return f"FALHA — {self.mensagem}"
        return (
            f"{format_robux(self.robux)} Robux · {self.vendas} vendas · "
            f"{self.novas} nova(s)"
        )


def run_cloud_collection(
    settings: "AppSettings",
    database: "Database",
    *,
    saida: Path,
    senha: str,
) -> CloudResult:
    """Coleta uma vez e grava o painel cifrado em *saida*.

    Pensada para rodar num agendador: não abre janela, não espera nada e sempre
    grava um arquivo — mesmo quando a coleta falha. Publicar um painel com
    "sessão expirada" é muito melhor que não publicar nada e deixar o celular
    mostrando o número de anteontem como se fosse de agora.
    """
    from .scraper import SalesCollector
    from .web import build_payload

    collector = SalesCollector(settings)
    inicio = now_utc()
    resultado = CloudResult(ok=False, momento=inicio)

    try:
        # Estado incremental, lido do banco que veio da execução anterior.
        #
        # Sem isto a nuvem repaginava o período inteiro a cada 5 minutos, e num
        # grupo que rende muito isso é a receita do rate limit: a coleta era
        # cortada no meio, sempre, e o painel publicava um total menor que o
        # real sem nunca alcançar. Os mesmos cursores que o aplicativo de mesa
        # usa resolvem aqui — o banco viaja cifrado entre as execuções, então
        # ele é o lugar natural para guardá-los.
        cursores = _ler_mapa(database, "cursors")
        atraso = _ler_mapa(database, "backlog")
        janela = settings.current_window()

        coleta = collector.collect(
            asset_type_seed=database.asset_type_cache(),
            cursors=cursores,
            backlog=atraso,
            known_sales=database.sales_between(*janela),
        )
        novas = database.upsert_sales(coleta.sales)
        if coleta.cursors:
            database.set_setting("cursors", json.dumps(dict(coleta.cursors)))
        # Gravado sempre, inclusive vazio: é assim que um atraso resolvido
        # deixa de existir.
        database.set_setting("backlog", json.dumps(dict(coleta.backlog)))
        database.record_collection(
            started=inicio,
            finished=now_utc(),
            window_start=coleta.window_start,
            window_end=coleta.window_end,
            sales_found=len(coleta.sales),
            new_sales=novas,
            total_robux=coleta.stats.total_robux,
            strategy=coleta.strategy,
            status="ok" if coleta.ok else "avisos",
            message=" | ".join(coleta.warnings),
            targets=coleta.targets,
        )
        if coleta.balances:
            database.record_balances(coleta.balances)

        # Uma conta com cookie morto vira **aviso**, não exceção — é o que
        # permite que as outras contas continuem sendo coletadas no modo
        # normal. Na nuvem só há uma conta, então esse aviso precisa ser
        # promovido a falha, senão o painel congela sem ninguém perceber.
        sessao_ruim = parece_problema_de_sessao(coleta.warnings)
        # `coleta.ok` é falso sempre que houve **algum** aviso, inclusive os
        # inofensivos (limite de páginas, saldo sem permissão). Aqui isso é o
        # que se quer: na nuvem ninguém está olhando o log, então qualquer
        # aviso precisa aparecer no painel. O texto do aviso vai junto para a
        # pessoa julgar se importa.
        resultado = CloudResult(
            ok=coleta.ok and not sessao_ruim,
            robux=coleta.stats.total_robux,
            vendas=coleta.stats.sale_count,
            novas=novas,
            sessao_expirada=sessao_ruim,
            mensagem=" | ".join(coleta.warnings),
            momento=now_utc(),
        )
    except (SessionExpiredError, InvalidCookieError) as exc:
        _LOGGER.error("Sessão da nuvem inválida: %s", exc)
        resultado = CloudResult(
            ok=False, sessao_expirada=True, mensagem=exc.user_message, momento=now_utc()
        )
    except RobuxMonitorError as exc:
        _LOGGER.error("Coleta na nuvem falhou: %s", exc)
        resultado = CloudResult(ok=False, mensagem=exc.user_message, momento=now_utc())
    except Exception as exc:  # noqa: BLE001
        _LOGGER.exception("Erro inesperado na coleta da nuvem")
        resultado = CloudResult(ok=False, mensagem=str(exc)[:200], momento=now_utc())
    finally:
        collector.close()

    # O painel é montado sempre, com o que houver no banco. Assim o celular
    # mostra o último estado conhecido e, junto, o aviso do que deu errado.
    painel = build_payload(settings, database)
    painel["nuvem"] = {
        "ok": resultado.ok,
        "sessao_expirada": resultado.sessao_expirada,
        "mensagem": resultado.mensagem,
        "coletado_em": resultado.momento.isoformat() if resultado.momento else None,
    }

    envelope = encrypt_json(painel, senha)
    saida.parent.mkdir(parents=True, exist_ok=True)
    saida.write_text(json.dumps(envelope, separators=(",", ":")), encoding="ascii")
    _LOGGER.info("Painel cifrado gravado em %s (%s bytes)", saida, saida.stat().st_size)
    return resultado


def _ler_mapa(database: "Database", chave: str) -> dict[str, str]:
    """Lê um mapa guardado em ``settings``, tolerando conteúdo estragado.

    Um JSON inválido aqui viraria uma exceção no meio da coleta agendada, sem
    ninguém para ver. Melhor recomeçar do zero — custa uma coleta cara, uma vez.
    """
    try:
        valor = json.loads(database.get_setting(chave, "{}"))
    except (json.JSONDecodeError, TypeError):
        _LOGGER.warning("Estado '%s' ilegível; recomeçando sem ele.", chave)
        return {}
    return valor if isinstance(valor, dict) else {}


def cookie_do_ambiente() -> str:
    """Cookie da variável de ambiente, sem nunca cair para arquivo.

    Na nuvem o cookie só pode vir do segredo do agendador. Aceitar um cookie
    vindo de arquivo aqui abriria a porta para ele ser commitado por engano.
    """
    return (os.environ.get("ROBLOSECURITY") or "").strip()
