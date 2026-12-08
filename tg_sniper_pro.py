#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TG Sniper Pro v10.1 — Ultimate Edition 2026
Исправленные импорты PyQt6 + авто-захват юзернеймов
"""
import asyncio
import csv
import json
import logging
import platform
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, List, Tuple, Any

# ------------------------- PyQt6 (ПРАВИЛЬНЫЕ ИМПОРТЫ) -------------------------
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    # Окна и базовые виджеты
    QApplication, QMainWindow, QWidget, QDialog, QFrame, QGroupBox,
    # Раскладки
    QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout, QSplitter,
    # Навигация
    QTabWidget, QScrollArea, QStackedWidget, QStatusBar,
    # Ввод
    QLabel, QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox,
    QPushButton, QToolButton, QCheckBox, QRadioButton, QButtonGroup,
    QSlider, QPlainTextEdit,
    # Списки и таблицы
    QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem,
    QHeaderView, QProgressBar, QTableView,
    # Диалоги
    QMessageBox, QInputDialog, QFileDialog, QDialogButtonBox,
)
from qasync import QEventLoop, asyncSlot

# ------------------------- Telethon -------------------------
from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError, RPCError, UsernameNotOccupiedError,
    UsernameInvalidError, AuthKeyUnregisteredError,
    SessionPasswordNeededError, UsernameOccupiedError,
)
from telethon.tl.functions.contacts import ResolveUsernameRequest
from telethon.tl.functions.account import UpdateUsernameRequest

# Опциональные ошибки (могут отсутствовать в старых версиях)
try:
    from telethon.errors import PhoneNumberBannedError, UserDeactivatedBanError
except ImportError:
    class PhoneNumberBannedError(Exception):
        pass


    class UserDeactivatedBanError(Exception):
        pass

import threading

class TelethonWorker:
    """
    Изолирует Telethon в отдельный поток со своим asyncio-циклом.
    Решает проблему 'Cannot enter into task' в Python 3.14.
    """
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._initialized = True
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self.start()

    def start(self):
        self._thread = threading.Thread(target=self._run_loop, daemon=True,
                                        name="telethon-worker")
        self._thread.start()
        self._ready.wait(timeout=10)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    async def run(self, coro):
        """Запустить корутину в отдельном потоке и дождаться результата."""
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("TelethonWorker loop is closed")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return await asyncio.wrap_future(future)

    def stop(self):
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._loop.stop)


# Глобальный воркер — создаётся один раз
worker = TelethonWorker()


# =============================================================================
# КОНФИГУРАЦИЯ
# =============================================================================
class Config:
    VERSION = "10.1.0"

    SESSION_DIR = Path("sessions")
    RESULTS_DIR = Path("results")
    SNIPER_DIR = Path("sniper_catches")
    DB_FILE = Path("sniper_db.sqlite")
    LOG_FILE = Path("tg_sniper_pro.log")
    PROXY_FILE = Path("proxies.txt")
    SETTINGS_FILE = Path("app_settings.json")

    # Рабочие публичные API-ключи
    API_KEYS = [
        {"id": 2040, "hash": "b18441a1ff607e10a989891a5462e627", "name": "Telegram Desktop"},
        {"id": 611335, "hash": "d524b414d21f4d37f08684c1df41ac9c", "name": "Telegram Web K"},
        {"id": 2496, "hash": "8da85b0d5bfe62527e5b244c209159c3", "name": "Telegram Web Z"},
        {"id": 10840, "hash": "33c45224029d59cb3ad0c16134215aeb", "name": "Telegram iOS"},
        {"id": 6, "hash": "eb06d4abfb49dc3eeb1aeb98ae0f581e", "name": "Telegram Android"},
        {"id": 21724, "hash": "3e0cb5efcd52300aec5994fdfc5bdc16", "name": "Android X"},
        {"id": 2834, "hash": "68875f756c9b437a8b916ca3de215815", "name": "Telegram macOS"},
    ]

    USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{4,31}$")

    DEFAULT_THREADS = 3
    DEFAULT_DELAY = 0.3
    DEFAULT_INTERVAL = 15
    MAX_RETRIES = 3
    HISTORY_SIZE = 10  # сколько последних response_time хранить

    @classmethod
    def ensure_dirs(cls):
        for d in (cls.SESSION_DIR, cls.RESULTS_DIR, cls.SNIPER_DIR):
            d.mkdir(exist_ok=True)


def setup_logger() -> logging.Logger:
    lg = logging.getLogger("SniperPro")
    lg.setLevel(logging.DEBUG)
    if not lg.handlers:
        fh = logging.FileHandler(Config.LOG_FILE, encoding="utf-8")
        fh.setFormatter(logging.Formatter(
            "[%(asctime)s] %(levelname)-7s [%(funcName)s:%(lineno)d] %(message)s",
            "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(fh)

        ch = logging.StreamHandler()
        ch.setLevel(logging.WARNING)
        ch.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
        lg.addHandler(ch)
    return lg


logger = setup_logger()


# =============================================================================
# БАЗА ДАННЫХ
# =============================================================================
class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self._init_db()

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=10)
        c.execute("PRAGMA journal_mode=WAL")
        return c

    def _init_db(self):
        with self._conn() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    account_phone TEXT,
                    response_ms INTEGER DEFAULT 0,
                    checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_results_status ON results(status);
                CREATE TABLE IF NOT EXISTS catches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    claimed INTEGER DEFAULT 0,
                    caught_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.commit()

    def save_result(self, username, status, message, phone, ms):
        try:
            with self._conn() as conn:
                conn.execute("""
                    INSERT INTO results (username, status, message, account_phone, response_ms)
                    VALUES (?,?,?,?,?)
                    ON CONFLICT(username) DO UPDATE SET
                        status=excluded.status,
                        message=excluded.message,
                        account_phone=excluded.account_phone,
                        response_ms=excluded.response_ms,
                        checked_at=CURRENT_TIMESTAMP
                """, (username, status, message, phone, ms))
                conn.commit()
        except Exception as e:
            logger.error(f"DB save_result: {e}")

    def save_catch(self, username, claimed=False):
        try:
            with self._conn() as conn:
                conn.execute("""
                    INSERT INTO catches (username, claimed) VALUES (?,?)
                    ON CONFLICT(username) DO UPDATE SET claimed=excluded.claimed
                """, (username, 1 if claimed else 0))
                conn.commit()
        except Exception as e:
            logger.error(f"DB save_catch: {e}")

    def get_free_usernames(self, limit=50) -> List[Tuple[str, str]]:
        try:
            with self._conn() as conn:
                cur = conn.execute("""
                    SELECT username, checked_at FROM results
                    WHERE status='free' ORDER BY checked_at DESC LIMIT ?
                """, (limit,))
                return [(r[0], r[1]) for r in cur.fetchall()]
        except Exception as e:
            logger.error(f"DB get_free: {e}")
            return []

    def get_stats(self) -> Dict[str, Any]:
        try:
            with self._conn() as conn:
                total = conn.execute("SELECT COUNT(*) FROM results").fetchone()[0]
                free = conn.execute("SELECT COUNT(*) FROM results WHERE status='free'").fetchone()[0]
                taken = conn.execute("SELECT COUNT(*) FROM results WHERE status='taken'").fetchone()[0]
                catch = conn.execute("SELECT COUNT(*) FROM catches").fetchone()[0]
                avg = conn.execute("SELECT AVG(response_ms) FROM results").fetchone()[0] or 0
                return {"total": total, "free": free, "taken": taken,
                        "catches": catch, "avg_ms": int(avg)}
        except Exception as e:
            logger.error(f"DB stats: {e}")
            return {"total": 0, "free": 0, "taken": 0, "catches": 0, "avg_ms": 0}


# =============================================================================
# ЗВУК (в отдельном потоке, чтобы не блокировать UI)
# =============================================================================
class Sound:
    _enabled = True

    @classmethod
    def set_enabled(cls, v: bool):
        cls._enabled = v

    @staticmethod
    def _beep(freq, dur, repeat):
        try:
            if platform.system() == "Windows":
                import winsound
                for _ in range(repeat):
                    winsound.Beep(freq, dur)
                    time.sleep(0.03)
            else:
                for _ in range(repeat):
                    sys.stdout.write("\a");
                    sys.stdout.flush()
                    time.sleep(0.12)
        except Exception:
            pass

    @classmethod
    def play(cls, kind: str):
        if not cls._enabled:
            return
        presets = {"snipe": (1400, 350, 4), "success": (900, 180, 2),
                   "error": (350, 200, 2), "claim": (1800, 250, 5)}
        f, d, r = presets.get(kind, (1000, 200, 2))
        try:
            loop = asyncio.get_running_loop()
            loop.run_in_executor(None, cls._beep, f, d, r)
        except RuntimeError:
            # если вызов вне цикла (например, в тестах) — просто игнорируем
            pass


# =============================================================================
# ВАЛИДАТОР
# =============================================================================
class UsernameValidator:
    # Зарезервированные системные имена Telegram
    RESERVED = {
        "admin", "administrator", "support", "help", "info", "contact",
        "telegram", "tg", "tele", "tme", "bot", "bots",
        "channel", "channels", "group", "groups",
        "sticker", "stickers", "stickerpack", "theme", "themes",
        "username", "user", "null", "undefined",
        "root", "system", "moderator", "mod", "mods",
        "official", "verified", "premium",
        "login", "signin", "signup", "register", "logout",
        "api", "dev", "developer", "news", "blog", "about",
        "notify", "notifications", "alerts",
        "security", "privacy", "abuse", "report",
        "verify", "verification", "me", "self",
        "owner", "creator", "staff", "team", "company",
    }

    # Паттерны, которые почти всегда запрещены
    BANNED_PATTERNS = [
        re.compile(r"^telegram", re.I),  # начинается с telegram
        re.compile(r"^tg$", re.I),  # просто "tg"
        re.compile(r"(fuck|shit|nigg|porn|sex|xxx)", re.I),  # мат/порно
        re.compile(r"^admin", re.I),  # начинается с admin
        re.compile(r"^support", re.I),  # начинается с support
        re.compile(r"^bot\d*$", re.I),  # bot, bot1, bot123
    ]

    @staticmethod
    def is_reserved(username: str) -> bool:
        """Проверка на зарезервированное имя"""
        if username.lower() in UsernameValidator.RESERVED:
            return True
        for pat in UsernameValidator.BANNED_PATTERNS:
            if pat.search(username):
                return True
        return False

    @staticmethod
    def parse(raw: str, filters: Optional[Dict] = None) -> Tuple[List[str], List[str]]:
        """Расширенный парсер с фильтрацией зарезервированных"""
        tokens = re.split(r"[,\s\n;]+", raw.strip())
        valid, rejected, seen = [], [], set()

        filters = filters or {}
        min_len = filters.get("min_length", 5)
        max_len = filters.get("max_length", 32)
        pattern = filters.get("pattern")
        no_digits = filters.get("no_digits", False)
        no_underscores = filters.get("no_underscores", False)
        skip_reserved = filters.get("skip_reserved", True)  # по умолчанию пропускать

        compiled = None
        if pattern:
            try:
                compiled = re.compile(pattern)
            except re.error as e:
                logger.warning(f"Bad regex {pattern!r}: {e}")

        for t in tokens:
            if not t:
                continue
            clean = t.strip().lstrip("@").lower()
            if not clean:
                continue

            if not Config.USERNAME_RE.match(clean):
                rejected.append(f"{t.strip()} (формат)");
                continue

            if not (min_len <= len(clean) <= max_len):
                rejected.append(f"{t.strip()} (длина)");
                continue

            if no_digits and any(ch.isdigit() for ch in clean):
                rejected.append(f"{t.strip()} (цифры)");
                continue

            if no_underscores and "_" in clean:
                rejected.append(f"{t.strip()} (_)");
                continue

            if skip_reserved and UsernameValidator.is_reserved(clean):
                rejected.append(f"{t.strip()} (зарезерв.)");
                continue

            if compiled and not compiled.search(clean):
                rejected.append(f"{t.strip()} (паттерн)");
                continue

            if clean not in seen:
                seen.add(clean)
                valid.append(clean)

        return valid, rejected


# =============================================================================
# ПРОКСИ
# =============================================================================
class ProxyManager:
    def __init__(self, proxy_file: Path):
        self.proxy_file = proxy_file
        self.proxies: List[str] = []
        self._idx = 0
        self.load()

    def load(self):
        if self.proxy_file.exists():
            self.proxies = [l.strip() for l in
                            self.proxy_file.read_text(encoding="utf-8").splitlines() if l.strip()]
            logger.info(f"Загружено прокси: {len(self.proxies)}")

    def _save(self):
        self.proxy_file.write_text("\n".join(self.proxies), encoding="utf-8")

    def add(self, url: str) -> bool:
        if url and url not in self.proxies:
            self.proxies.append(url);
            self._save();
            return True
        return False

    def remove(self, url: str):
        if url in self.proxies:
            self.proxies.remove(url);
            self._save()

    def get_next(self) -> Optional[str]:
        if not self.proxies:
            return None
        p = self.proxies[self._idx % len(self.proxies)]
        self._idx += 1
        return p

    @staticmethod
    def to_telethon(url: str):
        """socks5://user:pass@host:port -> кортеж для Telethon"""
        try:
            from python_socks.sync import Proxy as _  # noqa
        except ImportError:
            pass
        m = re.match(r"^(socks5|http)://(?:(?P<u>[^:@]+):(?P<p>[^@]+)@)?(?P<h>[^:]+):(?P<port>\d+)$", url)
        if not m:
            return None
        return (m.group(1), m.group("h"), int(m.group("port")),
                m.group("u"), m.group("p"))


