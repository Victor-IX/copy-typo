"""PyInstaller build: one folder with the tray app and the console exe sharing their libraries."""

analysis = Analysis(["src/copy_typo/__main__.py"])
pyz = PYZ(analysis.pure)


def _exe(name: str, console: bool) -> EXE:
    return EXE(pyz, analysis.scripts, name=name, console=console, icon="copy-typo.ico", exclude_binaries=True)


COLLECT(
    # "Start with Windows" and the Start menu shortcut look for this exact name next to the running exe.
    _exe("copy-typo-gui", console=False),
    _exe("copy-typo", console=True),
    analysis.binaries,
    analysis.datas,
    name="copy-typo",
)
