"""Read-only Windows x64 folder inventory via directory handles."""
import sys
from struct import Struct
import ctypes as c
import json
import os
import stat
from contextlib import ExitStack, contextmanager
from ctypes.wintypes import DWORD, HANDLE
from struct import unpack_from

kernel = c.WinDLL("kernel32", use_last_error=True)
create = kernel.CreateFileW
create.argtypes = [c.c_wchar_p, DWORD, DWORD, c.c_void_p, DWORD, DWORD, HANDLE]
create.restype = HANDLE
query = kernel.GetFileInformationByHandleEx
query.argtypes = [HANDLE, DWORD, c.c_void_p, DWORD]
close = kernel.CloseHandle
close.argtypes = [HANDLE]
REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
DIRECTORY = stat.FILE_ATTRIBUTE_DIRECTORY


def info(handle, kind, size):
    buf = c.create_string_buffer(size)
    if not query(handle, kind, buf, size):
        raise c.WinError(c.get_last_error())
    return buf.raw


def identity(handle):
    # FileIdInfo (volume + 128-bit ID), basic write/change times and flags.
    basic = info(handle, 0, 40)
    flags = unpack_from("<I", basic, 32)[0]
    if flags & REPARSE or not flags & DIRECTORY:
        raise ValueError("directory")
    return info(handle, 18, 24), basic[16:36]


class UnicodeString(c.Structure):
    _fields_ = [("length", c.c_ushort), ("capacity", c.c_ushort), ("text", c.c_wchar_p)]


class Attributes(c.Structure):
    _fields_ = [
        ("length", DWORD),
        ("root", HANDLE),
        ("name", c.POINTER(UnicodeString)),
        ("flags", DWORD),
        ("security", c.c_void_p),
        ("qos", c.c_void_p),
    ]


nt_open = c.WinDLL("ntdll").NtOpenFile
nt_open.argtypes = [
    c.POINTER(HANDLE),
    DWORD,
    c.POINTER(Attributes),
    c.c_void_p,
    DWORD,
    DWORD,
]
nt_open.restype = c.c_long
READ_ATTRIBUTES = 0x80
DONT_REPARSE = 0x1000
OPEN_REPARSE_POINT = 0x200000

HEADER = Struct("<I36xq8xII4xI16s")  # FILE_ID_EXTD_DIR_INFO


def entries(parent):
    # Keep size and ID from the same record as the name.
    while True:
        try:
            page = info(parent, 19, 65536)
        except OSError as error:
            if error.winerror != 18:
                raise
            return
        offset = 0
        while True:
            step, size, flags, length, tag, ident = HEADER.unpack_from(page, offset)
            span = step or len(page) - offset
            if (
                span > len(page) - offset
                or span < HEADER.size + length
                or not length
                or length % 2
                or step % 8
            ):
                raise ValueError("invalid directory record")
            start = offset + HEADER.size
            name = page[start : start + length].decode("utf-16-le")
            if name not in {".", ".."}:
                yield name, size, flags, tag, ident
            if step == 0:
                break
            offset += step



@contextmanager
def directory(parent, name):
    # Single components only. Keep each ancestor open without delete sharing.
    length = len(name.encode("utf-16-le"))
    if (not length or length > 510 or os.path.isreserved(name)
            or any(ch in name for ch in "/\\:\0") or name.endswith((" ", "."))):
        raise ValueError("invalid component")
    text = UnicodeString(length, length, name)
    attrs = Attributes(c.sizeof(Attributes), parent, c.pointer(text), DONT_REPARSE)
    child = HANDLE()
    iosb = (c.c_size_t * 2)()
    # FILE_LIST_DIRECTORY, FILE_DIRECTORY_FILE
    if nt_open(c.byref(child), READ_ATTRIBUTES | 1, c.byref(attrs), iosb,
               3, OPEN_REPARSE_POINT | 1) or not child.value:
        raise OSError("directory unavailable")
    try:
        yield child
    finally:
        if not close(child):
            raise c.WinError(c.get_last_error())


def selected(stack, path):
    drive, suffix = os.path.splitdrive(path)
    if (len(drive) != 2 or drive[1] != ":" or not drive[0].isascii()
            or not drive[0].isalpha() or not suffix.startswith("\\")):
        raise ValueError("local folder required")
    parts = suffix[1:].split("\\")
    if len(parts) > 100 or any(part.lower() == ".git" for part in parts):
        raise ValueError("excluded")
    root = drive + "\\"
    device = c.create_unicode_buffer(1024)
    if (kernel.GetDriveTypeW(root) != 3
            or not kernel.QueryDosDeviceW(drive, device, len(device))
            or not device.value.startswith("\\Device\\HarddiskVolume")
            or not device.value.removeprefix("\\Device\\HarddiskVolume").isdigit()):
        raise ValueError("local fixed drive required")
    handle = create(root, READ_ATTRIBUTES, 7, None, 3, 0x02200000, None)
    if handle == HANDLE(-1).value:
        raise c.WinError(c.get_last_error())
    stack.callback(close, handle)
    chain = [identity(handle)[0]]
    for part in parts:
        handle = stack.enter_context(directory(handle, part))
        chain.append(identity(handle)[0])
    return handle, chain


GROUPS = {
    "node_modules": 0, ".venv": 0, "venv": 0, "vendor": 0,
    "dist": 1, "build": 1, "target": 1, "out": 1, ".next": 1,
    ".cache": 2, "__pycache__": 2, ".pytest_cache": 2, ".turbo": 2,
}


def scan(root):
    totals = [0, 0, 0, 0]
    files = folders = skipped = count = 0

    def visit(parent, depth, group):
        nonlocal files, folders, skipped, count
        before = identity(parent)
        for name, size, flags, tag, ident in entries(parent):
            count += 1
            if count > 250000:
                raise ValueError("scan limit")
            key = name.lower()
            if key == ".git" or tag or flags & (REPARSE | stat.FILE_ATTRIBUTE_DEVICE | stat.FILE_ATTRIBUTE_OFFLINE):
                skipped += 1
            elif flags & DIRECTORY:
                if depth >= 64:
                    skipped += 1
                    continue
                with directory(parent, name) as child:
                    if identity(child)[0] != before[0][:8] + ident:
                        raise ValueError("changed folder")
                    folders += 1
                    visit(child, depth + 1, GROUPS.get(key, group) if group == 3 else group)
            elif 0 <= size <= 2**53 - 1 - sum(totals):
                totals[group] += size
                files += 1
            else:
                raise ValueError("unsupported size")
        if identity(parent) != before:
            raise ValueError("changed directory")

    visit(root, 0, 3)
    return [files, folders, skipped, *totals]


def main():
    with ExitStack() as stack:
        root, chain = selected(stack, sys.argv[1])
        print("ready", flush=True)
        if input() != "yes":
            return
        result = scan(root)
        if selected(stack, sys.argv[1])[1] != chain:
            raise ValueError("changed selection")
        print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
