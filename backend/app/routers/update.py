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

from fastapi import APIRouter

from app.services import update

router = APIRouter()

# ---------------- 在线更新 ----------------
@router.get("/api/update/status")
def update_status():
    return update.status()


@router.post("/api/update/check")
def update_check():
    return update.check()


@router.post("/api/update/download")
def update_download():
    return update.download()


@router.post("/api/update/install")
def update_install():
    return update.install()


