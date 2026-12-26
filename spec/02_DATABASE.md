# 04_MODULES / 02_DATABASE — Модуль персистентности и работы со встроенной СУБД SQLite

Модуль инкапсулирует вызовы SQLite v3 для сохранения профилей, переназначенных клавиш, макросов, статической и динамической RGB-подсветки, светомузыки и раскадровки экрана.

Источник: `DeviceDriver.exe` (классы `SQLiteDB`, `SQLiteStatement`, `SQLiteAutoTransaction`).

---

### SQLiteDB::Open(const wchar_t* szPath) — DeviceDriver.exe
- **Назначение**: Открытие или создание файла локальной базы данных SQLite.
- **Входные параметры**: `szPath` (`const wchar_t*`) — абсолютный путь к файлу базы данных (обычно размещается в каталоге профиля программы или AppData).
- **Возвращаемое значение**: `bool`: `true`, если файл открыт успешно; `false` при ошибке `sqlite3_open16`.
- **Побочные эффекты**: Создаёт файл базы данных на диске при первом запуске; устанавливает внутренний дескриптор соединения `sqlite3*`.
- **Алгоритм**:
  1. Вызвать `sqlite3_open16(szPath, &this->m_pDb)`.
  2. Если код возврата не равен `SQLITE_OK` (0), вызвать `sqlite3_errmsg16`, сохранить ошибку и вернуть `false`.
  3. Выполнить `PRAGMA synchronous = NORMAL; PRAGMA journal_mode = WAL;`.
  4. Вызвать метод создания таблиц `InitSchema()`.
  5. Вернуть `true`.

---

### SQLiteDB::InitSchema() — DeviceDriver.exe
- **Назначение**: Создание полного набора таблиц и индексов при инициализации новой БД.
- **Входные параметры**: Нет (`void`).
- **Возвращаемое значение**: `bool`: `true` при успешном создании всех таблиц; `false` при ошибке выполнения DDL.
- **Побочные эффекты**: Выполняет SQL-запросы `CREATE TABLE IF NOT EXISTS` и `CREATE INDEX IF NOT EXISTS` для 14 таблиц:
  1. `t_config_data (config_id, profile, key, value)`
  2. `t_profile_data (profile, name, status, app, type)` + индекс `profileindex`
  3. `t_key_macro_data (key_id, profile, fn_layer, key_code, layout_value, layout_desc, macro_type, macro_value, macro_value2, macro_value3, macro_desc)` + индекс `keyindex`
  4. `t_key_otherdata (macro_value, macro_desc, param, type)` + индекс `otheridindex`
  5. `t_macro_data (macro_id, play_times, delay_type, delay_time, link_count, name)` + индекс `macroidindex`
  6. `t_macrorecord (record_id, macro_id, type, record_index, desc, value, delay_time)` + индекс `macrorecordindex`
  7. `t_light_data (light_id, profile, name, mode, brightness, speed, direction, colorful, colorindex, color_value, config_func, reserved, status)`
  8. `t_userlight_data (userlight_id, profile, name, speed, brightness, status)`
  9. `t_userlightrgb_data (userlightrgb_id, profile, userlight_id, key_code, key_rgb)`
  10. `t_customlight_data (customlight_id, profile, name, speed, brightness, status)` + индекс `customlightindex`
  11. `t_customrgb_data (customrgb_id, customlight_id, keycode, rgbvalue, light_mode, colortype, light_type)` + индекс `customrgbindex`
  12. `t_musiclayer_data (layer_id, profile, name, deviceindex, foremode, fore_amplitude, backmode, backb_right, sel)`
  13. `t_ledlayer_data (led_id, profile, type, name, frame_size, file_dir, first_file)`
  14. `t_ledframe_data (frame_id, led_id, name, delay_time, frame_index, file_name)`
- **Алгоритм**:
  1. Обернуть выполнение в транзакцию `BEGIN IMMEDIATE`.
  2. Последовательно выполнить DDL для каждой таблицы и индекса через `sqlite3_exec`.
  3. Если в `t_profile_data` нет записей, вставить профиль по умолчанию: `INSERT INTO t_profile_data (name, status, app, type) VALUES ('Profile 1', 1, '', 0);`.
  4. Зафиксировать транзакцию `COMMIT`.
  5. Вернуть `true`.

---

### SQLiteDB::SaveKeyMapping(int profile, int fn_layer, int keyCode, int macroType, int macroValue, const wchar_t* desc)
- **Назначение**: Сохранение переназначения клавиши в БД.
- **Входные параметры**:
  - `profile` (`int`): номер профиля.
  - `fn_layer` (`int`): 0 — основной слой, 1 — слой FN.
  - `keyCode` (`int`): скан-код HID клавиши.
  - `macroType` (`int`): тип действия (0..6).
  - `macroValue` (`int`): код действия / ID макроса.
  - `desc` (`const wchar_t*`): описание действия.
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Выполнить `SELECT key_id FROM t_key_macro_data WHERE profile = ? AND fn_layer = ? AND key_code = ?;`.
  2. Если запись существует:
     `UPDATE t_key_macro_data SET macro_type = ?, macro_value = ?, macro_desc = ? WHERE key_id = ?;`.
  3. Иначе:
     `INSERT INTO t_key_macro_data (profile, fn_layer, key_code, macro_type, macro_value, macro_desc) VALUES (?, ?, ?, ?, ?, ?);`.
