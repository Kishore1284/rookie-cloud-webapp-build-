"""
Districts API Router
"""

from typing import Optional, List, Dict, Any
from decimal import Decimal
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, func, desc, text
from sqlalchemy.ext.asyncio import AsyncSession
from functools import lru_cache
import structlog

from ..database_service import DatabaseService
from ..config import Settings, get_settings
from ..models import District, MGNREGASnapshot
from ..schemas import (
    DistrictList,
    DistrictListItem,
    StatesResponse,
    StateInfo,
    Snapshot,
    SnapshotBase,
    DashboardSnapshot,
    TrendData,
    TrendResponse,
    Comparison
)
from ..cache import get_cache, set_cache, delete_cache, clear_cache_pattern

# Configure logger
logger = structlog.get_logger(__name__)

# Initialize router with prefix and tags
router = APIRouter(prefix="/districts", tags=["districts"])

# Database service singleton
_db_service = None

def get_db(settings: Settings = Depends(get_settings)) -> DatabaseService:
    """Get database service instance"""
    global _db_service
    
    if _db_service is None:
        _db_service = DatabaseService(settings=settings)
    
    return _db_service

def _calculate_change(current: float, previous: float) -> Optional[float]:
    """Calculate percentage change between two values
    
    Returns:
        Optional[float]: Percentage change rounded to 2 decimals, or None if previous is 0
    """
    if previous == 0:
        return None
    
    change = ((current - previous) / previous) * 100
    return round(change, 2)

@router.get("/states", response_model=StatesResponse)
async def get_states(db: DatabaseService = Depends(get_db)) -> StatesResponse:
    """Get list of states with district counts"""
    
    cache_key = "states_list"
    cached = get_cache(cache_key)
    
    if cached:
        return StatesResponse(**cached)
        
    try:
        async with db.session() as session:
            # Query to get states and their district counts
            query = (
                select(District.state, func.count(District.code).label("count"))
                .group_by(District.state)
                .order_by(District.state)
            )
            
            result = await session.execute(query)
            states_data = [
                StateInfo(name=state, district_count=count)
                for state, count in result.fetchall()
            ]
            
            response = StatesResponse(states=states_data)
            set_cache(cache_key, response.dict(), ttl=3600)  # 1 hour
            return response
            
    except Exception as e:
        logger.error("get_states_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to fetch states")

@router.get("/list", response_model=DistrictList)
async def get_districts(
    state: Optional[str] = None,
    search: Optional[str] = None,
    db: DatabaseService = Depends(get_db)
) -> DistrictList:
    """Get list of districts with optional filtering"""
    
    cache_key = f"districts_list_{state or 'all'}_{search or 'none'}"
    cached = get_cache(cache_key)
    
    if cached:
        return DistrictList(**cached)
        
    try:
        async with db.session() as session:
            # Build query
            query = select(District).order_by(District.state, District.name)
            
            if state:
                query = query.where(District.state == state)
            if search:
                query = query.where(District.name.ilike(f"%{search}%"))
                
            result = await session.execute(query)
            districts = result.scalars().all()
            
            response = DistrictList(
                districts=[
                    DistrictListItem(
                        id=d._values['id'],
                        state=d._values['state'],
                        district_name=d._values['district_name'],
                        district_code=d._values['district_code']
                    )
                    for d in districts
                ],
                total=len(districts)
            )
            
            set_cache(cache_key, response.dict(), ttl=3600)  # 1 hour
            return response
            
    except Exception as e:
        logger.error("get_districts_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to fetch districts")

