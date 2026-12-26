# 04_MODULES / 05_LIGHTING_AND_MACRO — Управление RGB-подсветкой, макросами и слоями клавиш

Модуль отвечает за отправку команд подсветки, трансляцию макросов в аппаратный формат и переключение слоёв клавиш.

Источник: `DeviceDriver.exe` (координаторы подсветки и макросов).

---

### LightingController::SetBuiltinMode(int mode, int brightness, int speed, int direction, int colorRgb) — DeviceDriver.exe:0x00423918
- **Назначение**: Активация одного из предустановленных аппаратных эффектов подсветки.
- **Входные параметры**:
  - `mode`: код эффекта (1..19). Режим по умолчанию — `11`.
  - `brightness`: уровень яркости (0..5).
  - `speed`: скорость динамического эффекта (0..5).
  - `direction`: направление (0/1).
  - `colorRgb`: цвет в формате `0x00RRGGBB` (для монохромных эффектов).
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Сформировать 64-байтный буфер команды:
     - `byte[0] = 0x04` (Report ID prefix)
     - `byte[1] = 0x28` (Command ID: Set Lighting)
     - `byte[2] = mode`
     - `byte[3] = brightness`
     - `byte[4] = speed`
     - `byte[5] = direction`
     - `byte[6] = (colorRgb >> 16) & 0xFF` (Red)
     - `byte[7] = (colorRgb >> 8) & 0xFF`  (Green)
     - `byte[8] = colorRgb & 0xFF`         (Blue)
     - `byte[62] = 0x55`, `byte[63] = 0xAA` (Magic trailer)
  2. Вызвать `DeviceManager::SendPacket(buffer, 65, true)`.
  3. Сохранить параметры в таблицу `t_light_data` в SQLite.
  4. Вернуть статус выполнения.

---

### LightingController::SetCustomColorMatrix(const uint32_t* pRgbColors, int keyCount) — DeviceDriver.exe:0x0042DB8A
- **Назначение**: Запись индивидуального цвета для каждой клавиши (User Light / Custom Light).
- **Входные параметры**:
  - `pRgbColors`: массив цветов RGB для каждой клавиши матрицы.
  - `keyCount`: количество клавиш (98 клавиш).
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Сформировать префикс команды `0x04 0x15` (Custom Light Mode).
  2. Разбить массив цветов клавиш на блоки по 16 клавиш (каждая клавиша занимает 3 байта R, G, B; 16 * 3 = 48 байт полезной нагрузки на пакет).
  3. Для каждого пакета добавить номер смещения, данные RGB и трейлер `0x55AA`.
  4. Передать пакеты через `SendPacket`.
  5. Отправить завершающий пакет `0x04 0x02` (Save).
  6. Вернуть `true`.

---

### MacroEngine::DownloadMacroToDevice(int macroId) — DeviceDriver.exe
- **Назначение**: Компиляция макроса из базы SQLite в бинарный поток байт и загрузка во внутреннюю память клавиатуры.
- **Входные параметры**: `macroId`: первичный ключ макроса в `t_macro_data`.
- **Возвращаемое значение**: `bool`.
- **Алгоритм**:
  1. Извлечь метаданные макроса из `t_macro_data` (`play_times`, `delay_type`, `delay_time`).
  2. Извлечь пошаговые записи из `t_macrorecord WHERE macro_id = ? ORDER BY record_index ASC`.
  3. Сформировать бинарную последовательность событий:
     - Байт типа (1 — Down, 2 — Up, 5 — Delay).
     - Скан-код клавиши (1 байт).
     - Длительность задержки (uint16_t, little-endian).
  4. Передать бинарный массив пакетами с командой `0x04 0x13 ...`.
  5. Зафиксировать запись командой `0x04 0x02`.
