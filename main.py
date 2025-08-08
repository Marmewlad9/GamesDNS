import asyncio
import random
from typing import Dict, Set, Optional, List

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardButton, InlineKeyboardMarkup
)

# =======================
# НАСТРОЙКИ
# =======================
API_TOKEN = "7032339214:AAG98VVGwkKNcFcElRevIJe_UpEUZbGLtV0"   # <-- ВСТАВЬ ТОЧНЫЙ ТОКЕН
ADMIN_IDS = [7879310153, 7731182227, 7805290437, 7971426625]    # <-- ID администраторов
ALLOWED_CHAT_ID = -1002323789030           # <-- ID разрешённого чата (супергруппа: -100...)

DRAW_INTERVAL_SEC = 20                     # интервал между линиями (сек)
FALSE_BINGO_LIMIT = 2                      # 2 ложных "бинго" → исключение

# =======================
# СОСТОЯНИЕ
# =======================
participants: Dict[int, Dict[str, Set[int]]] = {}   # user_id -> {"username": str, "numbers": set}
warnings_count: Dict[int, int] = {}                 # user_id -> предупреждения
draw_lines: List[List[int]] = []                    # история линий (каждая линия = 5 чисел)

# Защита от спама кнопки "Участвовать"
pending_join_requests: Set[int] = set()             # user_id -> уже нажали кнопку, но не ввели числа

# Сообщения
welcome_msg_id: Optional[int] = None                # приветствие с кнопкой "Участвовать"
participants_msg_id: Optional[int] = None           # служебный список участников
numbers_master_msg_id: Optional[int] = None         # МАСТЕР-ПОСТ (всегда закреплён, редактируемый)
last_line_msg_id: Optional[int] = None              # последний закреплённый "лайновый" пост

# Флаги
game_started: bool = False
paused_for_verification: bool = False
pending_claim_user_id: Optional[int] = None

# Фоновая задача
game_task: Optional[asyncio.Task] = None

# Кэш текста мастера, чтобы не ловить "message is not modified"
_last_master_text: Optional[str] = None
_last_participants_text: Optional[str] = None  # кэш текста участников

# =======================
# КЛАВИАТУРЫ
# =======================
join_kb = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Присоединиться к игре ⭐", callback_data="join")]
])

rules_kb = InlineKeyboardMarkup(inline_keyboard=[
    [InlineKeyboardButton(text="Правила игры 📝", callback_data="rules")]
])

def verify_kb(user_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Подтвердить победу", callback_data=f"verify_yes:{user_id}"),
            InlineKeyboardButton(text="❌ Отклонить и продолжить", callback_data=f"verify_no:{user_id}"),
        ],
        [
            InlineKeyboardButton(text="🛑 Отклонить и завершить", callback_data=f"verify_stop:{user_id}")
        ]
    ])

# =======================
# ОФОРМЛЕНИЕ
# =======================
def h1(text: str) -> str:
    return f"🎮 {text}"

def hint(text: str) -> str:
    return f"ℹ️ {text}"

def format_participants_text() -> str:
    title = h1(f"Участники ({len(participants)})")
    if not participants:
        return f"{title}\n\n⛔ Пока никого нет.\n\n" + hint("Нажмите «Присоединиться к игре» и отправьте 5 уникальных чисел (1–100) через пробел.")
    
    lines = []
    for i, p in enumerate(participants.values(), start=1):
        username = p["username"] or "Без ника"
        shown = username if username.startswith("@") else f"@{username}"
        nums = " ".join(map(str, sorted(p["numbers"])))
        
        # Красивый формат для каждого участника
        lines.append(f"👤 {i}. {shown}")
        lines.append(f"   🎯 Числа: {nums}")
        lines.append("")  # пустая строка для разделения
    
    return f"{title}\n\n" + "\n".join(lines).rstrip()

def format_line(line: List[int]) -> str:
    # линия с числами через пробел
    return " ".join(map(str, line))

