"""Small native Windows helpers. Never invoke a shell or put secrets in files."""
import ctypes
from ctypes import wintypes
import os
import time


def _kernel():
    if os.name != "nt":
        raise RuntimeError("Windows API is unavailable on this platform")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    return kernel


def send_identity(pipe_name, payload, shell_pid):
    if not pipe_name.startswith("\\\\.\\pipe\\tliao-bootstrap-") or len(payload) > 8192:
        raise RuntimeError("invalid desktop identity pipe")
    kernel = _kernel()
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    kernel.GetNamedPipeServerProcessId.restype = wintypes.BOOL
    kernel.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    kernel.WriteFile.restype = wintypes.BOOL
    kernel.ReadFile.argtypes = kernel.WriteFile.argtypes
    kernel.ReadFile.restype = wintypes.BOOL
    kernel.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    kernel.WaitNamedPipeW.restype = wintypes.BOOL
    kernel.PeekNamedPipe.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    kernel.PeekNamedPipe.restype = wintypes.BOOL
    deadline = time.monotonic() + 5
    while True:
        handle = kernel.CreateFileW(pipe_name, 0xC0000000, 0, None, 3, 0, None)
        if handle != wintypes.HANDLE(-1).value:
            break
        error = ctypes.get_last_error()
        remaining = deadline - time.monotonic()
        if error != 231 or remaining <= 0:  # ERROR_PIPE_BUSY
            raise ctypes.WinError(error)
        if not kernel.WaitNamedPipeW(pipe_name, max(1, int(remaining * 1000))):
            raise ctypes.WinError(ctypes.get_last_error())
    try:
        actual_pid = wintypes.ULONG()
        if not kernel.GetNamedPipeServerProcessId(handle, ctypes.byref(actual_pid)):
            raise ctypes.WinError(ctypes.get_last_error())
        if actual_pid.value != int(shell_pid):
            raise RuntimeError("desktop pipe server pid mismatch")
        written = wintypes.DWORD()
        if not kernel.WriteFile(handle, payload, len(payload), ctypes.byref(written), None):
            raise ctypes.WinError(ctypes.get_last_error())
        if written.value != len(payload):
            raise RuntimeError("desktop identity proof was truncated")
        # Keep the default byte-mode client handle. This thread is its only
        # reader; poll availability before a bounded read instead of changing
        # pipe state during the two-way handshake.
        deadline = time.monotonic() + 5
        received = b""
        while time.monotonic() < deadline:
            available = wintypes.DWORD()
            if not kernel.PeekNamedPipe(handle, None, 0, None, ctypes.byref(available), None):
                raise ctypes.WinError(ctypes.get_last_error())
            if not available.value:
                time.sleep(0.01)
                continue
            buffer = ctypes.create_string_buffer(32)
            size = wintypes.DWORD()
            if not kernel.ReadFile(handle, buffer, min(32, available.value), ctypes.byref(size), None):
                raise ctypes.WinError(ctypes.get_last_error())
            received += buffer.raw[:size.value]
            if received == b"received\n":
                if not kernel.WriteFile(handle, b"ack\n", 4, ctypes.byref(written), None) or written.value != 4:
                    raise RuntimeError("desktop identity acknowledgement failed")
                return
            if not b"received\n".startswith(received):
                raise RuntimeError("invalid desktop identity receipt")
        raise RuntimeError("desktop identity receipt timed out")
    finally:
        kernel.CloseHandle(handle)


def wait_for_parent_exit(parent_pid):
    """Pin the parent process handle, avoiding PID reuse and os.kill(pid, 0)."""
    kernel = _kernel()
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel.OpenProcess(0x00100000, False, int(parent_pid))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 0xFFFFFFFF) != 0:
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)
