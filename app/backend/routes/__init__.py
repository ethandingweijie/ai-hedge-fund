from fastapi import APIRouter

from app.backend.routes.hedge_fund import router as hedge_fund_router
from app.backend.routes.health import router as health_router
from app.backend.routes.flows import router as flows_router
from app.backend.routes.flow_runs import router as flow_runs_router
from app.backend.routes.ollama import router as ollama_router
from app.backend.routes.language_models import router as language_models_router
from app.backend.routes.api_keys import router as api_keys_router
from app.backend.routes.analysis import router as analysis_router
from app.backend.routes.screener import router as screener_router
from app.backend.routes.watchlist import router as watchlist_router
from app.backend.routes.auth import router as auth_router
from app.backend.routes.admin import router as admin_router
from app.backend.routes.power_law_migrate import router as power_law_migrate_router
from app.backend.routes.research import router as research_router
from app.backend.routes.robo_strategy import router as robo_strategy_router
from app.backend.routes.chat import router as chat_router
from app.backend.routes.portfolio import router as portfolio_router
from app.backend.routes.notifications import router as notifications_router
from app.backend.routes.owner import router as owner_router
from app.backend.routes.model_accuracy import router as model_accuracy_router
from app.backend.routes.billing import router as billing_router
from app.backend.routes.market import router as market_router
from app.backend.routes.price_moves import router as price_moves_router
from app.backend.routes.mcp import router as mcp_router, account_router as mcp_account_router
from app.backend.routes.mcp_oauth import router as mcp_oauth_router
from app.backend.routes.compare import router as compare_router
from app.backend.routes.etf import router as etf_router

# Main API router
api_router = APIRouter()

# Include sub-routers
api_router.include_router(health_router, tags=["health"])
api_router.include_router(hedge_fund_router, tags=["hedge-fund"])
api_router.include_router(flows_router, tags=["flows"])
api_router.include_router(flow_runs_router, tags=["flow-runs"])
api_router.include_router(ollama_router, tags=["ollama"])
api_router.include_router(language_models_router, tags=["language-models"])
api_router.include_router(api_keys_router, tags=["api-keys"])
api_router.include_router(analysis_router, tags=["analysis"])
api_router.include_router(screener_router, prefix="/screener", tags=["screener"])
api_router.include_router(watchlist_router, prefix="/watchlist", tags=["watchlist"])
api_router.include_router(auth_router, tags=["auth"])
api_router.include_router(admin_router, tags=["admin"])
api_router.include_router(power_law_migrate_router, tags=["admin"])
api_router.include_router(research_router, prefix="/research", tags=["research"])
api_router.include_router(robo_strategy_router, prefix="/robo-strategy", tags=["robo-strategy"])
api_router.include_router(chat_router, tags=["chat"])
api_router.include_router(portfolio_router, prefix="/portfolio", tags=["portfolio"])
api_router.include_router(notifications_router, prefix="/notifications", tags=["notifications"])
api_router.include_router(owner_router, prefix="/owner", tags=["owner"])
api_router.include_router(model_accuracy_router)
api_router.include_router(billing_router)
api_router.include_router(market_router)
api_router.include_router(price_moves_router)
api_router.include_router(mcp_router)
api_router.include_router(mcp_account_router)
api_router.include_router(mcp_oauth_router)
api_router.include_router(compare_router)
api_router.include_router(etf_router)