def format_draw_lines_master() -> str:
    """
    Мастер-пост: всегда весь список линий, красиво оформленный.
    Пример:
    🎮 История линий
    
    ─────────────────────────────
    🎯 51 3 94 87 50
    ─────────────────────────────
    🎯 87 63 14 75 13
    ─────────────────────────────
    ...
    """
    title = h1("История линий")
    if not draw_lines:
        return f"{title}\n\n⏳ Линии ещё не выпадали."
    
    lines_with_separators = []
    for line in draw_lines:
        lines_with_separators.append(f"🎯 {format_line(line)}")
        lines_with_separators.append("─────────────────────────────")
    
    body = "\n".join(lines_with_separators)
    return f"{title}\n\n{body}"

def format_line_post_full_history() -> str:
    """
    Текст для «лайнового» поста — тоже вся история,
    но с заголовком для текущей линии.
    """
    if not draw_lines:
        return "⏳ Линии ещё не выпадали."
    current_idx = len(draw_lines)
    header = f"🧾 Текущая линия: #{current_idx:02d}\n"
    return header + format_draw_lines_master()

def format_status() -> str:
    status = "🟢 Игра идёт" if game_started else ("⏸ Пауза (проверка бинго)" if paused_for_verification else "🔴 Игра не идёт")
    total = len(participants)
    last_line = format_line(draw_lines[-1]) if draw_lines else "—"
    return (
        f"{h1('Статус')}\n\n"
        f"📊 {status}\n"
        f"👥 Участников: {total}\n"
        f"🧾 Линий: {len(draw_lines)}\n"
        f"🧩 Последняя: 🎯 {last_line}\n"
        f"⏱ Интервал: {DRAW_INTERVAL_SEC} сек."
    )

def format_game_info() -> str:
    """Форматирование информации о игре в стиле из изображений"""
    if not participants:
        return (
            "🎮 Для начала игры нужен минимум 1 человек\n"
            "👥 Сейчас в игре 0\n"
            "📝 Список игроков (0):\n\n"
            "⛔ Пока никого нет"
        )
    
    lines = []
    for i, p in enumerate(participants.values(), start=1):
        username = p["username"] or "Без ника"
        shown = username if username.startswith("@") else f"@{username}"
        nums = " ".join(map(str, sorted(p["numbers"])))
        
        # Красивый формат для каждого участника
        lines.append(f"👤 {i}. {shown}")
        lines.append(f"   🎯 Числа: {nums}")
        lines.append("")  # пустая строка для разделения
    
    return (
        f"🎮 Для начала игры нужен минимум 1 человек\n"
        f"👥 Сейчас в игре {len(participants)}\n"
        f"📝 Список игроков ({len(participants)}):\n\n"
        + "\n".join(lines).rstrip()
    )

# =======================
# СЛУЖЕБНЫЕ
# =======================
async def update_participants_message(bot: Bot):
    await ensure_participants_message(bot)

async def restore_join_button(bot: Bot):
    """Восстанавливает кнопку 'Участвовать' в приветственном сообщении"""
    if welcome_msg_id is None:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=ALLOWED_CHAT_ID,
            message_id=welcome_msg_id,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Присоединиться к игре ⭐", callback_data="join")],
                [InlineKeyboardButton(text="Правила игры 📝", callback_data="rules")]
            ])
        )
    except Exception:
        pass

async def remove_join_button(bot: Bot):
    """Удаляет кнопку 'Участвовать' из приветственного сообщения"""
    if welcome_msg_id is None:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=ALLOWED_CHAT_ID,
            message_id=welcome_msg_id,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Правила игры 📝", callback_data="rules")]
            ])
        )
    except Exception:
        pass

