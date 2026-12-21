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
    raise RuntimeError("DISCORD_TOKEN fehlt. Lege ihn bei deinem Hoster als Umgebungsvariable an.")

intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class DimensionBot(commands.Bot):
    async def setup_hook(self):
        self.add_view(TicketPanelView())
        self.add_view(TicketCloseView())
        await self.tree.sync()


bot = DimensionBot(command_prefix=commands.when_mentioned, intents=intents)

GREEN = discord.Color.from_rgb(46, 204, 113)


def make_embed(title: str, description: str = ""):
    return discord.Embed(title=title, description=description, color=GREEN)


def valid_http_url(value: str | None) -> bool:
    return value is None or value.startswith(("https://", "http://"))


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
    print(f"Wrath SMP online als {bot.user}")


# Ticket system: private tickets, close/delete controls and multiple staff roles.
TICKET_TYPES = {
    "support": ("Allgemeiner Support", "🛟"),
    "partner": ("Partnerschaft", "🤝"),
    "application": ("Bewerbung", "📝"),
    "other": ("Etwas anderes", "💬"),
}


def get_ticket_staff_role_ids(guild_id: int) -> list[int]:
    raw = get_setting(guild_id, "ticket_staff_roles")
    if raw:
        result = []
        for value in raw.split(","):
            try:
                result.append(int(value))
            except ValueError:
                continue
        return result

    # Migrate the original single-role setting automatically.
    old_role = get_setting(guild_id, "ticket_staff_role")
    if old_role:
        try:
            return [int(old_role)]
        except ValueError:
            pass
    return []


def set_ticket_staff_role_ids(guild_id: int, role_ids: list[int]):
    set_setting(guild_id, "ticket_staff_roles", ",".join(str(role_id) for role_id in dict.fromkeys(role_ids)))


def is_ticket_staff(member: discord.Member, guild_id: int) -> bool:
    if member.guild_permissions.manage_channels or member.guild_permissions.administrator:
        return True
    allowed = set(get_ticket_staff_role_ids(guild_id))
    return any(role.id in allowed for role in member.roles)


class TicketClosedView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Ticket löschen",
        style=discord.ButtonStyle.danger,
        emoji="🗑️",
        custom_id="dimension_smp:ticket_delete"
    )
    async def delete_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not channel.topic or "ticket-owner=" not in channel.topic:
            return await interaction.response.send_message("❌ Das ist kein erkanntes Ticket.", ephemeral=True)
        if not isinstance(interaction.user, discord.Member) or not is_ticket_staff(interaction.user, interaction.guild_id):
            return await interaction.response.send_message(
                "❌ Nur das eingetragene Team oder Personen mit **Channels verwalten** dürfen Tickets löschen.",
                ephemeral=True
            )
        await interaction.response.send_message("🗑️ Ticket wird gelöscht …", ephemeral=True)
        await channel.delete(reason=f"Ticket gelöscht von {interaction.user}")


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Ticket schließen",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="dimension_smp:ticket_close"
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or not channel.topic or "ticket-owner=" not in channel.topic:
            return await interaction.response.send_message("❌ Das ist kein erkanntes Ticket.", ephemeral=True)

        try:
            owner_id = int(channel.topic.split("ticket-owner=", 1)[1].split()[0])
        except (ValueError, IndexError):
            return await interaction.response.send_message("❌ Ticket-Besitzer konnte nicht erkannt werden.", ephemeral=True)

        if interaction.user.id != owner_id and (
            not isinstance(interaction.user, discord.Member) or not is_ticket_staff(interaction.user, interaction.guild_id)
        ):
            return await interaction.response.send_message(
                "❌ Nur der Ticket-Ersteller oder das Team darf dieses Ticket schließen.",
                ephemeral=True
            )

        owner = interaction.guild.get_member(owner_id)
        if owner:
            await channel.set_permissions(
                owner,
                view_channel=True,
                send_messages=False,
                read_message_history=True,
                reason="Ticket geschlossen"
            )

        # Mark the topic so a new ticket can be opened in this category.
        topic = channel.topic or ""
        if "ticket-status=closed" not in topic:
            await channel.edit(
                topic=(topic + " | ticket-status=closed")[:1024],
                reason="Ticket als geschlossen markieren"
            )

        # Replace the original button message instead of sending duplicate close notices.
        await interaction.response.edit_message(
            content="🔒 **Dieses Ticket wurde geschlossen.** Das Team kann es jetzt löschen.",
            view=TicketClosedView()
        )


class TicketTypeSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label=label, value=value, emoji=emoji, description=f"Ticket: {label}")
            for value, (label, emoji) in TICKET_TYPES.items()
        ]
        super().__init__(
            placeholder="Wähle aus, wofür du ein Ticket erstellen möchtest …",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="dimension_smp:ticket_type"
        )

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("❌ Das geht nur auf einem Server.", ephemeral=True)

        key = self.values[0]
        label, emoji = TICKET_TYPES[key]

        # Only prevent a second OPEN ticket in the same category.
        # Tickets in other categories, and previously closed tickets, are allowed.
        existing = None
        for channel in guild.text_channels:
            topic = channel.topic or ""
            if f"ticket-owner={interaction.user.id}" not in topic or f"| {label} |" not in topic:
                continue
            owner_overwrite = channel.overwrites_for(interaction.user)
            is_closed = owner_overwrite.send_messages is False or "ticket-status=closed" in topic
            if not is_closed:
                existing = channel
                break

        if existing:
            return await interaction.response.send_message(
                f"Du hast in **{label}** bereits ein offenes Ticket: {existing.mention}",
                ephemeral=True
            )
        safe_name = re.sub(r"[^a-z0-9-]", "-", interaction.user.name.lower()).strip("-")[:18] or "mitglied"
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, attach_files=True
            ),
        }
        if guild.me:
            overwrites[guild.me] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True, manage_channels=True
            )

        staff_role_ids = get_ticket_staff_role_ids(guild.id)
        staff_roles = []
        for role_id in staff_role_ids:
            role = guild.get_role(role_id)
            if role:
                staff_roles.append(role)
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, read_message_history=True
                )

        try:
            channel = await guild.create_text_channel(
                name=f"ticket-{safe_name}",
                topic=f"Wrath SMP | {label} | ticket-owner={interaction.user.id}",
                overwrites=overwrites,
                category=interaction.channel.category if isinstance(interaction.channel, discord.TextChannel) else None,
                reason=f"Ticket von {interaction.user} ({label})"
            )
        except discord.Forbidden:
            return await interaction.response.send_message(
                "❌ Ich darf keine Ticket-Channels erstellen. Gib mir **Channels verwalten**.",
                ephemeral=True
            )
        except discord.HTTPException:
            return await interaction.response.send_message(
                "❌ Der Ticket-Channel konnte nicht erstellt werden. Bitte versuche es erneut.",
                ephemeral=True
            )

        ticket_embed = discord.Embed(
            title=f"{emoji} {label}",
            description=(
                f"Hallo {interaction.user.mention}!\n"
                "Beschreibe dein Anliegen bitte hier. Ein Teammitglied wird sich darum kümmern."
            ),
            color=discord.Color.from_rgb(145, 70, 255)
        )
        staff_mentions = " ".join(role.mention for role in staff_roles)
        await channel.send(
            content=interaction.user.mention + (f" {staff_mentions}" if staff_mentions else ""),
            embed=ticket_embed,
            view=TicketCloseView(),
            allowed_mentions=discord.AllowedMentions(users=True, roles=True)
        )
        await interaction.response.send_message(
            f"✅ Dein Ticket wurde erstellt: {channel.mention}", ephemeral=True
        )


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketTypeSelect())


@bot.tree.command(name="ticketsetup", description="Sendet das Ticket-Panel mit vier Ticket-Kategorien.")
@app_commands.describe(staff_rolle="Optionale erste Teamrolle, die Tickets sehen und beantworten darf.")
async def ticketsetup(interaction: discord.Interaction, staff_rolle: discord.Role | None = None):
    if not await admin_only(interaction):
        return
    if staff_rolle:
        set_ticket_staff_role_ids(interaction.guild_id, [staff_rolle.id])

    panel = discord.Embed(
        title="🎫 WRATH SMP | TICKETS",
        description=(
            "Du brauchst Hilfe oder möchtest etwas mit dem Team klären?\n"
            "Wähle unten den passenden Bereich aus, um ein privates Ticket zu erstellen.\n\n"
            "🛟 **Allgemeiner Support**\n"
            "🤝 **Partnerschaft**\n"
            "📝 **Bewerbung**\n"
            "💬 **Etwas anderes**"
        ),
        color=discord.Color.from_rgb(145, 70, 255)
    )
    panel.set_footer(text="WRATH SMP • Support")
    await interaction.channel.send(embed=panel, view=TicketPanelView())
    await interaction.response.send_message("✅ Ticket-Panel wurde gesendet.", ephemeral=True)


