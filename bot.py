import asyncio
import logging
import os
import sys

import discord
from discord import app_commands
from discord.ext import commands

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config
from config import BOT_TOKEN
from databases import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

EXTENSIONS = [
    "applications",
    "vacations",
    "archives",
    "plus_mp",
    "moderation_shop",
    "points_review",
]

intents = discord.Intents.default()
intents.members = True
intents.message_content = True


class TraurBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix="/", intents=intents)
        self._guild_synced_once = False

    async def setup_hook(self) -> None:
        await init_db()

        async def on_tree_error(
            interaction: discord.Interaction,
            error: app_commands.AppCommandError,
        ) -> None:
            logging.exception("Ошибка слеш-команды '%s': %s", interaction.command, error)
            msg = f"Ошибка выполнения команды: `{error}`"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

        self.tree.on_error = on_tree_error

        for ext in EXTENSIONS:
            try:
                await self.load_extension(ext)
                logging.info("Модуль '%s' успешно загружен.", ext)
            except Exception:
                logging.exception("Ошибка загрузки модуля '%s':", ext)

        guild_id = getattr(config, "GUILD_ID", None)
        if isinstance(guild_id, int) and guild_id > 0:
            guild_obj = discord.Object(id=guild_id)
            try:
                self.tree.copy_global_to(guild=guild_obj)
                synced = await self.tree.sync(guild=guild_obj)
                logging.info(
                    "Синхронизировано %d команд для guild %s: %s",
                    len(synced),
                    guild_id,
                    [c.name for c in synced],
                )
            except Exception:
                logging.exception("Ошибка синхронизации для guild %s:", guild_id)

        try:
            synced_global = await self.tree.sync()
            logging.info(
                "Глобально синхронизировано %d команд: %s",
                len(synced_global),
                [c.name for c in synced_global],
            )
        except Exception:
            logging.exception("Ошибка глобальной синхронизации команд:")

    async def on_ready(self) -> None:
        if not self._guild_synced_once:
            self._guild_synced_once = True
            for guild in self.guilds:
                try:
                    self.tree.copy_global_to(guild=guild)
                    synced = await self.tree.sync(guild=guild)
                    logging.info(
                        "Обновлено %d команд для сервера %s (%s).",
                        len(synced),
                        guild.name,
                        guild.id,
                    )
                except Exception:
                    logging.exception("Ошибка синхронизации для сервера %s:", guild.id)

        activity = discord.Activity(
            type=discord.ActivityType.listening,
            name="Traur Family",
            details="Traur Family",
            state="Капты/MCL/Рпшка и другие МП.",
        )
        await self.change_presence(status=discord.Status.online, activity=activity)
        logging.info("Бот %s в сети.", self.user)


async def main() -> None:
    bot = TraurBot()
    async with bot:
        await bot.start(BOT_TOKEN)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nБот остановлен.")