async def ensure_master_numbers_message(bot: Bot):
    """
    Держим МАСТЕР-ПОСТ (вся история) ВСЕГДА закреплённым.
    Если не существует — создаём и пиним.
    Если существует и текст изменился — редактируем.
    Если редактировать не получается — пересоздаём и пиним.
    """
    global numbers_master_msg_id, _last_master_text
    new_text = format_draw_lines_master()

    # создать, если нет
    if numbers_master_msg_id is None:
        try:
            sent = await bot.send_message(chat_id=ALLOWED_CHAT_ID, text=new_text)
            numbers_master_msg_id = sent.message_id
            _last_master_text = new_text
            try:
                await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=numbers_master_msg_id, disable_notification=True)
            except Exception as e:
                print(f"[PIN] master pin fail: {e}")
        except Exception as e:
            print(f"[MASTER] create fail: {e}")
        return

    # обновить текст
    if new_text != _last_master_text:
        try:
            await bot.edit_message_text(chat_id=ALLOWED_CHAT_ID, message_id=numbers_master_msg_id, text=new_text)
            _last_master_text = new_text
        except Exception as e:
            # пересоздать и закрепить
            print(f"[MASTER] edit fail, recreate: {e}")
            try:
                sent = await bot.send_message(chat_id=ALLOWED_CHAT_ID, text=new_text)
                numbers_master_msg_id = sent.message_id
                _last_master_text = new_text
                try:
                    await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=numbers_master_msg_id, disable_notification=True)
                except Exception as e2:
                    print(f"[PIN] master re-pin fail: {e2}")
            except Exception as e3:
                print(f"[MASTER] recreate fail: {e3}")
    # Мастер-пост уже существует и актуален

async def post_and_pin_line_full_history(bot: Bot):
    """
    Публикуем пост с ВЕСЬМИ линиями (полная история),
    закрепляем его как текущий "лайновый".
    Порядок:
      1) удалить прошлый лайновый пост,
      2) отправить новый пост,
      3) закрепить новый лайновый пост.
    """
    global last_line_msg_id
    text = format_line_post_full_history()

    # 1) удалить прошлый лайновый пост
    if last_line_msg_id:
        try:
            await bot.delete_message(chat_id=ALLOWED_CHAT_ID, message_id=last_line_msg_id)
            last_line_msg_id = None
        except Exception as e:
            print(f"[DELETE] last line delete fail: {e}")

    # 2) отправить новый пост
    try:
        sent = await bot.send_message(chat_id=ALLOWED_CHAT_ID, text=text)
    except Exception as e:
        print(f"[LINE] send fail: {e}")
        return

    # 3) закрепить новый лайновый пост
    try:
        await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=sent.message_id, disable_notification=True)
        last_line_msg_id = sent.message_id
    except Exception as e:
        print(f"[PIN] line pin fail: {e}")
        # Если не удалось закрепить, всё равно сохраняем ID для следующего удаления
        last_line_msg_id = sent.message_id

async def ensure_participants_message(bot: Bot):
    """
    Держим сообщение участников ВСЕГДА закреплённым.
    Если не существует — создаём и пиним.
    Если существует и текст изменился — редактируем.
    Если редактировать не получается — пересоздаём и пиним.
    """
    global participants_msg_id, _last_participants_text
    new_text = format_participants_text()

    # создать, если нет
    if participants_msg_id is None:
        try:
            sent = await bot.send_message(chat_id=ALLOWED_CHAT_ID, text=new_text)
            participants_msg_id = sent.message_id
            _last_participants_text = new_text
            try:
                await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=participants_msg_id, disable_notification=True)
            except Exception as e:
                print(f"[PIN] participants pin fail: {e}")
        except Exception as e:
            print(f"[PARTICIPANTS] create fail: {e}")
        return

    # обновить текст
    if new_text != _last_participants_text:
        try:
            await bot.edit_message_text(chat_id=ALLOWED_CHAT_ID, message_id=participants_msg_id, text=new_text)
            _last_participants_text = new_text
        except Exception as e:
            # пересоздать и закрепить
            print(f"[PARTICIPANTS] edit fail, recreate: {e}")
            try:
                sent = await bot.send_message(chat_id=ALLOWED_CHAT_ID, text=new_text)
                participants_msg_id = sent.message_id
                _last_participants_text = new_text
                try:
                    await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=participants_msg_id, disable_notification=True)
                except Exception as e2:
                    print(f"[PIN] participants re-pin fail: {e2}")
            except Exception as e3:
                print(f"[PARTICIPANTS] recreate fail: {e3}")

