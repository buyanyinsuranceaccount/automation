from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.schemas import HealthOut

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut)
def health(settings: Settings = Depends(get_settings)) -> HealthOut:
    return HealthOut(status="ok", app=settings.app_name, env=settings.app_env)
