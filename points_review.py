import datetime
import logging
import re
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

import config
from config import DB_PATH
from databases import ensure_user, send_log_embed

SCREENSHOT_REVIEW_CHANNEL_ID = 1559696088061972510
GENERAL_LOG_CHANNEL_ID = 1568319948529344653

ALLOWED_ROLE_SLUGS = {"owner", "moderator", "dep-leader", "dep_leader", "depleader"}


def _normalize_role_name(name: str) -> str:
    return re.sub(r"[^a-zа-я0-9_-]+", "", name.strip().lower())


def has_points_staff_role(user: discord.abc.User | discord.Member) -> bool:
    if not isinstance(user, discord.Member):
        return False
    if user.guild_permissions.administrator:
        return True

    configured_ids = [
        getattr(config, "OWNER_ROLE_ID", None),
        getattr(config, "MODERATOR_ROLE_ID", None),
        getattr(config, "DEP_LEADER_ROLE_ID", None),
    ]
    for rid in configured_ids:
        if isinstance(rid, int) and rid > 0 and user.get_role(rid) is not None:
            return True

    for role in user.roles:
        if role.is_default():
            continue
        norm = _normalize_role_name(role.name)
        if norm in ALLOWED_ROLE_SLUGS:
            return True
        if (
            "owner" in norm
            or "moderator" in norm
            or "dep-leader" in norm
            or "depleader" in norm
            or "dep_leader" in norm
        ):
            return True
    return False


async def _send_general_log(bot: commands.Bot, guild: discord.Guild | None, embed: discord.Embed) -> None:
    if guild is not None:
        ch = guild.get_channel(GENERAL_LOG_CHANNEL_ID)
        if isinstance(ch, discord.TextChannel):
            try:
                await ch.send(embed=embed)
                return
            except (discord.Forbidden, discord.HTTPException):
                pass
    try:
        await send_log_embed(bot, embed)
    except Exception:
        pass


