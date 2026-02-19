import os, sys, asyncio, tempfile, subprocess, logging, re, shutil
import httpx
from pathlib import Path
from telegram import (Update, InlineKeyboardButton, InlineKeyboardMarkup,
                      InlineQueryResultArticle, InputTextMessageContent,
                      ReplyKeyboardMarkup, KeyboardButton)
from telegram.ext import (Application, CommandHandler, MessageHandler,
                          CallbackQueryHandler, InlineQueryHandler,
                          ContextTypes, filters)
from telegram.constants import ParseMode, ChatAction
import yt_dlp

# ─── НАСТРОЙКИ ────────────────────────────────────────────────────────────────
BOT_TOKEN  = os.environ.get("BOT_TOKEN",  "ВСТАВЬ_СВОЙ_BOT_TOKEN_СЮДА")
GROQ_KEY   = os.environ.get("GROQ_KEY",   "ВСТАВЬ_СВОЙ_GROQ_KEY_СЮДА")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.1-8b-instant")   # рабочая модель Groq

CODEWORD = "бибинто"   # пароль для входа

CREATOR  = "@fad33awayy"
BOT_NAME = "IRISAIO BOT"

TEMP_DIR = Path(tempfile.gettempdir()) / "irisaio_bot"
TEMP_DIR.mkdir(exist_ok=True)

logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
log = logging.getLogger(__name__)

chat_histories: dict = {}

# ─── AI ───────────────────────────────────────────────────────────────────────
SYSTEM_PROMPT = (
    "Ты умный и полезный AI-ассистент. Отвечай на русском языке, кратко и по делу. "
    "Отвечай только обычным текстом без Markdown-разметки, без звёздочек, решёток и символов."
)

async def ask_ai(uid: int, text: str) -> str:
    hist = chat_histories.setdefault(uid, [])
    hist.append({"role": "user", "content": text})
    if len(hist) > 20:
        hist = hist[-20:]
        chat_histories[uid] = hist

    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + hist

    try:
        async with httpx.AsyncClient(timeout=40) as client:
            r = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {GROQ_KEY}",
                    "Content-Type": "application/json"
                },
                json={"model": GROQ_MODEL, "messages": messages, "max_tokens": 1024},
            )
            if r.status_code != 200:
                log.error("GROQ %s: %s", r.status_code, r.text[:300])
                # Попробовать fallback-модель
                if r.status_code in (404, 400):
                    r2 = await client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers={
                            "Authorization": f"Bearer {GROQ_KEY}",
                            "Content-Type": "application/json"
                        },
                        json={"model": "gemma2-9b-it", "messages": messages, "max_tokens": 1024},
                    )
                    if r2.status_code == 200:
                        r = r2
                    else:
                        return f"AI недоступен ({r.status_code}). Проверь GROQ_KEY и GROQ_MODEL."
                elif r.status_code == 429:
                    return "AI: слишком много запросов, подожди минуту."
                elif r.status_code == 401:
                    return "AI: неверный API-ключ. Проверь GROQ_KEY."
                else:
                    return f"AI ошибка {r.status_code}"

            answer = r.json()["choices"][0]["message"]["content"]
            # Убираем лишнее форматирование
            answer = re.sub(r'[*_`~#]', '', answer).strip()
            hist.append({"role": "assistant", "content": answer})
            chat_histories[uid] = hist
            return answer

    except Exception as e:
        log.error("AI exception: %s", e)
        return f"AI ошибка: {str(e)[:100]}"

# ─── УТИЛИТЫ ──────────────────────────────────────────────────────────────────
def cleanup(*paths):
    for p in paths:
        try:
            if p and os.path.exists(str(p)):
                os.remove(str(p))
        except Exception:
            pass

def is_url(text: str) -> bool:
    return any(d in text.lower() for d in [
        "tiktok.com", "vm.tiktok.com", "youtube.com", "youtu.be",
        "instagram.com", "twitter.com", "x.com", "soundcloud.com",
        "vk.com", "rutube.ru"
    ])

