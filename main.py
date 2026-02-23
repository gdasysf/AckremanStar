import logging
import os
import sqlite3
import requests
import asyncio
from aiogram import Bot, Dispatcher, types
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ContentType
from aiogram.utils import executor
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup
from aiogram.contrib.fsm_storage.memory import MemoryStorage
from datetime import datetime

# ================== НАСТРОЙКИ ==================
TELEGRAM_BOT_TOKEN = '8400694323:AAFZEHgFnHdqXNJBLpaejvVDpXPq5lvcD_k'  # замените на свой токен
CRYPTO_BOT_TOKEN = '537368:AAapQ2xhf4JAGr7Z91Zmk7ajVCJnQV1wzr2'  # токен от @CryptoBot
ADMIN_IDS = [1351937868]  # замените на свой ID

WELCOME_IMAGE = 'huy.png'  # файл с изображением

CHANNEL_LINK = "https://t.me/tunnelccc"
SUPPORT_USERNAME = "@peypu"

STAR_TO_RUB = 1.25          # 1 звезда = 1.25 руб
USD_TO_RUB = 76.75          # 1 доллар = 76.75 руб

# Ссылка для Dalink
DALINK_URL = "https://dalink.to/ackerman12345"

# Crypto Bot API
CRYPTO_API_URL = '537368:AAapQ2xhf4JAGr7Z91Zmk7ajVCJnQV1wzr2'

# ================== БД ==================
conn = sqlite3.connect('ackerstar.db', check_same_thread=False)
cursor = conn.cursor()

# Пользователи (без баланса)
cursor.execute('''
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    last_name TEXT,
    is_blocked INTEGER DEFAULT 0,
    is_admin INTEGER DEFAULT 0,
    registered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
''')

# Заказы
cursor.execute('''
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    stars_amount INTEGER,              -- сколько звёзд куплено
    rub_amount REAL,                    -- сумма в рублях
    payment_method TEXT,                -- 'dalink' или 'crypto'
    screenshot_file_id TEXT,            -- для dalink
    invoice_id TEXT,                     -- для crypto
    status TEXT,                         -- 'pending', 'paid', 'rejected'
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    confirmed_at TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users (id)
)
''')
conn.commit()

# ================== БОТ ==================
storage = MemoryStorage()
bot = Bot(token=TELEGRAM_BOT_TOKEN, parse_mode=types.ParseMode.HTML)
dp = Dispatcher(bot, storage=storage)

logging.basicConfig(level=logging.INFO)

# ================== ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ==================
def get_user(user_id):
    cursor.execute('SELECT * FROM users WHERE id = ?', (user_id,))
    return cursor.fetchone()

def add_user(user_id, username, first_name, last_name):
    cursor.execute('''
        INSERT OR IGNORE INTO users (id, username, first_name, last_name)
        VALUES (?, ?, ?, ?)
    ''', (user_id, username, first_name, last_name))
    conn.commit()

def is_blocked(user_id):
    user = get_user(user_id)
    return user and user[4] == 1

def is_admin(user_id):
    if user_id in ADMIN_IDS:
        return True
    user = get_user(user_id)
    return user and user[5] == 1

# ================== CRYPTO BOT API ==================
def create_crypto_invoice(asset, amount_rub):
    """
    Создаёт счёт в Crypto Bot на сумму amount_rub в рублях,
    конвертирует в USD по курсу и создаёт инвойс в USDT.
    """
    amount_usd = round(amount_rub / USD_TO_RUB, 2)  # сумма в долларах с двумя знаками
    if amount_usd < 0.01:
        return None
    url = f"{CRYPTO_API_URL}/createInvoice"
    headers = {
        "Crypto-Pay-API-Token": CRYPTO_BOT_TOKEN,
        "Content-Type": "application/json"
    }
    data = {
        "asset": asset,               # например, "USDT"
        "amount": str(amount_usd),
        "description": f"Покупка звёзд на {amount_rub} руб",
        "payload": "ackerstar_payload"
    }
    try:
        response = requests.post(url, headers=headers, json=data, timeout=10)
        if response.status_code == 200:
            return response.json()
        else:
            logging.error(f"Ошибка Crypto Bot: {response.status_code} - {response.text}")
            return None
    except Exception as e:
        logging.error(f"Исключение Crypto Bot: {e}")
        return None

