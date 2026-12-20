from datetime import datetime, timedelta
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import CHANNEL_IDS, DB_PATH, HIGH_STAFF_ROLES, MP_SCHEDULE, MSK
from databases import has_any_role

STATUS_LABELS = {
    "joined": "✅ Будут",
    "left": "❌ Не смогут",
    "question": "❓ Под вопросом",
    "checked_in": "📌 Отметились",
}


async def build_plus_embed(event_id: int) -> discord.Embed:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT title, time_label, created_by, is_open FROM plus_events WHERE id = ?",
            (event_id,),
        ) as cur:
            ev = await cur.fetchone()
        if not ev:
            return discord.Embed(title="Сбор не найден")
        title, time_label, created_by, is_open = ev

        grouped: dict[str, list[str]] = {k: [] for k in STATUS_LABELS}
        async with db.execute(
            "SELECT discord_id, status FROM plus_participants WHERE event_id = ?",
            (event_id,),
        ) as cur:
            for uid, st in await cur.fetchall():
                if st in grouped:
                    grouped[st].append(f"<@{uid}>")

    embed = discord.Embed(
        title=f"Сбор: {title}",
        description=f"**Время:** {time_label}\n**Создал:** <@{created_by}>\n**Статус:** {'Открыт' if is_open else 'Закрыт'}",
        color=discord.Color.gold() if is_open else discord.Color.dark_grey(),
    )
    for key, label in STATUS_LABELS.items():
        vals = grouped[key]
        embed.add_field(name=f"{label} ({len(vals)})", value=", ".join(vals)[:1000] if vals else "—", inline=False)
    return embed


