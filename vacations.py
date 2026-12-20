import datetime
import json
import logging
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

import config
from config import CHANNEL_IDS, DB_PATH
from databases import ensure_user, has_any_role, send_log_embed

VACATION_BANNER_URL = (
    "https://media.discordapp.net/attachments/1558413982979588157/"
    "1578734878776754196/2026-11-25_215059650_1.png"
    "?ex=6b1bde6e&is=6b1a8cee&hm=a03268c3b033188a9fbc04db49ee35defc2e14f6a1a8e369955d0f925b5f7706"
    "&format=webp&quality=lossless"
)


def _get_vacation_role_ids() -> list[int]:
    for attr in ("VACATION_ROLES", "VACATION_ROLE_IDS", "LEAVE_ROLES", "STAFF_ROLES", "RECRUITER_ROLES"):
        val = getattr(config, attr, None)
        if isinstance(val, (list, tuple, set)):
            ids = [int(x) for x in val if isinstance(x, int) and x > 0]
            if ids:
                return ids
    return []


def _get_vacation_role_id() -> int | None:
    for attr in ("VACATION_ROLE_ID", "LEAVE_ROLE_ID", "OTPUK_ROLE_ID"):
        val = getattr(config, attr, None)
        if isinstance(val, int) and val > 0:
            return val
    return None


def _get_main_role_ids() -> list[int]:
    ids: list[int] = []
    for attr in ("MAIN_ROLE_ID", "MAIN_PLUS_ROLE_ID"):
        val = getattr(config, attr, None)
        if isinstance(val, int) and val > 0 and val not in ids:
            ids.append(val)
    if not ids:
        for default_id in (1557114620127223828, 1574096790427537599):
            ids.append(default_id)
    return ids