def check_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None

COOKIE_FILE = os.environ.get("YTDLP_COOKIEFILE", str(TEMP_DIR / "cookies.txt"))

# ─── СКАЧИВАНИЕ ВИДЕО ─────────────────────────────────────────────────────────
async def download_video(url: str):
    if "youtube.com/shorts/" in url:
        vid = url.split("/shorts/")[1].split("?")[0]
        url = f"https://www.youtube.com/watch?v={vid}"

    tmpl = str(TEMP_DIR / "%(id)s.%(ext)s")
    opts = {
        "format": "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "outtmpl": tmpl,
        "quiet": True,
        "no_warnings": True,
        "merge_output_format": "mp4",
        "socket_timeout": 30,
    }
    if os.path.exists(COOKIE_FILE):
        opts["cookiefile"] = COOKIE_FILE

    def _dl():
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = ydl.prepare_filename(info)
            if not path.endswith(".mp4"):
                path = path.rsplit(".", 1)[0] + ".mp4"
            return path, info.get("title", "video")

    try:
        path, title = await asyncio.get_event_loop().run_in_executor(None, _dl)
        return path, title, None
    except Exception as e:
        err = str(e)
        log.error("yt-dlp video error: %s", err)
        if "Sign in" in err or "cookie" in err.lower():
            err += " (требуются cookies)"
        return None, None, err

# ─── СКАЧИВАНИЕ АУДИО ─────────────────────────────────────────────────────────
async def download_audio_url(url: str):
    tmpl = str(TEMP_DIR / "%(id)s.%(ext)s")
    opts = {
        "format": "bestaudio/best",
        "outtmpl": tmpl,
        "quiet": False,
        "no_warnings": False,
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192"
        }],
    }
    if os.path.exists(COOKIE_FILE):
        opts["cookiefile"] = COOKIE_FILE

    def _dl():
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                video_id = info.get("id", "")
                mp3_path = str(TEMP_DIR / f"{video_id}.mp3")
                if os.path.exists(mp3_path):
                    return mp3_path
                # Fallback: найти свежий mp3
                mp3_files = sorted(TEMP_DIR.glob("*.mp3"), key=lambda p: p.stat().st_mtime, reverse=True)
                if mp3_files:
                    return str(mp3_files[0])
                return None
        except Exception as e:
            log.error("Audio download error: %s", e, exc_info=True)
            return None

    return await asyncio.get_event_loop().run_in_executor(None, _dl)

# ─── GIF ──────────────────────────────────────────────────────────────────────
async def make_gif(vpath: str, quality: str = "medium"):
    if not check_ffmpeg():
        return None, "ffmpeg не найден. Установи ffmpeg и добавь в PATH."
    cfg = {"low": (320, 10), "medium": (480, 15), "high": (640, 20)}
    scale, fps = cfg.get(quality, cfg["medium"])
    gif = vpath.rsplit(".", 1)[0] + ".gif"
    pal = vpath.rsplit(".", 1)[0] + "_pal.png"

    def _make():
        subprocess.run(
            ["ffmpeg", "-y", "-i", vpath, "-vf",
             f"fps={fps},scale={scale}:-1:flags=lanczos,palettegen", pal],
            capture_output=True, check=True
        )
        subprocess.run(
            ["ffmpeg", "-y", "-i", vpath, "-i", pal, "-lavfi",
             f"fps={fps},scale={scale}:-1:flags=lanczos[x];[x][1:v]paletteuse",
             "-t", "15", gif],
            capture_output=True, check=True
        )
        cleanup(pal)
        return gif

    try:
        result = await asyncio.get_event_loop().run_in_executor(None, _make)
        return result, None
    except subprocess.CalledProcessError as e:
        cleanup(pal)
        return None, f"ffmpeg ошибка: {e.stderr.decode()[-200:] if e.stderr else 'unknown'}"
    except Exception as e:
        cleanup(pal)
        return None, str(e)

# ─── КОНВЕРТАЦИЯ В MP3 ────────────────────────────────────────────────────────
async def convert_to_mp3(src: str, dst: str = None):
    if not check_ffmpeg():
        raise RuntimeError("ffmpeg не найден")
    dst = dst or src.rsplit(".", 1)[0] + ".mp3"
    cmd = ["ffmpeg", "-y", "-i", src, "-vn", "-acodec", "libmp3lame", "-q:a", "2", dst]
    subprocess.run(cmd, capture_output=True, check=True)
    return dst

# ─── КЛАВИАТУРЫ ───────────────────────────────────────────────────────────────
def main_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("🎬 Скачать видео"), KeyboardButton("🌀 Сделать GIF")],
        [KeyboardButton("🎵 БАСЫ ВАЛЯТ"),    KeyboardButton("🎧 Аудио из видео")],
        [KeyboardButton("🤖 AI чат"),        KeyboardButton("❓ Помощь")],
        [KeyboardButton("🛈 О боте"),        KeyboardButton("📊 Статус")],
        [KeyboardButton("🧹 Очистить")],
    ], resize_keyboard=True)

def gif_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔴 Низкое (320px)", callback_data="gif_low")],
        [InlineKeyboardButton("🟡 Среднее (480px)", callback_data="gif_medium")],
        [InlineKeyboardButton("🟢 Высокое (640px)", callback_data="gif_high")],
    ])

# ─── КОМАНДЫ ──────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data["authorized"] = False
    ctx.user_data["mode"] = None
    await update.message.reply_text(
        f"Привет! Я {BOT_NAME}\n"
        f"Создатель: {CREATOR} — топ 1 СНГ бибинто воркер\n\n"
        f"Введи кодовое слово чтобы начать:"
    )

