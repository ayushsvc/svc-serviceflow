"""Celery compatibility shim and safe broker initialization."""
from __future__ import annotations

import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)
SUPPORTED_CELERY_SCHEMES = ("redis://", "rediss://", "amqp://", "amqps://")


class _LocalTask:
    def __init__(self, func: Callable[..., Any]) -> None:
        self.func = func
        self.__name__ = getattr(func, "__name__", "task")

    def delay(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def apply_async(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.func(*args, **kwargs)


class DummyCeleryApp:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.conf = type("Conf", (), {"timezone": "UTC", "beat_schedule": {}})()

    def task(self, func: Callable[..., Any]) -> Any:
        return _LocalTask(func)

    def send_task(self, *args: Any, **kwargs: Any) -> Any:
        return None


def build_celery_app(broker_url: str | None = None) -> Any:
    """Build Celery when backed by a real broker, otherwise use a safe no-op shim."""
    if not broker_url or not broker_url.startswith(SUPPORTED_CELERY_SCHEMES):
        return DummyCeleryApp()
    try:
        from celery import Celery, Task

        class _SafeTask(Task):
            def apply_async(self, args=None, kwargs=None, **options):  # type: ignore[override]
                try:
                    return super().apply_async(args=args, kwargs=kwargs, **options)
                except Exception as exc:
                    logger.warning("Background task enqueue failed for %s: %s", self.name, exc)
                    return None

        app = Celery(
            "svc_service_desk",
            broker=broker_url,
            backend=broker_url,
            task_cls=_SafeTask,
            include=["app.workers.tasks"],
        )
        app.conf.timezone = "UTC"
        app.conf.beat_schedule = {
            "check-sla-breaches": {
                "task": "app.workers.tasks.check_sla_breaches",
                "schedule": 60.0,
            },
            "create-recurring-tickets": {
                "task": "app.workers.tasks.create_recurring_tickets",
                "schedule": 60.0,
            },
        }
        return app
    except ImportError:
        return DummyCeleryApp()


from app.core.config import get_settings

celery_app = build_celery_app(get_settings().redis_url)