@bot.tree.command(name="ticketadminadd", description="Fügt bis zu fünf Supporter-Rollen gleichzeitig hinzu.")
@app_commands.describe(
    rolle1="Erste Supporter-Rolle",
    rolle2="Zweite Supporter-Rolle (optional)",
    rolle3="Dritte Supporter-Rolle (optional)",
    rolle4="Vierte Supporter-Rolle (optional)",
    rolle5="Fünfte Supporter-Rolle (optional)"
)
async def ticketadminadd(
    interaction: discord.Interaction,
    rolle1: discord.Role,
    rolle2: discord.Role | None = None,
    rolle3: discord.Role | None = None,
    rolle4: discord.Role | None = None,
    rolle5: discord.Role | None = None
):
    if not await admin_only(interaction):
        return

    selected_roles = [role for role in (rolle1, rolle2, rolle3, rolle4, rolle5) if role is not None]
    role_ids = get_ticket_staff_role_ids(interaction.guild_id)
    added_roles = []
    already_added = []

    for role in selected_roles:
        if role.id in role_ids:
            already_added.append(role)
            continue
        role_ids.append(role.id)
        added_roles.append(role)

    set_ticket_staff_role_ids(interaction.guild_id, role_ids)

    updated_channels = 0
    for channel in interaction.guild.text_channels:
        if channel.topic and "ticket-owner=" in channel.topic:
            for role in added_roles:
                await channel.set_permissions(
                    role,
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    reason="Ticket-Supporterrolle hinzugefügt"
                )
            if added_roles:
                updated_channels += 1

    lines = []
    if added_roles:
        lines.append("✅ **Hinzugefügt:** " + ", ".join(role.mention for role in added_roles))
        lines.append(f"Diese Rollen sehen neue Tickets und {updated_channels} bereits offene Tickets.")
    if already_added:
        lines.append("ℹ️ **War bereits eingetragen:** " + ", ".join(role.mention for role in already_added))

    await interaction.response.send_message(
        "\n".join(lines) or "Es wurden keine Rollen ausgewählt.",
        allowed_mentions=discord.AllowedMentions.none()
    )


@bot.tree.command(name="ticketadminremove", description="Entfernt eine Teamrolle aus dem Ticket-System.")
@app_commands.describe(rolle="Teamrolle, deren Ticket-Zugriff entfernt werden soll.")
async def ticketadminremove(interaction: discord.Interaction, rolle: discord.Role):
    if not await admin_only(interaction):
        return
    role_ids = [role_id for role_id in get_ticket_staff_role_ids(interaction.guild_id) if role_id != rolle.id]
    set_ticket_staff_role_ids(interaction.guild_id, role_ids)
    updated = 0
    for channel in interaction.guild.text_channels:
        if channel.topic and "ticket-owner=" in channel.topic:
            await channel.set_permissions(
                rolle,
                overwrite=None,
                reason="Ticket-Teamrolle entfernt"
            )
            updated += 1
    await interaction.response.send_message(
        f"✅ {rolle.mention} wurde aus dem Ticket-Team und aus {updated} offenen Tickets entfernt.",
        allowed_mentions=discord.AllowedMentions(roles=False)
    )


@bot.tree.command(name="ticketadminlist", description="Zeigt alle Rollen mit Ticket-Zugriff.")
async def ticketadminlist(interaction: discord.Interaction):
    if not await admin_only(interaction):
        return
    roles = [
        interaction.guild.get_role(role_id)
        for role_id in get_ticket_staff_role_ids(interaction.guild_id)
    ]
    roles = [role for role in roles if role]
    description = "\n".join(role.mention for role in roles) or "Noch keine Teamrollen eingetragen."
    panel = discord.Embed(
        title="🛡️ Ticket-Team",
        description=description,
        color=discord.Color.from_rgb(145, 70, 255)
    )
    await interaction.response.send_message(embed=panel, ephemeral=True)


# Auto Role
@bot.event
async def on_member_join(member: discord.Member):
    raw_role = get_setting(member.guild.id, "autorole")
    if raw_role:
        role = member.guild.get_role(int(raw_role))
        if role and member.guild.me and role < member.guild.me.top_role:
            try:
                await member.add_roles(role, reason="Wrath SMP Auto Role")
            except discord.Forbidden:
                print("Auto Role fehlgeschlagen: Rollenrechte oder Rollenhierarchie prüfen.")