def check_crypto_invoice(invoice_id):
    """Проверяет статус инвойса в Crypto Bot."""
    url = f"{CRYPTO_API_URL}/getInvoices"
    headers = {
        "Crypto-Pay-API-Token": CRYPTO_BOT_TOKEN,
        "Content-Type": "application/json"
    }
    params = {"invoice_ids": invoice_id}
    try:
        response = requests.get(url, headers=headers, params=params, timeout=10)
        if response.status_code == 200:
            return response.json()
        else:
            return None
    except Exception as e:
        logging.error(f"Ошибка проверки Crypto Bot: {e}")
        return None

# ================== FSM ==================
class BuyStars(StatesGroup):
    choosing_amount = State()
    entering_custom_amount = State()
    waiting_for_screenshot = State()   # для dalink

# ================== КЛАВИАТУРЫ ==================
def main_menu_keyboard(user_id):
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        InlineKeyboardButton("📢 Канал", url=CHANNEL_LINK),
        InlineKeyboardButton("👤 Мой профиль", callback_data="my_profile")
    )
    keyboard.row(
        InlineKeyboardButton("🛒 Купить звёзды", callback_data="buy_stars"),
        InlineKeyboardButton("💬 Поддержка", url=f"https://t.me/{SUPPORT_USERNAME[1:]}")
    )
    if is_admin(user_id):
        keyboard.row(InlineKeyboardButton("⚙️ Админ панель", callback_data="admin_panel"))
    return keyboard

def back_to_main_button():
    return InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ На главную", callback_data="back_to_main"))

def amount_choice_keyboard():
    keyboard = InlineKeyboardMarkup(row_width=3)
    amounts = [50, 100, 200, 500, 1000, 2000]
    for a in amounts:
        rub = a * STAR_TO_RUB
        keyboard.insert(InlineKeyboardButton(f"{a} ⭐ ({rub:.2f} руб)", callback_data=f"amount_{a}"))
    keyboard.row(InlineKeyboardButton("🔢 Другая сумма", callback_data="amount_custom"))
    keyboard.row(InlineKeyboardButton("⬅️ На главную", callback_data="back_to_main"))
    return keyboard

def payment_method_keyboard(stars):
    # Используем stars в callback, чтобы передать сумму
    keyboard = InlineKeyboardMarkup(row_width=1)
    keyboard.add(
        InlineKeyboardButton("💎 Dalink (вручную)", callback_data=f"pay_dalink_{stars}"),
        InlineKeyboardButton("💸 Крипто USDT (авто)", callback_data=f"pay_crypto_{stars}")
    )
    keyboard.add(InlineKeyboardButton("⬅️ Назад", callback_data="buy_stars"))
    return keyboard

# ================== ОБРАБОТЧИКИ ==================
@dp.message_handler(commands=['start'])
async def start(message: types.Message):
    user_id = message.from_user.id
    if is_blocked(user_id):
        await message.reply("⛔ Вы заблокированы.")
        return

    add_user(user_id, message.from_user.username, message.from_user.first_name, message.from_user.last_name)

    first_name = message.from_user.first_name or "пользователь"
    welcome_text = f"👋 Добро пожаловать, {first_name}, в AckerStar!\n\nВыберите действие:"

    if os.path.exists(WELCOME_IMAGE):
        with open(WELCOME_IMAGE, 'rb') as photo:
            await bot.send_photo(
                message.chat.id,
                photo,
                caption=welcome_text,
                reply_markup=main_menu_keyboard(user_id)
            )
    else:
        await message.answer(welcome_text, reply_markup=main_menu_keyboard(user_id))

