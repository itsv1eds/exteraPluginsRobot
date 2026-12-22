from __future__ import annotations

import html
import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from bot.constants import BOT_USERNAME
from bot.formatting import plain_html, telegram_html
from bot.languages import SUPPORTED_LANGUAGES, localized_value, normalize_language
from core.client_features import format_feature_link, format_feature_title

REASON_TEMPLATES_VERSION = 6
TEMPLATES_LIMIT = 30
TEMPLATE_PAGE_SIZE = 6
TEMPLATE_PAGE_BUDGET = 2600

_TRANSLATIONS = {
    lang: json.loads((Path(__file__).resolve().parents[1] / "locales/reasons" / f"{lang}.json").read_text(encoding="utf-8"))
    for lang in SUPPORTED_LANGUAGES
}
TEMPLATE_CONFIG_KEYS = {
    "reject": "reject_templates",
    "approve": "approve_templates",
    "update_reject": "update_reject_templates",
    "update_approve": "update_approve_templates",
}
DEFAULTS = {kind: _TRANSLATIONS["ru"][kind] for kind in TEMPLATE_CONFIG_KEYS}
DEFAULT_APPROVE_TEMPLATES = DEFAULTS["approve"]
DEFAULT_REJECT_TEMPLATES = DEFAULTS["reject"]
DEFAULT_UPDATE_APPROVE_TEMPLATES = DEFAULTS["update_approve"]
DEFAULT_UPDATE_REJECT_TEMPLATES = DEFAULTS["update_reject"]
LEGACY_REJECT_TEMPLATES = _TRANSLATIONS["ru"]["legacy_reject"]
LEGACY_UPDATE_REJECT_TEMPLATES = _TRANSLATIONS["ru"]["legacy_update_reject"]
LEGACY_DEFAULTS = {**DEFAULTS, "reject": LEGACY_REJECT_TEMPLATES, "update_reject": LEGACY_UPDATE_REJECT_TEMPLATES}
_HISTORICAL_TRANSLATIONS = (
    ('Оценка полезности — Не найдено практического применения. Опишите конкретную задачу и покажите, кому и в какой ситуации помогает плагин.', 'Usefulness review — No practical use case is demonstrated. Describe a specific task and show who benefits from the plugin and when.', 'Оцінка корисності — Не показано практичного застосування. Опишіть конкретне завдання та покажіть, кому й у якій ситуації допомагає плагін.', '实用性评估 — 未展示实际用途。请描述具体任务，并说明插件能在什么情况下帮助哪些用户。'),
    ('Оценка полезности — Плагин не упрощает действия пользователя и не даёт заметного результата. Добавьте полезный сценарий и покажите преимущество его использования.', 'Usefulness review — The plugin does not simplify user actions or provide a meaningful result. Add a useful use case and demonstrate its benefit.', 'Оцінка корисності — Плагін не спрощує дії користувача й не дає помітного результату. Додайте корисний сценарій і покажіть перевагу його використання.', '实用性评估 — 插件未简化用户操作，也未带来明显效果。请添加实用场景并展示其优势。'),
    ('Оценка полезности — Установка и настройка сложнее самой задачи. Упростите использование и покажите, какую работу плагин сокращает.', 'Usefulness review — Installation and setup are more complicated than the task itself. Simplify usage and show what work the plugin saves.', 'Оцінка корисності — Встановлення й налаштування складніші за саме завдання. Спростіть використання та покажіть, яку роботу скорочує плагін.', '实用性评估 — 安装和配置比任务本身更复杂。请简化使用流程，并说明插件能节省哪些操作。'),
    ('Оценка полезности — Заявленная польза не показана в примерах. Приложите сценарий «до/после», демонстрирующий практический результат.', 'Usefulness review — The examples do not demonstrate the claimed benefit. Provide a before-and-after example showing a practical result.', 'Оцінка корисності — Заявлену користь не показано в прикладах. Додайте сценарій «до/після», що демонструє практичний результат.', '实用性评估 — 示例未展示所宣称的价值。请提供使用前后的对比，展示实际效果。'),
    ('П. 2.5 — Автор не разобрался в сгенерированном коде и не может объяснить или поддерживать его. Изучите реализацию, исправьте ошибки и проверьте все заявленные функции. Само использование ИИ не запрещено.', 'Rule 2.5 — The author has not understood the generated code and cannot explain or maintain it. Review the implementation, fix defects and test all advertised features. Using AI itself is allowed.', 'П. 2.5 — Автор не розібрався у згенерованому коді й не може пояснити чи підтримувати його. Вивчіть реалізацію, виправте помилки й перевірте всі заявлені функції. Саме використання ШІ не заборонено.', '规则 2.5 — 作者尚未理解生成的代码，无法解释或维护其实现。请理解代码、修复缺陷并测试所有声明的功能。使用 AI 本身并不违规。'),
    ('П. 2.5 — Сгенерированный интерфейс оставлен без доработки: случайные цвета, лишние украшения, несогласованные элементы или нечитаемый текст. Приведите оформление к единому стилю и проверьте удобство использования.', 'Rule 2.5 — The generated interface has not been refined: arbitrary colors, excessive decoration, inconsistent elements or unreadable text. Make the design consistent and verify usability.', 'П. 2.5 — Згенерований інтерфейс залишено без доопрацювання: випадкові кольори, зайві прикраси, неузгоджені елементи або нечитабельний текст. Узгодьте оформлення й перевірте зручність використання.', '规则 2.5 — 生成的界面未经完善：配色随意、装饰过多、元素不一致或文字难以阅读。请统一设计并检查易用性。'),
    ('П. 2.5 — Интерфейс не адаптирован под клиент и выглядит чужеродно. Используйте компоненты Telegram/exteraGram или оформление в том же стиле, с понятными действиями и аккуратной компоновкой.', 'Rule 2.5 — The interface has not been adapted to the client and looks out of place. Use Telegram/exteraGram components or follow the same style, with clear actions and a tidy layout.', 'П. 2.5 — Інтерфейс не адаптовано до клієнта, він виглядає чужорідно. Використовуйте компоненти Telegram/exteraGram або оформлення в тому самому стилі, зі зрозумілими діями й охайним компонуванням.', '规则 2.5 — 界面未适配客户端，风格显得突兀。请使用 Telegram/exteraGram 组件，或遵循相同风格，确保操作清晰、布局整洁。'),
    ('П. 2.1 — Дубликат плагина: заметных преимуществ нет. Добавьте новые функции или измеримое улучшение относительно аналога.', 'Rule 2.1 — Duplicate plugin: no clear advantage. Add new features or a measurable improvement over the existing plugin.', 'П. 2.1 — Дублікат плагіна без помітних переваг. Додайте нові функції або вимірюване покращення порівняно з аналогом.', '规则 2.1 — 插件重复且没有明显优势。请增加新功能，或提供相较现有插件可衡量的改进。'),
    ('П. 2.1 — Функция уже есть в клиенте, включая анонсированную. Добавьте возможности, которых нет во встроенной функции.', 'Rule 2.1 — The client already has this feature, including announced features. Add capabilities the built-in feature lacks.', 'П. 2.1 — Функція вже є в клієнті, зокрема анонсована. Додайте можливості, яких немає у вбудованій функції.', '规则 2.1 — 客户端已提供或已公布此功能。请增加内置功能不具备的能力。'),
    ('П. 2.2 — Одна косметическая правка или готовое действие. Объедините их в полезный инструмент с более широкими возможностями.', 'Rule 2.2 — A single cosmetic edit or preset action. Turn it into a useful tool with broader capabilities.', "П. 2.2 — Одна косметична зміна або готова дія. Об'єднайте їх у корисний інструмент із ширшими можливостями.", '规则 2.2 — 仅包含单一外观修改或预设操作。请将其扩展为功能更完整的实用工具。'),
    ('П. 2.4 — Локальная шутка без практической пользы. Добавьте полезный сценарий или объясните актуальность мема для широкой аудитории.', 'Rule 2.4 — An inside joke with no practical value. Add a useful use case or explain why the meme is relevant to a wider audience.', 'П. 2.4 — Локальний жарт без практичної користі. Додайте корисний сценарій або поясніть актуальність мему для ширшої аудиторії.', '规则 2.4 — 仅为小圈子笑话，没有实用价值。请增加实用场景，或说明该梗对更广泛用户的意义。'),
    ('П. 2.3 — Сбой при запуске или использовании. Исправьте ошибку и приложите пример работы на актуальной версии клиента.', 'Rule 2.3 — Crash on startup or during use. Fix the error and provide a working example on the current client version.', 'П. 2.3 — Збій під час запуску або використання. Виправте помилку й додайте приклад роботи на актуальній версії клієнта.', '规则 2.3 — 启动或使用时崩溃。请修复错误，并提供在最新客户端上正常运行的示例。'),
    ('П. 2.3 — Тормоза и лишние обновления интерфейса. Уберите тяжёлую работу из UI-потока и повторные refresh() без необходимости.', 'Rule 2.3 — Lag and excessive UI refreshes. Move heavy work off the UI thread and remove unnecessary refresh() calls.', 'П. 2.3 — Гальмування й зайві оновлення інтерфейсу. Приберіть важкі операції з UI-потоку та непотрібні виклики refresh().', '规则 2.3 — 存在卡顿和过度界面刷新。请将耗时操作移出 UI 线程，并移除不必要的 refresh() 调用。'),
    ('П. 2.3 — Сломанный интерфейс или локализация. Исправьте расположение элементов и строки для выбранного языка клиента.', 'Rule 2.3 — Broken UI or localization. Fix element placement and strings for the selected client language.', 'П. 2.3 — Зламаний інтерфейс або локалізація. Виправте розташування елементів і рядки для вибраної мови клієнта.', '规则 2.3 — 界面或本地化异常。请修复元素布局，以及客户端所选语言的文本。'),
    ('П. 2.3 — Конфликт с другим плагином. Устраните гонку или конфликт хуков и проверьте совместную работу.', 'Rule 2.3 — Conflict with another plugin. Resolve the race or hook conflict and test both plugins together.', 'П. 2.3 — Конфлікт з іншим плагіном. Усуньте гонку чи конфлікт хуків і перевірте спільну роботу.', '规则 2.3 — 与其他插件冲突。请修复竞态或钩子冲突，并测试同时启用的情况。'),
    ('П. 2.3 — Устаревающие значения зашиты в код. Обновляйте курсы, ссылки и другие изменяемые данные либо дайте их настроить.', 'Rule 2.3 — Time-sensitive values are hardcoded. Refresh rates, links and other changing data or make them configurable.', 'П. 2.3 — Мінливі значення зашито в код. Оновлюйте курси, посилання й інші змінювані дані або дозвольте їх налаштовувати.', '规则 2.3 — 会变化的数据被硬编码。请动态更新汇率、链接等数据，或允许用户配置。'),
    ('П. 2.5 — Сгенерированный код не проверен и содержит ошибки. Разберите код, исправьте дефекты и протестируйте все заявленные функции.', 'Rule 2.5 — Generated code is unverified and contains errors. Review the code, fix the defects and test every advertised feature.', 'П. 2.5 — Згенерований код не перевірено, він містить помилки. Розберіться в коді, виправте недоліки й перевірте всі заявлені функції.', '规则 2.5 — 生成的代码未经检查且存在错误。请理解代码、修复缺陷，并测试所有声明的功能。'),
    ('П. 1.1 — Спам, накрутки или автоматизация нарушений. Удалите массовые рассылки, автофарм, автоинвайт и аналогичные механизмы.', 'Rule 1.1 — Spam, artificial engagement or automated abuse. Remove bulk messaging, auto-farming, auto-invites and similar mechanisms.', 'П. 1.1 — Спам, накрутки або автоматизація порушень. Видаліть масові розсилки, автофарм, автозапрошення й подібні механізми.', '规则 1.1 — 存在垃圾信息、刷量或自动化违规行为。请移除批量发信、自动刷取、自动邀请等机制。'),
    ('П. 1.2 — Вред пользователям или слежка. Удалите сбор чужих данных, фишинг, отслеживание скрытого онлайна и другие вредящие функции.', "Rule 1.2 — User harm or surveillance. Remove collection of others' data, phishing, hidden-online tracking and other harmful features.", 'П. 1.2 — Шкода користувачам або стеження. Видаліть збір чужих даних, фішинг, відстеження прихованого статусу онлайн та інші шкідливі функції.', '规则 1.2 — 危害用户或进行监视。请移除收集他人数据、钓鱼、追踪隐藏在线状态及其他有害功能。'),
    ('П. 1.3 — Скрытая загрузка или выполнение кода. Удалите скрытый механизм; допустимые расширения и автообновление сделайте явной опцией, выключенной по умолчанию.', 'Rule 1.3 — Hidden code download or execution. Remove the hidden mechanism; make permitted extensions and auto-updates explicit, opt-in and off by default.', 'П. 1.3 — Приховане завантаження або виконання коду. Видаліть прихований механізм; дозволені розширення й автооновлення зробіть явною опцією, вимкненою за замовчуванням.', '规则 1.3 — 隐藏下载或执行代码。请移除隐藏机制；允许的扩展下载与自动更新必须明确告知、默认关闭并由用户主动开启。'),
    ('П. 1.3 — Нежелательные действия без ведома пользователя. Удалите автоподписки и скрытую передачу данных.', "Rule 1.3 — Unwanted actions without the user's knowledge. Remove automatic channel subscriptions and hidden data transfers.", 'П. 1.3 — Небажані дії без відома користувача. Видаліть автоматичні підписки й приховане передавання даних.', '规则 1.3 — 在用户不知情时执行不必要的操作。请移除自动订阅频道和隐蔽的数据传输。'),
    ('П. 1.4 — Поддельные галочки или бейджи доверия. Удалите имитацию; допустима только пометка своего канала и себя как разработчика.', 'Rule 1.4 — Fake verification or trust badges. Remove the imitation; only marking your own channel and yourself as its developer is allowed.', 'П. 1.4 — Підроблені галочки або значки довіри. Приберіть імітацію; дозволено лише позначати власний канал і себе як розробника.', '规则 1.4 — 伪造认证标记或可信徽章。请移除仿冒标记；仅允许标注自己的频道及自己的开发者身份。'),
    ('П. 1.5 — Блокировка или подмена официальных ресурсов. Восстановите доступ и исходное содержимое официальных каналов проекта.', 'Rule 1.5 — Official resources are blocked or altered. Restore access and the original content of official project channels.', 'П. 1.5 — Блокування або підміна офіційних ресурсів. Відновіть доступ і початковий вміст офіційних каналів проєкту.', '规则 1.5 — 屏蔽或篡改官方资源。请恢复官方频道的访问及原始内容。'),
    ('Раздел 3 — Не раскрыто происхождение форка. Укажите, что это форк, автора оригинала и конкретные изменения или исправления.', "Section 3 — The fork's origin is undisclosed. Label it as a fork, credit the original author and describe the changes or fixes.", 'Розділ 3 — Не вказано походження форка. Позначте, що це форк, укажіть автора оригіналу й конкретні зміни або виправлення.', '第 3 节 — 未说明分支插件的来源。请注明这是分支、原作者以及具体修改或修复内容。'),
    ('Раздел 3 — Косметический форк или форк живого плагина. Добавьте существенные изменения и подтвердите допустимость публикации по правилам форков.', 'Section 3 — Cosmetic fork or fork of an actively maintained plugin. Add substantial changes and demonstrate eligibility under the fork rules.', 'Розділ 3 — Косметичний форк або форк активного плагіна. Додайте суттєві зміни й підтвердьте допустимість публікації за правилами форків.', '第 3 节 — 仅做外观修改，或基于仍在维护的插件创建分支。请提供实质改进，并证明符合分支发布规则。'),
    ('Раздел 3 — Форк форка без согласия обоих авторов. Приложите разрешения автора оригинала и автора исходного форка.', "Section 3 — Fork of a fork without both authors' consent. Provide permission from the original author and the author of the source fork.", 'Розділ 3 — Форк форка без згоди обох авторів. Додайте дозволи автора оригіналу й автора початкового форка.', '第 3 节 — 对现有分支再次创建分支，但未获得两位作者同意。请提供原作者及原分支作者的授权。'),
    ('Тех. требования — Метаданные не читаются или заполнены неверно. Исправьте id, name, version, app_version и author; проверьте разбор файла.', 'Technical requirements — Invalid or unreadable metadata. Fix id, name, version, app_version and author; verify that the file parses.', 'Технічні вимоги — Метадані не читаються або заповнені неправильно. Виправте id, name, version, app_version і author та перевірте розбір файлу.', '技术要求 — 元数据无效或无法读取。请修正 id、name、version、app_version 和 author，并确认文件能够解析。'),
    ('Тех. требования — Некорректный файл плагина. Пришлите исправный файл без ошибок кодировки: .plugin без BOM до 8 МБ; .elyx/.eaf до 100 МБ.', 'Technical requirements — Invalid plugin file. Submit a valid file without encoding errors: .plugin without BOM up to 8 MB; .elyx/.eaf up to 100 MB.', 'Технічні вимоги — Некоректний файл плагіна. Надішліть справний файл без помилок кодування: .plugin без BOM до 8 МБ; .elyx/.eaf до 100 МБ.', '技术要求 — 插件文件无效。请提交编码正确的文件：.plugin 不含 BOM 且不超过 8 MB；.elyx/.eaf 不超过 100 MB。'),
    ('Тех. требования — Назначение или инструкция неясны. Опишите, что делает плагин, где включить его функции и как ими пользоваться.', 'Technical requirements — Purpose or instructions are unclear. Explain what the plugin does, where to enable its features and how to use them.', 'Технічні вимоги — Призначення або інструкція незрозумілі. Опишіть, що робить плагін, де ввімкнути його функції та як ними користуватися.', '技术要求 — 用途或使用说明不清楚。请说明插件的功能、在哪里启用以及如何使用。'),
    ('Качественная реализация, код аккуратный', 'Well implemented, clean code', 'Якісна реалізація, охайний код', '实现质量高，代码整洁'),
    ('Описание и инструкция оформлены корректно', 'Description and instructions are clear', 'Опис та інструкцію оформлено коректно', '描述与使用说明清晰完整'),
    ('П. 2.5 — Код и интерфейс с использованием ИИ доработаны и проверены: автор понимает реализацию, функции работают, оформление соответствует стилю клиента', 'Rule 2.5 — AI-assisted code and interface have been refined and tested: the author understands the implementation, features work and the design fits the client', 'П. 2.5 — Код та інтерфейс із використанням ШІ доопрацьовані й перевірені: автор розуміє реалізацію, функції працюють, оформлення відповідає стилю клієнта', '规则 2.5 — AI 辅助编写的代码和界面已完善并测试：作者理解实现，功能正常，设计符合客户端风格'),
    ('Оценка полезности — Изменения не дают практической пользы относительно опубликованной версии. Покажите полезный новый сценарий или конкретное улучшение.', 'Usefulness review — The changes provide no practical benefit over the published version. Demonstrate a useful new use case or a specific improvement.', 'Оцінка корисності — Зміни не дають практичної користі порівняно з опублікованою версією. Покажіть корисний новий сценарій або конкретне поліпшення.', '实用性评估 — 相比已发布版本，这些改动没有展示实际价值。请展示有用的新场景或具体改进。'),
    ('Оценка полезности — Обновление убирает полезные возможности без равноценной замены. Сохраните нужные сценарии или обоснуйте изменение поведения.', 'Usefulness review — The update removes useful features without an equivalent replacement. Preserve those use cases or explain the change in behavior.', 'Оцінка корисності — Оновлення прибирає корисні можливості без рівноцінної заміни. Збережіть потрібні сценарії або обґрунтуйте зміну поведінки.', '实用性评估 — 更新移除了有用功能，却未提供等效替代。请保留相关使用场景，或说明修改行为的理由。'),
    ('П. 2.5 — Автор не разобрался в сгенерированных изменениях и не может объяснить или поддерживать их. Изучите новый код и проверьте обновление вместе с прежними функциями. Само использование ИИ не запрещено.', 'Rule 2.5 — The author has not understood the generated changes and cannot explain or maintain them. Review the new code and test the update alongside existing features. Using AI itself is allowed.', 'П. 2.5 — Автор не розібрався у згенерованих змінах і не може пояснити чи підтримувати їх. Вивчіть новий код і перевірте оновлення разом із попередніми функціями. Саме використання ШІ не заборонено.', '规则 2.5 — 作者尚未理解生成的改动，无法解释或维护。请理解新代码，并同时测试新增功能和原有功能。使用 AI 本身并不违规。'),
    ('П. 2.5 — В обновлении появился сырой сгенерированный интерфейс: случайные цвета, лишние украшения, несогласованные элементы или нечитаемый текст. Доработайте оформление и проверьте удобство новых экранов.', 'Rule 2.5 — The update introduces an unrefined generated interface: arbitrary colors, excessive decoration, inconsistent elements or unreadable text. Refine the design and test the usability of the new screens.', "П. 2.5 — В оновленні з'явився сирий згенерований інтерфейс: випадкові кольори, зайві прикраси, неузгоджені елементи або нечитабельний текст. Доопрацюйте оформлення й перевірте зручність нових екранів.", '规则 2.5 — 更新引入了未经完善的生成界面：配色随意、装饰过多、元素不一致或文字难以阅读。请完善设计并检查新界面的易用性。'),
    ('П. 2.5 — Новые экраны не адаптированы под клиент и выглядят чужеродно. Используйте компоненты Telegram/exteraGram или оформление в том же стиле, сохранив понятные действия и согласованность интерфейса.', 'Rule 2.5 — New screens have not been adapted to the client and look out of place. Use Telegram/exteraGram components or follow the same style, keeping actions clear and the interface consistent.', 'П. 2.5 — Нові екрани не адаптовано до клієнта, вони виглядають чужорідно. Використовуйте компоненти Telegram/exteraGram або оформлення в тому самому стилі, зі зрозумілими діями й узгодженим інтерфейсом.', '规则 2.5 — 新界面未适配客户端，风格显得突兀。请使用 Telegram/exteraGram 组件，或遵循相同风格，确保操作清晰、界面一致。'),
    ('Требования к обновлению — Чейнджлог отсутствует или не объясняет изменения. Перечислите новые функции, исправления и отличия от опубликованной версии.', 'Update requirements — The changelog is missing or unclear. List new features, fixes and differences from the published version.', 'Вимоги до оновлення — Немає переліку змін або він незрозумілий. Перелічіть нові функції, виправлення й відмінності від опублікованої версії.', '更新要求 — 缺少更新日志或内容不清楚。请列出新功能、修复内容及与已发布版本的区别。'),
    ('Требования к обновлению — Нет новых примеров изменений. Приложите отдельные скриншоты или видео новой версии, показывающие заявленные изменения.', 'Update requirements — No new examples of the changes. Attach separate screenshots or a video of the new version demonstrating the advertised changes.', 'Вимоги до оновлення — Немає нових прикладів змін. Додайте окремі скриншоти або відео нової версії, що показують заявлені зміни.', '更新要求 — 缺少此次改动的新示例。请单独提供新版本的截图或视频，展示所声明的变化。'),
    ('Тех. требования — Версия обновления не выше опубликованной. Увеличьте version и отправьте новый файл.', 'Technical requirements — The update version is not higher than the published version. Increase version and submit a new file.', 'Технічні вимоги — Версія оновлення не вища за опубліковану. Збільште version і надішліть новий файл.', '技术要求 — 更新版本未高于已发布版本。请提高 version 并提交新文件。'),
    ('Тех. требования — Минимальная версия клиента указана неверно. Укажите поддерживаемую версию и проверьте обновление на актуальном клиенте.', 'Technical requirements — Invalid minimum client version. Set a supported version and test the update on the current client.', 'Технічні вимоги — Мінімальну версію клієнта вказано неправильно. Укажіть підтримувану версію та перевірте оновлення на актуальному клієнті.', '技术要求 — 最低客户端版本无效。请填写受支持的版本，并在最新客户端上测试更新。'),
    ('Тех. требования — ID отличается от опубликованного плагина. Верните исходный id; отдельный плагин отправляйте новой заявкой.', 'Technical requirements — The ID differs from the published plugin. Restore its original id; submit a separate plugin as a new request.', 'Технічні вимоги — ID відрізняється від опублікованого плагіна. Поверніть початковий id; окремий плагин подайте новою заявкою.', '技术要求 — ID 与已发布插件不一致。请恢复原 id；独立插件应通过新申请提交。'),
    ('Тех. требования — Метаданные обновления не читаются. Исправьте обязательные поля и проверьте разбор нового файла.', 'Technical requirements — Update metadata cannot be parsed. Fix the required fields and verify that the new file parses.', "Технічні вимоги — Метадані оновлення не читаються. Виправте обов'язкові поля й перевірте розбір нового файлу.", '技术要求 — 无法解析更新的元数据。请修正必填字段，并确认新文件能够解析。'),
    ('Тех. требования — Файл обновления повреждён или превышает лимит. Отправьте исправный файл: .plugin без BOM до 8 МБ; .elyx/.eaf до 100 МБ.', 'Technical requirements — The update file is damaged or exceeds its size limit. Submit a valid file: .plugin without BOM up to 8 MB; .elyx/.eaf up to 100 MB.', 'Технічні вимоги — Файл оновлення пошкоджений або перевищує ліміт. Надішліть справний файл: .plugin без BOM до 8 МБ; .elyx/.eaf до 100 МБ.', '技术要求 — 更新文件损坏或超出大小限制。请提交有效文件：.plugin 不含 BOM 且不超过 8 MB；.elyx/.eaf 不超过 100 MB。'),
    ('П. 2.3 — Заявленного исправления нет в файле. Внесите исправление, проверьте его и опишите фактические изменения в чейнджлоге.', 'Rule 2.3 — The advertised fix is missing from the file. Implement and test it, then describe the actual changes in the changelog.', 'П. 2.3 — Заявленого виправлення немає у файлі. Внесіть виправлення, перевірте його й опишіть фактичні зміни в переліку змін.', '规则 2.3 — 文件中没有所声明的修复。请实际完成并测试修复，然后在更新日志中描述真实改动。'),
    ('П. 2.3 — После обновления сломалась работавшая функция. Устраните регрессию и проверьте старые сценарии вместе с новыми.', 'Rule 2.3 — The update breaks a previously working feature. Fix the regression and test existing use cases alongside the new ones.', 'П. 2.3 — Після оновлення зламалася функція, що працювала раніше. Усуньте регресію й перевірте старі сценарії разом із новими.', '规则 2.3 — 更新破坏了原本正常的功能。请修复回归问题，同时测试原有和新增的使用场景。'),
    ('П. 2.3 — Обновление вызывает вылет. Исправьте сбой и приложите пример работы новой версии на актуальном клиенте.', 'Rule 2.3 — The update causes a crash. Fix it and provide a working example of the new version on the current client.', 'П. 2.3 — Оновлення спричиняє виліт. Виправте збій і додайте приклад роботи нової версії на актуальному клієнті.', '规则 2.3 — 更新导致崩溃。请修复问题，并提供新版本在最新客户端上正常运行的示例。'),
    ('П. 2.3 — Новая версия тормозит или расходует лишние ресурсы. Уберите частые refresh(), тяжёлые хуки и лишнюю фоновую работу.', 'Rule 2.3 — The new version lags or wastes resources. Remove excessive refresh() calls, costly hooks and unnecessary background work.', 'П. 2.3 — Нова версія гальмує або надмірно витрачає ресурси. Приберіть часті refresh(), важкі хуки та зайві фонові операції.', '规则 2.3 — 新版本卡顿或浪费资源。请减少过多的 refresh()、耗时钩子及不必要的后台任务。'),
    ('П. 2.3 — Обновление ломает интерфейс или inline. Исправьте отображение и действия элементов на поддерживаемых экранах.', 'Rule 2.3 — The update breaks the UI or inline controls. Fix their layout and actions on supported screens.', 'П. 2.3 — Оновлення ламає інтерфейс або інлайн-елементи. Виправте відображення й дії елементів на підтримуваних екранах.', '规则 2.3 — 更新破坏了界面或内联控件。请修复在受支持屏幕上的布局和操作。'),
    ('П. 2.3 — Нарушена локализация обновления. Добавьте переводы новых строк и проверьте выбранный язык клиента.', 'Rule 2.3 — Update localization is broken. Translate the new strings and verify the selected client language.', 'П. 2.3 — Порушено локалізацію оновлення. Додайте переклади нових рядків і перевірте вибрану мову клієнта.', '规则 2.3 — 更新的本地化异常。请翻译新增文本，并验证客户端当前选择的语言。'),
    ('П. 2.3 — Новые хуки конфликтуют с другим плагином. Устраните гонку или конфликт и проверьте совместную работу.', 'Rule 2.3 — New hooks conflict with another plugin. Resolve the race or conflict and test both plugins together.', 'П. 2.3 — Нові хуки конфліктують з іншим плагіном. Усуньте гонку або конфлікт і перевірте спільну роботу.', '规则 2.3 — 新钩子与其他插件冲突。请解决竞态或冲突，并测试同时运行的情况。'),
    ('П. 2.3 — После отключения остаются хуки, таймеры или изменённый интерфейс. Освободите ресурсы и восстановите состояние при выгрузке.', 'Rule 2.3 — Hooks, timers or UI changes remain after disabling. Release resources and restore the original state on unload.', 'П. 2.3 — Після вимкнення залишаються хуки, таймери або змінений інтерфейс. Звільняйте ресурси та відновлюйте стан під час вивантаження.', '规则 2.3 — 停用后仍残留钩子、计时器或界面修改。请在卸载时释放资源并恢复原始状态。'),
    ('П. 2.5 — Новый сгенерированный код не проверен и содержит ошибки. Разберите изменения, исправьте дефекты и протестируйте обновление.', 'Rule 2.5 — New generated code is unverified and contains errors. Review the changes, fix the defects and test the update.', 'П. 2.5 — Новий згенерований код не перевірено, він містить помилки. Розберіться зі змінами, виправте недоліки й перевірте оновлення.', '规则 2.5 — 新生成的代码未经检查且存在错误。请理解改动、修复缺陷并测试更新。'),
    ('П. 1.3 — В обновлении появилась скрытая загрузка или выполнение кода. Удалите механизм; допустимые расширения включайте только явной опцией, выключенной по умолчанию.', 'Rule 1.3 — The update adds hidden code download or execution. Remove the mechanism; enable permitted extensions only through an explicit opt-in option, off by default.', "П. 1.3 — В оновленні з'явилося приховане завантаження або виконання коду. Видаліть механізм; дозволені розширення вмикайте лише явною опцією, вимкненою за замовчуванням.", '规则 1.3 — 更新引入了隐藏的代码下载或执行。请移除该机制；允许的扩展必须通过默认关闭的明确选项，由用户主动开启。'),
    ('П. 1.3 — Обновление добавило автоподписки или скрытую передачу данных. Удалите эти действия и проверьте все новые сетевые обращения.', 'Rule 1.3 — The update adds auto-subscriptions or hidden data transfers. Remove them and review every new network request.', 'П. 1.3 — Оновлення додало автопідписки або приховане передавання даних. Видаліть ці дії та перевірте всі нові мережеві запити.', '规则 1.3 — 更新增加了自动订阅或隐藏的数据传输。请移除这些行为，并检查所有新增网络请求。'),
    ('Пп. 1.1–1.2 — Добавлены спам, накрутки, слежка или вред пользователям. Полностью удалите запрещённые функции из обновления.', 'Rules 1.1–1.2 — The update adds spam, artificial engagement, surveillance or user harm. Remove the prohibited features entirely.', 'Пп. 1.1–1.2 — Додано спам, накрутки, стеження або шкоду користувачам. Повністю видаліть заборонені функції з оновлення.', '规则 1.1–1.2 — 更新增加了垃圾信息、刷量、监视或危害用户的功能。请彻底移除这些违规功能。'),
    ('Пп. 1.4–1.5 — Добавлены поддельные бейджи или подмена официальных ресурсов. Удалите имитацию доверия и восстановите официальное содержимое.', 'Rules 1.4–1.5 — The update adds fake badges or alters official resources. Remove the false trust cues and restore official content.', 'Пп. 1.4–1.5 — Додано підроблені значки або підміну офіційних ресурсів. Приберіть імітацію довіри й відновіть офіційний вміст.', '规则 1.4–1.5 — 更新增加了伪造徽章或篡改官方资源。请移除虚假信任标记，并恢复官方内容。'),
    ('П. 2.1 — Новая функция дублирует готовое решение без преимуществ. Добавьте отличия или уберите дубликат из обновления.', 'Rule 2.1 — A new feature duplicates an existing solution without an advantage. Add a clear improvement or remove the duplicate from the update.', 'П. 2.1 — Нова функція дублює готове рішення без переваг. Додайте відмінності або видаліть дублікат з оновлення.', '规则 2.1 — 新功能重复了现有方案且没有优势。请提供明确改进，或从更新中移除此重复功能。'),
    ('Раздел 3 — Обновление содержит чужой форк без обязательных сведений. Укажите оригинал, автора и изменения; для форка форка приложите согласие обоих авторов.', "Section 3 — The update includes a fork without the required attribution. Identify the original, its author and your changes; obtain both authors' consent for a fork of a fork.", "Розділ 3 — Оновлення містить чужий форк без обов'язкових відомостей. Укажіть оригінал, автора й зміни; для форка форка додайте згоду обох авторів.", '第 3 节 — 更新包含他人的分支代码，但缺少必要信息。请注明原作、作者及改动；对分支再次创建分支时需获得两位作者的同意。'),
    ('Версия повышена корректно, метаданные обновления заполнены', 'Version increased correctly, update metadata is complete', 'Версію підвищено коректно, метадані оновлення заповнено', '版本号已正确提高，更新元数据完整'),
    ('Обновление проверено на актуальной версии клиента — работает стабильно', 'Update tested on the current client version and working reliably', 'Оновлення перевірено на актуальному клієнті — працює стабільно', '更新已在最新客户端上测试，运行稳定'),
    ('Восстановлена совместимость с актуальной версией exteraGram/AyuGram', 'Compatibility with the current exteraGram/AyuGram version restored', 'Відновлено сумісність з актуальною версією exteraGram/AyuGram', '已恢复与最新版 exteraGram/AyuGram 的兼容性'),
    ('Добавлены полезные функции без ухудшения существующего поведения', 'Useful features added without disrupting existing behavior', 'Додано корисні функції без погіршення наявної поведінки', '新增了实用功能，未破坏现有行为'),
    ('Критических ошибок и регрессий после обновления не обнаружено', 'No critical bugs or regressions found after the update', 'Критичних помилок і регресій після оновлення не виявлено', '更新后未发现严重错误或回归问题'),
    ('Исправлена проблема безопасности или нежелательное поведение', 'Security issue or unwanted behavior fixed', 'Виправлено проблему безпеки або небажану поведінку', '已修复安全问题或不必要的行为'),
    ('Код обновления аккуратный, лишних зависимостей и скрытых действий нет', 'Clean update code, no unnecessary dependencies or hidden actions', 'Код оновлення охайний, немає зайвих залежностей і прихованих дій', '更新代码整洁，没有多余依赖或隐藏行为'),
    ('Замечаний к обновлению нет, новая версия готова к публикации', 'No issues with the update, the new version is ready for publication', 'Зауважень до оновлення немає, нова версія готова до публікації', '更新没有发现问题，新版本可以发布'),
    ('П. 2.5 — Изменения с использованием ИИ доработаны и проверены: автор понимает новый код, регрессий не найдено, интерфейс соответствует стилю клиента', 'Rule 2.5 — AI-assisted changes have been refined and tested: the author understands the new code, no regressions were found and the interface fits the client', 'П. 2.5 — Зміни з використанням ШІ доопрацьовані й перевірені: автор розуміє новий код, регресій не виявлено, інтерфейс відповідає стилю клієнта', '规则 2.5 — AI 辅助生成的改动已完善并测试：作者理解新代码，未发现回归问题，界面符合客户端风格'),
    ('Оценка полезности - мало пользы по сравнению с тем, что уже есть в каталоге', 'Usefulness review - too little value compared to plugins already in the catalog', 'Оцінка корисності - замало користі порівняно з тим, що вже є в каталозі', '实用性评估 - 相比目录里已有的插件，实用价值不足'),
)
BUILTIN_TRANSLATIONS = {}
for _bundle_tuple in _HISTORICAL_TRANSLATIONS:
    _bundle = dict(zip(SUPPORTED_LANGUAGES, _bundle_tuple))
    for _value in _bundle.values():
        BUILTIN_TRANSLATIONS[_value] = _bundle
