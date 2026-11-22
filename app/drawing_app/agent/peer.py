"""The process at the other end of a bridge connection, and whether it still runs (Windows).

The Rhino plug-in connects to the bridge from inside Rhino, so the process that owns its connection is
the Rhino whose document is synced. With several Rhinos open, that tells an agent which one to work in.
On other systems the process is reported as unknown.
"""

from __future__ import annotations

import ctypes
import socket
import struct
import sys
from typing import Any

# GetExtendedTcpTable: IPv4 connections with the process that owns each.
_AF_INET: int = 2
_TCP_TABLE_OWNER_PID_CONNECTIONS: int = 4
_ERROR_INSUFFICIENT_BUFFER: int = 122
# MIB_TCPROW_OWNER_PID: state, local address, local port, remote address, remote port, process id.
_ROW: struct.Struct = struct.Struct("<6I")
_PROCESS_QUERY_LIMITED_INFORMATION: int = 0x1000
_SYNCHRONIZE: int = 0x00100000
_ERROR_ACCESS_DENIED: int = 5
_WAIT_TIMEOUT: int = 0x102


def owner(client_port: int, server_port: int) -> int:
    """Process id of the local client connected from `client_port` to `server_port`; 0 when it cannot be told."""
    if sys.platform != "win32":
        return 0
    library: Any = ctypes.WinDLL("iphlpapi")
    size: ctypes.c_ulong = ctypes.c_ulong(0)
    table: ctypes.Array[ctypes.c_char] = ctypes.create_string_buffer(0)
    _attempt: int
    for _attempt in range(4):
        # The first call reports the size needed; connections opened meanwhile can make it grow.
        table = ctypes.create_string_buffer(size.value)
        result: int = int(
            library.GetExtendedTcpTable(table, ctypes.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_CONNECTIONS, 0)
        )
        if result == 0:
            break
        if result != _ERROR_INSUFFICIENT_BUFFER:
            return 0
    else:
        return 0
    data: bytes = table.raw
    if len(data) < 4:
        return 0
    count: int = int(struct.unpack_from("<I", data, 0)[0])
    index: int
    for index in range(count):
        offset: int = 4 + index * _ROW.size
        if offset + _ROW.size > len(data):
            break
        local: int
        remote: int
        process: int
        _state, _local_address, local, _remote_address, remote, process = _ROW.unpack_from(data, offset)
        # Ports are kept in network byte order, in the low 16 bits.
        if socket.ntohs(local & 0xFFFF) == client_port and socket.ntohs(remote & 0xFFFF) == server_port:
            return process
    return 0


def alive(process: int) -> bool:
    """Whether a process still runs; True when it cannot be told."""
    if sys.platform != "win32" or process <= 0:
        return True
    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle: int | None = kernel.OpenProcess(_SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, process)
    if not handle:
        # Another user's process exists but cannot be opened.
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        return int(kernel.WaitForSingleObject(handle, 0)) == _WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)
