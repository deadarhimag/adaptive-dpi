# Подготовка одной Ubuntu amd64 перед LAB-HOST

Порядок включает диагностику, подготовку с допуском, проверку без сети и отдельный комплексный запуск. Используется существующая согласованная Ubuntu Server 24.04 amd64 в Oracle VirtualBox. Подготовка не меняет системные настройки, рабочую сеть, глобальный PATH или параметры VM.

## Переносимый комплект

Получить SHA-256 лабораторного ZIP отдельным доверенным способом. Извлечь `portable-lab.py` только после сверки внешнего SHA-256 всего ZIP. Команда без `--restore` проверяет CRC при чтении, размер и SHA каждого файла. С `--restore` создаётся новый каталог вне Git. Указывай целевой путь, которого ещё нет.

```sh
sha256sum "$kit"
python3 -B portable-lab.py "$kit" --sha256 "$kit_sha" --restore "$run_root"
```

Команда сохраняет аутентифицированный исходный снимок и манифест в корне переноса, а дерево в `source/`. Пять публичных pack восстанавливают закреплённый HEV с компонентами и штатными notices. Ещё три pack содержат только объекты точных публичных ревизий Go/gVisor tun2socks, Rust/tun2proxy и ipstack. Go module cache и Cargo registry, сам gVisor и другие зависимости, бинарные Linux toolchain и подтверждённый Cargo.lock подготавливаются отдельно. Проектная история, исходные локальные .git, личные данные и исходные логи не входят в комплект. Рабочие выходы и автономные toolchain хранятся вне дерева `source/`.

```sh
go_checkout="$run_root/inputs/go"
rust_checkout="$run_root/inputs/rust"
ipstack_checkout="$run_root/inputs/ipstack"
source_zip="$run_root/source.zip"
source_manifest="$run_root/source.manifest.json"
cd "$run_root/source"
```

Ревизия, дерево и оба SHA-256 для `--snapshot` перечислены в `manifest.json` комплекта. Инструкция с полным вызовом и каталогом результатов находится в `docs/TESTING.md`. Диагностика и сборка не требуют AVD, телефона или второй VM.

## 1. Диагностика

Из проверенного исходного снимка выполнить `python3 -B scripts/test_runner.py --plan host`, затем `--doctor host` с аутентифицированным `--snapshot`. Выполнить локальный `python3 -B scripts/prepare-hev.py --check`. Системные Python 3.12+, cc, make, iproute2, util-linux с unshare, OpenSSL, Git, JDK 17, Android platform 36, Build Tools 35.0.0, NDK 28.2.13676358 и проверенный Gradle 8.13 с офлайн-зависимостями должны быть доступны. При отсутствии системного пакета требуется отдельное решение о подготовке конкретной VM. Инструкция установщика для всех этих пакетов пока не квалифицирована.

```sh
python3 -B scripts/test-lab/prepare-transport.py probe go --root "$lab_inputs"
python3 -B scripts/test-lab/prepare-transport.py probe rust --root "$lab_inputs"
```

## 2. Подготовка после разрешения

Сценарий использует публичные Git-объекты, закреплённые `transport-upstream-pins.json`. Go 1.27.1 берётся из каталога Go. Rustc, Cargo и std 1.90.0 берутся из официальной поставки Rust x86_64-unknown-linux-gnu. Сценарий закрепляет официальный HTTPS, размер и SHA-256. Суммарно 192 868 730 байт toolchain. Go proxy и sumdb, crates.io и Git-источник ipstack нужны только на стадии подготовки графов. Объём кэшей зависит от фактического графа. Файлы временной распаковки лежат внутри выделенного корня и очищаются при завершении. Уже проверенные архивы переиспользуются. При неверном хеше сценарий останавливается и оставляет проблемный файл для разбирательства. Первичные журналы складываются под новым `--output`.

```sh
python3 -B scripts/test-lab/prepare-transport.py prepare go --allow-downloads \
  --root "$lab_inputs" --checkout "$go_checkout" --output "$go_preparation"
python3 -B scripts/test-lab/prepare-transport.py prepare rust --allow-downloads --allow-rust-installer \
  --root "$lab_inputs" --checkout "$rust_checkout" --ipstack "$ipstack_checkout" \
  --output "$lock_proposal"
```

Результат второго вызова содержит `Cargo.lock.proposed` и `lock-proposal.json`. Представить байты, происхождение, SHA-256 и граф пользователю отдельно. После согласования передать утверждённые файл и SHA через `--lock` и `--lock-sha256` тому же prepare rust с новым каталогом первичных данных. Сохранить `go-mod`, `cargo`, `tools`, `downloads` из выбранного lab_inputs, точные публичные Git-объекты и лицензионные материалы.

## 3. Проверка автономного комплекта

```sh
python3 -B scripts/test-lab/prepare-transport.py verify go --root "$lab_inputs" \
  --checkout "$go_checkout" --output "$go_offline"
python3 -B scripts/test-lab/prepare-transport.py verify rust --allow-rust-installer --root "$lab_inputs" \
  --checkout "$rust_checkout" --ipstack "$ipstack_checkout" \
  --lock "$approved_lock" --lock-sha256 "$approved_sha" --output "$rust_offline"
```

Проверка использует собственное user/network/PID пространство имён и требует единственный lo. Записывает факт отдельной сети и состав интерфейсов. Внутренние инструменты запускаются с офлайн-флагами и выделенными кэшами. Это граница доступности внешней IP-сети, а не пакетный журнал каждой попытки сетевого вызова. Для Linux-сборок, не покрытых этим worker, например Gradle/NDK, сохраняются штатные проверки офлайн-кэша. Полный запрет сетевых вызовов для всего профиля ещё не подтверждён.

## 4. Комплексный запуск после отдельного допуска и ревью

Сформировать действующий `ADPI_LAB_INPUTS` из успешно проверенных корней. В PATH передать подготовленные Go и Rust только текущей команде. Использовать текущую инструкцию `TESTING.md` для `--qualification-host --allow-lab-tun --allow-lab-pcap` с `--snapshot` и новым каталогом доказательств. Серии выполняются последовательно между кандидатами. Проверить истечение времени, исход TUN и закрытие ресурсов. Для опции checkpoint нужны исходный состав внешних входов, неизменяемые каталоги и отдельная проверка очистки. При сохранённом состоянии активной группы повтор запрещён до подтверждения очистки. Контракт подтверждённого повтора указан ниже.

Фактические Linux сборка, очистка и профилирование в этой сессии не запускались. Исполнитель определяется отдельным решением пользователя. Выбранные 4 vCPU, 8 ГБ и 40 ГБ проверяются по пикам распаковки, сборки, длительной нагрузки и накоплению первичных данных после допуска.

### Завершение работы с лабораторией

1. Проверь исход своих лабораторных операций, подготовку и экспорт. Дождись завершения либо останови только принадлежащую заданию операцию штатным способом. Сохрани итог, первичные данные, состояние checkpoint и квитанции. Проверь освобождение ресурсов по штатным валидаторам и актуальному аудиту. При неподтверждённой очистке зафиксируй границу и останови дальнейшие испытания.
2. Закрой только собственные SSH-сеансы и фоновые подключения, включая туннели и управляющие соединения, открытые для этого задания. Подтверди отсутствие своих незавершённых операций. Чужие процессы, подключения и состояние старых попыток оставь владельцам.
3. Проверь фактическое состояние гостевой VM и сохрани наблюдение. При обычном завершении задания оставь VM в согласованном состоянии. Перед выключением домашнего компьютера штатно заверши работу гостевой системы только при соответствующем разрешении, убедись, что гостевая VM выключена, и затем действуй в пределах разрешения для хоста. При нештатном состоянии сохрани доказательства и уточни дальнейшие действия у владельца.

В цикле `2c22dcb` состояние VM было `running`, Boot ID совпал на всех границах. Сбой VirtualBox не воспроизвёлся, его причина остаётся неизвестной. Наличие оставленных SSH-подключений само по себе её не устанавливает.

## Изменения подготовки после c0886aa

Старые распаковки без новой квитанции отклоняются. Используй новый выделенный корень для проверенной подготовки, пока сохранённые архивы или старый комплект нужны для разбора. Не удаляй старый комплект ради прохождения проверки. Во время reuse из закреплённых архивов строится временный эталон. Понадобится свободное место как для используемой, так и для временной эталонной распаковки. Рабочие выходы и кэши не следует включать в закреплённые корни. Для заморозки Gradle до начала checkpoint требуется отдельно проверенный GRADLE_RO_DEP_CACHE. Подлинные архивы Rust и полный Linux-проход с таким разделением в текущем сеансе не проверены.

Для LAB-HOST сохранить до/после состояние интерфейсов, ресурсы и первичные файлы каждой группы. При аварии родителя внутри группы общий раннер отвергает возобновление, пока очистка не доказана. Запрещены массовое завершение процессов, удаление checkpoint и подключение телефона. Linux-процедура требует подтверждения завершения владельца и освобождения TUN. Windows-контроль с живым потомком после гибели родителя сохраняет отказ продолжения.

Сначала выполнить `python3 -B scripts/test-lab/namespace-cleanup-probe.py --check`. С допуском на изолированный TUN выполнить тот же сценарий с `--run`. Наблюдатель удерживает отдельный сетевой namespace, где принадлежащий запуску процесс открывает непостоянный TUN через общую фикстуру. После SIGKILL владельца по pidfd проверить исчезновение именно TUN и его маршрута, EOF служебного pipe и жизнь отдельного синтетического процесса. Ручной режим не выдаёт квитанцию раннеру. В комплексном профиле тот же опыт выполняется как `CHECK-TEST-LAB-TUN-OWNER` с квитанцией общего владельца.

Для checkpoint каждая группа с изолированным владельцем получает идентификатор попытки. Если основной раннер аварийно завершился, Linux-владелец может штатно дописать квитанцию после проверки освобождения независимо от функционального исхода. Resume требует тот же boot, идентификатор попытки, подтверждённое завершение владельца и повторную проверку верификатором очистки, затем сохраняет старую папку целиком и повторяет незавершённую группу. Отсутствие квитанции, чужая привязка, ещё живой владелец, неполное доказательство или сбой в промежутке между переносом и сохранением checkpoint оставляют запрет. В принудительной аварии, где и владелец был убит до записи первичного подтверждения, автоматического повтора пока нет.

## Сборка автономного архива из сохранённых объектов

Из чистой зафиксированной ревизии экспортируй исходный ZIP штатным `verify-source.py --export-from` и сохрани его JSON отдельно. Затем передай оба файла и существующие Git-кэши:

```sh
python3 -B scripts/test-lab/pack-lab.py --source "$source_zip" --manifest "$source_manifest" \
  --go "$go_checkout" --rust "$rust_checkout" --ipstack "$ipstack_checkout" --output "$kit"
```

Команда проверяет состав архива до записи конечного файла, затем отдельно восстанови его вне Git. Git-объекты, toolchain и производные бинарные файлы в проект не добавляются.

## Различающая проверка прямого lwIP

При допуске Linux выполнить от имени обычного пользователя с новым каталогом `work` вне дерева снимка. Тест использует тот же закреплённый lwIP, заголовки и статическую сборку. Он проверяет границу явного владения UDP PCB и pbuf без HEV и SOCKS. Оракулы требуют запрета двойной привязки, повторной привязки после освобождения, точных байтов, удержания и окончательного освобождения pbuf в 64 раундах на семейство. Код завершения и stdout сохранить. Работа с OS-сокетами, TUN, таймерами TCP, CPU и ресурсным бюджетом этим опытом не установлена.

```sh
lwip="$run_root/source/.native/hev/third-part/lwip"
make -C "$lwip" BINDIR="$work/bin" BUILDDIR="$work/build" static
cc -std=c11 -Wall -Wextra -Werror -I"$lwip/src/include" -I"$lwip/src/ports/include"   "$run_root/lwip-ownership.c" "$work/bin/liblwip.a" -o "$work/lwip-ownership"
timeout 10 "$work/lwip-ownership"
```

Удалять только собственные производные файлы после сохранения журнала. Кэш HEV остаётся входом и проходит повторный `prepare-hev.py --check`. Системное сравнение прямого lwIP требует оценки дополнительного владения TCP-таймерами, маршрутом, сетью и отменой до выбора этого варианта.

## Обычная нагрузка QUIC

