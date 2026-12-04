"""FastAPI 入口：uvicorn space_lease.main:app --port 8099"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from space_lease import errors
from space_lease.api.routes import router

app = FastAPI(title="会员空间平台 · 租约与工位占用", version="1.0.0")
app.include_router(router)


@app.exception_handler(errors.ProblemError)
async def problem_handler(_: Request, exc: errors.ProblemError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status,
        content={"code": exc.code, "message": exc.message, "details": exc.details},
    )


@app.exception_handler(RequestValidationError)
async def validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    details = [
        {"loc": list(err.get("loc", [])), "msg": err.get("msg", ""), "type": err.get("type", "")}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"code": "VALIDATION_ERROR", "message": "请求参数不合法", "details": details},
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}
