import logging
import re
from html import escape
from json import JSONDecoder, JSONEncoder
from typing import Optional
from urllib import parse

import click
import requests
from bs4 import BeautifulSoup
from flask.cli import with_appcontext

import settings
from telebot.db import DBHelper

BASE_URL = "https://www.staseraintv.com/"
READ_URLS = [BASE_URL, BASE_URL + "index2.html", BASE_URL + "index3.html"]

IMDB_SUGGESTION_URL = "https://v3.sg.media-imdb.com/suggestion/x/"
REQUEST_TIMEOUT = 8
logger = logging.getLogger(__name__)


class GuideUnavailableError(RuntimeError):
    """The TV guide could not provide any programmes."""


class Show:
    def __init__(self, title: str, genre: str,
                 channel: str,
                 time: str,
                 imdb_id: Optional[str] = None,
                 rating: Optional[str] = None, ):
        self.title = title
        self.channel = channel
        self.time = time
        self.genre = genre
        self.imdb_id = imdb_id
        self.rating = rating

    def is_movie(self):
        return self.genre == "Film"

    @property
    def float_rating(self):
        try:
            return float(self.rating)
        except Exception:
            return 0

    @property
    def icon(self):
        if self.genre == "Film":
            return "🎬"
        if self.genre == "Documentario":
            return "💡"
        if self.genre in {"Telefilm", "SerieTV", "Fiction", "Miniserie"}:
            return "🎥"
        if self.genre == "Reality":
            return "👤"
        if self.genre in {"Culinaria", "Cucina"}:
            return "👩‍🍳"
        if self.genre == "Sport":
            return "🥇"
        if self.genre == "Cartoni":
            return "👶"
        if self.genre in {"TalkShow", "Rubrica", "Attualita'"}:
            return "🎙"
        if self.genre == "Gioco":
            return "🎲"
        return "📺"

    def to_message(self):
        rating_str = ""
        if self.rating:
            rating_str = self.rating
            try:
                rating_str = "⭐️" * int(self.float_rating) + rating_str
            except ValueError:
                pass

        title_str = escape(self.title)
        if self.imdb_id:
            title_str = f'<a href="https://www.imdb.com/title/{escape(self.imdb_id)}">{title_str}</a>'
        return f"{escape(self.channel)} {escape(self.time)}\n" \
               + f"{self.icon} <b>{title_str}</b>" \
               + (f"\n{rating_str}\n" if rating_str else "\n")


class ShowEncoder(JSONEncoder):
    def default(self, o):
        if isinstance(o, Show):
            return {
                "title": o.title,
                "time": o.time,
                "genre": o.genre,
                "channel": o.channel,
                "imdb_id": o.imdb_id,
                "rating": o.rating,
            }
        return super().default(o)


class ShowDecoder(JSONDecoder):
    def decode(self, o, *args, **kwargs):
        if isinstance(o, str):
            o = super().decode(o, *args, **kwargs)
        if isinstance(o, list):
            return [self.decode(el) for el in o]
        if "title" not in o:
            return o
        return Show(**o)


