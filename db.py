from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, create_engine, false, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

import config


# base class
class Base(DeclarativeBase):
    pass


# user table
class User(Base):
    __tablename__ = "users"

    # account
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))

    # mailboxes
    accounts: Mapped[list["MailAccount"]] = relationship(
        cascade="all, delete-orphan", order_by="MailAccount.id")

    # whatsapp
    wa_phone: Mapped[str] = mapped_column(String(30), default="")
    wa_apikey_enc: Mapped[str] = mapped_column(Text, default="")

    # notifications
    notify_channel: Mapped[str] = mapped_column(String(20), default="whatsapp")  # whatsapp/telegram
    tg_link_code: Mapped[str] = mapped_column(String(40), default="")
    tg_chat_id: Mapped[str] = mapped_column(String(30), default="")

    # ai model
    ai_provider: Mapped[str] = mapped_column(String(20), default="gemini")  # gemini/claude
    gemini_key_enc: Mapped[str] = mapped_column(Text, default="")
    anthropic_key_enc: Mapped[str] = mapped_column(Text, default="")

    # schedule
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    frequency: Mapped[str] = mapped_column(String(20), default="daily")  # daily/3 days/weekly
    send_hour: Mapped[int] = mapped_column(Integer, default=8)
    send_weekday: Mapped[int] = mapped_column(Integer, default=0)  # 0 = Monday
    timezone: Mapped[str] = mapped_column(String(50), default="Europe/Berlin")
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_scan: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # unsubscribe scan

    # features
    feat_attachments: Mapped[bool] = mapped_column(Boolean, default=True)
    feat_send_if_empty: Mapped[bool] = mapped_column(Boolean, default=False)

    # unsubscribe keeps
    keep_unsub: Mapped[str] = mapped_column(Text, default="", server_default="")


# mail account table
class MailAccount(Base):
    __tablename__ = "mail_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(100), default="")
    port: Mapped[int] = mapped_column(Integer, default=993)
    login: Mapped[str] = mapped_column(String(200), default="")
    password_enc: Mapped[str] = mapped_column(Text, default="")

    # university mail
    uni_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    uni_keep: Mapped[str] = mapped_column(Text, default="", server_default="")  # one per line
    uni_addrs: Mapped[str] = mapped_column(Text, default="", server_default="")  # own addresses, one per line

    # all details set
    @property
    def ready(self):
        return bool(self.host and self.login and self.password_enc)


# removed columns
OLD_COLUMNS = ("imap_host", "imap_port", "imap_user", "imap_password_enc", "feat_drafts", "style_profile",
               "feat_calendar", "calendar_type", "sensitivity", "summary_mode",
               "keep_delete")

# columns added later
NEW_COLUMNS = {
    "users": [("keep_unsub", "TEXT NOT NULL DEFAULT ''"), ("last_scan", "TIMESTAMP WITH TIME ZONE")],
    "mail_accounts": [("uni_mode", "BOOLEAN NOT NULL DEFAULT FALSE"), ("uni_keep", "TEXT NOT NULL DEFAULT ''"),
                      ("uni_addrs", "TEXT NOT NULL DEFAULT ''")],
}


# upgrade old database
def _migrate():
    # add new columns
    for table, columns in NEW_COLUMNS.items():
        present = {c["name"] for c in inspect(engine).get_columns(table)}
        for name, ddl in columns:
            if name not in present:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    have = {c["name"] for c in inspect(engine).get_columns("users")}
    old = set(OLD_COLUMNS) & have
    # copy mailbox
    if "imap_host" in old:
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO mail_accounts (user_id, host, port, login, password_enc) "
                "SELECT id, imap_host, imap_port, imap_user, imap_password_enc FROM users "
                "WHERE imap_host <> '' AND id NOT IN (SELECT user_id FROM mail_accounts)"))
    # drop old
    for name in old:
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE users DROP COLUMN {name}"))


# database engine
engine = create_engine(config.get("DATABASE_URL", "sqlite:///data.db"), pool_pre_ping=True)

# session factory
Session = sessionmaker(engine)

# create tables
Base.metadata.create_all(engine)
_migrate()