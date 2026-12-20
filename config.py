import os
import time
from zoneinfo import ZoneInfo

# Принудительно фиксируем московское время на уровне процесса (критично для VPS в Нидерландах)
TIMEZONE = os.getenv("TIMEZONE", "Europe/Moscow").strip() or "Europe/Moscow"
os.environ["TZ"] = TIMEZONE
if hasattr(time, "tzset"):
    time.tzset()

MSK = ZoneInfo(TIMEZONE)

# Токен подтягивается из поля/переменных окружения на сайте хостинга
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Путь к базе SQLite (можно переопределить через env DB_PATH при выносе на отдельный диск)
DB_PATH = os.getenv("DB_PATH", "traur_bot.db").strip() or "traur_bot.db"

ROLE_IDS = {
    "owner": 1557120530178515096,
    "moder_discord": 1574095880011784303,
    "dep_lead": 1574099919428390922,
    "high_finance": 1557809533353599117,
    "high": 1559685979575689388,
    "main_plus": 1574096790427537599,
    "main": 1557114620127223828,
    "test": 1557453557102411836,
    "traur": 1574102198923821176,
    "tier_checker": 1573701085376286840,
    "recruit": 1574098925231673344,
    "vacation": 1578476142585843712,
}

# Прямые алиасы ролей для совместимости между всеми модулями
OWNER_ROLE_ID = ROLE_IDS["owner"]
MODERATOR_ROLE_ID = ROLE_IDS["moder_discord"]
DEP_LEADER_ROLE_ID = ROLE_IDS["dep_lead"]
MAIN_ROLE_ID = ROLE_IDS["main"]
MAIN_PLUS_ROLE_ID = ROLE_IDS["main_plus"]
TEST_ROLE_ID = ROLE_IDS["test"]
VACATION_ROLE_ID = ROLE_IDS["vacation"]

HIGH_STAFF_ROLES = {
    ROLE_IDS["owner"],
    ROLE_IDS["moder_discord"],
    ROLE_IDS["dep_lead"],
    ROLE_IDS["high_finance"],
    ROLE_IDS["high"],
}
RECRUITER_ROLES = HIGH_STAFF_ROLES | {ROLE_IDS["recruit"]}
ARCHIVE_STAFF_ROLES = HIGH_STAFF_ROLES | {ROLE_IDS["tier_checker"]}
FINANCE_ROLES = HIGH_STAFF_ROLES | {ROLE_IDS["high_finance"]}

ACCEPT_APP_ROLES = [
    ROLE_IDS["traur"],
    ROLE_IDS["test"],
]

WARN_LIMIT = 3
EXEMPT_ON_WARN_WIPE = {
    ROLE_IDS["owner"],
}

CHANNEL_IDS = {
    "applications_feed": 1568319812877418627,
    "mp_tags": 1557829441286180904,
    "shop_archive_top": 1559696687839314000,
    "shop_orders": 1559696088061972510,
    "screenshot_review": 1559696088061972510,
    "archives_panel": 1580569227444752404,
    "vacations_review": 1578476482425135184,
    "logs": 1568319948529344653,
}

CATEGORY_IDS = {
    "applications": 1559690919933116587,
    "archives": 1573701641314631761,
}

ARCHIVE_THREADS = ["РП", "АРЕНА", "MCL", "КАПТЫ"]
ARCHIVE_INACTIVE_HOURS = 48

MP_SCHEDULE = [
    {
        "name": "Airdrop",
        "times": ["00:00", "04:00", "08:00", "12:00", "16:00", "20:00"],
        "days": None,
        "ping_30m": True,
        "label": "Каждые 4 часа по кругу (00:00, 04:00, 08:00, 12:00, 16:00, 20:00 МСК)",
    },
    {
        "name": "Диллеры",
        "times": ["10:45", "18:45"],
        "days": None,
        "ping_30m": True,
        "label": "Ежедневно в 10:45 и 18:45 МСК",
    },
    {
        "name": "Цеха",
        "times": ["14:45", "22:45"],
        "days": None,
        "ping_30m": True,
        "label": "Ежедневно в 14:45 и 22:45 МСК",
    },
    {
        "name": "Поставки",
        "times": [],
        "days": None,
        "ping_30m": False,
        "always_24_7": True,
        "label": "24/7 (без тега)",
    },
    {
        "name": "Капты",
        "times": [],
        "days": None,
        "ping_30m": False,
        "window_start": "15:00",
        "window_end": "21:00",
        "label": "Ежедневно с 15:00 до 21:00 МСК",
    },
    {
        "name": "Остров Кайо-Перико",
        "times": ["19:00"],
        "days": {1, 3, 6},
        "ping_30m": True,
        "window_end": "23:00",
        "label": "Вт, Чт, Вс с 19:00 до 23:00 МСК",
    },
    {
        "name": "Форт-Занкудо",
        "times": ["19:00"],
        "days": {0, 2, 4, 5},
        "ping_30m": True,
        "window_end": "23:00",
        "label": "Пн, Ср, Пт, Сб с 19:00 до 23:00 МСК",
    },
]