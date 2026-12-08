
import os
import logging
import time
import sqlite3
import asyncio
from pathlib import Path
from threading import Thread

from flask import Flask
from groq import Groq
from telegram import Update, constants
from telegram.ext import (
    ApplicationBuilder,
    ContextTypes,
    MessageHandler,
    filters,
    CommandHandler,
)
from telegram.error import RetryAfter, TelegramError

# ---------------- CONFIGURATION ----------------

BASE_DIR = Path(__file__).resolve().parent

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

MODEL_NAME = os.getenv(
    "GROQ_MODEL",
    "openai/gpt-oss-120b"
)

DATABASE_PATH = os.getenv(
    "DATABASE_PATH",
    str(BASE_DIR / "popo_memory.sqlite3")
)

MAX_HISTORY = 20

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s"
)

logger = logging.getLogger("POPO")

client = (
    Groq(api_key=GROQ_API_KEY, timeout=60.0, max_retries=2)
    if GROQ_API_KEY else None
)


# ---------------- SYSTEM PROMPT ----------------

def load_system_prompt():
    prompt_file = BASE_DIR / "system_prompt.txt"

    try:
        return prompt_file.read_text(
            encoding="utf-8"
        ).strip()

    except FileNotFoundError:
        logger.error("system_prompt.txt is missing!")

        return (
            "You are Popo, an affectionate, playful "
            "digital kitten companion."
        )


SYSTEM_PROMPT = load_system_prompt()


# ---------------- DATABASE MEMORY ----------------

def get_db():
    Path(DATABASE_PATH).parent.mkdir(
        parents=True,
        exist_ok=True
    )

    conn = sqlite3.connect(
        DATABASE_PATH,
        timeout=30
    )

    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_user_messages
        ON messages(user_id, id)
    """)

    return conn


def load_history(user_id):

    with get_db() as conn:

        rows = conn.execute(
            """
            SELECT role, content
            FROM messages
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (user_id, MAX_HISTORY)
        ).fetchall()

    rows.reverse()

    history = [
        {
            "role": "system",
            "content": SYSTEM_PROMPT
        }
    ]

    for role, content in rows:

        history.append({
            "role": role,
            "content": content
        })

    return history


def save_message(user_id, role, content):

    with get_db() as conn:

        conn.execute(
            """
            INSERT INTO messages
            (user_id, role, content)
            VALUES (?, ?, ?)
            """,
            (user_id, role, content)
        )

        conn.execute(
            """
            DELETE FROM messages
            WHERE user_id = ?
            AND id NOT IN (
                SELECT id FROM messages
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
            )
            """,
            (user_id, user_id, MAX_HISTORY)
        )


def clear_history(user_id):

    with get_db() as conn:

        conn.execute(
            "DELETE FROM messages WHERE user_id = ?",
            (user_id,)
        )


# ---------------- FLASK WEB SERVER ----------------

app = Flask(__name__)


@app.route("/")
def home():

    return "Popo is awake. 🐾", 200


@app.route("/health")
def health():

    return {
        "status": "online",
        "bot": "POPO",
        "model": MODEL_NAME
    }, 200


def run_http():

    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 8000)),
        use_reloader=False
    )


# ---------------- AI RESPONSE ENGINE ----------------

def get_popo_response(user_id, user_text):

    if not client:

        logger.error("GROQ_API_KEY is missing.")

        return "hmm... my connection isn't working right now."


    history = load_history(user_id)

    history.append({
        "role": "user",
        "content": user_text
    })


    try:

        completion = client.chat.completions.create(

            model=MODEL_NAME,

            messages=history,

            temperature=0.8,

            max_completion_tokens=500

        )

        ai_reply = completion.choices[0].message.content

        if not ai_reply or not ai_reply.strip():

            logger.warning("Empty response received from model.")

            return "hmm... my thoughts got tangled. try again?"


        ai_reply = ai_reply.strip()

        save_message(
            user_id,
            "user",
            user_text
        )

        save_message(
            user_id,
            "assistant",
            ai_reply
        )

        logger.info("POPO successfully replied to user %s", user_id)

        return ai_reply


    except Exception:

        logger.exception(
            "AI request failed for user %s using %s",
            user_id,
            MODEL_NAME
        )

        return (
            "i'm still here... just having a little "
            "trouble thinking right now."
        )


# ---------------- TELEGRAM COMMANDS ----------------

async def start_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    user_id = update.effective_user.id

    await asyncio.to_thread(
        clear_history,
        user_id
    )

    logger.info(
        "Fresh session started for user %s",
        user_id
    )

    # Silent start: no Telegram reply.


async def clear_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    user_id = update.effective_user.id

    await asyncio.to_thread(
        clear_history,
        user_id
    )

    logger.info(
        "Memory cleared for user %s",
        user_id
    )

    # Silent clear: no Telegram reply.


# ---------------- MESSAGE HANDLER ----------------

async def handle_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    if not update.message or not update.message.text:
        return

    user_id = update.effective_user.id

    chat_id = update.effective_chat.id

    try:

        await context.bot.send_chat_action(
            chat_id=chat_id,
            action=constants.ChatAction.TYPING
        )

        response = await asyncio.to_thread(
            get_popo_response,
            user_id,
            update.message.text
        )

        await update.message.reply_text(response)

    except TelegramError:

        logger.exception(
            "Telegram reply failed for user %s",
            user_id
        )


# ---------------- MAIN APPLICATION ----------------

def main():

    Thread(
        target=run_http,
        daemon=True
    ).start()


    if not TELEGRAM_TOKEN or not GROQ_API_KEY:

        logger.error(
            "Missing TELEGRAM_TOKEN or GROQ_API_KEY!"
        )

        return


    get_db().close()


    while True:

        try:

            application = (
                ApplicationBuilder()
                .token(TELEGRAM_TOKEN)
                .build()
            )


            application.add_handler(
                CommandHandler(
                    "start",
                    start_command
                )
            )

            application.add_handler(
                CommandHandler(
                    "clear",
                    clear_command
                )
            )

            application.add_handler(
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    handle_message
                )
            )


            logger.info(
                "POPO is online! Model: %s",
                MODEL_NAME
            )

            application.run_polling(
                drop_pending_updates=True
            )

            break


        except RetryAfter as error:

            wait_time = int(error.retry_after) + 5

            logger.warning(
                "Telegram rate limit. Waiting %s seconds.",
                wait_time
            )

            time.sleep(wait_time)


        except TelegramError:

            logger.exception(
                "Telegram connection error. Restarting..."
            )

            time.sleep(15)


        except Exception:

            logger.exception(
                "Unexpected application error. Restarting..."
            )

            time.sleep(20)


if __name__ == "__main__":

    main()
    