class ShowHelper:
    @classmethod
    def get_shows_from_web(cls):
        shows = []
        for url in READ_URLS:
            response = cls._fetch(url)
            if response is None:
                continue
            page_shows = list(cls._parse_listings(response.content, url))
            if not page_shows:
                logger.warning("Nessun programma trovato su %s", url)
            for show, details_url in page_shows:
                if show.is_movie():
                    original_title, year = cls._get_movie_metadata(details_url)
                    titles = [original_title] if original_title else []
                    if not original_title or original_title.casefold() != show.title.casefold():
                        titles.append(show.title)
                    show.imdb_id = cls._get_imdb_id(titles, year)
                    show.rating = cls._get_rating(show)
                shows.append(show)

        if not shows:
            raise GuideUnavailableError("Nessun programma trovato nella guida Stasera in TV")
        return shows

    @staticmethod
    def _parse_listings(html, page_url):
        soup = BeautifulSoup(html, "html.parser")
        for card in soup.select("article.sitv-card"):
            heading = card.select_one(".sitv-feature h3")
            channel = card.select_one(".sitv-card-top a.stb1")
            start = card.select_one(".sitv-start")
            if not all((heading, channel, start)):
                continue

            raw_title = heading.get_text(" ", strip=True)
            name = channel.get_text(" ", strip=True)
            time = start.get_text(" ", strip=True)
            if not all((raw_title, name, time)):
                continue
            # Only the final parenthesis is the genre; earlier ones are part of the title.
            match = re.fullmatch(r"(.+?)\s*\(([^()]*)\)", raw_title)
            title, genre = (value.strip() for value in match.groups()) if match else (raw_title, "")
            link = card.select_one(".sitv-description a[href]") or card.select_one(".sitv-thumb a[href]")
            details_url = parse.urljoin(page_url, link["href"]) if link else None
            yield Show(title=title, genre=genre, channel=name, time=time), details_url

    @staticmethod
    def _fetch(url, **kwargs):
        try:
            response = requests.get(url, timeout=REQUEST_TIMEOUT, **kwargs)
        except requests.RequestException:
            logger.warning("Richiesta non riuscita: %s", url)
            return None
        if response.status_code != 200:
            logger.warning("HTTP %s: %s", response.status_code, url)
            return None
        return response

    @classmethod
    def _fetch_json(cls, url, **kwargs):
        response = cls._fetch(url, **kwargs)
        if response is not None:
            try:
                data = response.json()
                if isinstance(data, dict):
                    return data
            except ValueError:
                pass
        return {}

    @classmethod
    def _get_movie_metadata(cls, details_url):
        response = cls._fetch(details_url) if details_url else None
        if response is None:
            return None, None

        soup = BeautifulSoup(response.content, "html.parser")
        fields = {}
        for item in soup.select(".schedatavbox li"):
            label, _, value = item.get_text(" ", strip=True).partition(":")
            fields[label.strip().casefold()] = value.strip()
        year = re.match(r"\d{4}\b", fields.get("anno", ""))
        return fields.get("titolo originale") or None, int(year.group()) if year else None

    @classmethod
    def _get_imdb_id(cls, titles, year) -> Optional[str]:
        nearby_match = None
        for title in titles:
            query = f"{title} {year}" if year else title
            url = IMDB_SUGGESTION_URL + parse.quote(query, safe="") + ".json"
            for candidate in cls._fetch_json(url).get("d") or []:
                imdb_id = candidate.get("id", "")
                if candidate.get("qid") not in {"movie", "tvMovie"} or not re.fullmatch(r"tt\d+", imdb_id):
                    continue
                candidate_year = candidate.get("y")
                if year is None or candidate_year == year:
                    return imdb_id
                if nearby_match is None and candidate_year in (year - 1, year + 1):
                    nearby_match = imdb_id
        return nearby_match

    @classmethod
    def _get_rating(cls, show: Show):
        if not show.imdb_id or not settings.OMDB_API_KEY:
            return None
        data = cls._fetch_json("https://www.omdbapi.com/", params={
            "apikey": settings.OMDB_API_KEY,
            "i": show.imdb_id,
        })
        rating = data.get("imdbRating", "")
        if isinstance(rating, str) and re.fullmatch(r"\d+(?:\.\d+)?", rating):
            return rating


def get_today_shows():
    db_data = DBHelper.get_data_from_db()
    if db_data:
        return db_data
    data = ShowHelper.get_shows_from_web()
    DBHelper.set_data_to_db(data)
    return data


def refresh_today_shows():
    data = ShowHelper.get_shows_from_web()
    DBHelper.set_data_to_db(data)


@click.command('init-db')
@with_appcontext
def init_db_command():
    """Clear the existing data and create new tables."""
    DBHelper.init_db()
    click.echo("Initialized the database.")