async def _prepare_vacations_tables(db: aiosqlite.Connection) -> tuple[set[str], list[dict[str, object]]]:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS vacations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            ic_name TEXT DEFAULT '',
            static_id TEXT DEFAULT '',
            days TEXT DEFAULT '',
            reason TEXT DEFAULT '',
            saved_roles TEXT DEFAULT '[]',
            status TEXT DEFAULT 'active',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS vacation_panels (
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id, message_id)
        )
        """
    )
    async with db.execute("PRAGMA table_info(vacations)") as cur:
        rows = await cur.fetchall()

    info: list[dict[str, object]] = [
        {
            "name": str(row[1]),
            "type": str(row[2] or "").upper(),
            "notnull": bool(row[3]),
            "default": row[4],
            "pk": bool(row[5]),
        }
        for row in rows
    ]
    cols = {str(item["name"]) for item in info}

    extra_cols: dict[str, str] = {
        "user_id": "INTEGER",
        "ic_name": "TEXT DEFAULT ''",
        "static_id": "TEXT DEFAULT ''",
        "days": "TEXT DEFAULT ''",
        "reason": "TEXT DEFAULT ''",
        "saved_roles": "TEXT DEFAULT '[]'",
        "status": "TEXT DEFAULT 'active'",
        "created_at": "TEXT DEFAULT CURRENT_TIMESTAMP",
    }
    for col_name, col_def in extra_cols.items():
        if col_name not in cols:
            await db.execute(f"ALTER TABLE vacations ADD COLUMN {col_name} {col_def}")
            cols.add(col_name)
            info.append({"name": col_name, "type": col_def.split()[0], "notnull": False, "default": None, "pk": False})

    await db.commit()
    return cols, info


def _fallback_value(col_meta: dict[str, object]) -> object:
    col_type = str(col_meta["type"])
    col_name = str(col_meta["name"])
    if any(t in col_type for t in ("INT", "NUM", "REAL", "FLOA", "DOUB", "DEC")):
        return 0
    if col_name == "saved_roles":
        return "[]"
    if col_name == "status":
        return "active"
    return ""


async def _fetch_active_vacations() -> list[tuple[int, int, str, str, str, str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cols, _ = await _prepare_vacations_tables(db)
        has_status = "status" in cols
        query = (
            "SELECT id, user_id, ic_name, static_id, days, reason FROM vacations "
            + ("WHERE status = 'active' " if has_status else "")
            + "ORDER BY id ASC"
        )
        async with db.execute(query) as cur:
            rows = await cur.fetchall()

    result: list[tuple[int, int, str, str, str, str]] = []
    for r in rows:
        result.append(
            (
                int(r[0] or 0),
                int(r[1] or 0),
                str(r[2] or ""),
                str(r[3] or ""),
                str(r[4] or ""),
                str(r[5] or ""),
            )
        )
    return result


async def _build_vacation_embed() -> discord.Embed:
    active_list = await _fetch_active_vacations()

    if active_list:
        lines: list[str] = []
        for vac_id, uid, ic_name, static_id, days, reason in active_list:
            who = f"<@{uid}>" if uid > 0 else "Участник"
            label_name = ic_name or "Без имени"
            label_static = f" | `{static_id}`" if static_id else ""
            lines.append(f"• **#{vac_id}** {who} — **{label_name}**{label_static} • *{days}* ({reason or 'без причины'})")
        active_text = "\n".join(lines[:20])
        if len(active_list) > 20:
            active_text += f"\n*...и ещё {len(active_list) - 20} в отпуске*"
    else:
        active_text = "*Сейчас никто не находится в отпуске.*"

    emb = discord.Embed(
        title="🏖️ ОТПУСКА УЧАСТНИКОВ — TRAUR FAMILY",
        description=(
            "Если тебе нужно ненадолго отойти от активной игры на **Majestic RP** — учёба, работа, поездка или просто перерыв — "
            "оформи отпуск здесь, чтобы твой актив не засчитывался за прогул.\n\n"
            "**Как это работает:**\n"
            "• Нажми **«Взять отпуск»** — бот сохранит твои текущие роли, снимет их на время отпуска и запишет тебя в список.\n"
            "• Когда вернёшься или захочешь отменить отпуск — нажми **«Вернуться / отменить»**, и бот вернёт сохранённые роли обратно.\n\n"
            f"**📋 Сейчас в отпуске ({len(active_list)}):**\n"
            f"{active_text}"
        ),
        color=discord.Color.from_rgb(138, 43, 226),
    )
    emb.set_image(url=VACATION_BANNER_URL)
    emb.set_footer(text="Traur Family • Система отпусков и ролей")
    return emb


async def _record_panel_message(guild_id: int, channel_id: int, message_id: int) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await _prepare_vacations_tables(db)
        await db.execute(
            "INSERT OR REPLACE INTO vacation_panels (guild_id, channel_id, message_id) VALUES (?, ?, ?)",
            (guild_id, channel_id, message_id),
        )
        await db.commit()


async def _refresh_all_panels(bot: commands.Bot, guild: discord.Guild) -> None:
    emb = await _build_vacation_embed()
    view = VacationPanelView(bot)
    async with aiosqlite.connect(DB_PATH) as db:
        await _prepare_vacations_tables(db)
        async with db.execute(
            "SELECT channel_id, message_id FROM vacation_panels WHERE guild_id = ?",
            (guild.id,),
        ) as cur:
            rows = await cur.fetchall()

    for ch_id, msg_id in rows:
        ch = guild.get_channel(int(ch_id))
        if not isinstance(ch, discord.TextChannel):
            continue
        try:
            msg = await ch.fetch_message(int(msg_id))
            await msg.edit(embed=emb, view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


class VacationModal(discord.ui.Modal, title="Оформить отпуск в семье Traur"):
    ic_name = discord.ui.TextInput(label="Имя Фамилия", placeholder="Например: Alexey Traur", max_length=80)
    static_id = discord.ui.TextInput(label="Static ID", placeholder="Например: 12345", max_length=20)
    days = discord.ui.TextInput(
        label="На сколько дней / до какой даты",
        placeholder="Например: на 5 дней или до 15.12",
        max_length=100,
    )
    reason = discord.ui.TextInput(
        label="Причина отпуска",
        placeholder="Например: учёба, работа, отдых от игры",
        style=discord.TextStyle.paragraph,
        max_length=300,
    )

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return

        await interaction.response.defer(ephemeral=True)

        ic_clean = self.ic_name.value.strip()
        static_clean = self.static_id.value.strip()
        days_clean = self.days.value.strip()
        reason_clean = self.reason.value.strip()

        try:
            await ensure_user(interaction.user.id, ic_clean, static_clean)

            vac_role_id = _get_vacation_role_id()
            vac_role = guild.get_role(vac_role_id) if vac_role_id else None

            removable_roles: list[discord.Role] = []
            saved_role_ids: list[int] = []
            if guild.me is not None:
                for role in interaction.user.roles:
                    if role.is_default() or role.managed:
                        continue
                    if vac_role is not None and role.id == vac_role.id:
                        continue
                    if role < guild.me.top_role:
                        removable_roles.append(role)
                        saved_role_ids.append(role.id)

            role_notices: list[str] = []
            if removable_roles:
                try:
                    await interaction.user.remove_roles(*removable_roles, reason=f"Уход в отпуск: {ic_clean}")
                    role_notices.append(f"Снято ролей: **{len(removable_roles)}** (сохранены для возврата)")
                except (discord.Forbidden, discord.HTTPException):
                    role_notices.append("Не удалось снять часть ролей (проверь права бота и иерархию ролей).")
                    saved_role_ids = []

            if vac_role is not None and guild.me is not None:
                if vac_role < guild.me.top_role:
                    try:
                        await interaction.user.add_roles(vac_role, reason=f"Отпуск {ic_clean} ({static_clean})")
                        role_notices.append(f"Выдана роль отпуска: {vac_role.mention}")
                    except (discord.Forbidden, discord.HTTPException):
                        role_notices.append(f"Не удалось выдать роль {vac_role.mention}.")
                else:
                    role_notices.append(f"Роль {vac_role.mention} выше роли бота.")

            vac_id = 0
            async with aiosqlite.connect(DB_PATH) as db:
                cols, col_info = await _prepare_vacations_tables(db)
                if "status" in cols:
                    await db.execute(
                        "UPDATE vacations SET status = 'cancelled' WHERE user_id = ? AND status = 'active'",
                        (interaction.user.id,),
                    )

                explicit: dict[str, object] = {
                    "user_id": interaction.user.id,
                    "ic_name": ic_clean,
                    "static_id": static_clean,
                    "days": days_clean,
                    "reason": reason_clean,
                    "saved_roles": json.dumps(saved_role_ids),
                    "status": "active",
                }
                sql_cols: list[str] = []
                sql_vals: list[str] = []
                params: list[object] = []

                for meta in col_info:
                    c_name = str(meta["name"])
                    if bool(meta["pk"]) and "INT" in str(meta["type"]):
                        continue
                    if c_name in explicit:
                        sql_cols.append(c_name)
                        sql_vals.append("?")
                        params.append(explicit[c_name])
                    elif c_name == "created_at":
                        sql_cols.append(c_name)
                        sql_vals.append("CURRENT_TIMESTAMP")
                    elif bool(meta["notnull"]) and meta["default"] is None:
                        sql_cols.append(c_name)
                        sql_vals.append("?")
                        params.append(_fallback_value(meta))

                query = f"INSERT INTO vacations ({', '.join(sql_cols)}) VALUES ({', '.join(sql_vals)})"
                async with db.execute(query, tuple(params)) as cur:
                    vac_id = int(cur.lastrowid or 0)
                await db.commit()

            if interaction.message is not None:
                await _record_panel_message(guild.id, interaction.message.channel.id, interaction.message.id)
            await _refresh_all_panels(self.bot, guild)

            now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
            log_embed = discord.Embed(
                title=f"🏖️ Оформлен отпуск #{vac_id} — TRAUR FAMILY",
                color=discord.Color.from_rgb(138, 43, 226),
            )
            log_embed.set_thumbnail(url=interaction.user.display_avatar.url)
            log_embed.add_field(name="Участник", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
            log_embed.add_field(name="Имя Фамилия", value=ic_clean, inline=True)
            log_embed.add_field(name="Static ID", value=f"`{static_clean}`", inline=True)
            log_embed.add_field(name="Срок / Дата", value=days_clean, inline=True)
            log_embed.add_field(name="Причина", value=reason_clean, inline=False)
            if role_notices:
                log_embed.add_field(name="Роли", value="\n".join(role_notices), inline=False)
            log_embed.set_footer(text=f"Traur Family • {now_str}")
            await send_log_embed(self.bot, log_embed)

            reply = f"Отпуск **#{vac_id}** оформлен на **{days_clean}**!"
            if role_notices:
                reply += "\n" + "\n".join(role_notices)
            await interaction.followup.send(reply, ephemeral=True)

        except Exception as exc:
            logging.exception("Ошибка при оформлении отпуска для %s: %s", interaction.user, exc)
            await interaction.followup.send(
                f"Не удалось оформить отпуск: `{type(exc).__name__}: {exc}`",
                ephemeral=True,
            )


class VacationPanelView(discord.ui.View):
    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Взять отпуск",
        emoji="🏖️",
        style=discord.ButtonStyle.primary,
        custom_id="traur_open_vacation",
    )
    async def open_vacation(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        staff_roles = _get_vacation_role_ids()
        if staff_roles and not has_any_role(interaction.user, staff_roles):
            main_ids = _get_main_role_ids()
            has_member_role = any(
                isinstance(interaction.user, discord.Member) and interaction.user.get_role(rid) is not None
                for rid in main_ids
            )
            if not has_member_role and isinstance(interaction.user, discord.Member) and len(interaction.user.roles) <= 1:
                await interaction.response.send_message(
                    "Оформлять отпуск могут только участники сервера/семьи **Traur**.",
                    ephemeral=True,
                )
                return

        await interaction.response.send_modal(VacationModal(self.bot))

    @discord.ui.button(
        label="Вернуться / отменить",
        emoji="↩️",
        style=discord.ButtonStyle.secondary,
        custom_id="traur_cancel_vacation",
    )
    async def cancel_vacation(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return

        await interaction.response.defer(ephemeral=True)

        try:
            async with aiosqlite.connect(DB_PATH) as db:
                cols, _ = await _prepare_vacations_tables(db)
                has_saved = "saved_roles" in cols
                has_status = "status" in cols
                select_cols = "id, ic_name, static_id, days" + (", saved_roles" if has_saved else "")
                where_clause = "WHERE user_id = ?" + (" AND status = 'active'" if has_status else "")
                async with db.execute(
                    f"SELECT {select_cols} FROM vacations {where_clause} ORDER BY id DESC LIMIT 1",
                    (interaction.user.id,),
                ) as cur:
                    row = await cur.fetchone()

            if not row:
                await interaction.followup.send("У тебя нет активного отпуска для отмены или возврата.", ephemeral=True)
                return

            vac_id = int(row[0] or 0)
            ic_name = str(row[1] or "")
            static_id = str(row[2] or "")
            days = str(row[3] or "")
            saved_raw = str(row[4] or "[]") if has_saved else "[]"

            try:
                parsed_ids = json.loads(saved_raw)
                saved_role_ids = [int(x) for x in parsed_ids if isinstance(x, (int, str)) and str(x).isdigit()]
            except Exception:
                saved_role_ids = []

            vac_role_id = _get_vacation_role_id()
            vac_role = guild.get_role(vac_role_id) if vac_role_id else None

            role_notices: list[str] = []
            if vac_role is not None and vac_role in interaction.user.roles and guild.me is not None:
                if vac_role < guild.me.top_role:
                    try:
                        await interaction.user.remove_roles(vac_role, reason=f"Возврат из отпуска #{vac_id}")
                        role_notices.append(f"Снята роль отпуска: {vac_role.mention}")
                    except (discord.Forbidden, discord.HTTPException):
                        pass

            restored_roles: list[discord.Role] = []
            if guild.me is not None:
                for rid in saved_role_ids:
                    role = guild.get_role(rid)
                    if role is not None and not role.is_default() and not role.managed and role < guild.me.top_role:
                        if role not in interaction.user.roles:
                            restored_roles.append(role)

            if restored_roles:
                try:
                    await interaction.user.add_roles(*restored_roles, reason=f"Возврат из отпуска #{vac_id}")
                    role_notices.append(f"Возвращено ролей: **{len(restored_roles)}**")
                except (discord.Forbidden, discord.HTTPException):
                    role_notices.append("Не удалось вернуть часть ролей (проверь права бота).")

            async with aiosqlite.connect(DB_PATH) as db:
                cols, _ = await _prepare_vacations_tables(db)
                if "status" in cols:
                    await db.execute(
                        "UPDATE vacations SET status = 'returned' WHERE id = ?",
                        (vac_id,),
                    )
                await db.commit()

            if interaction.message is not None:
                await _record_panel_message(guild.id, interaction.message.channel.id, interaction.message.id)
            await _refresh_all_panels(self.bot, guild)

            now_str = datetime.datetime.now().strftime("%d.%m.%Y %H:%M")
            log_embed = discord.Embed(
                title=f"↩️ Отпуск #{vac_id} завершён / отменён — TRAUR FAMILY",
                color=discord.Color.green(),
            )
            log_embed.set_thumbnail(url=interaction.user.display_avatar.url)
            log_embed.add_field(name="Участник", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
            log_embed.add_field(name="Имя Фамилия / Static", value=f"{ic_name} / `{static_id}`", inline=True)
            log_embed.add_field(name="Срок был", value=days or "—", inline=True)
            if role_notices:
                log_embed.add_field(name="Роли", value="\n".join(role_notices), inline=False)
            log_embed.set_footer(text=f"Traur Family • {now_str}")
            await send_log_embed(self.bot, log_embed)

            reply = f"Отпуск **#{vac_id}** завершён/отменён!"
            if role_notices:
                reply += "\n" + "\n".join(role_notices)
            await interaction.followup.send(reply, ephemeral=True)

        except Exception as exc:
            logging.exception("Ошибка при возврате/отмене отпуска для %s: %s", interaction.user, exc)
            await interaction.followup.send(
                f"Не удалось отменить отпуск: `{type(exc).__name__}: {exc}`",
                ephemeral=True,
            )


class VacationsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _send_panel_to_channel(self, guild: discord.Guild, channel: discord.TextChannel | None) -> discord.TextChannel | None:
        target_ch = channel
        if target_ch is None and isinstance(CHANNEL_IDS, dict):
            for key in ("vacations_panel", "vacations", "vacation", "leave_panel", "leave"):
                cid = CHANNEL_IDS.get(key)
                if isinstance(cid, int) and cid > 0:
                    ch = guild.get_channel(cid)
                    if isinstance(ch, discord.TextChannel):
                        target_ch = ch
                        break

        if not isinstance(target_ch, discord.TextChannel):
            return None

        emb = await _build_vacation_embed()
        msg = await target_ch.send(embed=emb, view=VacationPanelView(self.bot))
        await _record_panel_message(guild.id, target_ch.id, msg.id)
        return target_ch

    @app_commands.command(name="setup_vacations", description="Отправить панель отпусков в выбранный канал")
    @app_commands.describe(channel="Канал, куда нужно отправить панель отпусков")
    async def setup_vacations(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if interaction.guild is None:
            return

        is_admin = bool(
            isinstance(interaction.user, discord.Member)
            and interaction.user.guild_permissions.administrator
        )
        if not is_admin:
            await interaction.response.send_message("Команда доступна только администраторам.", ephemeral=True)
            return

        sent_ch = await self._send_panel_to_channel(interaction.guild, channel)
        if sent_ch is None:
            await interaction.response.send_message(
                "Укажи канал в аргументе `channel` команды `/setup_vacations`.",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(f"Панель отпусков отправлена в {sent_ch.mention}.", ephemeral=True)

    @commands.command(name="setup_vacations")
    @commands.has_permissions(administrator=True)
    async def setup_vacations_prefix(
        self,
        ctx: commands.Context,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if ctx.guild is None:
            return
        target = channel or (ctx.channel if isinstance(ctx.channel, discord.TextChannel) else None)
        sent_ch = await self._send_panel_to_channel(ctx.guild, target)
        if sent_ch is None:
            await ctx.reply("Укажи канал: `!setup_vacations #канал`", mention_author=False)
            return
        await ctx.reply(f"Панель отпусков отправлена в {sent_ch.mention}.", mention_author=False)


async def setup(bot: commands.Bot) -> None:
    bot.add_view(VacationPanelView(bot))
    await bot.add_cog(VacationsCog(bot))