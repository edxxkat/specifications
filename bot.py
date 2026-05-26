import os
import json
import base64
import logging
import httpx
from io import BytesIO

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    ContextTypes, filters
)
import gspread
from google.oauth2.service_account import Credentials

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
SPREADSHEET_ID = os.environ.get("SPREADSHEET_ID", "")
GOOGLE_CREDENTIALS_JSON = os.environ.get("GOOGLE_CREDENTIALS", "{}")

SHEETS = {
    "Отделка": "Отделка",
    "Мебель": "Мебель",
    "Свет": "Свет",
    "Сантехника": "Сантехника",
    "Двери": "Двери",
    "Электрика": "Электрика",
}

COLUMNS = ["Маркировка", "Поставщик", "Наименование", "Кол-во", "Доп.инфо"]

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def get_gspread_client():
    try:
        creds_dict = json.loads(GOOGLE_CREDENTIALS_JSON)
        creds = Credentials.from_service_account_info(
            creds_dict,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        return gspread.authorize(creds)
    except Exception as e:
        logger.error(f"Google auth error: {e}")
        return None

def append_row_to_sheet(sheet_name: str, row: dict) -> bool:
    try:
        gc = get_gspread_client()
        if not gc:
            return False
        spreadsheet = gc.open_by_key(SPREADSHEET_ID)
        worksheet = spreadsheet.worksheet(sheet_name)
        values = [row.get(col, "") for col in COLUMNS]
        worksheet.append_row(values, value_input_option="USER_ENTERED")
        logger.info(f"Row added to {sheet_name}")
        return True
    except Exception as e:
        logger.error(f"Error writing to sheet: {e}")
        return False

SYSTEM_PROMPT = """Ты помощник для архитектурного бюро. Извлеки данные о позиции спецификации.
Верни ТОЛЬКО JSON (без markdown):
{"Маркировка": "...", "Поставщик": "...", "Наименование": "...", "Кол-во": "...", "Доп.инфо": "..."}
Если поле не найдено, оставь пустую строку."""

async def parse_with_claude(content_blocks: list) -> dict:
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": ANTHROPIC_API_KEY,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": "claude-sonnet-4-20250514",
                    "max_tokens": 1000,
                    "system": SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": content_blocks}],
                },
            )
            data = response.json()
            text = data["content"][0]["text"].strip()
            text = text.replace("```json", "").replace("```", "").strip()
            return json.loads(text)
    except Exception as e:
        logger.error(f"Claude error: {e}")
        return None

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Привет! Я помогу заполнить спецификацию.\n\n"
        "Отправь мне:\n"
        "• 🔗 Ссылку на страницу\n"
        "• 📄 PDF-документ\n"
        "• 📷 Фото этикетки\n\n"
        "Я распознаю данные и добавлю в таблицу."
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    await update.message.reply_text("🔍 Анализирую...")
    content_blocks = [{"type": "text", "text": f"Проанализируй и извлеки данные спецификации:\n\n{text}"}]
    parsed = await parse_with_claude(content_blocks)
    await show_parsed_result(update, context, parsed)

async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("📷 Анализирую фото...")
    photo = update.message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    buf = BytesIO()
    await file.download_to_memory(buf)
    image_b64 = base64.b64encode(buf.getvalue()).decode()
    content_blocks = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_b64}},
        {"type": "text", "text": "Извлеки данные спецификации."}
    ]
    parsed = await parse_with_claude(content_blocks)
    await show_parsed_result(update, context, parsed)

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if doc.mime_type != "application/pdf":
        await update.message.reply_text("⚠️ Поддерживаются только PDF.")
        return
    await update.message.reply_text("📄 Читаю PDF...")
    file = await context.bot.get_file(doc.file_id)
    buf = BytesIO()
    await file.download_to_memory(buf)
    pdf_b64 = base64.b64encode(buf.getvalue()).decode()
    content_blocks = [
        {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64}},
        {"type": "text", "text": "Извлеки данные спецификации."}
    ]
    parsed = await parse_with_claude(content_blocks)
    await show_parsed_result(update, context, parsed)

async def show_parsed_result(update: Update, context: ContextTypes.DEFAULT_TYPE, parsed: dict):
    if not parsed:
        await update.message.reply_text("❌ Не удалось распознать данные.")
        return
    
    context.user_data["parsed"] = parsed
    lines = ["✅ *Распознано:*\n"]
    for col in COLUMNS:
        val = parsed.get(col, "")
        if val:
            lines.append(f"*{col}:* {val}")
    
    lines.append("\n📋 В какой лист добавить?")
    
    buttons = []
    row = []
    for key in SHEETS:
        row.append(InlineKeyboardButton(key, callback_data=f"sheet:{key}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("❌ Отмена", callback_data="cancel")])
    
    keyboard = InlineKeyboardMarkup(buttons)
    await update.message.reply_text("\n".join(lines), parse_mode="Markdown", reply_markup=keyboard)

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    
    if data.startswith("sheet:"):
        sheet_name = data.split(":", 1)[1]
        parsed = context.user_data.get("parsed", {})
        await query.edit_message_text(f"⏳ Добавляю в лист «{sheet_name}»...")
        success = append_row_to_sheet(SHEETS[sheet_name], parsed)
        if success:
            await query.edit_message_text(f"✅ Добавлено в лист *{sheet_name}*!", parse_mode="Markdown")
        else:
            await query.edit_message_text("❌ Ошибка записи в таблицу.")
    elif data == "cancel":
        await query.edit_message_text("Отменено.")

def main():
    app = Application.builder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(CallbackQueryHandler(handle_callback))
    logger.info("Bot started!")
    app.run_polling()

if __name__ == "__main__":
    main()
