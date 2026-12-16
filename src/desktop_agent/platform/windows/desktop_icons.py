"""Read the Windows Shell desktop view without changing its contents."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class DesktopIcon:
    name: str
    screen_position: tuple[int, int]
    monitor: str
    process_id: int


def find_desktop_icon(name: str) -> DesktopIcon | None:
    """Find one exact displayed name; ambiguous and missing matches return None."""
    import pythoncom
    import win32api
    import win32com.client
    import win32gui
    import win32process
    from win32com.shell import shell, shellcon

    pythoncom.CoInitialize()
    try:
        windows = win32com.client.Dispatch("Shell.Application").Windows()
        desktop = windows.FindWindowSW(0, 0, shellcon.SWC_DESKTOP, 0, shellcon.SWFO_NEEDDISPATCH)
        provider = desktop._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
        browser = provider.QueryService(shell.SID_SShellBrowser, shell.IID_IShellBrowser)
        view = browser.QueryActiveShellView()
        desktop_process_id = win32process.GetWindowThreadProcessId(view.GetWindow())[1]
        folder_view = view.QueryInterface(shell.IID_IFolderView)
        folder = folder_view.GetFolder(shell.IID_IShellFolder)
        matches = []
        for index in range(folder_view.ItemCount(shellcon.SVGIO_ALLVIEW)):
            item = folder_view.Item(index)
            display_name = folder.GetDisplayNameOf([item], shellcon.SHGDN_NORMAL)
            if display_name.casefold() == name.strip().casefold():
                point = win32gui.ClientToScreen(view.GetWindow(), folder_view.GetItemPosition(item))
                monitor = win32api.MonitorFromPoint(point, 0)
                if monitor:
                    matches.append(
                        DesktopIcon(
                            display_name,
                            point,
                            win32api.GetMonitorInfo(monitor)["Device"],
                            desktop_process_id,
                        )
                    )
        return matches[0] if len(matches) == 1 else None
    finally:
        pythoncom.CoUninitialize()
