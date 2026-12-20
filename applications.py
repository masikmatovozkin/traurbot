import asyncio
import random
import re
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

from config import ACCEPT_APP_ROLES, CATEGORY_IDS, CHANNEL_IDS, DB_PATH, RECRUITER_ROLES
from databases import ensure_user, has_any_role, send_log_embed, slugify

APPLICATION_BANNER_URL = (
    "https://media.discordapp.net/attachments/1558413982979588157/"
    "1578734878776754196/2026-11-25_215059650_1.png"
    "?ex=6b1bde6e&is=6b1a8cee&hm=a03268c3b033188a9fbc04db49ee35defc2e14f6a1a8e369955d0f925b5f7706"
    "&format=webp&quality=lossless"
)

INTERVIEW_VOICE_IDS = [
    1574105301290983664,
    1574105349890515126,
]

DELETE_DELAY_SECONDS = 5


async def _get_app_data(
    channel_id: int,
    fallback_app_id: int | None = None,
    fallback_applicant_id: int | None = None,
    fallback_ic_name: str | None = None,
    fallback_static_id: str | None = None,
) -> tuple[int, int, str, str] | None:
    if fallback_app_id and fallback_applicant_id and fallback_ic_name and fallback_static_id:
        return fallback_app_id, fallback_applicant_id, fallback_ic_name, fallback_static_id

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, applicant_id, ic_name, static_id FROM applications WHERE channel_id = ? ORDER BY id DESC LIMIT 1",
            (channel_id,),
        ) as cur:
            row = await cur.fetchone()
            if row:
                return int(row[0]), int(row[1]), str(row[2]), str(row[3])
    return None


class ApplicationModal(discord.ui.Modal, title="Заявка в семью Traur"):
    ic_name = discord.ui.TextInput(label="Имя Фамилия", placeholder="Например: Alexey Traur", max_length=80)
    static_id = discord.ui.TextInput(label="Static ID", placeholder="Например: 12345", max_length=20)
    hours_per_day = discord.ui.TextInput(
        label="Сколько часов готов уделять семье",
        placeholder="Например: 4-6 часов в день",
        max_length=100,
    )
    prev_families = discord.ui.TextInput(
        label="В какой семье состоял ранее",
        placeholder="Прошлые семьи и опыт",
        style=discord.TextStyle.paragraph,
        max_length=300,
    )
    why_traur = discord.ui.TextInput(
        label="Почему именно Traur",
        placeholder="Почему хочешь именно в Traur?",
        style=discord.TextStyle.paragraph,
        max_length=400,
    )

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return

        await interaction.response.defer(ephemeral=True)
        category = guild.get_channel(CATEGORY_IDS["applications"])
        if not isinstance(category, discord.CategoryChannel):
            await interaction.followup.send("Категория заявок не найдена.", ephemeral=True)
            return

        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                manage_channels=True,
                manage_roles=True,
            ),
        }
        for rid in RECRUITER_ROLES:
            role = guild.get_role(rid)
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                )

        ch_name = f"заявка-{slugify(self.ic_name.value, 'user')}-{re.sub(r'[^0-9]', '', self.static_id.value) or 'id'}"
        app_channel = await guild.create_text_channel(
            name=ch_name,
            category=category,
            overwrites=overwrites,
            reason=f"Заявка в Traur от {interaction.user}",
        )

        await ensure_user(interaction.user.id, self.ic_name.value.strip(), self.static_id.value.strip())

        bl_matches: list[str] = []
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT id, reason, expires_at FROM blacklist WHERE active = 1 AND (discord_id = ? OR static_id = ?)",
                (interaction.user.id, self.static_id.value.strip()),
            ) as cur:
                for bl_id, reason, expires_at in await cur.fetchall():
                    bl_matches.append(f"`БС #{bl_id}` ({'до ' + expires_at if expires_at else 'навсегда'}): {reason}")

            async with db.execute(
                """
                INSERT INTO applications (
                    applicant_id, channel_id, ic_name, static_id,
                    hours_per_day, prev_families, why_traur, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open')
                """,
                (
                    interaction.user.id,
                    app_channel.id,
                    self.ic_name.value.strip(),
                    self.static_id.value.strip(),
                    self.hours_per_day.value.strip(),
                    self.prev_families.value.strip(),
                    self.why_traur.value.strip(),
                ),
            ) as cur:
                app_id = cur.lastrowid
            await db.commit()

        embed = discord.Embed(title=f"📋 Заявка в Traur #{app_id}", color=discord.Color.blurple())
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.add_field(name="Кандидат", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
        embed.add_field(name="Имя Фамилия", value=self.ic_name.value.strip(), inline=True)
        embed.add_field(name="Static ID", value=self.static_id.value.strip(), inline=True)
        embed.add_field(name="Часов в день", value=self.hours_per_day.value.strip(), inline=True)
        embed.add_field(name="Прошлые семьи", value=self.prev_families.value.strip(), inline=False)
        embed.add_field(name="Почему именно Traur", value=self.why_traur.value.strip(), inline=False)
        if bl_matches:
            embed.add_field(name="⚠️ Совпадения в блеклисте", value="\n".join(bl_matches), inline=False)

        view = ApplicationReviewView(
            self.bot,
            app_id,
            interaction.user.id,
            self.ic_name.value.strip(),
            self.static_id.value.strip(),
        )
        await app_channel.send(content=interaction.user.mention, embed=embed, view=view)
        await interaction.followup.send(f"Заявка создана: {app_channel.mention}", ephemeral=True)


class RejectReasonModal(discord.ui.Modal, title="Причина отклонения заявки"):
    reason = discord.ui.TextInput(
        label="Причина отказа",
        placeholder="Например: не прошёл обзвон",
        style=discord.TextStyle.paragraph,
        max_length=300,
    )

    def __init__(self, bot: commands.Bot, app_id: int, applicant_id: int, ic_name: str, static_id: str) -> None:
        super().__init__()
        self.bot = bot
        self.app_id = app_id
        self.applicant_id = applicant_id
        self.ic_name = ic_name
        self.static_id = static_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE applications SET status = 'rejected', handled_by = ? WHERE id = ?",
                (interaction.user.id, self.app_id),
            )
            await db.commit()

        log_embed = discord.Embed(title=f"❌ Заявка #{self.app_id} — ОТКЛОНЕНА", color=discord.Color.red())
        log_embed.add_field(name="Кандидат", value=f"<@{self.applicant_id}> (`{self.applicant_id}`)", inline=False)
        log_embed.add_field(name="Имя Фамилия / Static", value=f"{self.ic_name} / `{self.static_id}`", inline=True)
        log_embed.add_field(name="Отклонил", value=interaction.user.mention, inline=True)
        log_embed.add_field(name="Причина", value=self.reason.value.strip(), inline=False)
        await send_log_embed(self.bot, log_embed)

        member = interaction.guild.get_member(self.applicant_id) if interaction.guild else None
        if member:
            try:
                await member.send(f"Заявка в **Traur** (`#{self.app_id}`) отклонена.\n**Причина:** {self.reason.value.strip()}")
            except discord.Forbidden:
                pass

        await interaction.followup.send("Заявка отклонена, данные ушли в логи, канал удаляется...", ephemeral=True)
        if isinstance(interaction.channel, discord.TextChannel):
            await interaction.channel.delete(reason=f"Отклонена заявка #{self.app_id}")


