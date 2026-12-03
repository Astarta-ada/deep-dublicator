@echo off
chcp 65001 > nul
title Сборка Deep Dublicator

echo ===================================================
echo  Сборка приложения Deep Dublicator (Windows)
echo ===================================================
echo.

echo [1/3] Установка/обновление PyInstaller...
pip install --upgrade pyinstaller
if %errorlevel% neq 0 goto error

echo.
echo [2/3] Очистка старых файлов сборки...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo.
echo [3/3] Сборка EXE-файла (это может занять несколько минут)...
pyside6-lrelease translations\app_ru.ts translations\app_en.ts
if %errorlevel% neq 0 goto error
pyinstaller --noconfirm --onedir --windowed --name "DeepDublicator" ^
    --icon "assets\logo.ico" ^
    --add-data "assets;assets" ^
    --add-data "translations;translations" ^
    --hidden-import "PIL" ^
    --hidden-import "pillow_heif" ^
    --hidden-import "pypdfium2" ^
    --hidden-import "rawpy" ^
    --hidden-import "cv2" ^
    --hidden-import "mutagen" ^
    --add-data "cli;cli" ^
    --add-data "core;core" ^
    --add-data "gui;gui" ^
    --add-data "utils;utils" ^
    --noupx ^
    main.py

if %errorlevel% neq 0 goto error

echo.
echo ===================================================
echo  Готово! EXE-файл находится в папке: dist\DeepDublicator
echo ===================================================
goto end

:error
echo.
echo ===================================================
echo  ОШИБКА! Произошел сбой при сборке.
echo  Проверьте сообщения выше.
echo ===================================================

:end
pause