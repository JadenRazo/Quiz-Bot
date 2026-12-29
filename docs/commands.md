# Commands

Slash commands work after the bot has started once in your server. Most of them also work as text commands with the prefix `!`, for example `!quiz stop`.

## Quiz

One player starts, everybody in the channel can answer. The first right answer wins the question.

| Command | What it does |
| --- | --- |
| `/quiz start` | Starts a quiz in this channel |
| `/quiz stop` | Stops it. Only the player who started it, or someone who can manage messages |
| `/quiz providers` | Lists the model providers |
| `/quiz templates` | Lists the templates |
| `/quiz topics` | Suggests topics |
| `/quiz scores` | Does not work yet. Use `/stats` |

Options of `/quiz start`:

| Option | Values | Default |
| --- | --- | --- |
| `topic` | any text | required |
| `question_count` | 1 to 20 | 5 |
| `difficulty` | `easy`, `medium`, `hard` | `medium` |
| `question_type` | `multiple_choice`, `true_false`, `short_answer` | `multiple_choice` |
| `provider` | `openai`, `anthropic`, `google` | `DEFAULT_LLM_PROVIDER` |
| `category` | for example `science` | `general` |
| `template` | `standard`, `educational`, `challenge`, `trivia`, `true_false` | `standard` |
| `is_private` | questions and answers by direct message | off |

Each question is open for 60 seconds. You can start one quiz a minute.

## Trivia

Everybody answers every question once, by message.

| Command | What it does |
| --- | --- |
| `/trivia start` | Starts a trivia game in this channel |
| `/trivia stop` | Stops it. Only the host, or someone who can manage channels |
| `/trivia leaderboard` | Shows the standing of the running game |

`/trivia start` takes `topic`, `difficulty`, `provider`, `category` and `template` as above. Its provider is `openai` and its template `trivia` unless you choose others. It also takes:

| Option | Values | Default |
| --- | --- | --- |
| `question_count` | 1 to 5 | 5 |
| `timeout` | 5 to 120 seconds for each question | 30 |
| `single_answer_mode` | the first right answer ends the question | off |
| `is_private` | questions and answers by direct message | off |

You can start one game every 90 seconds.

**Points:** 10, times 1, 2 or 3 for easy, medium or hard, times a speed factor between 1 and 0.5.

## Scores

| Command | What it does |
| --- | --- |
| `/stats` | Your statistics, or those of another member |
| `/leaderboard` | Best players in this server, or in all servers. Does not work yet: it is always empty |
| `/history` | Your last quizzes |
| `/analytics` | Use of the bot in this server. Does not work yet: it always says there is no data |

## Help and settings

| Command | What it does |
| --- | --- |
| `/help` | Explains the commands |
| `/faq`, `/search` | Common questions, and a search in them |
| `/welcome` | Shows the welcome message again |
| `/preferences set`, `/preferences reset` | Saves or clears your preferences. Quizzes do not use them yet |
| `/version current`, `/version info`, `/version list` | Version of the bot |
| `/create_quiz`, `/my_quizzes`, `/quiz_info` | Custom quizzes. Not finished, they end with an error |

## For admins

These are text commands only. You must own the server, have the Administrator permission, or have a role named `Admin` or `Moderator`.

| Command | What it does |
| --- | --- |
| `!status` | State of the bot |
| `!dbstats` | State of the database |
| `!features` | Lists the feature flags |
| `!feature_enable <name>`, `!feature_disable <name>` | Changes a feature flag for this server |

## For the bot owner

These need `OWNER_ID` in the settings. The text commands also need the admin check above.

| Command | What it does |
| --- | --- |
| `!sync` | Registers the slash commands again |
| `!reload <module>` | Loads one command module again |
| `!broadcast <message>` | Sends a message to all servers |
| `!say <channel_id> <message>` | Posts a message in one channel |
| `!shutdown` | Stops the bot |
| `/active_servers` | Lists the servers the bot is in. Here the owner is the owner of the Discord application |
| `/version change`, `/version changelog`, `/version set` | Edits the version entries |
