import json
from pathlib import Path

import pytest

from generator.generate import generate, write_vendor_master
from invoiceflow import config, db


@pytest.fixture(scope="session")
def dataset(tmp_path_factory) -> Path:
    """The synthetic set, regenerated into a temp folder (tests do not depend on what is in data/labelled)."""
    out = tmp_path_factory.mktemp("labelled")
    generate(out, vendors_file=out / "vendors.json")
    return out


@pytest.fixture
def store(tmp_path, monkeypatch, dataset):
    """A fresh, empty store in offline mode, with the synthetic vendor master and the dataset's reference date."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "store")
    monkeypatch.setattr(config, "VENDORS_FILE", dataset / "vendors.json")
    monkeypatch.setattr(config, "EXTRACTION_MODE", "offline")
    monkeypatch.setitem(config.RULES, "reference_date", "2026-12-11")
    db.init()
    return tmp_path / "store"


def truth(dataset: Path, case_id: str) -> dict:
    return json.loads((dataset / f"{case_id}.truth.json").read_text(encoding="utf-8"))
