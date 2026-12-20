import os
import re
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from database import DB, get_setting, set_setting

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN fehlt. Lege lokal eine .env-Datei an.")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True

class DimensionBot(commands.Bot):
    async def setup_hook(self):
        await self.tree.sync()

bot = DimensionBot(command_prefix=commands.when_mentioned, intents=intents)

GREEN = discord.Color.from_rgb(46, 204, 113)


def make_embed(title: str, description: str = ""):
    return discord.Embed(title=title, description=description, color=GREEN)


async def admin_only(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not interaction.user.guild_permissions.manage_guild:
        await interaction.response.send_message(
            "❌ Dafür brauchst du die Berechtigung **Server verwalten**.",
            ephemeral=True
        )
        return False
    return True


@bot.event
async def on_ready():
    print(f"Dimension SMP online als {bot.user}")


# Auto Role
@bot.event
async def on_member_join(member: discord.Member):
    raw_role = get_setting(member.guild.id, "autorole")
    if raw_role:
        role = member.guild.get_role(int(raw_role))
        if role and role < member.guild.me.top_role:
            try:
                await member.add_roles(role, reason="Dimension SMP Auto Role")
            except discord.Forbidden:
                print("Auto Role fehlgeschlagen: Rollenrechte oder Rollenhierarchie prüfen.")


@bot.tree.command(name="autorole", description="Legt die automatische Beitrittsrolle fest.")
@app_commands.describe(role="Rolle, die neue Mitglieder automatisch erhalten")
async def autorole(interaction: discord.Interaction, role: discord.Role):
    if not await admin_only(interaction):
        return
    if role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            "❌ Meine Bot-Rolle muss über der ausgewählten Rolle stehen.", ephemeral=True
        )
    set_setting(interaction.guild_id, "autorole", role.id)
    await interaction.response.send_message(f"✅ Auto Role gesetzt: {role.mention}", ephemeral=True)


# Custom embeds
@bot.tree.command(name="embed", description="Erstellt ein Dimension-SMP Embed.")
@app_commands.describe(titel="Überschrift", text="Text des Embeds", channel="Ziel-Channel (optional)")
async def embed_cmd(
    interaction: discord.Interaction,
    titel: str,
    text: str,
    channel: discord.TextChannel | None = None
):
    if not await admin_only(interaction):
        return
    target = channel or interaction.channel
    card = make_embed(f"✦ {titel}", text)
    card.set_footer(text="DIMENSION SMP")
    await target.send(embed=card)
    await interaction.response.send_message(f"✅ Embed in {target.mention} gesendet.", ephemeral=True)


# Reaction Roles: command posts the message and binds the selected emoji to role
@bot.tree.command(name="reactionrole", description="Erstellt eine Reaction-Role-Nachricht.")
@app_commands.describe(text="Text über den Reaktionen", emoji="Emoji für die Rolle", role="Zu vergebende Rolle")
async def reactionrole(
    interaction: discord.Interaction,
    text: str,
    emoji: str,
    role: discord.Role
):
    if not await admin_only(interaction):
        return
    if role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            "❌ Meine Bot-Rolle muss über der ausgewählten Rolle stehen.", ephemeral=True
        )
    card = make_embed("🎭 Rollen-Auswahl", text + f"\n\n{emoji}  {role.mention}")
    message = await interaction.channel.send(embed=card)
    try:
        await message.add_reaction(emoji)
    except (discord.HTTPException, discord.InvalidArgument):
        await message.delete()
        return await interaction.response.send_message("❌ Dieses Emoji kann ich nicht verwenden.", ephemeral=True)
    DB.execute(
        "INSERT OR REPLACE INTO reaction_roles(guild_id, channel_id, message_id, emoji, role_id) VALUES(?,?,?,?,?)",
        (interaction.guild_id, interaction.channel_id, message.id, emoji, role.id)
    )
    DB.commit()
    await interaction.response.send_message("✅ Reaction Role erstellt.", ephemeral=True)


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if payload.guild_id is None or payload.member is None or payload.member.bot:
        return
    row = DB.execute(
        "SELECT role_id FROM reaction_roles WHERE message_id=? AND emoji=?",
        (payload.message_id, str(payload.emoji))
    ).fetchone()
    if not row:
        return
    guild = bot.get_guild(payload.guild_id)
    role = guild.get_role(row[0]) if guild else None
    if role:
        try:
            await payload.member.add_roles(role, reason="Reaction Role")
        except discord.Forbidden:
            pass


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    if payload.guild_id is None:
        return
    row = DB.execute(
        "SELECT role_id FROM reaction_roles WHERE message_id=? AND emoji=?",
        (payload.message_id, str(payload.emoji))
    ).fetchone()
    if not row:
        return
    guild = bot.get_guild(payload.guild_id)
    member = guild.get_member(payload.user_id) if guild else None
    role = guild.get_role(row[0]) if guild else None
    if member and role and not member.bot:
        try:
            await member.remove_roles(role, reason="Reaction Role entfernt")
        except discord.Forbidden:
            pass


# OK counter, based on the supplied OK-bot repository's core rules
@bot.tree.command(name="okchannel", description="Legt den Channel für OK-Zählungen fest.")
@app_commands.describe(channel="Channel, in dem OK gezählt wird")
async def okchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await admin_only(interaction):
        return
    set_setting(interaction.guild_id, "ok_channel", channel.id)
    await interaction.response.send_message(f"✅ OK-Channel: {channel.mention}", ephemeral=True)


