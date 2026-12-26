# 02_DEPENDENCIES — Внешние и системные зависимости

В данном документе перечислены все библиотеки, API операционной системы, внешние протоколы и системные требования, используемые в оригинальном приложении, их роли, точные вызываемые функции, аналоги в целевых языках разработки и потенциальные расхождения в поведении.

---

## 1. Внешние библиотеки и динамические модули

### 1.1. `hid.dll` (Windows HID User-Mode Library)
- **Способ подключения**: Динамическая загрузка во время выполнения (`LoadLibraryA("hid.dll")` по адресу `0x00450AF0` в `DeviceDriver.exe`).
- **Роль**: Низкоуровневая передача пакетов конфигурации и команд клавиатуре через интерфейс USB HID Feature Reports.
- **Используемые функции**:
  - `HidD_SetFeature(HANDLE hDevice, PVOID ReportBuffer, ULONG ReportBufferLength)`: отправка 65-байтного отчёта (Report ID 0x00 + 64 байта команды).
  - `HidD_GetFeature(HANDLE hDevice, PVOID ReportBuffer, ULONG ReportBufferLength)`: чтение отчёта (используется как альтернатива `DeviceIoControl`).
  - `HidD_GetAttributes(HANDLE hDevice, PHIDD_ATTRIBUTES Attributes)`: получение VID, PID, VersionNumber.
  - `HidD_GetManufacturerString`, `HidD_GetProductString`, `HidD_GetSerialNumberString`: чтение USB-дескрипторов строк.
  - `HidD_GetPreparsedData`, `HidP_GetCaps`, `HidD_FreePreparsedData`: опрос возможностей HID-коллекции (длины репортов).
- **Кроссплатформенный аналог**:
  - C / Python / Rust / Go: `hidapi` (`libhidapi-hidraw` на Linux, IOKit на macOS, `hid.dll` на Windows).
  - Rust: крейт `hidapi`.
  - Python: модуль `hidapi` или `hid`.
- **Расхождения `[DIFF]`**:
  - В Windows драйвер HID всегда ожидает 1-й байт буфера равным Report ID (если у устройства не объявлен Report ID в дескрипторе репорта, передаётся `0x00`, и общий размер составляет `64 + 1 = 65` байт). В Linux (`hidraw`) первый байт также может быть Report ID, но при открытии через `/dev/usb/hiddev*` формат может отличаться. Библиотека `hidapi` нормализует это поведение, принимая `data` с Report ID первым байтом на всех ОС.

### 1.2. `SETUPAPI.dll` (Windows Setup & Device Management API)
- **Способ подключения**: Статический импорт через таблицу импорта `DeviceDriver.exe`.
- **Роль**: Перечисление подключённых в операционную систему USB-устройств по GUID интерфейса `GUID_DEVINTERFACE_HID` (`{4D1E55B2-F16F-11CF-88CB-001111000030}`) и получение путей символических ссылок (`DevicePath`).
- **Используемые функции**:
  - `SetupDiGetClassDevsW`
  - `SetupDiEnumDeviceInterfaces`
  - `SetupDiGetDeviceInterfaceDetailW`
  - `SetupDiDestroyDeviceInfoList`
- **Аналог**: Входит в состав функций перечисления `hidapi` (`hid_enumerate(vendor_id, product_id)`).

### 1.3. Встроенная СУБД SQLite (SQLite v3 Format 3)
- **Способ подключения**: Статическая линковка непосредственно в исполняемый файл `DeviceDriver.exe` (в коде присутствуют строки сигнатуры `'SQLite format 3'`, код виртуальной машины VDBE и парсера Lemon).
- **Роль**: Полноценное реляционное хранилище для профилей пользователей, настроек клавиш, макросов, статической и кастомной RGB-подсветки, пресетов светомузыки и раскадровки экрана.
- **Используемые компоненты**:
  - Классы обёртки C++: `SQLiteDB`, `SQLiteStatement`, `SQLiteAutoTransaction`.
  - Стандартные команды SQL: `CREATE TABLE IF NOT EXISTS`, `CREATE INDEX IF NOT EXISTS`, `INSERT INTO`, `SELECT`, `UPDATE`, `DELETE`.
- **Аналог**:
  - Rust: `rusqlite` или `sqlx`.
  - Python: встроенный модуль `sqlite3`.
  - Go: `modernc.org/sqlite` (чистый Go) или `github.com/mattn/go-sqlite3` (CGo).
- **Расхождения `[DIFF]`**:
  - В оригинале имена полей и таблиц строго зафиксированы в коде (`t_config_data`, `t_profile_data` и др.). Для совместимости схем необходимо полностью воспроизвести оригинальные имена колонок и типы (`INTEGER PRIMARY KEY AUTOINCREMENT`, `TEXT`, `BLOB`).

