from sqlalchemy import create_engine, Column, Integer, String, Boolean, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker, Session
from config import DATABASE_URL

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine)


@event.listens_for(engine, "connect")
def set_wal_mode(dbapi_conn, _):
    dbapi_conn.execute("PRAGMA journal_mode=WAL")


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    telegram_id = Column(Integer, unique=True, nullable=False, index=True)
    email = Column(String, nullable=False)
    encrypted_password = Column(String, nullable=False)
    imap_host = Column(String, nullable=False, default="imap.yandex.ru")
    active = Column(Boolean, default=True)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _migrate()


def _migrate() -> None:
    with engine.connect() as conn:
        try:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN imap_host VARCHAR NOT NULL DEFAULT 'imap.yandex.ru'"
            ))
            conn.commit()
        except Exception:
            pass  # column already exists


def upsert_user(telegram_id: int, email: str, encrypted_password: str, imap_host: str) -> "User":
    with SessionLocal() as session:
        user = session.query(User).filter_by(telegram_id=telegram_id).first()
        if user:
            user.email = email
            user.encrypted_password = encrypted_password
            user.imap_host = imap_host
            user.active = True
        else:
            user = User(
                telegram_id=telegram_id,
                email=email,
                encrypted_password=encrypted_password,
                imap_host=imap_host,
            )
            session.add(user)
        session.commit()
        session.refresh(user)
        return user


def get_user(telegram_id: int) -> "User | None":
    with SessionLocal() as session:
        return session.query(User).filter_by(telegram_id=telegram_id).first()


def get_all_active_users() -> list["User"]:
    with SessionLocal() as session:
        return session.query(User).filter_by(active=True).all()


def deactivate_user(telegram_id: int) -> None:
    with SessionLocal() as session:
        user = session.query(User).filter_by(telegram_id=telegram_id).first()
        if user:
            user.active = False
            session.commit()


def delete_user(telegram_id: int) -> bool:
    with SessionLocal() as session:
        user = session.query(User).filter_by(telegram_id=telegram_id).first()
        if user:
            session.delete(user)
            session.commit()
            return True
        return False