@bot.tree.command(name="oktop", description="Zeigt die OK-Bestenliste.")
async def oktop(interaction: discord.Interaction):
    rows = DB.execute(
        "SELECT user_id, username, count FROM ok_scores WHERE guild_id=? ORDER BY count DESC LIMIT 10",
        (interaction.guild_id,)
    ).fetchall()
    lines = [f"**{i}.** <@{uid}> — **{count:,} OKs**" for i, (uid, name, count) in enumerate(rows, 1)]
    await interaction.response.send_message(embed=make_embed("👌 OK Bestenliste", "\n".join(lines) or "Noch keine OKs."))


# Counting game
@bot.tree.command(name="countchannel", description="Legt den Counting-Channel fest und startet bei 0.")
@app_commands.describe(channel="Channel für das Zahlen-Spiel")
async def countchannel(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await admin_only(interaction):
        return
    DB.execute("""
        INSERT INTO count_state(guild_id, channel_id, current_number, last_user_id)
        VALUES(?,?,0,NULL)
        ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id,
        current_number=0, last_user_id=NULL
    """, (interaction.guild_id, channel.id))
    DB.commit()
    await interaction.response.send_message(f"✅ Counting läuft in {channel.mention}. Startet mit **1**.", ephemeral=True)


@bot.tree.command(name="count", description="Zeigt den aktuellen Counting-Stand.")
async def count_status(interaction: discord.Interaction):
    row = DB.execute(
        "SELECT current_number, channel_id FROM count_state WHERE guild_id=?",
        (interaction.guild_id,)
    ).fetchone()
    if not row:
        return await interaction.response.send_message("Counting ist noch nicht eingerichtet.", ephemeral=True)
    await interaction.response.send_message(
        embed=make_embed("🔢 Counting", f"Aktueller Stand: **{row[0]}**\nChannel: <#{row[1]}>")
    )


@bot.tree.command(name="counttop", description="Zeigt die Counting-Bestenliste.")
async def counttop(interaction: discord.Interaction):
    rows = DB.execute(
        "SELECT user_id, current_score FROM count_scores WHERE guild_id=? ORDER BY current_score DESC LIMIT 10",
        (interaction.guild_id,)
    ).fetchall()
    lines = [f"**{i}.** <@{uid}> — **{score}**" for i, (uid, score) in enumerate(rows, 1)]
    await interaction.response.send_message(embed=make_embed("🏆 Counting Bestenliste", "\n".join(lines) or "Noch keine Punkte."))


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    # OK Counter: only exact "ok", and no two consecutive OKs by the same person
    ok_channel = get_setting(message.guild.id, "ok_channel")
    if ok_channel and message.channel.id == int(ok_channel) and message.content.strip().casefold() == "ok":
        last = DB.execute(
            "SELECT user_id FROM ok_last_user WHERE guild_id=?", (message.guild.id,)
        ).fetchone()
        if last and last[0] == message.author.id:
            try:
                await message.add_reaction("❌")
            except discord.HTTPException:
                pass
        else:
            DB.execute("""
                INSERT INTO ok_scores(guild_id,user_id,username,count) VALUES(?,?,?,1)
                ON CONFLICT(guild_id,user_id) DO UPDATE SET username=excluded.username,count=count+1
            """, (message.guild.id, message.author.id, message.author.display_name))
            DB.execute("""
                INSERT INTO ok_last_user(guild_id,user_id) VALUES(?,?)
                ON CONFLICT(guild_id) DO UPDATE SET user_id=excluded.user_id
            """, (message.guild.id, message.author.id))
            DB.commit()
            try:
                await message.add_reaction("👌")
            except discord.HTTPException:
                pass

    # Counting: valid next integer, different person each turn
    state = DB.execute(
        "SELECT channel_id,current_number,last_user_id FROM count_state WHERE guild_id=?",
        (message.guild.id,)
    ).fetchone()
    if not state or message.channel.id != state[0]:
        return
    content = message.content.strip()
    if not re.fullmatch(r"\d+", content):
        return
    number = int(content)
    expected = state[1] + 1
    if number == expected and message.author.id != state[2]:
        DB.execute(
            "UPDATE count_state SET current_number=?,last_user_id=? WHERE guild_id=?",
            (number, message.author.id, message.guild.id)
        )
        DB.execute("""
            INSERT INTO count_scores(guild_id,user_id,username,current_score,high_score,total_score)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(guild_id,user_id) DO UPDATE SET
                username=excluded.username,
                current_score=count_scores.current_score+1,
                high_score=MAX(count_scores.high_score,count_scores.current_score+1),
                total_score=count_scores.total_score+1
        """, (message.guild.id, message.author.id, message.author.display_name, 1, 1, 1))
        DB.commit()
        try:
            await message.add_reaction("✅")
        except discord.HTTPException:
            pass
    else:
        DB.execute(
            "UPDATE count_state SET current_number=0,last_user_id=NULL WHERE guild_id=?",
            (message.guild.id,)
        )
        DB.execute(
            "UPDATE count_scores SET current_score=0 WHERE guild_id=?",
            (message.guild.id,)
        )
        DB.commit()
        try:
            await message.add_reaction("❌")
        except discord.HTTPException:
            pass


bot.run(TOKEN)