@bot.tree.command(name="autorole", description="Legt die automatische Beitrittsrolle fest.")
@app_commands.describe(role="Rolle, die neue Mitglieder automatisch erhalten")
async def autorole(interaction: discord.Interaction, role: discord.Role):
    if not await admin_only(interaction):
        return
    if not interaction.guild.me or role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            "❌ Meine Bot-Rolle muss über der ausgewählten Rolle stehen.", ephemeral=True
        )
    set_setting(interaction.guild_id, "autorole", role.id)
    await interaction.response.send_message(f"✅ Auto Role gesetzt: {role.mention}", ephemeral=True)


# Embed builder: Discord Markdown, accent color, images, footer logo and optional pings.
@bot.tree.command(name="embed", description="Erstellt ein frei gestaltbares Dimension-SMP Embed.")
@app_commands.describe(
    titel="Überschrift des Embeds (Markdown wird unterstützt)",
    beschreibung="Embed-Text mit Discord-Markdown wie fett, Spoiler und Überschriften.",
    farbe="Farbe des linken Embed-Streifens als Hex-Code, z. B. #8A2BE2",
    autor="Name über dem Embed",
    autor_icon_url="Kleines Bild neben dem Autor (URL)",
    footer="Text ganz unten im Embed",
    footer_logo_url="Kleines Logo neben dem Footer-Text (URL)",
    bild_url="Großes Bild im unteren Bereich des Embeds (URL)",
    thumbnail_url="Kleines Bild oben rechts (URL)",
    link="URL, auf die der Embed-Titel verweisen soll",
    felder="Ein Feld pro Zeile: Name | Inhalt. Markdown ist in den Inhalten möglich.",
    ping_text="Optionale Nachricht außerhalb des Embeds; hier funktionieren @everyone, @here und Rollen-Pings."
)
async def embed_cmd(
    interaction: discord.Interaction,
    titel: str,
    beschreibung: str = "",
    farbe: str = "#2ECC71",
    autor: str | None = None,
    autor_icon_url: str | None = None,
    footer: str | None = "WRATH SMP",
    footer_logo_url: str | None = None,
    bild_url: str | None = None,
    thumbnail_url: str | None = None,
    link: str | None = None,
    felder: str | None = None,
    ping_text: str | None = None
):
    if not await admin_only(interaction):
        return

    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", farbe):
        return await interaction.response.send_message(
            "❌ Ungültige Farbe. Bitte nutze einen Hex-Code wie **#8A2BE2**.",
            ephemeral=True
        )

    for candidate in (autor_icon_url, footer_logo_url, bild_url, thumbnail_url, link):
        if not valid_http_url(candidate):
            return await interaction.response.send_message(
                "❌ Bild- und Link-Adressen müssen mit http:// oder https:// beginnen.",
                ephemeral=True
            )

    if ping_text and len(ping_text) > 2000:
        return await interaction.response.send_message(
            "❌ Der Ping-Text darf höchstens 2000 Zeichen lang sein.",
            ephemeral=True
        )

    color_value = int(farbe.removeprefix("#"), 16)
    card = discord.Embed(
        title=titel[:256],
        description=beschreibung[:4096] if beschreibung else None,
        color=discord.Color(color_value),
        url=link
    )

    if autor:
        card.set_author(name=autor[:256], icon_url=autor_icon_url)
    if footer or footer_logo_url:
        card.set_footer(text=(footer or "")[:2048], icon_url=footer_logo_url)
    if bild_url:
        card.set_image(url=bild_url)
    if thumbnail_url:
        card.set_thumbnail(url=thumbnail_url)

    if felder:
        parsed_fields = []
        for line in felder.splitlines():
            if not line.strip():
                continue
            if "|" not in line:
                return await interaction.response.send_message(
                    f"❌ Diese Feld-Zeile ist ungültig: `{line[:80]}`. Nutze **Name | Inhalt**.",
                    ephemeral=True
                )
            name, value = (part.strip() for part in line.split("|", 1))
            if not name or not value:
                return await interaction.response.send_message(
                    "❌ Jedes Feld braucht einen Namen und einen Inhalt.", ephemeral=True
                )
            parsed_fields.append((name, value))
        if len(parsed_fields) > 25:
            return await interaction.response.send_message(
                "❌ Ein Discord-Embed kann höchstens 25 Felder enthalten.", ephemeral=True
            )
        for name, value in parsed_fields:
            if len(name) > 256 or len(value) > 1024:
                return await interaction.response.send_message(
                    "❌ Feldnamen dürfen höchstens 256 und Feldinhalte höchstens 1024 Zeichen haben.",
                    ephemeral=True
                )
            card.add_field(name=name, value=value, inline=False)

    if len(card) > 6000:
        return await interaction.response.send_message(
            "❌ Das Embed ist zu lang. Discord erlaubt insgesamt höchstens 6000 Zeichen.",
            ephemeral=True
        )

    # Pings must be in the normal message content, not inside the embed.
    allowed = discord.AllowedMentions(everyone=True, users=True, roles=True)
    await interaction.channel.send(
        content=ping_text or None,
        embed=card,
        allowed_mentions=allowed
    )
    await interaction.response.send_message(
        f"✅ Dein Embed wurde in {interaction.channel.mention} gesendet.",
        ephemeral=True
    )


