"""
Enhanced Redis caching service with circuit breaker and fallback mechanisms
"""
from typing import Optional, Any, Dict
from datetime import datetime, timedelta
import json
import asyncio
from redis.asyncio import Redis
from functools import wraps
import structlog
from .config import Settings

logger = structlog.get_logger("cache")

class CircuitBreaker:
    def __init__(self, failure_threshold: int = 5, reset_timeout: int = 60):
        self.failure_count = 0
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self.last_failure_time = None
        self.is_open = False

    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = datetime.utcnow()
        if self.failure_count >= self.failure_threshold:
            self.is_open = True

    def record_success(self):
        self.failure_count = 0
        self.is_open = False

    def can_execute(self) -> bool:
        if not self.is_open:
            return True
        
        if self.last_failure_time and \
           (datetime.utcnow() - self.last_failure_time).seconds >= self.reset_timeout:
            self.is_open = False
            self.failure_count = 0
            return True
            
        return False

class CacheService:
    def __init__(self, settings: Settings):
        self.redis = Redis.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=settings.redis_timeout,
            socket_keepalive=True,
            health_check_interval=30
        )
        self.circuit_breaker = CircuitBreaker()
        self.logger = logger
        self.local_cache: Dict[str, Dict[str, Any]] = {}
        
    async def get(self, key: str, default: Any = None) -> Optional[Any]:
        """Get value from cache with circuit breaker"""
        if not self.circuit_breaker.can_execute():
            self.logger.warning("cache_circuit_breaker_open", key=key)
            return self._get_from_local_cache(key, default)
            
        try:
            value = await self.redis.get(key)
            self.circuit_breaker.record_success()
            
            if value:
                data = json.loads(value)
                self._update_local_cache(key, data)
                return data
                
            return default
            
        except Exception as e:
            self.logger.error("cache_error", error=str(e), key=key)
            self.circuit_breaker.record_failure()
            return self._get_from_local_cache(key, default)

    async def set(
        self,
        key: str,
        value: Any,
        ttl: int = 300,
        nx: bool = False
    ) -> bool:
        """Set value in cache with circuit breaker"""
        if not self.circuit_breaker.can_execute():
            self.logger.warning("cache_circuit_breaker_open", key=key)
            self._update_local_cache(key, value)
            return False
            
        try:
            serialized = json.dumps(value)
            if nx:
                result = await self.redis.set(key, serialized, ex=ttl, nx=True)
            else:
                result = await self.redis.set(key, serialized, ex=ttl)
                
            self.circuit_breaker.record_success()
            self._update_local_cache(key, value)
            return bool(result)
            
        except Exception as e:
            self.logger.error("cache_error", error=str(e), key=key)
            self.circuit_breaker.record_failure()
            self._update_local_cache(key, value)
            return False

    async def delete(self, key: str) -> bool:
        """Delete value from cache"""
        try:
            result = await self.redis.delete(key)
            self._remove_from_local_cache(key)
            return bool(result)
        except Exception as e:
            self.logger.error("cache_delete_error", error=str(e), key=key)
            return False

    async def clear_pattern(self, pattern: str) -> int:
        """Clear all keys matching pattern"""
        try:
            keys = await self.redis.keys(pattern)
            if keys:
                return await self.redis.delete(*keys)
            return 0
        except Exception as e:
            self.logger.error("cache_clear_error", error=str(e), pattern=pattern)
            return 0

    def _update_local_cache(self, key: str, value: Any):
        """Update local cache with expiration"""
        self.local_cache[key] = {
            "value": value,
            "timestamp": datetime.utcnow()
        }

    def _remove_from_local_cache(self, key: str):
        """Remove key from local cache"""
        self.local_cache.pop(key, None)

    def _get_from_local_cache(self, key: str, default: Any = None) -> Any:
        """Get value from local cache with 5-minute expiration"""
        cache_entry = self.local_cache.get(key)
        if not cache_entry:
            return default
            
        if (datetime.utcnow() - cache_entry["timestamp"]) > timedelta(minutes=5):
            self._remove_from_local_cache(key)
            return default
            
        return cache_entry["value"]

def cache_decorator(ttl: int = 300):
    """Decorator for automatic caching of function results"""
    def decorator(func):
        @wraps(func)
        async def wrapper(self, *args, **kwargs):
            # Generate cache key from function name and arguments
            cache_key = f"{func.__name__}:{args}:{kwargs}"
            
            # Try to get from cache
            cached_result = await self.cache.get(cache_key)
            if cached_result is not None:
                return cached_result
            
            # Execute function and cache result
            result = await func(self, *args, **kwargs)
            await self.cache.set(cache_key, result, ttl=ttl)
            return result
        return wrapper
    return decorator