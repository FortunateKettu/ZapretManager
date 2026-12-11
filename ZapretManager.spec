# -*- mode: python ; coding: utf-8 -*-
DROP = ('opengl32sw.dll', 'qt6pdf.dll', 'qpdf.dll', 'qtiff.dll', 'qwebp.dll', 'qicns.dll',
        'qtga.dll', 'qwbmp.dll', 'qjpeg.dll', 'qminimal.dll', 'qoffscreen.dll',
        'qtuiotouchplugin.dll', 'qt6svg.dll', 'qsvg.dll', 'qsvgicon.dll')

a = Analysis(['zapret_manager.py'], pathex=[], binaries=[], datas=[('icon.ico', '.'), ('dance.gif', '.')],
             hiddenimports=['certifi'], excludes=['tkinter', 'unittest', 'pydoc', 'email.test', 'decimal', '_decimal', 'bz2', '_bz2', 'lzma', '_lzma', 'pdb', 'doctest', 'difflib', 'xml', 'pyexpat', 'sqlite3', 'multiprocessing', 'asyncio'],
             noarchive=False)

def keep(entry):
    name = entry[0].replace('\\', '/').lower()
    if name.split('/')[-1] in DROP:
        return False
    if '/translations/' in name or name.endswith('.qm'):
        return False
    return True

a.binaries = [b for b in a.binaries if keep(b)]
a.datas = [d for d in a.datas if keep(d)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [],
          name='ZapretManager', debug=False, strip=False, upx=False,
          runtime_tmpdir=None, console=False, uac_admin=False, icon=['icon.ico'])
