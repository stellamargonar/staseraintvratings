from traceback import print_exc

import telegram
from flask import Flask, request

import settings

from telebot.db import DBHelper
from telebot.show import GuideUnavailableError, get_today_shows, init_db_command, refresh_today_shows


def init_app(app):
    app.teardown_appcontext(DBHelper.close_db)
    app.cli.add_command(init_db_command)


async def do_welcome(bot, chat_id, msg_id):
    bot_welcome = """
Ciao! 😎 Questo bot ti permette di scegliere velocemente il miglior film/programma che c'è stasera in tv, basandosi sui giudizi di Imdb.
Sei pronto? 🎬 si comincia!

Usa /top per vedere quali film/programmi sono in programmazione stasera, ordinati per rating imdb.
Oppure /programmazione per avere una lista dei programmi, ordinata per canale. 

📁 Questo bot mostra i dati di https://www.staseraintv.com combinati con le API di www.omdbapi.com.
👩‍💻 Se vuoi contribuire, il codice sorgente di questo bot lo trovi qui https://github.com/stellamargonar/staseraintvratings
        """
    await bot.send_message(chat_id=chat_id, text=bot_welcome,
                           reply_parameters=telegram.ReplyParameters(message_id=msg_id))


async def send_show_list(bot, chat_id, shows):
    text = "\n".join(show.to_message() for show in shows).strip()
    if not text:
        await bot.send_message(chat_id=chat_id, text="Non ho trovato programmi per stasera.")
        return
    await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")


async def do_best_shows(bot, chat_id):
    shows = sorted(get_today_shows(), key=lambda show: show.float_rating, reverse=True)
    await send_show_list(bot, chat_id, shows)


async def do_shows(bot, chat_id):
    await send_show_list(bot, chat_id, get_today_shows())


async def do_top_n(bot, chat_id, n):
    movies = sorted((show for show in get_today_shows() if show.is_movie()),
                    key=lambda show: show.float_rating, reverse=True)
    if not movies:
        await bot.send_message(chat_id=chat_id, text="Non ho trovato film per stasera.")
        return
    for movie in movies[:n]:
        await bot.send_message(chat_id=chat_id, text=movie.to_message(), parse_mode="HTML")


async def do_report_monitoring(bot, chat_id):
    await bot.send_message(chat_id=chat_id, text=DBHelper.get_monitoring_report(), parse_mode="HTML")


async def handle_message(bot, message):
    chat_id = message.chat.id
    text = message.text
    do_monitoring = True
    try:
        if text == "/start":
            await do_welcome(bot, chat_id, message.message_id)

        elif text in {"/programmazione", "/list"}:
            await do_shows(bot, chat_id)

        elif text == "/top":
            await do_best_shows(bot, chat_id)

        elif text == "/top5":
            await do_top_n(bot, chat_id, 5)

        elif text == "/top3":
            await do_top_n(bot, chat_id, 3)

        elif text == f"/refresh {settings.ADMIN_SECRET}":
            do_monitoring = False
            refresh_today_shows()

        elif text == f"/report {settings.ADMIN_SECRET}":
            await do_report_monitoring(bot, chat_id)
            do_monitoring = False

    except GuideUnavailableError:
        await bot.send_message(chat_id=chat_id,
                               text="La guida TV al momento non è disponibile. Riprova più tardi.")
    except Exception:
        await bot.send_message(chat_id=chat_id, text="😔 Mi dispiace, si è verificato un errore. Riprova più tardi.")
        print_exc()

    if do_monitoring:
        try:
            DBHelper.monitor_request()
        except Exception:
            print_exc()


def create_app(*args, **kwargs):
    app = Flask(__name__, instance_relative_config=True)
    init_app(app)

    @app.route(f"/{settings.TOKEN}", methods=["POST"])
    async def respond():
        data = request.get_json(force=True)
        # Each Flask async view owns its event loop and Telegram HTTP client.
        async with telegram.Bot(token=settings.TOKEN) as bot:
            message = telegram.Update.de_json(data, bot).effective_message
            if message is not None and message.text:
                await handle_message(bot, message)
        return "ok"

    @app.route("/set_webhook", methods=["GET", "POST"])
    async def set_webhook():
        async with telegram.Bot(token=settings.TOKEN) as bot:
            success = await bot.set_webhook(f"{settings.APP_BASE_URL}{settings.TOKEN}")
        return "webhook setup ok" if success else "webhook setup failed"

    @app.route("/")
    def index():
        return "."

    return app


app = create_app()