# Edit an existing embed message sent by this bot.
@bot.tree.command(name="embededit", description="Bearbeitet ein bereits gesendetes Wrath-SMP-Embed.")
@app_commands.describe(
    kanal="Textkanal, in dem sich die Embed-Nachricht befindet",
    nachrichten_id="ID der Nachricht, die bearbeitet werden soll",
    titel="Neue Überschrift",
    beschreibung="Neuer Embed-Text mit Discord-Markdown",
    farbe="Neue Farbe des linken Streifens, z. B. #9146FF",
    autor="Neuer Autorname (leer lassen, um keinen Autor anzuzeigen)",
    autor_icon_url="URL für das Autor-Icon",
    footer="Neuer Footer-Text",
    footer_logo_url="URL für das Footer-Logo",
    bild_url="URL für das große Bild",
    thumbnail_url="URL für das kleine Bild oben rechts",
    link="URL hinter dem Embed-Titel",
    felder="Ein Feld pro Zeile: Name | Inhalt",
    ping_text="Neue Nachricht außerhalb des Embeds; leer lassen, um den bisherigen Text beizubehalten"
)
async def embededit(
    interaction: discord.Interaction,
    kanal: discord.TextChannel,
    nachrichten_id: str,
    titel: str,
    beschreibung: str = "",
    farbe: str = "#9146FF",
    autor: str | None = None,
    autor_icon_url: str | None = None,
    footer: str | None = "WRATH SMP",
    footer_logo_url: str | None = None,
    bild_url: str | None = None,
    thumbnail_url: str | None = None,
    link: str | None = None,
    felder: str | None = None,
    ping_text: str | None = None
):
    if not await admin_only(interaction):
        return

    try:
        message_id = int(nachrichten_id)
    except ValueError:
        return await interaction.response.send_message(
            "❌ Die Nachrichten-ID muss eine gültige Zahl sein.", ephemeral=True
        )

    try:
        message = await kanal.fetch_message(message_id)
    except discord.NotFound:
        return await interaction.response.send_message(
            "❌ In diesem Kanal wurde keine Nachricht mit dieser ID gefunden.", ephemeral=True
        )
    except discord.Forbidden:
        return await interaction.response.send_message(
            "❌ Ich kann die Nachricht in diesem Kanal nicht lesen. Prüfe meine Kanalrechte.",
            ephemeral=True
        )
    except discord.HTTPException:
        return await interaction.response.send_message(
            "❌ Die Nachricht konnte gerade nicht geladen werden.", ephemeral=True
        )

    if message.author.id != bot.user.id:
        return await interaction.response.send_message(
            "❌ Ich kann nur Nachrichten bearbeiten, die **Wrath SMP selbst** gesendet hat.",
            ephemeral=True
        )
    if not message.embeds:
        return await interaction.response.send_message(
            "❌ Diese Nachricht enthält kein Embed.", ephemeral=True
        )

    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", farbe):
        return await interaction.response.send_message(
            "❌ Ungültige Farbe. Bitte nutze einen Hex-Code wie **#9146FF**.",
            ephemeral=True
        )

    for candidate in (autor_icon_url, footer_logo_url, bild_url, thumbnail_url, link):
        if not valid_http_url(candidate):
            return await interaction.response.send_message(
                "❌ Bild- und Link-Adressen müssen mit http:// oder https:// beginnen.",
                ephemeral=True
            )

    if ping_text is not None and len(ping_text) > 2000:
        return await interaction.response.send_message(
            "❌ Der Ping-Text darf höchstens 2000 Zeichen lang sein.", ephemeral=True
        )

    card = discord.Embed(
        title=titel[:256],
        description=beschreibung[:4096] if beschreibung else None,
        color=discord.Color(int(farbe.removeprefix("#"), 16)),
        url=link
    )
    if autor:
        card.set_author(name=autor[:256], icon_url=autor_icon_url)
    if footer or footer_logo_url:
        card.set_footer(text=(footer or "")[:2048], icon_url=footer_logo_url)
    if bild_url:
        card.set_image(url=bild_url)
    if thumbnail_url:
        card.set_thumbnail(url=thumbnail_url)

    if felder:
        parsed_fields = []
        for line in felder.splitlines():
            if not line.strip():
                continue
            if "|" not in line:
                return await interaction.response.send_message(
                    f"❌ Ungültige Feld-Zeile: `{line[:80]}`. Nutze **Name | Inhalt**.",
                    ephemeral=True
                )
            name, value = (part.strip() for part in line.split("|", 1))
            if not name or not value or len(name) > 256 or len(value) > 1024:
                return await interaction.response.send_message(
                    "❌ Prüfe die Feldnamen und Inhalte (max. 256 bzw. 1024 Zeichen).",
                    ephemeral=True
                )
            parsed_fields.append((name, value))
        if len(parsed_fields) > 25:
            return await interaction.response.send_message(
                "❌ Ein Embed kann höchstens 25 Felder enthalten.", ephemeral=True
            )
        for name, value in parsed_fields:
            card.add_field(name=name, value=value, inline=False)

    if len(card) > 6000:
        return await interaction.response.send_message(
            "❌ Das Embed ist zu lang. Discord erlaubt insgesamt höchstens 6000 Zeichen.",
            ephemeral=True
        )

    new_content = message.content if ping_text is None else (ping_text or None)
    try:
        await message.edit(content=new_content, embeds=[card, *message.embeds[1:]])
    except discord.Forbidden:
        return await interaction.response.send_message(
            "❌ Discord erlaubt mir nicht, diese Nachricht zu bearbeiten.", ephemeral=True
        )
    except discord.HTTPException:
        return await interaction.response.send_message(
            "❌ Das Embed konnte nicht bearbeitet werden.", ephemeral=True
        )

    await interaction.response.send_message(
        f"✅ Das Embed in {kanal.mention} wurde bearbeitet.", ephemeral=True
    )