def reset_round_only():
    global draw_lines, paused_for_verification, pending_claim_user_id
    global numbers_master_msg_id, _last_master_text, last_line_msg_id
    global participants_msg_id, _last_participants_text
    draw_lines.clear()
    paused_for_verification = False
    pending_claim_user_id = None
    numbers_master_msg_id = None
    _last_master_text = None
    last_line_msg_id = None
    participants_msg_id = None
    _last_participants_text = None

def reset_state_all():
    global participants, warnings_count, pending_join_requests
    global welcome_msg_id, participants_msg_id
    global game_started, paused_for_verification, pending_claim_user_id, game_task
    global _last_participants_text
    reset_round_only()
    participants.clear()
    warnings_count.clear()
    pending_join_requests.clear()
    _last_participants_text = None
    welcome_msg_id = None
    participants_msg_id = None
    game_started = False
    paused_for_verification = False
    pending_claim_user_id = None
    if game_task and not game_task.done():
        game_task.cancel()
    game_task = None

async def resume_loop_if_needed(bot: Bot, source_message: Message):
    """Возобновляет цикл, если был остановлен (после отклонения бинго)."""
    global game_task, game_started

    async def loop():
        global game_started
        try:
            while game_started:
                await asyncio.sleep(DRAW_INTERVAL_SEC)
                if not game_started:
                    break
                new_line = [random.randint(1, 100) for _ in range(5)]
                draw_lines.append(new_line)
                try:
                    # обновляем мастер-пост (всегда закреплён)
                    await ensure_master_numbers_message(bot)
                    # отправляем лайновый пост (вся история), закрепляем; прошлый лайновый — удаляем
                    await post_and_pin_line_full_history(bot)
                except Exception as e:
                    print(f"[ERROR] update messages: {e}")
                    # Продолжаем цикл даже если обновление сообщений не удалось
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[ERROR] resume loop: {e}")
            game_started = False

    if not game_started:
        game_started = True
    if game_task is None or game_task.done():
        game_task = asyncio.create_task(loop())
        await source_message.answer("▶️ Розыгрыш продолжен.")
    else:
        await source_message.answer("▶️ Розыгрыш уже идёт.")

# =======================
# ДЕКОРАТОРЫ ДОСТУПА
# =======================
def admin_only(func):
    async def wrapper(message: Message, **kwargs):
        if message.chat.id != ALLOWED_CHAT_ID:
            return
        if message.from_user.id not in ADMIN_IDS:
            return
        return await func(message, **kwargs)
    return wrapper

def allow_chat_message(func):
    async def wrapper(message: Message, **kwargs):
        if message.chat.id != ALLOWED_CHAT_ID:
            return
        return await func(message, **kwargs)
    return wrapper

def allow_chat_callback(func):
    async def wrapper(call: CallbackQuery, **kwargs):
        print(f"[DEBUG] allow_chat_callback: chat_id={call.message.chat.id}, ALLOWED_CHAT_ID={ALLOWED_CHAT_ID}")
        if call.message.chat.id != ALLOWED_CHAT_ID:
            print(f"[DEBUG] Chat not allowed, ignoring callback")
            await call.answer()
            return
        print(f"[DEBUG] Chat allowed, calling function")
        return await func(call, **kwargs)
    return wrapper

# =======================
# ИНИЦИАЛИЗАЦИЯ
# =======================
dp = Dispatcher()

