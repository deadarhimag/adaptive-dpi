# Адресная проверка S1 и C-1

`run-s1-terminal.py` формирует argv одного допуска и проверяет
завершённый захват. Скрипт работает с локальными файлами и не исполняет
выданные команды. S1 использует внешний `check-s1.py` с закреплённым
SHA-256. Профиль в этой ветке закреплён на Draft PR №12, CI19.1,
run `51952834142`, попытка `1`, checkout `1eae69e82e4a5246ced81f9c3bd4a37011808b6a`,
дерево `a35428ac187dd7db8ed559d367dde2d13e1da3b9`. Git подтверждает
фактический job checkout и происхождение пары по первичным материалам.
Head PR фиксируется отдельно. [CI19.1](https://github.com/deadarhimag/adaptive-dpi/actions/runs/51952834142)

## Входы и полномочия

1. Независимый проверяющий передаёт ведомость `s1-verified-debug-pair/v1`
   и её SHA-256 отдельно. Ведомость задаёт фактический commit/tree,
   идентификаторы workflow, run, attempt и артефакта, их доказательства,
   SHA-256 каждого APK, общий сертификат и точные package, targetPackage
   и runner. Доверенные материалы включают checkout, подписи, манифесты
   и DEX. Точные имена полей перечислены в функции `validate_pair`.
2. Владелец отдельно допускает S1 и C-1. Схемы —
   `s1-terminal-launch-approval/v1` и `c1-trace-launch-approval/v1`.
   Каждый допуск привязан к SHA ведомости, уникальному UUID попытки,
   выделенной цели, Android user и частному IPv4 фикстуры. Цель заранее
   подготовлена, работает отдельно от APK 122 и имеет системный допуск
   VPN. Координатор, выдавший допуск, отдельно закрепляет его SHA-256.
3. Исполнитель получает отдельное разрешение на один запуск. План
   хранится побайтно и передаётся как argv. Путь
   `scripts/transport-fixture.py` разрешается относительно точной
   исходной копии QA. Требуется внешний Git blob
   `9380962da83e3520bbf2c85ca68e911cc0650654` из проверенного checkout
   или побайтно подтверждённой копии. Исследовательская фикстура из
   этой ветки имеет собственное происхождение. Git attestation
   источника, job checkout и APK относится к конкретной паре.

После опыта независимый проверяющий получает от исполнителя три сырых
журнала и квитанцию и закрепляет её SHA-256 по отдельному доверенному
каналу. Схемы квитанций — `s1-terminal-capture/v1` и
`c1-trace-capture/v1`. Поля приведены в `verify_capture`. Обязательны
связь с точными UUID, планом и ведомостью, фактические argv
instrumentation, logcat и фикстуры, blob фикстуры, монотонные границы
захвата, код процесса, результаты проверки установленной пары до и
после и SHA-256 `instrumentation.log`, `android.log`, `fixture.log`.
S1 дополнительно связывает PID, полный owner и UUID поколения.
Ведомости, конкретные допуски, планы, квитанции, сырые журналы и
архивы отдельных опытов хранятся вне Git. Хеш самого файла, полученный
из папки захвата, не подтверждает его независимо.

## Адресные команды и зачёт

Запускайте локальную проверку из каталога обвязки. Переменные указывают
на отдельно закреплённые материалы. Сохраните stdout плана побайтно.

```sh
python -B run-s1-terminal.py plan --pair "$PAIR" --pair-sha256 "$PAIR_SHA" --approval "$S1_APPROVAL" --approval-sha256 "$S1_APPROVAL_SHA"
python -B run-s1-terminal.py verify --pair "$PAIR" --pair-sha256 "$PAIR_SHA" --approval "$S1_APPROVAL" --approval-sha256 "$S1_APPROVAL_SHA" --plan "$S1_PLAN" --capture "$S1_CAPTURE" --capture-sha256 "$S1_CAPTURE_SHA" --checker check-s1.py --logs "$S1_LOGS"
python -B run-s1-terminal.py c1-plan --pair "$PAIR" --pair-sha256 "$PAIR_SHA" --approval "$C1_APPROVAL" --approval-sha256 "$C1_APPROVAL_SHA"
python -B run-s1-terminal.py c1-verify --pair "$PAIR" --pair-sha256 "$PAIR_SHA" --approval "$C1_APPROVAL" --approval-sha256 "$C1_APPROVAL_SHA" --plan "$C1_PLAN" --capture "$C1_CAPTURE" --capture-sha256 "$C1_CAPTURE_SHA" --logs "$C1_LOGS"
```

- **S1.** Один точный метод `blockedSocketCleanupDoesNotHoldVpnRouteOrAdmitAnotherSession`,
  флаги `s1OwnedEcho` и `s1TerminalReceipt`, фикстура с `--extended`.
  Зачёт требует успешного JUnit, совпадения PID, owner и поколения,
  одной терминальной записи с подтверждённой очисткой и нулевыми
  остатками и `terminalReceiptStatus=PASS` от закреплённого checker.
  Ранее принятый Direct Hold повторного запуска не требует.
- **C-1.** Один точный метод `tcpUdpAndDnsTraverseTunAcrossTwoSessions`,
  флаг `c1CounterTrace` и базовый режим фикстуры. Целостность
  захвата, JUnit, прогресс, сценарий и диагностика учитываются
  раздельно. PASS сценария требует успешного JUnit, кода 0 и меток
  TCP 5/5, UDP 5/5, DNS/UDP 30/46 и `closed` в обоих сеансах.
  Противоречивый JUnit оставляет сценарий UNKNOWN. Подтверждённый
  захват может содержать FAIL. Связанные диагностические срезы
  относятся к конкретному поколению и снимку. Путь отдельного TCP
  и физический `r2` остаются UNKNOWN в обвязке.

## Подготовка следующего точного профиля

Вне репозитория подготовьте метаданные со схемой
`offline-v2-profile-preparation/v1`. Поля плана — `schema`,
`baseScriptSha256`, `before` и `after`. В обоих наборах pins
нужны `commit`, `tree`, `runId` и `attempt`. Независимый
проверяющий закрепляет SHA-256 плана отдельно после сверки точных
байтов исходного wrapper и фактических координат нового checkout.

```sh
python -B prepare_profile.py --base "$BASE_WRAPPER" --plan "$PREPARATION_PLAN" --approved-plan-sha256 "$REVIEWED_PREPARATION_SHA"
```

Утилита принимает проверенный шаблон Python, изменяет только четыре
однозначных статических присваивания и выдаёт новый wrapper в stdout.
Остальные байты сохраняются. Перед применением сопоставьте исходные и
итоговые байты и передайте профиль на независимое ревью. Утилита не
исполняет шаблон и не анализирует произвольные динамические записи.
Подготовительный SHA подтверждает только метаданные профиля. Для
фактических ведомости, допуска и захвата остаются свои независимо
утверждённые SHA-256.