class PlusView(discord.ui.View):
    def __init__(self, event_id: int) -> None:
        super().__init__(timeout=None)
        self.event_id = event_id

    async def _set_status(self, interaction: discord.Interaction, status: str) -> None:
        if interaction.guild is None:
            return
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT is_open FROM plus_events WHERE id = ?", (self.event_id,)) as cur:
                row = await cur.fetchone()
            if not row or not row[0]:
                await interaction.response.send_message("Этот сбор уже закрыт.", ephemeral=True)
                return

            await db.execute(
                """
                INSERT INTO plus_participants (event_id, discord_id, status, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(event_id, discord_id) DO UPDATE SET
                    status = excluded.status,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (self.event_id, interaction.user.id, status),
            )
            await db.commit()

        embed = await build_plus_embed(self.event_id)
        if interaction.message:
            await interaction.message.edit(embed=embed, view=self)
        await interaction.response.send_message(f"Статус обновлён: **{STATUS_LABELS[status]}**", ephemeral=True)

    @discord.ui.button(label="+ Буду", style=discord.ButtonStyle.success, custom_id="plus_join")
    async def btn_join(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._set_status(interaction, "joined")

    @discord.ui.button(label="- Не смогу", style=discord.ButtonStyle.danger, custom_id="plus_leave")
    async def btn_leave(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._set_status(interaction, "left")

    @discord.ui.button(label="? Под вопросом", style=discord.ButtonStyle.secondary, custom_id="plus_q")
    async def btn_q(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._set_status(interaction, "question")

    @discord.ui.button(label="Отметиться", style=discord.ButtonStyle.primary, custom_id="plus_checkin")
    async def btn_checkin(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._set_status(interaction, "checked_in")


class PlusMpCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._fired_mp_keys: set[str] = set()
        self.mp_scheduler.start()

    def cog_unload(self) -> None:
        self.mp_scheduler.cancel()

    @tasks.loop(seconds=30)
    async def mp_scheduler(self) -> None:
        now = datetime.now(MSK)
        today_key = now.strftime("%Y-%m-%d")
        hm_now = now.strftime("%H:%M")
        weekday = now.weekday()

        mp_ch = self.bot.get_channel(CHANNEL_IDS["mp_tags"])
        if not isinstance(mp_ch, discord.TextChannel):
            return

        for mp in MP_SCHEDULE:
            days = mp.get("days")
            if days is not None and weekday not in days:
                continue

            if mp.get("window_start") and mp.get("window_end"):
                ws = mp["window_start"]
                we = mp["window_end"]
                k_start = f"{today_key}:{mp['name']}:wstart:{ws}"
                if hm_now == ws and k_start not in self._fired_mp_keys:
                    self._fired_mp_keys.add(k_start)
                    await mp_ch.send(f"@everyone — можно бить капты! Окно открыто с **{ws}** до **{we} МСК**.")

                k_end = f"{today_key}:{mp['name']}:wend:{we}"
                if hm_now == we and k_end not in self._fired_mp_keys:
                    self._fired_mp_keys.add(k_end)
                    await mp_ch.send(f"Капт день окончен (**{we} МСК**).")
                continue

            if not mp.get("ping_30m"):
                continue

            for t_str in mp.get("times", []):
                hh, mm = map(int, t_str.split(":"))
                ev_dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
                ping_dt = ev_dt - timedelta(minutes=30)
                if hm_now == ping_dt.strftime("%H:%M"):
                    k = f"{today_key}:{mp['name']}:30m:{t_str}"
                    if k not in self._fired_mp_keys:
                        self._fired_mp_keys.add(k)
                        await mp_ch.send(f"@everyone — через **30 минут** (в **{t_str} МСК**) начнётся **{mp['name']}**!")

        for old in [x for x in self._fired_mp_keys if not x.startswith(today_key)]:
            self._fired_mp_keys.discard(old)

    @mp_scheduler.before_loop
    async def before_mp(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="plus", description="Создать сообщение сбора с кнопками для участников")
    @app_commands.describe(
        title="Название сбора / активности",
        time_label="Когда / через сколько (например: через 20 минут / 19:30 МСК)",
        channel="Куда отправить (если не указан — текущий канал)",
    )
    async def plus(
        self,
        interaction: discord.Interaction,
        title: str,
        time_label: str,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if not has_any_role(interaction.user, HIGH_STAFF_ROLES):
            await interaction.response.send_message("Создавать сбор `/plus` может только хай-состав.", ephemeral=True)
            return
        target_ch = channel or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target_ch is None:
            await interaction.response.send_message("Не удалось определить канал.", ephemeral=True)
            return

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "INSERT INTO plus_events (channel_id, created_by, title, time_label, is_open) VALUES (?, ?, ?, ?, 1)",
                (target_ch.id, interaction.user.id, title.strip(), time_label.strip()),
            ) as cur:
                event_id = cur.lastrowid
            await db.commit()

        embed = await build_plus_embed(event_id)
        msg = await target_ch.send(embed=embed, view=PlusView(event_id))
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE plus_events SET message_id = ? WHERE id = ?", (msg.id, event_id))
            await db.commit()

        await interaction.response.send_message(f"Сбор создан в {target_ch.mention}.", ephemeral=True)

    @app_commands.command(name="mp", description="Показать расписание мероприятий по МСК и обратный отсчёт")
    async def mp(self, interaction: discord.Interaction) -> None:
        now = datetime.now(MSK)
        weekday = now.weekday()

        lines: list[str] = []
        for item in MP_SCHEDULE:
            days = item.get("days")
            active_today = days is None or weekday in days
            day_badge = "Сегодня" if active_today else "Не сегодня"

            if item.get("always_24_7"):
                lines.append(f"• **{item['name']}** — 24/7 *(без тега)*")
                continue

            if item.get("window_start") and item.get("window_end"):
                lines.append(f"• **{item['name']}** — окно `{item['window_start']}–{item['window_end']} МСК` ({day_badge})")
                continue

            next_delta: timedelta | None = None
            next_time_str: str | None = None
            for offset_days in range(0, 8):
                check_day = now + timedelta(days=offset_days)
                if days is not None and check_day.weekday() not in days:
                    continue
                for t_str in item.get("times", []):
                    hh, mm = map(int, t_str.split(":"))
                    candidate = check_day.replace(hour=hh, minute=mm, second=0, microsecond=0)
                    if candidate > now:
                        next_delta = candidate - now
                        next_time_str = t_str if offset_days == 0 else f"{t_str} (+{offset_days}д)"
                        break
                if next_delta is not None:
                    break

            if next_delta is not None:
                mins = int(next_delta.total_seconds() // 60)
                h, m = divmod(mins, 60)
                left_str = f"{h}ч {m}м" if h else f"{m}м"
                lines.append(f"• **{item['name']}** — след. в `{next_time_str} МСК` (через **{left_str}**)")
            else:
                lines.append(f"• **{item['name']}** — {item['label']}")

        embed = discord.Embed(
            title="Мероприятия Traur (время МСК)",
            description="\n".join(lines),
            color=discord.Color.purple(),
        )
        embed.set_footer(text=f"Текущее время МСК: {now.strftime('%d.%m.%Y %H:%M:%S')}")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PlusMpCog(bot))