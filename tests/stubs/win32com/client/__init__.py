"""Minimal win32com.client stand-in: VARIANT only."""


class VARIANT:
    def __init__(self, vt, value):
        self.varianttype = vt
        self.value = value

    def __repr__(self):
        return f"VARIANT({self.varianttype:#x}, {self.value!r})"