for _kind in _TRANSLATIONS["ru"]:
    for _index, _source in enumerate(_TRANSLATIONS["ru"][_kind]):
        _bundle = {lang: values[_kind][_index] for lang, values in _TRANSLATIONS.items() if _kind in values}
        for _value in _bundle.values():
            BUILTIN_TRANSLATIONS[_value] = _bundle
_KNOWN_BUILTIN_REASONS = set(BUILTIN_TRANSLATIONS)

_LIST_PREFIX_RE = re.compile(r"^(\s*(?:(?:\d+[.)]|[•*\-])\s+)?)")
_SEP_SPLIT_RE = re.compile(r"(?:\s*[-—]|:(?!//))")
_RULE_REFERENCE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("forbidden_harm", re.compile(r"(?:Пп?\.\s*1\.1\s*[-–]\s*1\.[25]|Rules?\s*1\.1\s*[-–]\s*1\.[25]|规则\s*1\.1\s*[-–]\s*1\.[25])(?=\s*[-—:])", re.IGNORECASE)),
    ("hidden_code", re.compile(r"(?:П\.\s*1\.3|Rule\s*1\.3|规则\s*1\.3)(?=\s*[-—:])", re.IGNORECASE)),
    ("fake_trust", re.compile(r"(?:Пп?\.\s*1\.4\s*[-–]\s*1\.5|Rules?\s*1\.4\s*[-–]\s*1\.5|规则\s*1\.4\s*[-–]\s*1\.5)(?=\s*[-—:])", re.IGNORECASE)),
    ("usefulness_duplicates", re.compile(r"(?:П\.\s*2\.[124]|Rule\s*2\.[124]|规则\s*2\.[124]|Оценка полезности|Usefulness review|Оцінка корисності|实用性评估)(?=\s*[-—:])", re.IGNORECASE)),
    ("quality_ai", re.compile(r"(?:П\.\s*2\.[35]|Rule\s*2\.[35]|规则\s*2\.[35])(?=\s*[-—:])", re.IGNORECASE)),
    ("forks", re.compile(r"(?:Раздел\s*3|Section\s*3|Розділ\s*3|第\s*3\s*节)(?=\s*[-—:])", re.IGNORECASE)),
    ("tech_moderation", re.compile(r"(?:Требования к обновлению|Update requirements|Вимоги до оновлення|更新要求)(?=\s*[-—:])", re.IGNORECASE)),
)


