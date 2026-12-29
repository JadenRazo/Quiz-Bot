"""
Tests for the LLM providers and the quiz flow that uses them.

The real provider SDKs send their requests to a local HTTP server, so these tests
cover the request each SDK builds and the response it parses. No API key is needed.
"""

import asyncio
import itertools
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import openai
import pytest
from discord.ext import commands
from dotenv import dotenv_values

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs.group_quiz import GroupQuizCog
from cogs.models.quiz_models import ActiveQuiz, QuizState
from cogs.quiz import OPTION_EMOJIS, QuizCog
from config import load_config
from services.llm_service import LLMProvider, LLMService, OpenAIProvider, Question
from services.quiz_generator import QuizGenerator
from utils.errors import APIError, ConfigurationError

# The real sleep, for tests that patch asyncio.sleep
pause = asyncio.sleep

TAGGED_QUESTION = """<QUESTION>Which protocol maps names to addresses?</QUESTION>
<OPTION_A>DNS (1983)</OPTION_A>
<OPTION_B>ARP</OPTION_B>
<OPTION_C>NTP</OPTION_C>
<OPTION_D>FTP</OPTION_D>
<CORRECT>A</CORRECT>
<EXPLANATION>DNS resolves names to IP addresses.</EXPLANATION>"""


def openai_reply(text):
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "test",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": text},
            }
        ],
    }


def anthropic_reply(text, stop_reason="end_turn"):
    content = [{"type": "thinking", "thinking": "", "signature": "sig"}]
    if text:
        content.append({"type": "text", "text": text})
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "test",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def google_reply(text):
    return {
        "candidates": [
            {"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP"}
        ]
    }


REPLIES = {"openai": openai_reply, "anthropic": anthropic_reply, "google": google_reply}


