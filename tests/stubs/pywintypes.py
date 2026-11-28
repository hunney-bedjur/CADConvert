"""Minimal pywintypes stand-in for tests."""


class com_error(Exception):
    def __init__(self, hresult=-2147221021, msg="stub"):
        super().__init__(hresult, msg)
        self.hresult = hresult


def IID(s):
    return "{CLSID-" + str(s) + "}"
