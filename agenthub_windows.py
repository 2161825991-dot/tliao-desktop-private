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
    kernel.SetNamedPipeHandleState.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p]
    kernel.SetNamedPipeHandleState.restype = wintypes.BOOL
    handle = kernel.CreateFileW(pipe_name, 0xC0000000, 0, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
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
        mode = wintypes.DWORD(1)  # PIPE_NOWAIT; bounded wait for delivery receipt.
        if not kernel.SetNamedPipeHandleState(handle, ctypes.byref(mode), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
        deadline = time.monotonic() + 5
        received = b""
        while time.monotonic() < deadline:
            buffer = ctypes.create_string_buffer(32)
            size = wintypes.DWORD()
            if kernel.ReadFile(handle, buffer, 32, ctypes.byref(size), None):
                received += buffer.raw[:size.value]
                if received == b"received\n":
                    if not kernel.WriteFile(handle, b"ack\n", 4, ctypes.byref(written), None) or written.value != 4:
                        raise RuntimeError("desktop identity acknowledgement failed")
                    return
                if len(received) >= 32:
                    break
            elif ctypes.get_last_error() != 232:  # ERROR_NO_DATA
                raise ctypes.WinError(ctypes.get_last_error())
            time.sleep(0.01)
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
