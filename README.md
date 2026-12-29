# Quiz Bot

A Discord bot that turns any topic into a quiz. It asks a language model for the questions, runs the game in the channel, and keeps scores in PostgreSQL.

[![CI](https://github.com/JadenRazo/Quiz-Bot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/JadenRazo/Quiz-Bot/actions/workflows/ci.yml)

[![A topic from Discord becomes a prompt, a language model writes the questions, the bot checks their form, and the game is played and scored in the channel](https://cdn.jsdelivr.net/gh/JadenRazo/Quiz-Bot@8fd57f0e1f0ae6d0c6b92cf51ec0ce36b99ce9a1/docs/diagrams/quiz-flow.png)](docs/diagrams/quiz-flow.svg)

## At a glance

- Two game modes: `/quiz` for "first right answer wins" and `/trivia` for "everybody answers once".
- Three model providers: OpenAI, Anthropic and Google. One API key is enough.
- Multiple choice, true or false, and short-answer questions, in three difficulty levels.
- A question is used only if it is complete and its options are different. The bot does not check facts, so a model can still be wrong.
- 69 tests run in CI. They send the three real provider SDKs to a local test server, so no paid API is called.
- You run it yourself. The old Azure deployment is retired.

## Architecture

[![One Python process holds the Discord commands, the question generator and the running games. It talks to Discord, one of three model providers and PostgreSQL](https://cdn.jsdelivr.net/gh/JadenRazo/Quiz-Bot@8fd57f0e1f0ae6d0c6b92cf51ec0ce36b99ce9a1/docs/diagrams/architecture.png)](docs/diagrams/architecture.svg)

| Part | What it does | Where |
| --- | --- | --- |
| Bot process | Python 3.11 and discord.py, one process with automatic sharding | `main.py` |
| Commands | Ten modules loaded at start | `cogs/` |
| Question generator | Builds the prompt, reads the reply, asks again for missing questions | `services/quiz_generator.py` |
| Model providers | One class each for OpenAI, Anthropic and Google | `services/llm_service.py` |
| Database | asyncpg connection pool, one row per player and game | `services/database.py` |
| Settings | Environment variables checked with Pydantic | `config.py` |

Running games live in memory only, so a restart ends them. The bot also starts without a database, but then it keeps no scores.

## How a quiz works

1. A player runs `/quiz start` or `/trivia start` with a topic. One game can run per channel.
2. The bot builds a prompt from a template and asks the chosen provider.
3. It reads the reply and drops questions that are incomplete or have equal options. If some are missing, it asks up to three times, then starts with what it has.
4. It posts one question at a time, with a time limit.
5. It scores the answers:
   - **`/quiz`:** players react or type. The first right answer wins 100 points plus up to 100 for speed. A wrong answer leaves the question open.
   - **`/trivia`:** every player answers once. A right answer earns more when the question is harder and the answer is faster.
6. The results are shown in the channel, or by direct message for a private `/quiz`, and saved in PostgreSQL.

If a provider returns no questions, `/trivia` moves to the next one. `/quiz` reports the failure instead.

## Problems solved

**Providers changed under the bot.** By December 2026, every OpenAI call failed with the installed SDK, and the Anthropic and Gemini code used retired models and libraries. All three now use current SDKs, and CI runs those SDKs against a local HTTP server, so a break shows up in CI. See [#43](https://github.com/JadenRazo/Quiz-Bot/pull/43).

**A failed request looked like a quiz.** When generation failed, the bot started a game with a placeholder question. Refusals, empty replies and timeouts are now errors, and the player is told. Also in [#43](https://github.com/JadenRazo/Quiz-Bot/pull/43).

**Two fast answers both scored.** Two right answers at nearly the same moment could both win and skip a question. Only the first one counts now.

The [changelog](CHANGELOG.md) has the full list.

## Run it yourself

You need Python 3.11 or newer, PostgreSQL 12 or newer, a Discord bot token and one model API key.

```bash
git clone https://github.com/JadenRazo/Quiz-Bot
cd Quiz-Bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

createdb quizbot
cp env.example .env     # add the token, one API key and the database password
python main.py
```

In the Discord Developer Portal, turn on the **Message Content** and **Server Members** intents. The bot creates its basic tables and registers its slash commands when it starts.

[Setup](docs/setup.md) explains every setting, your own prompts, the tests and common problems.

## Documentation

| Page | Content |
| --- | --- |
| [Setup](docs/setup.md) | Settings, prompts, tests, troubleshooting |
| [Commands](docs/commands.md) | Every command and its options |
| [Developer guide](docs/DEVELOPERS.md) | Code layout, new commands, providers and templates |
| [Workflows](.github/workflows/README.md) | What CI checks, and the retired Azure deployment |
| [Azure Terraform](terraform/azure/README.md) | The retired cloud setup, kept as an example |

Other files in `docs/` are older plans and notes. Some describe features that were never finished.

## Status and known limits

The code is maintained and CI passes (28 December 2026). This repository does not offer a hosted bot to invite.

- **Azure is retired.** The subscription is gone and the deploy no longer starts on a push since 16 May 2026. A manual run stops at its first check, because the repository has no Dockerfile. CI still checks that the Terraform code is valid.
- **Some older games are missing.** Before a fix in December 2026, a finished game was added to a player's totals, but the game itself was not saved. `/stats` and `/history` cannot show those games.
- **Three score screens do not work.** `/leaderboard` and `/analytics` always say there is no data, and `/quiz scores` ends in an error. Use `/stats` and `/history`.
- **Saved preferences are not used.** `/preferences set` stores them, but `/quiz` and `/trivia` do not read them.
- **No test in CI uses PostgreSQL.** Saving a finished game is tested on SQLite instead. The [database scripts](docs/setup.md#tests) must be run by hand.
- **Custom quizzes are not finished.** `/create_quiz`, `/my_quizzes` and `/quiz_info` call database functions that do not exist yet.

## License

MIT
