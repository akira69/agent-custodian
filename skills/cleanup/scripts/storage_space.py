"""Private allocation estimates. Snapshots can still retain released blocks."""
import ctypes
import os
import stat
import struct
import sys
from functools import lru_cache


@lru_cache(maxsize=1)
def _darwin_query():
    # sys/attr.h: attrlist with ATTR_CMN_RETURNED_ATTRS, FILEID, CMNEXT_PRIVATESIZE.
    attrs = struct.pack("=HH5I", 5, 0, 0x82000000, 0, 0, 0, 8)
    return ctypes.CDLL(None).getattrlist, attrs


def _private(path, info):
    # Descriptor-only scans have allocation data but no path for getattrlist.
    if path is None or sys.platform != "darwin":
        return None
    try:
        query, attrs = _darwin_query()
        # length, returned attribute mask, file id, private bytes, packed on 4-byte boundaries
        result = ctypes.create_string_buffer(40)
        # FSOPT_NOFOLLOW_ANY | FSOPT_ATTR_CMN_EXTENDED, metadata only.
        if query(os.fsencode(path), attrs, result, len(result), 0x820):
            return None
        length, common, _, _, _, extended, inode, size = struct.unpack("=6I2Q", result.raw)
        if length == 40 and common & 0x02000000 and extended & 8 and inode == info.st_ino:
            return size
    except (AttributeError, OSError):
        pass
    return None


def measure(path, info=None):
    info = info or path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Expected a regular file")
    allocated = getattr(info, "st_blocks", 0) * 512
    private = 0 if info.st_nlink > 1 else _private(path, info)
    if private is not None and not 0 <= private <= allocated:
        private = None
    return {"logical_bytes": info.st_size, "allocated_bytes": allocated, "private_bytes": private}
