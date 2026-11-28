"""dynamic.Dispatch stand-in: returns whatever the test registered."""
FACTORY = {"app": None}


def Dispatch(x):
    if isinstance(x, str):
        return FACTORY["app"]()
    return x