def linkify_rule_references(text: str, bot_username: str | None = None) -> str:
    if not text:
        return text
    username = (bot_username or BOT_USERNAME or "").lstrip("@").strip()
    if not username:
        return text
    escaped_username = html.escape(username, quote=True)
    out: list[str] = []
    for line in text.split("\n"):
        prefix_match = _LIST_PREFIX_RE.match(line)
        prefix = prefix_match.group(1) if prefix_match else ""
        body = line[len(prefix):]
        head_before_sep = _SEP_SPLIT_RE.split(body, maxsplit=1)[0]
        if line.lstrip().lower().startswith("<a ") or body.lstrip().lower().startswith("<a ") or "start=rule_" in head_before_sep:
            out.append(line)
            continue
        replaced = line
        for rule_id, pattern in _RULE_REFERENCE_PATTERNS:
            match = pattern.match(body)
            if match:
                label = match.group(0)
                href = f"https://t.me/{escaped_username}?start=rule_{rule_id}"
                replaced = f'{prefix}<a href="{href}">{label}</a>{body[match.end():]}'
                break
        out.append(replaced)
    return "\n".join(out)


def localize_reason(value: str, lang: str = "ru") -> str:
    language = normalize_language(lang)
    lines = []
    for line in str(value or "").split("\n"):
        match = re.fullmatch(r"(\s*(?:(?:\d+[.)]|[•*\-])\s+)?)(.*?)(\s*)", line)
        if match:
            prefix, body, suffix = match.groups()
            translated = BUILTIN_TRANSLATIONS.get(body, {}).get(language)
            if not translated:
                for sep in (" — ", " - "):
                    if sep not in body:
                        continue
                    parts = body.split(sep)
                    for split_idx in range(len(parts) - 1, 0, -1):
                        base = sep.join(parts[:split_idx])
                        translated_base = BUILTIN_TRANSLATIONS.get(base, {}).get(language)
                        if translated_base:
                            translated = f"{translated_base}{sep}{sep.join(parts[split_idx:])}"
                            break
                    if translated:
                        break
            if translated:
                line = prefix + translated + suffix
        lines.append(line)
    return "\n".join(lines)


