# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import copy
import csv
import io
import json
import os
import time
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.routers.common import read_body
from app.services import audit

router = APIRouter()

# ---------------- 审计 ----------------
@router.get("/api/audit/logs")
def audit_logs(limit: int = 300, proto: str = "", host: str = "", only_failed: bool = False,
               minutes: int = 0, keyword: str = ""):
    return audit.logs_payload(limit, proto, host, only_failed, minutes, keyword)


@router.get("/api/audit/stats")
def audit_stats():
    return audit.stats()


@router.post("/api/audit/readonly")
async def audit_readonly(request: Request):
    flag = bool((await read_body(request)).get("readonly"))
    audit.set_readonly(flag)
    return {"ok": True, "readonly": flag}


@router.get("/api/audit/export")
def audit_export(host: str | None = None):
    rows = audit.export_rows(host)
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in rows:
        w.writerow([("'" + c if c and c[0] in "=+@\t\r" else c) for c in row])
    data = ("\ufeff" + buf.getvalue()).encode("utf-8")
    fname = f"audit-{time.strftime('%Y%m%d-%H%M')}.csv"
    return Response(content=data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"})


