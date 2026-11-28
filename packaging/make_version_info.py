"""Write the Windows version resource PyInstaller embeds in both executables.

Usage: python packaging/make_version_info.py <output.txt>
The version comes from cadconvert.__version__, the single source of truth.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cadconvert import APP_NAME, ORG_NAME, __version__  # noqa: E402

TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(filevers={tup}, prodvers={tup}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', '{org}'),
      StringStruct('FileDescription', '{app}'),
      StringStruct('FileVersion', '{ver}'),
      StringStruct('InternalName', 'CADConvert'),
      StringStruct('LegalCopyright', 'Copyright (c) 2026 {org}. MIT licence; the logo is excluded.'),
      StringStruct('OriginalFilename', 'HunneyBedjursCADConvert.exe'),
      StringStruct('ProductName', '{app}'),
      StringStruct('ProductVersion', '{ver}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def main() -> int:
    out = Path(sys.argv[1])
    parts = [int(p) for p in __version__.split(".")] + [0]
    tup = tuple((parts + [0, 0, 0, 0])[:4])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(TEMPLATE.format(tup=tup, org=ORG_NAME, app=APP_NAME, ver=__version__),
                   encoding="utf-8")
    print(f"version info {__version__} -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