# =======================
# АДМИН-КОМАНДЫ
# =======================
@dp.message(Command("b_start"))
@admin_only
async def b_start(message: Message, bot: Bot, **kwargs):
    reset_state_all()

    welcome = await message.answer(
        "Начался набор в игру БИНГО ⏳\n\n"
        f"-Время между числами(сек.): {DRAW_INTERVAL_SEC}\n"
        "-Количество чисел за раз: 5\n"
        "-Максимальное число: 100",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Присоединиться к игре ⭐", callback_data="join")],
            [InlineKeyboardButton(text="Правила игры 📝", callback_data="rules")]
        ])
    )
    global welcome_msg_id
    welcome_msg_id = welcome.message_id
    try:
        await bot.pin_chat_message(chat_id=ALLOWED_CHAT_ID, message_id=welcome_msg_id, disable_notification=True)
    except Exception:
        pass

    # Создаем закрепленное сообщение участников
    await ensure_participants_message(bot)

@dp.message(Command("b_status"))
@admin_only
async def b_status(message: Message, **kwargs):
    await message.reply(format_status())

@dp.message(Command("b_interval"))
@admin_only
async def b_interval(message: Message, **kwargs):
    global DRAW_INTERVAL_SEC
    parts = message.text.strip().split()
    if len(parts) != 2:
        await message.reply("Использование: /b_interval <сек>")
        return
    try:
        val = int(parts[1])
        if not 1 <= val <= 3600:
            await message.reply("Интервал должен быть от 1 до 3600 сек.")
            return
        DRAW_INTERVAL_SEC = val
        await message.reply(f"⏱ Интервал установлен: {DRAW_INTERVAL_SEC} сек.")
    except ValueError:
        await message.reply("Интервал должен быть числом (в секундах).")

@dp.message(Command("b_run"))
@admin_only
async def b_run(message: Message, bot: Bot, **kwargs):
    global game_started, game_task
    if game_started or paused_for_verification:
        await message.reply("❌ Игра уже идёт или стоит на паузе проверки.")
        return
    if not participants:
        await message.reply("❌ Нет участников. Сначала /b_start и дождитесь участников.")
        return

    game_started = True
    reset_round_only()

    # первая линия сразу
    first_line = [random.randint(1, 100) for _ in range(5)]
    draw_lines.append(first_line)

    # 1) мастер-пост (всегда закреплён) + 2) «лайновый» пост (вся история), закрепить
    await ensure_master_numbers_message(bot)
    await post_and_pin_line_full_history(bot)
    
    # Удаляем кнопку "Присоединиться к игре"
    await remove_join_button(bot)

    await message.reply(f"🚀 Розыгрыш начался! Новая линия из 5 чисел — каждые {DRAW_INTERVAL_SEC} сек.")

    async def loop():
        global game_started
        try:
            while game_started:
                await asyncio.sleep(DRAW_INTERVAL_SEC)
                if not game_started:
                    break
                new_line = [random.randint(1, 100) for _ in range(5)]
                draw_lines.append(new_line)
                try:
                    await ensure_master_numbers_message(bot)
                    await post_and_pin_line_full_history(bot)
                except Exception as e:
                    print(f"[ERROR] update messages: {e}")
                    # Продолжаем цикл даже если обновление сообщений не удалось
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[ERROR] main loop: {e}")
            game_started = False

    game_task = asyncio.create_task(loop())

@dp.message(Command("b_stop"))
@admin_only
async def b_stop(message: Message, bot: Bot, **kwargs):
    global game_started, game_task, paused_for_verification, pending_claim_user_id
    if not (game_started or paused_for_verification):
        await message.reply("Игра не идёт.")
        return
    game_started = False
    paused_for_verification = False
    pending_claim_user_id = None
    if game_task and not game_task.done():
        game_task.cancel()
    
    # Восстанавливаем кнопку "Присоединиться к игре"
    await restore_join_button(bot)
    
    await message.reply("⏹ Игра остановлена администратором.")