class ApplicationReviewView(discord.ui.View):
    def __init__(
        self,
        bot: commands.Bot,
        app_id: int | None = None,
        applicant_id: int | None = None,
        ic_name: str | None = None,
        static_id: str | None = None,
    ) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.app_id = app_id
        self.applicant_id = applicant_id
        self.ic_name = ic_name
        self.static_id = static_id

    @discord.ui.button(label="Принять", style=discord.ButtonStyle.success, custom_id="traur_app_accept")
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_any_role(interaction.user, RECRUITER_ROLES):
            await interaction.response.send_message("Недостаточно прав для принятия заявки.", ephemeral=True)
            return
        guild = interaction.guild
        if guild is None or interaction.channel is None:
            return

        await interaction.response.defer(ephemeral=True)

        app_data = await _get_app_data(
            interaction.channel.id,
            self.app_id,
            self.applicant_id,
            self.ic_name,
            self.static_id,
        )
        if app_data is None:
            await interaction.followup.send("Не удалось найти данные заявки в базе.", ephemeral=True)
            return

        app_id, applicant_id, ic_name, static_id = app_data

        member = guild.get_member(applicant_id)
        if member is None:
            try:
                member = await guild.fetch_member(applicant_id)
            except discord.NotFound:
                member = None

        if member is None:
            await interaction.followup.send("Кандидат уже вышел с сервера Discord.", ephemeral=True)
            return

        valid_roles: list[discord.Role] = []
        skipped_roles: list[str] = []
        bot_top_role = guild.me.top_role

        for rid in ACCEPT_APP_ROLES:
            role = guild.get_role(rid)
            if role is None:
                continue
            if role >= bot_top_role:
                skipped_roles.append(role.name)
            else:
                valid_roles.append(role)

        role_error: str | None = None
        if valid_roles:
            try:
                await member.add_roles(*valid_roles, reason=f"Принята заявка #{app_id}")
            except discord.Forbidden:
                role_error = "У бота нет права «Управлять ролями» (Manage Roles)."
            except discord.HTTPException as exc:
                role_error = f"Ошибка Discord при выдаче ролей: {exc}"

        nick_changed = True
        try:
            await member.edit(nick=f"{ic_name} | {static_id}")
        except (discord.Forbidden, discord.HTTPException):
            nick_changed = False

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE applications SET status = 'accepted', handled_by = ? WHERE id = ?",
                (interaction.user.id, app_id),
            )
            await db.commit()

        welcome_embed = discord.Embed(
            title="🎉 ДОБРО ПОЖАЛОВАТЬ В СЕМЬЮ TRAUR!",
            description=(
                f"{member.mention}, твоя заявка **#{app_id}** успешно **одобрена**!\n\n"
                f"• **Игровой ник:** `{ic_name} | {static_id}`\n"
                f"• **Выданные роли:** {', '.join(r.mention for r in valid_roles) if valid_roles else 'Не выданы'}\n"
                f"• **Принял:** {interaction.user.mention}\n\n"
                f"Канал заявки автоматически удалится через **{DELETE_DELAY_SECONDS} сек.**"
            ),
            color=discord.Color.green(),
        )
        welcome_embed.set_thumbnail(url=member.display_avatar.url)
        await interaction.channel.send(content=member.mention, embed=welcome_embed)

        log_embed = discord.Embed(title=f"✅ Заявка #{app_id} — ПРИНЯТА", color=discord.Color.green())
        log_embed.add_field(name="Кандидат", value=f"<@{applicant_id}> (`{applicant_id}`)", inline=False)
        log_embed.add_field(name="Имя Фамилия / Static", value=f"{ic_name} / `{static_id}`", inline=True)
        log_embed.add_field(name="Принял", value=interaction.user.mention, inline=True)
        log_embed.add_field(name="Выданные роли", value=", ".join(r.mention for r in valid_roles) or "Нет", inline=False)
        await send_log_embed(self.bot, log_embed)

        for item in self.children:
            item.disabled = True
        if interaction.message:
            try:
                await interaction.message.edit(view=self)
            except discord.HTTPException:
                pass

        warnings: list[str] = []
        if role_error:
            warnings.append(f"⚠️ {role_error}")
        if skipped_roles:
            warnings.append(
                f"⚠️ Роли **{', '.join(skipped_roles)}** выше роли бота — подними роль бота в настройках сервера выше них."
            )
        if not nick_changed:
            warnings.append("⚠️ Ник не изменён (не хватает прав или кандидат выше бота по ролям).")

        status_msg = f"Кандидат принят! Канал удалится через {DELETE_DELAY_SECONDS} сек."
        if warnings:
            status_msg += "\n" + "\n".join(warnings)
        await interaction.followup.send(status_msg, ephemeral=True)

        target_channel = interaction.channel
        if isinstance(target_channel, discord.TextChannel):
            await asyncio.sleep(DELETE_DELAY_SECONDS)
            try:
                await target_channel.delete(reason=f"Принята заявка #{app_id}")
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(label="Вызвать на обзвон", style=discord.ButtonStyle.primary, custom_id="traur_app_interview")
    async def interview_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_any_role(interaction.user, RECRUITER_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        guild = interaction.guild
        if guild is None or interaction.channel is None:
            return

        app_data = await _get_app_data(
            interaction.channel.id,
            self.app_id,
            self.applicant_id,
            self.ic_name,
            self.static_id,
        )
        if app_data is None:
            await interaction.response.send_message("Не удалось найти данные заявки в базе.", ephemeral=True)
            return

        app_id, applicant_id, ic_name, static_id = app_data

        free_voices: list[discord.VoiceChannel] = []
        for vid in INTERVIEW_VOICE_IDS:
            ch = guild.get_channel(vid)
            if isinstance(ch, discord.VoiceChannel) and len(ch.members) == 0:
                free_voices.append(ch)

        if not free_voices:
            await interaction.response.send_message(
                "Оба войс-канала для обзвона сейчас заняты. Освободи один из них и нажми кнопку снова.",
                ephemeral=True,
            )
            return

        selected_voice = random.choice(free_voices)

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE applications SET status = 'interview', handled_by = ? WHERE id = ?",
                (interaction.user.id, app_id),
            )
            await db.commit()

        interview_embed = discord.Embed(
            title="🎙️ ПРИГЛАШЕНИЕ НА ОБЗВОН В TRAUR",
            description=(
                f"<@{applicant_id}>, твоя анкета **#{app_id}** прошла первичный отбор!\n"
                f"Рекрутер {interaction.user.mention} приглашает тебя на голосовой обзвон.\n\n"
                f"🔊 **Свободный голосовой канал:** {selected_voice.mention}\n"
                f"👤 **Кандидат:** `{ic_name} | {static_id}`\n\n"
                "**Как зайти на обзвон:**\n"
                f"• Нажми на {selected_voice.mention} выше, чтобы сразу подключиться к каналу.\n"
                "• Проверь микрофон и будь готов ответить на пару вопросов об опыте на Majestic RP и прайм-тайме."
            ),
            color=discord.Color.from_rgb(138, 43, 226),
        )
        interview_embed.set_footer(text="Traur Family • Рекрутинг")

        await interaction.response.send_message(content=f"<@{applicant_id}>", embed=interview_embed)

        log_embed = discord.Embed(title=f"📞 Заявка #{app_id} — ВЫЗОВ НА ОБЗВОН", color=discord.Color.gold())
        log_embed.add_field(name="Кандидат", value=f"<@{applicant_id}> (`{applicant_id}`)", inline=False)
        log_embed.add_field(name="Имя Фамилия / Static", value=f"{ic_name} / `{static_id}`", inline=True)
        log_embed.add_field(name="Рекрутер", value=interaction.user.mention, inline=True)
        log_embed.add_field(name="Войс-канал", value=f"{selected_voice.mention} (`{selected_voice.id}`)", inline=False)
        await send_log_embed(self.bot, log_embed)

    @discord.ui.button(label="Отклонить", style=discord.ButtonStyle.danger, custom_id="traur_app_reject")
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_any_role(interaction.user, RECRUITER_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        if interaction.channel is None:
            return

        app_data = await _get_app_data(
            interaction.channel.id,
            self.app_id,
            self.applicant_id,
            self.ic_name,
            self.static_id,
        )
        if app_data is None:
            await interaction.response.send_message("Не удалось найти данные заявки в базе.", ephemeral=True)
            return

        app_id, applicant_id, ic_name, static_id = app_data
        await interaction.response.send_modal(
            RejectReasonModal(self.bot, app_id, applicant_id, ic_name, static_id)
        )


class ApplyPanelView(discord.ui.View):
    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(label="Подать заявку в Traur", style=discord.ButtonStyle.success, custom_id="traur_open_app")
    async def open_app(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(ApplicationModal(self.bot))


class ApplicationsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="setup_applications", description="Разместить панель подачи заявок в канал заявок")
    @app_commands.default_permissions(administrator=True)
    async def setup_applications(self, interaction: discord.Interaction) -> None:
        ch = interaction.guild.get_channel(CHANNEL_IDS["applications_feed"]) if interaction.guild else None
        if not isinstance(ch, discord.TextChannel):
            await interaction.response.send_message("Канал заявок не найден.", ephemeral=True)
            return

        emb = discord.Embed(
            title="🔥 ХОЧЕШЬ ИГРАТЬ МП / КАПТЫ / MCL И ДРУГИЕ МП? ТЕБЕ К НАМ — TRAUR!",
            description=(
                "Семья **Traur** открывает набор активных и заряженных игроков на **Majestic RP**.\n"
                "Если ты хочешь стабильный движ без скуки, сильный состав и постоянный контент — добро пожаловать.\n\n"
                "**Что тебя ждёт в Traur:**\n"
                "• **Регулярные МП:** Капты, MCL, Airdrop, Цеха, Диллеры, Остров Кайо-Перико, Форт-Занкудо и поставки.\n"
                "• **Сильная координация:** чёткие сборы, опытный хай-состав и адекватный коллектив без токсичности.\n"
                "• **Внутренняя экономика (TraurPoints):** за актив, откаты и участие в МП ты получаешь **TP**, которые можно обменять на награды в семейном магазине.\n"
                "• **Быстрый рост:** проявляешь себя на арене, каптах и МП — быстро переходишь из `Test` в основной состав `Main` и `Main+`.\n\n"
                "**От тебя ждём:**\n"
                "• Стабильный онлайн и готовность выходить на семейные активности.\n"
                "• Адекватность, дисциплину в войсе и желание побеждать.\n\n"
                "👇 **Нажми кнопку ниже**, заполни короткую анкету — бот создаст личный канал, где рекрутеры рассмотрят заявку или позовут на обзвон."
            ),
            color=discord.Color.from_rgb(138, 43, 226),
        )
        emb.set_image(url=APPLICATION_BANNER_URL)
        emb.set_footer(text="Traur Family • Majestic RP")

        await ch.send(embed=emb, view=ApplyPanelView(self.bot))
        await interaction.response.send_message(f"Панель заявок отправлена в {ch.mention}.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    bot.add_view(ApplyPanelView(bot))
    bot.add_view(ApplicationReviewView(bot))
    await bot.add_cog(ApplicationsCog(bot))