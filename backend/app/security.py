"""
Security middleware for the MGNREGA Dashboard
Implements multiple layers of security controls
"""

from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.security import OAuth2PasswordBearer
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from typing import Optional, List
import time
from jose import jwt, JWTError
from datetime import datetime, timedelta
from redis import Redis, asyncio as aioredis
from collections import defaultdict
import ipaddress
import structlog
import logging
from passlib.context import CryptContext
from .config import Settings, get_settings

# Initialize logger
logger = structlog.get_logger("security")

# Configure logging
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
    level=logging.INFO,
    datefmt="%Y-%m-%d %H:%M:%S"
)

# Configure structlog with processor chain
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ],
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

class SecurityMiddleware:
    def __init__(
        self,
        app: FastAPI,
        settings: Settings,
        redis: Redis
    ):
        self.app = app
        self.settings = settings
        self.redis = redis
        self.rate_limits = defaultdict(list)
        
        # Apply security middlewares
        self._setup_cors()
        self._setup_security_headers()
        self._setup_rate_limiting()
        
    def _setup_cors(self):
        """Configure CORS with strict settings"""
        if not self.settings.cors_origins:
            # Production defaults if not specified
            self.settings.cors_origins = [
                "https://ourvoiceourights.gov.in",
                "https://mgnrega-dashboard.gov.in"
            ]
            
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=self.settings.cors_origins,
            allow_credentials=self.settings.cors_allow_credentials,
            allow_methods=["GET", "POST"],  # Restrict methods
            allow_headers=["Authorization", "Content-Type"],
            expose_headers=["Content-Length"],
            max_age=3600
        )
        
    def _setup_security_headers(self):
        """Add security headers to all responses"""
        @self.app.middleware("http")
        async def security_headers(request: Request, call_next):
            response = await call_next(request)
            
            # Security headers
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["X-XSS-Protection"] = "1; mode=block"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; "
                "script-src 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; "
                f"connect-src 'self' {' '.join(self.settings.cors_origins)}; "
                "frame-ancestors 'none'"
            )
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            response.headers["Permissions-Policy"] = (
                "geolocation=(self), "
                "microphone=(), "
                "camera=(), "
                "payment=()"
            )
            
            return response
            
    def _setup_rate_limiting(self):
        """Configure rate limiting middleware"""
        @self.app.middleware("http")
        async def rate_limit(request: Request, call_next):
            # Skip rate limiting for trusted IPs
            client_ip = request.client.host
            if client_ip in self.settings.trusted_ips:
                return await call_next(request)
                
            # Get rate limit based on auth status
            token = request.headers.get("Authorization")
            if token and token.startswith("Bearer "):
                try:
                    payload = jwt.decode(
                        token.split(" ")[1],
                        self.settings.jwt_secret,
                        algorithms=[self.settings.jwt_algorithm]
                    )
                    if payload.get("is_admin"):
                        rate_limit = self.settings.rate_limit_rpm_admin
                    else:
                        rate_limit = self.settings.rate_limit_rpm_auth
                except jwt.InvalidTokenError:
                    rate_limit = self.settings.rate_limit_rpm
            else:
                rate_limit = self.settings.rate_limit_rpm
                
            # Check Redis-based rate limiting
            key = f"ratelimit:{client_ip}"
            try:
                current = await self.redis.incr(key)
                if current == 1:
                    await self.redis.expire(key, 60)  # 1 minute window
                
                if current > rate_limit:
                    ttl = await self.redis.ttl(key)
                    logger.warning("rate_limit_exceeded",
                        ip=client_ip,
                        requests=current,
                        limit=rate_limit
                    )
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": "Too many requests",
                            "retry_after": ttl
                        }
                    )
            except Exception as e:
                logger.error("redis_error", error=str(e))
                # Fallback to memory-based rate limiting if Redis fails
                current = len(self.rate_limits[client_ip])
                
            # Add request tracking for burst control
            now = time.time()
            self.rate_limits[client_ip] = [
                t for t in self.rate_limits[client_ip]
                if now - t < 1  # 1 second window for burst
            ]
            
            if len(self.rate_limits[client_ip]) >= self.settings.rate_limit_burst:
                logger.warning("burst_limit_exceeded",
                    ip=client_ip,
                    burst_size=len(self.rate_limits[client_ip])
                )
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Request burst limit exceeded"}
                )
                
            self.rate_limits[client_ip].append(now)
            
            # Process the request
            response = await call_next(request)
            return response

# OAuth2 scheme for JWT
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")

# JWT token functions
def create_jwt_token(
    data: dict,
    secret: str,
    algorithm: str,
    expires_delta: Optional[timedelta] = None
) -> str:
    """Create a JWT token with claims"""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=15)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, secret, algorithm=algorithm)

async def get_current_user(
    token: str = Depends(oauth2_scheme),
    settings: Settings = Depends(get_settings)
) -> dict:
    """Validate JWT token and return user info"""
    try:
        payload = jwt.decode(
            token.split(" ")[1],
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm]
        )
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Token has expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    except JWTError:
        raise HTTPException(
            status_code=401,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )