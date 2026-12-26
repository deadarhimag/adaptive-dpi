# Кандидаты для сетевого движка и лицензии

Проверено 21 ноября 2026 года по исходным репозиториям, документации и текстам лицензий указанных ревизий. Это предварительный обзор для выбора прототипа. Лицензия проекта - **MIT** (решение пользователя, 24 ноября 2026; корневой [LICENSE](../LICENSE)). Условия для каждого компонента зависят от состава конкретной сборки и проверки всех включённых материалов.

## Сравнение

| Кандидат и ревизия | Подтверждено в первоисточнике | Ограничения интеграции |
| --- | --- | --- |
| **romanvht/ByeByeDPI**, `ee87264e3bab779d3c23e41e11c45d5f8189faec` | Android-приложение использует локальный ByeDPI и tun2socks. Исходники показывают конфигурацию адресов и маршрутов TUN и Android-списков приложений. В проекте два отдельных Git-подмодуля. Корневой текст лицензии — GNU GPL версии 3. Формулировка «или более поздняя версия» для кода отдельно не подтверждена, поэтому на такое разрешение не опираемся. [README](https://github.com/romanvht/ByeByeDPI/blob/ee87264e3bab779d3c23e41e11c45d5f8189faec/README.md) · [Сервис](https://github.com/romanvht/ByeByeDPI/blob/ee87264e3bab779d3c23e41e11c45d5f8189faec/app/src/main/java/io/github/romanvht/byedpi/services/ByeDpiVpnService.kt) · [Подмодули](https://github.com/romanvht/ByeByeDPI/blob/ee87264e3bab779d3c23e41e11c45d5f8189faec/.gitmodules) · [LICENSE](https://github.com/romanvht/ByeByeDPI/blob/ee87264e3bab779d3c23e41e11c45d5f8189faec/LICENSE) | Используем как архитектурный ориентир. Заимствование обвязки потребовало бы оценки GPL для совмещённой работы и соответствующего исходного кода при распространении. Android JNI из этого репозитория проверяется по условиям этого репозитория. Лицензии подмодулей определяются их собственными ревизиями. |
| **hufrea/byedpi**, `e2684772fbda45f2ff4fc220922a010370534216` | Локальный SOCKS-прокси, в исходниках есть TCP и SOCKS5 UDP ASSOCIATE. README и код показывают особенности IPv6 и условия работы отдельных техник на разных платформах. Группы `--auto` реагируют на триггеры и выбирают заранее заданные параметры. Корневая лицензия MIT. [README](https://github.com/hufrea/byedpi/blob/e2684772fbda45f2ff4fc220922a010370534216/README.md) · [Прокси](https://github.com/hufrea/byedpi/blob/e2684772fbda45f2ff4fc220922a010370534216/proxy.c) · [LICENSE](https://github.com/hufrea/byedpi/blob/e2684772fbda45f2ff4fc220922a010370534216/LICENSE) | Кандидат на исходящий прокси и исполнитель части преобразований. Самостоятельно TUN не обслуживает. Нужно проверить сборку для Android, доступность техник для обычного приложения, защиту исходящих сокетов и раздельное управление стратегиями без перезапуска. Синтез и проверку содержимого проектируем отдельно. |
| **heiher/hev-socks5-tunnel**, `fc3f90040b8d4b537341c96538669a9b2e35d514` | Tun2socks с заявленными TCP, UDP и IPv4/IPv6. Android JNI принимает дескриптор TUN. Исходный проект описывает режим UDP-in-UDP и расширение UDP-in-TCP, требующее поддержки сервером. Корневая лицензия MIT, сборка включает вложенные компоненты. [README](https://github.com/heiher/hev-socks5-tunnel/blob/fc3f90040b8d4b537341c96538669a9b2e35d514/README.md) · [JNI](https://github.com/heiher/hev-socks5-tunnel/blob/fc3f90040b8d4b537341c96538669a9b2e35d514/src/hev-jni.c) · [LICENSE](https://github.com/heiher/hev-socks5-tunnel/blob/fc3f90040b8d4b537341c96538669a9b2e35d514/LICENSE) | Кандидат на транспорт TUN → SOCKS5. Для связки с ByeDPI проверяем стандартный UDP-релей, его loopback-адреса, IPv6 и время жизни ассоциаций. Совместимость UDP-in-TCP с ByeDPI не подтверждена. Потребуется точка выбора пути для каждого потока и проверка управления дескриптором и остановки JNI. |
| **zapretdiscordyoutube/magisk-zapret2**, `378947743bd5e6018097c3e89916c28fa670fc7d` | Root-модуль для Magisk, KernelSU и APatch с требованиями к `iptables` и `NFQUEUE`. APK управляет модулем с root-доступом. Для собственных материалов проект заявляет `AGPL-3.0-only`. Бинарники и Lua из `bol-van/zapret2`, импортированные списки и другие материалы имеют собственные условия. [README из Forgejo](https://git2.zapret.moe/zapretdiscordyoutube/magisk-zapret2/src/branch/main/docs/README.md) · [Политика лицензирования](https://git.zapret.moe/zapretdiscordyoutube/magisk-zapret2/src/branch/main/docs/LICENSING.md) · [Текст лицензии](https://git.zapret.moe/zapretdiscordyoutube/magisk-zapret2/src/branch/main/docs/LICENSE.md) | Системный тракт несовместим с ограничением «без root». Подходит для изучения границ подхода на уровне ядра. Код, конфигурации, стратегии и списки из модуля в прототип не входят. |
| **bol-van/zapret2**, `da8abd3` | Набор инструментов на C и Lua поверх NFQUEUE; автоматика в `lua/zapret-auto.lua`: детекторы отказа и успеха, счётчик отказов на хост, оркестратор `circular`. Лицензия MIT (`docs/LICENSE.txt`, Copyright (c) 2016-2026 bol-van). Проверено 24 ноября 2026 года по клону репозитория | Требует root: работает на пакетном уровне через NFQUEUE. Не путать с `magisk-zapret2` - это отдельный проект с другой лицензией. Используются идеи детекторов и набор техник ([OPERATIONS.md](OPERATIONS.md)); перенос кода - только с уведомлением MIT |
| **bol-van/zapret**, `1e1d1e2` | `nfqws` на NFQUEUE (root) и `tpws` - прокси уровня сокетов с режимом SOCKS (`tpws/socks.h`, каталог `tpws/andr`). Лицензия MIT (`docs/LICENSE.txt`). Проверено 24 ноября 2026 года | `tpws` - возможный второй источник операций уровня сокета; подробно не изучался |

Прямой просмотр magisk-zapret2 в веб-инструменте и загрузка `/raw/` оказались недоступны. `git ls-remote` вернул ревизию, а `docs/README.md`, `docs/LICENSING.md` и `docs/LICENSE.md` на этой ревизии прочитаны через [API Forgejo по исходному адресу](https://git-p2.zapret.moe/api/v1/repos/zapretdiscordyoutube/magisk-zapret2/contents/docs/LICENSING.md?ref=378947743bd5e6018097c3e89916c28fa670fc7d). Лицензии загружаемых внешних бинарников, Lua и импортированных активов не проверены по отдельности и не входят в эту оценку.

## Реестр поставки

Основание — п. 14 [AGENTS.md](../AGENTS.md) и [задача 5.6](ROADMAP.md#56-лицензия-проекта). Запись создаётся при первом подключении компонента и обновляется при изменении версии, состава материалов, области применения или упаковки уведомлений.

Каждая запись содержит точную ревизию компонента, назначение, перечень включённых материалов (исходники, ресурсы, бинарники по ABI), способ упаковки уведомлений и область применения. Для ещё не подтверждённых сведений явно указываются недостающие доказательства.

Объявления сверены на ревизии `a7da893f7effe7eafa6dd338f023e96a77b41d14` по [каталогу версий](../gradle/libs.versions.toml), [составу проекта](../settings.gradle.kts), [корневому Gradle-файлу](../build.gradle.kts) и файлам модулей [app](../app/build.gradle.kts), [designsystem](../designsystem/build.gradle.kts), [vpn](../vpn/build.gradle.kts), [engine](../engine/build.gradle.kts).

В таблицах указаны объявленные версии и источники ограничений версий. Фактически разрешённые версии, транзитивные зависимости и состав APK требуют отдельной сверки. Объявление в Gradle, наличие файла в исходниках или ссылки в интерфейсе сами по себе не подтверждают включение материала в APK.

### Уровни подтверждения лицензий и уведомлений

| Обозначение | Подтверждение |
| --- | --- |
| AX | Apache-2.0 по [LICENSE.txt AndroidX](https://android.googlesource.com/platform/frameworks/support/+/androidx-main/LICENSE.txt). Проверен общий текст проекта. POM и содержимое конкретного выпуска не проверены |
| AT | Apache-2.0 по [LICENSE AndroidX Test](https://github.com/android/android-test/blob/main/LICENSE). Проверен общий текст проекта. Конкретный выпуск 1.7.0 требует сверки |
| KT | Apache-2.0 по [LICENSE.txt Kotlin v2.3.21](https://github.com/JetBrains/kotlin/blob/v2.3.21/license/LICENSE.txt). Отдельные артефакты плагинов и их вложенные материалы требуют сверки |
| KC | Apache-2.0 по [LICENSE.txt kotlinx.coroutines 1.10.2](https://github.com/Kotlin/kotlinx.coroutines/blob/1.10.2/LICENSE.txt). В исходном проекте имеется [NOTICE kotlinx.coroutines](https://github.com/Kotlin/kotlinx.coroutines/blob/5f8900478a8e20c073145b1608fbc71fe3d7378b/license/NOTICE.txt#L1-L8). Применимость уведомления проверяется по фактической поставке |
| KS | Apache-2.0 по [LICENSE.txt kotlinx.serialization v1.11.0](https://github.com/Kotlin/kotlinx.serialization/blob/v1.11.0/LICENSE.txt) |
| JU | EPL-1.0 по [LICENSE-junit.txt JUnit r4.13.2](https://github.com/junit-team/junit4/blob/r4.13.2/LICENSE-junit.txt) |
| MS | Apache-2.0 по [LICENSE Material Design Icons](https://github.com/google/material-design-icons/blob/10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7/LICENSE) |
| AG | Лицензия конкретной поставки Android Gradle Plugin 8.13.2 не подтверждена. Требуется проверка опубликованных POM, JAR и уведомлений |

Состояние «ссылка» означает наличие соответствующей ссылки в [AboutScreen.kt](../app/src/main/kotlin/org/adaptivedpi/android/ui/AboutScreen.kt) и подписи в [strings.xml](../app/src/main/res/values/strings.xml). Наблюдаемые файлы отдельных CI Debug APK перечислены ниже. Полнота уведомлений для выпуска требует отдельной сверки. Для инструментов сборки и тестовых компонентов отдельно проверяются условия распространения самих инструментов, тестовых пакетов и сопровождающих материалов.

### Сборочные инструменты и плагины

Все шесть плагинов объявлены в корневом блоке `plugins` через `alias(...) apply false`. В таблице перечислены фактические применения в блоках `plugins` модулей. Версии берутся из `[versions]` каталога.

| ID плагина / alias | Версия и ключ | Модули | Назначение | Лицензия | Уведомление |
| --- | --- | --- | --- | --- | --- |
| `com.android.application` / `android-application` | 8.13.2 / `agp` | `:app` | Сборка Android-приложения | AG | Уведомления поставки плагина не проверены |
| `com.android.library` / `android-library` | 8.13.2 / `agp` | `:designsystem`, `:vpn` | Сборка Android-библиотек | AG | Уведомления поставки плагина не проверены |
| `org.jetbrains.kotlin.android` / `kotlin-android` | 2.3.21 / `kotlin` | `:app`, `:designsystem`, `:vpn` | Компиляция Kotlin для Android | KT | Общая ссылка Kotlin. Поставка плагина не проверена |
| `org.jetbrains.kotlin.plugin.compose` / `kotlin-compose` | 2.3.21 / `kotlin` | `:app`, `:designsystem` | Компиляция Compose | KT | Общая ссылка Kotlin. Поставка плагина не проверена |
| `org.jetbrains.kotlin.jvm` / `kotlin-jvm` | 2.3.21 / `kotlin` | `:engine` | Компиляция Kotlin/JVM | KT | Общая ссылка Kotlin. Поставка плагина не проверена |
| `org.jetbrains.kotlin.plugin.serialization` / `kotlin-serialization` | 2.3.21 / `kotlin` | Только корневое объявление `apply false` | Генерация сериализаторов при будущем подключении | KT | Общая ссылка Kotlin. В модулях не применяется |

Gradle 8.13 закреплён в [gradle-wrapper.properties](../gradle/wrapper/gradle-wrapper.properties). В `gradlew` и `gradlew.bat` сохранены исходные заголовки Apache-2.0. [Лицензия Gradle 8.13](https://github.com/gradle/gradle/blob/v8.13.0/LICENSE) содержит также сведения о сторонних компонентах. Происхождение и уведомления конкретного `gradle-wrapper.jar` отдельно не сверены.

Для всех четырёх модулей задан `jvmToolchain(17)`. Android-модули используют `compileSdk = 36`, `minSdk = 29` из каталога. В `:vpn` закреплён Android NDK `28.2.13676358`. Это параметры сборочной среды. Поставщик JDK, состав установленных SDK и NDK и условия распространения их отдельных материалов требуют проверки при включении таких материалов в поставку.

### Производственные зависимости Gradle

Область — основной код приложения и библиотек. `implementation` и `api` указаны по объявлениям модулей. Наличие конкретных классов или ресурсов в конечном APK проверяется в 5.6.

| Координаты / alias | Версия и источник | Модуль | Конфигурация | Назначение | Лицензия | Уведомление |
| --- | --- | --- | --- | --- | --- | --- |
| `androidx.activity:activity-compose` / `activity-compose` | 1.10.1 / `activity` | `:app` | `implementation` | Интеграция Activity и Compose | AX | Ссылка AndroidX |
| `androidx.core:core` / `androidx-core` | 1.15.0 / `androidx-core` | `:app` | `implementation` | Базовые AndroidX API и совместимость | AX | Ссылка AndroidX |
| `androidx.compose.foundation:foundation` / `compose-foundation` | Compose BOM | `:app`, `:designsystem` | `implementation` | Базовые компоненты, компоновка и взаимодействие | AX | Ссылка AndroidX |
| `androidx.compose.material3:material3` / `compose-material3` | Compose BOM | `:app`, `:designsystem` | `implementation` | Компоненты и темы Material 3 | AX | Ссылка AndroidX |
| `androidx.compose.ui:ui` / `compose-ui` | Compose BOM | `:app`, `:designsystem` | `implementation` | UI API Jetpack Compose | AX | Ссылка AndroidX |
| `androidx.lifecycle:lifecycle-runtime-compose` / `lifecycle-runtime-compose` | 2.9.4 / `lifecycle` | `:app` | `implementation` | Интеграция Compose с жизненным циклом | AX | Ссылка AndroidX |
| `org.jetbrains.kotlinx:kotlinx-coroutines-core` / `coroutines-core` | 1.10.2 / `coroutines` | `:vpn` | `api` | Корутины и асинхронные API модуля | KC | Ссылка kotlinx.coroutines. [NOTICE исходного проекта](https://github.com/Kotlin/kotlinx.coroutines/blob/5f8900478a8e20c073145b1608fbc71fe3d7378b/license/NOTICE.txt#L1-L8). Применимость и упаковка уведомления требуют сверки |

Внутренние зависимости проекта имеют общую ревизию исходников и [лицензию проекта MIT](../LICENSE). Отдельные сторонние материалы каждого модуля учитываются самостоятельно.

| Модуль | Конфигурация и зависимость | Назначение |
| --- | --- | --- |
| `:app` | `implementation(project(":designsystem"))` | Общая дизайн-система |
| `:app` | `implementation(project(":vpn"))` | Подключение Android-модуля VPN |
| `:vpn` | `implementation(project(":engine"))` | Подключение JVM-модуля движка |

### Платформа Compose BOM

| Координаты / alias | Версия и источник | Модуль | Конфигурация | Назначение | Лицензия | Уведомление |
| --- | --- | --- | --- | --- | --- | --- |
| `androidx.compose:compose-bom` / `compose-bom` | 2024.06.00 / `compose-bom` | `:app`, `:designsystem` | `implementation(platform(...))` | Согласование версий производственных библиотек Compose | AX, POM платформы не проверен | Общая ссылка AndroidX. Метаданные платформы требуют сверки |
| `androidx.compose:compose-bom` / `compose-bom` | 2024.06.00 / `compose-bom` | `:app` | `androidTestImplementation(platform(...))` | Согласование версий Compose в инструментальных тестах | AX, POM платформы не проверен | Отдельная упаковка уведомлений тестов не проверена |

Версии `foundation`, `material3`, `ui` и `ui-test-junit4` в каталоге отдельно не заданы. Для них применяется [механизм Compose BOM](https://developer.android.com/develop/ui/compose/bom). Версия платформы не является версией каждой библиотеки. При проверке поставки сверяются [таблица соответствия BOM](https://developer.android.com/develop/ui/compose/bom/bom-mapping), POM платформы и фактически разрешённый граф каждой конфигурации. Комментарий каталога о Compose UI 1.6.8 не заменяет такую проверку.

### Тестовые зависимости Gradle

| Координаты / alias | Версия и источник | Модуль | Конфигурация | Назначение | Лицензия | Уведомление |
| --- | --- | --- | --- | --- | --- | --- |
| `androidx.test:core` / `androidx-test-core` | 1.7.0 / `androidx-test` | `:app` | `androidTestImplementation` | Android API для инструментальных тестов | AT | Отдельное уведомление AndroidX Test не найдено |
| `androidx.test:runner` / `androidx-test-runner` | 1.7.0 / `androidx-test` | `:app` | `androidTestImplementation` | Запуск через `AndroidJUnitRunner` | AT | Отдельное уведомление AndroidX Test не найдено |
| `androidx.compose.ui:ui-test-junit4` / `compose-ui-test-junit4` | Compose BOM | `:app` | `androidTestImplementation` | Проверки интерфейса Compose через JUnit 4 | AX | Общая ссылка AndroidX. Тестовая поставка не проверена |
| `junit:junit` / `junit` | 4.13.2 / `junit` | `:app` | `androidTestImplementation` | Инструментальные тесты JUnit 4 | JU | Отдельное уведомление JUnit не найдено |
| `junit:junit` / `junit` | 4.13.2 / `junit` | `:engine`, `:vpn` | `testImplementation` | Локальные модульные тесты | JU | Отдельное уведомление JUnit не найдено |

Область этих объявлений ограничена тестами. Для EPL-1.0 отдельно оцениваются условия распространения тестового APK и других материалов, содержащих JUnit. Состав производственного APK проверяется независимо.

### Подключённые графические ресурсы

Material Symbols Outlined согласованы пользователем 24.11.2026, частично подключены 25.11.2026 для задачи 2.4g. Источник — `google/material-design-icons`, ревизия `10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7`. Для каждого имени `name` исходный файл расположен в `symbols/web/name/materialsymbolsoutlined/name_24px.svg`.

Все пять исходных SVG преобразованы в Android VectorDrawable. Сопоставление выполнено по `pathData` и атрибуту `d` исходного SVG. Доступ из интерфейса организован через [AdaptiveIcons.kt](../designsystem/src/main/kotlin/org/adaptivedpi/android/designsystem/AdaptiveIcons.kt). Отдельная Maven-библиотека значков не объявлена.

| Источник | Ресурс | Модуль и конфигурация | Назначение | Лицензия | Уведомление |
| --- | --- | --- | --- | --- | --- |
| `home` | `ic_home.xml` | `:designsystem`, `src/main/res/drawable` | Главный экран | MS | Комментарий XML и ссылка Material Symbols |
| `power_settings_new` | `ic_power.xml` | `:designsystem`, `src/main/res/drawable` | Кнопка питания | MS | Комментарий XML и ссылка Material Symbols |
| `description` | `ic_journal.xml` | `:designsystem`, `src/main/res/drawable` | Навигация к диагностике | MS | Комментарий XML и ссылка Material Symbols |
| `settings` | `ic_settings.xml` | `:designsystem`, `src/main/res/drawable` | Настройки | MS | Комментарий XML и ссылка Material Symbols |
| `chevron_right` | `ic_chevron_right.xml` | `:designsystem`, `src/main/res/drawable` | Переход из строки списка | MS | Комментарий XML и ссылка Material Symbols |

Для следующих двух ресурсов зафиксирована ревизия проекта. Отдельный внешний источник в XML не указан. До подтверждения происхождения их нельзя автоматически относить к Material Symbols или считать доказанно оригинальными материалами.

| Ресурс и Git blob | Модуль и конфигурация | Назначение | Лицензия и уведомление |
| --- | --- | --- | --- |
| `ic_app.xml`, `5ebc2fda7c9970cf048b0bde126c62cfe16f5e3a` | `:app`, `src/main/res/drawable` | Значок приложения в манифесте | Корневая MIT проекта. Отдельное происхождение и необходимость сторонней атрибуции не подтверждены |
| `ic_vpn_notification.xml`, `95ca9b4b2bfb93ccd48ea6742008d3f57651993c` | `:vpn`, `src/main/res/drawable` | Значок уведомлений | Корневая MIT проекта. Отдельное происхождение и необходимость сторонней атрибуции не подтверждены |

### Нативные компоненты

Ревизии и лицензии HEV и четырёх вложенных компонентов приведены ниже в разделах «Вложенные компоненты hev-socks5-tunnel» и «Решение по транспорту». Область — `:vpn`, `externalNativeBuild.ndkBuild`, [Android.mk](../vpn/src/main/hev/Android.mk). Заданы ABI `arm64-v8a` и `x86_64`.

[prepare-hev.py](../scripts/prepare-hev.py) предусматривает копирование пяти файлов `LICENSE` в `.native/assets/native-licenses/` под именами `hev-socks5-tunnel.txt`, `hev-socks5-core.txt`, `hev-task-system.txt`, `lwip.txt`, `yaml.txt`. Каталог `.native/assets` подключён к `sourceSets["main"].assets` модуля `:vpn`.

Наличие файлов в APK ниже подтверждено просмотром архива. Полнота текстов и соответствие фактически собранным исходникам по ABI требуют проверки. Текущий путь `assets/native-licenses/` отличается от целевого `assets/licenses/` в задаче 5.6. На экране «О приложении» отдельные ссылки на эти пять компонентов не найдены.

### Подтверждённый состав CI Debug

Сборка CI 15.1 для [PR №10](https://github.com/deadarhimag/adaptive-dpi/pull/10) выполнена на [проверочном merge](https://github.com/deadarhimag/adaptive-dpi/commit/628ecd1a3ebd371de535a735789b89d47ccb655e) `628ecd1a3ebd371de535a735789b89d47ccb655e` из `refs/pull/10/merge`. Первый родитель — база `d170f62dec5881aa67dfed65c0117c50b03c9139`, второй — head PR `ebb7f7fb24ffaac0729e9c9aa8daacd851ccf9a0`. В архиве `build-info.json` хранит номер сборки `15.1`, SHA коммита и SHA-256 каждого APK внутри архива. Ведомость Git `s1-c1-git-build-v1.json` связывает этот коммит и head PR с [запуском 51409186203](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51409186203) и [артефактом 17695932996](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51409186203/artifacts/17695932996). Ref и порядок родителей сверены по сохранённым `refs-after.txt` и `merge.json`.

| APK | Идентификация | Наблюдаемые зависимости и уведомления |
| --- | --- | --- |
| `app-debug.apk`, CI 15.1 | `org.adaptivedpi.android`, `0.1.1` (126), `c118c5cce1e415585f1868d149179f3636630f788a8d79fcb70249daf5ca5457` | Маркеры `META-INF/*.version` для Compose Foundation и UI 1.6.8, Material 3 1.2.1, coroutines core и android 1.10.2. В архиве есть отдельные тексты лицензий AndroidX в `META-INF/`, `libadaptive-hev.so` для `arm64-v8a` и `x86_64`, все пять файлов в `assets/native-licenses/`. |
| `app-debug-androidTest.apk`, CI 15.1 | `org.adaptivedpi.android.test`, поля `versionName` и `versionCode` пусты в badging, `6393222af669aad8eda57d7f8bcdf823663ac152bbdbaac73bd14444a5becf1b` | Манифест указывает `AndroidJUnitRunner` и цель `org.adaptivedpi.android`. В архиве есть маркеры Compose UI Test и UI Test JUnit4 1.6.8, coroutines-test 1.10.2 и `LICENSE-junit.txt`. Файлы `lib/` и `assets/native-licenses/` в этом APK отсутствуют. |
| `app-debug.apk`, CI 11.1 | `org.adaptivedpi.android`, `0.1.1` (122), `3469ffdb5e71c99f9e1faa1686c169fdcf985588b42e1d1b72484a06cfdc1dde` | Подтверждены те же два ABI HEV, пять файлов нативных лицензий, отдельные лицензии AndroidX и маркеры Foundation 1.6.8, Material 3 1.2.1 и coroutines core и android 1.10.2. Основание — [артефакт 17652937125](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51306641949/artifacts/17652937125), проверочный merge `011cdaf68c6a76ef670a7fa1c05c61509117f849`. |

На проверочном merge `androidx.test.espresso:espresso-core:3.7.0` объявлен напрямую только в `:app:androidTestImplementation`. Это запись конфигурации Gradle. Фактически разрешённая версия, упаковка и лицензионные уведомления этого выпуска Espresso требуют отдельной сверки. [Конфигурация app](https://github.com/deadarhimag/adaptive-dpi/blob/628ecd1a3ebd371de535a735789b89d47ccb655e/app/build.gradle.kts) · [Каталог версий](https://github.com/deadarhimag/adaptive-dpi/blob/628ecd1a3ebd371de535a735789b89d47ccb655e/gradle/libs.versions.toml) · [Выпуск Espresso 3.7.0](https://developer.android.com/jetpack/androidx/releases/test#espresso-3.7.0)

Маркеры версий, тексты и имена файлов подтверждают наблюдаемые записи APK. Полный разрешённый граф, происхождение содержимого DEX и ресурсов, полнота уведомлений AndroidX, Kotlin и kotlinx.coroutines, сверка текстов HEV с собранными исходниками по ABI и условия распространения тестового APK остаются в 5.6. В частности, найденный `LICENSE-junit.txt` относится к проверенному AndroidTest. Для него отдельно проверяются соответствие JUnit 4.13.2 и применимые условия EPL-1.0. Ссылки «О приложении» относятся к основному пакету и не покрывают проверку тестового APK.

Обозначения `11.1` и `15.1` состоят из номера запуска и номера попытки CI. Оба основных APK имеют `versionName=0.1.1`. Код CI Debug вычисляется как `111 + номер запуска`. По исходникам экран «О приложении» и сводный диагностический отчёт берут `versionName` и `longVersionCode` из `PackageInfo` установленного пакета. Номер сборки, короткий SHA коммита и признак локальных изменений получаются из ресурсов `build_number`, `build_git_revision` и `build_git_modified`, заданных Gradle. [Экран](../app/src/main/kotlin/org/adaptivedpi/android/ui/AboutScreen.kt) · [Формирование отчёта](../app/src/main/kotlin/org/adaptivedpi/android/MainActivity.kt) · [Ресурсы сборки](../app/build.gradle.kts)

По квитанциям CI 15.1 на AVD с основным APK 126 и AndroidTest 15.1 прошли 47 базовых и 8 расширенных проверок. Для пары AndroidTest 15.1 и APK 122 выполнена статическая сверка сертификатов подписи и необходимых DEX-ссылок. На момент составления ведомости `s1-c1-git-build-v1.json` для этой пары были зафиксированы статусы `NOT_RUN` для Direct Hold и `UNKNOWN` для физического C‑1. Позднее на той же паре APK 122 и AndroidTest CI 15.1 физический Direct Hold прошёл. Физический C‑1 был запущен, полный критерий r2 остался неподтверждённым. Отдельная физическая квитанция DEVICE-ANDROID-A за CI 11.1 относится к обновлению 118 → 122. Она фиксирует успешное обновление, совпадение SHA-256 после установки, запуск Activity и побайтное сохранение файла настроек. [CI 15.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51409186203) · [CI 11.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51306641949)

Допустимая формулировка — «На DEVICE-ANDROID-A подтверждено обновление CI Debug с 118 до 122. Для CI Debug 126 сверены артефакт и метаданные сборки, а проверки пары с AndroidTest 15.1 выполнены на AVD». Фактическое содержимое экрана «О приложении» на физическом устройстве для 126 этими квитанциями не подтверждено.

Текущий CI запускает `:app:assembleRelease` и проверяет отдельный неподписанный `app-release-unsigned.apk` с `versionCode=25`. Значение 25 также задано для локальной сборки. Схема кодов подписанного выпуска остаётся задачей 5.7. [Workflow](../.github/workflows/android-build.yml) · [Проверка неподписанного APK](../.github/scripts/verify-release-apk.py)

Для отдельного Release применяются [Т12](ARCHITECTURE.md#т12-выпуск-этап-5) и [5.7](ROADMAP.md#57-выпуск). Нужны подтверждённый состав и уведомления именно конечного подписанного APK по 5.6, SHA-256, уникальный возрастающий `versionCode` от 25 и сверка кода и сертификата с последним опубликованным Release при его наличии. До первого выпуска согласуются и проверяются путь с установленного CI Debug и последствия для данных. При общем `applicationId` Android проверяет сертификат установленного пакета или допустимое доказательство ротации ключа и принимает тот же или более высокий `versionCode`. При несовместимых сертификатах прямое обновление поверх CI Debug невозможно. Код 25 проверенного неподписанного артефакта также ниже кодов CI Debug 122, 126 и 127. С этим кодом прямое обновление невозможно даже при совместимой подписи. Проверка также охватывает обновление с предыдущего Release при его наличии и запуск на минимальном API. Публикация требует отдельного разрешения пользователя. [Правила обновления Android](https://developer.android.com/google/play/app-updates#how-android-handles-app-updates) · [Версионирование приложения](https://developer.android.com/studio/publish/versioning) · [Подпись APK](https://developer.android.com/studio/publish/app-signing)

### Сверка состава CI Debug 16.1

CI 16.1 собрал APK из `refs/pull/10/merge` на коммите `1298bf848b5fba5db6f696600fb2510def7a31c1` с деревом `4a0f1c9d84f7c429002ae03537b810fb51d6119a`. Родители — `d170f62dec5881aa67dfed65c0117c50b03c9139` и head PR `5c32a3b81cb76a69efb8a30c1ea39c1b1a51b758`. Относительно head в дереве сборки изменены только `AGENTS.md` и `docs/QUALITY_GATES.md`. Идентификатор checkout подтверждён журналом, а SHA-256 обоих APK — `build-info.json` и сверкой файлов из артефакта. [Журнал сборки CI 16.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/job/160566613547) · [Артефакт 17907137567](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/artifacts/17907137567)

| APK CI 16.1 | Идентификация | SHA-256 |
| --- | --- | --- |
| `app-debug.apk` | `org.adaptivedpi.android`, `0.1.1` (127) | `ccb142cd28b6f85e90c660d80217cb1cad9b8fcce220325cf94a07e8919f5b9a` |
| `app-debug-androidTest.apk` | `org.adaptivedpi.android.test`, `versionName` и `versionCode` отсутствуют в badging. Единственный `instrumentation` указывает `androidx.test.runner.AndroidJUnitRunner` и цель `org.adaptivedpi.android` | `27d7f7bf79a37ab60fd2c938b35968abe1d677c2cc2c71b221eda79677356199` |

В сравнении с соответствующими APK CI 15.1 списки путей совпали. SHA-256 содержимого каждой записи в `META-INF/`, `lib/` и `assets/native-licenses/` совпали для всех 60 таких файлов основного APK и всех пяти файлов AndroidTest. Эта сверка охватывает упакованные маркеры, уведомления и нативные файлы в указанных каталогах. Полный граф зависимостей и полнота уведомлений для 5.6 остаются открытыми. [Артефакт CI 15.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51409186203/artifacts/17695932996) · [Артефакт CI 16.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/artifacts/17907137567)

На AVD пара APK 127 и AndroidTest CI 16.1 прошла 47 базовых и 8 расширенных проверок, а также отдельную проверку восстановления процесса. Для неизменного APK 122 из CI 11.1 и AndroidTest CI 16.1 подтверждены совместимость DEX-ссылок и совпадение сертификата подписи. Ведомость `s1-c1-git-build/v1` относится к запуску 51933167806, попытке 1 и артефакту 17907137567, SHA-256 ведомости `18fe1fcdeaee78840d3b2c2776011a5a41d827d3c57f8078742f491ddde3d49d`. [Базовый результат CI 16.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/artifacts/17906363136) · [Расширенный результат CI 16.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51933167806/artifacts/17907476150)

На момент офлайн-сверки по этой ведомости физического результата для пары не было. 26 декабря 2026 г. (UTC) в единственном последующем прогоне C‑1 на Pixel 7 (API 37) использовали неизменный APK приложения 122 из CI 11.1 и AndroidTest из CI 16.1 с указанными выше SHA-256. Результат C‑1 — `FAIL`, полный `r2` — `UNKNOWN`. SHA-256 первичного журнала — `68457d1525aee74e7752db988e07ffc3c45c66a4c6d8db6400b5b5c1dc444063`.

## Запланированные зависимости

План согласован по [ARCHITECTURE.md](ARCHITECTURE.md) и [ROADMAP.md](ROADMAP.md). Модуль `:analysis` отсутствует в текущем `settings.gradle.kts`. Указанные ниже будущие подключения не входят в перечень фактических зависимостей модулей.

| Компонент | Версия и источник | Модуль, область и задача | Назначение | Лицензия и уведомление | Согласование |
| --- | --- | --- | --- | --- | --- |
| `org.jetbrains.kotlinx:kotlinx-serialization-json` / `serialization-json` | 1.11.0 / `serialization`, тег `v1.11.0`, коммит `6956af2e6073347c7832c3c5b374fa3b5a345956` | `:analysis` 2.1, `:app` 3.9. Конфигурации пока не объявлены | JSON хранения анализа и экспорта | KS. Отдельная ссылка в разделе «О приложении» на проверенной ревизии не найдена. В исходном проекте имеется [NOTICE](https://github.com/Kotlin/kotlinx.serialization/blob/6956af2e6073347c7832c3c5b374fa3b5a345956/license/NOTICE.txt#L1-L8). Применимость проверяется при подключении | Да, по архитектуре проекта |
| `org.jetbrains.kotlin.plugin.serialization` | 2.3.21 / `kotlin` | Будущее применение в `plugins` модулей `:analysis` и `:app` | Генерация сериализаторов | KT. Текущее корневое объявление учтено в сборочных инструментах | Да, по архитектуре проекта |
| `publicsuffix/list`, `public_suffix_list.dat` | Ревизия будущей поставки не закреплена | Ресурс `:analysis`, 2.1 | Определение зарегистрированного домена | MPL-2.0. Источник сведений о лицензии — [проверенный заголовок файла](https://github.com/publicsuffix/list/blob/12c041cdee5e0c1f58bbb79e9b5bb8866d556023/public_suffix_list.dat#L1-L5). При подключении сохранить заголовок, указать точный источник и ревизию поставляемого файла | Да, пользователь |
| `org.jetbrains.kotlinx:kotlinx-coroutines-test` | 1.10.2 по плану, совпадает с `coroutines`. Отдельного alias нет | Только тесты `:analysis`, 2.1. Конфигурация не объявлена | Управление выполнением корутин в тестах | KC. Уведомление для будущей тестовой поставки не проверено | Да, пользователь 24.11.2026 |
| `NetfilterQueue`, `oremanj/python-netfilterqueue` | Версия и ревизия будущей поставки не закреплены | Только стенд CI, 2.3. Вне Gradle Android-приложения | Компонент испытательного стенда | MIT по [LICENSE.txt](https://github.com/oremanj/python-netfilterqueue/blob/master/LICENSE.txt). Уведомление конкретного выпуска не проверено | Да, пользователь 24.11.2026 |

Ранее принятое обоснование версии сериализации сохраняется. Выпуск 1.11.0 собран на Kotlin 2.3.20. Выпуск 1.12.0 собран на Kotlin 2.4.10 и с Kotlin проекта 2.3.21 не берётся.

Дополнительные значки Material Symbols учитываются при фактическом подключении с указанием исходного SVG и ревизии. Другие новые зависимости согласуются с пользователем по правилам проекта.

### Сверка при изменениях и перед выпуском

1. Сопоставить в обе стороны `[libraries]`, `[plugins]`, корневые объявления, конфигурации всех модулей и строки реестра. Отдельно отметить неиспользованные alias и подключения только для тестов.
2. Получить разрешённые графы зависимостей для проверяемых вариантов сборки. Учесть BOM, транзитивные зависимости, автоматически добавляемые библиотеки, замены и разрешение конфликтов версий.
   - Отдельно установить фактически разрешённые артефакты и версии Kotlin stdlib для каждой конфигурации, проверить их лицензии, уведомления и включение в поставку. Стандартную библиотеку времени выполнения учитывать отдельно от компилятора Kotlin и сборочных плагинов.
3. Для каждого фактически поставляемого материала сверить происхождение, точную версию, POM, содержимое AAR/JAR, исходные лицензии, авторские уведомления, NOTICE и сведения об изменениях. Для нативных материалов выполнить сверку по ABI.
4. Сопоставить граф и исходные материалы с содержимым конкретного APK. Зафиксировать SHA исходников, вариант сборки и SHA-256 артефакта. Тестовые APK и материалы стенда учитывать отдельно.
5. Проверить совместимость фактической поставки с MIT проекта, обязательные уведомления в «О приложении» и тексты в `assets/licenses/` по задаче 5.6. Отдельно проверить выполнение применимых условий [Apache-2.0, раздел 4](https://www.apache.org/licenses/LICENSE-2.0).
6. Зафиксировать неподтверждённые компоненты и расхождения до допуска к выпуску. Наличие записи в реестре само по себе не подтверждает лицензионную готовность поставки.

Отвергнуто: scapy (GPLv2 - `LICENSE`) для стенда - разбор пакетов пишется своим кодом; библиотеки DoH и HTTP-клиенты - [ARCHITECTURE.md](ARCHITECTURE.md), Т2.

## Вложенные компоненты hev-socks5-tunnel

Список получен из [Git-подмодулей](https://github.com/heiher/hev-socks5-tunnel/blob/fc3f90040b8d4b537341c96538669a9b2e35d514/.gitmodules), зафиксированных в дереве указанной ревизии. Для четырёх подмодулей проверены корневые тексты лицензий.

| Подмодуль | Лицензия в проверенной ревизии |
| --- | --- |
| `src/core` | MIT, [hev-socks5-core LICENSE](https://github.com/heiher/hev-socks5-core/blob/f8c08a64482c22c48a971bde22ce47c113b4d7af/LICENSE) |
| `third-part/hev-task-system` | MIT, [hev-task-system LICENSE](https://github.com/heiher/hev-task-system/blob/ded55c412b3951bc7decb5cb3b9135701e762998/LICENSE) |
| `third-part/yaml` | MIT, [yaml LICENSE](https://github.com/heiher/yaml/blob/0c82efd10dc67b9e7f159d2c7f5d1dc3c1b5bc11/LICENSE) |
| `third-part/lwip` | BSD с тремя условиями, [lwIP LICENSE](https://github.com/heiher/lwip/blob/8115cd6150ab32500db3d4d8bd8ad7ec6648534c/LICENSE) |

В дереве также есть файлы Wintun. Они не предусмотрены Android-вариантом, а их условия отдельно не проверены. При внедрении сверяем дерево и лицензии отдельных файлов с тем, что реально компилируется и попадает в APK. [Сценарий сборки Android](https://github.com/heiher/hev-socks5-tunnel/blob/fc3f90040b8d4b537341c96538669a9b2e35d514/Android.mk) · [Каталог Wintun](https://github.com/heiher/hev-socks5-tunnel/tree/fc3f90040b8d4b537341c96538669a9b2e35d514/third-part/wintun)

## Варианты интеграции

1. **Транспорт - HEV и собственный релей с `OutboundTransport`.** Принято и реализовано: даёт контроль над защитой сокетов, сменой сети и отменой. См. [TRANSPORT.md](TRANSPORT.md).
2. **Операции обхода - собственная узкая реализация по образцу byedpi.** byedpi целиком как прокси (так его использует ByeByeDPI) не подходит: конфигурация задаётся аргументами на весь процесс, а в ByeByeDPI прокси запускается один раз на отдельный процесс `:native` (`byedpi-jni.c`, `proxy process already used`). Движку нужна мера для каждого соединения без перезапуска. Поэтому отдельные функции byedpi (ожидание отправки через `TCP_INFO`, fake через `vmsplice`, TTL, OOB) реализуются в узкой нативной библиотеке над арендованным дескриптором. Если код переносится, сохраняются уведомление и текст MIT byedpi. См. [ARCHITECTURE.md](ARCHITECTURE.md) и [OPERATIONS.md](OPERATIONS.md).
3. **Автоматика - собственная.** Идеи детекторов zapret2 переносятся на уровень сокета; выбор меры - через диагноз, а не ротацию по списку. См. [ENGINE.md](ENGINE.md).
4. **Код ByeByeDPI (GPLv3) не используется.** Включение GPLv3-кода изменило бы условия распространения всего APK при корневой лицензии MIT. Используются только идеи.
5. **Свой TCP/IP-стек вместо lwIP** - не рассматривается.

### Решение по транспорту

Выбранный для действующей реализации тракт служит базовой линией 1B. На 1C решение сохраняется или пересматривается по сравнительным измерениям и проверке поставки. [Программа исследования](TRANSPORT.md#программа-исследования-1b).

Транспорт использует **heiher/hev-socks5-tunnel** на ревизии `fc3f90040b8d4b537341c96538669a9b2e35d514` и четыре версии из таблицы подмодулей. `scripts/prepare-hev.py` получает исходники из закреплённых Git-деревьев, проверяет ревизии и копирует исходные лицензии в `assets/native-licenses`. Сборка NDK `28.2.13676358` создаёт `libadaptive-hev.so` для arm64-v8a и x86_64. В сборку идёт собственный JNI вместо `hev-jni.c` и производные копии `hev-socks5-tunnel.c` с атомарными счётчиками и `hev-tunnel-linux.c` с точками диагностики (`hev-tunnel-linux-diagnostic.c`). В конфигурации Android-сборки Windows Wintun и отдельный исполняемый файл HEV не предусмотрены. Их отсутствие в конкретном APK проверяется при сверке артефакта. [Исходники HEV](https://github.com/heiher/hev-socks5-tunnel/tree/fc3f90040b8d4b537341c96538669a9b2e35d514) · [Android NDK и выравнивание](https://developer.android.com/guide/practices/page-sizes)

| Альтернатива | Возможности и цена интеграции |
| --- | --- |
| `xjasonlyu/tun2socks` | Go и стек gVisor. Кандидат на TCP/UDP и IPv4/IPv6. Корневой проект MIT, gVisor — Apache-2.0. Для Android нужен отдельный проверенный мост к дескриптору TUN и защите сокетов, а также аудит транзитивных зависимостей Go. Дополнительный инструмент сборки и рантайм требуют измерить размер APK и память. [Ревизия tun2socks](https://github.com/xjasonlyu/tun2socks/tree/9c66760ef5887e7c2613983885cb41a07bc2e85a) · [Зависимости Go](https://github.com/xjasonlyu/tun2socks/blob/9c66760ef5887e7c2613983885cb41a07bc2e85a/go.mod) · [Лицензия gVisor](https://github.com/gvisor/gvisor/blob/master/LICENSE) |
| Отдельный lwIP | TCP/IP-стек на C с лицензией BSD-3-Clause. При прямой интеграции проект берёт на себя преобразование TCP/UDP между TUN и защищёнными сокетами, настройку таймеров и очередей и тестирование всего Android-порта. HEV покрывает часть этой работы. [Исходники lwIP](https://github.com/lwip-tcpip/lwip/tree/777e6d40d510a3de4357a268532f6b5bcc039037) · [COPYING](https://github.com/lwip-tcpip/lwip/blob/777e6d40d510a3de4357a268532f6b5bcc039037/COPYING) |
| Свой TCP/IP-стек | Для корректного TCP понадобились бы отдельные реализации восстановления потерь, управления окнами, закрытия и таймеров. Риск ошибок парсинга и сетевых крайних случаев выше, чем при использовании сопровождаемого стека. Такой вариант исключён из этапа 2. |

## Перед включением любого компонента

Данные доменного каталога проходят отдельную проверку происхождения, лицензии, условий обработки, выпуска обновлений и встраивания в APK. Фиксируй точную ревизию источника и лицензии транзитивных данных. Идеи для транспорта и списки фильтрации имеют разные назначения. [Каталог и лицензии данных](DOMAIN_FILTERING.md#мировой-каталог-доменов).

- Зафиксировать точный коммит, происхождение исходников, состав нативных и Gradle-зависимостей и перечень включённых файлов. Перепроверить лицензии подмодулей и условия исходников, ресурсов, патчей и бинарников в конкретной сборке.
- Для MIT сохранить исходные уведомления об авторстве и текст разрешения в требуемых копиях. Для BSD сохранить условия и отказ от гарантий в исходниках, а для бинарной поставки — в сопровождающих материалах. Предусмотреть включение уведомлений в дистрибутив и доступ к ним из интерфейса.
- При рассмотрении GPL или AGPL проверить, распространяется ли copyleft на совмещённую работу и какие исходники, уведомления и материалы сборки требуется предоставить. Для AGPL отдельно оценить §13, если изменённая программа поддерживает удалённое сетевое взаимодействие. Разные процессы или JNI сами по себе не определяют лицензионную границу. [Текст GPLv3](https://github.com/romanvht/ByeByeDPI/blob/ee87264e3bab779d3c23e41e11c45d5f8189faec/LICENSE) · [Текст AGPLv3](https://git.zapret.moe/zapretdiscordyoutube/magisk-zapret2/src/branch/main/docs/LICENSE.md)
- Лицензия проекта MIT. Совместимы с ней MIT, BSD-3-Clause и Apache 2.0 при сохранении уведомлений, MPL 2.0 - для файла данных PSL при его будущей поставке без изменений с сохранением заголовка лицензии. GPL и AGPL-код (ByeByeDPI, magisk-zapret2) в сборку не включается. Состав сборки и уведомления проверяются в задаче 5.6.
