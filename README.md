# Paimon Launcher

Нативный лаунчер **Genshin Impact для Linux** на Python, GTK4 и libadwaita:
установка, обновление, проверка файлов и запуск через Proton и Steam Linux Runtime.

[English](README.en.md) · [Скачать](https://github.com/edgarsskills-fix/paimon-launcher/releases) · [Сообщить об ошибке](https://github.com/edgarsskills-fix/paimon-launcher/issues/new/choose)

Независимый проект, не официальный продукт HoYoverse. Проверенная версия —
**Paimon 0.3.0**, CachyOS x86_64. Нужен **Python ≥ 3.14** для `compression.zstd`.
Другие дистрибутивы и конфигурации Proton пока не считаются проверенными.

Рабочий снимок приложения сохранён 15 ноября 2026 года.

Три Python-модуля, установщик, скрипт удаления, шаблон ярлыка и иконка сохранены
без изменений. Python-модули и иконка побайтно сверены с установленной версией.
Контрольные суммы оригинальных файлов находятся в `SNAPSHOT.sha256`.

Приложение использует GTK4/libadwaita, запускает игру через Proton и Steam Linux
Runtime, устанавливает и обновляет файлы игры через HoYoPlay/Sophon.
В меню приложений оно называется **Genshin Impact**.

## Содержимое

| Файл | Назначение |
|---|---|
| `paimon_launcher.py` | Интерфейс, настройки и запуск игры |
| `sophon.py` | Загрузка, обновление и проверка файлов |
| `hpatch.py` | Обработка HDiffPatch-патчей |
| `install.sh` | Установка для текущего пользователя |
| `uninstall.sh` | Удаление файлов приложения |
| `data/` | Исходный ярлык и иконка |

Это приложение на Python: отдельная компиляция исполняемого файла не требуется.
Архив релиза содержит готовые к установке исходные файлы.

## Установка на Arch / CachyOS

1. Установите зависимости:

   ```sh
   sudo pacman -S --needed python python-gobject python-numpy gtk4 libadwaita
   ```

2. Клонируйте исходники:

   ```sh
   git clone https://github.com/edgarsskills-fix/paimon-launcher.git
   cd paimon-launcher
   ```

   Либо скачайте и распакуйте архив из Releases, затем перейдите в его каталог.

3. Проверьте исходные файлы и выполните установку для текущего пользователя:

   ```sh
   sha256sum -c SNAPSHOT.sha256
   sh setup.sh
   ```

4. Запустите **Genshin Impact** из меню приложений или выполните:

   ```sh
   ~/.local/bin/paimon-launcher
   ```

Для запуска игры нужна установленная версия Proton. Путь к игре и Proton
выбираются в настройках лаунчера. GameMode и MangoHud используются опционально.

`sh setup.sh --check` только проверяет зависимости и контрольные суммы.
`setup.sh` подготавливает каталоги, вызывает сохранённый оригинальный `install.sh`
и устанавливает уведомления о лицензиях. Приложение и исходный установщик
не редактировались. Запускайте установку без sudo.
Игра загружается с серверов HoYoverse, Steam Linux Runtime — с серверов Valve.

Рабочее окружение при сохранении снимка: CachyOS, Python 3.14.9, PyGObject 3.58.1,
NumPy 2.5.4, GTK 4.24.1, libadwaita 1.10.0. Модули используют
`compression.zstd` из Python 3.14. Перенос на другие окружения в рамках этого
снимка не проверялся.

## Файлы после установки

- Код: `~/.local/lib/paimon-launcher/`.
- Команда запуска: `~/.local/bin/paimon-launcher`.
- Настройки: `~/.config/paimon-launcher/config.json`.
- Префикс, фон и дополнительные runtime-файлы: `~/.local/share/paimon-launcher/`.
- Журнал игры: `~/.local/state/paimon-launcher/game.log`.

Каталоги настроек, данных и журналов учитывают переменные XDG.
Сама игра, Proton, Wine-префикс и персональные настройки в репозиторий не входят.
При восстановлении на этом же компьютере установщик использует существующие
настройки и данные. Для полного переноса текущего игрового окружения эти каталоги
и каталог игры сохраняются отдельно.

## Проверка снимка

```sh
sha256sum -c SNAPSHOT.sha256
```

При подготовке резервной копии проверены контрольные суммы оригинальных файлов,
синтаксис Python и shell-скриптов. Лаунчер и игра для проверки не перезапускались;
повторная установка поверх рабочего приложения не выполнялась.

## Иконка окна игры в GNOME

Для запущенной через текущий Proton игры GNOME видит класс окна `steam_app_0`.
Отдельный скрытый ярлык связывает это окно с существующей иконкой Paimon.
Он находится в `desktop-integration/genshinimpact-game.desktop` и не меняет
исходный код, установщик или файлы игры.

После установки лаунчера его можно установить отдельно:

```sh
install -Dm644 desktop-integration/genshinimpact-game.desktop \
  "${XDG_DATA_HOME:-$HOME/.local/share}/applications/genshinimpact-game.desktop"
update-desktop-database "${XDG_DATA_HOME:-$HOME/.local/share}/applications"
```

Новая привязка применяется при следующем запуске игры. Класс `steam_app_0`
может использоваться и другими играми Proton без Steam App ID; при изменении
способа запуска класс окна следует проверить через `xprop WM_CLASS`.
Оригинальный архив релиза v0.3.0 сохранён отдельно без этого дополнения.

## Удаление

```sh
sh uninstall.sh
```

Исходный скрипт удаляет программу, сохраняя настройки, Wine-префикс и игру.
Дополнительную привязку иконки игры, если вы устанавливали её вручную, удаляют отдельно.

## Лицензия и участие

Собственный код — [MIT](LICENSE). `hpatch.py` реализован по HDiffPatch;
уведомление upstream сохранено в [licenses/HDiffPatch-MIT.txt](licenses/HDiffPatch-MIT.txt).
Графика Genshin Impact не входит в MIT-лицензию лаунчера.
Полный список: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Для изменений см. [CONTRIBUTING.md](CONTRIBUTING.md), для сообщений о безопасности —
[SECURITY.md](SECURITY.md). Перед отправкой журналов уберите личные пути,
данные аккаунтов и подписанные ссылки загрузки.
