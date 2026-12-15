"""Current-user DPAPI and Windows Credential Manager, without pywin32."""
import ctypes
import hashlib
import json
import os
import uuid
from ctypes import wintypes


def require_windows():
    if os.name != 'nt':
        raise OSError('Публикация и защищённое хранилище доступны в Windows. Здесь доступны --dry-run и GUI --demo.')


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


class DPAPI:
    def __init__(self):
        require_windows()
        self.crypt = ctypes.WinDLL('crypt32', use_last_error=True)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        signature = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        for name in ('CryptProtectData', 'CryptUnprotectData'):
            fn = getattr(self.crypt, name)
            fn.argtypes, fn.restype = signature, wintypes.BOOL
        self.kernel.LocalFree.argtypes, self.kernel.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p

    def _convert(self, data, decrypt=False):
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        source, target = Blob(len(data), buffer), Blob()
        fn = self.crypt.CryptUnprotectData if decrypt else self.crypt.CryptProtectData
        if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
            raise OSError(f'DPAPI: ошибка {ctypes.get_last_error()}')
        try:
            return ctypes.string_at(target.data, target.size)
        finally:
            self.kernel.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))

    def protect(self, data):
        return self._convert(data)

    def unprotect(self, data):
        return self._convert(data, True)


class Credential(ctypes.Structure):
    _fields_ = [('Flags', wintypes.DWORD), ('Type', wintypes.DWORD), ('TargetName', wintypes.LPWSTR),
                ('Comment', wintypes.LPWSTR), ('LastWritten', wintypes.FILETIME), ('CredentialBlobSize', wintypes.DWORD),
                ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)), ('Persist', wintypes.DWORD),
                ('AttributeCount', wintypes.DWORD), ('Attributes', ctypes.c_void_p),
                ('TargetAlias', wintypes.LPWSTR), ('UserName', wintypes.LPWSTR)]


class WindowsVault:
    def __init__(self, client_id):
        require_windows()
        self.target = 'YouTubeCommentDesk/' + hashlib.sha256(client_id.encode()).hexdigest()[:32]
        self.dll = ctypes.WinDLL('advapi32', use_last_error=True)
        self.dll.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
        self.dll.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        self.dll.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self.dll.CredEnumerateW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(ctypes.POINTER(ctypes.POINTER(Credential)))]
        for name in ('CredReadW', 'CredWriteW', 'CredDeleteW', 'CredEnumerateW'):
            getattr(self.dll, name).restype = wintypes.BOOL
        self.dll.CredFree.argtypes, self.dll.CredFree.restype = [ctypes.c_void_p], None

    def _read(self, target):
        ptr = ctypes.POINTER(Credential)()
        if not self.dll.CredReadW(target, 1, 0, ctypes.byref(ptr)):
            if ctypes.get_last_error() == 1168:
                return None
            raise OSError('Credential Manager: ошибка чтения')
        try:
            return ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize)
        finally:
            self.dll.CredFree(ptr)

    def _write(self, target, data):
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        cred = Credential(Type=1, TargetName=target, CredentialBlobSize=len(data), CredentialBlob=buffer, Persist=2, UserName='OAuth 2.0')
        if not self.dll.CredWriteW(ctypes.byref(cred), 0):
            raise OSError('Credential Manager: ошибка записи')

    def _delete(self, target):
        if not self.dll.CredDeleteW(target, 1, 0) and ctypes.get_last_error() != 1168:
            raise OSError('Credential Manager: ошибка удаления')

    def _manifest(self):
        raw = self._read(self.target)
        if raw is None:
            return None
        data = json.loads(raw)
        if (not isinstance(data, dict) or type(data.get('count')) is not int or not 1 <= data['count'] <= 64
                or not isinstance(data.get('generation'), str) or len(data['generation']) != 32
                or any(c not in '0123456789abcdef' for c in data['generation'])):
            raise ValueError('Повреждён токен Credential Manager')
        return data

    def _chunk_name(self, manifest, index):
        return f"{self.target}/{manifest['generation']}/{index}"

    def load(self):
        manifest = self._manifest()
        if manifest is None:
            return None
        chunks = [self._read(self._chunk_name(manifest, i)) for i in range(manifest['count'])]
        if any(c is None for c in chunks):
            raise ValueError('Неполная запись OAuth-токена')
        return json.loads(b''.join(chunks))

    def save(self, text):
        data = text.encode('utf-8')
        chunks = [data[i:i + 2000] for i in range(0, len(data), 2000)]
        if not 1 <= len(chunks) <= 64:
            raise ValueError('Неожиданный размер OAuth-токена')
        old, new, written = self._manifest(), {'generation': uuid.uuid4().hex, 'count': len(chunks)}, []
        try:
            for i, chunk in enumerate(chunks):
                name = self._chunk_name(new, i)
                self._write(name, chunk)
                written.append(name)
            self._write(self.target, json.dumps(new).encode())
        except Exception:
            for name in written:
                try:
                    self._delete(name)
                except OSError:
                    pass
            raise
        if old:
            for i in range(old['count']):
                try:
                    self._delete(self._chunk_name(old, i))
                except OSError:
                    pass

    def delete(self):
        count = wintypes.DWORD()
        items = ctypes.POINTER(ctypes.POINTER(Credential))()
        if not self.dll.CredEnumerateW(self.target + '*', 0, ctypes.byref(count), ctypes.byref(items)):
            if ctypes.get_last_error() == 1168:
                return
            raise OSError('Credential Manager: ошибка перечисления записей')
        try:
            names = [items[i].contents.TargetName for i in range(count.value)]
        finally:
            self.dll.CredFree(items)
        for name in names:
            if name == self.target or name.startswith(self.target + '/'):
                self._delete(name)


class SystemVault:
    """Use only the system Keychain or Secret Service, never plaintext fallback."""
    def __init__(self, identifier):
        import sys
        self.service = "YouTubeCommentDesk"
        self.key = hashlib.sha256(identifier.encode()).hexdigest()
        try:
            if sys.platform == "darwin":
                from keyring.backends.macOS import Keyring
            else:
                from keyring.backends.SecretService import Keyring
            self.backend = Keyring()
        except Exception as exc:
            raise OSError("Требуется Keychain или Secret Service. Для просмотра доступен --demo.") from exc

    def call(self, operation, *args):
        try:
            return operation(self.service, self.key, *args)
        except Exception as exc:
            raise OSError("Разблокируйте Keychain или Secret Service и повторите вход.") from exc

    def load(self):
        raw = self.call(self.backend.get_password)
        return json.loads(raw) if raw else None

    def save(self, data):
        self.call(self.backend.set_password, data)

    def delete(self):
        if self.load() is not None:
            self.call(self.backend.delete_password)


Vault = WindowsVault if os.name == "nt" else SystemVault
