"""The registered per-user Windows installation."""

from pathlib import Path


def existing_installation() -> tuple[str | None, Path | None]:
    import winreg

    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Munshi.Desktop_is1"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key,
                            access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as registry:
            version = winreg.QueryValueEx(registry, "DisplayVersion")[0]
            try:
                location = winreg.QueryValueEx(registry, "InstallLocation")[0]
            except FileNotFoundError:
                location = ""
    except OSError:
        return None, None
    return version, Path(location) if location else None
