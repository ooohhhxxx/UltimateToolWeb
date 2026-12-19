# -*- coding: utf-8 -*-
import os
import pathlib
import sys
import tempfile

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


@pytest.fixture(scope="session", autouse=True)
def _data_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("utw-data")
    os.environ["UTW_DATA_DIR"] = str(d)
    yield d


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import main
    from app import store
    monkeypatch.setenv("UTW_DATA_DIR", str(tmp_path))
    store.reset_all_for_tests()
    with TestClient(main.app) as c:
        yield c