# Reaction Roles: attach a role reaction to an existing message by message link or ID.
@bot.tree.command(name="reactionrole", description="Verknüpft eine Rolle mit einer bereits vorhandenen Nachricht.")
@app_commands.describe(
    nachricht="Link zur vorhandenen Discord-Nachricht oder ihre Nachrichten-ID",
    emoji="Emoji, auf das reagiert werden soll",
    role="Rolle, die bei der Reaktion vergeben wird"
)
async def reactionrole(
    interaction: discord.Interaction,
    nachricht: str,
    emoji: str,
    role: discord.Role
):
    if not await admin_only(interaction):
        return

    if not interaction.guild.me or role >= interaction.guild.me.top_role:
        return await interaction.response.send_message(
            "❌ Meine Bot-Rolle muss über der ausgewählten Rolle stehen.", ephemeral=True
        )

    match = re.search(r"(?:/channels/\d+/\d+/)?(\d{15,25})/?$", nachricht.strip())
    if not match:
        return await interaction.response.send_message(
            "❌ Bitte sende einen gültigen Nachrichtenlink oder eine Nachrichten-ID.",
            ephemeral=True
        )

    message_id = int(match.group(1))
    try:
        target_message = await interaction.channel.fetch_message(message_id)
    except discord.NotFound:
        return await interaction.response.send_message(
            "❌ Diese Nachricht wurde in diesem Channel nicht gefunden.",
            ephemeral=True
        )
    except discord.Forbidden:
        return await interaction.response.send_message(
            "❌ Ich kann die Nachricht nicht lesen. Prüfe meine Channel-Berechtigungen.",
            ephemeral=True
        )
    except discord.HTTPException:
        return await interaction.response.send_message(
            "❌ Die Nachricht konnte gerade nicht geladen werden. Bitte versuche es erneut.",
            ephemeral=True
        )

    try:
        await target_message.add_reaction(emoji)
    except (discord.HTTPException, discord.InvalidArgument):
        return await interaction.response.send_message(
            "❌ Dieses Emoji kann ich nicht verwenden. Prüfe das Emoji und meine Rechte.",
            ephemeral=True
        )

    DB.execute(
        "INSERT OR REPLACE INTO reaction_roles(guild_id, channel_id, message_id, emoji, role_id) VALUES(?,?,?,?,?)",
        (interaction.guild_id, target_message.channel.id, target_message.id, emoji, role.id)
    )
    DB.commit()
    await interaction.response.send_message(
        f"✅ Reaction Role hinzugefügt! Reaktion {emoji} auf [dieser Nachricht]({target_message.jump_url}) vergibt {role.mention}.",
        ephemeral=True
    )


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


