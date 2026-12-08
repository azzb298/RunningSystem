from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.errors import ApiError


def database_engine(url: str, **kwargs):
    parsed = make_url(url).set(drivername="postgresql+psycopg")
    connect_args = dict(kwargs.pop("connect_args", {}))
    connect_args["options"] = connect_args.get("options", "") + " -ctimezone=UTC"
    return create_engine(
        parsed,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args=connect_args,
        **kwargs,
    )


def db_session(request: Request):
    if not request.app.state.settings.database_url:
        raise ApiError(503, "DATABASE_UNCONFIGURED", "数据库未配置")
    if request.app.state.engine is None:
        with request.app.state.engine_lock:
            if request.app.state.engine is None:
                request.app.state.engine = database_engine(
                    request.app.state.settings.database_url
                )
    with Session(request.app.state.engine, expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