# =======================
# КНОПКИ (всем, но нельзя после старта)
# =======================
@dp.callback_query(F.data == "join")
@allow_chat_callback
async def join_game(call: CallbackQuery, **kwargs):
    print(f"[DEBUG] Join button pressed by user {call.from_user.id}")
    user_id = call.from_user.id
    
    # Проверяем, не началась ли уже игра
    if game_started:
        await call.answer("❌ Игра уже началась. Присоединиться нельзя.", show_alert=True)
        return

    # Проверяем, не участвует ли уже пользователь
    if user_id in participants:
        await call.answer("❌ Вы уже участвуете в игре!", show_alert=True)
        return

    # Проверяем, не нажимал ли уже пользователь кнопку
    if user_id in pending_join_requests:
        await call.answer("⏳ Вы уже нажали кнопку. Отправьте 5 чисел или подождите.", show_alert=True)
        return

    # Добавляем пользователя в список ожидающих ввода чисел
    pending_join_requests.add(user_id)

    username_line = f"@{call.from_user.username}" if call.from_user.username else call.from_user.full_name
    await call.message.answer(
        f"{username_line}, введи свои числа\n"
        "Каждое число не должно быть больше 100\n"
        "Пример: 38 22 5 78 24"
    )
    await call.answer("✅ Инструкция отправлена! Отправьте 5 чисел.")
    print(f"[DEBUG] Join instruction sent to user {call.from_user.id}")

@dp.callback_query(F.data == "rules")
@allow_chat_callback
async def show_rules(call: CallbackQuery, **kwargs):
    print(f"[DEBUG] Rules button pressed by user {call.from_user.id}")
    rules_text = (
        "📝 Правила игры БИНГО:\n\n"
        "1. Нажмите «Присоединиться к игре»\n"
        "2. Отправьте 5 чисел от 1 до 100\n"
        "3. Дождитесь начала игры\n"
        "4. Когда все ваши числа выпадут, напишите «бинго»\n"
        "5. Первый правильно заявивший бинго - победитель!\n\n"
        "⚠️ Ложные заявки приводят к исключению"
    )
    try:
        await call.answer(rules_text, show_alert=True)
        print(f"[DEBUG] Rules shown successfully to user {call.from_user.id}")
    except Exception as e:
        print(f"[DEBUG] Error showing rules: {e}")
        # Если текст слишком длинный, отправляем короткое сообщение
        try:
            await call.answer("📝 Правила игры", show_alert=True)
            await call.message.answer(
                "📝 Правила игры БИНГО:\n\n"
                "1. Нажмите «Присоединиться к игре»\n"
                "2. Отправьте 5 уникальных чисел от 1 до 100 через пробел\n"
                "3. Дождитесь начала игры\n"
                "4. Когда все ваши числа выпадут, напишите «бинго»\n"
                "5. Первый правильно заявивший бинго - победитель!\n\n"
                "⚠️ Ложные заявки бинго приводят к исключению из игры"
            )
            print(f"[DEBUG] Rules sent as message to user {call.from_user.id}")
        except Exception as e2:
            print(f"[DEBUG] Failed to send rules as message: {e2}")
            await call.answer("❌ Ошибка при показе правил", show_alert=True)

# Убираем обработчик join_processing, так как он больше не нужен