# =============================================================================
# АККАУНТ
# =============================================================================
class TGAccount:
    def __init__(self, session_path: Path, api_id: int, api_hash: str,
                 phone: str, proxy: Optional[str] = None):
        self.session_path = str(session_path)
        self.api_id = api_id
        self.api_hash = api_hash
        self.phone = phone
        self.proxy = proxy
        self.client: Optional[TelegramClient] = None
        self.me = None
        self.flood_until = 0.0
        self.success_count = 0
        self.error_count = 0
        self.response_times: List[float] = []

    def is_ready(self) -> bool:
        return (self.client is not None
                and self.client.is_connected()
                and self.me is not None
                and self.flood_until < time.time())

    def is_flooded(self) -> bool:
        return self.flood_until > time.time()

    def flood_left(self) -> int:
        return max(0, int(self.flood_until - time.time()))

    @property
    def label(self) -> str:
        if self.me:
            name = getattr(self.me, "first_name", "") or str(self.me.id)
            un = getattr(self.me, "username", None)
            base = f"{name} (@{un})" if un else name
            return f"{base} [{self.success_count}✓/{self.error_count}✗]"
        return f"{self.phone} (не подключён)"

    @property
    def avg_ms(self) -> float:
        return sum(self.response_times) / len(self.response_times) if self.response_times else 0.0

    def track(self, ms: float):
        self.response_times.append(ms)
        if len(self.response_times) > Config.HISTORY_SIZE:
            self.response_times.pop(0)

    async def disconnect(self):
        if self.client:
            try:
                await self.client.disconnect()
            except Exception as e:
                logger.warning(f"Disconnect {self.phone}: {e}")

    async def reconnect(self) -> bool:
        try:
            if self.client:
                await self.client.connect()
                if await self.client.is_user_authorized():
                    self.me = await self.client.get_me()
                    return True
        except Exception as e:
            logger.error(f"Reconnect {self.phone}: {e}")
        return False


# =============================================================================
# МЕНЕДЖЕР АККАУНТОВ
# =============================================================================
class AccountManager:
    STRATEGIES = ("round_robin", "least_loaded", "fastest")

    def __init__(self):
        self.accounts: List[TGAccount] = []
        self._idx = 0
        self._strategy = "round_robin"

    def add(self, acc: TGAccount) -> int:
        self.accounts.append(acc)
        return len(self.accounts) - 1

    def remove(self, idx: int) -> Optional[TGAccount]:
        if 0 <= idx < len(self.accounts):
            return self.accounts.pop(idx)
        return None

    def set_strategy(self, s: str):
        if s in self.STRATEGIES:
            self._strategy = s

    @property
    def strategy(self):
        return self._strategy

    def get_active(self) -> Optional[TGAccount]:
        now = time.time()
        ready = [a for a in self.accounts if a.is_ready() and a.flood_until < now]
        if not ready:
            return None
        n = len(ready)
        if self._strategy == "round_robin":
            acc = ready[self._idx % n]
            self._idx = (self._idx + 1) % n
            return acc
        if self._strategy == "least_loaded":
            return min(ready, key=lambda a: a.error_count)
        if self._strategy == "fastest":
            return min(ready, key=lambda a: a.avg_ms or float("inf"))
        return ready[0]

    def any_ready(self) -> bool:
        return any(a.is_ready() for a in self.accounts)

    def stats(self) -> Dict[str, Any]:
        return {
            "total": len(self.accounts),
            "ready": sum(1 for a in self.accounts if a.is_ready()),
            "flooded": sum(1 for a in self.accounts if a.is_flooded()),
            "success": sum(a.success_count for a in self.accounts),
            "errors": sum(a.error_count for a in self.accounts),
        }


