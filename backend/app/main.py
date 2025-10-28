"""
FastAPI Main Application
Our Voice, Our Rights - MGNREGA Transparency Dashboard
"""

from fastapi import FastAPI, Depends, APIRouter
from fastapi.middleware.cors import CORSMiddleware
import structlog
from typing import Dict, Any, AsyncGenerator
import asyncio
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.orm import sessionmaker

from typing import Dict, Any, Optional, AsyncGenerator
import json
import asyncio
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.orm import sessionmaker
from sqlalchemy import text
from redis import asyncio as aioredis
from redis.asyncio.client import Redis

from .config import get_settings
from .database_service import DatabaseService as BaseDBService
from .routers import districts, geolocate

# Get settings
settings = get_settings()

# Configure logging
logger = structlog.get_logger(__name__)

# Create FastAPI app
app = FastAPI(
    title="Our Voice, Our Rights - MGNREGA Dashboard API",
    description="Digital India Initiative - MGNREGA Transparency Dashboard API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc")

# Configure CORS
cors_origins = settings.cors_origins if not settings.debug else ["*"]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include routers
router = APIRouter()

# Your districts routes here
app.include_router(geolocate.router, prefix="/api/v1")


@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "message": "Our Voice, Our Rights - MGNREGA Dashboard API",
        "status": "running",
        "version": "1.0.0"
    }


# Database dependency
db_service = BaseDBService(settings)

def get_db() -> BaseDBService:
    return db_service

@app.get("/health")
async def health_check(db: BaseDBService = Depends(get_db)) -> Dict[str, Any]:
    """Health check endpoint for monitoring"""
    db_healthy = await db.health_check()
    pool_status = await db.get_pool_status()
    
    return {
        "status": "ok" if db_healthy else "error",
        "database": {
            "healthy": db_healthy,
            "pool": pool_status
        }
    }

@app.on_event("startup")
async def startup_event():
    """Application startup event"""
    logger.info("Starting MGNREGA Dashboard API...",
        environment=settings.environment,
        debug=settings.debug)
    
    # Verify database connection on startup
    if not await db_service.health_check():
        logger.error("Failed to connect to database during startup")
        raise RuntimeError("Database connection failed")
    
    logger.info("Database connection established",
        pool_status=await db_service.get_pool_status())


@app.on_event("shutdown")
async def shutdown_event():
    """Application shutdown event"""
    logger.info("Shutting down MGNREGA Dashboard API...")
    await db_service.clear_pool()

class LocalDBService:
    def __init__(self, settings):
        self._engine = None
        self._session_factory = None
        self.health_check_interval = 30  # seconds
        self.settings = settings

    async def initialize(self) -> None:
        if self._engine is not None:
            return

        try:
            # Create engine
            self._engine = create_async_engine(
                settings.database_url,
                pool_pre_ping=True,
                pool_size=settings.database_pool_size,
                max_overflow=settings.database_max_overflow,
                pool_timeout=30,
                echo=settings.debug,
                connect_args={
                    "ssl": settings.environment == "production",
                    "connect_timeout": 10
                }
            )

            # Create session factory
            self._session_factory = async_sessionmaker(
                bind=self._engine,
                class_=AsyncSession,
                expire_on_commit=False
            )

            # Verify connection
            async with self.get_session() as session:
                result = await session.execute(text("SELECT 1"))
                one = result.scalar_one()
                logger.info("database_initialized", status="success")

        except Exception as e:
            logger.error("database_initialization_failed", error=str(e))
            raise

    @asynccontextmanager
    async def get_session(self) -> AsyncGenerator[AsyncSession, None]:
        if self._session_factory is None:
            await self.initialize()

        if self._session_factory is None:
            raise RuntimeError("Failed to initialize session factory")

        session = self._session_factory()
        try:
            yield session
        except Exception as e:
            logger.error("database_session_error", error=str(e))
            if session:
                await session.rollback()
            raise
        finally:
            if session:
                await session.close()

    async def health_check(self) -> bool:
        try:
            async with self.get_session() as session:
                result = await session.execute(text("SELECT 1"))
                value = await result.scalar_one()
                return value == 1
        except Exception as e:
            logger.error("database_health_check_failed", error=str(e))
            return False

    async def get_pool_status(self) -> Dict[str, Any]:
        if self._engine and hasattr(self._engine, "pool"):
            pool = self._engine.pool
            return {
                "size": getattr(pool, "size", lambda: None)(),
                "overflow": getattr(pool, "overflow", lambda: None)()
            }
        return {"size": None, "overflow": None}

    async def clear_pool(self) -> None:
        if self._engine:
            await self._engine.dispose()
            self._engine = None
            logger.info("database_connection_closed")

class CacheService:
    _redis: Optional[Redis] = None
    
    def __init__(self, settings):
        self._default_ttl = 300  # 5 minutes
        self.settings = settings
        asyncio.create_task(self.initialize())

    async def initialize(self) -> None:
        if self._redis is not None:
            return

        try:
            self._redis = await aioredis.from_url(
                str(self.settings.redis_url),
                encoding="utf-8",
                decode_responses=True,
                pool_size=self.settings.redis_pool_size,
                retry_on_timeout=True,
                health_check_interval=30
            )
            logger.info("cache_initialized", status="success")
        except Exception as e:
            logger.error("cache_initialization_failed", error=str(e))
            raise

    async def ensure_initialized(self) -> None:
        if not self._redis:
            await self.initialize()
            if not self._redis:
                raise RuntimeError("Failed to initialize Redis connection")

    async def get(self, key: str) -> Optional[Any]:
        try:
            await self.ensure_initialized()
            data = await self._redis.get(key)  # type: ignore
            if data:
                return json.loads(data)
        except Exception as e:
            logger.error("cache_get_failed", key=key, error=str(e))
        return None

    async def set(
        self,
        key: str,
        value: Any,
        ttl: Optional[int] = None,
        nx: bool = False
    ) -> bool:
        try:
            await self.ensure_initialized()
            serialized = json.dumps(value)
            ttl = ttl if ttl is not None else self._default_ttl
            
            if nx:
                success = await self._redis.set(  # type: ignore
                    key,
                    serialized,
                    ex=ttl,
                    nx=True
                )
            else:
                success = await self._redis.set(  # type: ignore
                    key,
                    serialized,
                    ex=ttl
                )
            return bool(success)
        except Exception as e:
            logger.error("cache_set_failed", key=key, error=str(e))
            return False

    async def health_check(self) -> bool:
        try:
            await self.ensure_initialized()
            success = await self._redis.ping()  # type: ignore
            return bool(success)
        except Exception as e:
            logger.error("cache_health_check_failed", error=str(e))
            return False

    async def cleanup(self) -> None:
        if self._redis:
            await self._redis.close()
            self._redis = None
            logger.info("cache_connection_closed")