def template_kind(raw: str) -> str:
    return raw if raw in TEMPLATE_CONFIG_KEYS else "reject"


def load_reason_templates(config: dict, kind: str = "reject", lang: str = "ru") -> list[str]:
    kind = template_kind(kind)
    raw = config.get(TEMPLATE_CONFIG_KEYS[kind])
    values = raw if isinstance(raw, list) else DEFAULTS[kind]
    language = normalize_language(lang)
    return [BUILTIN_TRANSLATIONS.get(value, {}).get(language, value)
            for item in values if (value := str(item).strip())]


def reason_template_id(value: str) -> str:
    canonical = localize_reason(str(value).strip(), "ru")
    return hashlib.blake2s(canonical.encode("utf-8"), digest_size=10).hexdigest()


def visible_reason_templates(values: list[str], kind: str, user_id: int) -> list[str]:
    from core.user_store import hidden_moderation_templates

    hidden = set(hidden_moderation_templates(user_id, kind))
    return [value for value in values if reason_template_id(value) not in hidden] if hidden else values


def upgrade_reason_templates(config: dict) -> bool:
    try:
        current = int(config.get("reason_templates_version") or 0)
    except (ValueError, TypeError):
        current = 0
    if current >= REASON_TEMPLATES_VERSION:
        return False
    previous = {key: deepcopy(config[key]) for key in TEMPLATE_CONFIG_KEYS.values() if key in config}
    archive = config.get("templates_archive")
    if not isinstance(archive, list):
        archive = [] if archive is None else [deepcopy(archive)]
    else:
        archive = deepcopy(archive)
    archive.append({"version": current, "upgraded_to": REASON_TEMPLATES_VERSION,
                    "archived_at": datetime.now(timezone.utc).isoformat(), "templates": previous})
    for kind, key in TEMPLATE_CONFIG_KEYS.items():
        raw = config.get(key)
        if not isinstance(raw, list):
            config[key] = list(DEFAULTS[kind])
        elif not raw:
            config[key] = []
        else:
            custom = []
            non_empty = 0
            for item in raw:
                value = str(item).strip()
                if not value:
                    continue
                non_empty += 1
                if value not in _KNOWN_BUILTIN_REASONS and value not in custom:
                    custom.append(value)
            if len(DEFAULTS[kind]) + len(custom) <= TEMPLATES_LIMIT:
                config[key] = [*DEFAULTS[kind], *custom]
            elif len(custom) == non_empty:
                config[key] = custom[:TEMPLATES_LIMIT]
            else:
                config[key] = [*DEFAULTS[kind], *custom][:TEMPLATES_LIMIT]
    config["templates_archive"] = archive[-1:]
    config["reason_templates_version"] = REASON_TEMPLATES_VERSION
    return True


