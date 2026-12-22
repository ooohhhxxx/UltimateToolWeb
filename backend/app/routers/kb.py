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
from app.services import kb

router = APIRouter()

# ---------------- 诊断知识库 ----------------
@router.get("/api/kb/list")
def kb_list(q: str = "", protocol: str = "", limit: int = 200):
    return kb.list_entries(q, protocol, limit)


@router.get("/api/kb/match")
def kb_match(protocol: str = "", text: str = "", q: str = "", limit: int = 3):
    return kb.match_payload(protocol, text or q, limit)


@router.post("/api/kb/save")
async def kb_save(request: Request):
    return kb.save_entry(await read_body(request))


@router.get("/api/kb/{kid}")
def kb_get(kid: str):
    return kb.get_entry(kid)


@router.delete("/api/kb/{kid}")
def kb_delete(kid: str):
    return kb.remove_entry(kid)


