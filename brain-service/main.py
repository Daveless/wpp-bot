import asyncio
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import List, Optional
from agent import process_incoming_message

app = FastAPI(title="Place To Pay Brain API")

# ─── Modelos ───────────────────────────────────────────────────────────────────

class IncomingMessage(BaseModel):
    phone_number: str
    text: str

class GroupMessage(BaseModel):
    author:    str
    phone:     str
    timestamp: str
    body:      str

class GroupBatch(BaseModel):
    group_id:   str
    group_name: str
    messages:   List[GroupMessage]
    auto_approve: bool = False

class AdminDecision(BaseModel):
    action:          str           # 'approve' | 'reject' | 'edit'
    edited_content:  Optional[str] = None

# ─── Endpoints existentes (chatbot de soporte) ─────────────────────────────────

@app.post("/api/messages/incoming")
async def receive_message(msg: IncomingMessage):
    loop = asyncio.get_event_loop()
    loop.run_in_executor(None, process_incoming_message, msg.phone_number, msg.text)
    return {"status": "received"}

@app.get("/health")
async def health():
    return {"status": "ok"}

# ─── Endpoints del pipeline de ingesta ────────────────────────────────────────

@app.post("/api/ingest/group-batch")
async def receive_group_batch(batch: GroupBatch):
    """
    Recibe un lote de mensajes de un grupo de WhatsApp desde Node.js.
    Inicia el pipeline: estructuración LLM → notificación al admin.
    """
    from ingestion_agent import process_group_batch

    if not batch.messages:
        raise HTTPException(status_code=400, detail="El lote de mensajes está vacío.")

    messages_raw = [m.dict() for m in batch.messages]

    loop = asyncio.get_event_loop()
    loop.run_in_executor(
        None,
        process_group_batch,
        batch.group_id,
        batch.group_name,
        messages_raw,
        batch.auto_approve
    )
    return {
        "status": "processing",
        "group":  batch.group_name,
        "count":  len(batch.messages)
    }


@app.post("/api/ingest/decision")
async def receive_admin_decision(decision: AdminDecision):
    """
    Recibe la decisión del admin (APROBAR/RECHAZAR/EDITAR) sobre el borrador pendiente.
    Solo al aprobar se ejecuta la vectorización en Supabase.
    """
    from ingestion_agent import process_admin_decision

    valid_actions = {"approve", "reject", "edit"}
    if decision.action not in valid_actions:
        raise HTTPException(
            status_code=400,
            detail=f"Acción inválida. Debe ser una de: {valid_actions}"
        )

    if decision.action == "edit" and not decision.edited_content:
        raise HTTPException(
            status_code=400,
            detail="Para 'edit' debes incluir 'edited_content'."
        )

    loop = asyncio.get_event_loop()
    loop.run_in_executor(
        None,
        process_admin_decision,
        decision.action,
        decision.edited_content
    )
    return {"status": "decision_received", "action": decision.action}


@app.get("/api/ingest/pending")
async def list_pending_drafts():
    """Lista todos los borradores pendientes de aprobación."""
    from pending_drafts import list_pending
    drafts = list_pending()
    return {"pending_count": len(drafts), "drafts": drafts}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