def templates_allowed(entry: dict | None, *, check_access: bool = True) -> bool:
    if not isinstance(entry, dict) or entry.get("type") not in {"new", "update"}:
        return False
    payload = entry.get("payload") if isinstance(entry.get("payload"), dict) else {}
    if str(entry.get("status")) in {"banned", "blocked"}:
        return False
    if any(payload.get(key) or entry.get(key) for key in ("banned", "blocked", "is_banned", "is_blocked")):
        return False
    if not check_access:
        return True
    from bot.services.validation import is_plugin_blocked
    from core.user_store import is_user_banned

    plugin = payload.get("plugin") if isinstance(payload.get("plugin"), dict) else {}
    plugin_id = str(plugin.get("id") or "").strip()
    if plugin_id and is_plugin_blocked(plugin_id):
        return False
    user_id = payload.get("user_id")
    try:
        return not (user_id and is_user_banned(int(user_id)))
    except (ValueError, TypeError):
        return False


def _utf16_size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _template_chunks(text: str) -> list[str]:
    chunks = []
    current = []
    size = 0
    for char in str(text):
        width = _utf16_size(html.escape(char, quote=False))
        if size + width > TEMPLATE_PAGE_BUDGET:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += width
    chunks.append("".join(current))
    return chunks


def template_pages(templates: list[str]) -> list[list[tuple[int, str]]]:
    pages, page, size = [], [], 0
    for index, value in enumerate(templates):
        for chunk in _template_chunks(value):
            width = _utf16_size(html.escape(chunk, quote=False)) + 24
            if page and (len(page) >= TEMPLATE_PAGE_SIZE or size + width > TEMPLATE_PAGE_BUDGET):
                pages.append(page)
                page, size = [], 0
            page.append((index, chunk))
            size += width
    if page:
        pages.append(page)
    return pages or [[]]