### 1.4. `gdiplus.dll` (GDI+)
- **Способ подключения**: Статический импорт.
- **Роль**: Декодирование файлов изображений (PNG интерфейса, анимированные GIF для экрана), масштабирование растров, отрисовка с альфа-смешением (AlphaBlend) и конвертация RGB888 в RGB565.
- **Используемые функции**:
  - `GdiplusStartup`, `GdiplusShutdown`
  - `GdipCreateBitmapFromScan0`, `GdipCreateBitmapFromHBITMAP`
  - `GdipBitmapLockBits`, `GdipBitmapUnlockBits`
  - `GdipDrawImageRectI`, `GdipCreateImageAttributes`
- **Аналог**:
  - Rust: крейты `image`, `imageproc`.
  - Python: `Pillow` (PIL).
  - Go: `image`, `image/draw`, `image/gif`.
- **Расхождения `[DIFF]`**:
  - GDI+ использует цветовой порядок BGR/BGRA в DIB-секциях Windows. При переносе на современные графические движки следует строго контролировать порядок каналов при квантовании в 16-битный RGB565 (`RRRRR GGGGGG BBBBB`).

### 1.5. `WININET.dll` (Windows Internet API)
- **Способ подключения**: Статический импорт.
- **Роль**: Проверка обновлений ПО и прошивки клавиатуры.
- **Используемые функции**:
  - `InternetOpenW`, `InternetOpenUrlW`, `InternetReadFile`, `HttpQueryInfoW`, `InternetCloseHandle`.
- **URL запросов**: извлекаются из `config.xml` (`<website url="http://www.a-jazz.com"/>`, `<upgrade url=""/>`).
- **Аналог**: Любая стандартная библиотека HTTP-клиента (`reqwest` в Rust, `httpx` в Python, `net/http` в Go).

### 1.6. `mui.dll` (Собственная библиотека GUI)
- **Способ подключения**: Динамическая линковка с `DeviceDriver.exe` через таблицу импорта (283 импортируемых метода из 2201 экспортируемого).
- **Роль**: Реализация специализированных элементов управления для клавиатуры:
  - `MUI::KeyboardCtrl`: интерактивная визуализация раскладки клавиатуры с подсветкой активных клавиш.
  - `MUI::CustomLightMode`: палитра и редактор кастомных световых эффектов.
  - `MUI::BatteryCtrl`: индикатор заряда батареи (0..100%, статус зарядки).
  - `MUI::ImageViewList`, `MUI::LCDViewList`: раскадровка и управление кадрами для цветного дисплея.
  - `MUI::CColorPalette`, `MUI::CColorSelect`: диалоги выбора цвета RGB.
- **Аналог при миграции**:
  - На десктопе: **PySide6 / Qt6** (превосходно ложится на модель сигналов/слотов и кастомных QWidget/QGraphicsView).
  - Кроссплатформенный легковесный UI: **Tauri 2.0 (Rust + Web/Svelte/Vue)** или **Slint**.

---

## 2. Системные зависимости окружения

| Зависимость | Требования оригинала | Описание и особенности |
| :--- | :--- | :--- |
| **Операционная система** | Windows 7, 8, 10, 11 (x86 или x64) | Использует Win32 API, Unicode (UTF-16LE). При миграции на Linux/macOS требуется замена Win32 Device Notifications на udev/IOKit. |
| **Привилегии процесса** | Пользовательские (Standard User) / UAC | Для доступа к HID-устройствам в Windows не требуется повышенных привилегий (Administrator), если интерфейс не заблокирован монопольно системным драйвером клавиатуры. На Linux требуются udev-правила (`TAG+="uaccess"` или `MODE="0666"`). |
| **Переменные окружения** | `%APPDATA%`, `%TEMP%` | Создание временных каталогов для распаковки обновлений (`%TEMP%\Keyboard-Software-Setup.exe`). |
| **Файловая система** | NTFS / FAT32 (регистронезависимая) | Чтение файлов конфигурации по путям `layouts\rgb-keyboard.xml`, `language\*.lan`, `skins\theme1\*`. В коде используются обратные слэши `\\`. При миграции на Linux/macOS требуется регистронезависимое разрешение или нормализация путей `[PORTING]`. |
| **Таймеры и задержки** | `KERNEL32.dll!Sleep` | Задержки между пакетами USB задаются параметром `cmd_delaytime` (по умолчанию **35 мс**). Критически важно соблюдать эту паузу, иначе микроконтроллер клавиатуры переполняет входной буфер и отбрасывает пакеты! |
| **Мьютекс одиночного экземпляра** | `CreateMutexW(NULL, FALSE, L"DeviceDriver_AJAZZ_AK980")` | Предотвращает запуск двух копий программы, конкурирующих за дескриптор USB HID клавиатуры. |
| **Аудио-подсистема** | WASAPI / WaveIn (`WINMM.dll`) | Захват спектра звука в реальном времени для режима светомузыки (`Visualizer`). |
