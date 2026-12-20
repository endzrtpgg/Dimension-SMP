# Dimension SMP Bot

A Discord bot built with Python, discord.py and SQLite. All bot commands are slash commands.

## Included in this first version

- Green-themed embeds: `/embed`
- Automatic join role: `/autorole`
- Reaction roles: `/reactionrole`
- OK counter: `/okchannel`, `/oktop`
- Basic counting game: `/countchannel`, `/count`, `/counttop`

The OK counter follows the core behavior in the referenced OK counter project: exact `ok` messages are counted in a configured channel, and the same member cannot count twice in a row.

The counting game currently supports consecutive integer counting, prevents the same member from counting twice in a row, resets the run after an incorrect number, and tracks a basic leaderboard. This is an initial implementation, not a complete reproduction of every feature of the public Counting bot (for example saves, multiple game modes, or global leaderboards are not implemented yet).

## Run locally

1. Install Python 3.10 or newer.
2. Install dependencies: `pip install -r requirements.txt`
3. Copy `.env.example` to a file named `.env`.
4. Put your Discord bot token in `.env` as `DISCORD_TOKEN=...`.
5. Start the bot: `python bot.py`

Never commit your real `.env` file or share your bot token.

## Discord Developer Portal

Enable **Server Members Intent** and **Message Content Intent**. The bot needs permission to view channels, read message history, send messages, embed links, add reactions, and manage roles. Keep the bot's role above the roles it must assign.

## First setup in Discord

Use `/autorole` to set the join role, `/okchannel` to choose the OK channel, and `/countchannel` to choose the counting channel. Admin setup commands require **Manage Server**.

SQLite data is stored in `dimension_smp.db`. Keep that file on persistent storage when hosting the bot so settings and scores survive restarts.