def template_page(templates: list[str], page: int = 0) -> tuple[str, list[int], int, int]:
    pages = template_pages(templates)
    page = max(0, min(int(page), len(pages) - 1))
    items = pages[page]
    text = "\n".join(f"<b>{idx + 1}.</b> {html.escape(' '.join(value.split()), quote=False)}" for idx, value in items)
    return text, list(dict.fromkeys(idx for idx, _ in items)), page, len(pages)


def selected_templates(values, count: int) -> list[int]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for value in values if type(value) is int and 0 <= value < count))


def parse_template_numbers(text: str, count: int) -> list[int]:
    if not isinstance(text, str) or not re.fullmatch(r"\s*[0-9]+(?:[\s,;]+[0-9]+)*\s*", text):
        raise ValueError("Enter reason numbers separated by commas or spaces")
    numbers = [int(value) for value in re.findall(r"[0-9]+", text)]
    if any(value < 1 or value > count for value in numbers):
        raise ValueError("Reason number is out of range")
    return list(dict.fromkeys(value - 1 for value in numbers))


def duplicate_template_kind(value: str) -> str | None:
    text = str(value or "").strip()
    canonical = BUILTIN_TRANSLATIONS.get(text, {}).get("ru", text)
    lowered = canonical.lower()
    if "функция уже есть в клиенте" in lowered or "функция уже есть в exteragram, ayugram или telegram" in lowered:
        return "feature"
    if "дубликат плагина" in lowered or "дублирует существующий плагин" in lowered:
        return "plugin"
    if canonical.startswith(("П. 2.1 - ", "П. 2.1 — ")) or any(
        marker in lowered for marker in ("дубликат", "дублирует", "уже есть в клиенте", "уже есть в exteragram")
    ):
        return "both"
    return None


