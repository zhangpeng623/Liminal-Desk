"""Replace Electron's English icon resources as well as the neutral group."""
import sys
from PyInstaller.utils.win32.icon import IconFile, RT_GROUP_ICON, RT_ICON, win32api

exe, source = sys.argv[1:]
icon = IconFile(source)
group = icon.grp_icon_dir() + icon.grp_icondir_entries(1)
handle = win32api.BeginUpdateResource(exe, 0)
try:
    for language in (0, 1033):
        win32api.UpdateResource(handle, RT_GROUP_ICON, 1, group, language)
        for index, image in enumerate(icon.images, 1):
            win32api.UpdateResource(handle, RT_ICON, index, image, language)
except Exception:
    win32api.EndUpdateResource(handle, 1)
    raise
win32api.EndUpdateResource(handle, 0)
