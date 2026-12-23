"""Armazenamento local de credenciais de provedor (BYOK) protegido pelo SO.

Cada credencial é um arquivo `<diretório>/<provedor>.dpapi`, cifrado com a
DPAPI do Windows (`CryptProtectData`, escopo do usuário atual, sem interface)
e uma entropia adicional por provedor. Só a biblioteca padrão é usada (ctypes).

Ameaça coberta
--------------
- Outro usuário da mesma máquina lendo o arquivo: a DPAPI deriva a chave do
  segredo de logon do usuário atual; outra conta não consegue decifrar.
- Cópia do arquivo para outra máquina ou outro perfil (backup, sincronização,
  pendrive, anexo): o blob não decifra fora do perfil que o criou.
- Troca silenciosa de arquivos entre provedores: a entropia inclui o nome do
  provedor, então `openai.dpapi` renomeado para `anthropic.dpapi` falha.
- Vazamento acidental: o valor nunca entra em log, evento, banco, `repr`,
  `str` ou mensagem de erro produzidos por este módulo.

Ameaça NÃO coberta
------------------
- Qualquer processo rodando como o MESMO usuário (malware, extensão, script)
  pode chamar `CryptUnprotectData` e obter o valor. DPAPI não é sandbox.
- Administrador local / SYSTEM, dump de memória do processo, keylogger, e
  quem souber a senha de logon do usuário (ou tiver o backup da chave mestra).
- Strings do Python são imutáveis: o valor decifrado fica na memória do
  processo até o coletor liberar; não há como zerá-lo com garantia.
- Apagar o arquivo não sobrescreve os setores físicos (SSD/cópias de sombra);
  como o conteúdo é cifrado, o resíduo só serve ao mesmo usuário.

Em sistemas que não sejam Windows o armazenamento recusa gravar e ler
(`UnsupportedPlatform`): nunca há fallback para texto puro.

Nada aqui define provedor, modelo ou preferência em nome do usuário; o
armazenamento só guarda o que for gravado explicitamente com `set()`.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

#: Lista fechada. Ampliar exige mudança de código e de teste, de propósito.
PROVIDERS: tuple[str, ...] = ("anthropic", "openai", "gemini", "deepseek", "qwen", "grok", "openrouter")

_MAGIC = b"NXCRED1\n"
_ENTROPY_PREFIX = b"nexus-contextforge/credential/v1/"
_MAX_SECRET_CHARS = 8192
_SUFFIX = ".dpapi"


class CredentialError(Exception):
    """Falha de armazenamento. A mensagem nunca contém o valor da credencial."""


class UnknownProvider(CredentialError, ValueError):
    """Provedor fora da lista fechada. A mensagem não ecoa o nome recebido,
    porque um argumento trocado poderia ser a própria chave."""


class UnsupportedPlatform(CredentialError):
    """Não há proteção do SO disponível; o armazenamento recusa em vez de gravar em claro."""


def _check_provider(provider: object) -> str:
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise UnknownProvider("Provedor não aceito. Aceitos: " + ", ".join(PROVIDERS) + ".")
    return provider


def _check_secret(secret: object) -> str:
    if not isinstance(secret, str):
        raise TypeError("A credencial precisa ser texto (str).")
    value = secret.strip()
    if not value:
        raise CredentialError("Credencial vazia; nada foi gravado.")
    if len(value) > _MAX_SECRET_CHARS:
        raise CredentialError("Credencial longa demais; nada foi gravado.")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        # Também impede injeção de cabeçalho HTTP (\r\n) no Authorization.
        raise CredentialError("Credencial com espaço ou caractere de controle; nada foi gravado.")
    return value


# ------------------------------------------------------------------- DPAPI
class _DPAPI:
    """Wrapper mínimo de CryptProtectData/CryptUnprotectData (escopo do usuário)."""

    _CRYPTPROTECT_UI_FORBIDDEN = 0x1

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        class DataBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        self._ctypes = ctypes
        self._Blob = DataBlob
        # Instâncias próprias: não altera argtypes do `ctypes.windll` global.
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        signature = [ctypes.POINTER(DataBlob), wintypes.LPCWSTR, ctypes.POINTER(DataBlob),
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
        self._protect = crypt32.CryptProtectData
        self._protect.argtypes = signature
        self._protect.restype = wintypes.BOOL
        self._unprotect = crypt32.CryptUnprotectData
        self._unprotect.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.POINTER(DataBlob),
                                    ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DataBlob)]
        self._unprotect.restype = wintypes.BOOL
        self._local_free = kernel32.LocalFree
        self._local_free.argtypes = [ctypes.c_void_p]
        self._local_free.restype = ctypes.c_void_p

    def _blob(self, data: bytes):
        ctypes = self._ctypes
        buffer = ctypes.create_string_buffer(data, len(data))
        return buffer, self._Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))

    def _call(self, function, data: bytes, entropy: bytes, *, wipe_output: bool) -> bytes:
        ctypes = self._ctypes
        in_buffer, in_blob = self._blob(data)
        entropy_buffer, entropy_blob = self._blob(entropy)
        out_blob = self._Blob()
        try:
            ok = function(ctypes.byref(in_blob), None, ctypes.byref(entropy_blob), None, None,
                          self._CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
            if not ok:
                code = ctypes.get_last_error()
                raise CredentialError(f"A DPAPI recusou a operação (código {code}).")
            try:
                return ctypes.string_at(out_blob.pbData, out_blob.cbData)
            finally:
                if wipe_output:
                    ctypes.memset(out_blob.pbData, 0, out_blob.cbData)
                self._local_free(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        finally:
            ctypes.memset(in_buffer, 0, len(data))
            ctypes.memset(entropy_buffer, 0, len(entropy))

    def protect(self, plaintext: bytes, entropy: bytes) -> bytes:
        return self._call(self._protect, plaintext, entropy, wipe_output=False)

    def unprotect(self, ciphertext: bytes, entropy: bytes) -> bytes:
        return self._call(self._unprotect, ciphertext, entropy, wipe_output=True)


# ------------------------------------------------------------------- store
class CredentialStore:
    """Credenciais BYOK por provedor, cifradas com DPAPI num diretório informado.

    Uso esperado: `CredentialStore(<workspace>/.ai-agent/credentials)`.
    `get()` existe só para o adaptador montar o cabeçalho de autenticação;
    interface, CLI e status usam `has()`/`status()`, que nunca decifram.
    """

    def __init__(self, directory: str | os.PathLike[str]):
        self.directory = Path(directory)
        self._cipher: _DPAPI | None = None

    def __repr__(self) -> str:
        return f"CredentialStore(directory={str(self.directory)!r}, valores='***')"

    __str__ = __repr__

    # ------------------------------------------------------------ internos
    def _require_cipher(self) -> _DPAPI:
        if sys.platform != "win32":
            raise UnsupportedPlatform(
                "Armazenamento protegido indisponível neste sistema: só há suporte à DPAPI do Windows. "
                "Nada foi gravado em texto puro; use a variável de ambiente do provedor.")
        if self._cipher is None:
            try:
                self._cipher = _DPAPI()
            except (OSError, AttributeError) as error:
                raise UnsupportedPlatform("Não foi possível carregar a DPAPI do Windows.") from error
        return self._cipher

    def _path(self, provider: str) -> Path:
        return self.directory / f"{provider}{_SUFFIX}"

    @staticmethod
    def _entropy(provider: str) -> bytes:
        return _ENTROPY_PREFIX + provider.encode("ascii")

    # ------------------------------------------------------------- público
    def set(self, provider: str, secret: str) -> None:
        """Cifra e grava. Sobrescreve a credencial anterior do mesmo provedor."""
        provider = _check_provider(provider)
        value = _check_secret(secret)
        cipher = self._require_cipher()
        blob = _MAGIC + cipher.protect(value.encode("utf-8"), self._entropy(provider))
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        temporary = self.directory / f".{provider}.{uuid.uuid4().hex}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        try:
            descriptor = os.open(temporary, flags, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self._path(provider))
        except OSError as error:
            raise CredentialError(f"Não foi possível gravar a credencial de {provider} "
                                  f"({type(error).__name__}).") from None
        finally:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass
        try:
            os.chmod(self._path(provider), 0o600)
        except OSError:
            pass

    def get(self, provider: str) -> str | None:
        """Decifra. Uso interno do adaptador; `None` se não houver credencial."""
        provider = _check_provider(provider)
        cipher = self._require_cipher()
        path = self._path(provider)
        if not path.is_file():
            return None
        try:
            data = path.read_bytes()
        except OSError:
            raise CredentialError(f"Não foi possível ler a credencial de {provider}.") from None
        if not data.startswith(_MAGIC):
            raise CredentialError(f"Arquivo de credencial de {provider} em formato desconhecido.")
        try:
            plaintext = cipher.unprotect(data[len(_MAGIC):], self._entropy(provider))
        except CredentialError:
            raise CredentialError(
                f"Não foi possível decifrar a credencial de {provider}: arquivo corrompido, "
                "de outro provedor, ou criado por outro usuário/máquina. Grave-a de novo.") from None
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError:
            raise CredentialError(f"Credencial de {provider} ilegível; grave-a de novo.") from None

    def has(self, provider: str) -> bool:
        """Há credencial gravada? Não decifra e não devolve valor."""
        return self._path(_check_provider(provider)).is_file()

    def delete(self, provider: str) -> bool:
        """Remove o arquivo do provedor. Devolve se havia algo para remover."""
        path = self._path(_check_provider(provider))
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        except OSError:
            raise CredentialError(f"Não foi possível remover a credencial de {provider}.") from None
        return True

    def status(self) -> dict[str, bool]:
        """`{provedor: tem_credencial}` para todos os provedores aceitos. Sem valores."""
        return {provider: self.has(provider) for provider in PROVIDERS}


__all__ = ["CredentialStore", "CredentialError", "UnknownProvider", "UnsupportedPlatform", "PROVIDERS"]
