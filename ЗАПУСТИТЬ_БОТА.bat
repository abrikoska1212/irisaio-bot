@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
title IRISAIO BOT v4

echo.
echo  ╔══════════════════════════════════════════════╗
echo  ║         IRISAIO BOT v4 — Запуск             ║
echo  ║   by @fad33awayy — топ 1 СНГ бибинто воркер ║
echo  ╚══════════════════════════════════════════════╝
echo.

python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo  [ОШИБКА] Python не найден!
    echo  Установи Python с https://python.org
    pause & exit /b 1
)

python -c "import telegram" >nul 2>&1
if %errorlevel% neq 0 (
    echo  Устанавливаю зависимости...
    python -m pip install -r requirements.txt --quiet
    if %errorlevel% neq 0 (
        echo  [ОШИБКА] Не удалось установить зависимости
        pause & exit /b 1
    )
)

echo  Обновляю yt-dlp...
python -m pip install -U yt-dlp --quiet

echo  Запускаю бота...
echo  НЕ ЗАКРЫВАЙ это окно!
echo.

python -X utf8 bot.py

echo.
echo  Бот остановлен.
pause