# OK Counter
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
        "SELECT user_id, username, count FROM ok_scores WHERE guild_id=? ORDER BY count DESC, user_id ASC LIMIT 10",
        (interaction.guild_id,)
    ).fetchall()

    all_rows = DB.execute(
        "SELECT user_id, count FROM ok_scores WHERE guild_id=? ORDER BY count DESC, user_id ASC",
        (interaction.guild_id,)
    ).fetchall()

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for position, (user_id, username, count) in enumerate(rows, 1):
        label = medals[position - 1] if position <= 3 else f"**#{position}**"
        lines.append(f"{label} <@{user_id}> — **{count:,} OKs**")

    personal_rank = next(
        (position for position, (user_id, count) in enumerate(all_rows, 1)
         if user_id == interaction.user.id),
        None
    )
    personal_count = next(
        (count for user_id, count in all_rows if user_id == interaction.user.id),
        0
    )

    description = "\n".join(lines) if lines else "Noch keine OKs gezählt."
    if personal_rank is not None:
        description += (
            "\n\n👤 **Dein persönlicher Rang**\n"
            f"**#{personal_rank}** — **{personal_count:,} OKs**"
        )
    else:
        description += "\n\n👤 **Dein persönlicher Rang**\nNoch nicht in der Bestenliste."

    leaderboard = discord.Embed(
        title="🏆 OK LEADERBOARD",
        description=description,
        color=discord.Color.from_rgb(145, 70, 255)
    )
    await interaction.response.send_message(embed=leaderboard)


# Temporary voice rooms: join a configured generator channel to create a private-sized room.
VOICE_GENERATORS = {
    "duo": ("voice_duo", 2),
    "trio": ("voice_trio", 3),
    "squad": ("voice_squad", 4),
}


@bot.tree.command(name="voicesetup", description="Legt die Duo-, Trio- und Squad-Erstellungskanäle fest.")
@app_commands.describe(
    duo="Generator-Voice-Channel für Duo (Limit 2)",
    trio="Generator-Voice-Channel für Trio (Limit 3)",
    squad="Generator-Voice-Channel für Squad (Limit 4)"
)
async def voicesetup(
    interaction: discord.Interaction,
    duo: discord.VoiceChannel,
    trio: discord.VoiceChannel,
    squad: discord.VoiceChannel
):
    if not await admin_only(interaction):
        return
    if len({duo.id, trio.id, squad.id}) != 3:
        return await interaction.response.send_message(
            "❌ Bitte verwende drei unterschiedliche Generator-Channels.", ephemeral=True
        )

    set_setting(interaction.guild_id, "voice_duo", duo.id)
    set_setting(interaction.guild_id, "voice_trio", trio.id)
    set_setting(interaction.guild_id, "voice_squad", squad.id)
    await interaction.response.send_message(
        "✅ Voice-Generatoren eingerichtet:\n"
        f"👥 Duo: {duo.mention} → maximal **2** Personen\n"
        f"👥 Trio: {trio.mention} → maximal **3** Personen\n"
        f"🎮 Squad: {squad.mention} → maximal **4** Personen",
        ephemeral=True
    )