@router.get("/dashboard/{district_code}", response_model=DashboardSnapshot)
async def get_district_snapshot(
    district_code: str,
    db: DatabaseService = Depends(get_db)
) -> DashboardSnapshot:
    """Get latest snapshot for a district dashboard"""
    
    cache_key = f"district_snapshot_{district_code}"
    cached = get_cache(cache_key)
    
    if cached:
        return DashboardSnapshot(**cached)
        
    try:
        async with db.session() as session:
            # Get district details
            district = await session.scalar(
                select(District)
                .where(District.code == district_code)
            )
            
            if not district:
                raise HTTPException(status_code=404, detail="District not found")
                
            # Get latest snapshot
            latest_snapshot = await session.scalar(
                select(MGNREGASnapshot)
                .where(MGNREGASnapshot.district_code == district_code)
                .order_by(desc(MGNREGASnapshot.date))
                .limit(1)
            )
            
            if not latest_snapshot:
                raise HTTPException(status_code=404, detail="No data available for district")
                
            # Get previous snapshot for comparison
            prev_snapshot = await session.scalar(
                select(MGNREGASnapshot)
                .where(
                    MGNREGASnapshot.district_code == district_code,
                    MGNREGASnapshot.date < latest_snapshot.date
                )
                .order_by(desc(MGNREGASnapshot.date))
                .limit(1)
            )
            
            # Calculate changes
            current_snapshot = SnapshotBase(
                year=latest_snapshot._values['year'],
                month=latest_snapshot._values['month'],
                people_benefited=latest_snapshot._values['people_benefited'],
                workdays_created=latest_snapshot._values['workdays_created'],
                wages_paid=latest_snapshot._values['wages_paid'],
                payments_on_time_percent=latest_snapshot._values['payments_on_time_percent'],
                works_completed=latest_snapshot._values['works_completed']
            )

            previous_snapshot = None
            if prev_snapshot:
                previous_snapshot = SnapshotBase(
                    year=prev_snapshot._values['year'],
                    month=prev_snapshot._values['month'],
                    people_benefited=prev_snapshot._values['people_benefited'],
                    workdays_created=prev_snapshot._values['workdays_created'],
                    wages_paid=prev_snapshot._values['wages_paid'],
                    payments_on_time_percent=prev_snapshot._values['payments_on_time_percent'],
                    works_completed=prev_snapshot._values['works_completed']
                )

            district_item = DistrictListItem(
                id=district._values['id'],
                state=district._values['state'],
                district_name=district._values['district_name'],
                district_code=district._values['district_code']
            )

            response = DashboardSnapshot(
                current=current_snapshot,
                previous=previous_snapshot,
                district=district_item,
                comparison={
                    key: _calculate_change(
                        latest_snapshot.metrics[key],
                        prev_snapshot.metrics[key] if prev_snapshot else 0
                    )
                    for key in latest_snapshot.metrics
                } if prev_snapshot else {}
            )
            
            set_cache(cache_key, response.dict(), ttl=3600)  # 1 hour
            return response
            
    except HTTPException:
        raise
    except Exception as e:
        logger.error("get_district_snapshot_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to fetch district snapshot")

@router.get("/trend/{district_code}", response_model=TrendResponse)
async def get_district_trend(
    district_code: str,
    months: int = Query(6, ge=1, le=24, description="Number of months to retrieve"),
    db: DatabaseService = Depends(get_db)
):
    """Get trend data for a district"""
    
    cache_key = f"district_trend_{district_code}_{months}"
    cached = get_cache(cache_key)
    
    if cached:
        return TrendResponse(**cached)
        
    try:
        async with db.session() as session:
            # Get district
            district = await session.scalar(
                select(District)
                .where(District.district_code == district_code)
            )
            
            if not district:
                raise HTTPException(status_code=404, detail="District not found")
                
            # Get snapshots for trend
            snapshots = await session.scalars(
                select(MGNREGASnapshot)
                .where(MGNREGASnapshot.district_id == district._values['id'])
                .order_by(desc(MGNREGASnapshot.year), desc(MGNREGASnapshot.month))
                .limit(months)
            )
            snapshots = snapshots.all()
            
            if not snapshots:
                raise HTTPException(
                    status_code=404,
                    detail=f"No trend data available for district '{district_code}'"
                )
            
            month_names = [
                "Jan", "Feb", "Mar", "Apr", "May", "Jun",    
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"
            ]

            # Create trend data points in chronological order
            trends = []
            for snapshot in snapshots:
                month_year = f"{month_names[snapshot._values['month'] - 1]} {snapshot._values['year']}"
                trends.append(TrendData(
                    month_year=month_year,
                    people_benefited=snapshot._values['people_benefited'],
                    workdays_created=snapshot._values['workdays_created'],
                    wages_paid=snapshot._values['wages_paid'],
                    payments_on_time_percent=snapshot._values['payments_on_time_percent'],
                    works_completed=snapshot._values['works_completed']
                ))

            district_item = DistrictListItem(
                id=district._values['id'],
                state=district._values['state'],
                district_name=district._values['district_name'],
                district_code=district._values['district_code']
            )

            response = TrendResponse(
                district=district_item,
                trends=sorted(trends, key=lambda x: x.month_year)
            )

            # Cache the result
            set_cache(cache_key, response.model_dump(), ttl=3600)

            return response
            
    except HTTPException:
        raise
    except Exception as e:
        logger.error("get_district_trend_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to fetch district trend")

