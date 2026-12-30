# Комплект исследования за 29–30 декабря 2026 года

| Раздел бота | Документ | Содержание |
|---|---|---|
| Презентация | `Tkachenko_Vacancies.pdf` | Выборка, сравнение грейдов и ролей, ограничения, гипотезы |
| БД | `Tkachenko_Vacancies.sqlite` | Точная копия `100/vacancies.sqlite` из исходного аудита |
| Материалы | `Tkachenko_Materials.md` | Методика, частоты всех навыков, план интервью и 100 полных карточек |

Отправьте три отдельных документа и выберите для каждого соответствующий раздел. Статус можно проверить командой `/status`. Ссылка на [репозиторий](https://github.com/DashaTkach/vacancy_market_analysis) передаётся отдельно. Локальный дашборд, патчи и архивы HTML не входят в комплект.

## Повторный расчёт без доступа к hh.ru

Из корня проекта в PowerShell при сохранённой в «Загрузки» базе выполните команды ниже. Для результата используйте отдельную папку.

```powershell
uv sync --frozen
uv run python scripts/frequency_profile.py --db "$HOME\Downloads\Tkachenko_Vacancies.sqlite" --output-dir data/output/check_final
```

Ожидаются 100 вакансий, 98 с требованиями или тегами, 26 с грейдом из заголовка. В `profile_by_level.csv` у SQL числа 23, 25, 17 для Junior, Middle и Senior. Поле `share_pct` рассчитано от всей группы. В `share_among_covered_pct` знаменатель ограничен вакансиями с требованиями или тегами. Для воспроизведения основного результата используйте первое поле. Файлы `profile_by_role.csv` и `profile_by_role_level.csv` дают распределение по ролям и их пересечениям с грейдами.

Для сверки подлинности копии используйте `Get-FileHash "$HOME\Downloads\Tkachenko_Vacancies.sqlite" -Algorithm SHA256`. Контрольные суммы относятся к файлам конкретной выгрузки. При новом импорте время записи в БД может измениться.

- SQLite SHA-256 — `cc256d843819d67f1b636e826aba09100e55dbea525b13061cb963720421bcca`
- Словарь `config/skills.json` SHA-256 — `61214ea180ef9407b3acd0be116f143cc5e9b7553e4c717ba75ec25345fa4312`

## Что хранит SQLite

| Объект | Поля и единица учёта |
|---|---|
| `vacancies` | Одна строка на `vacancy_id`. Полный текст в `description`, блок требований в `requirement_text`. Ссылка, даты и адрес в `url`, `published_at`, `captured_at`, `location`. |
| `vacancy_tags` | Теги работодателя. Ключ составлен из ID и нормализованного `tag_key`. После соединения считайте разные ID. |
| `v_sample_distribution` | Число вакансий по роли, грейду и способу определения уровня. |
| `sample_scope` | Для исходного аудита доступны `core` и `extended`. Причина включения дополнительных карточек записана в `manual_reason`. |
| `corpus_meta`, `schema_info` | Метаданные импорта, хеш корпуса и версия схемы. |

Уровень и роль хранятся в `level` и `role`, способы классификации в `level_source` и `role_source`. Группа работодателя указана в `employer_group`. Навыки рассчитываются из текста и тегов. Объединение вакансий с тегами через внутреннее соединение исключит карточки без тегов.

## Контрольные запросы SQLite

```sql
PRAGMA integrity_check;
PRAGMA foreign_key_check;
SELECT COUNT(*) AS n, COUNT(DISTINCT vacancy_id) AS ids,
       COUNT(DISTINCT employer_group) AS employers FROM vacancies;
SELECT scope, COUNT(*) AS n FROM sample_scope GROUP BY scope;
SELECT role, level, COUNT(*) AS n FROM vacancies GROUP BY role, level;
SELECT level_source, COUNT(*) AS n FROM vacancies GROUP BY level_source;
SELECT vacancy_id, employer, manual_reason FROM vacancies
JOIN sample_scope USING (vacancy_id) WHERE scope = 'extended';
```

Ожидаются `ok`, отсутствие ошибок внешних ключей, 100 строк, 100 ID, 33 группы, 91 основная и 9 дополнительных вакансий. По источнику грейда ожидаются 26 `explicit_title` и 74 `experience_proxy`. Для запуска истории нужен исходный [аудит](AUDIT.md) с JSON. В рабочем проекте [обновления](UPDATE_MARKET.md) ведутся отдельно от файлов для сдачи.
