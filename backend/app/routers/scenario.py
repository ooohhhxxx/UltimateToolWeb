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

from fastapi import APIRouter, Request

from app.routers.common import read_body
from app.services.scenario import manager as scenario

router = APIRouter()

# ---------------- 场景编排 ----------------
@router.get("/api/scenario/types")
def scenario_types():
    return scenario.types()


@router.get("/api/scenario/list")
def scenario_list():
    return scenario.list_scenarios()


@router.post("/api/scenario/save")
async def scenario_save(request: Request):
    return scenario.save_scenario(await read_body(request))


@router.post("/api/scenario/run")
async def scenario_run(request: Request):
    return scenario.run(await read_body(request))


@router.post("/api/scenario/stop")
def scenario_stop():
    return scenario.stop()


@router.get("/api/scenario/status")
def scenario_status():
    return scenario.status()


@router.get("/api/scenario/runs")
def scenario_runs_list(limit: int = 30):
    return scenario.runs(limit)


@router.get("/api/scenario/runs/{rid}/report")
def scenario_runs_report(rid: str):
    return scenario.report(rid)


@router.post("/api/scenario/import")
async def scenario_import(request: Request):
    return scenario.import_scenarios(await read_body(request))


@router.get("/api/scenario/runs/{rid}")
def scenario_runs_detail(rid: str):
    return scenario.run_detail(rid)


@router.get("/api/scenario/{sid}/export")
def scenario_export(sid: str):
    return scenario.export_scenario(sid)


@router.get("/api/scenario/{sid}")
def scenario_get(sid: str):
    return scenario.get_scenario(sid)


@router.delete("/api/scenario/{sid}")
def scenario_delete(sid: str):
    return scenario.delete_scenario(sid)


