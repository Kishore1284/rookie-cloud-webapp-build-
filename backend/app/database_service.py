"""
Enhanced database service with connection pooling, monitoring, and retry logic
"""
from typing import Optional, List, Any, Dict, AsyncIterator, Union
from contextlib import asynccontextmanager
import asyncio
from datetime import datetime
import structlog
from sqlalchemy.ext.asyncio import (
    create_async_engine,
    AsyncSession,
    async_sessionmaker,
    AsyncEngine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.engine.url import make_url, URL
from sqlalchemy import text, event
from .config import Settings

logger = structlog.get_logger("database")

class DatabaseService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.engine = create_async_engine(
            settings.database_url,
            poolclass=AsyncAdaptedQueuePool,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout,
            pool_pre_ping=True,  # Enable connection health checks
            echo=settings.debug
        )
        
        self.session_factory = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False
        )
        
        # Set up connection monitoring
        event.listen(self.engine.sync_engine, "checkout", self._connection_checkout)
        event.listen(self.engine.sync_engine, "checkin", self._connection_checkin)
        
        self.connection_stats = {
            "checkouts": 0,
            "checkins": 0,
            "active_connections": 0,
            "last_checkout": None,
            "last_checkin": None
        }

    def _connection_checkout(self, dbapi_connection, connection_record, connection_proxy):
        """Monitor connection checkouts"""
        self.connection_stats["checkouts"] += 1
        self.connection_stats["active_connections"] += 1
        self.connection_stats["last_checkout"] = datetime.utcnow()
        
        logger.info("db_connection_checkout",
            active_connections=self.connection_stats["active_connections"],
            total_checkouts=self.connection_stats["checkouts"]
        )

    def _connection_checkin(self, dbapi_connection, connection_record):
        """Monitor connection checkins"""
        self.connection_stats["checkins"] += 1
        self.connection_stats["active_connections"] -= 1
        self.connection_stats["last_checkin"] = datetime.utcnow()
        
        logger.info("db_connection_checkin",
            active_connections=self.connection_stats["active_connections"],
            total_checkins=self.connection_stats["checkins"]
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Get a database session with automatic cleanup"""
        session: AsyncSession = self.session_factory()
        try:
            yield session
        except Exception as e:
            logger.error("db_session_error", error=str(e))
            await session.rollback()
            raise e
        finally:
            await session.close()

    async def health_check(self) -> bool:
        """Check database connectivity"""
        try:
            async with self.session() as session:
                await session.execute(text("SELECT 1"))
            return True
        except Exception as e:
            logger.error("db_health_check_failed", error=str(e))
            return False

    async def get_pool_status(self) -> Dict[str, Any]:
        """Get current connection pool status"""
        return {
            "status": self.engine.pool.status(),
            "stats": self.connection_stats
        }

    async def clear_pool(self):
        """Clear the connection pool"""
        await self.engine.dispose()
        logger.info("db_pool_cleared")

    async def execute_with_retry(
        self,
        query: Any,
        params: Optional[Dict[str, Any]] = None,
        max_retries: int = 3,
        initial_delay: float = 0.1
    ) -> Any:
        """Execute a query with exponential backoff retry"""
        last_error: Optional[Exception] = None
        delay = initial_delay

        for attempt in range(max_retries):
            try:
                async with self.session() as session:
                    result = await session.execute(query, params)
                    await session.commit()
                    return result
            except Exception as e:
                last_error = e
                logger.warning("db_query_retry",
                    attempt=attempt + 1,
                    max_retries=max_retries,
                    error=str(e)
                )
                if attempt < max_retries - 1:
                    await asyncio.sleep(delay)
                    delay *= 2  # Exponential backoff

        logger.error("db_query_failed",
            max_retries=max_retries,
            final_error=str(last_error)
        )
        if last_error:
            raise last_error
        raise RuntimeError("Query failed with unknown error")