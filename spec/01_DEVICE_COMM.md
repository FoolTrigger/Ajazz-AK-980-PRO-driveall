# 04_MODULES / 01_DEVICE_COMM — Модуль аппаратного взаимодействия по USB HID

Модуль отвечает за динамическую загрузку библиотеки `hid.dll`, перечисление устройств через SetupAPI, открытие/закрытие системного дескриптора устройства, сборку пакетов Feature Report (65 байт), отправку команд и получение ответов клавиатуры с контролем таймингов и ретраев.

Источник в бинарном файле: `DeviceDriver.exe:0x00450AF0 - 0x00451550`, `0x0044EED0 - 0x0044F0C0`.

---

### InitHidLibrary() — DeviceDriver.exe:0x00450AF0-0x00450BE0
- **Назначение**: Динамическая загрузка библиотеки `hid.dll` в адресное пространство процесса и извлечение указателей на 9 функций Windows HID API.
- **Входные параметры**: Нет (`void`).
- **Возвращаемое значение**: `int`: `0` при успешной инициализации всех 9 указателей; `-1` при ошибке загрузки библиотеки или отсутствии любой из обязательных функций.
- **Побочные эффекты**: Заполняет глобальные переменные указателей на функции в секции `.data`:
  - `0x00594710`: `HMODULE hHidDll`
  - `0x005950B4`: `pfnHidD_GetAttributes`
  - `0x00595098`: `pfnHidD_GetSerialNumberString`
  - `0x005950B0`: `pfnHidD_GetManufacturerString`
  - `0x005950B8`: `pfnHidD_GetProductString`
  - `0x005950A0`: `pfnHidD_SetFeature`
  - `0x0059509C`: `pfnHidD_GetFeature`
  - `0x005950BC`: `pfnHidD_GetIndexedString`
  - `0x005950A8`: `pfnHidD_GetPreparsedData`
  - `0x005950A4`: `pfnHidD_FreePreparsedData`
- **Предусловия / постусловия**: Вызывается однократно при старте программы до любых попыток взаимодействия с HID.
- **Алгоритм**:
  1. Вызвать `LoadLibraryA("hid.dll")`.
  2. Если результат `NULL`, перейти к шагу 6 (ошибка).
  3. Сохранить дескриптор в `0x00594710`.
  4. Последовательно вызвать `GetProcAddress` для строк:
     - `"HidD_GetAttributes"` -> `0x005950B4`
     - `"HidD_GetSerialNumberString"` -> `0x00595098`
     - `"HidD_GetManufacturerString"` -> `0x005950B0`
     - `"HidD_GetProductString"` -> `0x005950B8`
     - `"HidD_SetFeature"` -> `0x005950A0`
     - `"HidD_GetFeature"` -> `0x0059509C`
     - `"HidD_GetIndexedString"` -> `0x005950BC`
     - `"HidD_GetPreparsedData"` -> `0x005950A8`
     - `"HidD_FreePreparsedData"` -> `0x005950A4`
  5. Если хотя бы один указатель равен `NULL`, перейти к шагу 6.
  6. Вернуть `0` при успехе или `-1` при ошибке.
- **Обработка ошибок**: При неудаче возвращает `-1`.
- **Вызывает**: `LoadLibraryA`, `GetProcAddress`.
- **Вызывается из**: `DeviceManager::Initialize` (VA `0x00414000`).
- **Особенности**: `[DIFF]` При переносе на `hidapi` динамическая подгрузка DLL не требуется — `hidapi` инкапсулирует связывание с ОС.

---

### CHidDevice::SetFeature(const uint8_t* pBuffer, uint32_t length) — DeviceDriver.exe:0x00451440-0x004514DA
- **Назначение**: Отправка отчёта Feature Report в контроллер клавиатуры через дескриптор устройства.
- **Входные параметры**:
  - `pBuffer`: указатель на массив байт отчёта (длина строго 65 байт, нулевой байт — Report ID `0x00`).
  - `length`: размер буфера (должен быть равен `0x41` = 65 байт).
- **Возвращаемое значение**: `int`: `0x41` (65) при успехе; `-1` при ошибке ввода-вывода.
- **Побочные эффекты**:
  - Аппаратная передача USB-пакета в конечную точку EP0/Feature.
  - При ошибке сохраняет локализованный текст системной ошибки (`FormatMessageW`) в поле объекта `this->m_szLastError` (смещение `this + 0x14`).
- **Предусловия**: Дескриптор `this->m_hDevice` (смещение `this + 0x00`) должен быть валидным дескриптором файла, открытым через `CreateFileW`.
- **Алгоритм**:
  1. Извлечь дескриптор `hDevice = *(HANDLE*)this`.
  2. Вызвать функцию по указателю `pfnHidD_SetFeature(hDevice, pBuffer, 0x41)`.
  3. Если возвращено ненулевое значение (успех):
     - Вернуть `0x41`.
  4. Если возвращён 0 (ошибка):
     - Вызвать `GetLastError()`.
     - Вызвать `FormatMessageW(FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, errCode, 0, &lpMsgBuf, 0x400, NULL)`.
     - Найти символ переноса строки `\r` (`0x000D`) и заменить его на `\0` (обрезка перевода строки).
     - Освободить предыдущий сохранённый буфер ошибки через `LocalFree(this->m_szLastError)`.
     - Присвоить `this->m_szLastError = lpMsgBuf`.
     - Вернуть `-1`.
