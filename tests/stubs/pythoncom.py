"""Minimal pythoncom stand-in for tests."""
import pywintypes

VT_I4 = 3
VT_BSTR = 8
VT_DISPATCH = 9
VT_ARRAY = 0x2000
VT_BYREF = 0x4000
TKIND_ENUM = 0
IID_IDispatch = "{IDispatch}"

RUNNING = {}          # clsid -> object, set by tests
calls = {"init": 0, "uninit": 0}


def CoInitialize():
    calls["init"] += 1


def CoUninitialize():
    calls["uninit"] += 1


class _Unk:
    def __init__(self, ob):
        self.ob = ob

    def QueryInterface(self, iid):
        return self.ob


def GetActiveObject(clsid):
    if clsid in RUNNING:
        return _Unk(RUNNING[clsid])
    raise pywintypes.com_error(-2147221021, "Operation unavailable")


def LoadTypeLib(path):
    raise pywintypes.com_error(-1, "no typelib in tests")
