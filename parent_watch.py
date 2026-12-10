"""Wait for a parent process to exit (Windows), so a child started by Studio never outlives it."""
import ctypes
import sys


def wait_for_exit(pid):
    """Block until process `pid` has exited (returns at once if it is already gone)."""
    if sys.platform != "win32":
        raise OSError("parent watching is implemented for Windows only")
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x00100000, False, pid)        # SYNCHRONIZE
    if not handle:
        return
    try:
        kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)          # INFINITE
    finally:
        kernel32.CloseHandle(handle)