@dp.callback_query_handler(lambda c: c.data == 'back_to_main')
async def back_to_main(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if is_blocked(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Вы заблокированы.")
        return

    await bot.answer_callback_query(callback_query.id)
    await start(callback_query.message)

# ================== МОЙ ПРОФИЛЬ ==================
@dp.callback_query_handler(lambda c: c.data == 'my_profile')
async def my_profile(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if is_blocked(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Вы заблокированы.")
        return

    cursor.execute('SELECT id, username, first_name, last_name, registered_at FROM users WHERE id = ?', (user_id,))
    user = cursor.fetchone()
    if not user:
        await bot.answer_callback_query(callback_query.id, "❌ Профиль не найден.")
        return

    # Количество заказов
    cursor.execute('SELECT COUNT(*) FROM orders WHERE user_id = ? AND status = "paid"', (user_id,))
    paid_orders = cursor.fetchone()[0]
    cursor.execute('SELECT COUNT(*) FROM orders WHERE user_id = ? AND status = "pending"', (user_id,))
    pending_orders = cursor.fetchone()[0]

    uid, username, first_name, last_name, reg_date = user
    name = f"{first_name or ''} {last_name or ''}".strip() or "Не указано"
    username_display = f"@{username}" if username else "Не указан"

    profile_text = (
        f"👤 <b>Ваш профиль</b>\n\n"
        f"🆔 ID: <code>{uid}</code>\n"
        f"📛 Имя: {name}\n"
        f"📱 Username: {username_display}\n"
        f"📅 Регистрация: {reg_date}\n"
        f"✅ Оплаченных заказов: {paid_orders}\n"
        f"⏳ Ожидают проверки: {pending_orders}"
    )

    await bot.answer_callback_query(callback_query.id)
    await bot.send_message(user_id, profile_text, reply_markup=back_to_main_button())

# ================== ПОКУПКА ЗВЁЗД ==================
@dp.callback_query_handler(lambda c: c.data == 'buy_stars')
async def buy_stars_start(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if is_blocked(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Вы заблокированы.")
        return

    await bot.answer_callback_query(callback_query.id)
    await bot.send_message(
        user_id,
        "⭐ Выберите количество звёзд:",
        reply_markup=amount_choice_keyboard()
    )
    await BuyStars.choosing_amount.set()

@dp.callback_query_handler(lambda c: c.data.startswith('amount_'), state=BuyStars.choosing_amount)
async def process_amount_choice(callback_query: types.CallbackQuery, state: FSMContext):
    user_id = callback_query.from_user.id
    data = callback_query.data
    if data == 'amount_custom':
        await bot.answer_callback_query(callback_query.id)
        await bot.send_message(user_id, "🔢 Введите нужное количество звёзд (целое число):")
        await BuyStars.entering_custom_amount.set()
    else:
        stars = int(data.split('_')[1])
        await bot.answer_callback_query(callback_query.id)
        # Переходим к выбору способа оплаты
        await bot.send_message(
            user_id,
            f"⭐ {stars} звёзд = {stars * STAR_TO_RUB:.2f} руб\n\nВыберите способ оплаты:",
            reply_markup=payment_method_keyboard(stars)
        )
        await state.finish()  # завершаем FSM, дальше работаем без состояния

@dp.message_handler(state=BuyStars.entering_custom_amount)
async def process_custom_amount(message: types.Message, state: FSMContext):
    try:
        stars = int(message.text.strip())
        if stars <= 0:
            raise ValueError
        await message.reply(
            f"⭐ {stars} звёзд = {stars * STAR_TO_RUB:.2f} руб\n\nВыберите способ оплаты:",
            reply_markup=payment_method_keyboard(stars)
        )
        await state.finish()
    except ValueError:
        await message.reply("❌ Пожалуйста, введите положительное целое число.")

# ================== ОПЛАТА DALINK ==================
@dp.callback_query_handler(lambda c: c.data.startswith('pay_dalink_'))
async def pay_dalink(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if is_blocked(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Вы заблокированы.")
        return

    stars = int(callback_query.data.split('_')[2])
    rub = stars * STAR_TO_RUB

    await bot.answer_callback_query(callback_query.id)
    await bot.send_message(
        user_id,
        f"💎 Оплата через <b>Dalink</b>\n\n"
        f"1. Перейдите по ссылке: {DALINK_URL}\n"
        f"2. Оплатите {stars} ⭐ ({rub:.2f} руб)\n"
        f"3. После оплаты отправьте скриншот чека (как изображение) в этот чат.\n\n"
        f"⏳ Ожидайте подтверждения администратором."
    )
    # Сохраняем сумму в FSM для следующего шага
    await BuyStars.waiting_for_screenshot.set()
    await state = dp.current_state(user=user_id, chat=user_id)
    await state.update_data(stars=stars, rub=rub)

@dp.message_handler(content_types=[ContentType.PHOTO], state=BuyStars.waiting_for_screenshot)
async def handle_dalink_screenshot(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    data = await state.get_data()
    stars = data.get('stars')
    rub = data.get('rub')

    file_id = message.photo[-1].file_id

    # Сохраняем заказ
    cursor.execute('''
        INSERT INTO orders (user_id, stars_amount, rub_amount, payment_method, screenshot_file_id, status)
        VALUES (?, ?, ?, ?, ?, 'pending')
    ''', (user_id, stars, rub, 'dalink', file_id))
    conn.commit()
    order_id = cursor.lastrowid

    await state.finish()
    await message.reply("✅ Скриншот получен. Заявка отправлена администратору. Ожидайте подтверждения.")

    # Уведомляем админов
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(
                admin_id,
                f"🆕 Новая заявка (Dalink) #{order_id}\n"
                f"Пользователь: {user_id}\n"
                f"Звёзд: {stars}\n"
                f"Сумма: {rub:.2f} руб\n"
                f"Скриншот:",
                reply_markup=InlineKeyboardMarkup().add(
                    InlineKeyboardButton("✅ Подтвердить", callback_data=f"confirm_order_{order_id}"),
                    InlineKeyboardButton("❌ Отклонить", callback_data=f"reject_order_{order_id}")
                )
            )
            await bot.send_photo(admin_id, file_id)
        except:
            pass

# ================== ОПЛАТА КРИПТО ==================
@dp.callback_query_handler(lambda c: c.data.startswith('pay_crypto_'))
async def pay_crypto(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if is_blocked(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Вы заблокированы.")
        return

    stars = int(callback_query.data.split('_')[2])
    rub = stars * STAR_TO_RUB

    invoice = create_crypto_invoice('USDT', rub)
    if not invoice or 'result' not in invoice:
        await bot.answer_callback_query(callback_query.id, "❌ Ошибка создания счёта. Попробуйте позже.")
        return

    invoice_id = invoice['result']['invoice_id']
    pay_url = invoice['result']['pay_url']

    # Сохраняем заказ со статусом pending
    cursor.execute('''
        INSERT INTO orders (user_id, stars_amount, rub_amount, payment_method, invoice_id, status)
        VALUES (?, ?, ?, ?, ?, 'pending')
    ''', (user_id, stars, rub, 'crypto', invoice_id))
    conn.commit()
    order_id = cursor.lastrowid

    await bot.answer_callback_query(callback_query.id)
    await bot.send_message(
        user_id,
        f"💸 Оплата криптовалютой USDT\n\n"
        f"Сумма к оплате: {rub/USD_TO_RUB:.2f} USDT\n"
        f"Ссылка для оплаты: {pay_url}\n\n"
        f"После оплаты звёзды будут зачислены автоматически."
    )

    # Запускаем проверку оплаты
    asyncio.create_task(check_crypto_payment_loop(user_id, order_id, invoice_id, stars))

async def check_crypto_payment_loop(user_id, order_id, invoice_id, stars):
    while True:
        await asyncio.sleep(5)
        invoice_data = check_crypto_invoice(invoice_id)
        if invoice_data and 'result' in invoice_data:
            items = invoice_data['result'].get('items', [])
            if items and items[0]['status'] == 'paid':
                # Обновляем статус заказа
                cursor.execute('''
                    UPDATE orders SET status = 'paid', confirmed_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                ''', (order_id,))
                conn.commit()

                # Отправляем уведомление пользователю
                await bot.send_message(
                    user_id,
                    f"✅ Заявка подтверждена! Скоро вам отправят {stars} звёзд."
                )
                # Уведомление админу
                for admin_id in ADMIN_IDS:
                    await bot.send_message(admin_id, f"💰 Заказ #{order_id} оплачен криптовалютой автоматически.")
                break

# ================== АДМИН ПАНЕЛЬ ==================
@dp.callback_query_handler(lambda c: c.data == 'admin_panel')
async def admin_panel(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    await bot.answer_callback_query(callback_query.id)
    keyboard = InlineKeyboardMarkup(row_width=2)
    keyboard.add(
        InlineKeyboardButton("👥 Пользователи", callback_data="admin_users_page_1"),
        InlineKeyboardButton("🛒 Заказы", callback_data="admin_orders_page_1"),
        InlineKeyboardButton("⬅️ На главную", callback_data="back_to_main")
    )
    await bot.send_message(user_id, "⚙️ Админ панель:", reply_markup=keyboard)

# ================== УПРАВЛЕНИЕ ПОЛЬЗОВАТЕЛЯМИ ==================
@dp.callback_query_handler(lambda c: c.data.startswith('admin_users_page_'))
async def admin_users_list(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    page = int(callback_query.data.split('_')[-1])
    cursor.execute('SELECT id, username, first_name, last_name, is_blocked FROM users ORDER BY id')
    users = cursor.fetchall()

    per_page = 5
    total_pages = (len(users) + per_page - 1) // per_page
    start = (page - 1) * per_page
    end = start + per_page
    page_users = users[start:end]

    text = f"👥 Список пользователей (страница {page}/{total_pages}):\n\n"
    keyboard = InlineKeyboardMarkup(row_width=1)
    for uid, uname, fname, lname, blocked in page_users:
        status = "🔴 Заблокирован" if blocked else "🟢 Активен"
        name = fname or "нет имени"
        if uname:
            name += f" (@{uname})"
        text += f"ID: {uid} - {name} - {status}\n"
        keyboard.add(InlineKeyboardButton(
            f"{'🔓 Разблокировать' if blocked else '🔒 Заблокировать'} {uid}",
            callback_data=f"admin_toggle_block_{uid}_{page}"
        ))

    nav_buttons = []
    if page > 1:
        nav_buttons.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"admin_users_page_{page-1}"))
    if page < total_pages:
        nav_buttons.append(InlineKeyboardButton("Вперёд ➡️", callback_data=f"admin_users_page_{page+1}"))
    if nav_buttons:
        keyboard.row(*nav_buttons)
    keyboard.row(InlineKeyboardButton("⬅️ Назад в админку", callback_data="admin_panel"))

    # Функция безопасного редактирования
    if callback_query.message.text:
        await bot.edit_message_text(
            chat_id=callback_query.message.chat.id,
            message_id=callback_query.message.message_id,
            text=text,
            reply_markup=keyboard
        )
    else:
        await bot.send_message(user_id, text, reply_markup=keyboard)
    await bot.answer_callback_query(callback_query.id)

@dp.callback_query_handler(lambda c: c.data.startswith('admin_toggle_block_'))
async def toggle_block_user(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    _, _, _, uid, page = callback_query.data.split('_')
    uid = int(uid)
    cursor.execute('SELECT is_blocked FROM users WHERE id = ?', (uid,))
    res = cursor.fetchone()
    if res:
        new_status = 0 if res[0] == 1 else 1
        cursor.execute('UPDATE users SET is_blocked = ? WHERE id = ?', (new_status, uid))
        conn.commit()
        await bot.answer_callback_query(callback_query.id, "✅ Статус обновлён.")
    else:
        await bot.answer_callback_query(callback_query.id, "❌ Пользователь не найден.")

    # Возвращаемся к списку пользователей
    callback_query.data = f"admin_users_page_{page}"
    await admin_users_list(callback_query)

# ================== УПРАВЛЕНИЕ ЗАКАЗАМИ ==================
@dp.callback_query_handler(lambda c: c.data.startswith('admin_orders_page_'))
async def admin_orders_list(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    page = int(callback_query.data.split('_')[-1])
    cursor.execute('''
        SELECT id, user_id, stars_amount, rub_amount, payment_method, status, created_at
        FROM orders ORDER BY created_at DESC
    ''')
    orders = cursor.fetchall()

    if not orders:
        text = "📭 Заказов пока нет."
        keyboard = InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Назад", callback_data="admin_panel"))
        if callback_query.message.text:
            await bot.edit_message_text(text, callback_query.message.chat.id, callback_query.message.message_id, reply_markup=keyboard)
        else:
            await bot.send_message(user_id, text, reply_markup=keyboard)
        await bot.answer_callback_query(callback_query.id)
        return

    per_page = 5
    total_pages = (len(orders) + per_page - 1) // per_page
    start = (page - 1) * per_page
    end = start + per_page
    page_orders = orders[start:end]

    text = f"📋 Список заказов (страница {page}/{total_pages}):\n\n"
    keyboard = InlineKeyboardMarkup(row_width=1)
    for oid, uid, stars, rub, method, status, created in page_orders:
        status_emoji = "🟢" if status == 'paid' else "🟡" if status == 'pending' else "🔴"
        method_name = "Dalink" if method == 'dalink' else "Крипто"
        text += f"#{oid} | {status_emoji} {status}\n👤 {uid} | {stars} ⭐ | {rub:.2f} руб\n📅 {created[:16]}\n💳 {method_name}\n\n"
        if status == 'pending' and method == 'dalink':
            keyboard.add(InlineKeyboardButton(f"✅ Подтвердить #{oid}", callback_data=f"admin_confirm_order_{oid}"))
            keyboard.add(InlineKeyboardButton(f"❌ Отклонить #{oid}", callback_data=f"admin_reject_order_{oid}"))

    nav_buttons = []
    if page > 1:
        nav_buttons.append(InlineKeyboardButton("⬅️ Назад", callback_data=f"admin_orders_page_{page-1}"))
    if page < total_pages:
        nav_buttons.append(InlineKeyboardButton("Вперёд ➡️", callback_data=f"admin_orders_page_{page+1}"))
    if nav_buttons:
        keyboard.row(*nav_buttons)
    keyboard.row(InlineKeyboardButton("⬅️ Назад в админку", callback_data="admin_panel"))

    if callback_query.message.text:
        await bot.edit_message_text(text, callback_query.message.chat.id, callback_query.message.message_id, reply_markup=keyboard)
    else:
        await bot.send_message(user_id, text, reply_markup=keyboard)
    await bot.answer_callback_query(callback_query.id)

@dp.callback_query_handler(lambda c: c.data.startswith('admin_confirm_order_'))
async def admin_confirm_order(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    order_id = int(callback_query.data.split('_')[-1])
    cursor.execute('SELECT user_id, stars_amount FROM orders WHERE id = ?', (order_id,))
    row = cursor.fetchone()
    if not row:
        await bot.answer_callback_query(callback_query.id, "❌ Заказ не найден.")
        return
    buyer_id, stars = row

    cursor.execute('UPDATE orders SET status = "paid", confirmed_at = CURRENT_TIMESTAMP WHERE id = ?', (order_id,))
    conn.commit()

    await bot.answer_callback_query(callback_query.id, "✅ Заказ подтверждён!")

    # Уведомление пользователю
    try:
        await bot.send_message(
            buyer_id,
            f"✅ Заявка подтверждена! Скоро вам отправят {stars} звёзд."
        )
    except:
        pass

    # Обновляем список заказов
    callback_query.data = "admin_orders_page_1"
    await admin_orders_list(callback_query)

@dp.callback_query_handler(lambda c: c.data.startswith('admin_reject_order_'))
async def admin_reject_order(callback_query: types.CallbackQuery):
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        await bot.answer_callback_query(callback_query.id, "⛔ Нет прав.")
        return

    order_id = int(callback_query.data.split('_')[-1])
    cursor.execute('SELECT user_id, stars_amount FROM orders WHERE id = ?', (order_id,))
    row = cursor.fetchone()
    if not row:
        await bot.answer_callback_query(callback_query.id, "❌ Заказ не найден.")
        return
    buyer_id, stars = row

    cursor.execute('UPDATE orders SET status = "rejected" WHERE id = ?', (order_id,))
    conn.commit()

    await bot.answer_callback_query(callback_query.id, "❌ Заказ отклонён.")

    # Уведомление пользователю
    try:
        await bot.send_message(
            buyer_id,
            f"❌ Ваша заявка на {stars} звёзд отклонена. Обратитесь в поддержку."
        )
    except:
        pass

    callback_query.data = "admin_orders_page_1"
    await admin_orders_list(callback_query)

# ================== ЗАПУСК ==================
if __name__ == '__main__':
    executor.start_polling(dp, skip_updates=True)