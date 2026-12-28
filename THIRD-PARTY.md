# Сторонние компоненты

MIT в корне относится к коду проекта. Сборка скачивает компоненты на сервер владельца. Готовый образ здесь не распространяется. Сведения ниже взяты из рецепта, без загрузки пакетов. «Проверить» означает, что текста лицензии в репозитории нет.

| Компонент | Сведения из файлов |
|---|---|
| LinuxServer Webtop, lscr.io/linuxserver/webtop, ubuntu-xfce | Базовый образ закреплён по отпечатку в desk/versions.env. Лицензии образа, Ubuntu, XFCE, Selkies и Chromium – проверить. |
| MacTahoe-gtk-theme | MIT согласно desk/build/themes.sh. Изменены цвета, кнопки и рамки. Темы Desk-Light и Desk-Light-Phone. |
| MacTahoe-icon-theme | GPL-3.0 согласно тому же скрипту. Часть значков удалена или заменена. Условия для оставшегося значка Chrome – проверить. |
| WhiteSur-cursors | GPL-3.0 согласно тому же скрипту. Курсоры без изменений. |
| Inter, JetBrains Mono, Liberation | Пакеты fonts-inter, fonts-jetbrains-mono, fonts-liberation в desk/Dockerfile. Проверить лицензии установленных версий. |
| Plank, LibreOffice, FFmpeg и другие пакеты Ubuntu | Проверить файлы copyright в /usr/share/doc каждого пакета. Для Plank сборка меняет библиотеку через desk/build/noglow.py. |
| Node.js и npm | Архив из desk/build/fetch-node.sh. Проверить /usr/share/doc/nodejs/copyright в образе. |
| Claude Code и Google Chrome | Отдельные программы Anthropic и Google. Проверить условия загрузки, использования и распространения у издателей. |
| Docker, Caddy, Python, aiohttp и его зависимости, Telegram Web App JS | Проверить условия используемых версий. Скрипт Telegram загружается при открытии страницы. |

Версии тем заданы в desk/versions.env. При сборке desk/build/themes.sh сохраняет уведомления, тексты лицензий тем и исходники курсоров в /usr/share/doc/agent-desktop внутри образа. Перед передачей образа кому-либо проверьте все условия отдельно.
