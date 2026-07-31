"""Proteção dos cookies em disco usando a DPAPI do Windows.

Por que DPAPI
-------------
O ``config.json`` guarda um cookie ``.ROBLOSECURITY`` por conta, e cada um dá
acesso total à conta correspondente. A permissão ``600`` do arquivo já impede
outros usuários do sistema de ler, mas não protege contra o arquivo ser copiado
(backup na nuvem, pendrive, malware de infostealer — que é justamente o tipo de
programa que caça esse cookie).

A DPAPI (*Data Protection API*) do Windows resolve isso sem senha nenhuma: o
sistema cifra os dados com uma chave derivada da conta de usuário logada. O
texto cifrado **só volta a ser legível pelo mesmo usuário, na mesma máquina**.
Copiar o arquivo para outro computador não adianta.

Implementação
-------------
Usa ``ctypes`` para chamar ``CryptProtectData``/``CryptUnprotectData`` do
``crypt32.dll`` — **sem nenhuma dependência externa**. Fora do Windows a
proteção não existe: as funções passam o valor adiante intactos e a aplicação
registra um aviso, em vez de fingir uma segurança que não está lá.

Formato em disco
----------------
Valor protegido vira ``dpapi:<base64>``. O prefixo permite:

* reconhecer o que já está protegido e o que ainda é texto puro;
* migrar automaticamente na primeira gravação, sem o usuário fazer nada;
* voltar atrás (basta desligar a opção e salvar de novo).
"""

from __future__ import annotations

import base64
import ctypes
import logging
import sys
from typing import Final

__all__ = [
    "PREFIX",
    "is_available",
    "is_protected",
    "protect",
    "unprotect",
    "describe",
]

_LOGGER = logging.getLogger(__name__)

#: Marca que identifica um valor já cifrado.
PREFIX: Final[str] = "dpapi:"

#: Descrição gravada junto do blob (aparece em ferramentas de auditoria).
_DESCRIPTION: Final[str] = "RobuxMonitor cookie"

_IS_WINDOWS: Final[bool] = sys.platform == "win32"


if _IS_WINDOWS:  # pragma: no cover - só existe no Windows
    # `ctypes.wintypes` só pode ser importado no Windows: em Linux/macOS o
    # próprio import levanta ValueError, por isso ele mora aqui dentro.
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        """``DATA_BLOB`` da API do Windows: par (tamanho, ponteiro)."""

        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        def as_bytes(self) -> bytes:
            return ctypes.string_at(self.pbData, self.cbData)

    def _blob(data: bytes) -> _DataBlob:
        buffer = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    _crypt32 = ctypes.WinDLL("crypt32.dll")
    _kernel32 = ctypes.WinDLL("kernel32.dll")

    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL


def is_available() -> bool:
    """``True`` se a proteção por DPAPI pode ser usada nesta máquina."""
    return _IS_WINDOWS


def is_protected(value: str) -> bool:
    """``True`` se *value* já está no formato cifrado."""
    return bool(value) and value.startswith(PREFIX)


def protect(value: str) -> str:
    """Cifra *value* com a conta do usuário atual.

    Devolve ``dpapi:<base64>``. Se o valor já estiver protegido, é devolvido
    como está (a função é idempotente). Fora do Windows — ou se a API falhar —
    devolve o texto original e registra um aviso: é melhor gravar em texto puro
    do que perder o cookie do usuário.
    """
    if not value or is_protected(value):
        return value
    if not _IS_WINDOWS:
        _LOGGER.debug("DPAPI indisponível (%s); cookie gravado em texto puro.", sys.platform)
        return value

    try:  # pragma: no cover - caminho exclusivo do Windows
        entrada = _blob(value.encode("utf-8"))
        saida = _DataBlob()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(entrada),
            _DESCRIPTION,
            None,  # sem entropia extra
            None,  # reservado
            None,  # sem prompt para o usuário
            0,
            ctypes.byref(saida),
        )
        if not ok:
            raise OSError(ctypes.get_last_error())
        try:
            return PREFIX + base64.b64encode(saida.as_bytes()).decode("ascii")
        finally:
            _kernel32.LocalFree(saida.pbData)
    except Exception as exc:  # noqa: BLE001 - nunca vale perder o cookie
        _LOGGER.error("Falha ao proteger o cookie com a DPAPI: %s", exc)
        return value


def unprotect(value: str) -> str:
    """Decifra um valor gravado por :func:`protect`.

    Valores em texto puro passam intactos, então funciona igual em
    configurações antigas e novas.

    Se o blob não puder ser aberto — arquivo copiado de outra máquina, ou de
    outro usuário do Windows — devolve string vazia e registra o motivo. A
    aplicação trata isso como "conta sem cookie" e pede para colar de novo, que
    é exatamente o comportamento correto nesse cenário.
    """
    if not value:
        return ""
    if not is_protected(value):
        return value
    if not _IS_WINDOWS:
        _LOGGER.error(
            "Este cookie foi protegido pela DPAPI do Windows e não pode ser lido "
            "em %s. Recadastre-o nesta máquina.",
            sys.platform,
        )
        return ""

    try:  # pragma: no cover - caminho exclusivo do Windows
        bruto = base64.b64decode(value[len(PREFIX) :].encode("ascii"))
        entrada = _blob(bruto)
        saida = _DataBlob()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(entrada), None, None, None, None, 0, ctypes.byref(saida)
        )
        if not ok:
            raise OSError(ctypes.get_last_error())
        try:
            return saida.as_bytes().decode("utf-8")
        finally:
            _kernel32.LocalFree(saida.pbData)
    except Exception as exc:  # noqa: BLE001
        _LOGGER.error(
            "Não foi possível decifrar o cookie (%s). Isso acontece quando o "
            "config.json veio de outro computador ou de outro usuário do Windows.",
            exc,
        )
        return ""


def describe() -> str:
    """Frase curta sobre o estado da proteção, para exibir nas configurações."""
    if _IS_WINDOWS:
        return (
            "Protegido pela DPAPI do Windows: só a sua conta de usuário, nesta "
            "máquina, consegue ler os cookies."
        )
    return (
        f"A DPAPI só existe no Windows (aqui é {sys.platform}); os cookies ficam "
        "em texto puro, protegidos apenas pela permissão do arquivo."
    )
