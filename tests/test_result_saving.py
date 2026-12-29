"""
Tests that a finished game is saved exactly once.

The database service runs its real statements, but on an in-memory SQLite database that
stands in for PostgreSQL. FakeConnection translates the small differences. No server is needed.
"""

import asyncio
import itertools
import os
import re
import sqlite3
import sys
from contextlib import asynccontextmanager
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs.group_quiz import GroupQuizCog
from cogs.models.quiz_models import ActiveQuiz
from cogs.quiz import QuizCog
from config import load_config
from services.database import DatabaseService
from services.group_quiz import GroupQuizManager
from services.llm_service import Question

GUILD, CHANNEL = 1100000000000000001, 1100000000000000002  # As long as real Discord IDs
SCHEMA = os.path.join(os.path.dirname(__file__), "..", "db", "schema.sql")

# PostgreSQL returns timestamps as datetime objects
sqlite3.register_converter("TIMESTAMP", lambda value: datetime.fromisoformat(value.decode()))

TO_SQLITE = [
    (r"SERIAL PRIMARY KEY", "INTEGER PRIMARY KEY"),
    (r"(\w+) VARCHAR\((\d+)\)", r"\1 TEXT CHECK (length(\1) <= \2)"),  # SQLite ignores the length
    (r"NOW\(\)", "CURRENT_TIMESTAMP"),
    (r"::jsonb", ""),
    (r"NULLS LAST", ""),
    (r"ON COMMIT DROP", ""),
    (r"(FROM temp_\w+)(\s+ON CONFLICT)", r"\1 WHERE true\2"),
    (r"\$(\d+)", r":p\1"),
]


class FakeConnection:
    def __init__(self, database):
        self.database = database

    async def _run(self, query, *params):
        await asyncio.sleep(0)  # Let other tasks run, as a real request would
        if "information_schema.columns" in query:
            columns = self.database.execute("PRAGMA table_info(users)").fetchall()
            return [{"column_name": column["name"]} for column in columns]
        if "information_schema.tables" in query:
            table = re.search(r"table_name = '(\w+)'", query)[1]
            found = self.database.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,))
            return [{"exists": found.fetchone() is not None}]
        for pattern, replacement in TO_SQLITE:
            query = re.sub(pattern, replacement, query)
        if not params:
            return self.database.executescript(query).fetchall() if ";" in query else (
                self.database.execute(query).fetchall()
            )
        values = {f"p{number}": value for number, value in enumerate(params, 1)}
        return self.database.execute(query, values).fetchall()

    async def execute(self, query, *params):
        if not query.startswith("SET "):
            await self._run(query, *params)

    async def prepare(self, query):
        await self._run("EXPLAIN " + re.sub(r"\$\d+", "NULL", query))

    async def fetch(self, query, *params):
        return await self._run(query, *params)

    async def fetchrow(self, query, *params):
        return next(iter(await self._run(query, *params)), None)

    async def fetchval(self, query, *params):
        row = await self.fetchrow(query, *params)
        return next(iter(dict(row).values()))

    async def copy_records_to_table(self, table, records):
        for record in records:
            marks = ", ".join("?" * len(record))
            self.database.execute(f"INSERT INTO {table} VALUES ({marks})", record)

    @asynccontextmanager
    async def transaction(self):
        yield


class FakePool:
    def __init__(self, database):
        self.database = database

    def acquire(self):
        connection = FakeConnection(self.database)

        class Acquired:
            def __await__(self):
                yield from asyncio.sleep(0).__await__()
                return connection

            async def __aenter__(self):
                return connection

            async def __aexit__(self, *error):
                pass

        return Acquired()

    async def release(self, connection):
        pass


def schema_tables():
    with open(SCHEMA, encoding="utf-8") as file:
        return "\n".join(re.findall(r"^CREATE TABLE .*?^\);", file.read(), re.DOTALL | re.MULTILINE))


def users_with(*time_columns):
    columns = ", ".join(f"{column} TIMESTAMP" for column in time_columns)
    return f"""CREATE TABLE users (user_id BIGINT PRIMARY KEY, username TEXT NOT NULL,
        quizzes_taken INTEGER DEFAULT 0, correct_answers INTEGER DEFAULT 0, wrong_answers INTEGER DEFAULT 0,
        points INTEGER DEFAULT 0, level INTEGER DEFAULT 1, {columns});"""


LAYOUTS = {
    "made_by_the_bot": lambda: "",
    "schema_sql": schema_tables,
    "last_seen": lambda: users_with("last_seen"),
    "last_seen_and_last_active": lambda: users_with("last_seen", "last_active"),
}


@pytest.fixture(params=LAYOUTS)
async def database(request, monkeypatch):
    """A started database service, on each layout that can exist."""
    sqlite = sqlite3.connect(":memory:", isolation_level=None, detect_types=sqlite3.PARSE_DECLTYPES)
    sqlite.row_factory = sqlite3.Row
    sqlite.execute("PRAGMA foreign_keys = ON")
    connection = FakeConnection(sqlite)
    await connection.execute(LAYOUTS[request.param]())

    async def create_pool(*args, init, **kwargs):
        await init(connection)
        return FakePool(sqlite)

    monkeypatch.setattr("services.database_service.asyncpg.create_pool", create_pool)
    service = DatabaseService(load_config().database)
    await service.initialize()
    assert await service._ensure_tables_exist()  # The quiz cog does this when it loads
    # Ada is new, Bob has played before
    sqlite.execute(
        "INSERT INTO users (user_id, username, quizzes_taken, correct_answers, wrong_answers, points)"
        " VALUES (6, 'bob', 2, 7, 3, 500)"
    )
    service.rows = lambda query: [tuple(row) for row in sqlite.execute(query)]
    yield service
    sqlite.close()


async def assert_saved_once(service, ada_points, bob_points):
    """Both players finished one game: Ada with 2 right and 1 wrong, Bob with 1 right."""
    sessions = "SELECT user_id, correct_answers, wrong_answers, points FROM user_quiz_sessions ORDER BY user_id"
    assert service.rows(sessions) == [(5, 2, 1, ada_points), (6, 1, 0, bob_points)]
    assert len(service.rows("SELECT DISTINCT quiz_id FROM user_quiz_sessions")) == 1

    totals = "SELECT user_id, quizzes_taken, correct_answers, wrong_answers, points FROM users ORDER BY user_id"
    assert service.rows(totals) == [(5, 1, 2, 1, ada_points), (6, 3, 8, 3, 500 + bob_points)]
    assert service.rows("SELECT guild_id, user_id FROM guild_members ORDER BY user_id") == [(GUILD, 5), (GUILD, 6)]

    # The statistics read the saved games
    leaderboard = await service.get_leaderboard(guild_id=GUILD)
    assert {entry["user_id"]: (entry["quizzes"], entry["points"]) for entry in leaderboard} == {
        5: (1, ada_points),
        6: (1, bob_points),
    }
    assert [game["points"] for game in await service.get_user_quiz_history(5)] == [ada_points]
    overall = (await service.get_comprehensive_user_stats(5))["overall"]
    assert (overall["total_quizzes"], overall["total_points"]) == (1, ada_points)


async def test_finished_quiz_is_saved_once(database, monkeypatch):
    bot = MagicMock()
    bot.get_user.side_effect = {5: MagicMock(), 6: MagicMock()}.get
    bot.get_user(5).name, bot.get_user(6).name = "ada", "bob"
    cog = QuizCog(bot)
    cog.db_service = database
    questions = [Question(i, "Question?", "DNS", options=["ARP", "DNS"]) for i in range(3)]
    quiz = ActiveQuiz(GUILD, CHANNEL, 5, "DNS", questions)
    quiz.record_answer(5, False)
    quiz.record_answer(5, True, 150)
    quiz.record_answer(6, True, 120)
    quiz.record_answer(5, True, 140)
    # Saving can take longer than a second
    monkeypatch.setattr("cogs.quiz.time.time", itertools.count(1_800_000_000).__next__)

    await cog._send_final_results(MagicMock(spec=discord.TextChannel), quiz)

    await assert_saved_once(database, ada_points=290, bob_points=120)


def trivia(db_service, questions=1):
    """A trivia cog and a running game in which Ada and Bob have answered."""
    cog = GroupQuizCog.__new__(GroupQuizCog)
    cog.bot, cog.db_service, cog.message_router = MagicMock(), db_service, AsyncMock()
    cog.group_quiz_manager = GroupQuizManager()
    question = Question(0, "Question?", "DNS", options=["ARP", "DNS"], category="science", difficulty="easy")
    session = cog.group_quiz_manager.create_session(GUILD, CHANNEL, 5, "DNS", [question] * questions)
    session.is_active, session.start_time = True, datetime.now()
    for user_id, name, correct, wrong, score in ((5, "ada", 2, 1, 25), (6, "bob", 1, 0, 10)):
        session.register_participant(user_id, name)
        session.participants[user_id].update(correct_answers=correct, incorrect_answers=wrong, score=score)
    ctx = MagicMock(send=AsyncMock(), interaction=None, responded=False)
    ctx.guild.id, ctx.channel.id, ctx.author.id = GUILD, CHANNEL, 5
    return cog, session, ctx


async def test_finished_trivia_is_saved_once(database):
    cog, session, ctx = trivia(database)

    await cog._end_trivia_session(ctx, session)

    await assert_saved_once(database, ada_points=25, bob_points=10)


async def test_stop_just_before_the_next_question_saves_trivia_once(monkeypatch):
    """The pause between two questions can end while /trivia stop is still saving."""
    cog, session, ctx = trivia(MagicMock(), questions=2)

    async def question_loop_goes_on(**kwargs):
        if save.await_count == 1:
            session.next_question()
            await cog._ask_next_trivia_question(ctx, session)

    save = AsyncMock(side_effect=question_loop_goes_on)
    monkeypatch.setattr("cogs.group_quiz.record_batch_quiz_results", save)

    await cog._trivia_stop_impl(ctx)

    save.assert_awaited_once()
    cog.message_router.send_quiz_results.assert_awaited_once()
    assert cog.group_quiz_manager.active_sessions == {}