# =============================================================================
# ЭКСПОРТ
# =============================================================================
class Exporter:
    @staticmethod
    def save_batch(results: List[Dict], fmt: str = "csv") -> Tuple[Path, int]:
        Config.ensure_dirs()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        free = sorted(r["username"] for r in results if r["status"] == "free")

        if fmt == "csv":
            path = Config.RESULTS_DIR / f"results_{ts}.csv"
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["username", "status", "message", "response_ms", "ts"])
                w.writeheader()
                w.writerows(sorted(results, key=lambda x: x["username"]))
        elif fmt == "json":
            path = Config.RESULTS_DIR / f"results_{ts}.json"
            path.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        elif fmt == "txt":
            path = Config.RESULTS_DIR / f"free_{ts}.txt"
            path.write_text("\n".join(f"@{u}" for u in free), encoding="utf-8")
        else:
            raise ValueError(f"Неизвестный формат: {fmt}")
        return path, len(free)

    @staticmethod
    def save_catch(username: str, claimed: bool = False) -> Path:
        Config.ensure_dirs()
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        status = "✅ ЗАХВАЧЕН НА ВАШ АККАУНТ" if claimed else "⚠️ СВОБОДЕН (не захвачен)"
        p = Config.SNIPER_DIR / f"caught_{ts}_{username}.txt"
        p.write_text(
            f"{status}\nЮзернейм: @{username}\n"
            f"Время: {datetime.now().isoformat()}\n"
            f"Ссылка: https://t.me/{username}\n",
            encoding="utf-8")
        return p


# =============================================================================
# УВЕДОМЛЕНИЯ (без внешних зависимостей)
# =============================================================================
class NotificationManager:
    def __init__(self):
        self.tg_token: Optional[str] = None
        self.tg_chat: Optional[str] = None
        self.discord_webhook: Optional[str] = None

    @property
    def enabled(self) -> bool:
        return bool((self.tg_token and self.tg_chat) or self.discord_webhook)

    def configure(self, tg_token="", tg_chat="", webhook=""):
        if tg_token: self.tg_token = tg_token
        if tg_chat:  self.tg_chat = tg_chat
        if webhook:  self.discord_webhook = webhook

    async def send(self, message: str):
        if not self.enabled:
            return
        tasks = []
        if self.tg_token and self.tg_chat:
            tasks.append(self._post(
                f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                {"chat_id": self.tg_chat, "text": message, "parse_mode": "HTML"}))
        if self.discord_webhook:
            tasks.append(self._post(self.discord_webhook, {"content": message}))
        await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    async def _post(url: str, payload: Dict):
        def _do():
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                return r.status

        try:
            await asyncio.to_thread(_do)
        except Exception as e:
            logger.error(f"Notification failed: {e}")


