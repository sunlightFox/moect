"""Keep the GUI and stdio entry points separate, with one shared Windows runtime."""
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

root = Path(SPECPATH).parent
icon = str(root / 'scripts/icon.ico')
assets = ['ui-qce', 'THIRD_PARTY_LICENSES', 'ui/wechat-faces', 'ui/wechat-game-emojis']
data = [(str(root / path), path) for path in assets]
data.append((str(root / 'LICENSE'), '.'))
data.append((str(root / 'core/mobile.html'), 'core'))
data.extend((str(root / 'ui' / name), 'ui') for name in (
    'viewer.html', 'collection.html', 'favorites.html', 'archive-shell.css', 'archive-shell.js',
    'glass.css', 'date-range-picker.js', 'archive-print.js', 'archive-media.js', 'inline-faces.js',
    'wechat-faces.json', 'wechat-game-emojis.json', 'online-config.json',
))
binaries = []
imports = ['webview.platforms.edgechromium', 'webview.platforms.winforms']
for package in ('webview', 'pythonnet', 'clr_loader', 'imageio_ffmpeg', 'pysilk', 'pilk', 'pyzipper', 'xlsxwriter'):
    files, libs, modules = collect_all(package)
    data.extend(files)
    binaries.extend(libs)
    imports.extend(modules)

# The local file UI does not use pywebview's optional HTTPS certificate generator.
gui = Analysis([str(root / 'edge_app.py')], datas=data, binaries=binaries, hiddenimports=imports,
               excludes=['PyQt5', 'PyQt6', 'PySide6', 'pywinauto', 'comtypes', 'tkinter',
                         'wx4.gui', 'wx4.cli', 'wx4.export', 'cryptography'])
mcp = Analysis([str(root / 'mcp_server.py')], datas=copy_metadata('mcp', recursive=True),
               excludes=['PySide6', 'webview'])

desktop = EXE(PYZ(gui.pure), gui.scripts, name='Moect', console=False, exclude_binaries=True,
              icon=icon, version=str(root / 'version_info.txt'), manifest=str(root / 'scripts/windows.manifest'))
server = EXE(PYZ(mcp.pure), mcp.scripts, name='MoectMCP', console=True, exclude_binaries=True, icon=icon)
COLLECT(desktop, server, gui.binaries, gui.datas, mcp.binaries, mcp.datas, name='Moect')
