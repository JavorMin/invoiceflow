"""All settings: .env for deployment values, rules.toml for rule thresholds."""
import os
import tomllib
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Namespaced on purpose: Claude Code exports CLAUDE_EFFORT to every process it starts, which would silently
# override a plain CLAUDE_EFFORT setting here (found while testing).
CLAUDE_MODEL = os.getenv("INVOICEFLOW_MODEL", "claude-opus-5-5")  # the one place the model id lives
CLAUDE_EFFORT = os.getenv("INVOICEFLOW_EFFORT", "medium")
EXTRACTION_MODE = os.getenv("EXTRACTION_MODE", "auto")       # auto | claude | offline
OCR_ENGINE = os.getenv("OCR_ENGINE", "rapidocr")              # chosen by the bake-off, see DECISIONS.md
WORKER_CONCURRENCY = int(os.getenv("WORKER_CONCURRENCY", "4"))
DATA_DIR = Path(os.getenv("INVOICEFLOW_DATA_DIR", ROOT / "data" / "store"))
VENDORS_FILE = ROOT / "data" / "vendors.json"
RENDER_DPI = 200
MAX_UPLOAD_BYTES = 20 * 2**20
MAX_PAGES = 20
RULES = tomllib.loads((ROOT / "rules.toml").read_text(encoding="utf-8"))


def extraction_mode() -> str:
    """'claude' when credentials are configured, else 'offline' (the rule-based stand-in).

    auto: ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN present -> claude. After `ant auth login` there is no
    env var, so set EXTRACTION_MODE=claude explicitly in that case.
    """
    if EXTRACTION_MODE in ("claude", "offline"):
        return EXTRACTION_MODE
    return "claude" if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN") else "offline"


def today() -> date:
    ref = RULES.get("reference_date") or ""
    return date.fromisoformat(ref) if ref else date.today()
