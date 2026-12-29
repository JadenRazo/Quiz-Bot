# Setup

The short version is in the [README](../README.md#run-it-yourself). This page has the details.

## What you need

- Python 3.11 or newer
- PostgreSQL 12 or newer
- A Discord bot token
- At least one API key: OpenAI, Anthropic or Google AI
- tmux, only if you use `start_quiz_bot.sh`

In the Discord Developer Portal, turn on the **Message Content** and **Server Members** intents for the bot. Without them it falls back to basic functions, and typed answers and `!` commands do not work.

## Install

```bash
git clone https://github.com/JadenRazo/Quiz-Bot
cd Quiz-Bot
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Database

```bash
createdb quizbot
```

The bot creates the basic tables when it starts. [`db/schema.sql`](../db/schema.sql) is a larger schema that also has tables for features that are not finished. Without a working database the bot still starts, but it keeps no scores.

## Settings

Copy the example and fill it in:

```bash
cp env.example .env
```

Never commit `.env`.

| Variable | Needed | Meaning |
| --- | --- | --- |
| `DISCORD_TOKEN` | yes | Token of your Discord bot |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_AI_API_KEY` | one of them | Leave the others blank |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | for scores | Database connection |
| `POSTGRES_USE_SSL` | no | `true` for an encrypted connection |
| `OWNER_ID` | for owner commands | Your Discord user ID |
| `COMMAND_PREFIX` | no | Prefix for text commands, `!` by default |
| `DEFAULT_LLM_PROVIDER` | no | `openai` (default), `anthropic` or `google` |
| `OPENAI_MODEL`, `ANTHROPIC_MODEL`, `GOOGLE_MODEL` | no | Model for each provider. The defaults are in `config.py` |
| `OPENAI_MAX_TOKENS`, `ANTHROPIC_MAX_TOKENS`, `GOOGLE_MAX_TOKENS` | no | Longest reply, 16000 by default. Older models may need less |
| `LLM_REQUEST_TIMEOUT` | no | Seconds to wait for one reply, 300 by default. Raise it if large quizzes time out |

`env.example` also lists `BOT_PREFIX` and three `QUIZ_DEFAULT_*` values. The code does not read them.

## Your own prompts

The bot has a built-in prompt, so this step is optional. To use your own, copy the examples and edit them:

```bash
cp prompts/standard.prompt.example prompts/standard.prompt
```

There are examples for `standard`, `educational`, `trivia`, `challenge` and `true_false`. The [prompt guide](../prompts/README.md) explains the format. Keep the tags such as `<QUESTION>` and `<CORRECT>`, because the bot reads the reply by them.

## Start the bot

```bash
source .venv/bin/activate
python main.py
```

`start_quiz_bot.sh` runs the bot in a tmux session instead. It expects the project in `/quiz_bot` and the virtual environment in `bot-env`. Change both at the top of the script if yours are different.

## Slash commands

The bot registers its slash commands each time it starts. To register them without starting the bot:

```bash
python scripts/utilities/sync_commands.py                         # everywhere, can take up to an hour
python scripts/utilities/sync_commands.py --guild YOUR_GUILD_ID   # one server, at once
```

## Tests

The tests that CI runs need no API key and no database:

```bash
pip install -r requirements-ci.txt
python -m pytest tests/
```

These scripts are run by hand and use the database from your `.env`. Point them at a test database:

```bash
python tests/test_database_setup.py
python tests/run_multi_guild_tests.py
python tests/run_tests.py                             # both of the above
python tests/run_comprehensive_tests.py
python tests/performance/run_performance_tests.py
```

[tests/README.md](../tests/README.md) explains them.

## Common problems

| Problem | What to check |
| --- | --- |
| The bot cannot reach the database | PostgreSQL is running, and host, user and password in `.env` are right |
| Commands do not show in Discord | Wait up to an hour, or register them for one server with `--guild` |
| `ModuleNotFoundError` | The virtual environment is active and the requirements are installed |
| No questions are made | The API key, the limits of your provider account, and the network |
| Typed answers are ignored | The Message Content intent is on in the Developer Portal |
| A command module does not load | It inherits from `BaseCog` and has `setup()` and `setup_with_context()`. See the [developer guide](DEVELOPERS.md#cog-loading) |

Two scripts help to find the cause:

```bash
python scripts/check_bot_health.py
python scripts/check_data_consistency.py --check-only
```

Do not add `--fix-issues` if the bot ran before December 2026. It replaces a player's totals with the sum of the saved games, and games from before that date may not have been saved.
