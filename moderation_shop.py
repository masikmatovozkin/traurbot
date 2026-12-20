import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

from config import CHANNEL_IDS, DB_PATH, EXEMPT_ON_WARN_WIPE, FINANCE_ROLES, HIGH_STAFF_ROLES, WARN_LIMIT
from databases import ensure_user, has_any_role, send_log_embed


class ShopBuyButton(discord.ui.Button):
    def __init__(self, bot: commands.Bot, item_id: int, name: str, price_tp: int, stock: int | None) -> None:
        stock_txt = f" ({stock} шт.)" if stock is not None else ""
        label = f"Купить #{item_id}: {name} — {price_tp} TP{stock_txt}"[:80]
        super().__init__(label=label, style=discord.ButtonStyle.success, custom_id=f"traur_shop_buy_{item_id}")
        self.bot = bot
        self.item_id = item_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        await interaction.response.defer(ephemeral=True)
        await ensure_user(interaction.user.id)

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT name, price_tp, stock, active FROM shop_items WHERE id = ?",
                (self.item_id,),
            ) as cur:
                item = await cur.fetchone()
            if not item or not item[3]:
                await interaction.followup.send("Товар недоступен.", ephemeral=True)
                return
            name, price_tp, stock, _ = item
            if stock is not None and stock <= 0:
                await interaction.followup.send("Товар закончился.", ephemeral=True)
                return

            async with db.execute("SELECT tp_balance FROM users WHERE discord_id = ?", (interaction.user.id,)) as cur:
                u_row = await cur.fetchone()
            balance = u_row[0] if u_row else 0
            if balance < price_tp:
                await interaction.followup.send(f"Недостаточно TP: у тебя **{balance} TP**, нужно **{price_tp} TP**.", ephemeral=True)
                return

            await db.execute("UPDATE users SET tp_balance = tp_balance - ? WHERE discord_id = ?", (price_tp, interaction.user.id))
            if stock is not None:
                await db.execute("UPDATE shop_items SET stock = stock - 1 WHERE id = ?", (self.item_id,))

            async with db.execute(
                "INSERT INTO shop_orders (item_id, discord_id, price_tp, status) VALUES (?, ?, ?, 'pending')",
                (self.item_id, interaction.user.id, price_tp),
            ) as cur:
                order_id = cur.lastrowid
            await db.commit()

        orders_ch = interaction.guild.get_channel(CHANNEL_IDS["shop_orders"])
        if isinstance(orders_ch, discord.TextChannel):
            order_embed = discord.Embed(title=f"Покупка в магазине #{order_id}", color=discord.Color.blurple())
            order_embed.add_field(name="Покупатель", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
            order_embed.add_field(name="Товар", value=f"**{name}** (`#{self.item_id}`)", inline=True)
            order_embed.add_field(name="Списано", value=f"**{price_tp} TP**", inline=True)
            await orders_ch.send(embed=order_embed, view=ShopOrderView(self.bot, order_id, interaction.user.id, price_tp))

        await interaction.followup.send(f"Куплено **«{name}»** за **{price_tp} TP**! Заказ `#{order_id}` отправлен.", ephemeral=True)


class ShopOrderView(discord.ui.View):
    def __init__(self, bot: commands.Bot, order_id: int, buyer_id: int, price_tp: int) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.order_id = order_id
        self.buyer_id = buyer_id
        self.price_tp = price_tp

    @discord.ui.button(label="Выдано", style=discord.ButtonStyle.success, custom_id="traur_order_done")
    async def done_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_any_role(interaction.user, FINANCE_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE shop_orders SET status = 'fulfilled', handled_by = ? WHERE id = ?", (interaction.user.id, self.order_id))
            await db.commit()

        for item in self.children:
            item.disabled = True
        if interaction.message:
            emb = interaction.message.embeds[0].copy()
            emb.color = discord.Color.green()
            emb.add_field(name="Статус", value=f"✅ Выдано ({interaction.user.mention})", inline=False)
            await interaction.message.edit(embed=emb, view=self)
        await interaction.response.send_message("Заказ отмечен как выданный.", ephemeral=True)

    @discord.ui.button(label="Отменить и вернуть TP", style=discord.ButtonStyle.danger, custom_id="traur_order_refund")
    async def refund_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not has_any_role(interaction.user, FINANCE_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT status FROM shop_orders WHERE id = ?", (self.order_id,)) as cur:
                row = await cur.fetchone()
            if not row or row[0] != "pending":
                await interaction.response.send_message("Заказ уже обработан.", ephemeral=True)
                return

            await db.execute("UPDATE shop_orders SET status = 'refunded', handled_by = ? WHERE id = ?", (interaction.user.id, self.order_id))
            await db.execute("UPDATE users SET tp_balance = tp_balance + ? WHERE discord_id = ?", (self.price_tp, self.buyer_id))
            await db.commit()

        for item in self.children:
            item.disabled = True
        if interaction.message:
            emb = interaction.message.embeds[0].copy()
            emb.color = discord.Color.red()
            emb.add_field(name="Статус", value=f"↩️ Отменён, возвращено {self.price_tp} TP ({interaction.user.mention})", inline=False)
            await interaction.message.edit(embed=emb, view=self)
        await interaction.response.send_message(f"Заказ отменён, {self.price_tp} TP возвращены.", ephemeral=True)


class ModerationShopCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="warn", description="Выдать варн участнику (на 3 варне слетают роли)")
    @app_commands.describe(member="Участник", reason="Причина варна")
    async def warn(self, interaction: discord.Interaction, member: discord.Member, reason: str) -> None:
        if not has_any_role(interaction.user, HIGH_STAFF_ROLES):
            await interaction.response.send_message("Только для хай-состава.", ephemeral=True)
            return
        if interaction.guild is None:
            return

        await interaction.response.defer(ephemeral=True)
        await ensure_user(member.id)

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "INSERT INTO warns (discord_id, issued_by, reason, active) VALUES (?, ?, ?, 1)",
                (member.id, interaction.user.id, reason.strip()),
            ) as cur:
                warn_id = cur.lastrowid
            async with db.execute("SELECT COUNT(*) FROM warns WHERE discord_id = ? AND active = 1", (member.id,)) as cur:
                count_row = await cur.fetchone()
            active_warns = count_row[0] if count_row else 0
            await db.commit()

        wiped_roles: list[str] = []
        if active_warns >= WARN_LIMIT:
            bot_member = interaction.guild.me
            removable = [
                r for r in member.roles
                if r.id != interaction.guild.default_role.id
                and r.id not in EXEMPT_ON_WARN_WIPE
                and (bot_member is None or r < bot_member.top_role)
            ]
            if removable:
                await member.remove_roles(*removable, reason=f"Достигнут лимит {WARN_LIMIT}/{WARN_LIMIT} варнов")
                wiped_roles = [r.name for r in removable]

        emb = discord.Embed(title=f"⚠️ Варн #{warn_id} выдан", color=discord.Color.red())
        emb.add_field(name="Игрок", value=f"{member.mention} (`{member.id}`)", inline=False)
        emb.add_field(name="Выдал", value=interaction.user.mention, inline=True)
        emb.add_field(name="Активных варнов", value=f"**{active_warns}/{WARN_LIMIT}**", inline=True)
        emb.add_field(name="Причина", value=reason.strip(), inline=False)
        if active_warns >= WARN_LIMIT:
            emb.add_field(name="💥 Слёт ролей (3/3)", value=", ".join(wiped_roles) if wiped_roles else "Снимать было нечего", inline=False)
        await send_log_embed(self.bot, emb)

        await interaction.followup.send(
            f"Варн `#{warn_id}` выдан {member.mention}. Активных варнов: **{active_warns}/{WARN_LIMIT}**.",
            ephemeral=True,
        )

    @app_commands.command(name="unwarn", description="Снять варн по его ID")
    @app_commands.describe(warn_id="ID варна из /check")
    async def unwarn(self, interaction: discord.Interaction, warn_id: int) -> None:
        if not has_any_role(interaction.user, HIGH_STAFF_ROLES):
            await interaction.response.send_message("Только для хай-состава.", ephemeral=True)
            return
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("UPDATE warns SET active = 0 WHERE id = ? AND active = 1", (warn_id,))
            await db.commit()
        await interaction.response.send_message(
            f"Варн `#{warn_id}` снят." if cur.rowcount else "Активный варн с таким ID не найден.",
            ephemeral=True,
        )

    @app_commands.command(name="bl_add", description="Добавить в блеклист Traur")
    @app_commands.describe(
        reason="Причина",
        member="Участник Discord",
        static_id="Static ID",
        ic_name="Имя Фамилия",
        expires_at="Срок до даты (пусто = навсегда)",
    )
    async def bl_add(
        self,
        interaction: discord.Interaction,
        reason: str,
        member: discord.Member | None = None,
        static_id: str | None = None,
        ic_name: str | None = None,
        expires_at: str | None = None,
    ) -> None:
        if not has_any_role(interaction.user, HIGH_STAFF_ROLES):
            await interaction.response.send_message("Только для хай-состава.", ephemeral=True)
            return
        if member is None and not static_id and not ic_name:
            await interaction.response.send_message("Укажи участника, Static ID или Имя Фамилию.", ephemeral=True)
            return

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                """
                INSERT INTO blacklist (discord_id, static_id, ic_name, reason, added_by, expires_at, active)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    member.id if member else None,
                    static_id.strip() if static_id else None,
                    ic_name.strip() if ic_name else None,
                    reason.strip(),
                    interaction.user.id,
                    expires_at.strip() if expires_at else None,
                ),
            ) as cur:
                bl_id = cur.lastrowid
            await db.commit()

        await interaction.response.send_message(f"Запись добавлена в блеклист (`БС #{bl_id}`).", ephemeral=True)

    @app_commands.command(name="bl_remove", description="Снять запись из блеклиста по ID")
    @app_commands.describe(bl_id="ID записи в блеклисте")
    async def bl_remove(self, interaction: discord.Interaction, bl_id: int) -> None:
        if not has_any_role(interaction.user, HIGH_STAFF_ROLES):
            await interaction.response.send_message("Только для хай-состава.", ephemeral=True)
            return
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute("UPDATE blacklist SET active = 0 WHERE id = ? AND active = 1", (bl_id,))
            await db.commit()
        await interaction.response.send_message(
            f"Запись `БС #{bl_id}` снята." if cur.rowcount else "Активная запись не найдена.",
            ephemeral=True,
        )

    @app_commands.command(name="tp_give", description="Начислить TraurPoints (TP) игроку")
    @app_commands.describe(member="Участник", amount="Количество TP", reason="За что начислено")
    async def tp_give(self, interaction: discord.Interaction, member: discord.Member, amount: int, reason: str = "Актив") -> None:
        if not has_any_role(interaction.user, FINANCE_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        if amount <= 0:
            await interaction.response.send_message("Сумма должна быть больше 0.", ephemeral=True)
            return

        await ensure_user(member.id)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET tp_balance = tp_balance + ? WHERE discord_id = ?", (amount, member.id))
            async with db.execute("SELECT tp_balance FROM users WHERE discord_id = ?", (member.id,)) as cur:
                bal = (await cur.fetchone())[0]
            await db.commit()

        ch = self.bot.get_channel(CHANNEL_IDS["logs"])
        if isinstance(ch, discord.TextChannel):
            await ch.send(f"💎 {interaction.user.mention} выдал **{amount} TP** игроку {member.mention} (баланс: **{bal} TP**). Причина: {reason}")
        await interaction.response.send_message(f"Выдано **{amount} TP** для {member.mention}. Баланс: **{bal} TP**.", ephemeral=True)

    @app_commands.command(name="tp_take", description="Списать TraurPoints (TP) у игрока")
    @app_commands.describe(member="Участник", amount="Количество TP", reason="Причина")
    async def tp_take(self, interaction: discord.Interaction, member: discord.Member, amount: int, reason: str = "Списание") -> None:
        if not has_any_role(interaction.user, FINANCE_ROLES):
            await interaction.response.send_message("Недостаточно прав.", ephemeral=True)
            return
        if amount <= 0:
            await interaction.response.send_message("Сумма должна быть больше 0.", ephemeral=True)
            return

        await ensure_user(member.id)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE users SET tp_balance = MAX(0, tp_balance - ?) WHERE discord_id = ?", (amount, member.id))
            async with db.execute("SELECT tp_balance FROM users WHERE discord_id = ?", (member.id,)) as cur:
                bal = (await cur.fetchone())[0]
            await db.commit()

        await interaction.response.send_message(f"Списано до **{amount} TP** у {member.mention}. Баланс: **{bal} TP**.", ephemeral=True)

    @app_commands.command(name="tp_top", description="Топ игроков Traur по TraurPoints (TP)")
    async def tp_top(self, interaction: discord.Interaction) -> None:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT discord_id, ic_name, static_id, tp_balance FROM users WHERE tp_balance > 0 ORDER BY tp_balance DESC LIMIT 15"
            ) as cur:
                rows = await cur.fetchall()

        if not rows:
            await interaction.response.send_message("Пока ни у кого нет начисленных TP.", ephemeral=True)
            return

        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for idx, (uid, ic_name, sid, bal) in enumerate(rows):
            prefix = medals[idx] if idx < 3 else f"`#{idx + 1}`"
            tag = f" ({ic_name} | `{sid}`)" if ic_name or sid else ""
            lines.append(f"{prefix} <@{uid}>{tag} — **{bal} TP**")

        embed = discord.Embed(title="💎 Топ по TraurPoints (TP)", description="\n".join(lines), color=discord.Color.gold())
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="shop_add", description="Добавить товар в семейный магазин за TP")
    @app_commands.describe(name="Название", price_tp="Цена в TP", description="Описание", stock="Остаток (пусто = безлимит)")
    async def shop_add(
        self,
        interaction: discord.Interaction,
        name: str,
        price_tp: int,
        description: str = "Награда из магазина Traur",
        stock: int | None = None,
    ) -> None:
        if not has_any_role(interaction.user, FINANCE_ROLES):
            await interaction.response.send_message("Только для руководства / High Finance.", ephemeral=True)
            return
        if price_tp <= 0:
            await interaction.response.send_message("Цена должна быть больше 0.", ephemeral=True)
            return

        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "INSERT INTO shop_items (name, description, price_tp, stock, active) VALUES (?, ?, ?, ?, 1)",
                (name.strip(), description.strip(), price_tp, stock),
            ) as cur:
                item_id = cur.lastrowid
            await db.commit()

        await interaction.response.send_message(f"Товар **«{name}»** (`#{item_id}`) добавлен за **{price_tp} TP**.", ephemeral=True)

    @app_commands.command(name="shop", description="Открыть витрину магазина семьи Traur за TraurPoints (TP)")
    async def shop(self, interaction: discord.Interaction) -> None:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT id, name, description, price_tp, stock FROM shop_items WHERE active = 1 ORDER BY id ASC LIMIT 25"
            ) as cur:
                items = await cur.fetchall()

        if not items:
            await interaction.response.send_message("В магазине пока нет активных товаров.", ephemeral=True)
            return

        embed = discord.Embed(
            title="🛒 Семейный магазин Traur (валюта: TraurPoints / TP)",
            description="Нажми кнопку с товаром, чтобы купить его за свои **TP**.",
            color=discord.Color.dark_gold(),
        )
        view = discord.ui.View(timeout=180)
        for item_id, name, desc, price_tp, stock in items:
            stock_str = f"{stock} шт." if stock is not None else "∞"
            embed.add_field(name=f"#{item_id} — {name} (`{price_tp} TP` | остаток: {stock_str})", value=desc, inline=False)
            btn = ShopBuyButton(self.bot, item_id, name, price_tp, stock)
            btn.disabled = stock is not None and stock <= 0
            view.add_item(btn)

        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="check", description="Полное досье игрока: аватарка, TP, варны, БС, отпуск, архив, роли")
    @app_commands.describe(member="Участник Discord", static_id="Static ID игрока")
    async def check(
        self,
        interaction: discord.Interaction,
        member: discord.Member | None = None,
        static_id: str | None = None,
    ) -> None:
        if member is None and not static_id:
            member = interaction.user if isinstance(interaction.user, discord.Member) else None

        await interaction.response.defer()
        target_uid: int | None = member.id if member else None
        ic_name: str | None = None
        db_sid: str | None = static_id.strip() if static_id else None
        tp_bal = 0
        on_vac = 0
        vac_until: str | None = None

        async with aiosqlite.connect(DB_PATH) as db:
            if target_uid is not None:
                async with db.execute(
                    "SELECT ic_name, static_id, tp_balance, on_vacation, vacation_until FROM users WHERE discord_id = ?",
                    (target_uid,),
                ) as cur:
                    r = await cur.fetchone()
                if r:
                    ic_name, u_sid, tp_bal, on_vac, vac_until = r
                    db_sid = db_sid or u_sid
            elif db_sid:
                async with db.execute(
                    "SELECT discord_id, ic_name, static_id, tp_balance, on_vacation, vacation_until FROM users WHERE static_id = ?",
                    (db_sid,),
                ) as cur:
                    r2 = await cur.fetchone()
                if r2:
                    target_uid, ic_name, db_sid, tp_bal, on_vac, vac_until = r2

            if member is None and target_uid is not None and interaction.guild:
                member = interaction.guild.get_member(target_uid)

            warns_list: list[str] = []
            if target_uid is not None:
                async with db.execute(
                    "SELECT id, reason, created_at FROM warns WHERE discord_id = ? AND active = 1 ORDER BY id DESC",
                    (target_uid,),
                ) as cur:
                    for wid, reason, dt in await cur.fetchall():
                        warns_list.append(f"`#{wid}` {reason} *({dt[:10]})*")

            bl_list: list[str] = []
            async with db.execute(
                """
                SELECT id, reason, expires_at FROM blacklist
                WHERE active = 1 AND (
                    (? IS NOT NULL AND discord_id = ?)
                    OR (? IS NOT NULL AND static_id = ?)
                )
                """,
                (target_uid, target_uid, db_sid, db_sid),
            ) as cur:
                for bl_id, reason, exp in await cur.fetchall():
                    bl_list.append(f"`БС #{bl_id}` ({'до ' + exp if exp else 'навсегда'}): {reason}")

            arch_str = "Не создан"
            if target_uid is not None:
                async with db.execute(
                    "SELECT channel_id, weekly_hours, last_activity_at, notified_48h FROM archives WHERE discord_id = ?",
                    (target_uid,),
                ) as cur:
                    ar = await cur.fetchone()
                if ar:
                    ch_id, w_hrs, last_act, n48 = ar
                    warn_tag = " ⚠️ >48ч без актива" if n48 else ""
                    arch_str = f"<#{ch_id}> | Актив: **{w_hrs}** | Посл.: `{last_act[:16]}`{warn_tag}"

        user_obj: discord.abc.User | None = member
        if user_obj is None and target_uid is not None:
            try:
                user_obj = await self.bot.fetch_user(target_uid)
            except discord.NotFound:
                user_obj = None

        title = ic_name or (user_obj.display_name if user_obj else db_sid or "Игрок")
        embed = discord.Embed(
            title=f"Досье — {title}",
            color=discord.Color.red() if bl_list else discord.Color.gold(),
        )
        if user_obj:
            embed.set_thumbnail(url=user_obj.display_avatar.url)

        embed.add_field(name="Discord", value=f"{user_obj.mention} (`{user_obj.id}`)" if user_obj else f"`{target_uid or '—'}`", inline=True)
        embed.add_field(name="Имя Фамилия", value=ic_name or "—", inline=True)
        embed.add_field(name="Static ID", value=db_sid or "—", inline=True)

        embed.add_field(name="💎 TraurPoints", value=f"**{tp_bal} TP**", inline=True)
        embed.add_field(
            name="⚠️ Варны",
            value=f"**{len(warns_list)}/{WARN_LIMIT}**" + ("\n" + "\n".join(warns_list[:5]) if warns_list else ""),
            inline=True,
        )
        embed.add_field(name="🏖️ Отпуск", value=f"Да ({vac_until or 'срок не указан'})" if on_vac else "Нет", inline=True)

        embed.add_field(name="⛔ Блеклист", value="\n".join(bl_list[:5]) if bl_list else "Чист", inline=False)
        embed.add_field(name="📁 Личный архив", value=arch_str, inline=False)

        if member and interaction.guild:
            roles_str = ", ".join(r.mention for r in reversed(member.roles) if r.id != interaction.guild.default_role.id)
            embed.add_field(name="🎭 Роли", value=roles_str[:1000] or "Нет", inline=False)
        else:
            embed.add_field(name="🎭 Роли", value="Не на сервере", inline=False)

        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModerationShopCog(bot))