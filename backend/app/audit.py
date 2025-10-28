"""
Audit logging system for MGNREGA Dashboard
Tracks all data modifications and access patterns
"""
from datetime import datetime
from typing import Optional, Dict, Any
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import insert
import structlog
import json

logger = structlog.get_logger("audit")

class AuditLogger:
    def __init__(self, db_session: AsyncSession):
        self.db = db_session
        self.logger = logger

    async def log_event(
        self,
        request: Request,
        action: str,
        table_name: str,
        record_id: Optional[int] = None,
        old_values: Optional[Dict[str, Any]] = None,
        new_values: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None
    ):
        """Log an audit event to both database and structured logs"""
        # Extract request details
        ip_address = request.client.host
        user_agent = request.headers.get("user-agent", "")
        
        # Create audit record
        audit_data = {
            "user_id": user_id,
            "action": action,
            "table_name": table_name,
            "record_id": record_id,
            "old_values": json.dumps(old_values) if old_values else None,
            "new_values": json.dumps(new_values) if new_values else None,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "created_at": datetime.utcnow()
        }

        # Log to database
        try:
            query = insert("audit_logs").values(**audit_data)
            await self.db.execute(query)
            await self.db.commit()
        except Exception as e:
            self.logger.error("audit_log_db_error",
                error=str(e),
                **audit_data
            )
            await self.db.rollback()

        # Also log to structured logging
        self.logger.info("audit_event",
            user_id=user_id,
            action=action,
            table=table_name,
            record_id=record_id,
            ip_address=ip_address,
            changes={
                "old": old_values,
                "new": new_values
            }
        )

    async def log_data_access(
        self,
        request: Request,
        table_name: str,
        query_params: Dict[str, Any],
        user_id: Optional[int] = None
    ):
        """Log data access events"""
        await self.log_event(
            request=request,
            action="data_access",
            table_name=table_name,
            new_values={"query_params": query_params},
            user_id=user_id
        )

    async def log_data_modification(
        self,
        request: Request,
        table_name: str,
        record_id: int,
        old_values: Dict[str, Any],
        new_values: Dict[str, Any],
        user_id: Optional[int] = None
    ):
        """Log data modification events"""
        await self.log_event(
            request=request,
            action="data_modification",
            table_name=table_name,
            record_id=record_id,
            old_values=old_values,
            new_values=new_values,
            user_id=user_id
        )