@pytest.fixture
def api(monkeypatch):
    """A local stand-in for all three provider APIs. Queue (status, body) pairs in api.replies."""
    state = SimpleNamespace(replies=[], requests=[])

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append((self.path, body))
            status, reply = state.replies.pop(0)
            payload = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OPENAI_BASE_URL", f"{url}/v1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", url)
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture
def service(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_AI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DEFAULT_LLM_PROVIDER", "openai")
    keys = {"openai": "test-key", "anthropic": "test-key", "google": "test-key"}
    return LLMService(api_keys=keys, config=load_config().llm)


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_provider_returns_text(api, service, provider):
    api.replies.append((200, REPLIES[provider]("hello")))

    assert await service.generate_raw_text("Say hello", provider) == "hello"

    path, body = api.requests[0]
    model = getattr(service.config, provider).model
    if provider == "google":
        assert model in path
        assert body["generationConfig"]["maxOutputTokens"] == 16000
    else:
        assert body["model"] == model
        # Current OpenAI and Anthropic models reject a non-default temperature.
        assert "temperature" not in body


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_provider_error_becomes_api_error(api, service, provider):
    api.replies.append((400, {"error": {"message": "bad request", "code": 400}}))

    with pytest.raises(APIError, match="request failed") as error:
        await service.generate_raw_text("Say hello", provider)

    assert error.value.details["status"] == 400


@pytest.mark.parametrize("owner, name", [(openai, "AsyncOpenAI"), (OpenAIProvider, "_complete")])
async def test_request_data_is_not_logged(service, caplog, monkeypatch, owner, name):
    error = RuntimeError("Authorization: secret-marker")
    error.code = "secret-marker"
    monkeypatch.setattr(owner, name, MagicMock(side_effect=error))

    questions = await QuizGenerator(load_config(), service)._generate_questions_tagged_format(
        "DNS", 1, "easy", "openai", "standard"
    )

    assert questions == []
    assert "error=RuntimeError" in caplog.text
    assert "secret-marker" not in caplog.text


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_empty_reply_is_an_error(api, service, provider):
    api.replies.append((200, REPLIES[provider](" ")))

    with pytest.raises(APIError, match="returned no text"):
        await service.generate_raw_text("Say hello", provider)


def test_reply_limit_can_be_set(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MAX_TOKENS", "8192")
    monkeypatch.setenv("OPENAI_MAX_TOKENS", "")

    assert load_config().llm.anthropic.max_tokens == 8192
    assert load_config().llm.openai.max_tokens == 16000


async def test_provider_names_ignore_case(service):
    service.config = service.config.model_copy(update={"default_provider": "Google"})

    assert service.default_provider == "google"
    assert service.get_provider("Anthropic").name == "anthropic"


def openai_refusal():
    reply = openai_reply("Partial text")
    reply["choices"][0]["message"]["refusal"] = "I can't help with that."
    return reply


def google_refusal():
    reply = google_reply("Partial text")
    reply["candidates"][0]["finishReason"] = "SAFETY"
    return reply


@pytest.mark.parametrize(
    "provider, reply",
    [
        ("openai", openai_refusal()),
        ("anthropic", anthropic_reply("Partial text", stop_reason="refusal")),
        ("google", google_refusal()),
    ],
)
async def test_refusal_is_an_error(api, service, provider, reply):
    api.replies.append((200, reply))

    with pytest.raises(APIError, match="declined"):
        await service.generate_raw_text("Say hello", provider)


async def test_stalled_request_times_out(service, monkeypatch):
    monkeypatch.setitem(LLMProvider.generate_text.__globals__, "REQUEST_TIMEOUT", 0.01)
    monkeypatch.setattr(OpenAIProvider, "_complete", lambda *args: pause(60))

    with pytest.raises(APIError, match="TimeoutError"):
        await service.generate_raw_text("Say hello", "openai")


async def test_example_environment_enables_no_provider(monkeypatch):
    example = dotenv_values(os.path.join(os.path.dirname(__file__), "..", "env.example"))
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_AI_API_KEY"):
        monkeypatch.setenv(name, example[name])

    assert LLMService(config=load_config().llm).get_available_providers() == []


async def test_no_configured_provider(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_AI_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(ConfigurationError):
        await LLMService(config=load_config().llm).generate_raw_text("Say hello", "openai")


@pytest.mark.parametrize("provider", ["openai", "anthropic", "google"])
async def test_quiz_retries_until_a_question_parses(api, service, provider):
    reply = REPLIES[provider]
    api.replies += [(200, reply("Sure! Here is a quiz.")), (200, reply(TAGGED_QUESTION))]

    questions = await QuizGenerator(load_config(), service).generate_quiz(
        topic="DNS", num_questions=1, provider=provider
    )

    assert len(api.requests) == 2
    assert len(questions) == 1
    assert questions[0].answer == "DNS"
    assert sorted(questions[0].options) == ["ARP", "DNS", "FTP", "NTP"]


@pytest.mark.parametrize("option_a, option_b", [("ARP (1983)", "ARP"), ("(1983)", "ARP")])
def test_ambiguous_options_are_skipped(service, option_a, option_b):
    reply = TAGGED_QUESTION.replace("DNS (1983)", option_a).replace(
        "<OPTION_B>ARP", f"<OPTION_B>{option_b}"
    )

    assert QuizGenerator(load_config(), service)._parse_tagged_questions(reply, "DNS", "easy") == []


@pytest.mark.parametrize("removed", ["Which protocol maps names to addresses?", "<OPTION_D>FTP</OPTION_D>"])
def test_incomplete_questions_are_skipped(service, removed):
    reply = TAGGED_QUESTION.replace(removed, "")

    assert QuizGenerator(load_config(), service)._parse_tagged_questions(reply, "DNS", "easy") == []


def test_long_answer_still_matches_its_option(service):
    reply = TAGGED_QUESTION.replace("DNS (1983)", "D" * 300)

    question = QuizGenerator(load_config(), service)._parse_tagged_questions(reply, "DNS", "easy")[0]

    assert question.options.count(question.answer) == 1


@pytest.fixture
def cog():
    user = MagicMock(spec=discord.User, id=5, mention="<@5>", display_name="Ada")
    user.name = "ada"
    bot = MagicMock()
    bot.get_user.return_value = user
    quiz_cog = QuizCog(bot)
    quiz_cog.context = MagicMock()
    quiz_cog.quiz_config = load_config().quiz
    quiz_cog.llm_config = load_config().llm
    quiz_cog.db_service = None
    return quiz_cog


@pytest.fixture
def channel(cog):
    """A text channel that records the embeds sent to it."""
    text_channel = MagicMock(spec=discord.TextChannel, id=2)
    text_channel.guild = MagicMock(spec=discord.Guild, id=1)
    message_ids = itertools.count(100)

    async def send(**kwargs):
        await pause(0)  # Let other tasks run, as a real request would
        return MagicMock(spec=discord.Message, id=next(message_ids))

    text_channel.send.side_effect = send
    cog.bot.get_channel.return_value = text_channel
    return text_channel


@pytest.fixture
def dm(cog, channel):
    """The direct message channel of user 5."""
    dm_channel = MagicMock(spec=discord.DMChannel, id=7, guild=None)
    dm_channel.send.side_effect = channel.send.side_effect
    cog.bot.get_channel.side_effect = {2: channel, 7: dm_channel}.get
    return dm_channel


def sent_titles(messageable):
    return [call.kwargs["embed"].title for call in messageable.send.await_args_list]


@pytest.fixture
def start(api, service, cog, channel, monkeypatch):
    """Run the start command and return the context and the quiz it created."""
    monkeypatch.setattr("cogs.quiz.llm_service", service)
    monkeypatch.setattr("cogs.quiz.quiz_generator", QuizGenerator(load_config(), service))
    # Skip the pauses between questions and retries but leave the question timers waiting.
    monkeypatch.setattr("asyncio.sleep", lambda s: pause(0 if s <= 2 else s))

    async def run(*replies, message=None, ctx=None, dm=None, **options):
        api.replies += replies
        ctx = ctx or MagicMock(spec=commands.Context)
        ctx.guild, ctx.channel = channel.guild, channel
        ctx.author = MagicMock(spec=discord.Member, id=5, roles=[], dm_channel=dm)
        ctx.send.return_value = message or MagicMock(spec=discord.Message, id=99)
        await cog.quiz_start.callback(cog, ctx, "DNS", provider="anthropic", **options)
        return ctx, cog.active_quizzes.get((1, 2))

    return run


def reaction(quiz, option, user_id=5, channel_id=2):
    emoji = OPTION_EMOJIS[quiz.current_question.options.index(option)]
    return SimpleNamespace(
        user_id=user_id, channel_id=channel_id, message_id=quiz.message_id, emoji=emoji
    )


def typed(text, channel, user_id=5, bot=False):
    author = MagicMock(spec=discord.User, id=user_id, mention=f"<@{user_id}>", bot=bot)
    return MagicMock(
        spec=discord.Message, content=text, author=author, channel=channel, guild=channel.guild
    )


TWO_QUESTIONS = TAGGED_QUESTION + "\n\n" + TAGGED_QUESTION.replace("<CORRECT>A", "<CORRECT>B")


async def test_quiz_runs_from_command_to_results(start, cog, channel):
    ctx, quiz = await start((200, anthropic_reply(TWO_QUESTIONS)), question_count=2)
    assert ctx.send.return_value.add_reaction.await_count == 4

    await cog.on_raw_reaction_add(reaction(quiz, "FTP"))
    wrong = channel.send.await_args.kwargs["embed"]
    assert "DNS" not in wrong.description
    assert wrong.fields == []
    await cog.on_raw_reaction_add(reaction(quiz, "DNS"))
    await pause(0)
    assert not quiz.timer_task.done()
    on_first_question = reaction(quiz, "ARP")
    on_first_question.message_id = 99
    await cog.on_raw_reaction_add(on_first_question)
    assert quiz.current_question_idx == 1
    await cog.on_raw_reaction_add(reaction(quiz, "ARP"))

    assert sent_titles(channel) == [
        "❌ Incorrect",
        "✅ Correct!",
        "❓ Question 2/2",
        "✅ Correct!",
        "🏁 Quiz Complete!",
    ]
    assert quiz.participants[5].correct_count == 2
    assert quiz.participants[5].wrong_count == 1
    assert cog.active_quizzes == {}


async def test_only_the_first_correct_reaction_wins(start, cog, channel):
    _, quiz = await start((200, anthropic_reply(TWO_QUESTIONS)), question_count=2)
    answer = quiz.current_question.answer
    events = [reaction(quiz, answer, user_id) for user_id in (5, 6)]

    await asyncio.gather(*(cog.on_raw_reaction_add(event) for event in events))

    assert list(quiz.participants) == [5]
    assert quiz.current_question_idx == 1
    assert sent_titles(channel) == ["✅ Correct!", "❓ Question 2/2"]
    quiz.timer_task.cancel()


async def test_quiz_goes_on_when_feedback_cannot_be_sent(start, cog, channel):
    _, quiz = await start((200, anthropic_reply(TWO_QUESTIONS)), question_count=2)
    channel.send.side_effect = [RuntimeError("rejected"), MagicMock(spec=discord.Message, id=99)]

    await cog.on_raw_reaction_add(reaction(quiz, quiz.current_question.answer))

    assert quiz.current_question_idx == 1
    assert quiz.accepting_answers
    quiz.timer_task.cancel()


async def test_quiz_ends_when_the_next_question_cannot_be_sent(start, cog, channel):
    _, quiz = await start((200, anthropic_reply(TWO_QUESTIONS)), question_count=2)
    channel.send.side_effect = RuntimeError("rejected")

    await cog.on_raw_reaction_add(reaction(quiz, quiz.current_question.answer))

    assert cog.active_quizzes == {}


async def test_quiz_goes_on_when_reactions_cannot_be_added(start, cog, channel):
    _, quiz = await start((200, anthropic_reply(TWO_QUESTIONS)), question_count=2)
    message = MagicMock(spec=discord.Message, id=99)
    message.add_reaction.side_effect = RuntimeError("rejected")
    channel.send.side_effect = [message, message]

    await cog.on_raw_reaction_add(reaction(quiz, "DNS"))

    assert cog.active_quizzes[(1, 2)] is quiz
    assert quiz.accepting_answers
    quiz.timer_task.cancel()


async def test_second_start_is_refused_while_questions_are_generated(start, cog, api):
    (first, quiz), (second, _) = await asyncio.gather(
        start((200, anthropic_reply(TAGGED_QUESTION)), question_count=1),
        start(question_count=1),
    )

    assert len(api.requests) == 1
    assert "already an active quiz" in second.send.await_args.args[0]
    assert cog.active_quizzes[(1, 2)] is quiz
    assert cog.starting == {}
    quiz.timer_task.cancel()


async def test_true_false_template_asks_true_false_questions(start, api):
    reply = "<QUESTION>DNS maps names to addresses.</QUESTION><CORRECT>TRUE</CORRECT>"

    _, quiz = await start((200, anthropic_reply(reply)), question_count=1, template="true_false")

    assert len(api.requests) == 1
    assert "TRUE or FALSE" in api.requests[0][1]["messages"][0]["content"]
    assert quiz.current_question.options == ["TRUE", "FALSE"]
    quiz.timer_task.cancel()


async def test_short_answer_quiz_takes_typed_answers(start, api, cog, channel):
    reply = "<QUESTION>Which protocol maps names to addresses?</QUESTION><CORRECT>DNS</CORRECT>"
    _, quiz = await start(
        (200, anthropic_reply(reply)), question_count=1, question_type="short_answer"
    )
    assert "short-answer questions" in api.requests[0][1]["messages"][0]["content"]
    author = MagicMock(spec=discord.Member, id=5, mention="<@5>", bot=False)

    for text in ("see you at lunch", " dns "):
        message = MagicMock(spec=discord.Message, guild=channel.guild, channel=channel)
        message.author, message.content = author, text
        await cog.on_message(message)
        assert bool(quiz.participants) == (text == " dns ")

    assert sent_titles(channel) == ["✅ Correct!", "🏁 Quiz Complete!"]
    assert quiz.participants[5].correct_count == 1
    assert quiz.participants[5].wrong_count == 0


SHORT_ANSWER = "<QUESTION>Which protocol maps names to addresses?</QUESTION><CORRECT>DNS</CORRECT>"


async def test_private_quiz_takes_reactions_in_direct_messages(start, cog, channel, dm, monkeypatch):
    save = AsyncMock()
    monkeypatch.setattr("cogs.quiz.record_complete_quiz_result_for_user", save)
    cog.db_service = MagicMock()
    ctx, quiz = await start(
        (200, anthropic_reply(TWO_QUESTIONS)), question_count=2, is_private=True, dm=dm
    )

    await cog.on_raw_reaction_add(reaction(quiz, "FTP", channel_id=7))
    await cog.on_raw_reaction_add(reaction(quiz, "DNS", user_id=cog.bot.user.id, channel_id=7))
    assert quiz.current_question_idx == 0
    await cog.on_raw_reaction_add(reaction(quiz, "DNS", channel_id=7))
    await cog.on_raw_reaction_add(reaction(quiz, "ARP", channel_id=7))

    assert sent_titles(dm) == [
        "❓ Question 1/2",
        "❌ Incorrect",
        "✅ Correct!",
        "❓ Question 2/2",
        "✅ Correct!",
        "🏁 Quiz Complete!",
    ]
    channel.send.assert_not_awaited()
    assert cog.active_quizzes == {}
    # The game still belongs to the server it was started in
    save.assert_awaited_once()
    result = save.await_args.kwargs
    assert (result["user_id"], result["correct"], result["wrong"], result["guild_id"]) == (5, 2, 1, 1)


async def test_private_quiz_takes_typed_answers_only_from_its_direct_messages(start, cog, channel, dm):
    _, quiz = await start(
        (200, anthropic_reply(SHORT_ANSWER)),
        question_count=1, question_type="short_answer", is_private=True, dm=dm,
    )
    other_dm = MagicMock(spec=discord.DMChannel, id=8, guild=None)

    await cog.on_message(typed("dns", channel, user_id=6))
    await cog.on_message(typed("dns", other_dm, user_id=6))
    await cog.on_message(typed("dns", dm, user_id=9, bot=True))
    await cog.on_message(typed("is it ARP?", dm))
    assert quiz.participants == {}

    await cog.on_message(typed(" dns ", dm))

    assert quiz.participants[5].correct_count == 1
    assert sent_titles(dm) == ["❓ Question 1/1", "✅ Correct!", "🏁 Quiz Complete!"]
    channel.send.assert_not_awaited()


async def test_private_quizzes_of_one_player_do_not_mix(start, cog, dm):
    """Quizzes from two servers share one direct message channel."""
    ctx, first = await start(
        (200, anthropic_reply(SHORT_ANSWER)),
        question_count=1, question_type="short_answer", is_private=True, dm=dm,
    )
    questions = [
        Question(0, "Which protocol syncs clocks?", "NTP"),
        Question(1, "Which protocol sends files?", "FTP", options=["ARP", "FTP"]),
    ]
    second = ActiveQuiz(3, 4, 5, "Protocols", questions, is_private=True)
    second.state = QuizState.ACTIVE
    cog.active_quizzes[(3, 4)] = second
    await cog._send_question(ctx, second)

    await cog.on_message(typed("ntp", dm))
    assert second.participants[5].correct_count == 1
    await cog.on_raw_reaction_add(reaction(second, "FTP", channel_id=7))

    assert second.participants[5].correct_count == 2
    assert first.participants == {}
    assert cog.active_quizzes == {(1, 2): first}
    first.timer_task.cancel()


async def test_private_quiz_times_out_in_direct_messages(start, cog, channel, dm):
    cog.quiz_config = cog.quiz_config.model_copy(update={"default_timeout": 1})

    ctx, quiz = await start(
        (200, anthropic_reply(TAGGED_QUESTION)), question_count=1, is_private=True, dm=dm
    )
    await quiz.timer_task

    assert sent_titles(dm) == ["❓ Question 1/1", "⏰ Time's Up!", "🏁 Quiz Complete!"]
    channel.send.assert_not_awaited()
    assert cog.active_quizzes == {}


async def test_stopped_private_quiz_takes_no_more_answers(start, cog, dm):
    ctx, quiz = await start(
        (200, anthropic_reply(TAGGED_QUESTION)), question_count=1, is_private=True, dm=dm
    )

    await cog.quiz_stop.callback(cog, ctx)
    await cog.on_raw_reaction_add(reaction(quiz, "DNS", channel_id=7))

    assert quiz.participants == {}
    assert sent_titles(dm) == ["❓ Question 1/1"]
    assert ctx.send.await_args.kwargs["embed"].title == "🏁 Quiz Complete!"


async def test_private_quiz_moves_to_the_channel_when_direct_messages_are_closed(start, cog, channel, dm):
    dm.send.side_effect = discord.Forbidden(MagicMock(status=403), "Cannot send messages to this user")

    ctx, quiz = await start(
        (200, anthropic_reply(TWO_QUESTIONS)), question_count=2, is_private=True, dm=dm
    )
    assert ctx.send.await_args.kwargs["embed"].title == "❓ Question 1/2"
    await cog.on_raw_reaction_add(reaction(quiz, "DNS", channel_id=7))
    assert quiz.participants == {}
    await cog.on_raw_reaction_add(reaction(quiz, "DNS"))
    await cog.on_raw_reaction_add(reaction(quiz, "ARP"))

    assert quiz.participants[5].correct_count == 2
    assert sent_titles(channel) == ["✅ Correct!", "❓ Question 2/2", "✅ Correct!", "🏁 Quiz Complete!"]


async def test_public_quiz_takes_no_answers_from_direct_messages(start, cog, dm):
    _, quiz = await start(
        (200, anthropic_reply(SHORT_ANSWER)), question_count=1, question_type="short_answer", dm=dm
    )

    await cog.on_message(typed("dns", dm))

    assert quiz.participants == {}
    assert quiz.accepting_answers
    dm.send.assert_not_awaited()
    quiz.timer_task.cancel()


async def test_stop_during_the_results_does_not_send_them_twice(start, cog, channel):
    ctx, quiz = await start((200, anthropic_reply(TAGGED_QUESTION)), question_count=1)

    async def stop_meanwhile(*args):
        await cog.quiz_stop.callback(cog, ctx)

    cog._send_final_results = AsyncMock(side_effect=stop_meanwhile)

    await cog.on_raw_reaction_add(reaction(quiz, "DNS"))

    cog._send_final_results.assert_awaited_once()
    assert "no active quiz" in ctx.send.await_args.args[0]


async def test_failed_short_answer_generation_does_not_change_the_type(start, api):
    reply = (200, anthropic_reply(TAGGED_QUESTION))

    _, quiz = await start(*[reply] * 3, question_count=1, question_type="short_answer")

    assert quiz is None
    assert len(api.requests) == 3


async def test_failed_generation_does_not_start_a_quiz(start, api):
    refusal = (200, anthropic_reply("", stop_reason="refusal"))

    ctx, quiz = await start(*[refusal] * 4, question_count=1)

    assert quiz is None
    assert len(api.requests) == 4
    result = ctx.send.return_value.edit.await_args.kwargs["embed"]
    assert result.title == "❌ Quiz Generation Failed"


async def test_stop_while_starting_does_not_send_a_question(start, cog, channel):
    async def stop_meanwhile(**kwargs):
        if kwargs["embed"].title == "✅ Quiz Started!":
            stopper = MagicMock(spec=commands.Context, guild=channel.guild, channel=channel)
            stopper.author = MagicMock(spec=discord.Member, id=5)
            await cog.quiz_stop.callback(cog, stopper)

    message = MagicMock(spec=discord.Message, id=99)
    message.edit.side_effect = stop_meanwhile

    ctx, quiz = await start((200, anthropic_reply(TAGGED_QUESTION)), question_count=1, message=message)

    assert quiz is None
    assert sent_titles(ctx) == ["🤔 Generating Quiz Questions..."]


async def test_stop_while_generating_cancels_the_quiz(start, service, cog, channel, monkeypatch):
    stopper = MagicMock(spec=commands.Context, guild=channel.guild, channel=channel)
    stopper.author = MagicMock(spec=discord.Member, id=5)
    message = MagicMock(spec=discord.Message, id=99)
    requested, canceled = asyncio.Event(), asyncio.Event()

    async def stall(*args):
        requested.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            canceled.set()
            raise

    monkeypatch.setattr(service.get_provider("anthropic"), "_complete", stall)
    starting = asyncio.create_task(start(question_count=1, message=message))
    await requested.wait()

    await cog.quiz_stop.callback(cog, stopper)
    _, quiz = await starting

    assert canceled.is_set()
    assert quiz is None
    assert cog.starting == {}
    assert "canceled" in stopper.send.await_args.args[0]
    assert message.edit.await_args.kwargs["embed"].title == "🛑 Quiz Canceled"


async def test_start_without_any_provider_says_so(start, service):
    service._configs.clear()

    ctx, quiz = await start(question_count=1)

    assert quiz is None
    assert "No LLM providers are available" in ctx.send.await_args.args[0]


async def test_timeouts_go_to_the_channel_not_the_command(start, cog, channel):
    cog.quiz_config = cog.quiz_config.model_copy(update={"default_timeout": 1})

    ctx, quiz = await start((200, anthropic_reply(TAGGED_QUESTION)), question_count=1)
    await quiz.timer_task

    assert sent_titles(channel) == ["⏰ Time's Up!", "🏁 Quiz Complete!"]
    assert ctx.send.await_count == 2


async def test_cleanup_survives_a_quiz_starting_meanwhile(cog, channel):
    question = Question(0, "Question?", "DNS", options=["ARP", "DNS"])
    idle, new = ActiveQuiz(1, 2, 3, "DNS", [question]), ActiveQuiz(1, 4, 3, "DNS", [question])
    idle.last_activity_time = 0
    cog.active_quizzes[(1, 2)] = idle

    async def start_meanwhile(*args):
        cog.active_quizzes[(1, 4)] = new

    channel.send.side_effect = start_meanwhile

    await cog.cleanup_expired_quizzes.coro(cog)

    assert cog.active_quizzes == {(1, 4): new}


async def test_first_message_failure_is_not_logged_verbatim(start, cog, caplog):
    ctx = MagicMock(spec=commands.Context)
    ctx.send.side_effect = RuntimeError("secret-marker")

    _, quiz = await start(question_count=1, ctx=ctx)

    assert quiz is None
    assert cog.starting == {}
    assert "RuntimeError" in caplog.text
    assert "secret-marker" not in caplog.text


async def test_discord_error_text_is_not_shown_or_logged(start, caplog):
    message = MagicMock(spec=discord.Message, id=99)
    message.edit.side_effect = [RuntimeError("secret-marker"), None]

    _, quiz = await start((200, anthropic_reply(TAGGED_QUESTION)), question_count=1, message=message)

    assert quiz is None
    assert "Error starting quiz: RuntimeError" in caplog.text
    assert "secret-marker" not in caplog.text
    assert "secret-marker" not in message.edit.await_args.kwargs["embed"].description


@pytest.fixture
def generate_group_quiz(service, monkeypatch):
    monkeypatch.setattr("asyncio.sleep", lambda s: pause(0))
    group_cog = GroupQuizCog.__new__(GroupQuizCog)
    group_cog.llm_service = service
    group_cog.quiz_generator = QuizGenerator(load_config(), service)

    async def generate(count, provider):
        return await group_cog._generate_quiz_questions(
            MagicMock(), "DNS", count, "easy", provider, "general", "standard"
        )

    return generate


API_ERROR = (400, {"error": {"message": "bad request", "code": 400}})


async def test_group_quiz_switches_provider_after_failures(api, generate_group_quiz):
    api.replies += [API_ERROR] * 4 + [(200, anthropic_reply(TAGGED_QUESTION))]

    # A name in another case must not make the bot try the failing provider again.
    questions, info = await generate_group_quiz(1, "OpenAI")

    assert [question.answer for question in questions] == ["DNS"]
    assert info == {"provider_name": "anthropic"}


async def test_group_quiz_switches_provider_for_missing_questions(api, generate_group_quiz):
    four = "\n".join([TAGGED_QUESTION] * 4)
    api.replies += [(200, openai_reply(four))] + [API_ERROR] * 6
    api.replies.append((200, anthropic_reply("\n".join([TAGGED_QUESTION] * 5))))

    questions, info = await generate_group_quiz(5, "openai")

    assert len(questions) == 5
    assert info == {"provider_name": "openai, anthropic"}


async def test_group_quiz_credits_the_provider_of_its_questions(api, generate_group_quiz):
    four = "\n".join([TAGGED_QUESTION] * 4)
    api.replies += [(200, openai_reply(four))] + [API_ERROR] * 14

    questions, info = await generate_group_quiz(5, "openai")

    assert len(questions) == 4
    assert info == {"provider_name": "openai"}


async def test_group_quiz_names_the_provider_it_uses(api, service, generate_group_quiz):
    del service._configs["openai"]
    api.replies.append((200, anthropic_reply(TAGGED_QUESTION)))

    _, info = await generate_group_quiz(1, "openai")

    assert info == {"provider_name": "anthropic"}


async def test_question_timeout_shows_the_answer(cog, channel):
    question = Question(0, "Which protocol maps names to addresses?", "DNS", options=["ARP", "DNS"])
    quiz = ActiveQuiz(1, 2, 3, "DNS", [question])
    quiz.accepting_answers = True
    cog.active_quizzes[(1, 2)] = quiz

    await cog._question_timer(channel, quiz, timeout=0)

    timeout_embed = channel.send.await_args_list[0].kwargs["embed"]
    assert "DNS" in timeout_embed.description
    assert sent_titles(channel)[-1] == "🏁 Quiz Complete!"
    assert cog.active_quizzes == {}


async def test_old_timer_does_not_end_a_later_question(cog, channel):
    questions = [Question(i, "Question?", "DNS", options=["ARP", "DNS"]) for i in range(2)]
    quiz = ActiveQuiz(1, 2, 3, "DNS", questions)
    quiz.accepting_answers = True
    cog.active_quizzes[(1, 2)] = quiz

    old_timer = asyncio.create_task(cog._question_timer(channel, quiz, timeout=0.01))
    await pause(0)
    quiz.next_question()
    await old_timer

    assert quiz.current_question_idx == 1
    channel.send.assert_not_awaited()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
