# Аудит и границы Harness v1 — 2026-11-27

База: main 923d665c437211f379a5e3b67f863d25ee6b91d5.
Инвентаризация дерева (196 записей), изучение AGENTS, README, конфигурации,
зависимостей, CDP подключения, локального API, участков публикации, категорий,
тестов CDP, реестра документации и двух предоставленных flow-файлов.
Это целевой статический аудит, НЕ полный pentest, не скан всей git-истории,
не запуск всех тестов и не гарантия отсутствия уязвимостей.

| Приоритет | Наблюдение / доказательство | Решение / остаточный риск |
|---|---|---|
| P0 | requirements.txt Pillow==11.0.0; CVE-2026-96639 (GHSA-v9pv-5gc8-w2m6, critical, 11.0.0–<13.0.0), CVE-2026-128066 (GHSA-wqgw-9xfh-qf2g) | Не запускать legacy обработку недоверенных фото. Обновить до исправленной совместимой версии Pillow и pillow-heif, прогнать фото/HEIC тесты; не менять вслепую без установки. Новый helper не декодирует изображения. |
| P1 | python-multipart==0.0.18; GHSA-pp6c-gr5w-3c5g, GHSA-5rvq-cxj2-64vf (исправления 0.0.27 и 0.0.30) | Обновление legacy pin до 0.0.30 закрывает перечисленные диапазоны; совместимость не проверена. |
| P1 | FastAPI==0.115.6 ограничивает Starlette историческим диапазоном; GHSA-2c2j-9gv5-cj73 и GHSA-82w8-qh3p-5jfq | Совместно обновить FastAPI/Starlette после dependency resolution и API тестов. До этого не выставлять сервер в сеть, не принимать недоверенные запросы. |
| P1 | browser.py connect_over_cdp принимает удалённые URL, пишет endpoint в лог, прокидывает ошибки, регистрирует STEALTH_SCRIPT на общем контексте | Новый режим — явный IPv4 loopback без токенов, HTTP без proxy/redirect, проверка WS endpoint; не импортирует legacy browser.py. Legacy логирование, удалённое CDP и init script требуют отдельного изменения и проверки совместимости. |
| P1 | publisher.py parse_cpxpromo_item_id проверяет путь, не origin; предоставленный flow считает promo успешной публикацией, но _run_single_item_steps дальше вызывает fill_view_price и continue_view_price | Новый классификатор проверяет HTTPS origin, promo — финансовый/неизвестный шаг. Кабинет и reopen обязательны. Legacy helper требует отдельной регрессии. |
| P1 | Прямой UI агент не использует lock legacy tmp/publish/publish.lock | Новый локальный журнал, exclusive lease, checkpoint ДО submit, без автоматического retry. Операционно запретить одновременные режимы/checkout; это не общая блокировка браузера. |
| P1 | Приложенный flow содержит личные пути, персональные сведения, цену/города конкретной кампании | Обобщены, не опубликованы; локальные манифесты игнорируются. Числовые UI markers оставлены только как исторические подсказки. |
| P2 | app.py TrustedHostMiddleware, проверка Origin и X-Avito-Local, bind 127.0.0.1 — хорошие меры против CSRF/DNS rebinding | Не являются аутентификацией локальных процессов; не открывать порт наружу. AVITO_EXTRA_ALLOWED_HOSTS только тестам. |
| P2 | .gitignore защищает .env, debug, tmp, cookies; README заявляет проверку истории | Добавлен локальный каталог Harness; история/секреты/снимки не проверены полностью. Проверить gitleaks и историю локально. |
| P2 | frontend/package-lock.json фактически Vite 6.4.2 (package.json диапазон ^6.3.5) | npm ci + npm audit для фактического дерева; не открывать dev-server в сеть. |
| P2 | start-chrome.bat содержит совет вернуть remote-allow-origins=* | Убрать совет, не ослаблять защиту для диагностики. |
| P2 | В корне отсутствует LICENSE в проверенном дереве; README указывает иной upstream | Исправить ссылку клонирования, проверить происхождение/лицензию перед распространением производного кода; не присваивать авторство. |

Advisories:
- https://github.com/advisories/GHSA-v9pv-5gc8-w2m6
- https://github.com/advisories/GHSA-wqgw-9xfh-qf2g
- https://github.com/advisories/GHSA-pp6c-gr5w-3c5g
- https://github.com/advisories/GHSA-5rvq-cxj2-64vf
- https://github.com/advisories/GHSA-2c2j-9gv5-cj73
- https://github.com/advisories/GHSA-82w8-qh3p-5jfq

## Тестирование и ограничения

Контейнер не имеет DNS-доступа к GitHub, репозиторий доступен через GitHub
connector; нельзя честно заявить pip/npm audit, проверку бинарных артефактов,
запуск legacy suite или E2E на пользовательском Chrome.
Новые offline suites: node --test harness/*.test.mjs (policy, mock form, локальный ledger). 12 базовых pure policy assertions выполнены в JS isolate до первого коммита, не Node suite. Фактический CI-прогон [46031162290](https://github.com/orelkrylatiy/avito-ops/actions/runs/46031162290) на коммите 50e4adf611839b9b911413ccd846ee64fbbe4f4c, Node.js 22.23.5: 14 тестов прошли, 0 упали, 0 пропущены. Это offline-проверки, а не live E2E. Generated run-code scripts содержат утверждённые значения и абсолютные фото-пути, хранятся в .avito-local, CLI snapshots также исключены из git. Не считать helper sandbox: агент может его обойти.
Перед включением legacy: отдельное окружение, pip-audit -r requirements.txt,
npm ci --ignore-scripts и npm audit в frontend, gitleaks git, затем
изолированные тесты (не запускать live publish/outreach smoke автоматически).
При обновлениях проверять транзитивные зависимости и версии Python/Node.
Перед эксплуатацией — ручная read-only разведка, затем подготовка одной
разрешённой карточки и отдельный согласованный zero-spend live smoke.
Никаких оплат или реальных объявлений в ходе данного аудита.
