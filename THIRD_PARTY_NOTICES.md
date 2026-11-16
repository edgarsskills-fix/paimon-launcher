# Сторонние компоненты и графика

## HDiffPatch

`hpatch.py` реализован по алгоритмам `libHDiffPatch/HPatch/patch.c` проекта
[sisong/HDiffPatch](https://github.com/sisong/HDiffPatch).

Upstream: **Copyright (c) 2012–2025 housisong**, MIT.
Текст уведомления сохранён в [licenses/HDiffPatch-MIT.txt](licenses/HDiffPatch-MIT.txt).
Полная библиотека HDiffPatch и её утилиты в этот репозиторий не включены.

## Иконка и обозначения игры

`data/icons/hicolor/512x512/apps/io.github.paimon.Launcher.png` сохранена из
исходной рабочей копии. Она содержит изображение Паймон и логотип Genshin Impact.
Эти элементы оформления игры не входят в MIT-лицензию собственного кода лаунчера.
Проект не является официальным продуктом HoYoverse и не заявляет прав на графику игры.

## Отдельно устанавливаемые зависимости

Python, GTK4, libadwaita, PyGObject, NumPy, Proton, Steam Linux Runtime,
GameMode и MangoHud — самостоятельные проекты со своими лицензиями.
Архив лаунчера не содержит их копий, файлов игры, учётных записей или Wine-префикса.
Установочные файлы игры и runtime загружаются с серверов соответствующих поставщиков.