# =============================================================================
# КАСТОМНЫЕ ВИДЖЕТЫ
# =============================================================================
class GradientProgressBar(QProgressBar):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(22)
        self.setTextVisible(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet("""
            QProgressBar {
                border: 1px solid #45475a; border-radius: 11px;
                background: #181825; color: #cdd6f4;
                font-weight: bold; font-size: 11px;
            }
            QProgressBar::chunk {
                border-radius: 10px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #89b4fa, stop:0.5 #cba6f7, stop:1 #f38ba8);
            }
        """)


class NeonButton(QPushButton):
    PALETTE = {
        "blue": "#89b4fa", "green": "#a6e3a1", "red": "#f38ba8",
        "yellow": "#f9e2af", "purple": "#cba6f7", "gray": "#6c7086",
    }

    def __init__(self, text: str, color: str = "blue"):
        super().__init__(text)
        hexc = self.PALETTE.get(color, color)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(f"""
            QPushButton {{
                background: {hexc}; color: #11111b;
                border: 1px solid {hexc}; border-radius: 8px;
                padding: 8px 18px; font-weight: bold; font-size: 12px;
            }}
            QPushButton:hover {{ background: {hexc}cc; border-color: #cdd6f4; }}
            QPushButton:pressed {{ background: {hexc}88; }}
            QPushButton:disabled {{ background: #313244; color: #585b70;
                                    border-color: #45475a; }}
        """)


class GlassPanel(QFrame):
    """Стеклянная панель — теперь всегда имеет .body (layout)"""

    def __init__(self, title: Optional[str] = None):
        super().__init__()
        self.setObjectName("glass")
        self.setStyleSheet("""
            QFrame#glass {
                background: #262637;
                border: 1px solid #45475a;
                border-radius: 12px;
            }
            QFrame#glass QLabel, QFrame#glass QCheckBox,
            QFrame#glass QRadioButton { border: none; }
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 14)
        outer.setSpacing(8)

        if title:
            lbl = QLabel(title)
            lbl.setStyleSheet(
                "color:#89b4fa; font-weight:bold; font-size:13px;")
            outer.addWidget(lbl)

        # body теперь ВСЕГДА существует
        self.body = outer


class StatCard(QFrame):
    def __init__(self, title: str, accent: str = "#89b4fa"):
        super().__init__()
        self.setStyleSheet(f"""
            QFrame {{ background: #262637; border: 1px solid #45475a;
                     border-left: 4px solid {accent}; border-radius: 10px; }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        self.title = QLabel(title.upper())
        self.title.setStyleSheet(f"color:{accent}; font-size:10px; font-weight:bold; border:none;")
        self.value = QLabel("0")
        self.value.setStyleSheet("color:#cdd6f4; font-size:26px; font-weight:bold; border:none;")
        lay.addWidget(self.title)
        lay.addWidget(self.value)

    def set_value(self, v):
        self.value.setText(str(v))


# =============================================================================
# ГЛАВНОЕ ОКНО
# =============================================================================
class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"TG Sniper Pro v{Config.VERSION} — Ultimate 2026")
        self.resize(1380, 880)
        self.setMinimumSize(1150, 750)

        Config.ensure_dirs()

        self.manager = AccountManager()
        self.db = Database(Config.DB_FILE)
        self.proxy_manager = ProxyManager(Config.PROXY_FILE)
        self.notifier = NotificationManager()

        self._checker_task: Optional[asyncio.Task] = None
        self._sniper_task: Optional[asyncio.Task] = None
        self._running_results: List[Dict] = []
        self._sniper_caught = 0
        self._sniper_round = 0
        self._stats = {"checked": 0, "free": 0, "taken": 0}

        self._build_ui()
        self._apply_theme()
        self._load_settings()
        self._refresh_accounts_list()
        self._refresh_proxy_list()
        self._refresh_stats()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(2000)

    # ------------------------------ UI ------------------------------

    def _build_ui(self):
        self.setStatusBar(QStatusBar())
        self.statusBar().showMessage("Готов к работе. Добавьте аккаунт.")

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        root.addWidget(self._build_header())

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_dashboard(), "📊 Дашборд")
        self.tabs.addTab(self._build_accounts_tab(), "👤 Аккаунты")
        self.tabs.addTab(self._build_checker_tab(), "🔍 Чекер")
        self.tabs.addTab(self._build_sniper_tab(), "🔫 Снайпер")
        self.tabs.addTab(self._build_settings_tab(), "⚙️ Настройки")
        self.tabs.addTab(self._build_log_tab(), "📜 Лог")
        root.addWidget(self.tabs, 1)

        self.setCentralWidget(central)

    def _build_header(self) -> QWidget:
        w = QFrame()
        w.setStyleSheet("""
            QFrame { background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
                stop:0 #313244, stop:0.5 #45475a, stop:1 #313244);
                border-radius: 12px; }
        """)
        lay = QHBoxLayout(w)
        lay.setContentsMargins(18, 10, 18, 10)

        title = QLabel("⚡ TG SNIPER PRO")
        title.setStyleSheet("color:#89b4fa; font-size:20px; font-weight:900; background:transparent;")
        lay.addWidget(title)

        ver = QLabel(f"v{Config.VERSION} • Ultimate Edition")
        ver.setStyleSheet("color:#a6adc8; font-size:11px; background:transparent;")
        lay.addWidget(ver)
        lay.addStretch()

        self.hdr_accounts = QLabel("👤 0")
        self.hdr_free = QLabel("🟢 0")
        self.hdr_caught = QLabel("🎯 0")
        for l in (self.hdr_accounts, self.hdr_free, self.hdr_caught):
            l.setStyleSheet("color:#cdd6f4; font-size:14px; font-weight:bold; background:transparent;")
            lay.addWidget(l)
        return w

    # ---------- ДАШБОРД ----------

    def _build_dashboard(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(12)

        cards = QHBoxLayout()
        self.card_checked = StatCard("Проверено", "#89b4fa")
        self.card_free = StatCard("Свободно", "#a6e3a1")
        self.card_taken = StatCard("Занято", "#f38ba8")
        self.card_catches = StatCard("Поймано", "#f9e2af")
        self.card_avg = StatCard("Ср. отклик, мс", "#cba6f7")
        for c in (self.card_checked, self.card_free, self.card_taken,
                  self.card_catches, self.card_avg):
            cards.addWidget(c)
        lay.addLayout(cards)

        split = QSplitter(Qt.Orientation.Horizontal)

        # Аккаунты
        acc_panel = GlassPanel("👥 Состояние аккаунтов")
        acc_lay = QVBoxLayout()
        acc_lay.setContentsMargins(0, 0, 0, 0)
        self.dash_accounts = QListWidget()
        acc_lay.addWidget(self.dash_accounts)
        acc_panel.body.addLayout(acc_lay)
        split.addWidget(acc_panel)

        # Последние находки
        free_panel = GlassPanel("🟢 Последние свободные (из БД)")
        free_lay = QVBoxLayout()
        free_lay.setContentsMargins(0, 0, 0, 0)
        self.dash_free = QListWidget()
        free_lay.addWidget(self.dash_free)
        free_panel.body.addLayout(free_lay)
        split.addWidget(free_panel)

        split.setSizes([500, 500])
        lay.addWidget(split, 1)
        return w

    # ---------- АККАУНТЫ ----------

    def _build_accounts_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(12)

        # API
        api = GlassPanel("🔑 API-ключ (MTProto)")
        r = QHBoxLayout()
        self.api_combo = QComboBox()
        for k in Config.API_KEYS:
            self.api_combo.addItem(f"{k['name']}  ·  id={k['id']}", k)
        self.api_combo.addItem("🔧 Свой ключ", "custom")
        self.api_combo.currentIndexChanged.connect(self._toggle_custom_api)
        r.addWidget(self.api_combo, 2)

        self.custom_api = QWidget()
        cr = QHBoxLayout(self.custom_api)
        cr.setContentsMargins(0, 0, 0, 0)
        self.custom_id = QLineEdit();
        self.custom_id.setPlaceholderText("api_id")
        self.custom_hash = QLineEdit();
        self.custom_hash.setPlaceholderText("api_hash")
        cr.addWidget(self.custom_id, 1);
        cr.addWidget(self.custom_hash, 3)
        self.custom_api.setVisible(False)
        r.addWidget(self.custom_api, 3)
        api.body.addLayout(r)
        lay.addWidget(api)

        # Логин
        login = GlassPanel("➕ Подключение нового аккаунта")
        lr = QGridLayout()
        self.phone_input = QLineEdit()
        self.phone_input.setPlaceholderText("+79990000000")
        lr.addWidget(QLabel("📱 Телефон:"), 0, 0)
        lr.addWidget(self.phone_input, 0, 1)

        self.proxy_input = QComboBox()
        self.proxy_input.setEditable(True)
        self.proxy_input.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        lr.addWidget(QLabel("🌐 Прокси:"), 1, 0)
        lr.addWidget(self.proxy_input, 1, 1)

        self.btn_add = NeonButton("➕ Подключить", "green")
        self.btn_add.clicked.connect(self.on_add_account)
        lr.addWidget(self.btn_add, 0, 2, 2, 1)
        login.body.addLayout(lr)
        lay.addWidget(login)

        # Список
        lst = GlassPanel("👥 Подключённые аккаунты")
        self.accounts_list = QListWidget()
        lst.body.addWidget(self.accounts_list)

        br = QHBoxLayout()
        self.btn_remove = NeonButton("🗑 Удалить", "red")
        self.btn_reconnect = NeonButton("🔄 Переподключить", "yellow")
        self.btn_health = NeonButton("❤️ Health-check", "blue")
        self.btn_remove.clicked.connect(self.on_remove_account)
        self.btn_reconnect.clicked.connect(self.on_reconnect)
        self.btn_health.clicked.connect(self.on_health_check)
        br.addWidget(self.btn_remove);
        br.addWidget(self.btn_reconnect)
        br.addWidget(self.btn_health);
        br.addStretch()
        lst.body.addLayout(br)
        lay.addWidget(lst, 1)
        return w

    # ---------- ЧЕКЕР ----------

    def _build_checker_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        inp = GlassPanel("📝 Юзернеймы (пробел / запятая / новая строка)")
        self.checker_input = QPlainTextEdit()
        self.checker_input.setPlaceholderText("username1, username2, @username3 ...")
        self.checker_input.setMaximumHeight(130)
        inp.body.addWidget(self.checker_input)
        lay.addWidget(inp)

        opts = GlassPanel()
        orow = QHBoxLayout()
        orow.addWidget(QLabel("Потоков:"))
        self.spin_threads = QSpinBox();
        self.spin_threads.setRange(1, 20)
        self.spin_threads.setValue(Config.DEFAULT_THREADS)
        orow.addWidget(self.spin_threads)

        orow.addWidget(QLabel("Задержка (с):"))
        self.spin_delay = QDoubleSpinBox();
        self.spin_delay.setRange(0.0, 5.0)
        self.spin_delay.setSingleStep(0.1);
        self.spin_delay.setValue(Config.DEFAULT_DELAY)
        orow.addWidget(self.spin_delay)
        orow.addStretch()

        self.btn_check = NeonButton("▶ Проверить", "green")
        self.btn_check_stop = NeonButton("⏹ Стоп", "red")
        self.btn_check.clicked.connect(self.on_start_checker)
        self.btn_check_stop.clicked.connect(self.on_stop_checker)
        self.btn_check_stop.setEnabled(False)
        orow.addWidget(self.btn_check);
        orow.addWidget(self.btn_check_stop)
        opts.body.addLayout(orow)
        lay.addWidget(opts)

        self.progress = GradientProgressBar()
        lay.addWidget(self.progress)

        self.results_table = QTableWidget(0, 5)
        self.results_table.setHorizontalHeaderLabels(["#", "Юзернейм", "Статус", "Инфо", "мс"])
        hdr = self.results_table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.results_table.verticalHeader().setVisible(False)
        lay.addWidget(self.results_table, 1)

        exp = QHBoxLayout()
        self.btn_exp_csv = NeonButton("💾 CSV", "blue")
        self.btn_exp_json = NeonButton("💾 JSON", "blue")
        self.btn_exp_txt = NeonButton("💾 TXT (только free)", "green")
        for b, fmt in ((self.btn_exp_csv, "csv"), (self.btn_exp_json, "json"),
                       (self.btn_exp_txt, "txt")):
            b.clicked.connect(lambda _=False, f=fmt: self.on_export(f))
            b.setEnabled(False)
            exp.addWidget(b)
        exp.addStretch()
        lay.addLayout(exp)
        return w

    # ---------- СНАЙПЕР ----------

    def _build_sniper_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        inp = GlassPanel("🎯 Цели для охоты")
        self.sniper_input = QPlainTextEdit()
        self.sniper_input.setPlaceholderText("Отслеживаемые юзернеймы...")
        self.sniper_input.setMaximumHeight(110)
        inp.body.addWidget(self.sniper_input)
        lay.addWidget(inp)

        opts = GlassPanel("⚙️ Параметры охоты")
        grid = QGridLayout()

        grid.addWidget(QLabel("Интервал круга (с):"), 0, 0)
        self.spin_interval = QDoubleSpinBox()
        self.spin_interval.setRange(3, 3600);
        self.spin_interval.setValue(Config.DEFAULT_INTERVAL)
        grid.addWidget(self.spin_interval, 0, 1)

        grid.addWidget(QLabel("Потоков:"), 0, 2)
        self.spin_sniper_threads = QSpinBox()
        self.spin_sniper_threads.setRange(1, 10);
        self.spin_sniper_threads.setValue(2)
        grid.addWidget(self.spin_sniper_threads, 0, 3)

        grid.addWidget(QLabel("Макс. кругов (0=∞):"), 1, 0)
        self.spin_max_rounds = QSpinBox()
        self.spin_max_rounds.setRange(0, 100000);
        self.spin_max_rounds.setValue(0)
        grid.addWidget(self.spin_max_rounds, 1, 1)

        self.chk_auto_claim = QCheckBox("🎯 Авто-захват свободного юзернейма")
        self.chk_auto_claim.setChecked(False)
        grid.addWidget(self.chk_auto_claim, 1, 2, 1, 2)

        self.chk_sound = QCheckBox("🔊 Звук");
        self.chk_sound.setChecked(True)
        self.chk_notify = QCheckBox("📨 Уведомления")
        grid.addWidget(self.chk_sound, 2, 0)
        grid.addWidget(self.chk_notify, 2, 1)
        opts.body.addLayout(grid)
        lay.addWidget(opts)

        warn = QLabel("⚠ Авто-захват требует 5+ символов и может вызвать FloodWait. "
                      "Telegram ограничивает частую смену username.")
        warn.setStyleSheet("color:#f9e2af; font-size:11px;")
        warn.setWordWrap(True)
        lay.addWidget(warn)

        self.sniper_status = QLabel("Кругов: 0  |  Поймано: 0  |  Ожидание")
        self.sniper_status.setStyleSheet(
            "color:#89b4fa; font-size:16px; font-weight:bold; padding:8px;"
            "background:#262637; border-radius:8px;")
        lay.addWidget(self.sniper_status)

        btns = QHBoxLayout()
        self.btn_snipe = NeonButton("🔫 Начать охоту", "red")
        self.btn_snipe_stop = NeonButton("⏹ Стоп", "gray")
        self.btn_snipe.clicked.connect(self.on_start_sniper)
        self.btn_snipe_stop.clicked.connect(self.on_stop_sniper)
        self.btn_snipe_stop.setEnabled(False)
        btns.addWidget(self.btn_snipe);
        btns.addWidget(self.btn_snipe_stop);
        btns.addStretch()
        lay.addLayout(btns)

        logp = GlassPanel("📜 Журнал снайпера")
        self.sniper_log = QPlainTextEdit()
        self.sniper_log.setReadOnly(True)
        logp.body.addWidget(self.sniper_log)
        lay.addWidget(logp, 1)
        return w

    # ---------- НАСТРОЙКИ ----------

    def _build_settings_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setSpacing(12)

        # Фильтры
        f = GlassPanel("🔍 Фильтры юзернеймов")
        fg = QGridLayout()
        self.filter_min = QSpinBox();
        self.filter_min.setRange(5, 32);
        self.filter_min.setValue(5)
        self.filter_max = QSpinBox();
        self.filter_max.setRange(5, 32);
        self.filter_max.setValue(32)
        self.filter_pattern = QLineEdit()
        self.filter_pattern.setPlaceholderText("напр. ^crypto.*")
        self.chk_no_digits = QCheckBox("Без цифр")
        self.chk_no_underscores = QCheckBox("Без подчёркиваний")
        fg.addWidget(QLabel("Мин. длина:"), 0, 0);
        fg.addWidget(self.filter_min, 0, 1)
        fg.addWidget(QLabel("Макс. длина:"), 0, 2);
        fg.addWidget(self.filter_max, 0, 3)
        fg.addWidget(QLabel("Regex-паттерн:"), 1, 0);
        fg.addWidget(self.filter_pattern, 1, 3)
        fg.addWidget(self.chk_no_digits, 2, 0);
        fg.addWidget(self.chk_no_underscores, 2, 1)
        f.body.addLayout(fg)
        lay.addWidget(f)

        # Стратегия
        s = GlassPanel("⚖️ Стратегия распределения нагрузки")
        self.radio_rr = QRadioButton("Round-Robin — по кругу (равномерно)")
        self.radio_ll = QRadioButton("Least-Loaded — с минимальным числом ошибок")
        self.radio_fast = QRadioButton("Fastest — самый быстрый по среднему отклику")
        self.radio_rr.setChecked(True)
        s.body.addWidget(self.radio_rr)
        s.body.addWidget(self.radio_ll)
        s.body.addWidget(self.radio_fast)
        for rb, strat in ((self.radio_rr, "round_robin"),
                          (self.radio_ll, "least_loaded"),
                          (self.radio_fast, "fastest")):
            rb.toggled.connect(lambda on, st=strat: on and self._set_strategy(st))
        lay.addWidget(s)

        # Уведомления
        n = GlassPanel("📨 Уведомления о находках")
        ng = QGridLayout()
        self.tg_token_in = QLineEdit();
        self.tg_token_in.setPlaceholderText("Bot Token")
        self.tg_chat_in = QLineEdit();
        self.tg_chat_in.setPlaceholderText("Chat ID")
        self.webhook_in = QLineEdit();
        self.webhook_in.setPlaceholderText("Discord Webhook URL")
        ng.addWidget(QLabel("Telegram Bot Token:"), 0, 0);
        ng.addWidget(self.tg_token_in, 0, 1)
        ng.addWidget(QLabel("Telegram Chat ID:"), 1, 0);
        ng.addWidget(self.tg_chat_in, 1, 1)
        ng.addWidget(QLabel("Discord Webhook:"), 2, 0);
        ng.addWidget(self.webhook_in, 2, 1)
        btn_notify = NeonButton("💾 Сохранить", "green")
        btn_notify.clicked.connect(self._save_notifications)
        btn_test = NeonButton("🧪 Тест", "yellow")
        btn_test.clicked.connect(self._test_notifications)
        ng.addWidget(btn_notify, 3, 0);
        ng.addWidget(btn_test, 3, 1)
        n.body.addLayout(ng)
        lay.addWidget(n)

        # Прокси
        p = GlassPanel("🌐 Пул прокси (socks5://user:pass@host:port)")
        self.proxy_list = QListWidget()
        p.body.addWidget(self.proxy_list)
        pr = QHBoxLayout()
        btn_ap = NeonButton("➕ Добавить", "green")
        btn_rp = NeonButton("🗑 Удалить", "red")
        btn_ap.clicked.connect(self._add_proxy);
        btn_rp.clicked.connect(self._remove_proxy)
        pr.addWidget(btn_ap);
        pr.addWidget(btn_rp);
        pr.addStretch()
        p.body.addLayout(pr)
        lay.addWidget(p)

        # Прочее
        o = GlassPanel("🧩 Прочее")
        og = QGridLayout()
        self.chk_global_sound = QCheckBox("Глобальный звук при находках")
        self.chk_global_sound.setChecked(True)
        self.chk_auto_save = QCheckBox("Писать все результаты в SQLite")
        self.chk_auto_save.setChecked(True)
        og.addWidget(self.chk_global_sound, 0, 0)
        og.addWidget(self.chk_auto_save, 1, 0)
        o.body.addLayout(og)
        lay.addWidget(o)

        btns = QHBoxLayout()
        btn_save = NeonButton("💾 Сохранить все настройки", "blue")
        btn_save.clicked.connect(self._save_settings)
        btns.addWidget(btn_save);
        btns.addStretch()
        lay.addLayout(btns)

        lay.addStretch()
        scroll.setWidget(content)

        outer = QWidget()
        ol = QVBoxLayout(outer);
        ol.setContentsMargins(0, 0, 0, 0);
        ol.addWidget(scroll)
        return outer

    # ---------- ЛОГ ----------

    def _build_log_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(3000)
        lay.addWidget(self.log_view)

        r = QHBoxLayout()
        b_clear = NeonButton("🗑 Очистить", "red")
        b_clear.clicked.connect(self.log_view.clear)
        b_save = NeonButton("💾 Сохранить в файл", "blue")
        b_save.clicked.connect(self._save_log)
        r.addWidget(b_clear);
        r.addWidget(b_save);
        r.addStretch()
        lay.addLayout(r)
        return w

    def _apply_theme(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background:#1e1e2e; color:#cdd6f4;
                                   font-family:'Segoe UI', 'Inter', Arial, sans-serif; }
            QStatusBar { background:#181825; color:#a6adc8; border-top:1px solid #313244; }

            QTabWidget::pane { border:1px solid #45475a; border-radius:10px;
                               background:#1e1e2e; top:-1px; }
            QTabBar::tab { background:#313244; color:#a6adc8; padding:9px 20px;
                           margin-right:3px; border-top-left-radius:8px;
                           border-top-right-radius:8px; font-weight:bold; font-size:12px; }
            QTabBar::tab:selected { background:#89b4fa; color:#11111b; }
            QTabBar::tab:hover:!selected { background:#45475a; color:#cdd6f4; }

            QTextEdit, QPlainTextEdit, QLineEdit, QSpinBox, QDoubleSpinBox,
            QComboBox, QListWidget {
                background:#313244; border:1px solid #45475a; border-radius:7px;
                padding:6px; color:#cdd6f4; selection-background-color:#89b4fa;
                selection-color:#11111b;
            }
            QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus,
            QSpinBox:focus, QDoubleSpinBox:focus { border:1px solid #89b4fa; }

            QComboBox::drop-down { border:none; width:20px; }
            QComboBox QAbstractItemView { background:#313244; border:1px solid #89b4fa;
                                          selection-background-color:#45475a; color:#cdd6f4; }

            QTableWidget { background:#181825; gridline-color:#313244;
                           border:1px solid #45475a; border-radius:7px; }
            QHeaderView::section { background:#313244; color:#89b4fa; padding:8px;
                                   border:none; font-weight:bold; font-size:12px; }
            QTableCornerButton::section { background:#313244; border:none; }

            QCheckBox, QRadioButton { color:#cdd6f4; spacing:8px; font-size:12px;
                                      background:transparent; }
            QCheckBox::indicator, QRadioButton::indicator {
                width:16px; height:16px; border:1px solid #585b70;
                background:#313244;
            }
            QCheckBox::indicator { border-radius:4px; }
            QRadioButton::indicator { border-radius:9px; }
            QCheckBox::indicator:checked, QRadioButton::indicator:checked {
                background:#89b4fa; border-color:#89b4fa;
            }

            QSplitter::handle { background:#45475a; width:2px; }
            QScrollBar:vertical { background:#181825; width:10px; margin:0; }
            QScrollBar::handle:vertical { background:#45475a; border-radius:5px; min-height:24px; }
            QScrollBar::handle:vertical:hover { background:#89b4fa; }
            QScrollBar:horizontal { background:#181825; height:10px; margin:0; }
            QScrollBar::handle:horizontal { background:#45475a; border-radius:5px; min-width:24px; }
            QScrollBar::handle:horizontal:hover { background:#89b4fa; }
            QScrollBar::add-line, QScrollBar::sub-line { height:0; width:0; }
            QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }

            QToolTip { background:#313244; color:#cdd6f4; border:1px solid #89b4fa; padding:4px; }
        """)

    # ------------------------------ helpers ------------------------------

    def _log(self, msg: str, target: Optional[QPlainTextEdit] = None):
        target = target or self.log_view
        target.appendPlainText(f"[{datetime.now():%H:%M:%S}] {msg}")
        self.statusBar().showMessage(msg, 6000)

    async def _ask_text(self, title: str, label: str, password: bool = False) -> Optional[str]:
        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        dialog.setInputMode(QInputDialog.InputMode.TextInput)
        if password:
            dialog.setTextEchoMode(QLineEdit.EchoMode.Password)
        dialog.setStyleSheet(self.styleSheet())

        fut: asyncio.Future = asyncio.get_running_loop().create_future()

        def on_done(code):
            if fut.done(): return
            fut.set_result(dialog.textValue() if code == QInputDialog.DialogCode.Accepted else None)

        dialog.finished.connect(on_done)
        dialog.open()
        return await fut

    def _get_api_creds(self) -> Tuple[Optional[int], Optional[str]]:
        data = self.api_combo.currentData()
        if data == "custom":
            try:
                return int(self.custom_id.text().strip()), self.custom_hash.text().strip()
            except ValueError:
                QMessageBox.critical(self, "Ошибка", "api_id должен быть числом")
                return None, None
        return data["id"], data["hash"]

    def _toggle_custom_api(self, _=None):
        self.custom_api.setVisible(self.api_combo.currentData() == "custom")

    def _get_filters(self) -> Dict:
        return {
            "min_length": self.filter_min.value(),
            "max_length": self.filter_max.value(),
            "pattern": self.filter_pattern.text().strip() or None,
            "no_digits": self.chk_no_digits.isChecked(),
            "no_underscores": self.chk_no_underscores.isChecked(),
        }

    def _set_strategy(self, s: str):
        self.manager.set_strategy(s)
        self._log(f"⚖️ Стратегия балансировки: {s}")

    def _refresh_accounts_list(self):
        self.accounts_list.clear()
        self.dash_accounts.clear()
        for i, acc in enumerate(self.manager.accounts):
            if acc.is_ready():
                icon, extra = "🟢", ""
            elif acc.is_flooded():
                icon, extra = "🟡", f" — flood {acc.flood_left()}с"
            else:
                icon, extra = "🔴", " — offline"
            proxy = " 🌐" if acc.proxy else ""
            text = f"{icon} {acc.label}{proxy}{extra}"
            self.accounts_list.addItem(QListWidgetItem(text))
            self.dash_accounts.addItem(QListWidgetItem(text))

    def _refresh_proxy_list(self):
        self.proxy_list.clear()
        self.proxy_input.clear()
        self.proxy_input.addItem("Без прокси", "")
        for p in self.proxy_manager.proxies:
            self.proxy_list.addItem(p)
            self.proxy_input.addItem(p, p)

    def _refresh_stats(self):
        db = self.db.get_stats()
        ms = self.manager.stats()
        self.card_checked.set_value(db["total"])
        self.card_free.set_value(db["free"])
        self.card_taken.set_value(db["taken"])
        self.card_catches.set_value(db["catches"])
        self.card_avg.set_value(db["avg_ms"])

        self.hdr_accounts.setText(f"👤 {ms['ready']}/{ms['total']}")
        self.hdr_free.setText(f"🟢 {db['free']}")
        self.hdr_caught.setText(f"🎯 {db['catches']}")

        self.dash_free.clear()
        for un, ts in self.db.get_free_usernames(40):
            self.dash_free.addItem(QListWidgetItem(f"@{un}   ·   {ts}"))

    def _on_tick(self):
        self._refresh_stats()
        if self.manager.accounts:
            self._refresh_accounts_list()

    def _save_log(self):
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить лог", "log.txt", "Text (*.txt)")
        if path:
            Path(path).write_text(self.log_view.toPlainText(), encoding="utf-8")
            self._log(f"💾 Лог сохранён: {path}")

    # ------------------------- настройки persistence -------------------------

    def _save_settings(self):
        data = {
            "filters": self._get_filters(),
            "threads": self.spin_threads.value(),
            "delay": self.spin_delay.value(),
            "interval": self.spin_interval.value(),
            "sniper_threads": self.spin_sniper_threads.value(),
            "strategy": self.manager.strategy,
            "tg_token": self.tg_token_in.text(),
            "tg_chat": self.tg_chat_in.text(),
            "webhook": self.webhook_in.text(),
            "global_sound": self.chk_global_sound.isChecked(),
            "auto_save": self.chk_auto_save.isChecked(),
        }
        Config.SETTINGS_FILE.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        Sound.set_enabled(data["global_sound"])
        self._log("💾 Настройки сохранены")
        QMessageBox.information(self, "Готово", "Настройки сохранены")

    def _load_settings(self):
        if not Config.SETTINGS_FILE.exists():
            return
        try:
            d = json.loads(Config.SETTINGS_FILE.read_text(encoding="utf-8"))
            f = d.get("filters", {})
            self.filter_min.setValue(f.get("min_length", 5))
            self.filter_max.setValue(f.get("max_length", 32))
            self.filter_pattern.setText(f.get("pattern") or "")
            self.chk_no_digits.setChecked(f.get("no_digits", False))
            self.chk_no_underscores.setChecked(f.get("no_underscores", False))

            self.spin_threads.setValue(d.get("threads", Config.DEFAULT_THREADS))
            self.spin_delay.setValue(d.get("delay", Config.DEFAULT_DELAY))
            self.spin_interval.setValue(d.get("interval", Config.DEFAULT_INTERVAL))
            self.spin_sniper_threads.setValue(d.get("sniper_threads", 2))

            self.tg_token_in.setText(d.get("tg_token", ""))
            self.tg_chat_in.setText(d.get("tg_chat", ""))
            self.webhook_in.setText(d.get("webhook", ""))
            self.chk_global_sound.setChecked(d.get("global_sound", True))
            self.chk_auto_save.setChecked(d.get("auto_save", True))

            self.notifier.configure(d.get("tg_token", ""), d.get("tg_chat", ""),
                                    d.get("webhook", ""))
            Sound.set_enabled(d.get("global_sound", True))

            strat = d.get("strategy", "round_robin")
            {"round_robin": self.radio_rr, "least_loaded": self.radio_ll,
             "fastest": self.radio_fast}.get(strat, self.radio_rr).setChecked(True)
            self._log("📂 Настройки загружены")
        except Exception as e:
            logger.error(f"load_settings: {e}")

    def _save_notifications(self):
        self.notifier.configure(self.tg_token_in.text().strip(),
                                self.tg_chat_in.text().strip(),
                                self.webhook_in.text().strip())
        self._log("📨 Настройки уведомлений сохранены")
        QMessageBox.information(self, "Готово", "Уведомления настроены")

    @asyncSlot()
    async def _test_notifications(self):
        if not self.notifier.enabled:
            QMessageBox.warning(self, "Внимание", "Сначала укажите токен/chat или webhook")
            return
        await self.notifier.send("🧪 Тестовое сообщение от TG Sniper Pro")
        self._log("🧪 Тестовое уведомление отправлено")

    def _add_proxy(self):
        text, ok = QInputDialog.getText(self, "Прокси",
                                        "URL (socks5://user:pass@host:port):")
        if ok and text.strip():
            if self.proxy_manager.add(text.strip()):
                self._refresh_proxy_list()
                self._log(f"🌐 Прокси добавлен: {text.strip()}")

    def _remove_proxy(self):
        it = self.proxy_list.currentItem()
        if it:
            self.proxy_manager.remove(it.text())
            self._refresh_proxy_list()
            self._log("🗑 Прокси удалён")

    # ------------------------------ аккаунты ------------------------------

    @asyncSlot()
    async def on_add_account(self):
        api_id, api_hash = self._get_api_creds()
        if not api_id:
            return
        phone = self.phone_input.text().strip()
        if not phone:
            QMessageBox.warning(self, "Ошибка", "Введите номер телефона")
            return

        proxy_url = self.proxy_input.currentText().strip() or None
        proxy_tuple = ProxyManager.to_telethon(proxy_url) if proxy_url else None

        self.btn_add.setEnabled(False)
        self.statusBar().showMessage(f"Подключение {phone}…")

        session_path = Config.SESSION_DIR / f"acc_{phone.lstrip('+').replace(' ', '')}"
        client = TelegramClient(str(session_path), api_id, api_hash, proxy=proxy_tuple)

        try:
            # Подключение в отдельном потоке
            await worker.run(client.connect())

            async def check_auth():
                return await client.is_user_authorized()

            if not await worker.run(check_auth()):
                # Запрос кода
                async def send_code():
                    return await client.send_code_request(phone)

                await worker.run(send_code())

                self._log(f"📱 Код отправлен на {phone}")
                code = await self._ask_text("Код из Telegram", f"Код для {phone}:")
                if not code:
                    await worker.run(client.disconnect())
                    self._log("❌ Вход отменён")
                    return

                async def do_sign_in():
                    return await client.sign_in(phone, code.strip())

                try:
                    await worker.run(do_sign_in())
                except SessionPasswordNeededError:
                    pwd = await self._ask_text("2FA", "Облачный пароль:", password=True)
                    if not pwd:
                        await worker.run(client.disconnect())
                        return

                    async def do_sign_pwd():
                        return await client.sign_in(password=pwd)

                    await worker.run(do_sign_pwd())

            async def get_me():
                return await client.get_me()

            me = await worker.run(get_me())

            acc = TGAccount(session_path, api_id, api_hash, phone, proxy_url)
            acc.client, acc.me = client, me
            self.manager.add(acc)
            self._refresh_accounts_list()
            self._log(f"✅ Подключён: {acc.label}")
            self.phone_input.clear()
            Sound.play("success")

        except AuthKeyUnregisteredError:
            self._log("❌ Сессия повреждена — удалите файл .session")
            try:
                await worker.run(client.disconnect())
            except Exception:
                pass
        except PhoneNumberBannedError:
            self._log("❌ Номер заблокирован Telegram")
            try:
                await worker.run(client.disconnect())
            except Exception:
                pass
        except Exception as e:
            logger.error(f"Login error: {e}", exc_info=True)
            self._log(f"❌ Ошибка входа: {type(e).__name__}: {e}")
            try:
                await worker.run(client.disconnect())
            except Exception:
                pass
        finally:
            self.btn_add.setEnabled(True)

    @asyncSlot()
    async def on_remove_account(self):
        idx = self.accounts_list.currentRow()
        if idx < 0:
            return
        if self._checker_task or self._sniper_task:
            QMessageBox.warning(self, "Занято", "Сначала остановите активные задачи")
            return
        acc = self.manager.remove(idx)
        if acc:
            await acc.disconnect()
            self._refresh_accounts_list()
            self._log(f"🗑 Удалён аккаунт: {acc.phone}")

    @asyncSlot()
    async def on_reconnect(self):
        self._log("🔄 Переподключение аккаунтов…")
        for acc in self.manager.accounts:
            if not acc.is_ready():
                if await acc.reconnect():
                    self._log(f"✅ {acc.phone} переподключён")
                else:
                    self._log(f"❌ {acc.phone} не переподключился")
        self._refresh_accounts_list()

    @asyncSlot()
    async def on_health_check(self):
        if not self.manager.accounts:
            QMessageBox.information(self, "Инфо", "Нет аккаунтов для проверки")
            return
        self._log("❤️ Health-check запущен…")
        for acc in self.manager.accounts:
            if not acc.client:
                self._log(f"⚠ {acc.phone}: нет клиента");
                continue
            try:
                t0 = time.time()
                await acc.client.get_me()
                ms = (time.time() - t0) * 1000
                acc.track(ms)
                self._log(f"✅ {acc.phone}: {ms:.0f} мс")
            except FloodWaitError as e:
                acc.flood_until = time.time() + e.seconds + 3
                self._log(f"🟡 {acc.phone}: FloodWait {e.seconds}с")
            except Exception as e:
                self._log(f"❌ {acc.phone}: {type(e).__name__}: {e}")
        self._refresh_accounts_list()

    # ------------------------------ проверка ------------------------------

    async def _check_one(self, username: str) -> Dict:
        result = {"username": username, "status": "error", "message": "",
                  "response_ms": 0, "phone": "", "ts": datetime.now().isoformat()}

        for attempt in range(Config.MAX_RETRIES):
            acc = self.manager.get_active()
            if acc is None:
                result["message"] = "Нет доступных аккаунтов"
                await asyncio.sleep(0.5)
                continue

            result["phone"] = acc.phone
            t0 = time.time()

            # ← КЛЮЧЕВОЕ ИЗМЕНЕНИЕ: выполняем запрос в отдельном потоке
            async def do_resolve():
                return await acc.client(ResolveUsernameRequest(username))

            try:
                await worker.run(do_resolve())
                ms = (time.time() - t0) * 1000
                acc.success_count += 1
                acc.track(ms)
                result.update(status="taken", message="Занято", response_ms=int(ms))
                self._persist(username, result)
                return result

            except UsernameNotOccupiedError:
                ms = (time.time() - t0) * 1000
                acc.success_count += 1
                acc.track(ms)
                result.update(status="free", message="СВОБОДНО ✓", response_ms=int(ms))
                self._persist(username, result)
                return result

            except UsernameInvalidError:
                result.update(status="invalid", message="Недопустимое имя")
                return result

            except FloodWaitError as e:
                acc.flood_until = time.time() + e.seconds + 3
                acc.error_count += 1
                self._log(f"🟡 {acc.phone}: FloodWait {e.seconds}с (@{username})")
                await asyncio.sleep(0.05)
                continue

            except (AuthKeyUnregisteredError, UserDeactivatedBanError) as e:
                acc.error_count += 1
                result.update(status="error",
                              message=f"Аккаунт недоступен: {type(e).__name__}")
                self._refresh_accounts_list()
                return result

            except asyncio.CancelledError:
                raise

            except RPCError as e:
                acc.error_count += 1
                result.update(status="error", message=str(e)[:150])
                logger.error(f"RPC @{username}: {e}")
                return result

            except Exception as e:
                acc.error_count += 1
                result.update(status="error", message=f"{type(e).__name__}: {e}"[:150])
                return result

        result["message"] = "Исчерпаны попытки"
        return result

    def _persist(self, username: str, res: Dict):
        if not self.chk_auto_save.isChecked():
            return
        try:
            self.db.save_result(username, res["status"], res["message"],
                                res.get("phone", ""), res.get("response_ms", 0))
        except Exception as e:
            logger.error(f"persist: {e}")

    STATUS_MAP = {
        "free": ("✓ СВОБОДЕН", "#a6e3a1"),
        "taken": ("✗ ЗАНЯТ", "#f38ba8"),
        "invalid": ("? НЕДОПУСТ", "#6c7086"),
        "error": ("! ОШИБКА", "#eba0ac"),
        "claimed": ("★ ЗАХВАЧЕН", "#f9e2af"),
    }

    def _add_result_row(self, res: Dict):
        row = self.results_table.rowCount()
        self.results_table.insertRow(row)
        self.results_table.setItem(row, 0, QTableWidgetItem(str(row + 1)))
        self.results_table.setItem(row, 1, QTableWidgetItem(f"@{res['username']}"))

        text, color = self.STATUS_MAP.get(res["status"], (res["status"], "#cdd6f4"))
        it = QTableWidgetItem(text);
        it.setForeground(QColor(color))
        it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.results_table.setItem(row, 2, it)
        self.results_table.setItem(row, 3, QTableWidgetItem(res["message"]))
        self.results_table.setItem(row, 4, QTableWidgetItem(str(res.get("response_ms", 0))))

        if res["status"] == "free":
            for c in range(5):
                cell = self.results_table.item(row, c)
                if cell: cell.setBackground(QColor("#a6e3a122"))
        self.results_table.scrollToItem(self.results_table.item(row, 0))

    @asyncSlot()
    async def on_start_checker(self):
        if self._checker_task and not self._checker_task.done():
            return
        if not self.manager.any_ready():
            QMessageBox.warning(self, "Нет аккаунтов", "Сначала подключите аккаунт")
            return

        valid, rejected = UsernameValidator.parse(
            self.checker_input.toPlainText(), self._get_filters())

        if rejected:
            self._log(f"⚠ Отфильтровано {len(rejected)}: {', '.join(rejected[:6])}"
                      + ("…" if len(rejected) > 6 else ""))
        if not valid:
            QMessageBox.warning(self, "Пусто", "Нет валидных юзернеймов для проверки")
            return

        self.results_table.setRowCount(0)
        self._running_results = []
        self.progress.setRange(0, len(valid))
        self.progress.setValue(0)
        self.btn_check.setEnabled(False)
        self.btn_check_stop.setEnabled(True)
        for b in (self.btn_exp_csv, self.btn_exp_json, self.btn_exp_txt):
            b.setEnabled(False)

        self._log(f"▶ Старт проверки: {len(valid)} юзернеймов, "
                  f"{self.spin_threads.value()} потоков")

        self._checker_task = asyncio.create_task(self._run_checker(
            valid, self.spin_threads.value(), self.spin_delay.value()))

    async def _run_checker(self, usernames: List[str], threads: int, delay: float):
        sem = asyncio.Semaphore(threads)
        done, total = 0, len(usernames)

        async def wrapped(u: str) -> Dict:
            async with sem:
                res = await self._check_one(u)
                if res["status"] == "free":
                    Sound.play("success")
                return res

        tasks = [asyncio.create_task(wrapped(u)) for u in usernames]
        try:
            for coro in asyncio.as_completed(tasks):
                try:
                    res = await coro
                except asyncio.CancelledError:
                    continue
                except Exception as e:
                    logger.error(f"checker item: {e}")
                    continue
                done += 1
                self._running_results.append(res)
                self._add_result_row(res)
                self.progress.setValue(done)
                self._stats["checked"] += 1
                if res["status"] == "free": self._stats["free"] += 1
                if res["status"] == "taken": self._stats["taken"] += 1

                if delay > 0 and done % threads == 0:
                    await asyncio.sleep(delay)
        finally:
            for t in tasks:
                if not t.done(): t.cancel()
            self.btn_check.setEnabled(True)
            self.btn_check_stop.setEnabled(False)

            if self._running_results:
                free = sum(1 for r in self._running_results if r["status"] == "free")
                for b in (self.btn_exp_csv, self.btn_exp_json, self.btn_exp_txt):
                    b.setEnabled(True)
                self._log(f"✅ Готово: {total} проверено, свободно {free}")
                self.statusBar().showMessage(f"✅ Проверено {total}, свободно {free}", 15000)

    @asyncSlot()
    async def on_stop_checker(self):
        if self._checker_task:
            self._checker_task.cancel()
            self._log("⏹ Проверка остановлена пользователем")

    def on_export(self, fmt: str):
        if not self._running_results:
            return
        try:
            path, free = Exporter.save_batch(self._running_results, fmt)
            self._log(f"💾 Экспорт {fmt.upper()}: {path} (свободных: {free})")
            QMessageBox.information(self, "Экспорт",
                                    f"Файл: {path}\nСвободных: {free}")
        except Exception as e:
            logger.error(f"export: {e}", exc_info=True)
            QMessageBox.critical(self, "Ошибка", str(e))

    # ------------------------------ снайпер ------------------------------

    async def _claim(self, username: str) -> Tuple[bool, str]:
        """Попытка захватить свободный username в отдельном потоке."""
        for _ in range(2):
            acc = self.manager.get_active()
            if not acc:
                return False, "Нет активных аккаунтов"

            async def do_claim():
                return await acc.client(UpdateUsernameRequest(username))

            try:
                await worker.run(do_claim())
                acc.success_count += 1
                return True, f"Захвачен на {acc.phone}"
            except FloodWaitError as e:
                acc.flood_until = time.time() + e.seconds + 3
                self._log(f"🟡 Flood при захвате {acc.phone}: {e.seconds}с")
                continue
            except UsernameInvalidError:
                return False, "Недопустимое имя"
            except UsernameOccupiedError:
                return False, "Уже занят другим"
            except RPCError as e:
                return False, f"RPC: {str(e)[:100]}"
            except Exception as e:
                return False, f"{type(e).__name__}: {str(e)[:100]}"
        return False, "Исчерпаны попытки (flood)"

    @asyncSlot()
    async def on_start_sniper(self):
        if self._sniper_task and not self._sniper_task.done():
            return
        if not self.manager.any_ready():
            QMessageBox.warning(self, "Нет аккаунтов", "Сначала подключите аккаунт")
            return

        targets, _ = UsernameValidator.parse(
            self.sniper_input.toPlainText(), self._get_filters())
        if not targets:
            QMessageBox.warning(self, "Пусто", "Введите цели для охоты")
            return

        if self.chk_auto_claim.isChecked() and len(targets) != 1:
            r = QMessageBox.question(
                self, "Авто-захват",
                f"Авто-захват рекомендуется для 1 цели, у вас {len(targets)}. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if r != QMessageBox.StandardButton.Yes:
                return

        self._sniper_round = 0
        self._sniper_caught = 0
        self.sniper_log.clear()
        self.btn_snipe.setEnabled(False)
        self.btn_snipe_stop.setEnabled(True)

        self._log(f"🔫 Охота начата: {len(targets)} целей, "
                  f"интервал {self.spin_interval.value()}с")

        self._sniper_task = asyncio.create_task(self._sniper_loop(
            targets, self.spin_interval.value(), self.spin_sniper_threads.value(),
            self.spin_max_rounds.value()))

    async def _sniper_loop(self, targets, interval, threads, max_rounds):
        try:
            while True:
                self._sniper_round += 1
                if max_rounds and self._sniper_round > max_rounds:
                    self._log("🏁 Достигнут лимит кругов", self.sniper_log)
                    break

                self._log(f"🔍 Круг #{self._sniper_round} · {len(targets)} целей",
                          self.sniper_log)

                sem = asyncio.Semaphore(threads)

                async def wrapped(u):
                    async with sem:
                        return await self._check_one(u)

                tasks = [asyncio.create_task(wrapped(u)) for u in targets]
                try:
                    for coro in asyncio.as_completed(tasks):
                        try:
                            res = await coro
                        except asyncio.CancelledError:
                            continue
                        except Exception as e:
                            logger.error(f"sniper item: {e}")
                            continue

                        if res["status"] != "free":
                            continue

                        un = res["username"]
                        self._sniper_caught += 1
                        self.db.save_catch(un, claimed=False)

                        claimed, msg = False, ""
                        if self.chk_auto_claim.isChecked():
                            self._log(f"🎯 Попытка захвата @{un}…", self.sniper_log)
                            claimed, msg = await self._claim(un)
                            self.db.save_catch(un, claimed=claimed)

                        path = Exporter.save_catch(un, claimed)
                        Sound.play("claim" if claimed else "snipe")

                        status = "✅ ЗАХВАЧЕН" if claimed else "🎯 СВОБОДЕН"
                        self._log(f"{status}: @{un}"
                                  + (f" · {msg}" if msg else "")
                                  + f" → {path.name}", self.sniper_log)

                        self._add_result_row({**res,
                                              "status": "claimed" if claimed else "free",
                                              "message": msg or "СВОБОДНО"})

                        if self.chk_notify.isChecked():
                            await self.notifier.send(
                                f"<b>{'✅ ЗАХВАЧЕН' if claimed else '🎯 СВОБОДЕН'}</b>\n"
                                f"@{un}\nhttps://t.me/{un}\n{msg}")
                finally:
                    for t in tasks:
                        if not t.done(): t.cancel()

                self.sniper_status.setText(
                    f"Кругов: {self._sniper_round}  |  "
                    f"Поймано: {self._sniper_caught}  |  "
                    f"Следующий через {int(interval)}с")
                await asyncio.sleep(interval)

        except asyncio.CancelledError:
            self._log("⏹ Снайпер остановлен", self.sniper_log)
        finally:
            self.btn_snipe.setEnabled(True)
            self.btn_snipe_stop.setEnabled(False)
            self.sniper_status.setText(
                f"Кругов: {self._sniper_round}  |  Поймано: {self._sniper_caught}  |  Остановлен")

    @asyncSlot()
    async def on_stop_sniper(self):
        if self._sniper_task:
            self._sniper_task.cancel()

    # ------------------------------ выход ------------------------------

    def closeEvent(self, event):
        for t in (self._checker_task, self._sniper_task):
            if t and not t.done():
                t.cancel()

        # Остановка воркера
        try:
            async def shutdown():
                for acc in self.manager.accounts:
                    try:
                        await worker.run(acc.client.disconnect())
                    except Exception:
                        pass

            # Даём 2 секунды на корректное завершение
            import concurrent.futures
            loop = asyncio.new_event_loop()
            fut = asyncio.run_coroutine_threadsafe(shutdown(), worker._loop)
            try:
                fut.result(timeout=2)
            except Exception:
                pass
        except Exception:
            pass

        worker.stop()
        self._log("👋 Завершение работы")
        event.accept()


# =============================================================================
# ТОЧКА ВХОДА
# =============================================================================
def main():
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("TG Sniper Pro")
    app.setFont(QFont("Segoe UI", 10))

    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    win = MainWindow()
    win.show()

    with loop:
        loop.run_forever()


if __name__ == "__main__":
    main()
