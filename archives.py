import asyncio
import logging
import re
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

import config
from config import ARCHIVE_STAFF_ROLES, CATEGORY_IDS, CHANNEL_IDS, DB_PATH
from databases import ensure_user, has_any_role, send_log_embed, slugify

ARCHIVE_PANEL_CHANNEL_ID = 1580569227444752404
SCREENSHOT_REVIEW_CHANNEL_ID = 1559696088061972510
GENERAL_LOG_CHANNEL_ID = 1568319948529344653

MAIN_ROLE_IDS: list[int] = [
    rid
    for rid in (
        getattr(config, "MAIN_ROLE_ID", 1557114620127223828),
        getattr(config, "MAIN_PLUS_ROLE_ID", 1574096790427537599),
    )
    if isinstance(rid, int) and rid > 0
]
TEST_ROLE_ID: int = int(getattr(config, "TEST_ROLE_ID", 1557453557102411836) or 0)

ARCHIVE_BANNER_URL = (
    "https://media.discordapp.net/attachments/1558413982979588157/"
    "1578734878776754196/2026-11-25_215059650_1.png"
    "?ex=6b1bde6e&is=6b1a8cee&hm=a03268c3b033188a9fbc04db49ee35defc2e14f6a1a8e369955d0f925b5f7706"
    "&format=webp&quality=lossless"
)

OWNER_CANDIDATES = ("owner_id", "user_id", "member_id", "discord_id")

ARCHIVE_BRANCHES: list[tuple[str, str, str]] = [
    ("мцл", "🎯 МЦЛ", "Откаты и материалы с МЦЛ — кидай сюда всё по этому направлению."),
    ("капты", "⚔️ Капты", "Откаты каптов, киллы, пуши и отчёты — скидывай сюда."),
    ("рп", "🎭 РП", "Скрины, откаты и ситуации по РП-движу — всё сюда."),
    ("арена", "🔫 Арена", "Откаты с арены, разминки и тренировки аима — сюда."),
]

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def is_image_attachment(att: discord.Attachment) -> bool:
    if att.content_type and att.content_type.lower().startswith("image/"):
        return True
    name_low = (att.filename or "").lower()
    return any(name_low.endswith(ext) for ext in IMAGE_EXTENSIONS)


async def send_general_log(bot: commands.Bot, guild: discord.Guild | None, embed: discord.Embed) -> None:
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


def _resolve_archive_category(guild: discord.Guild, bucket: str) -> discord.CategoryChannel | None:
    cat_map = CATEGORY_IDS if isinstance(CATEGORY_IDS, dict) else {}
    preferred_keys = (
        ["archives_main", "main_archives", "archive_main", "archives", "main"]
        if bucket == "main"
        else ["archives_test", "test_archives", "archive_test", "archives", "test"]
    )
    for key in preferred_keys:
        cid = cat_map.get(key)
        if isinstance(cid, int) and cid > 0:
            ch = guild.get_channel(cid)
            if isinstance(ch, discord.CategoryChannel):
                return ch

    for ch in guild.categories:
        name_low = ch.name.lower()
        if bucket in name_low or "архив" in name_low or "archive" in name_low:
            return ch
    return None


