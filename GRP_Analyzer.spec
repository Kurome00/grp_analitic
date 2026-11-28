# -*- mode: python ; coding: utf-8 -*-

import os

# Сборка папкой (onedir), а не одним файлом: программа запускается быстрее,
# а рядом с .exe кладутся docs/ и pgsql/ — встроенный PostgreSQL. Один файл
# всё равно не смог бы нести 125 МБ сервера базы данных.
_icon = 'icon.ico' if os.path.isfile('icon.ico') else None

# В сборку не попадает «Замены.xlsx»: это рабочий файл пользователя, а не
# ресурс программы. При первом запуске он создаётся заново из базы.
_datas = []
if _icon:
    _datas.append(('icon.ico', '.'))
if os.path.isfile('icon.png'):
    _datas.append(('icon.png', '.'))
# Шаблон Word-отчёта: без него сборка не сможет заполнить пример данными ГРП.
if os.path.isfile('Грп пример отчета.docx'):
    _datas.append(('Грп пример отчета.docx', '.'))

a = Analysis(
    ['main_pg.py'],
    pathex=['.'],
    binaries=[],
    datas=_datas,
    hiddenimports=['psycopg2', 'psycopg2.extras', 'psycopg2.pool',
                    'seed', 'core.embedded_db',
                    'core.auth', 'core.config', 'core.models', 'core.timefmt',
                    'db.database_pg',
                   'logic.algorithms', 'logic.documentary_analyzer',
                   'integration.excel_sync', 'integration.pdf_parts_import',
                   'integration.word_report_pg',
                    'ui.views_pg', 'ui.algorithms_view', 'ui.auth_view',
                    'ui.diagnostics_chart', 'ui.window_utils'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='GRP_Analyzer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=_icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='GRP_Analyzer',
)