# =======================
# ВВОД ЧИСЕЛ (всем до старта)
# =======================
@dp.message(F.text & ~F.text.startswith("/") & ~F.text.regexp(r"(?i)^\s*бинго\s*$"))
@allow_chat_message
async def numbers_handler(message: Message, bot: Bot, **kwargs):
    if game_started:
        return  # после старта нельзя добавляться/менять числа

    user_id = message.from_user.id
    
    # Проверяем, не участвует ли уже пользователь
    if user_id in participants:
        return

    # Проверяем, нажимал ли пользователь кнопку "Участвовать"
    if user_id not in pending_join_requests:
        return  # игнорируем сообщения от тех, кто не нажимал кнопку

    parts = message.text.strip().split()
    if len(parts) != 5:
        await message.reply("❌ Нужно ровно 5 чисел! Попробуйте ещё раз.")
        return
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        await message.reply("❌ Все числа должны быть цифрами! Попробуйте ещё раз.")
        return
    if len(set(nums)) != 5:
        await message.reply("❌ Числа должны быть разными! Попробуйте ещё раз.")
        return
    if not all(1 <= n <= 100 for n in nums):
        await message.reply("❌ Числа должны быть от 1 до 100! Попробуйте ещё раз.")
        return

    username = f"@{message.from_user.username}" if message.from_user.username else message.from_user.full_name
    participants[user_id] = {"username": username, "numbers": set(nums)}
    warnings_count[user_id] = 0
    
    # Убираем пользователя из списка ожидающих
    pending_join_requests.discard(user_id)

    await message.reply("Твои числа приняты 👍")
    await update_participants_message(message.bot)
    
    # Восстанавливаем кнопку "Участвовать" в приветственном сообщении
    await restore_join_button(bot)

# =======================
# "БИНГО" (всем) + ложные бинго
# =======================
@dp.message(F.text.regexp(r"(?i)^\s*бинго\s*$"))
@allow_chat_message
async def bingo_check(message: Message, **kwargs):
    global paused_for_verification, game_started, pending_claim_user_id
    user_id = message.from_user.id

    if user_id not in participants:
        await message.reply("❌ Вы не участвуете в игре. Нажмите «Присоединиться к игре» и отправьте 5 чисел до начала игры.")
        return

    if not game_started and not paused_for_verification:
        await message.reply("Игра сейчас не идёт.")
        return

    if paused_for_verification:
        await message.reply("Проверка предыдущей заявки ещё идёт. Подождите.")
        return

    seen = {n for line in draw_lines for n in line}
    user_nums = participants[user_id]["numbers"]

    if not user_nums.issubset(seen):
        count = warnings_count.get(user_id, 0) + 1
        warnings_count[user_id] = count
        if count >= FALSE_BINGO_LIMIT:
            username = participants[user_id]["username"]
            participants.pop(user_id, None)
            warnings_count.pop(user_id, None)
            await message.reply(f"🚫 Ложное бинго ({FALSE_BINGO_LIMIT}/{FALSE_BINGO_LIMIT}). {username} исключён из участников.")
            await update_participants_message(message.bot)
        else:
            await message.reply(f"⚠️ Ложное бинго ({count}/{FALSE_BINGO_LIMIT}). У вас ещё не все числа выпали.")
        return

    # Все числа выпали — пауза и заявка админу
    print(f"[DEBUG] Bingo confirmed for user {user_id}, setting flags")
    paused_for_verification = True
    game_started = False
    pending_claim_user_id = user_id
    print(f"[DEBUG] Flags set: paused_for_verification={paused_for_verification}, pending_claim_user_id={pending_claim_user_id}")

    uname = participants[user_id]["username"]
    await message.answer(
        f"🛑 Заявка на бинго от {uname} передана администратору.",
        reply_markup=verify_kb(user_id)
    )