Подготовлен проект полного графа `quic-wheelhouse.json` для CPython 3.12 Ubuntu 24.04 amd64. Каждая запись содержит версию, официальный URL wheel, размер, SHA-256, заявленную издателем лицензию и зависимости после применения маркеров платформы. 12 wheel занимают 8 087 049 байт. Метаданные считаны с официального PyPI, пакеты не загружались. До установки этот состав предъявляется на отдельное согласование. Закрытый ключ тестового сертификата и venv выделяются одному опыту. [aioquic asyncio API](https://aioquic.readthedocs.io/en/latest/asyncio.html), [PyPI aioquic 1.3.0](https://pypi.org/project/aioquic/1.3.0/).

```sh
python3 -B -c 'import json,sys; p=json.load(open(sys.argv[1])); print("\n".join("{} @ {} --hash=sha256:{}".format(n,r["url"],r["sha256"]) for n,r in p["wheels"].items()))' scripts/test-lab/quic-wheelhouse.json > "$quic/download.txt"
python3 -m pip --isolated --no-cache-dir download --require-hashes --no-deps --only-binary=:all: \
  --dest "$quic/wheels" -r "$quic/download.txt"
python3 -B -c 'import json,sys; p=json.load(open(sys.argv[1])); print("\n".join("{}=={} --hash=sha256:{}".format(n,r["version"],r["sha256"]) for n,r in p["wheels"].items()))' scripts/test-lab/quic-wheelhouse.json > "$quic/offline.txt"
python3 -m venv --copies "$quic/venv"
# CPython can add this compatibility alias on Linux amd64 even in --copies mode.
lib64="$quic/venv/lib64"
if [ -L "$lib64" ]; then
  test "$(readlink -- "$lib64")" = lib && test -d "$quic/venv/lib" && unlink -- "$lib64" || exit 1
fi
test -z "$(find "$quic/venv" -type l -print -quit)" || exit 1
"$quic/venv/bin/python" -m pip --isolated install --no-index --find-links "$quic/wheels" \
  --require-hashes -r "$quic/offline.txt"
"$quic/venv/bin/python" -m pip check
test -z "$(find "$quic/venv" -type l -print -quit)" || exit 1
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -addext subjectAltName=DNS:localhost -keyout "$quic/test.key" -out "$quic/test.crt"
"$quic/venv/bin/python" -B scripts/test-lab/quic-loopback.py --port 39443 \
  --certificate "$quic/test.crt" --key "$quic/test.key"
```

Checkpoint фиксирует весь отдельный venv и исполняемый Python. Понадобится `-B` при запуске раннера. После установки окружение остаётся неизменным, а checkpoint сохраняет запрет ссылок в корне QUIC venv. После допуска выполнить единый qualification-host тем же Python из проверенного venv. Прямой профиль и отдельные группы HEV, Go, Rust и прямого lwIP выберет раннер. Сертификат для localhost и ключ создаются в каталоге временной сборки и освобождаются владельцем. Go/Rust использует проверенные автономные графы. Обе семьи проверяют те же четыре потока. Подтверждённый префикс передаётся по каждому потоку до завершения остальных, затем сверяются точные хвосты, EOF, двунаправленные датаграммы, Stop и освобождение FD. Ключ, бинарники и wheels не входят в диагностическую поставку.

## Раздельные разрешения на зависимости и испытания

1. Получение архивов. `prepare-transport.py archives go|rust --allow-downloads --root "$lab_inputs" --output <новый каталог>` работает с существующим Windows или Linux Python. Пишет только downloads и отчёт. Go, rustc, Cargo и std суммарно 192 868 730 байт. Никаких сторонних скриптов, распаковки или повышения привилегий. Хеши сверены с издателями. [Go release metadata](https://go.dev/dl/?mode=json&include=all), [Rust 1.90.0 release](https://blog.rust-lang.org/2025/09/18/Rust-1.90.0/).
2. Распаковка. `prepare-transport.py toolchain go|rust --root "$lab_inputs" --output <новый каталог>`. Обычный пользователь Linux amd64. Сеть не нужна. Распаковывает проверенные архивы. Для Rust обязателен отдельный флаг `--allow-rust-installer`. Rust запускает официальный install.sh с локальным prefix и без ldconfig. Записывает tools, receipts и временную распаковку. Требуется место под рабочую копию и временный эталон.
3. Go-граф. `prepare-transport.py graph go --allow-downloads --root "$lab_inputs" --checkout "$go_checkout" --output <новый каталог>`. Использует уже проверяемые архивы и подготовленные инструменты. Go запрашивает пакеты целевой сборки и проверяет кэш, используя официальный Go proxy/sumdb. Исходные манифесты остаются неизменными. Для уже подготовленного кэша сначала используй graph go --offline-cache. Объём зависит от закреплённого графа. Сторонние модули ещё не собираются.
4. Rust-предложение. `prepare-transport.py graph rust --allow-downloads --allow-rust-installer --root "$lab_inputs" --checkout "$rust_checkout" --ipstack "$ipstack_checkout" --output <новый каталог>`. Проверяет Git-объекты, запускает Cargo generate-lockfile, обращается к crates.io и закреплённому ipstack, пишет Cargo.lock.proposed и происхождение. Пакеты ещё не собираются. Повторный запуск graph с одобренными --lock и --lock-sha256 разрешает cargo fetch --locked.
5. QUIC-граф уже сформирован из метаданных. Утвердить точные байты, происхождение и лицензии указанного проекта, затем выполнить отдельную загрузку и автономную установку wheelhouse указанными командами. Фактические notices проверяются у полученных wheel без установки системных пакетов.
6. Cargo.lock и QUIC утверждаются отдельно. Подготовка полных кэшей и проверка автономных сборок выполняются штатным verify. Компиляция Rust запускает закреплённые build.rs в изолированной сети. Go использует GOTOOLCHAIN=local. Права и ABI фиксируются, VM не изменяется.
7. Полный LAB-HOST, namespace-cleanup-probe, lwip-direct и quic-tun ждут отдельного допуска на TUN. Проверка зависимостей этого допуска не требует. Выводы об устройствах требуют другого отдельного разрешения.

## Воспроизведение независимых контролей

Скрипты `scripts/test-lab/review-controls` сохраняют чувствительность оракулов. Суффикс `-after` означает локальную производную для текущей реализации. Оригинальные скрипты eaf238b и 6402388 применяются к указанным проверенным ревизиям и могут намеренно завершаться отказом на исправленной версии. Неизменные оригиналы, первичные данные и привязка файлов хранятся в соответствующих диагностических архивах. Для long-replay нужен `long-positive.json` из `adaptive-dpi-independent-prelab-review-6402388.zip`, SHA-256 `10f2aa6985293b4bebe64a6cdf275865ff478b2a36ea30066ee1eee8bc0a5f7a`. Обычные регрессии не требуют восстановления старой ревизии или этого JSON.

Для нового среза прямого lwIP `python3 -B scripts/test-lab/lwip-direct.py --direct-only --output <новый каталог>` выполняет полезный прямой контроль на Windows или Linux. В разрешённом Linux команда с `--allow-isolated-tun` сопоставляет тот же payload через lwIP и обе версии HEV, без изменения исходников или хостовых маршрутов. Два транспортных исполнения используют один закреплённый lwIP. Сравнение включает краткий управляемый простой, Stop, FD, CPU фикстуры и детей и один активный RSS/FD/потоки срез. Результат ограничен одной TCP и одной UDP связью, адреса только стендовые.

Новые оригиналы `prelaunch-control.py`, `prelaunch-runner-control.py`, `long-coverage-control.py`, `long-live-control.py` происходят из `adaptive-dpi-independent-prelab-review-096d250.zip`, SHA-256 `1a65fed9b62b51afed5536da51abebecb8f93c7441f01544c5ac3c029ed49f25`. Replay использует `long-positive.json` из того же архива. Исходная ревизия `096d250d3f3798c503b68045b0a4d3228632c5cd`.


На стадиях Rust `toolchain`, `graph`, `prepare` и `verify` штатная сверка повторно строит эталон из официальных архивов. На каждой стадии реально выполняется проверенный `install.sh`. Указание `--allow-rust-installer` фиксирует этот отдельный допуск, даже при офлайн-верификации. Свежий эталон защищает от подмены как файлов, так и локальной квитанции. Сетевая загрузка и системные испытания требуют собственных разрешений.

Независимые контроли ревизии `e2bf36e689d1c6b873bbd3cb3b1a5c1d3d3a5800` в `review-controls/` сохранены побайтно. Источник `adaptive-dpi-independent-prelab-review-e2bf36e.zip`, SHA-256 `da9eab97564dbce81652adfced5516085fd2803b85197b3365945f80e50c9b7f`. `host-coverage-control.py <root>` читает профиль, `lwip-packet-control.py <Linux executable lwip-direct>` использует AF_UNIX и loopback, `prelaunch-process-control.py <root>` проверяет отдельных владельцев. Системный TUN в независимом пакетном эксперименте не использовался.


Независимые контроли ревизии `17953764ca5a4550f8e848eeecb7a777af0ef3e6` сохранены побайтно в `review-controls/`. SHA-256 исходного архива `fd7c042d99e0d7f7c19489b9eac52948dd2214118b9cd56f0144e751ee3a1adb`. `readiness-control.py` и ссылки venv из `venv-control.py` требуют Linux для исходных наблюдений. Модель готовности в Windows отдельно проверяет те же выходы, включая успешный бесшумный процесс. `profile-control.py` меняет только копию каталога. `probe-evidence-control.py` формирует заведомо неполные записи.

Сравниваемые отчёты lwIP проверяют два момента CPU, расчёт дельты и одинаковые поля RSS/Threads/FD у активной фикстуры. Активная выборка дочернего кандидата обязательна для релейных вариантов. Прямой контроль не имеет дочернего процесса. Каждая проба связывает хеш исполняемого файла из /proc с идентичностью построенного ELF и первичными сборочными журналами.


Предыдущий одноассоциативный опыт остаётся воспроизводимым на `7ef9b5f7b02adbfa10499e61a300a32db8c4519c`. Новый `python3 -B scripts/test-lab/lwip-association-control.py <Linux ELF lwip-direct>` использует AF_UNIX и loopback. Он передаёт точные данные в двух TCP-соединениях, проверяет отказ третьего, освобождение слота после reset, повторное открытие и обмен выжившего соседа. Для UDP он заполняет восемь независимых сокетов, проверяет отказ девятой ассоциации и возврат FD после простоя, удерживая один активный обмен. Для обеих семей проверяются ресурсный исход и штатный Stop. Закреплённая исходная проба использует те же адреса документации, порты и loopback. AVD и сеть пользователя не участвуют.

В новом малом сравнении прямая фикстура и HEV запускают идентичные серии из двух TCP и двух или восьми UDP. tcp PCB и FD принадлежат конкретному слоту. UDP привязан к исходным IP и порту на фиксированной тестовой цели. Новая запись при исчерпании бюджета отклоняется без вытеснения соседей. Неактивный UDP-слот освобождается через три секунды, активный слот сохраняется при новых запросах. Это ограниченные правила исследования, а не утверждённые бюджеты приложения.

Независимые контроли `profile-all-control.py`, `venv-copy-control.py` и `build-control.py` из `adaptive-dpi-independent-prelab-review-7ef9b5f.zip` сохранены побайтно в `review-controls/`. Ревизия `7ef9b5f7b02adbfa10499e61a300a32db8c4519c`, SHA-256 исходного архива `e47ae79359b7b1a2d97a02ef90dc0c1217277f4e5dbfe514c431c919f92ee01e`. Результаты прежней проверки сборки относятся к проверенной ревизии и фактической среде независимого ревьюера.


Контроли `association-coverage-control.py` и `lwip-mixed-packet-control.py` из независимого комплекта `adaptive-dpi-independent-prelab-review-3c90ad9.zip` сохранены побайтно. Ревизия `3c90ad96411a5b812cddd4befb489b200e1c1f55`, SHA-256 исходного архива `3466433d6ac5935a50bba4cba68ea07f21b6fa752c556b428fa5c5d5acff95ce`. Контроль покрытия относится к прежнему формату результата. Текущий поимённый worker тестирует ту же мутацию на действующем формате и обеих семьях.


## Передача проверенного входа в домашнюю лабораторию

На рабочем компьютере источник — `%LOCALAPPDATA%/adpi-transport-archives-3c90ad9/downloads`. На согласованном локальном носителе или в согласованном каталоге переноса сохрани четыре файла с прежними именами внутри `downloads/`. Переноси их отдельно от ZIP с исходниками и комплекта лаборатории. Вместе с ними передай созданные при ревью `archive-handoff.json` и `toolchain-archives.sha256`. Перед началом скопируй эти два небольших файла из каталога `evidence/` диагностического архива. Получатель сверяет отпечаток самого диагностического ZIP из сообщения о поставке до использования его манифеста.

| Файл | Байты | SHA-256 |
| --- | ---: | --- |
| `go1.27.1.linux-amd64.tar.gz` | 70 553 950 | `63d339f0da5ab53635a56f2490a7984dfe12dfcff22ad749f63edaf590168445` |
| `rustc-1.90.0-x86_64-unknown-linux-gnu.tar.xz` | 82 519 204 | `48c2a42de9e92fcae8c24568f5fe40d5734696a6f80e83cc6d46eef1a78f13c9` |
| `cargo-1.90.0-x86_64-unknown-linux-gnu.tar.xz` | 10 679 724 | `9853db03d68578a30972e2755c89c66aec035fec641cf8f3a7117c81eec2578d` |
| `rust-std-1.90.0-x86_64-unknown-linux-gnu.tar.xz` | 29 115 852 | `663f4ab7945b392d5e5294dec1b050a66820a20e86f084ec37eeb0f2f7ff5569` |

Общий размер 192 868 730 байт. После ручной передачи и проверки согласованной Ubuntu VM используй абсолютные пути в переменных `lab_inputs`, `transfer_evidence` и `restored_source`. Проверки ниже читают архивы без сети и распаковки. Обе команды probe должны показать `verified` для всех четырёх имён. При расхождении остановись и сохрани диагностический вывод. К подготовке toolchain переходи только после отдельного разрешения.

```sh
(cd "$lab_inputs/downloads" && sha256sum --strict --check "$transfer_evidence/toolchain-archives.sha256")
cd "$restored_source"
python3 -B scripts/test-lab/prepare-transport.py probe go --root "$lab_inputs"
python3 -B scripts/test-lab/prepare-transport.py probe rust --root "$lab_inputs"
```

Для подтверждения LWIP-COMP-REV-001 в восстановленном снимке Linux вызови штатный worker с новым каталогом `$worker_output` вне дерева источников. Эта проверка использует синтетические loopback-сокеты. В группе ожидаются четыре положительные серии IPv4/IPv6, шесть отрицательных контролей привязки и отдельная проверка недоступности адреса после half-close. Для проверки реальных Linux CPU/RSS и FD отдельно вызови прямую фикстуру с новым `$direct_output`, затем штатный ресурсный валидатор для каждого сохранённого JSON. Обе проверки не используют TUN. Сценарий с Linux TUN ждёт отдельного системного допуска.

```sh
python3 -B scripts/test_runner.py --unittest-worker scripts/tests/test_test_runner.py "$worker_output"
python3 -B scripts/test-lab/lwip-direct.py --direct-only --output "$direct_output"
python3 -B - "$direct_output" <<'PY'
import json
from pathlib import Path
import sys
sys.path.insert(0, "scripts/test-lab")
from host_scenario import verify_lwip_resources
rows = sorted(Path(sys.argv[1]).glob("*-native.json"))
assert len(rows) == 4, "expected four direct comparison reports"
for report in rows:
    verify_lwip_resources(json.loads(report.read_bytes()), "native")
    print(report.name, "resource evidence verified")
PY
```

Исходный `review-controls/linux-endpoint-control.py` сохранён побайтно для модели исправления в памяти на `4261ad8b7dd5056797e9873fdfb12cfeaf900824`. Архив независимого ревью `adaptive-dpi-independent-prelab-review-4261ad8.zip`, SHA-256 `c98b4c31622f570826a7a5bafa70796538567a387e0472c18faa25cc634a4f44`. Для новой ревизии используй описанный штатный worker.


## Домашнее продолжение после GO-GRAPH-REV-001

Входы домашней работы привязаны к `3b38128686ff77ef9f29e86a6c54316cb42a1f7b`. Исходный `go.sum` весит 6220 байт, его SHA-256 `09d0413f8f90bc4d2bf1420a03350b9a846cf9769fd47590e5431c5429c16092`. Ранее `go mod download all` дописал 240 сумм с 121 хешем модульного содержимого и 119 хешами go.mod. Восстановленный файл 28703 байта с SHA-256 `b0e98783d906bc747c761a1560afb997b47a7ee77b69f6034a06e60b40642193` остаётся диагностическим доказательством. Он не используется новой сборкой.

1. Восстанови проверенный комплект проекта. Укажи абсолютные пути подготовленного корня `lab_inputs`, уже восстановленного Git-источника `go_checkout` и нового каталога отчётов `go_target_probe`. Сначала выполни минимальную проверку из заполненного кэша. Команда не распаковывает инструментарий, не запускает сборку ELF и не использует namespace. Настоящие Go 1.27.1 и `go-mod` уже должны быть подготовлены домашним исполнителем. Рабочий временный исходник берётся из точных Git-объектов. Переиспользуется кэш с возможностью штатной материализации локальных исходников из уже имеющихся ZIP. При требовании строгой неизменности кэша перед опытом создай локальную рабочую копию корня.

```sh
python3 -B scripts/test-lab/prepare-transport.py graph go --offline-cache   --root "$lab_inputs" --checkout "$go_checkout" --output "$go_target_probe"
```

2. Проверь `status.json`, `go-source.json`, `toolchain.stdout`, оба потока и точные команды `build-packages` и `module-verify`. Первый фиксирует пакетную зависимость корневого приложения при linux/amd64, CGO=0 и readonly. Второй дополнительно проверяет подготовленные архивы модулей и распакованные файлы. `target_cache_verified` подтверждает только входы этого целевого пути. Сбой сохраняй до какой-либо повторной подготовки. Отдельно установи, запросил ли `go list` отсутствующий исходник или `go mod verify` запросил метаданные или расширение `go.sum`. Ошибка namespace не относится к этой стадии.
3. Для различения проведи в отдельных копиях закреплённого upstream и с существующим кэшем три пробы, каждая со своим stdout, stderr, exit, исходной и итоговой SHA-256 манифестов. Здесь `go` — проверенный Go 1.27.1, абсолютные `GOMODCACHE` и `GOCACHE` указывают на существующий домашний кэш и новый рабочий кэш. Используй `GOENV=off GOWORK=off GOTOOLCHAIN=local GOPROXY=off GOSUMDB=off GOVCS=*:off GOOS=linux GOARCH=amd64 CGO_ENABLED=0`.
   - `go list -mod=readonly -deps -json .` наблюдает необходимые пакеты и их модули.
   - `go list -mod=readonly -m -json all` наблюдает полный выбранный граф, включая модули без связанных пакетов. Не считать присутствие в этом выводе загрузкой ZIP.
   - `go mod verify` проверяет ZIP и распакованные деревья уже загруженных модулей и может потребовать дополнительные go.mod при разрешении графа.
   - Сравни эти данные с ранее наблюдавшимся `go mod download all`. Записей `.mod`, `.zip`, `.ziphash` и связей из ELF не смешивать. Нужность дополнительных Google Cloud, Kubernetes или OpenTelemetry в сборке решать по пакетному списку и фактическому `go version -m`; наличие метаданных является отдельным требованием Go.
4. После разрешения системной изоляции выполни штатный `prepare-transport.py verify go --root "$lab_inputs" --checkout "$go_checkout" --output "$go_offline"`. Проверка повторно строит эталон инструментария из существующего архива, использует отдельный network/PID namespace без внешних интерфейсов, отключает proxy/sumdb/VCS и не меняет upstream. `build_verified` возможен только после сборки и перепроверки записей, включая точный gVisor. При подготовке сводки сопоставь пакетный список, официальный полный граф, наблюдённое содержимое кэша и связанный ELF.
5. Если узкому пути нужны только отсутствующие ZIP с уже закреплёнными суммами, подготовь разрешение на их получение штатной `graph go --allow-downloads` из официального proxy с sumdb. Если диагностика докажет необходимость новых сумм, сначала запиши точную падающую фазу. По отдельному сетевому разрешению повтори только её в чистом временном исходнике из закреплённого Git и с пустым выделенным `GOMODCACHE`, чистым HOME, `GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org GONOPROXY=none GOVCS=*:off`. Для генерации недостающих сумм через пакетный разрешитель используй `go list -mod=mod -deps -json .` только в этой пробе. Для метаданных, запрошенных verify, изолированно выполняй `go mod verify`. После каждого шага потребуй побайтно неизменный go.mod. Сопоставь исходные и новые строки go.sum ключом module/version и отклони удаление, замену либо дублирование. Сохрани команды, версию Go, логи, исходный SHA, diff, размер и SHA отдельно сохранённого `go.sum.proposed`. Повтори ровно ту же фазу с чистым кэшем для проверки воспроизводимости. Не переносить нерелевантные строки широкого download all. Утверждение точного предложения и изменение сборочного контракта выделяются в отдельное решение. Текущий код отвергает любое дополнение.

Основания команд и разделения типов доказательств описаны в [Go Modules Reference](https://go.dev/ref/mod). Не регенерируй принятый `Cargo.lock.proposed` SHA-256 `4baabc8993d7230dd4a633a4285fa2ec442770eea1c6a7d022544f33d356deff`. Отдельное утверждение этого точного файла нужно до `cargo fetch --locked`. QUIC wheelhouse уже получен. Для него остались аудит встроенных notices, отдельно разрешённая офлайн-установка и прямой тест.

## Диагностика LAB-NS-REV-001 в существующей Ubuntu

Домашний журнал показывает отказ при записи uid_map, до первой строки внутреннего worker. Для компиляции Go/Rust проект использует map-current-user, отдельные network и PID, fork/kill-child. HEV, lwIP и QUIC в host_scenario используют map-root-user, отдельные network/PID и mount-proc. Аварийный тест дополнительно использует вложенный PID namespace и pidfd. PCAP в штатном host использует user/network и синтетический AF_PACKET. Ни одно наличие /dev/net/tun в doctor само по себе не подтверждает разрешение открыть TUN внутри worker.

В том же непривилегированном пользовательском сеансе запиши `id`, `uname -a`, `unshare --version`, `cat /proc/self/attr/current`, поля `NoNewPrivs`, `Seccomp`, `CapEff` из `/proc/self/status`, действующие `/proc/self/uid_map` и `gid_map`, ссылки `/proc/self/ns/{user,net,pid}`, sysctl `kernel.apparmor_restrict_unprivileged_userns`, `kernel.unprivileged_userns_clone` и `user.max_user_namespaces`. Отсутствие значения укажи явно. Зафиксируй путь исполняемого файла unshare и время попытки. Если пользователю уже доступны журналы, сохрани соответствующие записи `journalctl -k --since "$probe_start" --no-pager`, включая метки AppArmor/audit и разрешение или отказ чтения. Отдельно согласуй доступ к журналам, если его нет. Перед экспортом обезличь журналы штатным фильтром.

Следующие команды требуют допуска на изолированные диагностические пробы и не запускают сетевую нагрузку. Выполнять последовательно. После отказа не трактовать результаты зависимых стадий как причину.

```sh
unshare --user -- true
unshare --user --map-current-user -- sh -c 'cat /proc/self/uid_map /proc/self/gid_map'
unshare --user --map-root-user -- sh -c 'cat /proc/self/uid_map /proc/self/gid_map'
unshare --user --map-current-user --net -- sh -c 'ip -br link; ip route show; ip -6 route show'
unshare --user --map-current-user --net --pid --fork --kill-child -- sh -c 'echo "$$"; ip -br link'
unshare --user --map-root-user --net --pid --fork --kill-child --mount-proc -- sh -c 'echo "$$"; ip -br link; test -c /dev/net/tun'
```

Фиксировать команды, stdout, stderr, exit и inode namespace до и внутри. Сопоставить время события и профиль. Если подтверждён локальный профиль безопасности, перед изменениями представить узкую ревизию политики для отдельного выделенного лабораторного контекста с сохранением ограничений другим процессам и проверкой отката. Если причина в sandbox, UID/GID или лимите, согласовать адресное изменение нужного контекста с администратором. Не ослаблять защиту глобально, не менять режимы системных инструментов, не запускать раннер от root. [Ограничения Ubuntu 24.04](https://documentation.ubuntu.com/release-notes/24.04/).

## Недостающая комплектация Android/Gradle

1. Сначала подтвердить корни и остаток диска в существующей Ubuntu amd64. Использовать выделенное дерево `lab_inputs`, два отдельных Gradle home вне исходников и проверенный снимок проекта. Минимальный JDK — 17 x64 HotSpot. Для автономной поставки предложен Temurin `17.0.20.1+1` Linux x64, около 193 МБ. Перед разрешённым получением зафиксируй publisher checksum из точного release asset, проверь SHA-256 и подпись при наличии доверенного ключа. JDK распространяется по GPLv2 с Classpath Exception и сопутствующими notices. [Temurin 17](https://adoptium.net/temurin/releases/?arch=x64&version=17), [проверка архивов](https://adoptium.net/installation/archives/).
2. Android command-line tools Linux `15859902`, 181.8 МБ, SHA-256 `4e4c464f145a7512b57d088ac6c278c03c9eea610886b35a5e0804e74eedf583`. Выделить `ANDROID_HOME`, извлечь инструменты в `cmdline-tools/15859902`. Перед загрузкой зафиксировать официальный Google repository manifest, revision и host-os архива каждого package ID, точные размеры и опубликованные контрольные суммы. Если Google публикует только SHA-1, сверить её с издательским описателем и дополнительно сохранить точный локальный SHA-256 для воспроизводимости. Не считать локальный SHA независимой подписью издателя. Далее после принятия лицензий и отдельного разрешения выполнить `"$ANDROID_HOME/cmdline-tools/15859902/bin/sdkmanager" --sdk_root="$ANDROID_HOME" --install 'platforms;android-36' 'build-tools;35.0.0' 'ndk;28.2.13676358'`. Сверить package.xml/source.properties, android.jar и метаданные допущенного набора, сохранить принятые лицензии SDK и NDK notices. Плановый минимум для SDK Platform и Build Tools — сотни МБ вместе, для NDK — порядка 1 ГБ скачивания и несколько ГБ после извлечения. Это оценки до инвентаризации, а не утверждённые размеры скачивания. [Инструменты Android](https://developer.android.com/studio/), [SDK Manager](https://developer.android.com/tools/sdkmanager).
3. Gradle Wrapper `8.13` bin, около 131 МиБ. Сверить `distributionSha256Sum` проекта с издателем `20f1b1176237254a6fc204d8434196fa11a4cfb387567519c61556e8710aed78`, wrapper JAR с опубликованным `81a82aaea5abcc8ff68b3dfcb58b3c3c429378efd98e7433460610fecd7ae45f`. Gradle распространяется по Apache-2.0. [Контрольные суммы Gradle](https://gradle.org/release-checksums/).
4. С отдельным сетевым допуском прогреть `GRADLE_USER_HOME="$seed_home"` командой `sh gradlew --no-daemon :engine:test :vpn:testDebugUnitTest :app:assembleDebug :app:assembleRelease :app:assembleDebugAndroidTest :app:lintDebug :app:lintRelease` из рабочей копии проверенного снимка. Сохранить зависимости, их источники, дерево контрольных сумм и лицензии. При остановленном Gradle скопировать каталог `caches/modules-2` без файлов locks/gc.properties в корень `GRADLE_RO_DEP_CACHE`, отдельно перенести проверенный wrapper/dists в новый рабочий `GRADLE_USER_HOME`. Проверить чистую writable часть кэша и дистрибутив до старта. Бюджет Gradle-кэша оценить после пробного разрешения конфигураций, резервировать несколько ГБ для build outputs. [Офлайн-кэш Gradle](https://docs.gradle.org/8.13/userguide/dependency_caching.html).
5. Указать `JAVA_HOME`, `ANDROID_HOME`, абсолютные `GRADLE_RO_DEP_CACHE` и `GRADLE_USER_HOME`. В разрешённом офлайн-окружении повторить весь набор задач с `--offline --no-daemon --no-configuration-cache --no-build-cache --max-workers=2` и штатный `--doctor host --snapshot` с подтверждёнными входами. Проверить аутентифицированный исходный снимок до и после штатным verify-source, сопоставить идентичность Gradle входов, источник зависимостей, именованные тесты и первичные журналы. Нет необходимости устанавливать AVD, подключать телефон или разворачивать вторую VM. Получение каждого набора файлов, принятие лицензий, распаковка, сетевой прогрев и запуск квалификации согласуются раздельно.


## Домашнее продолжение после ревью 9b8aaf0

На Go 1.27.1 получен реальный список 337 пакетов и 21 внешнего модуля; go.mod и go.sum сохранили исходные хеши, go mod verify прошёл. Входы для следующего запуска — существующие `lab_inputs`, восстановленный upstream `go_checkout`, `rust_checkout` и `ipstack_checkout`, новый проверенный снимок и три новых отдельных каталога вывода. Первая команда проверяет только Go-кэш. Две команды verify допускаются отдельно после воспроизведения адресной изоляции. Rust повторно сверяет подготовленный инструментарий из существующих архивов и запускает штатный upstream install.sh при восстановлении эталона. Никакого обновления или получения пакетов это разрешение не включает. Используй прежний утверждённый файл `Cargo.lock.approved` с точным SHA ниже.

```sh
tool=scripts/test-lab/prepare-transport.py
python3 -B "$tool" graph go --offline-cache --root "$lab_inputs" \
  --checkout "$go_checkout" --output "$go_graph_evidence"
env PATH="$lab_ns_bin:$PATH" python3 -B "$tool" verify go --root "$lab_inputs" \
  --checkout "$go_checkout" --output "$go_verify_evidence"
env PATH="$lab_ns_bin:$PATH" python3 -B "$tool" verify rust --root "$lab_inputs" \
  --checkout "$rust_checkout" --ipstack "$ipstack_checkout" \
  --lock "$approved_lock" --lock-sha256 4baabc8993d7230dd4a633a4285fa2ec442770eea1c6a7d022544f33d356deff \
  --allow-rust-installer --output "$rust_verify_evidence"
```

Сохраняй первичные результаты всех трёх команд, включая неизменяемые контрольные суммы исходников, коды возврата, журналы Cargo/Go, `offline-network.json` и манифест сборки. Go сверяет точный модуль `github.com/xjasonlyu/tun2socks/v2` в пакетном списке и сведениях ELF. Rust сохраняет точные байты upstream `.cargo/config.toml`, 235 байт, Git blob `df5b70700eaf98f81ba0f2846f7a9424bfb6c401`, SHA-256 `baa6464e318198ee6f320ba31c93bc285d63e149cc099b805cc3c4a1aceb0981`. При подготовке и проверке Rust действуют одинаковые ограничения конфигурационных файлов и окружения. Системные тесты TUN, PCAP и полный LAB-HOST ждут отдельного допуска.

### Постоянное сохранение адресной изоляции

План рассчитан на отдельное решение пользователя и доступного администратора существующей Ubuntu. Повторять выбор профиля не нужно. Два принятых опыта использовали один и тот же 114-байтный профиль, SHA-256 `c13461036e073d5b721b4a6053d61a5af2bda04497e52cb3f69010819c05a21b`, на 6.8.0-151-generic. Исполняемый исходник плана — первичный файл `namespace-hardening-plan.md` из входного архива зависимостей. Действующий исходный вариант профиля и контрольные команды находятся в архиве continuation. Исходная конфигурация после откатов — sysctl unconfined=0 и userns=1, без профиля и копии.

1. До изменений сохранить факты о текущих sysctl, системных службах, версии util-linux, системном бинарнике, его SHA-256 и правах. Проверить доступность SSH и консоли, отсутствие конфликтующих путей и действующую группу. Использовать только ранее проверенный выделенный закрытый каталог и группу лабораторного исполнителя. Сохранить план восстановления и первичное состояние.
2. После допуска применить прежнюю проверенную последовательность. Сначала сохранить адресное усиление запрета переходов профиля в отдельном файле `/etc/sysctl.d/90-adpi-lab-ns.conf`. Системное ограничение userns оставить равным 1. До загрузки профиля повторно проверить службы и новый SSH. Разместить только подтверждённый профиль в `/etc/apparmor.d/adpi-lab-unshare`, чтобы его загрузила штатная служба AppArmor при запуске. Создать только проверенную root-owned копию util-linux с доступом лабораторной группы и без SUID или файловых capabilities. Не менять системный unshare и системный PATH. Журналы временных проходов являются образцом проверки, не доказательством постоянной готовности.
3. Установить `lab_ns_bin` абсолютным путём к ранее испытанному каталогу копии. В непривилегированном новом сеансе проверить `env PATH="$lab_ns_bin:$PATH" sh -c 'command -v unshare; unshare --version'`, сравнить байты с системным бинарником через `cmp`, проверить владельца, режим и capabilities. Сохранить фактический выбор из процесса запуска и по журналу worker. Штатный доктор, PCAP в user-namespace, HEV/lwIP/QUIC и Go/Rust получают бинарник по PATH. Внешний Go/Rust verify добавляет каталог подготовленного toolchain в начало унаследованного PATH. Перед допуском проверь, что в нём нет другого unshare. Аварийный тест выбирает абсолютный путь через shutil.which и передаёт его вложенному процессу. Закрепление checkpoint хеширует разрешившийся unshare, поэтому при смене бинарника требуется новый запуск, а не resume старой записи. Привилегированный ручной PCAP не относится к host-профилю.
4. После запуска VM сверить загрузку обоих настроек и профиля, положительные 4 и отрицательные 7 контролей из `matrix-commands.txt` и вложенный PID namespace в синтетической пробе с одним lo; проверить отсутствие внешних маршрутов, сохранение ограничений системного unshare, свежий SSH и tty1. В рамках допуска на диагностику не запускать TUN/PCAP и квалификацию.
5. После обновления util-linux при расхождении бинарников остановить использование копии. Администратор отдельно сверяет происхождение и обновляет её с теми же правами, после чего заново проходит ту же матрицу, контроль загрузки и доктора. При любом расхождении, включая порядок запуска служб или отказ SSH, выполнить полный штатный откат из сохранённой исходной точки. Выгрузить профиль, убрать только созданные файлы автозагрузки, копию и выделенное членство, восстановить исходные sysctl. Проверить свежие сессии, отсутствие процессов с прежней дополнительной группой, исходный хеш и запрет системного unshare, работу служб, tty1 и сохранность исходников. Старые первичные результаты и отвязанные каталоги проверок сохранять.

Новые Gradle/JVM доказательства относятся к 9b8aaf0. Семь задач и 196 JVM-тестов уже подтверждены. При совпадении существенных входов повторная сборка не нужна. JDK/SDK/NDK, Gradle cache, утверждённые Rust dependencies и QUIC venv остаются в имеющихся домашних корнях.


## Полный checkpoint preflight и квалификация

После независимой приёмки исправления и в пределах допуска LAB-HOST используй уже принятый непривилегированный launcher домашнего цикла. Сохрани его чистое окружение, включая `JAVA_HOME`, `ANDROID_HOME`, `GRADLE_USER_HOME`, `GRADLE_RO_DEP_CACHE`, `ADPI_LAB_INPUTS`, `PATH` с адресным `unshare`, `GOTOOLCHAIN=local` и `RUSTUP_AUTO_INSTALL=0`. В `ADPI_LAB_INPUTS` укажи пути восстановленного на новом снимке Go checkout. Сохрани кэши, установленный QUIC venv, утверждённый Rust lock и проверенную конфигурацию AppArmor. Предвари запуск проверкой фактического разрешения инструментов как в принятом режиме `paths`.

Из восстановленного `source` задай абсолютные пути `archive`, `manifest`, `tools`, `quic_python`, `output` и `preflight_report` вне исходного дерева. `output` должен отсутствовать, а каталог отчёта должен уже существовать. Переменные `commit`, `tree`, `archive_sha` и `manifest_sha` возьми из независимо проверенной поставки. Задай абсолютные каталоги `hev_build` и `jvm_build` и отдельно утверждённые SHA-256 их сборочных записей `hev_build_sha` и `jvm_build_sha`. Раннер включает оба каталога в существующий checkpoint, а preflight вызывает входной валидатор JVM-сценария без сетевого опыта. HEV build-set сохраняет историческое происхождение; JVM build-set должен содержать проверенные входы применимой версии сценария.

```sh
set -eu
set -- --qualification-host --allow-lab-tun --allow-lab-pcap --output "$output" \
    --snapshot "$archive" "$manifest" "$commit" "$tree" "$archive_sha" "$manifest_sha" \
    --hev-jvm-builds "$hev_build" "$hev_build_sha" "$jvm_build" "$jvm_build_sha" \
    --checkpoint-input "$archive" --checkpoint-input "$manifest" \
    --checkpoint-input "$tools/go" \
    --checkpoint-input "$(readlink -f "$(command -v tcpdump)")" \
    --checkpoint-input "$(readlink -f "$(command -v tshark)")" \
    --checkpoint-input "$(readlink -f /bin/sh)"
rc=0
"$quic_python" -B scripts/test_runner.py "$@" --checkpoint-preflight >"$preflight_report" || rc=$?
printf '%s\n' "$rc" >"$diagnostics/preflight.exit"
/bin/sh scripts/test-lab/home-qualification-gate.sh \
    "$diagnostics/resources.exit" "$diagnostics/lifecycle.exit" "$diagnostics/transports.exit" \
    "$diagnostics/preflight.exit" -- "$quic_python" -B scripts/test_runner.py "$@"
```

Сохрани JSON preflight, stdout/stderr и код завершения. При отказе preflight квалификация не стартует. При успехе под тем же разрешением запускается полный профиль. Исторический аутентифицированный снимок Linux содержал 39 применимых групп из 40. Текущий план добавляет три локальные группы и шесть системных позиций JVM. Для аутентифицированного снимка ожидается 48 применимых групп из 49. Ожидаемые ID берутся из плана текущего снимка. Перезапуск после порчи входов требует нового каталога и расследования. Для неизменных входов после разрешённого перерыва используй исходные аргументы и каталог с `--resume` по действующим правилам очистки.

В отдельном исследовании Rust Cargo `registry` и `git` замораживаются отдельно от базы учёта кэша. Go `GOMODCACHE` закреплён, `GOCACHE` размещается в рабочем каталоге каждой сборки. Gradle закрепляет read-only зависимость, дистрибутив и существующие стартовые конфигурации, а обычный рабочий `GRADLE_USER_HOME` остаётся доступен для записей. QUIC venv, закреплённые upstream-деревья и фактические бинарники включены в прежних границах. Предварительный инвентарь 9d039c2 содержит 33 корня. В 31 корне ссылки и необычные типы не наблюдались. Только полный preflight подтвердит совместимость по байтам и метаданным на новом снимке.


Текущий допуск использует решение по Rust из [реестра LAB-REGISTRY-001](../../docs/TEST_PLAN.md#lab-registry-001). В новых файлах допуска сохрани доказательства ресурсов, lifecycle, транспортов действующего состава и preflight. Проверку приватности рабочего дерева выполни в Git на этой ревизии. Для LAB-HOST используй внешний аутентифицированный снимок и один отдельный checkpoint. Входы и результаты Rust сохраняй в исследовательской базе. Подготовленный Rust toolchain не требуется для текущего LAB-HOST.

## Исторические планы подготовки

Ниже сохранены планы отдельных ревизий в прежнем объёме. Для очередной квалификации действует раздел «Полный checkpoint preflight и квалификация».

## Продолжение после частичной квалификации 569a16a

В выделенном Android SDK с фиксированным составом пакетов оставь принятый режим 0444 для `.knownPackages` при автономной квалификации и возможном resume. Трасса с `repository-31.13.2.jar` зафиксировала `EACCES` при штатной попытке записи, а Gradle завершился успешно. Принятое значение SHA-256 файла из 16 байт — `2adddd0c1eb1aee41b369dce0c5875dc2e97797437f22287067a4aa7e53abc6b`. После окончательного решения по старому checkpoint и при отсутствии активной или возобновляемой квалификации действуй от владельца SDK. Сверь канонический путь внутри выделенного SDK, обычный тип файла, отсутствие симлинков в цепочке каталогов, число жёстких ссылок 1, собранные uid/gid, режим и байты с сохранённой резервной копией. При разрешённом возврате исходных прав выполни `chmod 0664 -- "$ANDROID_HOME/.knownPackages"` и повтори `stat`, `cmp` и SHA-256. Смена прав меняет отпечаток checkpoint. Состав SDK и содержимое файла не меняй. Исключений для SDK в checkpoint нет.


## Единое продолжение после целевых проверок 19bfb84

После независимой приёмки восстанови новую поставку штатным `portable-lab.py` с доверенным SHA-256. Сверь исходный манифест, blob, дерево и восемь закреплённых upstream-деревьев. Используй принятую лабораторную среду и тот же разрешённый запуск от обычного пользователя. Закрепи новый `ADPI_LAB_INPUTS` на восстановленные checkout. Статус предыдущих 27 групп, первичные целевые результаты и режим SDK сохраняют своё происхождение.

Оставь прежний checkpoint 569a16a закрытым для возобновления и неизменным. Перед новым запуском повтори принятый осмотр текущих ресурсов из домашнего целевого комплекта. По прежним PID, boot, start tick и namespace проверь отсутствие принадлежащих старой попытке процессов, дескрипторов TUN, интерфейсов, маршрутов и namespace-ссылок. Сохрани текущий осмотр отдельно. Он не заменяет историческую квитанцию. Неопределённая принадлежность или освобождение блокируют запуск зависимых системных групп.

В закрытом новом каталоге `diagnostics` выполни команды ниже из восстановленного `source`. Переменные снимка, инструментов и квалификации заданы в предыдущем разделе. У каждого владельца своя идентичность.

```sh
set -eu
mkdir -m 700 -- "$diagnostics"
new_identity() {
    "$quic_python" -B -c 'import json,uuid; print(json.dumps({k:uuid.uuid4().hex for k in ("experimentId","checkpointAttempt")}))'
}
verify_gone() {
    "$quic_python" -B -c 'import json,sys; from pathlib import Path; sys.path.insert(0,"scripts"); from test_runner import checkpoint_owner_gone; r=json.loads((Path(sys.argv[1])/"owner-cleanup.json").read_bytes()); sys.exit(not (r["state"]=="released" and checkpoint_owner_gone(r)))' "$1"
}
blocked=0
identity=$(new_identity)
"$quic_python" -B scripts/test-lab/hev_tun.py --route-only \
    --identity "$identity" --output "$diagnostics/route" ||
    { printf '%s\n' "$?" >"$diagnostics/route.exit"; blocked=1; }
"$quic_python" -B scripts/test-lab/hev_tun.py --route-only --verify-cleanup "$diagnostics/route" \
    --identity "$identity"
verify_gone "$diagnostics/route"
identity=$(new_identity)
"$quic_python" -B scripts/test-lab/hev_tun.py --series \
    --identity "$identity" --output "$diagnostics/hev" ||
    { printf '%s\n' "$?" >"$diagnostics/hev.exit"; blocked=1; }
"$quic_python" -B scripts/test-lab/hev_tun.py --series --verify-cleanup "$diagnostics/hev" \
    --identity "$identity"
verify_gone "$diagnostics/hev"
"$quic_python" -B scripts/test-lab/review-controls/pcap-owned-lifecycle.py "$diagnostics/pcap-lifecycle"
"$quic_python" -B scripts/test_runner.py --only CHECK-TEST-LAB-PCAP --allow-lab-pcap \
    --snapshot "$archive" "$manifest" "$commit" "$tree" "$archive_sha" "$manifest_sha" \
    --checkpoint-input "$archive" --checkpoint-input "$manifest" --output "$diagnostics/pcap-runner" ||
    { printf '%s\n' "$?" >"$diagnostics/pcap-runner.exit"; blocked=1; }
test "$blocked" -eq 0
```

Маршрутная проба должна показать `nodad noprefixroute`, сохранённый адрес /128, один целевой main-маршрут, отсутствие main в другом семействе и возврат к `lo` после удаления. IPv4 сохраняет /32 и прежние команды. Таблицы подготовительного опыта 19bfb84 лежат в принятом домашнем архиве. Противоположный вариант больше не запускается из штатной команды. В серии HEV сверяй отдельно фактическую IPv6 передачу TCP/UDP/DNS и очистку. Go, Rust, прямой lwIP и QUIC проверяются через тот же `open_tun` в полном профиле своими полезными нагрузками. `route-only` проверяет только подготовку.

PCAP-контроль использует тот же `run_owned` и `--mount-proc`. Нормальный режим требует строгой валидации. Искажённое входное свидетельство валидации и внутренний тайм-аут должны дать неуспех, `rejected` и подтверждённое освобождение. Отказ Popen даёт `not_started`. При внешнем тайм-ауте, отмене или принудительном завершении квитанция не создаётся. Контроли ждут только собственные pidfd и сохраняют наблюдение о завершении и состоянии /proc. Сохрани любые Z отдельно как неопределённое окончательное reaping. При неизвестном результате не запускай следующие зависимые проверки. При истинном отказе сохрани текстовый инвентарь `rejected` и локальный PCAP. В экспорт передавай только согласованные обезличенные записи и SHA-256, без raw из `rejected` или частного каталога. Штатный запуск одного PCAP проверяет identity, квитанцию, выход владельца, поствалидацию и checkpoint с отдельным PCAP-допуском.

При успехе целевых контролей выполни команды полного `--checkpoint-preflight` и `--qualification-host` из предыдущего раздела на этой ревизии в одном задании. Заведи новый каталог результатов. Все 43 группы сохраняются с учётом применимости. Функциональный неуспех с проверенным освобождением позволяет продолжить независимые допустимые группы. Неподтверждённое освобождение оставляет активную попытку. При необходимости правки исходников верни частичный результат на ревью.


## Продолжение после частичной квалификации 08ae32b

Используй новый аутентифицированный снимок и подготовленную непривилегированную лабораторную учётную запись. Подтверди отсутствие ресурсов прежних попыток по их фактической идентичности и сохранённому аудиту. Запиши исход проверки в новый `resources.exit`. Старый checkpoint с `invalidInputs=true` остаётся доказательством отказа. Обновления безопасности остаются установленными. Продолжение требует нового каталога, полного preflight и текущего checkpoint.

### Стабильное окно измерений

Отдельное явное разрешение администратора VM требуется на временную остановку двух таймеров и их последующее восстановление. Администратор не запускает раннер от root. Перед началом и после завершения сохрани UTC, версии Git и Python, журнал apt и состояние файлов checkpoint. Полный эксперимент ограничь согласованным окном, например 180 минутами. При превышении штатно останови запуск, сохрани checkpoint и дождись подтверждения очистки.

```sh
systemctl show apt-daily.timer apt-daily-upgrade.timer -p Id -p ActiveState -p UnitFileState -p SubState
systemctl show apt-daily.service apt-daily-upgrade.service -p Id -p ActiveState -p SubState
systemctl list-jobs --no-pager
systemctl list-timers --all --no-pager
ps -eo pid,stat,comm,args
```

До изменения требуются стабильные состояния таймеров active/inactive и отсутствие работающих apt, dpkg, unattended-upgrades и ожидающих заданий пакетных служб. При активной операции дождись её штатного конца. Проверь расписания и внешние инструменты обслуживания VM. После отдельного разрешения администратор сохраняет в закрытом каталоге исходные состояния и использует следующий порядок из отдельной управляющей сессии. `state` указывает на новый обычный файл в существующем закрытом каталоге. Процедура меняет только текущее состояние таймеров.

```sh
set -eu
umask 077
set -C
for timer in apt-daily.timer apt-daily-upgrade.timer; do
    active=$(systemctl show "$timer" -p ActiveState --value)
    case "$active" in active|inactive) ;; *) exit 1 ;; esac
    printf '%s %s\n' "$timer" "$active"
done >"$state"
restore_timers() {
    trap - EXIT HUP INT TERM
    rc=0
    while read -r timer active; do
        case "$timer:$active" in
          apt-daily.timer:active|apt-daily-upgrade.timer:active) sudo systemctl start "$timer" || rc=1 ;;
          apt-daily.timer:inactive|apt-daily-upgrade.timer:inactive) sudo systemctl stop "$timer" || rc=1 ;;
          *) rc=1 ;;
        esac
    done <"$state"
    systemctl show apt-daily.timer apt-daily-upgrade.timer -p Id -p ActiveState -p UnitFileState
    return "$rc"
}
trap restore_timers EXIT
trap 'exit 1' HUP INT TERM
sudo systemctl stop apt-daily.timer apt-daily-upgrade.timer
test "$(systemctl show apt-daily.timer -p ActiveState --value)" = inactive
test "$(systemctl show apt-daily-upgrade.timer -p ActiveState --value)" = inactive
```

Перед runner повторно сверить отсутствие пакетных операций и заданий. Администратор держит управляющую сессию до завершения окна и выполняет выход с восстановлением. После SIGKILL, перезапуска или обрыва сессии, в которой trap не отработал, другой администратор сверяет сохранённый `state`, вручную запускает только ранее активные таймеры и останавливает только ранее неактивные. Сверяет `ActiveState`, `UnitFileState`, список таймеров и журнал. Активные операции менеджера пакетов не прерываются. Процедура сохраняет enablement и оставляет системные службы доступными. Другие обновления могут происходить, поэтому идентичность checkpoint обязательна. Linux checkpoint включает базовый интерпретатор и стандартную библиотеку, которую использует copy-venv.

### Различающие проверки и переход к LAB-HOST

Пусть `diagnostics` — новый закрытый родительский каталог вне восстановленного дерева, `quic_python` и аргументы снимка заданы как выше. Собери Go/Rust исследовательские ELF штатными средствами из существующих офлайн-кэшей. Rust entry point меняется и пересобирается с тем же lock. Go startup проверяет разбор точного набора параметров подготовленным ELF, отдельно отвергает исторический `-mtu`, затем проверяет живой процесс, Stop и очистку, без оценки передачи. Rust startup сохраняет `TUNGETIFF` и настройки переданного FD. Это наблюдение Linux-флага packet information. Режимы `tcp`, `udp`, `dns` и `mixed` разделяют протоколы. TCP фиксирует connect, данные, half-close и EOF с обеих сторон. В диагностическом режиме разрешены ограниченные журналы upstream. Сравнительные измерения проводят без этого логирования. Длительности, буферы, DNS, MTU и формат TUN сохраняются.

```sh
set -eu
diagnose() {
    candidate=$1 mode=$2
    shift 2
    out="$diagnostics/$candidate-$mode"
    id=$("$quic_python" -B -c 'import json,uuid; print(json.dumps({k:uuid.uuid4().hex for k in ("experimentId","checkpointAttempt")}))')
    rc=0
    "$quic_python" -B scripts/test-lab/hev_tun.py --candidate "$candidate" --diagnostic "$mode" \
        --identity "$id" --output "$out" "$@" || rc=$?
    printf '%s\n' "$rc" >"$out.exit"
    "$quic_python" -B scripts/test-lab/hev_tun.py --candidate "$candidate" --diagnostic "$mode" \
        --identity "$id" --verify-cleanup "$out"
    "$quic_python" -B -c 'import json,sys; from pathlib import Path; sys.path.insert(0,"scripts"); from test_runner import checkpoint_owner_gone; r=json.loads((Path(sys.argv[1])/"owner-cleanup.json").read_bytes()); sys.exit(not checkpoint_owner_gone(r))' "$out"
}
diagnose go startup
for mode in startup tcp udp dns mixed; do diagnose rust "$mode"; done
```

Любой отказ проверки освобождения останавливает зависимые системные работы. Функциональный отказ при подтверждённом освобождении сохраняется без переноса в другой checkpoint. Повторять принятые PCAP-захваты не требуется. Для проверки включённого наблюдателя можно повторить только принятый граничный cancel в Linux, если независимое ревью требует сквозного подтверждения.

Если обязательный транспортный критерий не выполнен, запускай независимые группы штатным `--only` с тем же `--snapshot`, всеми применимыми замороженными `--checkpoint-input` и новым `--output`. Для выбранных TUN-групп передай `--allow-lab-tun`. Например, `--only CHECK-TEST-LAB-STABILITY CHECK-TEST-LAB-LWIP CHECK-TEST-LAB-QUIC-DIRECT CHECK-TEST-LAB-QUIC-HEV CHECK-TEST-LAB-QUIC-LWIP`. Если обычная Go передача прошла, доступны `CHECK-TEST-LAB-STABILITY-GO` и `CHECK-TEST-LAB-QUIC-GO`. Rust stability/QUIC требуют успешной соответствующей диагностики. Неподтверждённое освобождение и изменение входов исключают запуск остальных системных измерений в загрязнённом окне. Отдельные запуски сохраняются как самостоятельные исследования.

Перед полной квалификацией сохрани коды обязательных проверок в новых обычных файлах `resources.exit`, `lifecycle.exit`, `transports.exit` и `preflight.exit`. Файл транспорта требует штатной Go TUN с полезной передачей и принятых Rust-контролей. Lifecycle требует выполненных обязательных проверок освобождения, а ранее принятый PCAP сохраняет исходную привязку. Переменные `preflight_report` и аргументы полного запуска формируются по разделу полного checkpoint. Воспользуйся завершающими командами того раздела.

Отрицательный или отсутствующий обязательный код блокирует запуск, в том числе в составном shell-выражении. Преждевременные 16 групп хранятся отдельно. После завершения окна сверить фактическое восстановление таймеров и исходники. При новом отклонении сохрани его первичный результат и точное состояние активной попытки.


## Продолжение после 19eab22

На новом снимке сперва запусти короткий preflight тем же Linux Python, который запустит раннер. Сохрани stdout и stderr. Сверь версию, архитектуру, точный текст каждого звена и владельца конечного libpython через `dpkg-query -S` по фактическому имени из отчёта. Отдельно сохрани `dpkg-query -W python3.12 libpython3.12t64`. На 19eab22 текст промежуточного звена SONAME отсутствовал. Полный preflight остаётся обязательным.

```bash
snapshot=(--snapshot "$archive" "$manifest" "$commit" "$tree" "$archive_sha" "$manifest_sha")
"$quic_python" -B scripts/test-lab/review-controls/python-runtime-preflight.py \
    "${snapshot[@]}" >"$diagnostics/python-runtime.log" 2>"$diagnostics/python-runtime.stderr" ||
    exit 1
```

Используй принятое ограниченное окно, watchdog и ручное восстановление из домашнего архива 19eab22 после отдельного разрешения администратора. Оба таймера тогда вернулись в `active/enabled`. Следующие сроки срабатывания изменились. Сохраняй исходное и финальное состояния, повторно сверяй пакетные операции непосредственно перед запуском. Для аудита сравнивай точные имена и исполняемые файлы процессов, PID и start tick. Исключи собственный PID аудита. Выдели idle-помощник `unattended-upgrade-shutdown` отдельно от реального `apt`, `dpkg` или `unattended-upgrades`. Ожидающее задание или фактический рабочий процесс блокирует начало. Не прерывай пакетную операцию. Checkpoint остаётся решающим контролем неизменности.

После короткого Python preflight и проверки освобождения прежних ресурсов войди в подтверждённое стабильное окно. Выполни полный preflight без запуска сценариев. Для него нужны технически готовые инструменты Go/Rust, но результат Go Stop и Rust TCP в критерии не входит. В этом блоке Bash-массив `snapshot` должен быть определён предыдущей командой. `tools` и `output` бери из раздела полного checkpoint. `output` — ещё не существующий каталог будущей квалификации.

```bash
pcap_tcpdump=$(command -v tcpdump) || exit 1
pcap_tshark=$(command -v tshark) || exit 1
pcap_tcpdump=$(readlink -f -- "$pcap_tcpdump") || exit 1
pcap_tshark=$(readlink -f -- "$pcap_tshark") || exit 1
posix_shell=$(readlink -f -- /bin/sh) || exit 1
frozen=(--checkpoint-input "$archive" --checkpoint-input "$manifest"
        --checkpoint-input "$tools/go" --checkpoint-input "$tools/rust"
        --checkpoint-input "$pcap_tcpdump" --checkpoint-input "$pcap_tshark"
        --checkpoint-input "$posix_shell")
"$quic_python" -B scripts/test_runner.py --qualification-host --allow-lab-tun --allow-lab-pcap \
    "${snapshot[@]}" "${frozen[@]}" \
    --hev-jvm-builds "$hev_build" "$hev_build_sha" "$jvm_build" "$jvm_build_sha" \
    --output "$output" --checkpoint-preflight \
    >"$diagnostics/independent-preflight.json" 2>"$diagnostics/independent-preflight.stderr" ||
    exit 1
```

Используй прежние физические корни и окружение. Каждая целевая группа создаёт собственный checkpoint, включая допуск запуска. Для прямого QUIC нужен допуск к изолированному worker, который обозначается тем же флагом `--allow-lab-tun`. Прямому QUIC не требуется TUN-устройство.

Подключи определение `reconcile_target` из диагностического комплекта или выполни этот блок. Сырой код раннера сохраняется в прежнем `.exit`. Функция возвращает `0` для подтверждённого PASS, `1` для сохранённого FAIL при подтверждённой очистке, `2` при недостоверном завершении или ошибке допуска. Проверка читает закрытый checkpoint и повторно сверяет его доказательства штатным валидатором. Она не возобновляет попытку.

```bash
reconcile_target() (
    [[ $# == 1 ]] || exit 2
    check=$1
    case "$check" in
      CHECK-TEST-LAB-QUIC-DIRECT|CHECK-TEST-LAB-LWIP|CHECK-TEST-LAB-QUIC-HEV|CHECK-TEST-LAB-QUIC-LWIP|\
      CHECK-TEST-LAB-STABILITY|CHECK-TEST-LAB-GO-TUN|CHECK-TEST-LAB-STABILITY-GO|CHECK-TEST-LAB-QUIC-GO|\
      CHECK-TEST-LAB-STABILITY-RUST|CHECK-TEST-LAB-QUIC-RUST) ;;
      *) exit 2 ;;
    esac
    out="$diagnostics/$check"
    if [[ -e "$out" || -L "$out" || -e "$out.exit" || -L "$out.exit" ]]; then
        printf '%s\n' 'reconcile_target requires a new output directory and exit record' >&2
        exit 2
    fi
    rc=0
    "$quic_python" -B scripts/test_runner.py --only "$check" --allow-lab-tun \
        "${snapshot[@]}" "${frozen[@]}" --output "$out" || rc=$?
    printf '%s\n' "$rc" >"$out.exit" || exit 2
    "$quic_python" -B - "$out" "$check" "$rc" "${snapshot[3]}" "${snapshot[4]}" <<'PY' || exit 2
import sys
from pathlib import Path

sys.path.insert(0, "scripts")
from test_runner import checkpoint_control, checkpoint_restore, read

out, name, rc = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
for file in ("checkpoint.json", "summary.json"):
    checkpoint_control(out / file)
state = read(out / "checkpoint.json")
summary = read(out / "summary.json")
row, = (row for row in summary["checks"] if row["selected"] is True)
revision = summary["revision"]
if (state["active"] is not None or "activeOwner" in state
        or set(state["completed"]) != {name}
        or any(summary.get(key) for key in ("cleanupError", "inputError", "revisionError",
                                            "runnerError", "preparationError"))
        or not summary.get("finishedAt") or revision != summary.get("endRevision")
        or (revision["commit"], revision["tree"]) != tuple(sys.argv[4:])
        or summary.get("labPermissions") != {"isolatedPcapWorker": False, "isolatedTunWorker": True}
        or row["id"] != name or row["cleanup"] != "released"
        or summary["success"] is not (rc == 0)
        or (rc, row["status"], row["collection"]["status"])
        not in {(0, "passed", "complete"), (1, "failed", "incomplete")}):
    raise SystemExit("no sealed result with confirmed cleanup and current inputs")

# Only inspect a closed checkpoint. An active checkpoint could trigger recovery.
comparison = {**summary, "checks": [{**row, "status": "not_started"}]}
checkpoint_restore(out, state["identity"], comparison)
PY
    exit "$rc"
)
```

Вызывай функцию в условии и проверяй код явно. Для следующей независимой группы коды `0` и `1` допускают продолжение после проверки актуального допуска. Для группы, зависящей от PASS, допустим только `0`. Любой иной код прекращает последовательность системных работ.

```bash
for check in CHECK-TEST-LAB-QUIC-DIRECT CHECK-TEST-LAB-LWIP \
    CHECK-TEST-LAB-QUIC-HEV CHECK-TEST-LAB-QUIC-LWIP CHECK-TEST-LAB-STABILITY; do
    rc=0
    reconcile_target "$check" || rc=$?
    case "$rc" in
      0) ;;
      1) printf '%s\n' "$check: confirmed FAIL" ;;
      *) exit "$rc" ;;
    esac
done
```

Повторно сверяй состояние окна и аудит ресурсов перед отдельными сериями. Полный preflight и целевые checkpoint различаются выбором групп, поэтому их итоговые идентификаторы закономерно различаются. Для resume конкретной серии используй те же параметры, допуск и каталог. Заменённый допуск требует нового каталога. Сводка пяти отдельных результатов не образует полного checkpoint.

На 18edf15 длительная HEV остановилась по бюджету всего worker. Два прямых окна заняли 93,798811535 с, семь завершённых проб — 291,631136752 с. Осталось 34,570051713 с, тогда как самая короткая завершённая проба заняла 39,255398740 с. Время восьмой пробы неизвестно. В новом запуске предел HEV равен 776 с, Go и Rust — по 472 с. На окно приходится 60 с смешанного профиля и два резерва по 8 с на подготовку, переподключение и завершение. Ещё 16 с оставлены на общие операции worker. Сборка происходит до запуска worker и имеет отдельные пределы. Обычные группы идут первыми. Старый checkpoint 18edf15 сохраняется с активной попыткой и отсутствующей квитанцией, его возобновление запрещено. Финальный аудит старой VM сохраняется как отдельное наблюдение. Для новых серий нужны актуальные доказательства изоляции и освобождения, новые каталоги и собственные идентичности. Если текущее безопасное состояние подтвердить нельзя, системный запуск не выполняется.

При истечении бюджета проверь в первичном статусе WorkerTimeout. Аварийное ожидание ограничено 8 с. Ошибка проверки очистки или аварийного ожидания сохраняется отдельно в cleanupProblem. Наличие кода выхода worker помогает установить исход исполнения, но само по себе не подтверждает освобождение. Сохраняй активную попытку с частичными доказательствами до подтверждённого освобождения. Следующий сценарий при неизвестной очистке не запускай.

Если предварительный Gradle уже запускался и его освобождение неподтверждено, даже группу без Gradle раннер не запускает. Отсутствие инструмента, обычный неверный результат проверки и безопасно завершившийся тайм-аут сохраняют свои технические статусы. Сохрани отчёт preflight с первичной причиной. Если сборка остановлена при неизвестном состоянии дерева процессов, сохраняются каталоги прежних выходов и существующая Gradle-блокировка. Восстановление возможно после документированной проверки безопасного состояния. При неизвестной очистке процесса раннера checkpoint нельзя возобновлять по квитанции одного нижнего worker. Для нового допуска нужна исходная процедура проверки изоляции и ресурсов.

Для оригинала Go последовательно выполни функции `diagnose go startup`, `diagnose go tcp`, `diagnose go udp` и `diagnose go dns` из предыдущего раздела. Время стартового наблюдения лишь подтверждает наличие процесса. `*-transfer.json` связывает проверенную полезную передачу в обоих направлениях и проверку UDP-очередей до запроса Stop. При отказе Stop сохрани этот файл, `*-lifecycle.json`, журнал и квитанцию очистки. Штатный Stop остаётся критерием пригодности кандидата. `beforeStop`, `beforeForcedExit` и журнал инструментированного варианта позволяют отделить маски сигналов, регистрацию, получение сигнала, закрытие FD/LinkEndpoint и `stack.Wait()`. Выход после SIGKILL остаётся аварийным.

### Инструментированный Go Stop

На Bash задай `project`, проверенный `go_checkout` и новый `go_work` вне него. Используй уже заполненный `GOMODCACHE`, без изменения исходного кэша. При сбое сохрани причину. Метки stderr относятся к отдельному исследовательскому ELF.

```bash
set -euo pipefail
test "$(git -C "$go_checkout" rev-parse HEAD)" = 52a764bf9949f944c5fcc6dbf3ca0cd2b5b5cb84
test -z "$(git -C "$go_checkout" status --porcelain)"
mkdir "$go_work"
git -C "$go_checkout" archive HEAD >"$go_work/source.tar"
mkdir "$go_work/source"
tar -xf "$go_work/source.tar" -C "$go_work/source"
patch="$project/scripts/test-lab/review-controls/go-stop-stages.patch"
sha256sum "$patch" >"$go_work/patch.sha256"
git -C "$go_work/source" apply --check "$patch"
git -C "$go_work/source" apply "$patch"
(
    cd "$go_work/source"
    export GOENV=off GOTOOLCHAIN=local GOWORK=off GOPROXY=off GONOPROXY=none GOSUMDB=off GOVCS='*:off'
    export GOOS=linux GOARCH=amd64 CGO_ENABLED=0 GOMODCACHE GOCACHE="$go_work/build-cache"
    sha256sum go.mod go.sum >"$go_work/module-inputs.sha256"
    go mod verify
    go build -mod=readonly -trimpath -buildvcs=false -o "$go_work/go-stop" .
    go mod verify
    sha256sum -c "$go_work/module-inputs.sha256"
    go version -m "$go_work/go-stop"
) >"$go_work/build.log" 2>&1
sha256sum "$go_work/go-stop"
```

Для отдельного опыта добавь `--go-stop-executable "$go_work/go-stop" "$reviewed_elf_sha"` только к `--output` существующей команды `diagnose go`. Используй новый каталог и identity. В `--verify-cleanup` эту опцию не передавай. Сверь SHA ELF с журналом сборки и фактически связанный gVisor с принятыми исходными данными. Сопоставь первую пропущенную метку с двумя состояниями `/proc`. Если стартовая проба послала сигнал до `signal.registered`, полезный TCP/UDP/DNS и Stop после полученного ответа проверят иной момент доставки. Штатный результат оригинала сохраняется отдельно.

### Rust TCP без системного TUN

Собери пример `ipstack-fin.rs` в отдельной копии точного tun2proxy, с утверждённым lock и уже заполненным Cargo-кэшем. Он использует исходный закреплённый ipstack и пару AF_UNIX. Сохрани весь журнал, даже если исходный ipstack не выдерживает часть сценариев. Отсутствие зависимости при `--frozen` останавливает опыт. Для `rust_checkout`, `rust_work`, `lock` проверь commit, чистоту, SHA lock и ранее принятый аудит кэша. Используй текущие уже разрешённые для автономного Cargo параметры, включая `CARGO_HOME`.

```bash
set -euo pipefail
test "$(git -C "$rust_checkout" rev-parse HEAD)" = 0429101fb8243f80f53c3c7007fd7755eba543a9
test -z "$(git -C "$rust_checkout" status --porcelain)"
printf '%s  %s\n' 4baabc8993d7230dd4a633a4285fa2ec442770eea1c6a7d022544f33d356deff "$lock" |
    sha256sum -c -
mkdir "$rust_work"
git -C "$rust_checkout" archive HEAD >"$rust_work/source.tar"
mkdir "$rust_work/source"
tar -xf "$rust_work/source.tar" -C "$rust_work/source"
mkdir -p "$rust_work/source/examples"
cp -- "$lock" "$rust_work/source/Cargo.lock"
cp -- "$project/scripts/test-lab/review-controls/ipstack-fin.rs" "$rust_work/source/examples/adpi_fin.rs"
(
    cd "$rust_work/source"
    export CARGO_NET_OFFLINE=true CARGO_TARGET_DIR="$rust_work/build"
    cargo build --frozen --target x86_64-unknown-linux-gnu --no-default-features --example adpi_fin
) >"$rust_work/build.log" 2>&1
sha256sum "$rust_work/build/x86_64-unknown-linux-gnu/debug/examples/adpi_fin" >"$rust_work/elf.sha256"
rc=0
"$rust_work/build/x86_64-unknown-linux-gnu/debug/examples/adpi_fin" >"$rust_work/fin.log" 2>&1 || rc=$?
printf '%s\n' "$rc" >"$rust_work/fin.exit"
```

Сравни чистую передачу данных, отдельный FIN, обе формы payload+FIN, разрыв, повтор, FIN вне порядка, ACK, точные данные и ответ после half-close на нескольких длинах. Пример проверяет библиотечную границу. Для причинного вывода в системной серии нужны совпадающие потоки и SEQ/ACK, flags, размеры, направление и хеши от клиента через TUN, ipstack, SOCKS и фикстуру. Сохраняй исходный ELF и SHA каждого запуска. Запрошенный PI, значение TUNGETIFF и наблюдённый формат кадра учитывай отдельно. Сопоставь Rust `tcp` с `udp`, `dns`, `mixed` и Stop в принятом порядке, сохраняя изоляцию и очистку. Для stability и QUIC Go/Rust требуется пригодность соответствующего уже подтверждённого тракта. Итоговый LAB-HOST проходит штатный четырёхфайловый gate, когда выполнены его обязательные условия.


## Локализация двух системных отказов после 54c4114

Сохрани принятые QUIC-DIRECT, QUIC-HEV и QUIC-LWIP на исходной ревизии без повторного запуска. Длительная HEV в 54c4114 завершила учёт всех восьми попыток в пределах 776 с. Две исходные пробы дали DNS-тайм-аут, весь результат остаётся FAIL. Сценарий lwIP остановился на проверке ассоциаций до общего TCP/UDP профиля. Прежняя отдельно отклонённая подготовка остаётся остановленной.

После текущего разрешения, восстановления снимка, проверки входов и подтверждения очистки используй штатный целевой механизм из раздела «Продолжение после 19eab22». Для этой локализации замени список в цикле ровно на CHECK-TEST-LAB-LWIP CHECK-TEST-LAB-STABILITY. Сохрани отдельные каталоги и checkpoint. При неуспехе с подтверждённым завершением применяй приведённое там условие перехода. При неподтверждённой очистке, нарушении изоляции или запрете подготовки останови прогон. Не изменяй права, настройки и системные маршруты ради локализации.

Для lwIP сохрани association-failure.json, isolated-worker.log, запись очистки и статус сборки. Точное имя условия и ожидаемое/наблюдаемое значение покажут, проверять ли разбор синтетического пакета, TCP закрытие, UDP соответствие ассоциаций, наблюдение FD или завершение. Успешная первая семья сохраняется и при отказе второй. Для HEV сопоставь client-request-submitted, fixture-association-ready, fixture-request-read, fixture-reply-submitted и client-reply-verified по монотонным меткам внутри одной попытки. Отсутствие наблюдения показывает границу доступных данных. Успешный sendto лишь подтверждает локальную постановку ответа. Учитывай первичную ошибку, forcedExit и очистку раздельно. При отсутствии воспроизведения запиши результат новой попытки отдельно от прежнего FAIL. Go/Rust допускаются отдельно по своим техническим предпосылкам и независимо от этих двух направлений.


### Доказательства оставшихся серий

Начни с двух целевых групп LWIP и STABILITY после актуального разрешения, проверки источника, изоляции и освобождения прошлых попыток. Для каждой сохраняй свой каталог, checkpoint и первичные файлы, включая неуспешный исход и журнал очистки. Отсутствие итогового файла обозначай как неполное наблюдение. Отсутствие события можно утверждать только внутри подтверждённого окна наблюдения.

- LWIP. Сверь active operation и lastCompleted на первой непройденной проверке. Для EOF, пакета, ассоциации и FD сопоставь ожидаемое и наблюдаемое значения. При timeout без доступного результата сохраняй состояние unavailable и частичные результаты предыдущей семьи.
- STABILITY, STABILITY-GO, STABILITY-RUST. Сопоставь последний завершённый этап, отправленные и проверенные датаграммы, фазу смешанного TCP, переподключение, PID/Stop и квитанции. Используй DNS-наблюдения при отказе на DNS. Для Go сохраняй результаты обычной передачи отдельно от Stop и SIGKILL. Для Rust сохраняй фактические границы TCP и хеши прочитанного префикса, если их даёт текущая проверка. Исход библиотечного диагностического варианта не заменяет фактические измерения системного TCP.
- QUIC-GO и QUIC-RUST. При подтверждённой технической готовности сравни активную фазу приложения (handshake, префиксы, хвосты/EOF или завершение), состояние ассоциации, счётчики наблюдаемого relay и исход Stop. Квитанция очистки проверяется отдельно. Отсутствующий счётчик означает недоступные данные. Только полный прежний оракул даёт PASS.

Штатные длинные профили сохраняют бюджеты 776/472/472. Счётчики и диагностические снимки LAB не заменяют транспортные доказательства. Инструментированные Go/Rust не сравнивай по ресурсам со штатными бинарниками. После первого цикла переходи к Go/Rust по их собственным предпосылкам. Не повторяй принятые QUIC-DIRECT, QUIC-HEV и QUIC-LWIP без новой причины. Запрещённая подготовка и неизвестная очистка остаются поводом остановить конкретный запуск.


## Следующий связанный цикл транспортов после 9580746

После актуального допуска и подтверждения очистки сохраняй отдельные каталоги, идентичности и первичные файлы. У LWIP, QUIC-DIRECT, QUIC-HEV и QUIC-LWIP остаются принятые результаты. Для следующих вопросов выбирай только относящиеся к ним сценарии.

1. HEV. Новый STABILITY должен отличить задержку начала или конца совместного окна от интервала внутри него. Сохрани oracle из status.json, прямое плечо, журналы и нагрузку стенда. Сопоставь клиентские отправки, приём фикстурой и завершение клиента по одному индексу. При несрабатывании условия исход отдельной попытки сохраняется, а прежние DNS-тайм-ауты остаются необъяснёнными. Порог две секунды и бюджет 776 с сохранены.
2. Go. Вначале локализуй владельца, которого ждёт stack.Wait в закреплённой версии. В разрешённом лабораторном кэше сверь точный модуль и изучи его Wait и ожидаемые endpoint/dispatch lifecycle. Для отдельного инструментированного бинарника получи состояние ожидающих Go goroutine внутри известного окна Stop, пока действуют прежние пределы. Сопоставь с уже подтверждёнными сигналом, закрытием FD и LinkEndpoint, состоянием потоков и штатным или аварийным исходом. Как различающие условия используй чистый запуск без сессии и одну завершившую полезный TCP-обмен сессию. Диагностический бинарник и оригинал привязываются отдельно. Двенадцать подтверждённых коротких передач заново не сертифицируются. Первичное состояние конкретного ожидания и воспроизводимый контролируемый исход Stop нужны до полноценного STABILITY-GO. QUIC-GO остаётся отдельной проверкой UDP/QUIC и собственного Stop.
3. Rust. Начни с сопоставления известного исправного прямого плеча с прежней границей EOF. В узком диагностическом контроле сравни чтение ровно ожидаемых байтов при удержанном направлении записи и при исходном немедленном half-close. Для удержанного направления ответ даётся после точного чтения известного размера, а итоговый EOF проверяется отдельно после обмена. При прежнем режиме сохраняй неизменный оракул. Отмечай времена отправки последнего блока, запроса half-close, чтения, EOF, тайм-аута и начала cleanup. Отдельно запиши наблюдаемые байты до тайм-аута и после начала очистки. Пробу обеих семей считать положительной только при полном ожидаемом payload, требуемом EOF и подтверждённом освобождении. INSTRUMENTED и штатные результаты раздельны. При подтверждённой TCP-целостности запускай STABILITY-RUST. QUIC-RUST изучает отдельный UDP-тракт и свой Stop.
4. Прямой lwIP. Результат с двумя TCP и двумя/восемью UDP-ассоциациями сохраняется. Для сравнительного вывода о длительном владении предложи единый парный длинный профиль, поддерживаемый обоими путями, с повторными Start/Stop, теми же данными, задержкой, CPU/RSS/FD и относимой границей компонентов. Для сравнения с четырьмя TCP-потоками сначала нужна поддержка такой же нагрузки. Двухпоточный профиль с одинаковой нагрузкой у пары отвечает на более узкий вопрос. Нельзя считать короткий профиль или сравнение двух и четырёх потоков доказательством длительного ресурсного преимущества. Существующий лимит исследовательской фикстуры и штатные оракулы не меняются в текущем коммите.

Системная причина подтверждается только наблюдением, различающим гипотезы. Не объединяй результаты разных ревизий в один PASS и не сравнивай инструментированные варианты по стоимости с обычными. При неизвестной очистке останови зависимый запуск. Независимые допущенные направления продолжаются раздельно.

## Диагностический контур и последовательность оставшихся серий

Используй актуальный допуск, неизменные входы и изолированный лабораторный контур, описанные выше. Все команды используют проверенный снимок и новый каталог доказательств. Полную квалификацию по-прежнему запускают после обязательных условий. Новые исследовательские строки не входят в её каталог.

- Обычная серия. Смотри человекочитаемые отметки начала прямых контролей и проб, исходы и первую ошибку в isolated-worker.log. Родительский process.log и журналы кандидатов сохраняют stdout/stderr. Записи *-status.json и *-lifecycle.json связывают ошибку, численные наблюдения и исход. Для прямого контроля direct.json и direct-series.json пополняются после каждой прошедшей семьи. Отметка running после остановки означает незавершённое наблюдение. Отсутствие результата не является подтверждением отсутствия события. Начальная запись и последняя завершившаяся семья доступны даже до первого итогового результата кандидата.
- Диагностическая серия. JSONL и подробности кандидата включаются только в уже существующих диагностических режимах. До Stop сравни размер и хеш точных синтетических данных. Доступную диагностику, первичную ошибку, выход процесса и очистку учитывай отдельно. Если драйверный журнал достиг существующего предела 4 МиБ, lifecycle помечает предел. При аварийном завершении раньше заключительного снимка размер файла и последний сохранённый этап проверяются автономно. Отсутствие конечной отметки означает неполное наблюдение.
- Измерительная серия. Используй штатные группы без JSONL и Go stack dump. В рабочем цикле добавились лишь локальные поля фаз прямого контроля и отдельные записи на границах. Полные исходные ряды остаются в штатных успешных результатах. Отказ оракула сохраняет первый численный контрпример. Данные подробных диагностических режимов не сопоставляются с обычными по времени и ресурсам.

**HEV.** Запусти только CHECK-TEST-LAB-STABILITY в ранее приведённом блоке целевого допуска. Сопоставь первое нарушение, данные двух сторон, direct-series.json, ход DNS и подтверждённую очистку. Критерий прежний. При неполном наборе записей опирайся на указанные оракулом ряд, индекс и численный предел. Если прямой контроль отклонён до запуска кандидата, сохрани отдельный исход. Worker записывает directFailure в свою квитанцию только после повторной проверки изоляции и подтверждения границ FD, потоков и дочерних процессов. Родитель сверяет эту запись с первичным статусом, выходом worker и доказательствами завершения. Отсутствие такой квитанции оставляет попытку недостоверной. В диагностике TCP отдельно указаны число зарегистрированных потоков, сверенные запросы по каждому потоку и завершившиеся потоки с EOF и закрытием. Старый счётчик завершения соответствовал регистрации.

**Go.** Собери отдельный исследовательский ELF по разделу «Инструментированный Go Stop». После применения go-stop-stages.patch в новой копии и до команды Go дополнительно примени go-stop-wait-sample.patch через git apply --check и git apply. Зафиксируй SHA обоих патчей и ELF. В момент stack.Wait патч ждёт одну секунду до однократного снимка runtime.Stack размером не более 64 КиБ. Отметки sample и sample.end ограничивают доступное наблюдение. При заполнении буфера вывод прямо отмечает возможное усечение. Нормальный Stop снимает таймер. Этот снимок исследует владельца ожидания и может повлиять на задержку, поэтому используется отдельно от измерительной серии.

    diagnose go startup --go-stop-executable "$go_work/go-stop" "$reviewed_elf_sha"
    diagnose go tcp --go-stop-executable "$go_work/go-stop" "$reviewed_elf_sha"

Сравни чистую сессию без полезного обмена с одной завершившей обмен TCP. Стадия signal.registered обязательна для интерпретации раннего случая. Сопоставь ожидающий стек с конкретным местом в точной версии gVisor из проверенного кэша. При отсутствии читаемого снимка или незавершённой регистрации отнеси пробу к неполным. Штатный и аварийный Stop учитываются раздельно.

**Rust.** Используй существующую функцию diagnose с двумя независимыми результатами каждой семьи.

    diagnose rust tcp
    diagnose rust tcp-deferred-eof

В первом случае проверяется неизменный немедленный half-close. Во втором клиент оставляет запись открытой до проверки полного ответа, затем отдельно закрывает её и проверяет EOF. Фикстура проверяет полный запрос до ответа и EOF до Stop. Сохрани trace и lifecycle обеих попыток, точные SHA сборок и порядок событий. Изменение результата при отсрочке сужает границу, а причинность на уровне сегментов требует отдельного первичного наблюдения. При несовпадающей идентичности бинарников оцени влияние сборочных входов до сравнительного вывода.

**Продолжение.** После проверки собственных предпосылок подставь в существующий целевой блок по одной группе STABILITY-GO, STABILITY-RUST, QUIC-GO и QUIC-RUST. Штатные идентификаторы начинаются с CHECK-TEST-LAB-. Для QUIC сохраняй отдельно фазу потоков, наблюдаемые операции relay и исход Stop. Первая ошибка, неизвестная очистка и изменение входов интерпретируются по прежним правилам.

**Прямой lwIP.** Для отдельно согласованного вопроса о накоплении ресурсов после повторных Start/Stop используй четыре последовательные парные серии CHECK-TEST-LAB-LWIP, каждая с новым каталогом и собственным checkpoint. В блоке целевого допуска установи check=CHECK-TEST-LAB-LWIP и замени внешний цикл строкой:

    for round in 01 02 03 04; do

Назначь out="$diagnostics/lwip-repeat-$round" и сохрани весь блок проверки закрытого checkpoint. Сравнивай native, lwIP и обе версии HEV только внутри одинаковых семей и числа ассоциаций. Сохраняй медиану и разброс времени, парные исходы, начальные и конечные наблюдения FD, таймеры и результат очистки. Присутствие обеих семей и каждого сопоставимого окна обязательно. При отказе фиксируй неполную серию. Эта длительная серия коротких окон проверяет накопление и повторное владение. Непрерывную стабильность двух TCP-потоков она не устанавливает. Для вывода о непрерывной нагрузке нужен совместимый общий профиль и его независимый оракул. Принятый короткий результат остаётся самостоятельным. Повторять QUIC для этого вопроса не требуется.

**Подключение будущих синтетических проверок.** Регистрируй проверку как существующий unittest worker или штатный сценарий с собственным валидатором. Используй точную идентичность текущей попытки. Создавай фиксированный синтетический вход независимо от реализации, сохраняй наблюдаемый выход или его длину и хеш, отдельно проверяй оракул и очистку. Ограничивай счётчики и первый полезный контрпример. Автономный валидатор сверяет первичные файлы с манифестом и повторяет собственный оракул. При неполной упаковке проверяющий отличает отсутствующее наблюдение в статусе от отсутствующего обязательного файла архива. В существующих тестах роли входа, результата, заключения и наблюдаемости проверяются без доступа к реальным соединениям и без изменений checkpoint.

## Причинные контроли после 9fbd929

В новом допущенном окне используй существующие preflight, отдельные каталоги, привязку к проверенному снимку и квитанцию освобождения. Последовательно исполняй только направления, у которых подтверждены собственные предусловия. При неизвестной очистке останови зависимые работы. Исторические результаты сохраняй отдельно.

**Go.** В новом рабочем дереве подготовь два исследовательских ELF по инструкции Go Stop. Оба используют go-stop-stages.patch и go-stop-wait-sample.patch. Для второй копии до сборки дополнительно примени go-stop-order.patch через git apply --check и git apply. Сохрани SHA всех патчей, бинарников, журнал и build info. Новый вариант оставляет закрытие устройства после возврата stack.Wait. Сопоставь отпечатки кэшированных gVisor-файлов с домашним go-gvisor-wait-source.log и добавь к локальным материалам полные тела endpoint.Close, StopFD.Stop и StopFD.Close. Это проверит, достигает ли сигнал остановки ещё открытого stop FD. Для каждого ELF укажи свой каталог diagnostics и выполни:

    diagnose go startup --go-stop-executable "$go_elf" "$go_elf_sha"

Сравни получение SIGINT, возврат Wait до прежнего дедлайна, exit=0 и квитанцию освобождения. Только при различающем результате повтори одно эквивалентное TCP-плечо, затем решай следующий шаг. Код −9 учитывай как аварийный Stop. Одно изменение порядка не является готовым исправлением штатного кандидата.

**Rust.** Первый режим выполняется со штатной автономной сборкой. Второй заново сверяет первичные записи первой сборки и использует её ELF. Команды предполагают исходную функцию diagnose и один новый родительский каталог diagnostics.

    diagnose rust tcp
    rust_elf="$diagnostics/rust-tcp/candidate-build/tun2proxy-bin"
    rust_elf_sha=$(sha256sum "$rust_elf") || exit 1
    rust_elf_sha=$(printf '%s\n' "$rust_elf_sha" | cut -d ' ' -f 1) || exit 1
    diagnose rust tcp-deferred-eof --rust-diagnostic-build "$diagnostics/rust-tcp" "$rust_elf_sha"

Сверь отпечатки обоих запущенных ELF. Успех требует точных 130571 и 97291 байт, хешей и наблюдаемого EOF в обе стороны. Если эффект сохранится, проверяй соответствие последнего диапазона данных и FIN на каждом доступном плече. Отдельно различай вложенный EOF, первичный тайм-аут и событие, записанное после начала очистки. Пройдённый опыт с отложенным half-close не заменяет штатный опыт.

**HEV.** Запусти только штатный STABILITY. При сбое mixed-tcp-completion прочти mixedTcpProgress из lifecycle пробы. Сравни число проверенных ответов клиента, число принятых фикстурой запросов и фазу оставшегося потока. Наблюдения фиксируются до аварийной остановки. Полный UDP/DNS и частичный TCP остаются функционально разными результатами.

**Прямой lwIP.** Один новый согласованный запуск общего профиля LWIP проверяет повторяемость udp-idle-neighbor и новые пределы фактического интервала. Для отдельного вопроса непрерывности используй тот же host worker:

    out="$diagnostics/lwip-continuous"
    id=$("$quic_python" -B -c 'import json,uuid; print(json.dumps({k:uuid.uuid4().hex for k in ("experimentId","checkpointAttempt")}))') || exit 1
    rc=0
    "$quic_python" -B scripts/test-lab/lwip-direct.py --candidate lwip-continuous --identity "$id" \
        --output "$out" "${frozen[@]}" || rc=$?
    printf '%s\n' "$rc" >"$out.exit" || exit 1
    "$quic_python" -B scripts/test-lab/lwip-direct.py --candidate lwip-continuous --identity "$id" --verify-cleanup "$out" || exit 1
    "$quic_python" -B -c 'import json,sys; from pathlib import Path; sys.path.insert(0,"scripts"); from test_runner import checkpoint_owner_gone; sys.exit(not checkpoint_owner_gone(json.loads((Path(sys.argv[1])/"owner-cleanup.json").read_bytes())))' "$out" || exit 1
    if test "$rc" -eq 0; then
        "$quic_python" -B scripts/test-lab/lwip-direct.py --candidate lwip-continuous --identity "$id" --verify "$out" || exit 1
    fi

Каждое плечо держит открытыми две TCP и две UDP ассоциации в течение всех 256 шагов. В каждом шаге проверяются оба TCP-запроса, две пары UDP и оба ответа TCP. Проверяются точные векторы, непрерывность окна, четыре EOF, Stop и выпуск ресурсов. Сравнивай native, lwIP и обе версии HEV в одной семье и на одном профиле. У восьми последовательных окон отдельный общий предел 624 с. Это самостоятельная серия. Порог четырёхпоточных STABILITY и бюджеты 776/472/472 сохраняются. У непрерывного сравнения нет повторного Start/Stop внутри измеряемого окна.

STABILITY-GO, STABILITY-RUST, QUIC-GO и QUIC-RUST запускай раздельно по прежнему целевому механизму после подтверждения относящихся к ним полезной передачи и жизненного цикла. Результат одного профиля отдельной попытки не подменяет полноценную квалификацию.


## Уточнение после 040f498

В непрерывном профиле владелец сверяет закреплённые корни на границах окон по действующему механизму checkpoint. Передай тот же Bash-массив frozen с абсолютными путями, что для подготовленного стенда. Состав дополняется текущими скриптами и тремя фактически подготовленными драйверами. Не помещай рабочий каталог результатов в замороженный корень. Любое неизвестное состояние ресурсов, изоляции или входов прекращает переход. При доказанном освобождении отдельное функциональное нарушение сохраняет failure.json и release.json и позволяет пройти остальные окна. Первое содержит шаг, число законченных обменов и порядковые идентификаторы ассоциаций. Неполная серия остаётся FAIL. Сверка на границах опирается на согласованные замороженные входы и не устанавливает отсутствие промежуточных изменений, полностью отменённых до следующей границы.

У HEV ожидание завершения клиентского Future имеет собственные 8 с после окончания UDP и DNS. Недоступный результат к этому сроку сохраняет mixed_completion_wait_timeout и границы ожидания. Исключение из завершившегося Future сохраняет прежнюю причину. Отдельно действуют сетевые ожидания, 60 с проверки длительного окна и 776 с общего бюджета. Между кадрами отметка включает запланированную паузу и время выполнения планировщиком. Ни срок, ни оракулы не меняются.


## Квалификационная привязка Go после 54cf4c1

Штатные GO-TUN, STABILITY-GO и QUIC-GO собирают один и тот же вариант go-stop-order через существующий автономный builder. Вариант определяется закреплёнными Go-исходниками и тремя точными патчами из принятого опыта. Их порядок и производные исходники сверяются до сборки, производные исходники проверяются также после неё. Доказательство go-stop-variant.json входит в манифест сборки. Запуск связывает проверенный ELF с идентичностью реально запущенного файла. Для QUIC это поле executedBinary в result.json, а для GO-TUN и STABILITY-GO также в lifecycle.json. Сопоставляй каждый SHA в пределах одной попытки. Диагностический параметр --go-stop-executable остаётся отдельной возможностью старого опыта и не задаёт артефакт штатной группы. Первичные результаты прежней сборки остаются на прежней ревизии.

После актуального допуска используй обычный целевой блок с новым каталогом для каждой группы. Начни с CHECK-TEST-LAB-GO-TUN. Только при подтверждённой обычной передаче, штатном Stop и освобождении ресурсов продолжай соответствующие STABILITY-GO и QUIC-GO. Stop-патчи сохраняют ограниченные метки, использованные в доказанном опыте. Сравнение задержек Stop требует учёта этого инструментирования. Существующее сравнение 0/8 против 8/8 повторять не требуется.

Авторские half-open-close-client и half-open-close-server из закреплённого tun2proxy задают случаи закрытия записи клиентом и сервером по IPv4. Проектная обычная фикстура уже проверяет первый случай точными данными и EOF. Отложенный вариант даёт диагностическую границу, а не эквивалент авторского серверного случая. Для нового вопроса о серверной половине меняй только порядок закрытия в существующей фикстуре после согласования опыта. Используй те же эталоны, оба семейства, подтверждённый ELF и прежний контроль ресурсов. Авторские tests.py и iperf требуют другой среды и не заменяют эти проверки. История HEV и tun2proxy не меняет закрепления. 3000 мс в прямом lwIP остаются политикой исследовательского адаптера.

### Историческая проверка Rust TCP и текущий LAB-HOST

В домашнем цикле 9c5cb70 после отдельного допуска использована обычная TCP-фикстура в режиме `tcp-server-first-eof`. SOCKS-фикстура передаёт точный ответ и закрывает запись. Клиент проверяет все байты и EOF, отправляет точный запрос и закрывает запись. Фикстура проверяет запрос и EOF до Stop. Сохрани обе семьи, наблюдаемые границы, SHA реально запущенного ELF и штатные квитанции. Сохранённая сборка из исторической пары нужна для прямого сравнения. Проверь её действующим валидатором сборки и ожидаемым SHA из первичной квитанции. Новое сравнение с другим ELF требует отдельного обоснования; идентичность lock сама по себе её не устанавливает.

```sh
diagnose rust tcp-server-first-eof --rust-diagnostic-build "$approved_rust_build" "$approved_rust_sha256"
```

Функция diagnose и переменные допуска берутся из раздела «Различающие проверки и переход к LAB-HOST». Используй новый каталог. При отсутствии аутентифицированного ELF историческую пару оставь несопоставимой и зафиксируй границу. Клиентский и отложенный исторические режимы отдельно повторять не требуется. Положительный результат новой проверки сужает вопрос о направлении закрытия. Пользователь остановил активное исследование закреплённого варианта. RUST-TUN, STABILITY-RUST и QUIC-RUST остаются в каталоге для отдельно согласованных исследований. У RUST-TUN и STABILITY-RUST принятого PASS нет.

Для нового полного LAB-HOST нужны актуальный допуск, полный checkpoint preflight и четыре обязательных кода штатного gate. Используй тот же реестр и новый корень. Бюджеты worker для обязательных STABILITY HEV и Go составляют 776 и 472 с и не включают внешние сборки. Исторический исследовательский бюджет Rust остаётся 472 с. Непрерывный 624-секундный профиль принят в отдельном опыте и не входит в реестр полного запуска. Полный срок планируй вместе со сборками, непересекающимися окнами, проверками очистки и экспортом. Перед выпуском сверь условия «Стабильного окна измерений» и «Завершения работы с лабораторией». При истечении согласованного окна штатно останови работу и подтверди освобождение. Закрытые результаты и неподтверждённые попытки сохраняй отдельно. При прямом функциональном отказе LAB-DIRECT-CLEANUP-REV-001 по-прежнему требует фактического подтверждения очистки.

## Rust A/B · отдельное исследование обычного TCP

Пара A/B относится к LAB-RUST-AB-ADMISSION-REV-001. На a93479a допуск подтверждён для отдельной TCP-диагностики этой пары. Прямой контроль 4/4, A 0/4, B 4/4. Для следующих профилей действуют границы в конце раздела. A — историческая сборка с ipstack 295a85e, B — исследовательская с ecaa963. Оба используют tun2proxy 0429101f. Одобренные SHA двух lock и ELF определены в transport_upstream.py. Восстановление штатного переносимого комплекта сохраняет исторические upstream-входы. Отдельные исследовательские оригиналы, включая артефакты и полный комплект первичных записей, остаются в закрытом лабораторном хранилище. Статус «ELF наблюдался» из экспортированного отчёта сам по себе допуска не выдаёт.

Для каждого варианта каталог сборочного прогона содержит исходный candidate-build.log и каталог candidate-build с первоначальным status.json штатного формата, ELF, источниками, Cargo.lock, конфигурацией, графом, инвентарём registry и лицензий, командами и первичным stdout/stderr. Для B дополнительно нужен исходный файл effective-Cargo.toml, а в первичном status.json — его отпечаток effectiveManifest с полями size и sha256, зафиксированный во время сборки. Его ожидаемое содержимое отличается от исходного манифеста tun2proxy только ссылкой на ecaa963. Записи source.json подтверждают исходный tun2proxy и точное дерево ipstack. Если сборка выполнена другим способом и первичные записи отсутствуют, сохранить фактический статус и согласовать верифицируемую сборку. Не формировать исторические записи задним числом.

Для проверки прежних сборок запроси закрытые оригиналы A и B. Отдельно сверяй сохранённые ELF, исходные команды и файлы из перечня выше с того же прогона. Известные lock, отпечатки ELF и нормализованный граф описывают входы и записанные результаты, но не восстанавливают цепочку происхождения. Прежний build-B-final.sh не создаёт штатный status.json. Если первичная запись отсутствует, этот ELF сохраняется в истории с открытым допуском.

Для новой пары заранее восстанови отдельно утверждённые Git-объекты, проверенные Cargo.lock и готовые локальные кэши A и B. Укажи для каждого варианта собственные родительский каталог накопления доказательств, ipstack checkout и cache. Штатные пререквизиты сборки остаются обязательными. Ниже путь к обычному исходному checkout tun2proxy, ожидаемый SHA Cargo.lock из утверждённого источника и вариант передаются явно. Команда использует существующего владельца offline build и сохраняет действительную команду вызова в прежнем формате. Для A нужен стандартный путь с 295a85e. Для B дополнительный флаг ограничен точным ecaa963 и зафиксированным B lock.

```sh
python3 -B - "$build_run" "$checkout" "$ipstack_checkout" "$cargo_cache" "$lock" "$trusted_lock_sha" "$variant" <<'PY'
from pathlib import Path
import runpy
import sys

out, checkout, ipstack, cache, lock, lock_sha, variant = sys.argv[1:]
if variant not in ("A", "B"):
    raise SystemExit("expected Rust A/B variant")
root = Path.cwd()
lab = root / "scripts/test-lab"
output = Path(out).resolve()
output.mkdir()
checked = runpy.run_path(str(lab / "hev_tun.py"))["checked"]
command = [sys.executable, "-B", str(lab / "transport_upstream.py"), "rust",
           "--checkout", checkout, "--ipstack-checkout", ipstack, "--build-cache", cache,
           "--lock", lock, "--lock-sha256", lock_sha, "--lab-driver",
           "--output", str(output / "candidate-build")]
if variant == "B":
    command.append("--rust-ab-fixed")
checked(command, root, output / "candidate-build.log", timeout=1200)
PY
```

B подставляет только точную ссылку ipstack во временной копии манифеста. В исходном Git ничего не редактируется. Сборщик сохраняет effective-Cargo.toml, его отпечаток, исходные деревья, команды Cargo, проверенный инвентарь использованных crate-архивов, развёрнутых источников, lock, метаданные и ELF. Офлайн-требования, конфигурация Cargo и сверка файлов до и после сохраняются. Сохрани авторский dev lock и его метаданные отдельно от lock сборки ELF.

Перед независимым утверждением новой пары сравни фактические lock и графы двух сборок с нормализацией только ссылки ipstack, состав build-скриптов, версию инструмента и параметры целевого профиля. Вычисли SHA оригинальных status.json и ELF, проверь размер и сохрани ограничения. Разрешение на новую пару требует отдельно утверждённого набора отпечатков и его точечной замены в RUST_AB отдельной проверяемой ревизией. До этого штатный исследовательский валидатор намеренно отклоняет новые ELF, даже если исходный код и lock совпадают. Старые статусы доказательств не изменяются.

Для пересобранной пары на базе 89cdcbc ожидаемые SHA первичных status.json приведены ниже. Эти значения зафиксированы для отдельного утверждения пользователя. После утверждения соответствующий SHA передаётся как trusted_status_sha. Перед использованием валидатор сверяет фактические ELF и первичные файлы в закрытых каталогах лаборатории. Экспортированные копии документов с обезличиванием для этой проверки непригодны.

| Вариант | SHA-256 исходного status.json | Размер ELF, байт |
| --- | --- | ---: |
| A · ipstack 295a85e | 030197af0b27e95f1aa05f83b1cfe0960e56e28fa2a827c94c08abe16555a9b7 | 107184264 |
| B · ipstack ecaa963 | 4b2b5062ac0b0486cf8ac78f426426b9b597d4041f419c15bd53557c4063641f | 107416016 |

До запуска получить отдельно утверждённые SHA первичных status.json. Все проверки используют закрытые оригиналы. Идентификатор попытки задаётся отдельно для A и B и фиксируется до пуска вместе с ревизией снимка. Предварительная проверка читает доказательства и не запускает сценарий.

    python3 -B scripts/test-lab/hev_tun.py --check-rust-ab-build --candidate rust \
      --rust-ab-build "$variant" "$build_run" "$trusted_status_sha"

После действующего допуска изоляции и отдельного разрешения владельца лаборатории для каждой сборки применить существующий standalone TCP-сценарий с новым каталогом и своим JSON attempt_identity.

    python3 -B scripts/test-lab/hev_tun.py --output "$out" --candidate rust --diagnostic tcp \
      --identity "$attempt_identity" --rust-ab-build "$variant" "$build_run" "$trusted_status_sha"

После завершения повторить проверку первичных доказательств и подтверждённой очистки. Прежний протокол, нагрузка и тайм-ауты сохраняются. Следующий вариант допустим только после подтверждения безопасного состояния. Прямой положительный контроль сохраняется отдельным запуском действующей фикстуры. Проверка образа при запуске добавляет чтение ELF, поэтому ресурсные числа A/B TCP в этом режиме не сравниваются с обычными метриками кандидатов.

    python3 -B scripts/test-lab/hev_tun.py --verify-rust-ab "$out" --candidate rust --diagnostic tcp \
      --identity "$attempt_identity" --rust-ab-build "$variant" "$build_run" "$trusted_status_sha"

P2. ipstack-fin-author-test-A.patch переносит только авторскую регрессию с данными и FIN и её вспомогательный ACK-оракул из B под cfg(test). Применять к отдельному рабочему дереву A, проверенному по Git tree, в уже подготовленной офлайн Rust-среде. На B исходный тест выполняется без изменений. Для обеих сторон подходит точное имя stream::tcp::tests::data_segment_carrying_fin_keeps_its_payload. Сначала подтвердить наличие в списке, затем выполнить один точный тест Cargo с --frozen, сохранить dev lock и исход. Компиляция, отсутствие теста и отсутствие assertion FAIL учитываются по их фактическому исходу.

При 4/4 B с точными данными, EOF, штатным Stop и очисткой, а также сопоставимом A можно оценить эффект замены в этих границах. Последующие TCP/UDP/DNS и mixed IPv4/IPv6, QUIC, ресурсы и STABILITY остаются отдельным исследованием на одном проверенном варианте. Принятый итог LAB-HOST на 40 групп и решение по историческому A не изменяются этим протоколом.

### Остаточная сравнительная программа B

В отчётах учитывай последовательность первичных записей. В последней пробе A IPv6 раунда 2 fixture-future зафиксировал TimeoutError и 130540 байт, tcpTerminal имел значение unconfirmed. Эта запись на 0,694271 мс раньше клиентского тайм-аута. В трёх остальных пробах ранний EOF зафиксирован после клиентского тайм-аута. Выводы об исходах A и B сохраняются. Причинность для всех прежних отказов и вклад каждого исправления отдельно остаются неизвестными.

Для B дальше применимы критерии существующих RUST-TUN, STABILITY-RUST и QUIC-RUST. RUST-TUN даёт общую полезную передачу, UDP/DNS, короткое смешанное окно и выход с подтверждением очистки по IPv4/IPv6. После принятого короткого профиля длительный сохраняет 256 TCP-обменов на каждый из четырёх потоков, 768 UDP-датаграмм, направленную паузу, DNS, новое подключение и ресурсные снимки. QUIC остаётся самостоятельным исследованием с четырьмя потоками в каждом семействе. Нужны те же оракулы, ресурсы, тайм-ауты и жизненный цикл, что в каталоге и TEST_PLAN.

Штатный каталог строит закреплённый вариант. Отдельный `--rust-b-build` использует утверждённые оригиналы B из закрытой лаборатории. Команда проверяет первичные входы и исполняемый образ до запуска, затем связывает staged и фактический ELF с каждым испытанием. Автономный replay сверяет тот же оригинал, профиль, идентичность попытки, оракул и квитанции очистки. Исходный протокол A/B TCP и 40 групп LAB-HOST сохраняются.

Для каждого опыта укажи новый каталог `out` и новый JSON `attempt_identity` с `commit`, `runId`, `attempt`, `experimentId` и `checkpointAttempt`. Сверь исходники с аутентифицированным снимком. Проверь оригинальный B через `--check-rust-ab-build` с указанным выше SHA, допуск лаборатории, изоляцию и ресурсы. `ADPI_RUST_DIAGNOSTIC` оставь выключенным. Команды для разрешённого системного этапа приведены ниже. Между опытами проверь освобождение ресурсов текущей попытки.

    python3 -B scripts/test-lab/hev_tun.py --output "$out" --candidate rust --series \
      --identity "$attempt_identity" --rust-b-build "$build_run"

Для длительного опыта используй новый каталог и попытку, добавь `--long`. Бюджеты worker для этих профилей составляют 240 и 472 секунды соответственно. Замена `--output` на `--verify` повторно проверяет принятый результат. При отказе проверяй квитанции отдельно через `--verify-cleanup` с теми же `--series` и при необходимости `--long`, без `--rust-b-build`.

QUIC требует штатных aioquic/OpenSSL и собственного допуска. Прямой контроль сравнивай в той же измерительной среде. Бюджет worker составляет 120 секунд.

    python3 -B scripts/test-lab/quic-tun.py --output "$out" --candidate rust \
      --identity "$attempt_identity" --rust-b-build "$build_run"

Для QUIC аналогично замени `--output` на `--verify` для положительного результата. При отказе используй `--verify-cleanup` без `--rust-b-build`. Протоколы не продолжаются после неподтверждённой очистки. Хеширование фактического образа выполняется для каждой семьи и пробы. Его цена входит в часть общих хостовых окон и должна учитываться при сравнении: полезные интервалы и общие интервалы оценивай раздельно.

Однократные RSS/FD/потоки и время TCP-диагностики сохраняй как диагностические наблюдения. Для сравнения ресурсов нужны те же фазы, настройка, нагрузка и методика измерения, что у сравниваемого Linux-эталона. Измерения Android и лицензионный аудит образуют отдельные рубежи. Не повторяй принятое сравнение A/B для подтверждения уже доказанного короткого TCP.
