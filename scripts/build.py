"""Build the standalone Windows directory; run after the frontend build."""
import subprocess
import os
import sys
import shutil
import json
import argparse
from pathlib import Path
from PySide6.QtGui import QImage,QPainter
from PySide6.QtWidgets import QApplication
from PySide6.QtSvg import QSvgRenderer
from PyInstaller.utils.win32.versioninfo import VSVersionInfo,FixedFileInfo,StringFileInfo,StringTable,StringStruct,VarFileInfo,VarStruct
root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description='Build the standalone Windows application.')
parser.add_argument('--output-directory',type=Path,default=root/'dist/Moect',
                    help='destination directory for the built application')
args=parser.parse_args()
destination=args.output_directory.resolve()
if destination.exists():
    raise SystemExit(f'Output directory already exists: {destination}')
sys.path.insert(0,str(root))
from core.version import VERSION  # noqa: E402

app=QApplication([])
image=QImage(256,256,QImage.Format_ARGB32);image.fill(0)
painter=QPainter(image);QSvgRenderer(str(root/'ui'/'icon.svg')).render(painter);painter.end()
icon=root/'scripts/icon.ico';image.save(str(icon))
shutil.copy2(icon,root/'ui-qce/icon.ico')
version=tuple(int(part) for part in VERSION.split('.'))+(0,)
version_file=root/'version_info.txt'
info=VSVersionInfo(ffi=FixedFileInfo(filevers=version,prodvers=version,mask=0x3f,flags=0,
    OS=0x40004,fileType=1,subtype=0,date=(0,0)),kids=[
    StringFileInfo([StringTable('080404b0',[
        StringStruct('FileDescription','Moect'),StringStruct('ProductName','Moect'),
        StringStruct('FileVersion',VERSION),StringStruct('ProductVersion',VERSION),
        StringStruct('InternalName','Moect'),StringStruct('OriginalFilename','Moect.exe')])]),
    VarFileInfo([VarStruct('Translation',[0x0804,1200])])])
version_file.write_text(str(info),encoding='utf-8')
# Dependency scanning must not pick unrelated ICU/OpenSSL DLLs from other
# applications on PATH. Qt uses Windows' system ICU API on this platform.
env=os.environ.copy()
win=Path(env.get('SystemRoot',r'C:\Windows'))
env['PATH']=os.pathsep.join([str(Path(sys.executable).parent),str(Path(sys.base_prefix)),
                            str(win/'System32'),str(win)])


def freeze(*args):
    subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', *args],
                   cwd=root, env=env, check=True)


freeze('--distpath',str(destination.parent),'scripts/windows.spec')

# The update helper has its own bundled trust key and runs outside the app dir.
freeze('--windowed', '--onefile', '--name', 'MoectUpdater', '--icon', str(icon),
       '--distpath', str(root/'build-support/updater'), '--manifest', str(root/'scripts/windows.manifest'),
       '--workpath', 'build-support/updater-build', '--specpath', 'build-support',
       '--add-data', str(root/'ui/online-config.json')+';ui',
       '--exclude-module', 'PySide6', '--exclude-module', 'webview', str(root/'updater.py'))
destination.parent.mkdir(parents=True,exist_ok=True)
built_directory=destination.parent/'Moect'
if built_directory != destination:
    if destination.exists():
        raise SystemExit(f'Output directory already exists: {destination}')
    shutil.move(str(built_directory),str(destination))
shutil.copy2(root/'build-support/updater/MoectUpdater.exe',destination)
managed=sorted(p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file() and p.name!='program-files.json')
(destination/'program-files.json').write_text(json.dumps({'version':VERSION,'files':managed},ensure_ascii=False,indent=2),encoding='utf-8')