@router.get("/comparison", response_model=Comparison)
async def compare_districts(
    codes: List[str] = Query(..., min_items=2, max_items=5),
    db: DatabaseService = Depends(get_db)
) -> Comparison:
    """Compare metrics between multiple districts"""
    
    cache_key = f"districts_comparison_{'_'.join(sorted(codes))}"
    cached = get_cache(cache_key)
    
    if cached:
        return Comparison(**cached)
        
    try:
        async with db.session() as session:
            # Get districts
            districts = await session.execute(
                select(District)
                .where(District.code.in_(codes))
            )
            districts = districts.scalars().all()
            
            if not districts or len(districts) != len(codes):
                raise HTTPException(status_code=404, detail="One or more districts not found")
                
            # Get latest snapshots for each district
            base_district_id = districts[0]._values['id']
            base_snapshot = await session.scalar(
                select(MGNREGASnapshot)
                .where(MGNREGASnapshot.district_id == base_district_id)
                .order_by(desc(MGNREGASnapshot.year), desc(MGNREGASnapshot.month))
                .limit(1)
            )

            if not base_snapshot:
                raise HTTPException(status_code=404, detail=f"No data available for district '{codes[0]}'")

            # Compare metrics for all other districts
            response = Comparison(
                people_benefited=0,  # Initialize with default values
                workdays_created=0,
                wages_paid=0,
                payments_on_time_percent=0,
                works_completed=0
            )

            # Calculate percentage differences from base district
            for other_district in districts[1:]:
                other_snapshot = await session.scalar(
                    select(MGNREGASnapshot)
                    .where(MGNREGASnapshot.district_id == other_district._values['id'])
                    .order_by(desc(MGNREGASnapshot.year), desc(MGNREGASnapshot.month))
                    .limit(1)
                )

                if not other_snapshot:
                    continue

                # Update comparison with percentage differences
                response.people_benefited = _calculate_change(
                    other_snapshot._values['people_benefited'],
                    base_snapshot._values['people_benefited']
                )
                response.workdays_created = _calculate_change(
                    other_snapshot._values['workdays_created'],
                    base_snapshot._values['workdays_created']
                )
                response.wages_paid = _calculate_change(
                    other_snapshot._values['wages_paid'],
                    base_snapshot._values['wages_paid']
                )
                response.payments_on_time_percent = _calculate_change(
                    other_snapshot._values['payments_on_time_percent'],
                    base_snapshot._values['payments_on_time_percent']
                )
                response.works_completed = _calculate_change(
                    other_snapshot._values['works_completed'],
                    base_snapshot._values['works_completed']
                )

            # Cache the result
            set_cache(cache_key, response.model_dump(), ttl=3600)
            
            return response
            
    except HTTPException:
        raise
    except Exception as e:
        logger.error("compare_districts_error", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to compare districts")







