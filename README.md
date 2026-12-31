# adaptive-dpi

Экспериментальное Android-приложение с локальным VPN-транспортом на основе `VpnService`, HEV/lwIP и релея TCP/UDP. При запуске Android запрашивает согласие на VPN, если оно ещё не выдано. Root и внешний VPN-сервер не требуются. Автоматический анализ блокировок и обход DPI запланированы. [Архитектура](docs/ARCHITECTURE.md) · [Движок анализа](docs/ENGINE.md)

## Что можно проверить

- **«Запустить проверочный сеанс»** занимает системный слот VPN и создаёт TUN без маршрутов и DNS-серверов.
- **«Запустить экспериментальный транспорт»** направляет через TUN только трафик самого приложения к заданному частному IPv4-адресу стенда. IPv6 для самого приложения в этом режиме блокируется.
- **«Трафик приложения»** направляет TCP, UDP и DNS по IPv4 одного выбранного установленного пакета через локальный транспорт. Режиму нужна физическая сеть с IPv4 и IPv4 DNS. На время сеанса IPv6 выбранного пакета блокируется. При потере или смене физической сети сеанс останавливается.

Сеанс останавливается с главного экрана или из уведомления VPN. На Android 13 и новее для показа уведомления в шторке нужно разрешение системы. На экране «Диагностика» доступны состояние сеанса, журнал и экспорт отчёта. [Тракт и результаты проверок](docs/TRANSPORT.md#подтверждённые-результаты) · [Проверка на устройстве](docs/ANDROID_PHYSICAL_TESTING_RU.md)

Исходники для сборки находятся в ветке `main`. Результаты тестов на эмуляторе и телефоне относятся к конкретным сборкам. [Текущие этапы и открытые проверки](docs/ROADMAP.md#сейчас) · [Преемственность проекта](docs/MIGRATION.md)

Подэтап 1B принят локально на восстановленной контрольной ревизии. Границы квалификации и отложенные проверки приведены в [разделе локальной приёмки](docs/ROADMAP.md#локальная-приёмка-1b). Устройства, сети и ресурсы в отчётах обозначаются обезличенными тестовыми профилями с указанием объёма подтверждённой совместимости.

## Сборка из исходников

Понадобятся JDK 17, Git, Python 3.10+, Android SDK с Platform 36 и Build Tools 35.0.0 и NDK `28.2.13676358`. Установите компоненты через Android Studio SDK Manager или `sdkmanager`, примите лицензии SDK. При запуске из терминала укажите `JAVA_HOME` на JDK 17 и `ANDROID_HOME` на каталог SDK. Android Studio может сама записать путь SDK в локальный `local.properties`.

Клонируйте [репозиторий проекта](https://github.com/deadarhimag/adaptive-dpi) и выполняйте команды из его корня. На Windows выберите путь без кириллицы. `prepare-hev.py` получает закреплённые исходники HEV и его подмодулей и подготавливает файлы для NDK. Для первой подготовки понадобится доступ к GitHub.

Проект фиксирует Gradle 8.13 через Wrapper с SHA-256, Android Gradle Plugin 8.13.2, Kotlin и Compose Compiler 2.3.21, Compose BOM 2024.06.00. Gradle загружается через Wrapper. Приложение рассчитано на Android 10 и новее (`minSdk = 29`), `compileSdk` и `targetSdk` равны 36, поддерживаемые ABI — `arm64-v8a` и `x86_64`. [Совместимость AGP](https://developer.android.com/build/releases/agp-8-13-0-release-notes) · [Совместимость Kotlin](https://kotlinlang.org/docs/gradle-configure-project.html) · [Соответствие версий Compose BOM](https://developer.android.com/develop/ui/compose/bom/bom-mapping)

На Windows запустите Gradle Wrapper из корня репозитория.

```powershell
python scripts/prepare-hev.py
.\gradlew.bat testDebugUnitTest :engine:test
.\gradlew.bat :app:assembleDebug
```

На Linux и macOS сделайте Wrapper исполняемым перед запуском.

```sh
python3 scripts/prepare-hev.py
chmod +x ./gradlew
./gradlew testDebugUnitTest :engine:test
./gradlew :app:assembleDebug
```

Debug APK появится в `app/build/outputs/apk/debug/app-debug.apk`. Отчёт о тестах состояний VPN находится в `vpn/build/reports/tests/testDebugUnitTest/index.html`.

## Сборка в GitHub Actions

Процесс [«Сборка Android»](.github/workflows/android-build.yml) запускается при push в `main` и при pull request с подходящими изменениями, а также вручную через **Run workflow**. Изменение только Markdown запускает сборку, если затронута инструкция проверки на телефоне. После успешного запуска откройте **Actions → Сборка Android → нужный запуск → Artifacts**. [Скачивание артефактов в GitHub](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

- `adaptive-dpi-android-debug-<SHA из 12 знаков>-<запуск>.<попытка>` содержит подписанные `app-debug.apk` и `app-debug-androidTest.apk`, сведения о сборке и комплект проверки на телефоне. В приложении коммит, номер сборки и код версии показаны в **Настройки → О приложении**. [Инструкция для DEVICE-ANDROID-A](docs/ANDROID_PHYSICAL_TESTING_RU.md)
- `adaptive-dpi-android-release-unsigned-<SHA из 12 знаков>-<запуск>.<попытка>` содержит `app-release-unsigned.apk` и `build-info.json`. APK в этом артефакте требует подписи для установки. Публичный выпуск предусмотрен отдельным этапом. [Дорожная карта выпуска](docs/ROADMAP.md#57-выпуск)

Для обновления поверх установленной версии Android требует совпадения пакета и сертификата подписи. Сравните поле «certificate SHA-256 digest» из сведений о новой сборке с результатом `apksigner verify --print-certs` для установленного APK. Путь к установленному файлу можно получить командой `adb shell pm path org.adaptivedpi.android` и скопировать `base.apk` командой `adb pull`. Это не затрагивает данные приложения. [Правила обновления Android](https://developer.android.com/google/play/app-updates)

### Однократная настройка подписи CI debug

Создайте отдельный ключ только для CI debug. На Windows запустите команду из PowerShell с JDK в `PATH`. Введите два собственных пароля в приглашениях `keytool`. Сохраните keystore и пароли в своём защищённом хранилище для последующих обновлений.

```powershell
$ciKeystore = Join-Path $env:USERPROFILE 'adaptive-dpi-ci-debug.jks'
keytool -genkeypair -storetype JKS -keystore $ciKeystore -alias adaptive-dpi-ci-debug -keyalg RSA -keysize 3072 -validity 10000 -dname 'CN=adaptive-dpi-android CI Debug'
```

В GitHub откройте **Settings → Secrets and variables → Actions → Secrets**. Создайте `ANDROID_CI_DEBUG_STORE_PASSWORD` и `ANDROID_CI_DEBUG_KEY_PASSWORD` с паролями хранилища и ключа. Чтобы загрузить `ANDROID_CI_DEBUG_KEYSTORE_BASE64` без вывода секретного значения в терминал, используйте авторизованный [GitHub CLI](https://cli.github.com/):

```powershell
[Convert]::ToBase64String([IO.File]::ReadAllBytes($ciKeystore)) | gh secret set ANDROID_CI_DEBUG_KEYSTORE_BASE64 --repo deadarhimag/adaptive-dpi
keytool -list -v -storetype JKS -keystore $ciKeystore -alias adaptive-dpi-ci-debug
```

Во вкладке **Variables** создайте `ANDROID_CI_DEBUG_CERT_SHA256` со значением строки SHA-256 сертификата из `keytool` (двоеточия и любой регистр допустимы). Workflow проверяет оба пароля и отпечаток до сборки, а затем сверяет подпись готового APK. Для pull request из форка workflow завершает работу до сборки с сообщением о недоступности ключа. Локальная Debug-сборка использует стандартный debug-ключ. [Настройка GitHub Actions Secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets) · [Подпись Android-приложений](https://developer.android.com/studio/publish/app-signing)

Для CI Debug `versionCode` равен `111 + GITHUB_RUN_NUMBER` в `android-build.yml` репозитория `deadarhimag/adaptive-dpi`. Код 111 подтверждён для подписанного Debug APK из прежнего CI 48068550909. Первый запуск даёт 112. Повторная попытка сохраняет номер запуска и код, а следующий запуск увеличивает код на единицу. Сборка отклоняется при коде выше 2 100 000 000. Локальные APK и CI Release сохраняют код версии 25. Перед первой поставкой и при переносе сборки в другой workflow или репозиторий заново сверяйте коды ранее выданных APK. Сверьте код версии в метаданных двух последовательных APK или по `build-info.txt`. Подпись проверьте отдельно командой `apksigner verify --print-certs`. Для обновления нужны тот же пакет, совместимый сертификат и код версии без понижения. [Номера запусков GitHub Actions](https://docs.github.com/en/actions/reference/workflows-and-actions/variables) · [Версии Android-приложения](https://developer.android.com/studio/publish/versioning)

## Модули

- `app` — экраны, состояние интерфейса, экспорт диагностики.
- `designsystem` — общая тема и компоненты интерфейса.
- `vpn` — Android-адаптеры: `VpnService`, согласие, уведомление, наблюдение за сетью, политика сокетов, нативная часть (HEV, JNI), диагностика.
- `engine` — платформенно-независимый тракт: локальный релей SOCKS5 и исходящий TCP/UDP-транспорт. [Транспорт](docs/TRANSPORT.md)

Отдельный модуль `analysis` предусмотрен [проектом движка](docs/ENGINE.md).

## Документация

- [Архитектура](docs/ARCHITECTURE.md) — цель, модули, поток трафика, граница Kotlin и C, инварианты.
- [Транспорт](docs/TRANSPORT.md) — реализованный тракт, жизненный цикл VPN, диагностика, подтверждённые результаты.
- [Движок анализа](docs/ENGINE.md) — датчики, диагноз, анализ вариантов, синтез меры, слежение за изменениями, очередь.
- [Операции](docs/OPERATIONS.md) — каталог операций обхода и их возможность без root.
- [Доменная фильтрация](docs/DOMAIN_FILTERING.md) — план правил, мирового каталога, локального хранения и обновлений.
- [Тестирование](docs/TESTING.md) — уровни проверки, DPI-стенд, критерии приёмки.
- [Перенос Android CI](tools/android-ci-portable/README.md) — подготовка хоста и ВМ, сравнение окружений и быстрые проверки без эмулятора.
- [Дорожная карта](docs/ROADMAP.md) — этапы и критерии приёмки.
- [Лицензии](docs/DEPENDENCIES_AND_LICENSES.md) — сторонние компоненты.
- [Проверка на физическом Android](docs/ANDROID_PHYSICAL_TESTING_RU.md) — пошаговая инструкция.