# =======================
# ПРОВЕРКА АДМИНОМ ЗАЯВКИ (кнопки очищаются)
# =======================
@dp.callback_query(F.data.regexp(r"^verify_(yes|no|stop):(\d+)$"))
@allow_chat_callback
async def verify_bingo(call: CallbackQuery, bot: Bot, **kwargs):
    global paused_for_verification, game_started, pending_claim_user_id, game_task

    print(f"[DEBUG] verify_bingo called with data: {call.data}")
    
    action, uid_str = call.data.split(":")
    uid = int(uid_str)
    
    print(f"[DEBUG] action: {action}, uid: {uid}")
    print(f"[DEBUG] call.from_user.id: {call.from_user.id}, ADMIN_IDS: {ADMIN_IDS}")
    print(f"[DEBUG] paused_for_verification: {paused_for_verification}, pending_claim_user_id: {pending_claim_user_id}")

    if call.from_user.id not in ADMIN_IDS:
        print(f"[DEBUG] Not admin, rejecting")
        await call.answer("❌ Только администратор может принимать решения.", show_alert=True)
        return

    if not paused_for_verification or pending_claim_user_id != uid:
        print(f"[DEBUG] No active claim or wrong user")
        await call.answer("Нет активной заявки на проверку.", show_alert=True)
        return

    # Убираем кнопки
    try:
        await call.message.edit_reply_markup(reply_markup=None)
    except Exception as e:
        print(f"[DEBUG] Failed to remove buttons: {e}")

    print(f"[DEBUG] Processing action: {action}")
    
    if action == "verify_yes":
        print(f"[DEBUG] Confirming victory for user {uid}")
        username = participants.get(uid, {}).get("username", "игрок")
        participants.pop(uid, None)
        warnings_count.pop(uid, None)
        paused_for_verification = False
        pending_claim_user_id = None
        game_started = False
        # Останавливаем игровой цикл
        if game_task and not game_task.done():
            game_task.cancel()
        await call.message.answer(f"🎉 Админ подтвердил победу {username}! Игра завершена.")
        await update_participants_message(bot)
        # Восстанавливаем кнопку "Присоединиться к игре"
        await restore_join_button(bot)
        print(f"[DEBUG] Victory confirmed for {username}")
    elif action == "verify_no":
        print(f"[DEBUG] Rejecting and continuing")
        # продолжить
        paused_for_verification = False
        pending_claim_user_id = None
        await resume_loop_if_needed(bot, call.message)
    else:
        print(f"[DEBUG] Rejecting and stopping")
        # завершить без победителя
        paused_for_verification = False
        pending_claim_user_id = None
        game_started = False
        if game_task and not game_task.done():
            game_task.cancel()
        await call.message.answer("🛑 Заявка отклонена. Игра завершена без победителя.")
        # Восстанавливаем кнопку "Присоединиться к игре"
        await restore_join_button(bot)

    await call.answer()

# =======================
# HELP
# =======================
@dp.message(Command("b_admins"))
@admin_only
async def show_admins(message: Message, **kwargs):
    admin_list = "\n".join([f"• {admin_id}" for admin_id in ADMIN_IDS])
    await message.reply(f"👥 Список администраторов:\n{admin_list}")

@dp.message(Command("b_help"))
@allow_chat_message
async def help_cmd(message: Message, **kwargs):
    admin_text = "📜 Команды администратора:\n"
    if message.from_user.id in ADMIN_IDS:
        admin_text += (
            "/b_start — новый раунд\n"
            "/b_run — запустить розыгрыш\n"
            "/b_stop — остановить\n"
            "/b_status — статус\n"
            "/b_interval <сек> — интервал\n"
            "/b_admins — список администраторов\n\n"
        )
    else:
        admin_text += "Команды администратора недоступны\n\n"
    
    await message.answer(
        admin_text +
        "📜 Общие команды:\n"
        "/b_help — эта справка\n\n"
        "👥 Участие:\n"
        "• Нажмите «Присоединиться к игре» (до начала игры)\n"
        "• Отправьте 5 уникальных чисел 1–100 через пробел\n"
        "• Когда все ваши числа выпадут — напишите: бинго\n"
        f"• Ложное бинго: предупреждение. {FALSE_BINGO_LIMIT} предупреждения → исключение."
    )

# =======================
# ЗАПУСК
# =======================
async def main():
    if "PASTE_YOUR_REAL_TOKEN_HERE" in API_TOKEN:
        raise RuntimeError("Укажи корректный API_TOKEN от BotFather.")
    bot = Bot(token=API_TOKEN)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())