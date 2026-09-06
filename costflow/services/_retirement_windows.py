"""Windows handle-bound deletion for the former private translation bundle."""

import ctypes
import hashlib
import os
from contextlib import ExitStack, contextmanager
from ctypes import wintypes


class _FileInfo(ctypes.Structure):
    _fields_ = [
        ("attributes", wintypes.DWORD), ("created", wintypes.FILETIME),
        ("accessed", wintypes.FILETIME), ("written", wintypes.FILETIME),
        ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
        ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
        ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD),
    ]


class _FileId(ctypes.Structure):
    _fields_ = [("volume", ctypes.c_ulonglong), ("identifier", ctypes.c_ubyte * 16)]


def _api():
    if os.name != "nt":
        raise OSError("Translation bundle retirement requires Windows")
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateFileW": ([wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE], wintypes.HANDLE),
        "CloseHandle": ([wintypes.HANDLE], wintypes.BOOL),
        "GetFileInformationByHandle": ([wintypes.HANDLE, ctypes.POINTER(_FileInfo)], wintypes.BOOL),
        "GetFileInformationByHandleEx": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD], wintypes.BOOL),
        "ReadFile": ([wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                      ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p], wintypes.BOOL),
        "SetFileInformationByHandle": ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                        wintypes.DWORD], wintypes.BOOL),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(api, name)
        function.argtypes, function.restype = arguments, result
    return api


def _info(api, handle):
    info = _FileInfo()
    if not api.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    return info


@contextmanager
def _protected_handle(path, *, directory=False):
    """Hold every ancestor against replacement and reject opened reparse objects."""
    api = _api()
    with ExitStack() as handles:
        for part in (*reversed(path.parents), path):
            target = part == path
            is_directory = not target or directory
            # READ_ATTRIBUTES for ancestors; READ + DELETE for a file target.
            access = (0x80 if is_directory else 0x80000000) | (0x10000 if target else 0)
            handle = api.CreateFileW(str(part), access, 1, None, 3, 0x02200000, None)
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            handles.callback(api.CloseHandle, handle)
            info = _info(api, handle)
            if info.attributes & 0x400 or bool(info.attributes & 0x10) != is_directory:
                raise ValueError("linked_or_changed_path")
        yield api, handle, info


def _dispose(api, handle):
    # FILE_DISPOSITION_INFO.DeleteFile is BOOLEAN, not the four-byte Win32 BOOL.
    delete = ctypes.c_ubyte(1)
    if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(delete), ctypes.sizeof(delete)):
        raise ctypes.WinError(ctypes.get_last_error())


def delete_verified_file(path, identity, expected, check_cancelled):
    """Rehash and delete the same object while writes and renames are denied."""
    with _protected_handle(path) as (api, handle, info):
        file_id = _FileId()
        if not api.GetFileInformationByHandleEx(handle, 18, ctypes.byref(file_id), ctypes.sizeof(file_id)):
            raise ctypes.WinError(ctypes.get_last_error())
        actual = (file_id.volume, int.from_bytes(bytes(file_id.identifier), "little"),
                  (info.size_high << 32) | info.size_low)
        if info.links != 1 or actual != identity[:3] or actual[2] != expected["size"]:
            raise ValueError("resource_changed")
        digest = hashlib.sha256()
        buffer, count = ctypes.create_string_buffer(1024 * 1024), wintypes.DWORD()
        while True:
            check_cancelled()
            if not api.ReadFile(handle, buffer, len(buffer), ctypes.byref(count), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if not count.value:
                break
            digest.update(buffer.raw[:count.value])
        if digest.hexdigest() != expected["sha256"]:
            raise ValueError("resource_changed")
        check_cancelled()
        _dispose(api, handle)


def remove_empty_directory(path):
    """The filesystem rejects disposition of a nonempty directory."""
    with _protected_handle(path, directory=True) as (api, handle, _):
        _dispose(api, handle)
