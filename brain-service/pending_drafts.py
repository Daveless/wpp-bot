"""
pending_drafts.py
-----------------
Almacén temporal de borradores pendientes de aprobación.
En el PoC usa un archivo JSON local. En producción se migra a Supabase.
"""

import json
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

DRAFTS_FILE = os.path.join(os.path.dirname(__file__), "pending_drafts.json")


def _load() -> dict:
    if not os.path.exists(DRAFTS_FILE):
        return {}
    with open(DRAFTS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _save(data: dict):
    with open(DRAFTS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def save_draft(draft: dict) -> str:
    """Guarda un borrador y retorna su draft_id."""
    data = _load()
    draft_id = str(uuid.uuid4())[:8]  # ID corto para referencia en WhatsApp
    data[draft_id] = {
        **draft,
        "draft_id": draft_id,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _save(data)
    return draft_id


def get_latest_pending() -> Optional[dict]:
    """Retorna el borrador pendiente más reciente (FIFO)."""
    data = _load()
    pending = [d for d in data.values() if d.get("status") == "pending"]
    if not pending:
        return None
    pending.sort(key=lambda x: x["created_at"])
    return pending[0]


def get_draft(draft_id: str) -> Optional[dict]:
    data = _load()
    return data.get(draft_id)


def approve_draft(draft_id: str, final_content: Optional[str] = None) -> Optional[dict]:
    """Marca el borrador como aprobado y opcionalmente actualiza el contenido."""
    data = _load()
    if draft_id not in data:
        return None
    data[draft_id]["status"] = "approved"
    data[draft_id]["approved_at"] = datetime.now(timezone.utc).isoformat()
    if final_content:
        data[draft_id]["solution"] = final_content
    _save(data)
    return data[draft_id]


def reject_draft(draft_id: str) -> bool:
    """Marca el borrador como rechazado."""
    data = _load()
    if draft_id not in data:
        return False
    data[draft_id]["status"] = "rejected"
    data[draft_id]["rejected_at"] = datetime.now(timezone.utc).isoformat()
    _save(data)
    return True


def list_pending() -> list:
    data = _load()
    return [d for d in data.values() if d.get("status") == "pending"]