async def cmd_reset(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_histories.pop(update.effective_user.id, None)
    await update.message.reply_text("История AI сброшена.", reply_markup=main_kb())

async def cmd_about(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ffmpeg_status = "✅ установлен" if check_ffmpeg() else "❌ не найден (нужен для GIF и аудио)"
    text = (
        f"{BOT_NAME} v4\n"
        f"Создатель: {CREATOR} — топ 1 СНГ бибинто воркер\n\n"
        f"Функции:\n"
        f"Скачивание видео — YouTube, TikTok, Instagram, Twitter\n"
        f"GIF-мейкер — из любого видео до 15 сек\n"
        f"БАСЫ ВАЛЯТ — треки с SoundCloud в MP3\n"
        f"Аудио из видео — конвертация видео/аудио в MP3\n"
        f"AI чат — вопросы и ответы (Groq AI)\n"
        f"Погода — спроси 'погода Москва'\n"
        f"Inline-режим — @бот твой_вопрос в любом чате\n\n"
        f"ffmpeg: {ffmpeg_status}\n"
        f"Команды: /start /reset /about /status /clean\n"
    )
    await update.message.reply_text(text)

async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    files = list(TEMP_DIR.glob("*"))
    total = sum(f.stat().st_size for f in files if f.is_file()) / 1024 / 1024
    await update.message.reply_text(
        f"ffmpeg: {'✅' if check_ffmpeg() else '❌'}\n"
        f"Temp файлов: {len(files)} ({total:.1f}MB)\n"
        f"Groq модель: {GROQ_MODEL}\n"
        f"AI-историй: {len(chat_histories)}"
    )

async def cmd_clean(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    count = sum(1 for f in TEMP_DIR.glob("*") if f.is_file() and not (lambda: f.unlink() or True)())
    # Правильно:
    count = 0
    for f in TEMP_DIR.glob("*"):
        try:
            if f.is_file():
                f.unlink()
                count += 1
        except Exception:
            pass
    await update.message.reply_text(f"Очищено {count} временных файлов.")

# ─── КНОПКИ ───────────────────────────────────────────────────────────────────
async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not q.data.startswith("gif_"):
        return
    quality = q.data.replace("gif_", "")
    vpath = ctx.user_data.get("gif_path")
    if not vpath or not os.path.exists(vpath):
        await q.edit_message_text("Видео не найдено, отправь снова.")
        return
    await q.edit_message_text(f"Создаю GIF ({quality})... может занять 30-60 сек")
    gif, err = await make_gif(vpath, quality)
    cid = q.message.chat_id
    if err:
        await ctx.bot.send_message(cid, f"Ошибка GIF: {err}")
    elif gif and os.path.exists(gif):
        mb = os.path.getsize(gif) / 1024 / 1024
        if mb > 49:
            await ctx.bot.send_message(cid, f"GIF слишком большой ({mb:.0f}MB), попробуй низкое качество")
        else:
            with open(gif, "rb") as f:
                await ctx.bot.send_document(cid, f, filename="irisaio.gif", caption=f"GIF готов! ({mb:.1f}MB)")
        cleanup(gif)
    cleanup(vpath)
    ctx.user_data["gif_path"] = None
    await ctx.bot.send_message(cid, "Готово!", reply_markup=main_kb())

# ─── ОСНОВНОЙ ОБРАБОТЧИК ──────────────────────────────────────────────────────
async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    text = (msg.text or "").strip()
    uid = msg.from_user.id

    # Авторизация по кодовому слову
    if not ctx.user_data.get("authorized"):
        if text.lower() == CODEWORD:
            ctx.user_data["authorized"] = True
            ctx.user_data["mode"] = None
            await msg.reply_text(
                "Добро пожаловать! Выбери функцию:",
                reply_markup=main_kb()
            )
        else:
            await msg.reply_text("Введи кодовое слово для доступа:")
        return

    # ── Кнопки главного меню ──────────────────────────────────────────────────
    if text == "🎬 Скачать видео":
        ctx.user_data["mode"] = "video"
        await msg.reply_text(
            "Отправь ссылку на видео:\n"
            "YouTube, TikTok, Instagram, Twitter/X, VK, RuTube"
        )
        return

    if text == "🌀 Сделать GIF":
        ctx.user_data["mode"] = "gif"
        await msg.reply_text("Отправь видео файл и я сделаю из него GIF (макс 15 сек)")
        return

    if text == "🎵 БАСЫ ВАЛЯТ":
        ctx.user_data["mode"] = "bass"
        await msg.reply_text(
            "Отправь ссылку на трек SoundCloud — скачаю в MP3\n\n"
            "Пример: https://soundcloud.com/artist/trackname"
        )
        return

    if text == "🎧 Аудио из видео":
        ctx.user_data["mode"] = "audio"
        await msg.reply_text(
            "Отправь видео файл или ссылку на видео — я верну MP3\n"
            "Работает с YouTube, TikTok, Instagram и др."
        )
        return

    if text == "🤖 AI чат":
        ctx.user_data["mode"] = "ai"
        await msg.reply_text("AI чат включён! Задавай вопросы. /reset — очистить историю")
        return

    if text == "🛈 О боте":
        await cmd_about(update, ctx)
        return

    if text == "📊 Статус":
        await cmd_status(update, ctx)
        return

    if text == "🧹 Очистить":
        await cmd_clean(update, ctx)
        return

    if text == "❓ Помощь":
        await msg.reply_text(
            "IRISAIO — справка\n\n"
            "Скачать видео — отправь ссылку (YouTube, TikTok, Instagram, Twitter)\n"
            "GIF — отправь видео файл\n"
            "БАСЫ ВАЛЯТ — ссылка SoundCloud -> MP3\n"
            "Аудио из видео — ссылка или файл -> MP3\n"
            "AI чат — просто пиши любой вопрос\n"
            "Погода — напиши 'погода Москва'\n"
            "Inline — @бот вопрос в любом чате\n\n"
            "/reset — сбросить историю AI\n"
            "/about — о боте"
        )
        return

    # ── Погода ────────────────────────────────────────────────────────────────
    if text and "погода" in text.lower():
        parts = text.lower().split("погода")
        city = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "Москва"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(f"https://wttr.in/{city}?format=3&lang=ru")
                await msg.reply_text(r.text or "Не удалось получить погоду")
        except Exception as e:
            await msg.reply_text(f"Ошибка погоды: {e}")
        return

    # ── Обработка URL ─────────────────────────────────────────────────────────
    if text and is_url(text):
        mode = ctx.user_data.get("mode")

        # Режим БАСЫ ВАЛЯТ (SoundCloud)
        if mode == "bass":
            if "soundcloud.com" not in text.lower():
                await msg.reply_text("Это не SoundCloud ссылка. Отправь ссылку soundcloud.com")
                return
            await msg.chat.send_action(ChatAction.UPLOAD_AUDIO)
            st = await msg.reply_text("Скачиваю трек с SoundCloud...")
            path = await download_audio_url(text)
            if path and os.path.exists(path):
                try:
                    with open(path, "rb") as f:
                        await msg.reply_audio(f)
                    await st.delete()
                except Exception as e:
                    await st.edit_text(f"Не могу отправить файл: {e}")
                finally:
                    cleanup(path)
            else:
                await st.edit_text("Не удалось скачать. Проверь ссылку.")
            ctx.user_data["mode"] = None
            return

        # Режим Аудио из видео (любая ссылка)
        if mode == "audio":
            await msg.chat.send_action(ChatAction.UPLOAD_AUDIO)
            st = await msg.reply_text("Скачиваю и конвертирую в MP3...")
            path = await download_audio_url(text)
            if path and os.path.exists(path):
                try:
                    with open(path, "rb") as f:
                        await msg.reply_audio(f)
                    await st.delete()
                except Exception as e:
                    await st.edit_text(f"Не могу отправить файл: {e}")
                finally:
                    cleanup(path)
            else:
                await st.edit_text("Не удалось скачать аудио. Проверь ссылку.")
            ctx.user_data["mode"] = None
            return

        # Режим видео (или просто ссылка отправлена)
        await msg.chat.send_action(ChatAction.UPLOAD_VIDEO)
        st = await msg.reply_text("Скачиваю видео...")
        path, title, err = await download_video(text)
        if not path or not os.path.exists(path):
            await st.edit_text(f"Не удалось скачать: {err or 'неизвестная ошибка'}")
            return
        mb = os.path.getsize(path) / 1024 / 1024
        if mb > 49:
            await st.edit_text(f"Видео слишком большое ({mb:.0f}MB, лимит Telegram 50MB)")
            cleanup(path)
            return
        await st.edit_text(f"Отправляю ({mb:.1f}MB)...")
        try:
            with open(path, "rb") as f:
                await msg.reply_video(f, caption=(title or "")[:100], supports_streaming=True)
        except Exception:
            with open(path, "rb") as f:
                await msg.reply_document(f, filename="video.mp4")
        cleanup(path)
        await st.delete()
        ctx.user_data["mode"] = None
        return

    # ── Файлы (видео/аудио) ───────────────────────────────────────────────────
    if msg.video or (msg.document and msg.document.mime_type and
                     ("video" in msg.document.mime_type or "audio" in msg.document.mime_type)):
        fobj = msg.video or msg.document
        if fobj.file_size > 50 * 1024 * 1024:
            await msg.reply_text("Файл слишком большой (макс 50MB)")
            return

        st = await msg.reply_text("Загружаю файл...")
        tgf = await fobj.get_file()
        is_video = msg.video or (msg.document and "video" in (msg.document.mime_type or ""))
        ext = "mp4" if is_video else "mp3"
        vpath = str(TEMP_DIR / f"{tgf.file_id}.{ext}")
        await tgf.download_to_drive(vpath)
        await st.delete()

        mode = ctx.user_data.get("mode")

        if mode == "gif":
            ctx.user_data["gif_path"] = vpath
            await msg.reply_text("Выбери качество GIF:", reply_markup=gif_kb())

        elif mode == "audio":
            st2 = await msg.reply_text("Конвертирую в MP3...")
            try:
                if not vpath.lower().endswith(".mp3"):
                    mp3 = await convert_to_mp3(vpath)
                    cleanup(vpath)
                    vpath = mp3
                with open(vpath, "rb") as f:
                    await msg.reply_audio(f)
                await st2.delete()
            except Exception as e:
                await st2.edit_text(f"Ошибка конвертации: {e}")
            finally:
                cleanup(vpath)
            ctx.user_data["mode"] = None

        else:
            # По умолчанию — GIF если видео
            if vpath.endswith(".mp4"):
                ctx.user_data["gif_path"] = vpath
                await msg.reply_text("Хочешь сделать GIF? Выбери качество:", reply_markup=gif_kb())
            else:
                await msg.reply_text("Файл получен. Используй кнопки меню.")
        return

    # ── AI чат ────────────────────────────────────────────────────────────────
    if text:
        await msg.chat.send_action(ChatAction.TYPING)
        ans = await ask_ai(uid, text)
        for i in range(0, len(ans), 4000):
            await msg.reply_text(ans[i:i + 4000])

# ─── INLINE РЕЖИМ ─────────────────────────────────────────────────────────────
async def on_inline(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.inline_query.query.strip()
    if not q:
        await update.inline_query.answer([
            InlineQueryResultArticle(
                id="tip", title="Задай вопрос AI",
                description="Напиши запрос после @бота",
                input_message_content=InputTextMessageContent("Напиши: @бот твой_вопрос"),
            )
        ], cache_time=10)
        return

    ans = await ask_ai(0, q)
    safe_ans = ans[:3000]
    await update.inline_query.answer([
        InlineQueryResultArticle(
            id="ai",
            title=q[:50],
            description=ans[:100],
            input_message_content=InputTextMessageContent(
                f"Вопрос: {q}\n\nAI: {safe_ans}"
            ),
        )
    ], cache_time=30)

# ─── ОБРАБОТЧИК ОШИБОК ────────────────────────────────────────────────────────
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    log.error("Ошибка при обработке апдейта: %s", update, exc_info=context.error)

# ─── ЗАПУСК ───────────────────────────────────────────────────────────────────
def main():
    if not BOT_TOKEN or "ВСТАВЬ" in BOT_TOKEN:
        log.error("BOT_TOKEN не установлен! Вставь токен в bot.py или переменную окружения BOT_TOKEN")
        sys.exit(1)
    if not GROQ_KEY or "ВСТАВЬ" in GROQ_KEY:
        log.warning("GROQ_KEY не установлен — AI работать не будет")

    print("\n" + "═" * 52)
    print("  IRISAIO BOT v4")
    print(f"  Создатель: {CREATOR} — топ 1 СНГ бибинто воркер")
    print("═" * 52)
    print(f"  ffmpeg: {'OK' if check_ffmpeg() else 'НЕ НАЙДЕН'}")
    print(f"  Groq модель: {GROQ_MODEL}")
    print("═" * 52 + "\n")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_error_handler(error_handler)
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("reset", cmd_reset))
    app.add_handler(CommandHandler("about", cmd_about))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("clean", cmd_clean))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(InlineQueryHandler(on_inline))
    app.add_handler(MessageHandler(
        filters.TEXT | filters.VIDEO | filters.Document.ALL,
        on_message
    ))

    print("Бот запущен!")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    asyncio.set_event_loop(asyncio.new_event_loop())
    main()