@bot.tree.command(name="voiceremove", description="Entfernt die automatische Voice-Channel-Erstellung.")
async def voiceremove(interaction: discord.Interaction):
    if not await admin_only(interaction):
        return
    for setting_name, _limit in VOICE_GENERATORS.values():
        DB.execute(
            "DELETE FROM settings WHERE guild_id=? AND name=?",
            (interaction.guild_id, setting_name)
        )
    DB.commit()
    await interaction.response.send_message(
        "✅ Die Voice-Generatoren wurden deaktiviert. Bereits erstellte Räume bleiben bestehen.",
        ephemeral=True
    )


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState
):
    if member.bot:
        return

    guild = member.guild

    # Delete a generated room when its last member leaves.
    if before.channel and get_setting(guild.id, f"tempvoice_{before.channel.id}") == "1":
        old_channel = before.channel
        if len(old_channel.members) == 0:
            try:
                await old_channel.delete(reason="Temporärer Voice-Channel ist leer")
            except discord.HTTPException:
                pass
            DB.execute(
                "DELETE FROM settings WHERE guild_id=? AND name=?",
                (guild.id, f"tempvoice_{old_channel.id}")
            )
            DB.commit()

    if after.channel is None:
        return

    # Find which configured generator channel was joined.
    generator_limit = None
    generated_name = None
    for generator_key, (setting_name, limit) in VOICE_GENERATORS.items():
        configured_id = get_setting(guild.id, setting_name)
        if configured_id and after.channel.id == int(configured_id):
            generator_limit = limit
            generated_name = {
                "duo": "2️⃣ | DUO",
                "trio": "3️⃣ | TRIO",
                "squad": "4️⃣｜sǫᴜᴀᴅ"
            }[generator_key]
            break

    if generator_limit is None:
        return

    generator = after.channel
    try:
        room = await guild.create_voice_channel(
            name=generated_name,
            category=generator.category,
            user_limit=generator_limit,
            overwrites=generator.overwrites,
            reason=f"Temporärer Voice-Channel für {member}"
        )
        set_setting(guild.id, f"tempvoice_{room.id}", "1")
        await member.move_to(room, reason="Temporären Voice-Channel erstellt")
    except discord.Forbidden:
        # The bot needs Manage Channels and Move Members.
        try:
            if "room" in locals():
                await room.delete(reason="Voice-Setup fehlgeschlagen")
                DB.execute(
                    "DELETE FROM settings WHERE guild_id=? AND name=?",
                    (guild.id, f"tempvoice_{room.id}")
                )
                DB.commit()
        except discord.HTTPException:
            pass
    except discord.HTTPException:
        pass


# Counting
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
    await interaction.response.send_message(
        f"✅ Counting läuft in {channel.mention}. Startet mit **1**.", ephemeral=True
    )


@bot.tree.command(name="count", description="Zeigt den aktuellen Counting-Stand.")
async def count_status(interaction: discord.Interaction):
    row = DB.execute(
        "SELECT current_number, channel_id FROM count_state WHERE guild_id=?",
        (interaction.guild_id,)
    ).fetchone()
    if not row:
        return await interaction.response.send_message(
            "Counting ist noch nicht eingerichtet.", ephemeral=True
        )
    await interaction.response.send_message(
        embed=make_embed("🔢 Counting", f"Aktueller Stand: **{row[0]}**\nChannel: <#{row[1]}>")
    )


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    # OK Counter: exact "ok", and no two consecutive OKs by the same person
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
            try:
                await message.author.send("❌ Du musst auf ein anderes OK warten!")
            except discord.Forbidden:
                # DMs may be disabled by the member; keep the channel reaction as fallback.
                pass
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

    state = DB.execute(
        "SELECT channel_id,current_number,last_user_id FROM count_state WHERE guild_id=?",
        (message.guild.id,)
    ).fetchone()
    if not state or message.channel.id != state[0]:
        return

    # Non-numeric chat is ignored; incorrect numbers and consecutive turns reset the round.
    content = message.content.strip()
    if not re.fullmatch(r"\d+", content):
        return

    number = int(content)
    expected = state[1] + 1
    same_player_twice = message.author.id == state[2]
    wrong_number = number != expected

    if not same_player_twice and not wrong_number:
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
        return

    # Reset on every counting mistake.
    ruined_at = number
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

    reason = (
        "Du darfst nicht zweimal hintereinander zählen."
        if same_player_twice
        else f"Falsche Zahl! Erwartet wurde **{expected}**."
    )
    await message.channel.send(
        f"💥 {message.author.mention} hat es bei **{ruined_at}** ruiniert! "
        f"Die nächste Zahl ist **1**. {reason}"
    )


bot.run(TOKEN)