async def _adjust_user_points(user_id: int, delta: int) -> int:
    await ensure_user(user_id)

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT tp_balance FROM users WHERE discord_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
        current_tp = int(row[0] or 0) if row else 0
        new_tp = current_tp + delta

        await db.execute(
            """
            INSERT INTO users (discord_id, tp_balance, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(discord_id) DO UPDATE SET
                tp_balance = excluded.tp_balance,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, new_tp),
        )

        # Если вдруг существует вспомогательная таблица user_points — синхронизируем и её
        async with db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='user_points'") as t_cur:
            has_user_points = await t_cur.fetchone() is not None
        if has_user_points:
            async with db.execute("SELECT points FROM user_points WHERE user_id = ?", (user_id,)) as p_cur:
                p_row = await p_cur.fetchone()
            if p_row:
                await db.execute("UPDATE user_points SET points = ? WHERE user_id = ?", (new_tp, user_id))
            else:
                await db.execute("INSERT INTO user_points (user_id, points) VALUES (?, ?)", (user_id, new_tp))

        await db.commit()

    return new_tp


async def _get_user_points(user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT tp_balance FROM users WHERE discord_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


def _extract_target_user_id(message: discord.Message) -> int | None:
    for emb in message.embeds:
        if emb.footer and emb.footer.text:
            m = re.search(r"user_id=(\d+)", emb.footer.text)
            if m:
                return int(m.group(1))
        desc = emb.description or ""
        m2 = re.search(r"<@!?(\d+)>", desc)
        if m2:
            return int(m2.group(1))
        for fld in emb.fields:
            m3 = re.search(r"<@!?(\d+)>", fld.value or "")
            if m3:
                return int(m3.group(1))
    return None


class ReviewPointsModal(discord.ui.Modal, title="Выдача / отбирание баллов"):
    amount = discord.ui.TextInput(
        label="Количество баллов (+ выдать, - забрать)",
        placeholder="Например: 10 или -5",
        max_length=12,
    )
    comment = discord.ui.TextInput(
        label="Причина / комментарий",
        placeholder="Например: хороший скрин / нарушение формы",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=250,
    )

    def __init__(self, bot: commands.Bot, target_user_id: int, source_message: discord.Message | None) -> None:
        super().__init__()
        self.bot = bot
        self.target_user_id = target_user_id
        self.source_message = source_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_points_staff_role(interaction.user):
            await interaction.response.send_message(
                "Управлять баллами могут только роли **Owner**, **Moderator** и **Dep-Leader**.",
                ephemeral=True,
            )
            return

        raw_amt = self.amount.value.strip().replace(" ", "")
        try:
            delta = int(raw_amt)
        except ValueError:
            await interaction.response.send_message("Укажи целое число, например `10` или `-5`.", ephemeral=True)
            return

        if delta == 0:
            await interaction.response.send_message("Количество баллов не должно быть равно `0`.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            new_balance = await _adjust_user_points(self.target_user_id, delta)
        except Exception as exc:
            logging.exception("Ошибка при изменении баллов для %s: %s", self.target_user_id, exc)
            await interaction.followup.send(
                f"Ошибка при начислении баллов: `{type(exc).__name__}: {exc}`",
                ephemeral=True,
            )
            return

        reason_text = self.comment.value.strip() or "Без комментария"
        action_word = "Выдано" if delta > 0 else "Снято"
        sign_val = f"+{delta}" if delta > 0 else str(delta)

        if self.source_message is not None and self.source_message.embeds:
            emb = self.source_message.embeds[0].copy()
            emb.color = discord.Color.green() if delta > 0 else discord.Color.orange()
            emb.add_field(
                name="Решение по скриншоту",
                value=(
                    f"{action_word} **{sign_val}** баллов ({interaction.user.mention})\n"
                    f"Баланс: **{new_balance} TP** • Причина: {reason_text}"
                ),
                inline=False,
            )
            try:
                await self.source_message.edit(embed=emb, view=None)
            except (discord.HTTPException, discord.Forbidden):
                pass

        now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
        log_emb = discord.Embed(
            title=f"💠 {action_word} {sign_val} TP",
            color=discord.Color.green() if delta > 0 else discord.Color.orange(),
        )
        log_emb.add_field(name="Кому", value=f"<@{self.target_user_id}> (`{self.target_user_id}`)", inline=True)
        log_emb.add_field(name="Кто изменил", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=True)
        log_emb.add_field(name="Итоговый баланс", value=f"**{new_balance} TP**", inline=True)
        log_emb.add_field(name="Причина", value=reason_text, inline=False)
        log_emb.set_footer(text=f"Traur Family • {now_str}")
        await _send_general_log(self.bot, interaction.guild, log_emb)

        await interaction.followup.send(
            f"{action_word} **{sign_val} TP** для <@{self.target_user_id}>. Новый баланс: **{new_balance} TP**.",
            ephemeral=True,
        )


class RejectScreenshotModal(discord.ui.Modal, title="Отклонить скриншот"):
    reason = discord.ui.TextInput(
        label="Причина отклонения",
        placeholder="Например: дубликат / не по теме ветки",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=250,
    )

    def __init__(self, bot: commands.Bot, target_user_id: int, source_message: discord.Message | None) -> None:
        super().__init__()
        self.bot = bot
        self.target_user_id = target_user_id
        self.source_message = source_message

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not has_points_staff_role(interaction.user):
            await interaction.response.send_message(
                "Отклонять скриншоты могут только роли **Owner**, **Moderator** и **Dep-Leader**.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        reason_text = self.reason.value.strip() or "Без указания причины"

        if self.source_message is not None and self.source_message.embeds:
            emb = self.source_message.embeds[0].copy()
            emb.color = discord.Color.red()
            emb.add_field(
                name="Статус",
                value=f"❌ Отклонено {interaction.user.mention}\nПричина: {reason_text}",
                inline=False,
            )
            try:
                await self.source_message.edit(embed=emb, view=None)
            except (discord.HTTPException, discord.Forbidden):
                pass

        now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
        log_emb = discord.Embed(
            title="❌ Скриншот отклонён",
            color=discord.Color.red(),
        )
        log_emb.add_field(name="Участник", value=f"<@{self.target_user_id}> (`{self.target_user_id}`)", inline=True)
        log_emb.add_field(name="Отклонил", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=True)
        log_emb.add_field(name="Причина", value=reason_text, inline=False)
        log_emb.set_footer(text=f"Traur Family • {now_str}")
        await _send_general_log(self.bot, interaction.guild, log_emb)

        await interaction.followup.send("Скриншот отклонён, запись отправлена в лог.", ephemeral=True)


class ScreenshotReviewView(discord.ui.View):
    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Выдать баллы",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="traur_ss_give_points",
    )
    async def give_points(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_points_staff_role(interaction.user):
            await interaction.response.send_message(
                "Выдавать/снимать баллы могут только роли **Owner**, **Moderator** и **Dep-Leader**.",
                ephemeral=True,
            )
            return
        target_id = _extract_target_user_id(interaction.message) if interaction.message else None
        if not target_id:
            await interaction.response.send_message("Не удалось определить участника из карточки.", ephemeral=True)
            return
        await interaction.response.send_modal(ReviewPointsModal(self.bot, target_id, interaction.message))

    @discord.ui.button(
        label="Отклонить",
        emoji="❌",
        style=discord.ButtonStyle.danger,
        custom_id="traur_ss_reject",
    )
    async def reject_ss(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_points_staff_role(interaction.user):
            await interaction.response.send_message(
                "Отклонять скриншоты могут только роли **Owner**, **Moderator** и **Dep-Leader**.",
                ephemeral=True,
            )
            return
        target_id = _extract_target_user_id(interaction.message) if interaction.message else None
        if not target_id:
            await interaction.response.send_message("Не удалось определить участника из карточки.", ephemeral=True)
            return
        await interaction.response.send_modal(RejectScreenshotModal(self.bot, target_id, interaction.message))


class PointsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="points", description="Выдать или отобрать баллы участнику (Owner / Moderator / Dep-Leader)")
    @app_commands.describe(
        member="Участник",
        amount="Количество баллов (+ выдать, - отобрать)",
        reason="Причина изменения баллов",
    )
    async def points(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        amount: int,
        reason: str = "Без причины",
    ) -> None:
        if not has_points_staff_role(interaction.user):
            await interaction.response.send_message(
                "Выдавать или отбирать баллы могут только роли **Owner**, **Moderator** и **Dep-Leader**.",
                ephemeral=True,
            )
            return

        if amount == 0:
            await interaction.response.send_message("Укажи ненулевое количество баллов.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        new_balance = await _adjust_user_points(member.id, amount)
        action_word = "Выдано" if amount > 0 else "Отобрано"
        sign_val = f"+{amount}" if amount > 0 else str(amount)

        now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
        log_emb = discord.Embed(
            title=f"💠 {action_word} {sign_val} TP",
            color=discord.Color.green() if amount > 0 else discord.Color.orange(),
        )
        log_emb.add_field(name="Участник", value=f"{member.mention} (`{member.id}`)", inline=True)
        log_emb.add_field(name="Выдал / снял", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=True)
        log_emb.add_field(name="Новый баланс", value=f"**{new_balance} TP**", inline=True)
        log_emb.add_field(name="Причина", value=reason, inline=False)
        log_emb.set_footer(text=f"Traur Family • {now_str}")
        await _send_general_log(self.bot, interaction.guild, log_emb)

        await interaction.followup.send(
            f"{action_word} **{sign_val} TP** для {member.mention}. Текущий баланс: **{new_balance} TP**.",
            ephemeral=True,
        )

    @app_commands.command(name="points_balance", description="Посмотреть баланс баллов участника")
    @app_commands.describe(member="Участник (по умолчанию ты)")
    async def points_balance(self, interaction: discord.Interaction, member: discord.Member | None = None) -> None:
        target = member or interaction.user
        bal = await _get_user_points(target.id)
        await interaction.response.send_message(f"Баланс баллов {target.mention}: **{bal} TP**.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    setattr(bot, "screenshot_review_view_cls", ScreenshotReviewView)
    bot.add_view(ScreenshotReviewView(bot))
    await bot.add_cog(PointsCog(bot))