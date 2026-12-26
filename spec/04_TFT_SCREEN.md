# 04_MODULES / 04_TFT_SCREEN — Модуль обработки и загрузки анимаций экрана

Модуль обеспечивает обработку статических картинок (PNG, BMP, JPG) и анимированных файлов (GIF), их масштабирование, квантование в формат RGB565 (240x135) и потоковую загрузку в контроллер экрана по USB HID.

Источник: `mui.dll:MUI::LCDViewList::GetImageRGB565Data`, `DeviceDriver.exe:0x00422CE0 - 0x00423600`.

---

### MUI::LCDViewList::GetImageRGB565Data(const CString& path, uint8_t* pOutBuffer, int width, int height) — mui.dll
- **Назначение**: Загрузка файла изображения с диска, масштабирование под целевое разрешение (240x135) и преобразование пикселей в 16-битный массив RGB565.
- **Входные параметры**:
  - `path`: путь к файлу изображения (PNG, JPG, BMP).
  - `pOutBuffer`: указатель на предварительно выделенный буфер размером `width * height * 2` байт (для 240x135: `64 800` байт).
  - `width`: целевая ширина в пикселях (`240`).
  - `height`: целевая высота в пикселях (`135`).
- **Возвращаемое значение**: `bool`: `true` при успешной конвертации; `false` при ошибке декодирования.
- **Алгоритм**:
  ```
  алгоритм GetImageRGB565Data(path, pOutBuffer, width, height):
      Gdiplus::Bitmap* bmp = Gdiplus::Bitmap::FromFile(path)
      если bmp == null или bmp.GetLastStatus() != Ok:
          вернуть false
          
      // Масштабирование в промежуточный растр 240x135 PixelFormat24bppRGB
      Gdiplus::Bitmap targetBmp(width, height, PixelFormat24bppRGB)
      Gdiplus::Graphics g(&targetBmp)
      g.SetInterpolationMode(InterpolationModeHighQualityBicubic)
      g.DrawImage(bmp, 0, 0, width, height)
      
      BitmapData data
      Rect rect(0, 0, width, height)
      targetBmp.LockBits(&rect, ImageLockModeRead, PixelFormat24bppRGB, &data)
      
      uint16_t* outPixels = (uint16_t*)pOutBuffer
      uint8_t* srcRow = (uint8_t*)data.Scan0
      
      для y от 0 до height - 1:
          для x от 0 до width - 1:
              uint8_t b = srcRow[x * 3 + 0]
              uint8_t g = srcRow[x * 3 + 1]
              uint8_t r = srcRow[x * 3 + 2]
              
              // Квантование RGB888 -> RGB565 (little-endian)
              uint16_t pixel565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
              outPixels[y * width + x] = pixel565
              
          srcRow = srcRow + data.Stride
          
      targetBmp.UnlockBits(&data)
      удалить bmp
      вернуть true
  ```

---

### ScreenManager::UploadAnimation(const vector<FrameData>& frames) — DeviceDriver.exe:0x00422CE0-0x004230A0
- **Назначение**: Полная загрузка анимации (до 140 кадров) в постоянную память экрана клавиатуры.
- **Входные параметры**: `frames`: вектор кадров, каждый кадр содержит задержку `delayTime` (мс) и буфер `data` (64 800 байт).
- **Возвращаемое значение**: `bool`: `true` при завершении всей передачи, `false` при сбое.
- **Алгоритм**:
  1. Проверить, что клавиатура подключена в проводном режиме USB (`config.xml` -> `screen="1"`). В режиме 2.4G вернуть `false` (`[QUIRK]`: загрузка экрана по радиоканалу программно заблокирована).
  2. Проверить `frames.size() <= 140`.
  3. Сформировать 256-байтный бинарный заголовок анимации (`gif_headlength = 256`):
     - Сигнатура заголовка экрана.
     - Разрешение: `width = 240`, `height = 135`.
     - Общее число кадров `frame_count`.
     - Массив задержек каждого кадра (в миллисекундах).
  4. Отправить команду инициализации записи дисплея (пакет `0x04 0x72 ...`).
  5. Передать 256-байтный заголовок через `SendPacket(header, 256, false)`.
  6. Для каждого кадра:
     - Разбить 64 800 байт кадра на блоки по 64 байта (1013 блоков).
     - Передать каждый блок с заголовком пакета `0x04 0x72 [FrameNo] [BlockIndexLow] [BlockIndexHigh]`.
     - После каждого блока вызывать `Sleep(35)`.
  7. После передачи всех кадров отправить команду завершения записи `0x04 0x02` (Commit) и `0x04 0xF0` (Exit).
  8. Вернуть `true`.
