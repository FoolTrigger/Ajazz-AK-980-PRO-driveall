# 04_MODULES / 03_CONFIG_AND_XML — Модуль парсинга конфигурации XML и локализации

Модуль отвечает за чтение и валидацию `config.xml`, файла раскладки `layouts/rgb-keyboard.xml` и файлов строковых таблиц `language/*.lan`.

Источник: `DeviceDriver.exe` (парсер XML и загрузчик языковых ресурсов).

---

### ConfigManager::LoadConfigXml(const wchar_t* szFilePath) — DeviceDriver.exe
- **Назначение**: Чтение манифеста `config.xml`, извлечение списка поддерживаемых устройств (VID, PID, HID-интерфейсы) и доступных языков.
- **Входные параметры**: `szFilePath` (`const wchar_t*`): путь к файлу (обычно `<AppDir>\\config.xml`).
- **Возвращаемое значение**: `bool`: `true` при успешном разборе, `false` при отсутствии файла или синтаксической ошибке XML.
- **Алгоритм**:
  1. Открыть файл и распарсить XML DOM-дерево.
  2. Найти узел `<device.info>/<keyboard>`.
  3. Считать атрибуты:
     - `device_type` -> `101`
     - `device_info` -> `"rgb-keyboard"`
     - `img_connected` -> `"home_keyboard_connected.png"`
     - `img_disconnected` -> `"home_keyboard_disconnected.png"`
  4. Для каждого дочернего тега `<mode>`:
     - Извлечь `value` (0 или 2), `desc` ("USB" / "2.4G"), `vid` ("0C45"), `pid` ("8009" / "FEFE"), `hid_interface` ("VID_0C45&PID_8009&MI_00").
     - Добавить в список поддерживаемых устройств `m_deviceModes`.
  5. Найти узел `<language.info>`:
     - Считать `default_lan` (1033).
     - Считать список `<lan value="...">`.
  6. Найти узел `<software>`:
     - Считать версию драйвера ("Beta 1.0.0.6"), URL сайта и копирайт.
  7. Вернуть `true`.

---

### ConfigManager::LoadLayoutXml(const wchar_t* szFilePath) — DeviceDriver.exe
- **Назначение**: Загрузка геометрической и аппаратной модели клавиатуры AK980.
- **Входные параметры**: `szFilePath` (`const wchar_t*`): путь к `layouts\\rgb-keyboard.xml`.
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Распарсить `<device.info>`.
  2. Считать параметры:
     - `<cmd_delaytime value="35" />` -> сохранить `m_cmd_delaytime = 35`.
     - `<screen gif_headlength="256" gif_maxframes="140" gif_count="1" width="240" height="135" />` -> параметры дисплея.
     - `<light default_mode="11" default_brightness="5" default_speed="3" ... />` -> параметры подсветки.
  3. Перейти к узлу `<Keyboard>`:
     - Считать `col_count="19"`, `row_count="6"`, `width="800"`, `height="300"`.
  4. В цикле по всем 98 тегам `<key>` в `<KeyItems>`:
     - Распарсить `code` (например `0x29` -> 41), `name`, `desc`, `key_index`, `light_index`, `row_col`, `rect_left`, `rect_top`, `rect_width`, `rect_height`, `fnlayer_disable`.
     - Сохранить структуру `KEY_INFO` в массив клавиш `m_keys`.
  5. Вернуть `true`.

---

### ConfigManager::LoadLanguageFile(int lanId) — DeviceDriver.exe
- **Назначение**: Загрузка строковой таблицы интерфейса из файла `language/<lanId>.lan`.
- **Входные параметры**: `lanId` (`int`): LCID языка (1033 — EN, 1049 — RU, 2052 — CN, 1028 — TW).
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Сформировать путь `<AppDir>\\language\\<lanId>.lan`.
  2. Открыть файл в режиме чтения Unicode UTF-16LE.
  3. Пропустить BOM (`0xFEFF`).
  4. Построчно читать INI-подобную структуру:
     - Секции `[CAPTION]`, `[KB.DIALOG]`, `[TAB.MENU]` и др.
     - Строки формата `<id>=<строка>` (например, `1=Close Window`, `20=OK`, `21=Cancel`).
  5. Заполнить ассоциативный массив `map<pair<wstring, int>, wstring> m_stringTable`.
  6. Вернуть `true`.
