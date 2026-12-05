"""Точка входа для стенда сценариев: сначала /api/test/*, потом основное приложение на /.
Запуск: TEST_API=1 TEST_API_KEY=... STAND_MODE=mock uvicorn app.testmain:app --host 127.0.0.1 --port 18902
Dockerfile/compose используют app.main:app и этого модуля не знают. Без флагов все /api/test/* отвечают 404."""
import contextlib

from fastapi import FastAPI

from app.main import app as base
from app.testapi import router


@contextlib.asynccontextmanager
async def lifespan(_):
    async with base.router.lifespan_context(base):   # прогрев классификатора и т. п. из основного приложения
        yield


app = FastAPI(title="Мотив: агент поддержки (тестовая точка входа)", lifespan=lifespan, docs_url=None, redoc_url=None,
              openapi_url=None)
app.include_router(router)      # раньше Mount("/"), иначе запрос заберёт StaticFiles
app.mount("/", base)
