# adaptive-dpi

Интегрированная база проекта — `main`.
[Преемственность проекта](docs/MIGRATION.md) описывает происхождение
ревизий и доказательств.

Статусы этапов и границы подтверждения описаны в разделе
[«Сейчас» дорожной карты](docs/ROADMAP.md#сейчас).
Для конкретной задачи используйте точный SHA из задания или отчёта
ревью и сверяйте статус по дорожной карте соответствующей ревизии.

Наличие рабочей ветки само по себе не подтверждает приёмку или разрешение работ.

Android-приложение для автоматического обхода DPI без root и без внешнего сервера. Приложение само замечает, что ресурс недоступен, выясняет механизм блокировки, синтезирует меру обхода под этот ресурс и проверяет её по полученному содержимому. Как это устроено - [архитектура](docs/ARCHITECTURE.md) и [движок анализа](docs/ENGINE.md).

**Текущее состояние:** реализован и проверен на эмуляторе Android 14 транспорт (VPN → HEV/lwIP → локальный релей → защищённые сокеты) и режим одного приложения. Сам обход DPI ещё не реализован. План - [дорожная карта](docs/ROADMAP.md).

Этап 1 готовит универсальную транспортную платформу, включая Fast Path для исправных потоков, сетевые контракты и независимую локальную доменную фильтрацию. Целевая архитектура и фильтрация запланированы. [Архитектура](docs/ARCHITECTURE.md#fast-path) · [Подэтапы](docs/ROADMAP.md#этап-1-универсальная-транспортная-платформа).

Кнопка «Запустить проверочный сеанс» использует TUN без маршрутов или DNS-серверов. Эксперимент со стендом захватывает один частный IPv4-адрес для самого приложения. Отдельный ручной режим «Трафик приложения» захватывает IPv4 выбранного установленного пакета, например Chrome, и блокирует IPv6 для этого пакета. Сеанс можно остановить с главного экрана и из уведомления. На Android 13 и новее для отображения уведомления в шторке требуется разрешение системы. [Проверка экспериментального тракта и Chrome на DEVICE-ANDROID-A](docs/ANDROID_PHYSICAL_TESTING_RU.md)

## Сборка на компьютере №2

Понадобятся JDK 17, Git, Python 3.10+, Android SDK с Platform 36 и Build Tools 35.0.0 и NDK `28.2.13676358`. Установите компоненты через Android Studio SDK Manager или `sdkmanager`, примите лицензии SDK. При запуске из терминала укажите `JAVA_HOME` на JDK 17 и `ANDROID_HOME` на каталог SDK. Android Studio может сама записать путь SDK в локальный `local.properties`.

На Windows разместите рабочую копию в пути без кириллицы, например `PROJECT-DIR`. AGP проверяет путь до начала сборки.

Проект фиксирует Gradle 8.13 через Wrapper с SHA-256, Android Gradle Plugin 8.13.2, Kotlin и Compose Compiler 2.3.21, Compose BOM 2024.06.00. Эта версия BOM включает Compose UI 1.6.8 и позволяет собрать этап 1 без нативной библиотеки Graphics-Path. Устанавливать Gradle отдельно не требуется. Минимальная версия Android — API 29, версия компиляции и целевая версия — API 36. [Совместимость AGP](https://developer.android.com/build/releases/agp-8-13-0-release-notes) · [Совместимость Kotlin](https://kotlinlang.org/docs/gradle-configure-project.html) · [Состав Compose BOM](https://dl.google.com/dl/android/maven2/androidx/compose/compose-bom/2024.06.00/compose-bom-2024.06.00.pom)

На Windows запустите Gradle Wrapper из корня репозитория.

```powershell
python scripts/prepare-hev.py
.\gradlew.bat testDebugUnitTest :engine:test
.\gradlew.bat assembleDebug
```

На Linux и macOS сначала установите право на запуск скрипта.

```sh
python3 scripts/prepare-hev.py
chmod +x ./gradlew
./gradlew testDebugUnitTest :engine:test
./gradlew assembleDebug
```

Debug APK появится в `app/build/outputs/apk/debug/app-debug.apk`. Отчёт о тестах состояний VPN находится в `vpn/build/reports/tests/testDebugUnitTest/index.html`.

## Сборка в GitHub Actions

Workflow [«Сборка Android»](.github/workflows/android-build.yml) запускается при push в `main`, при pull request и вручную через **Run workflow**. После успешных тестов и сборки откройте в репозитории **Actions → Сборка Android → нужный запуск → Artifacts**. В архиве `adaptive-dpi-android-debug-<коммит>-<запуск>.<попытка>` лежат `app-debug.apk`, `app-debug-androidTest.apk`, сведения о сборке и скрипт тестирования DEVICE-ANDROID-A. На телефоне проверьте коммит и номер в **Настройки → О приложении**. [Инструкция для DEVICE-ANDROID-A](docs/ANDROID_PHYSICAL_TESTING_RU.md) · [Скачивание артефактов в GitHub](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)

Для обновления поверх установленной версии Android требует тот же пакет, совместимую подпись и код версии без понижения. Сравните поле «certificate SHA-256 digest» из сведений о новой сборке с результатом `apksigner verify --print-certs` для установленного APK. Путь к установленному файлу можно получить командой `adb shell pm path org.adaptivedpi.android` и скопировать `base.apk` командой `adb pull`. Это не затрагивает данные приложения. [Правила обновления Android](https://developer.android.com/google/play/app-updates)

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

Во вкладке **Variables** создайте `ANDROID_CI_DEBUG_CERT_SHA256` со значением строки SHA-256 сертификата из `keytool` (двоеточия и любой регистр допустимы). Workflow проверяет оба пароля и отпечаток до сборки, а затем сверяет подпись готового APK. Сборки pull request из форка завершаются с явным сообщением о недоступности подписи. Локальный Gradle продолжает использовать стандартный debug-ключ. [Настройка GitHub Actions Secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets) · [Подпись Android-приложений](https://developer.android.com/studio/publish/app-signing)

Для CI Debug `versionCode` равен `111 + GITHUB_RUN_NUMBER` в `android-build.yml` репозитория `deadarhimag/adaptive-dpi`. Код 111 подтверждён для подписанного Debug APK из прежнего CI 48068550909. Первый запуск даёт 112. Повторная попытка сохраняет номер запуска и код, а следующий запуск увеличивает код на единицу. Сборка отклоняется при коде выше 2 100 000 000. Локальные APK и CI Release сохраняют код версии 25. Перед первой поставкой и при переносе сборки в другой workflow или репозиторий заново сверяйте коды ранее выданных APK. Сверьте код версии в метаданных двух последовательных APK или по `build-info.txt`. Подпись проверьте отдельно командой `apksigner verify --print-certs`. Для обновления нужны тот же пакет, совместимый сертификат и код версии без понижения. [Номера запусков GitHub Actions](https://docs.github.com/en/actions/reference/workflows-and-actions/variables) · [Версии Android-приложения](https://developer.android.com/studio/publish/versioning)

## Переход с CI Debug на Release

У сборок CI Debug 118, 122 и 127 один идентификатор `org.adaptivedpi.android` и видимая версия `0.1.1`. Неподписанный `app-release-unsigned.apk` из CI 16.1 имеет тот же идентификатор и код 25. Этот артефакт предназначен для проверки сборки. Код 25 ниже всех трёх кодов CI Debug, поэтому даже совместимая подпись не позволит обновиться этим APK. [Артефакт CI 16.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/artifacts/17907207134)

1. В установленной сборке откройте **Настройки → О приложении** и запишите код версии и коммит. Если нужны диагностические отчёты, сохраните их через **Диагностика → Экспортировать диагностику** в выбранную папку вне приложения и убедитесь, что файл открывается. TXT содержит диагностический отчёт. Восстановление настроек, журналов и других данных из него не предусмотрено как путь перехода.
2. Дождитесь подписанного APK из официального выпуска проекта с опубликованной контрольной суммой SHA-256 и описанием перехода с вашей CI Debug. Возьмите код версии, SHA-256 файла и отпечаток сертификата из метаданных именно этого выпуска. Сверьте SHA-256 файла и выполните `apksigner verify --print-certs <путь-к-Release.apk>`. Сравните полученный отпечаток с указанным в метаданных и с проверенным отпечатком установленного APK, полученным способом из раздела «Сборка в GitHub Actions» выше. Для обновления поверх CI Debug нужны тот же `applicationId`, код не ниже установленного и совпадающие сертификаты либо подтверждённая совместимая ротация подписи. Если не можете подтвердить эти условия, передайте сопровождающему код версии и коммит из **О приложении** и дождитесь подтверждения. [Правила обновления Android](https://developer.android.com/google/play/app-updates#how-android-handles-app-updates) · [Проверка подписи APK](https://developer.android.com/tools/apksigner#usage)
3. Когда выпуск подтверждает этот путь и все сверки прошли, откройте подписанный APK и подтвердите **обновление**. После запуска сверьте код версии в **О приложении** и проверьте важные настройки. Остановитесь при неподтверждённой подписи или контрольной сумме, меньшем коде, другом идентификаторе пакета либо если Android отклоняет обновление или вместо него предлагает удалить приложение. Сохраните текущую установку до опубликованной инструкции для вашего случая.

Сборка с отдельным `applicationId` может установиться рядом. Она получит собственные данные, автоматического переноса из CI Debug не будет. В физической проверке CI Debug 118 → 122 подтверждены обновление, запуск приложения и побайтное сохранение одного файла настроек. Переход на подписанный Release и сохранность остальных данных требуют отдельной проверки. [План выпуска](docs/ROADMAP.md#57-выпуск)

## Модули

- `app` — экраны, состояние интерфейса, экспорт диагностики.
- `designsystem` — общая тема и компоненты интерфейса.
- `vpn` — Android-адаптеры: `VpnService`, согласие, уведомление, наблюдение за сетью, политика сокетов, нативная часть (HEV, JNI), диагностика.
- `engine` — платформенно-независимый тракт: локальный релей SOCKS5 и исходящий TCP/UDP-транспорт. [Транспорт](docs/TRANSPORT.md)
- `analysis` — движок анализа (планируется). [Движок](docs/ENGINE.md)

## Документация

- [Архитектура](docs/ARCHITECTURE.md) — цель, модули, поток трафика, граница Kotlin и C, инварианты.
- [Транспорт](docs/TRANSPORT.md) — реализованный тракт, жизненный цикл VPN, диагностика, подтверждённые результаты.
- [Движок анализа](docs/ENGINE.md) — датчики, диагноз, анализ вариантов, синтез меры, слежение за изменениями, очередь.
- [Операции](docs/OPERATIONS.md) — каталог операций обхода и их возможность без root.
- [Доменная фильтрация](docs/DOMAIN_FILTERING.md) — план правил, мирового каталога, локального хранения и обновлений.
- [Тестирование](docs/TESTING.md) — уровни проверки, DPI-стенд, критерии приёмки.
- [Дорожная карта](docs/ROADMAP.md) — этапы, задачи, что удаляется из кода.
- [Лицензии](docs/DEPENDENCIES_AND_LICENSES.md) — сторонние компоненты.
- [Проверка на DEVICE-ANDROID-A](docs/ANDROID_PHYSICAL_TESTING_RU.md) — пошаговая инструкция.
