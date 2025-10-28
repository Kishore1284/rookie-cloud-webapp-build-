"""
Application Configuration using Pydantic Settings
"""

import secrets
from functools import lru_cache
from typing import List
from pydantic import validator, SecretStr
import structlog
import logging.config

# Prefer pydantic-settings (pydantic-settings package) but fall back to pydantic if not installed
try:
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ImportError:
    try:
        # pydantic v1 provides BaseSettings directly; use a plain dict as SettingsConfigDict fallback
        from pydantic import BaseSettings  # type: ignore
        SettingsConfigDict = dict  # type: ignore
    except ImportError:
        raise ImportError("Neither pydantic-settings nor pydantic is installed. Please install one of them.")


class Settings(BaseSettings):  # type: ignore
    """Application settings loaded from environment variables"""
    
    # App Info
    app_name: str = "Our Voice, Our Rights"
    environment: str = "development"
    debug: bool = False  # Default to False for security
    
    # Security
    secret_key: SecretStr = SecretStr(secrets.token_urlsafe(32))
    jwt_secret: SecretStr = SecretStr(secrets.token_urlsafe(32))
    jwt_algorithm: str = "HS256"
    jwt_expiration: int = 3600  # 1 hour
    jwt_refresh_expiration: int = 604800  # 1 week
    
    from pydantic import field_validator
    
    @field_validator("jwt_algorithm")
    @classmethod
    def validate_jwt_algorithm(cls, v):
        allowed_algorithms = ["HS256", "HS384", "HS512"]
        if v not in allowed_algorithms:
            raise ValueError(f"JWT algorithm must be one of {allowed_algorithms}")
        return v
    
    # Access Control
    allowed_hosts: List[str] = ["localhost", "127.0.0.1"]
    cors_origins: List[str] = ["https://ourvoiceourights.gov.in"]
    cors_allow_credentials: bool = False  # Default to False for security
    trusted_ips: List[str] = []    # IPs exempt from rate limiting
    min_password_length: int = 12
    password_complexity: bool = True  # Require complex passwords
    
    @field_validator("allowed_hosts", "cors_origins")
    @classmethod
    def validate_hosts(cls, v, info):
        if not v and info.field_name == "allowed_hosts":
            return ["localhost", "127.0.0.1"]
        return v
        
    @field_validator("trusted_ips")
    @classmethod
    def validate_ips(cls, v):
        from ipaddress import ip_address
        return [str(ip_address(ip)) for ip in v]  # Validates IP format
    
    # Rate Limiting - Default to restrictive values
    rate_limit_rpm: int = 30       # Global rate limit
    rate_limit_rpm_auth: int = 60  # Authenticated users
    rate_limit_rpm_admin: int = 120  # Admin users
    rate_limit_burst: int = 5      # Burst allowance
    rate_limit_expiry: int = 3600  # Reset window
    
    # Database
    database_url: str = "postgresql://mgnrega_user:mgnrega_pass@postgres:5432/mgnrega_db"
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_timeout: int = 30
    
    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, v):
        from sqlalchemy.engine.url import make_url
        try:
            url = make_url(v)
            # Convert driver scheme if needed
            if url.drivername == "postgresql":
                url = url.set(drivername="postgresql+asyncpg")
            elif url.drivername == "sqlite":
                url = url.set(drivername="sqlite+aiosqlite")
            return str(url)
        except Exception as e:
            raise ValueError(f"Invalid database URL: {str(e)}")
    
    # Redis
    redis_url: str = "redis://redis:6379/0"
    redis_pool_size: int = 10
    redis_timeout: float = 1.0
    
    # Cache
    cache_ttl: int = 300  # 5 minutes
    geo_cache_ttl: int = 86400  # 24 hours
    
    # MGNREGA API
    api_key: str = ""
    mgnrega_api_base_url: str = "https://api.data.gov.in/resource"
    api_timeout: float = 5.0
    max_retries: int = 3
    retry_backoff: float = 0.5
    
    # Logging Configuration
    log_level: str = "INFO"
    log_format: str = "json"
    
    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v):
        allowed_levels = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
        v = v.upper()
        if v not in allowed_levels:
            raise ValueError(f"Log level must be one of {allowed_levels}")
        return v
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        secrets_dir="/run/secrets"  # For Docker secrets in production
    )
    
    def configure_logging(self) -> None:
        """Configure structured logging"""
        logging.config.dictConfig({
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "json": {
                    "()": structlog.stdlib.ProcessorFormatter,
                    "processor": structlog.processors.JSONRenderer(),
                },
                "console": {
                    "()": structlog.stdlib.ProcessorFormatter,
                    "processor": structlog.dev.ConsoleRenderer(),
                },
            },
            "handlers": {
                "json": {
                    "class": "logging.StreamHandler",
                    "formatter": "json",
                },
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "console",
                },
            },
            "loggers": {
                "": {
                    "handlers": ["json" if self.log_format == "json" else "console"],
                    "level": self.log_level,
                    "propagate": True,
                },
            }
        })
        
        structlog.configure(
            processors=[
                structlog.stdlib.filter_by_level,
                structlog.processors.TimeStamper(fmt="iso"),
                structlog.stdlib.add_logger_name,
                structlog.stdlib.add_log_level,
                structlog.stdlib.PositionalArgumentsFormatter(),
                structlog.processors.StackInfoRenderer(),
                structlog.processors.format_exc_info,
                structlog.processors.UnicodeDecoder(),
                structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
            ],
            context_class=dict,
            logger_factory=structlog.stdlib.LoggerFactory(),
            wrapper_class=structlog.stdlib.BoundLogger,
            cache_logger_on_first_use=True,
        )


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance (singleton pattern)"""
    settings = Settings()
    settings.configure_logging()
    return settings

