# Raven Desktop (Windows)

`Raven.exe` — небольшое Windows-приложение: окно с веб-панелью Raven, которое
живёт по клику с ярлыка. Существует по тем же причинам, что и `desktop/macos`:
вкладка браузера теряется среди других вкладок, и запускать шлюз из терминала
каждый раз надоедает.

Приложение не несёт своего UI. При запуске оно спрашивает у установленного CLI
`raven` одноразовый authenticated URL (`raven web --print-url`, запущенный в
 scratch-каталоге, который `serve` принимает как session root), грузит его в
окно WebView2 и — если шлюз оно само и запустило — останавливает его при
закрытии. Страница отдаётся живым шлюзом, поэтому изменению UI не нужна
пересборка exe: пересоберите страницу и перезапустите приложение.

```
Raven.exe  (PyInstaller, one file)
  |-- запуск: raven web --print-url   ->   /auth#<nonce>
  |-- окно WebView2: http://127.0.0.1:18792/
  `-- закрытие окна: raven web --stop (только если шлюз запущен этим окном)
```

## Сборка

```sh
cd desktop/windows
uv venv --python 3.12 .build-venv
uv pip install --python .build-venv/Scripts/python.exe pywebview pyinstaller pillow
# иконка: raven.ico рядом со скриптом (см. ниже)
.build-venv/Scripts/pyinstaller.exe --noconfirm --clean --distpath dist --workpath build build.spec
```

Нужен WebView2 Runtime (на Windows 10/11 стоит почти всегда; при отсутствии
окно не откроется и приложение покажет ошибку) и `raven` CLI — на `PATH` или в
`~/.local/bin`. Результат — `dist/Raven.exe` (один файл, ~12 МБ).

### Иконка

`raven.ico` собирается из `ui-web/src/assets/raven-mark.svg`: headless Edge
рендерит SVG в 256px PNG, Pillow собирает многослойный `.ico`:

```sh
"/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" --headless \
  --disable-gpu --default-background-color=00000000 \
  --screenshot=icon-256.png --window-size=256,256 "file://.../raven-mark.svg"
.build-venv/Scripts/python.exe -c "from PIL import Image; \
  Image.open('icon-256.png').convert('RGBA').save('raven.ico', \
  sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"
```

`build.spec` одновременно прошивает иконку в exe и кладёт `raven.ico` рядом с
бинарником (`pywebview` читает файл с диска).

## Что делает лаунчер

- **Один экземпляр**: mutex `Local\RavenDesktopWindow`; второй запуск просто
  выводит существующее окно на передний план.
- **`raven web --print-url`** в `$RAVEN_HOME/tmp` (scratch root: запуск из `/`
  refused `serve`, потому что там лежит agent home). CLI сам присоединяется к
  работающему шлюзу, ждёт стартующий или запускает резидентный.
- **Порт** читается из `~/.raven/serve.json`, не захардкожен.
- **Закрытие окна** останавливает шлюз (`raven web --stop`) **только если**
  приложение застало порт свободным — шлюз, запущенный кем-то ещё (терминал,
  `raven serve`), продолжает жить, как и у macOS-лаунчера.
- **Настройки страницы переживают перезапуск**: `webview.start(private_mode=False)`
  с профилем в `~/.raven/desktop/webview-profile` — pywebview по умолчанию
  работает в private-режиме, где localStorage (тема, шрифт кода, анимации,
  язык) стирается на каждом запуске. С персистентным профилем всё хранится.
- **Геометрия окна** сохраняется в `~/.raven/desktop/window.json`: положение и
  размер при обычном окне, флаг «развёрнуто» при развёрнутом. Первый запуск
  открывается на весь экран; дальше восстанавливается то, как вы закрыли.
- Силовое завершение процесса (kill) оставляет шлюз жить: это graceful-close
  контракт, как и у `raven web` в терминале.

## Ограничения

- Реалтайм и обновления UI — без пересборки exe (страница сервируется шлюзом);
  пересборка нужна только при изменении самого `raven_desktop.py`.
- Первое открытие окна может занять до минуты, если шлюз холодный: CLI ждёт
  готовности перед печатью URL (`URL_TIMEOUT_S = 240`).