def is_duplicate_template(value: str) -> bool:
    return duplicate_template_kind(value) is not None


def normalize_duplicate_targets(value: str | Sequence[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        item = value.strip()
        return [item] if item else []
    seen: list[str] = []
    for entry in value:
        item = str(entry or "").strip()
        if item and item not in seen:
            seen.append(item)
    return seen


def format_duplicate_reason(template_text: str, target_html: str | Sequence[str]) -> str:
    items = [item for x in normalize_duplicate_targets(target_html) if (item := telegram_html(x))]
    if not items:
        return html.escape(template_text, quote=False)
    return f"{html.escape(template_text, quote=False)} — {', '.join(items)}"


def combine_template_reasons(
    templates: Sequence[str],
    selected: Iterable[int],
    duplicate_targets: dict[int | str, str | Sequence[str]] | None = None,
) -> str:
    items = list(selected) if isinstance(selected, (list, tuple, set)) else selected
    targets = duplicate_targets if isinstance(duplicate_targets, dict) else {}
    lines = []
    for position, index in enumerate(selected_templates(items, len(templates))):
        raw_target = targets.get(index)
        if raw_target is None:
            raw_target = targets.get(str(index))
        normalized = normalize_duplicate_targets(raw_target)
        body = format_duplicate_reason(templates[index], normalized) if normalized else html.escape(templates[index], quote=False)
        lines.append(f"{position + 1}. {body}")
    return "\n".join(lines)


DUP_FEATURE_SCOPES = {
    "e": ("exteraGram", False, "dup_btn_extera"),
    "a": ("AyuGram", False, "dup_btn_ayugram"),
    "h": (None, True, "dup_btn_hidden"),
}
DUP_PAGE_SIZE = 8
DUP_QUERY_PROMPTS = {
    "cat": ("catalog", "dup_search_catalog_prompt"),
    "fs": ("feature", "dup_search_feature_prompt"),
    "own": ("custom", "dup_custom_prompt"),
}


def parse_dup_browse(parts: Sequence[str], resolver) -> tuple[str, int, int, str] | None:
    if len(parts) < 6:
        return None
    scope = parts[2]
    if scope not in DUP_FEATURE_SCOPES:
        return None
    cand_token_b = ":".join(parts[4:-1])
    cand_token_a = ":".join(parts[5:])
    if parts[-1].isdigit() and parts[3].lstrip("-").isdigit():
        if not parts[4].lstrip("-").isdigit() or (
            resolver(cand_token_b) and not resolver(cand_token_a)
        ):
            return scope, int(parts[-1]), int(parts[3]), cand_token_b
    if parts[3].isdigit() and parts[4].lstrip("-").isdigit():
        return scope, int(parts[3]), int(parts[4]), cand_token_a
    return None


def catalog_duplicate_choices(plugins: Sequence[dict], lang: str, bot_username: str) -> list[list[str]]:
    from bot.services.publish import plugin_deeplink_token

    choices = []
    for plugin in plugins:
        locale = localized_value(plugin, lang, {})
        name = (locale.get("name") if isinstance(locale, dict) else None) or plugin.get("name") or plugin.get("slug") or ""
        slug = plugin.get("slug") or ""
        link = (plugin.get("channel_message") or {}).get("link") or f"https://t.me/{bot_username}?start={plugin_deeplink_token(slug)}"
        target_html = f'<a href="{html.escape(str(link), quote=True)}">{plain_html(name)}</a>'
        choices.append([str(name), target_html])
    return choices


def feature_duplicate_choices(features: Sequence[dict], lang: str, *, include_client: bool = False) -> list[list[str]]:
    return [
        [
            f"{format_feature_title(feature, lang)} ({feature['client']})" if include_client else format_feature_title(feature, lang),
            format_feature_link(feature, lang),
        ]
        for feature in features
    ]
