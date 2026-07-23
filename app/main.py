from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI

from app.api.routes import router
from app.core.logging_config import configure_logging

configure_logging()

app = FastAPI(title="Analyze My Claim API")
app.include_router(router)