- **Обработка ошибок**: Код системной ошибки извлекается через `GetLastError()` и форматируется системным сообщением.
- **Вызывает**: `pfnHidD_SetFeature`, `GetLastError`, `FormatMessageW`, `LocalFree`.
- **Вызывается из**: `DeviceManager::SendPacket` (0x0044EED0).
- **Особенности**: `[QUIRK]` Драйвер удаляет только `\r`, оставляя `\n`, если системное сообщение заканчивалось на CRLF.

---

### CHidDevice::GetFeature(uint8_t* pBuffer, uint32_t length) — DeviceDriver.exe:0x004514E0-0x00451550
- **Назначение**: Чтение отчёта Feature Report (ответ клавиатуры на запрос) с использованием асинхронного `DeviceIoControl`.
- **Входные параметры**:
  - `pBuffer`: указатель на приёмный буфер размером не менее 65 байт. Байт 0 предварительно заполняется запрашиваемым Report ID (`0x00`).
  - `length`: размер буфера (`0x41` = 65 байт).
- **Возвращаемое значение**: `int`: `0x41` (65) при успешном приёме отчёта; `-1` при ошибке/таймауте.
- **Побочные эффекты**: Заполняет буфер `pBuffer` данными ответа контроллера клавиатуры.
- **Алгоритм**:
  1. Подготовить структуру `OVERLAPPED` на стеке, обнулить поле события.
  2. Вызвать `DeviceIoControl(this->m_hDevice, IOCTL_HID_GET_FEATURE (0x000B0192), pBuffer, length, pBuffer, length, &bytesReturned, &overlapped)`.
  3. Если функция вернула ненулевое значение -> операция завершена синхронно, перейти к шагу 6.
  4. Если возвращён 0 -> проверить `GetLastError()`:
     - Если ошибка равна `ERROR_IO_PENDING` (`997` / `0x3E5`), вызвать ожидание завершения `GetOverlappedResult`.
     - Иначе зафиксировать ошибку и перейти к шагу 7.
  5. Если `GetOverlappedResult` успешен -> перейти к шагу 6.
  6. Вернуть количество принятых байт (`0x41`).
  7. При неудаче вернуть `-1`.
- **Вызывает**: `DeviceIoControl`, `GetLastError`, `GetOverlappedResult`.
- **Вызывается из**: `DeviceManager::SendPacket` (0x0044EED0).
- **Особенности**: `[QUIRK]` Использует `DeviceIoControl(0x000B0192)` вместо `HidD_GetFeature` для поддержки таймаутов через Overlapped I/O.

---

### DeviceManager::SendPacket(const uint8_t* pData, uint32_t length, bool bWaitForResponse) — DeviceDriver.exe:0x0044EED0-0x0044F0C0
- **Назначение**: Центральный метод передачи команды в клавиатуру. Поддерживает одиночные 64-байтные пакеты и длинные потоки (мультипакеты для дисплея), контролирует задержки `cmd_delaytime` (35 мс) и проверку подтверждения (ACK).
- **Входные параметры**:
  - `pData`: указатель на полезную нагрузку команды (64 байта или кратно 64).
  - `length`: длина данных (обычно `0x40` = 64 или `0x41` = 65).
  - `bWaitForResponse`: флаг ожидания ответа клавиатуры (`true` для чтения статуса/конфигурации, `false` для быстрой односторонней отправки).
- **Возвращаемое значение**: `bool`: `true` (1), если пакет успешно принят клавиатурой; `false` (0) при ошибке передачи или отсутствии ACK.
- **Побочные эффекты**: Приостанавливает поток на `this->m_cmd_delaytime` (35 мс).
- **Алгоритм**:
  ```
  алгоритм SendPacket(pData, length, bWaitForResponse):
      если this == null или this.m_hDevice == null:
          вернуть false
      
      если length <= 65:
          // Одиночный пакет
          Sleep(this.m_cmd_delaytime) // 35 мс
          
          uint8_t buffer[65]
          memset(buffer, 0, 65)
          buffer[0] = 0x00 // Report ID
          memcpy(&buffer[1], pData, 64)
          
          res = this.m_pHidDevice.SetFeature(buffer, 65)
          если res <= 0:
              вернуть false
              
          если не bWaitForResponse:
              вернуть true
              
          Sleep(this.m_cmd_delaytime) // 35 мс
          uint8_t respBuffer[65]
          respBuffer[0] = 0x00
          
          res = this.m_pHidDevice.GetFeature(respBuffer, 65)
          если res <= 0:
              вернуть false
              
          // Проверка байта подтверждения ACK
          если respBuffer[4] == 0x01:
              вернуть true
          иначе:
              вернуть false
              
      иначе:
          // Мультипакетный режим (для кадров экрана)
          num_blocks = length >> 6 // деление на 64
          для i от 0 до num_blocks - 1:
              uint8_t blockBuffer[65]
              memset(blockBuffer, 0, 65)
              blockBuffer[0] = 0x00
              memcpy(&blockBuffer[1], &pData[i * 64], 64)
              
              retries = 0
              успех = false
              пока retries < 10:
                  res = this.m_pHidDevice.SetFeature(blockBuffer, 65)
                  Sleep(this.m_cmd_delaytime) // 35 мс
                  если res > 0:
                      успех = true
                      прервать цикл
                  retries = retries + 1
                  
              если не успех:
                  вернуть false // Сбой передачи после 10 попыток
                  
          вернуть true
  ```
- **Обработка ошибок**: Автоматический повтор до 10 раз для каждого блока в мультипакетном режиме. При превышении лимита попыток прерывает передачу и возвращает `false`.
- **Вызывает**: `CHidDevice::SetFeature`, `CHidDevice::GetFeature`, `Sleep`.
- **Вызывается из**: 41 функции ядра конфигуратора (установка режимов подсветки, опрос статуса, загрузка кадров дисплея).
