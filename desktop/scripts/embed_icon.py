"""Replace Electron's English icon resources as well as the neutral group."""
import sys
from PyInstaller.utils.win32.versioninfo import read_version_info_from_executable
from PyInstaller.utils.win32.icon import IconFile, RT_GROUP_ICON, RT_ICON, win32api

exe, source, version = sys.argv[1:]
major, minor, patch = map(int, version.split('.'))
info = read_version_info_from_executable(exe)
info.ffi.fileVersionMS = info.ffi.productVersionMS = (major << 16) | minor
info.ffi.fileVersionLS = info.ffi.productVersionLS = patch << 16
fields = dict(CompanyName='Liminal Desk', FileDescription='艾米 · 办公助手',
              ProductName='艾米 Amy', InternalName='Amy.exe', OriginalFilename='Amy.exe',
              FileVersion=version, ProductVersion=version)
for table in info.kids[0].kids:
    for field in table.kids:
        if field.name in fields:
            field.val = fields[field.name]
icon = IconFile(source)
group = icon.grp_icon_dir() + icon.grp_icondir_entries(1)
handle = win32api.BeginUpdateResource(exe, 0)
try:
    win32api.UpdateResource(handle, 16, 1, info.toRaw(), 1033)
    for language in (0, 1033):
        win32api.UpdateResource(handle, RT_GROUP_ICON, 1, group, language)
        for index, image in enumerate(icon.images, 1):
            win32api.UpdateResource(handle, RT_ICON, index, image, language)
except Exception:
    win32api.EndUpdateResource(handle, 1)
    raise
win32api.EndUpdateResource(handle, 0)