async def _prepare_archives_table(db: aiosqlite.Connection) -> tuple[set[str], list[dict[str, object]]]:
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS archives (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            bucket TEXT DEFAULT 'test',
            ic_name TEXT DEFAULT '',
            static_id TEXT DEFAULT '',
            weekly_hours INTEGER DEFAULT 0,
            last_activity_at TEXT DEFAULT CURRENT_TIMESTAMP,
            is_closed INTEGER DEFAULT 0
        )
        """
    )
    async with db.execute("PRAGMA table_info(archives)") as cur:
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

    if not any(c in cols for c in OWNER_CANDIDATES):
        await db.execute("ALTER TABLE archives ADD COLUMN owner_id INTEGER")
        cols.add("owner_id")
        info.append({"name": "owner_id", "type": "INTEGER", "notnull": False, "default": None, "pk": False})

    extra_columns: dict[str, str] = {
        "channel_id": "INTEGER",
        "bucket": "TEXT DEFAULT 'test'",
        "ic_name": "TEXT DEFAULT ''",
        "static_id": "TEXT DEFAULT ''",
        "weekly_hours": "INTEGER DEFAULT 0",
        "last_activity_at": "TEXT DEFAULT CURRENT_TIMESTAMP",
        "is_closed": "INTEGER DEFAULT 0",
    }
    for col_name, col_def in extra_columns.items():
        if col_name not in cols:
            await db.execute(f"ALTER TABLE archives ADD COLUMN {col_name} {col_def}")
            cols.add(col_name)
            info.append({"name": col_name, "type": col_def.split()[0], "notnull": False, "default": None, "pk": False})

    await db.commit()
    return cols, info


def _get_owner_column(cols: set[str]) -> str:
    for candidate in OWNER_CANDIDATES:
        if candidate in cols:
            return candidate
    return "owner_id"


def _fallback_value_for_column(col_meta: dict[str, object], note_text: str) -> object:
    col_name = str(col_meta["name"])
    col_type = str(col_meta["type"])
    if col_name == "weekly_hours":
        return 0
    if col_name in {"note", "notes", "comment", "description", "reason"}:
        return note_text
    if any(token in col_type for token in ("INT", "NUM", "REAL", "FLOA", "DOUB", "DEC")):
        return 0
    if "DATE" in col_type or "TIME" in col_type or col_name.endswith("_at"):
        return ""
    return ""


async def _create_branch_threads(
    archive_channel: discord.TextChannel,
    owner: discord.Member,
) -> list[str]:
    created_mentions: list[str] = []
    for thread_name, label, intro_text in ARCHIVE_BRANCHES:
        try:
            thread = await archive_channel.create_thread(
                name=thread_name,
                type=discord.ChannelType.public_thread,
                auto_archive_duration=10080,
                reason=f"Ветка {thread_name} для архива {owner}",
            )
            await thread.send(f"{owner.mention} — **{label}**. {intro_text}")
            created_mentions.append(f"• {label}: {thread.mention}")
            await asyncio.sleep(0.3)
        except (discord.Forbidden, discord.HTTPException) as exc:
            logging.warning("Не удалось создать ветку %s в %s: %s", thread_name, archive_channel.id, exc)
            created_mentions.append(f"• **{label}** — {intro_text}")
    return created_mentions


class CreateArchiveModal(discord.ui.Modal, title="Открыть личный архив Traur"):
    ic_name = discord.ui.TextInput(label="Имя Фамилия", placeholder="Например: Alexey Traur", max_length=80)
    static_id = discord.ui.TextInput(label="Static ID", placeholder="Например: 12345", max_length=20)
    note = discord.ui.TextInput(
        label="Комментарий / цель архива",
        placeholder="Например: откаты каптов, МЦЛ, РП и Арена",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=300,
    )

    def __init__(self, bot: commands.Bot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not isinstance(interaction.user, discord.Member):
            return

        has_test = TEST_ROLE_ID > 0 and interaction.user.get_role(TEST_ROLE_ID) is not None
        has_main = any(interaction.user.get_role(rid) is not None for rid in MAIN_ROLE_IDS)
        if not has_test and not has_main:
            await interaction.response.send_message(
                "Создавать архив могут только участники с ролями **Test**, **Main** или **Main+**.",
                ephemeral=True,
            )
            return

        bucket = "main" if has_main else "test"
        category = _resolve_archive_category(guild, bucket)
        if category is None:
            await interaction.response.send_message(
                f"Не найдена категория для архивов (`{bucket}`). Проверь `CATEGORY_IDS` в `config.py`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            async with aiosqlite.connect(DB_PATH) as db:
                cols, _ = await _prepare_archives_table(db)
                owner_col = _get_owner_column(cols)
                closed_cond = " AND is_closed = 0" if "is_closed" in cols else ""
                async with db.execute(
                    f"SELECT channel_id FROM archives WHERE {owner_col} = ?{closed_cond}",
                    (interaction.user.id,),
                ) as cur:
                    existing = await cur.fetchone()
                if existing and existing[0] is not None:
                    ch = guild.get_channel(int(existing[0]))
                    if isinstance(ch, discord.TextChannel):
                        await interaction.followup.send(f"У тебя уже есть открытый архив: {ch.mention}", ephemeral=True)
                        return

            overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                interaction.user: discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    create_public_threads=True,
                    send_messages_in_threads=True,
                    attach_files=True,
                    embed_links=True,
                    read_message_history=True,
                ),
            }
            if guild.me is not None:
                overwrites[guild.me] = discord.PermissionOverwrite(
                    view_channel=True,
                    send_messages=True,
                    manage_channels=True,
                    manage_threads=True,
                    create_public_threads=True,
                    send_messages_in_threads=True,
                    manage_messages=True,
                )
            for rid in ARCHIVE_STAFF_ROLES or []:
                role = guild.get_role(rid)
                if role:
                    overwrites[role] = discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        manage_threads=True,
                        send_messages_in_threads=True,
                        manage_messages=True,
                        read_message_history=True,
                    )

            clean_static = re.sub(r"[^0-9]", "", self.static_id.value) or "id"
            ch_name = f"архив-{slugify(self.ic_name.value, 'member')}-{clean_static}"
            archive_channel = await guild.create_text_channel(
                name=ch_name,
                category=category,
                overwrites=overwrites,
                reason=f"Личный архив {bucket.upper()} для {interaction.user}",
            )

            await ensure_user(interaction.user.id, self.ic_name.value.strip(), self.static_id.value.strip())

            archive_number = 0
            note_clean = self.note.value.strip()
            async with aiosqlite.connect(DB_PATH) as db:
                cols, col_info = await _prepare_archives_table(db)
                owner_col = _get_owner_column(cols)

                explicit_values: dict[str, object] = {
                    owner_col: interaction.user.id,
                    "channel_id": archive_channel.id,
                    "bucket": bucket,
                    "ic_name": self.ic_name.value.strip(),
                    "static_id": self.static_id.value.strip(),
                    "weekly_hours": 0,
                    "is_closed": 0,
                }
                if note_clean:
                    for n_col in ("note", "notes", "comment", "description"):
                        if n_col in cols:
                            explicit_values[n_col] = note_clean

                sql_parts_cols: list[str] = []
                sql_parts_vals: list[str] = []
                params: list[object] = []

                for meta in col_info:
                    c_name = str(meta["name"])
                    if bool(meta["pk"]) and "INT" in str(meta["type"]) and c_name != "channel_id":
                        continue
                    if c_name in explicit_values:
                        sql_parts_cols.append(c_name)
                        sql_parts_vals.append("?")
                        params.append(explicit_values[c_name])
                    elif c_name == "last_activity_at":
                        sql_parts_cols.append(c_name)
                        sql_parts_vals.append("CURRENT_TIMESTAMP")
                    elif bool(meta["notnull"]) and meta["default"] is None:
                        sql_parts_cols.append(c_name)
                        sql_parts_vals.append("?")
                        params.append(_fallback_value_for_column(meta, note_clean))

                query = f"INSERT INTO archives ({', '.join(sql_parts_cols)}) VALUES ({', '.join(sql_parts_vals)})"
                async with db.execute(query, tuple(params)) as cur:
                    raw_id = int(cur.lastrowid or 0)
                await db.commit()

                async with db.execute("SELECT COUNT(*) FROM archives") as cur:
                    cnt_row = await cur.fetchone()
                    total_cnt = int(cnt_row[0] or 0) if cnt_row else 0

                archive_number = total_cnt if raw_id <= 0 or raw_id > 10_000_000 else raw_id

            bucket_label = "MAIN / MAIN+ (Основа)" if bucket == "main" else "TEST (Тест-состав)"
            card = discord.Embed(
                title=f"📁 Личный архив #{archive_number} — {self.ic_name.value.strip()}",
                description=(
                    f"{interaction.user.mention}, вот твоя ветка — **сюда скидываешь короче всё** по своему активу в **Traur**!\n\n"
                    f"• **Твоя ветка состава:** `{bucket_label}`\n"
                    f"• **Имя Фамилия / Static:** `{self.ic_name.value.strip()}` / `{self.static_id.value.strip()}`\n"
                    f"• **Примечание:** {note_clean or 'Не указано'}\n\n"
                    "**Ветки по направлениям:**\n"
                    "• **🎯 МЦЛ** — откаты и отчёты с МЦЛ\n"
                    "• **⚔️ Капты** — откаты каптов, моменты и актив\n"
                    "• **🎭 РП** — откаты, скрины и РП-ситуации\n"
                    "• **🔫 Арена** — откаты с арены и стрельба\n\n"
                    "Заливай откаты, скрины и пруфы активности в соответствующие ветки ниже или прямо в канал — "
                    "по ним кураторы и хай-состав смотрят твой прогресс, повышают до **Main / Main+** и выдают **TraurPoints (TP)**."
                ),
                color=discord.Color.gold() if bucket == "main" else discord.Color.blue(),
            )
            card.set_thumbnail(url=interaction.user.display_avatar.url)
            card.set_footer(text="Traur Family • Личный архив: МЦЛ / Капты / РП / Арена")

            await archive_channel.send(content=interaction.user.mention, embed=card)
            branch_lines = await _create_branch_threads(archive_channel, interaction.user)

            branches_embed = discord.Embed(
                title="🗂️ Ветки твоего архива",
                description="\n".join(branch_lines),
                color=discord.Color.from_rgb(138, 43, 226),
            )
            await archive_channel.send(embed=branches_embed)

            log_embed = discord.Embed(title=f"📁 Открыт архив #{archive_number} ({bucket.upper()})", color=discord.Color.teal())
            log_embed.add_field(name="Владелец", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
            log_embed.add_field(
                name="Имя Фамилия / Static",
                value=f"{self.ic_name.value.strip()} / `{self.static_id.value.strip()}`",
                inline=True,
            )
            log_embed.add_field(name="Канал", value=archive_channel.mention, inline=True)
            await send_general_log(self.bot, guild, log_embed)

            await interaction.followup.send(f"Личный архив создан: {archive_channel.mention}", ephemeral=True)

        except Exception as exc:
            logging.exception("Ошибка при создании личного архива для %s: %s", interaction.user, exc)
            await interaction.followup.send(
                f"Не удалось создать архив: `{type(exc).__name__}: {exc}`",
                ephemeral=True,
            )


class ArchivePanelView(discord.ui.View):
    def __init__(self, bot: commands.Bot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Открыть личный архив",
        emoji="📁",
        style=discord.ButtonStyle.primary,
        custom_id="traur_open_archive",
    )
    async def open_archive(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_modal(CreateArchiveModal(self.bot))


class ArchivesCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return
        target_channel_id = (
            message.channel.parent_id
            if isinstance(message.channel, discord.Thread) and message.channel.parent_id is not None
            else message.channel.id
        )
        async with aiosqlite.connect(DB_PATH) as db:
            cols, _ = await _prepare_archives_table(db)
            closed_cond = " AND is_closed = 0" if "is_closed" in cols else ""
            async with db.execute(
                f"SELECT rowid FROM archives WHERE channel_id = ?{closed_cond}",
                (target_channel_id,),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                return

            if "last_activity_at" in cols:
                await db.execute(
                    "UPDATE archives SET last_activity_at = CURRENT_TIMESTAMP WHERE rowid = ?",
                    (row[0],),
                )
                await db.commit()

        if isinstance(message.channel, discord.Thread) and message.attachments:
            images = [att for att in message.attachments if is_image_attachment(att)]
            if images:
                review_ch = message.guild.get_channel(SCREENSHOT_REVIEW_CHANNEL_ID)
                review_view_cls = getattr(self.bot, "screenshot_review_view_cls", None)
                for img in images:
                    try:
                        file_for_thread = await img.to_file(spoiler=img.is_spoiler())
                        await message.channel.send(
                            content=f"📸 Скриншот от {message.author.mention}",
                            file=file_for_thread,
                        )
                    except (discord.HTTPException, discord.Forbidden):
                        pass

                    if isinstance(review_ch, discord.TextChannel):
                        try:
                            rev_emb = discord.Embed(
                                title="📸 Новый скриншот из архива",
                                description=(
                                    f"**Отправитель:** {message.author.mention} (`{message.author.id}`)\n"
                                    f"**Ветка:** {message.channel.mention} (`{message.channel.name}`)\n"
                                    f"**Архив:** <#{target_channel_id}>\n"
                                    f"**Комментарий:** {message.content.strip() or 'Без текста'}"
                                ),
                                color=discord.Color.from_rgb(59, 130, 246),
                            )
                            rev_emb.set_image(url=img.url)
                            rev_emb.set_footer(text=f"user_id={message.author.id}")
                            view = review_view_cls(self.bot) if callable(review_view_cls) else None
                            await review_ch.send(embed=rev_emb, view=view)
                        except (discord.HTTPException, discord.Forbidden):
                            pass

    @app_commands.command(name="setup_archives", description="Разместить панель создания личных архивов")
    @app_commands.describe(channel="Канал для размещения панели (по умолчанию канал архивов)")
    @app_commands.default_permissions(administrator=True)
    async def setup_archives(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if interaction.guild is None:
            return

        target_ch = channel
        if target_ch is None:
            resolved = interaction.guild.get_channel(ARCHIVE_PANEL_CHANNEL_ID)
            if isinstance(resolved, discord.TextChannel):
                target_ch = resolved
            elif isinstance(CHANNEL_IDS, dict):
                fallback_id = CHANNEL_IDS.get("archives_panel")
                if isinstance(fallback_id, int):
                    fallback_ch = interaction.guild.get_channel(fallback_id)
                    if isinstance(fallback_ch, discord.TextChannel):
                        target_ch = fallback_ch

        if target_ch is None:
            await interaction.response.send_message(
                f"Канал панели архивов (`{ARCHIVE_PANEL_CHANNEL_ID}`) не найден.",
                ephemeral=True,
            )
            return

        emb = discord.Embed(
            title="🗄️ ЛИЧНЫЕ АРХИВЫ УЧАСТНИКОВ — TRAUR FAMILY",
            description=(
                "Здесь каждый боец семьи **Traur** открывает свой личный архив, куда скидывает откаты, "
                "пруфы активности и материалы с семейных мероприятий на **Majestic RP**.\n\n"
                "**Ветки внутри каждого архива:**\n"
                "• **🎯 МЦЛ** — откаты и материалы с МЦЛ\n"
                "• **⚔️ Капты** — откаты каптов, киллы и актив\n"
                "• **🎭 РП** — откаты, скрины и РП-ситуации\n"
                "• **🔫 Арена** — откаты с арены и стрельба\n\n"
                "**Ветки состава при открытии:**\n"
                "• **`TEST`** — для новичков и игроков на проверке\n"
                "• **`MAIN / MAIN+`** — для основного состава\n\n"
                "👇 **Нажми «Открыть личный архив» ниже**, укажи **Имя Фамилию** и **Static ID** — бот сам создаст канал и ветки."
            ),
            color=discord.Color.from_rgb(59, 130, 246),
        )
        emb.set_image(url=ARCHIVE_BANNER_URL)
        emb.set_footer(text="Traur Family • Личные архивы: МЦЛ / Капты / РП / Арена")

        await target_ch.send(embed=emb, view=ArchivePanelView(self.bot))
        await interaction.response.send_message(f"Панель личных архивов отправлена в {target_ch.mention}.", ephemeral=True)

    @app_commands.command(name="close_archive", description="Закрыть и удалить личный архив")
    @app_commands.describe(reason="Причина закрытия архива")
    async def close_archive(self, interaction: discord.Interaction, reason: str = "Архив закрыт стаффом") -> None:
        if not has_any_role(interaction.user, ARCHIVE_STAFF_ROLES):
            await interaction.response.send_message("Закрывать архивы может только стафф/кураторы архивов.", ephemeral=True)
            return
        if not isinstance(interaction.channel, discord.TextChannel):
            return

        async with aiosqlite.connect(DB_PATH) as db:
            cols, _ = await _prepare_archives_table(db)
            owner_col = _get_owner_column(cols)
            closed_cond = " AND is_closed = 0" if "is_closed" in cols else ""
            async with db.execute(
                f"SELECT rowid, {owner_col}, bucket, ic_name, static_id FROM archives WHERE channel_id = ?{closed_cond}",
                (interaction.channel.id,),
            ) as cur:
                row = await cur.fetchone()
            if not row:
                await interaction.response.send_message("Этот канал не является открытым личным архивом.", ephemeral=True)
                return

            archive_id, owner_id, bucket, ic_name, static_id = row
            if "is_closed" in cols:
                await db.execute(
                    "UPDATE archives SET is_closed = 1 WHERE rowid = ?",
                    (archive_id,),
                )
            await db.commit()

        log_embed = discord.Embed(title=f"🔒 Закрыт архив #{archive_id} ({str(bucket).upper()})", color=discord.Color.orange())
        log_embed.add_field(name="Владелец", value=f"<@{owner_id}> (`{owner_id}`)", inline=False)
        log_embed.add_field(name="Имя Фамилия / Static", value=f"{ic_name} / `{static_id}`", inline=True)
        log_embed.add_field(name="Закрыл", value=interaction.user.mention, inline=True)
        log_embed.add_field(name="Причина", value=reason, inline=False)
        await send_general_log(self.bot, interaction.guild, log_embed)

        await interaction.response.send_message("Архив закрыт, запись ушла в логи. Канал удаляется...", ephemeral=True)
        await interaction.channel.delete(reason=f"Закрыт архив #{archive_id}: {reason}")


async def setup(bot: commands.Bot) -> None:
    bot.add_view(ArchivePanelView(bot))
    await bot.add_cog(ArchivesCog(bot))