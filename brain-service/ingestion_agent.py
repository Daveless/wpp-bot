"""
ingestion_agent.py
------------------
Pipeline de ingesta de conversaciones de grupos de WhatsApp.
Grafo LangGraph dedicado, independiente del chatbot de soporte.

Fases:
  1. clean_and_structure  — LLM limpia el ruido y genera un borrador JSON
  2. notify_admin         — Envía el borrador al admin de WhatsApp para aprobación
  3. upsert_to_vector     — (solo tras aprobación) vectoriza o fusiona en PGVector
"""

import os
import json
import textwrap
import requests
from typing import TypedDict, Optional, List
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.graph import StateGraph, START, END
from dotenv import load_dotenv
from pending_drafts import save_draft, approve_draft, get_latest_pending

load_dotenv()

GEMINI_API_KEY      = os.getenv("GEMINI_API_KEY")
WHATSAPP_SERVICE_URL = os.getenv("WHATSAPP_SERVICE_URL", "http://localhost:3000")
ADMIN_NUMBER        = os.getenv("ADMIN_NUMBER", "593993272165")

llm = ChatGoogleGenerativeAI(model="models/gemini-flash-latest", google_api_key=GEMINI_API_KEY)

# ─── Estado del grafo de ingesta ───────────────────────────────────────────────
class IngestionState(TypedDict):
    group_id:   str
    group_name: str
    raw_messages: List[dict]   # [{author, phone, timestamp, body}]
    draft:      Optional[dict] # borrador estructurado
    draft_id:   Optional[str]
    error:      Optional[str]
    auto_approve: bool

# ─── Nodo 1: Limpieza y estructuración semántica ───────────────────────────────
def clean_and_structure_node(state: IngestionState) -> dict:
    messages = state["raw_messages"]
    group_name = state["group_name"]

    # Serializar los mensajes como texto legible para el LLM
    chat_text = "\n".join(
        f"[{m['timestamp']}] {m['author']}: {m['body']}"
        for m in messages
    )

    system_prompt = textwrap.dedent("""
        Eres un experto en documentación técnica para pasarelas de pago.
        Tu tarea es analizar una conversación cruda de un grupo de WhatsApp de soporte técnico
        y extraer ÚNICAMENTE el conocimiento técnico útil.

        REGLAS ESTRICTAS:
        1. IGNORA completamente: saludos, "ok", "gracias", confirmaciones de lectura, 
           logística operativa, mensajes de imagen/sticker sin texto, conversaciones 
           no técnicas, discusiones de horarios o agenda.
        2. VINCULA semánticamente preguntas con sus respuestas aunque estén separadas
           por horas o días en la conversación.
        3. Si no encuentras ningún contenido técnico relevante, retorna exactamente: {"no_content": true}
        4. Si encuentras contenido técnico, retorna SOLO un objeto JSON válido con esta estructura exacta:

        {
          "topic": "Tema principal (ej: Webhooks, Credenciales, Sonda, Integración)",
          "entity": "Empresa o entidad involucrada en el caso (si se menciona, sino 'General')",
          "resolver": "Nombre de quien dio la resolución técnica (si se identifica, sino 'Equipo PTP')",
          "problem_summary": "Descripción concisa del problema técnico planteado",
          "solution": "Solución técnica completa y detallada, incluyendo pasos, URLs, parámetros o configuraciones relevantes",
          "tags": ["tag1", "tag2"]
        }

        IMPORTANTE: Retorna SOLO el JSON, sin ```json, sin explicaciones.
    """).strip()

    user_prompt = f"Grupo: {group_name}\n\nConversación:\n{chat_text}"

    try:
        response = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt)
        ])
        raw = response.content.strip()

        # Limpiar posibles bloques ```json que el modelo inserte
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        draft = json.loads(raw)

        if draft.get("no_content"):
            print(f"ℹ️  No se encontró contenido técnico en el grupo '{group_name}'. Skip.")
            return {"draft": None, "error": "no_content"}

        print(f"✅ Borrador estructurado generado para '{group_name}': {draft.get('topic')}")
        return {"draft": draft}

    except json.JSONDecodeError as e:
        print(f"❌ JSON inválido del LLM: {e}\nRespuesta: {raw}")
        return {"draft": None, "error": f"json_decode_error: {e}"}
    except Exception as e:
        print(f"❌ Error en clean_and_structure_node: {e}")
        return {"draft": None, "error": str(e)}


# ─── Nodo 2: Notificar al admin para aprobación ────────────────────────────────
def notify_admin_node(state: IngestionState) -> dict:
    draft = state.get("draft")
    if not draft:
        return {}  # No hay borrador, nada que notificar

    # Guardar borrador pendiente
    group_meta = {"group_id": state["group_id"], "group_name": state["group_name"]}
    draft_id = save_draft({**draft, **group_meta})

    # Formatear mensaje de aprobación para WhatsApp
    tags_str = ", ".join(draft.get("tags", []))
    message = (
        f"📋 *Borrador de Conocimiento Generado*\n"
        f"{'━' * 30}\n"
        f"🏷 *Tema:* {draft.get('topic', 'N/D')}\n"
        f"🏢 *Entidad:* {draft.get('entity', 'N/D')}\n"
        f"👤 *Resuelto por:* {draft.get('resolver', 'N/D')}\n"
        f"🔖 *Tags:* {tags_str}\n"
        f"📂 *Grupo:* {state['group_name']}\n"
        f"🆔 *ID:* `{draft_id}`\n"
        f"{'━' * 30}\n"
        f"*❓ Problema:*\n{draft.get('problem_summary', '')}\n\n"
        f"*✅ Solución:*\n{draft.get('solution', '')}\n"
        f"{'━' * 30}\n"
        f"Responde con:\n"
        f"✅ *APROBAR* — ingresar a la base de conocimiento\n"
        f"❌ *RECHAZAR* — descartar (irrelevante o incorrecto)\n"
        f"✏️ *EDITAR: <texto corregido>* — ajustar antes de ingresar"
    )

    try:
        resp = requests.post(
            f"{WHATSAPP_SERVICE_URL}/api/whatsapp/send",
            json={"to": ADMIN_NUMBER, "text": message},
            timeout=10
        )
        resp.raise_for_status()
        print(f"✅ Borrador {draft_id} notificado al admin ({ADMIN_NUMBER})")
    except Exception as e:
        print(f"❌ Error notificando al admin: {e}")

    return {"draft_id": draft_id}


# ─── Nodo 3: Vectorización (ejecutado SOLO tras aprobación) ───────────────────
def upsert_to_vector_node(state: IngestionState) -> dict:
    """
    Este nodo NO forma parte del grafo principal de ingesta.
    Se invoca directamente desde process_admin_decision() cuando el admin aprueba.
    """
    draft = state.get("draft")
    if not draft:
        return {}

    document_text = (
        f"Tema: {draft.get('topic')}\n"
        f"Entidad: {draft.get('entity')}\n"
        f"Resuelto por: {draft.get('resolver')}\n\n"
        f"Problema:\n{draft.get('problem_summary')}\n\n"
        f"Solución:\n{draft.get('solution')}"
    )
    metadata = {
        "topic":    draft.get("topic"),
        "entity":   draft.get("entity"),
        "resolver": draft.get("resolver"),
        "tags":     draft.get("tags", []),
        "source":   "whatsapp_group_ingestion"
    }

    try:
        from database import _init_vectorstore
        vectorstore = _init_vectorstore()

        if vectorstore is None:
            print("⚠️  Vectorstore no disponible. Documento no guardado.")
            return {"error": "vectorstore_unavailable"}

        # Buscar si ya existe un documento similar sobre el mismo tema
        similar_docs = vectorstore.similarity_search_with_relevance_scores(
            draft.get("topic", ""), k=1
        )

        if similar_docs and similar_docs[0][1] > 0.85:
            existing_doc = similar_docs[0][0]
            print(f"🔄 Tema similar encontrado (score={similar_docs[0][1]:.2f}). Fusionando...")

            merge_prompt = textwrap.dedent(f"""
                Eres un experto en documentación técnica. Tienes dos documentos sobre el mismo tema
                de soporte para Place to Pay. Fusiónalos en uno solo, sin duplicar información,
                enriqueciendo la solución con el nuevo aprendizaje.

                DOCUMENTO EXISTENTE:
                {existing_doc.page_content}

                NUEVO CONOCIMIENTO:
                {document_text}

                Retorna SOLO el documento fusionado, sin encabezados adicionales.
            """).strip()

            merged = llm.invoke([HumanMessage(content=merge_prompt)])
            document_text = merged.content.strip()
            print("✅ Documentos fusionados exitosamente.")

        vectorstore.add_texts([document_text], metadatas=[metadata])
        print(f"✅ Documento vectorizado y guardado: '{draft.get('topic')}'")
        return {}

    except Exception as e:
        print(f"❌ Error en upsert_to_vector_node: {e}")
        return {"error": str(e)}


# ─── Grafo de ingesta (Fases 1 y 2 automáticas) ───────────────────────────────
def _should_notify(state: IngestionState) -> str:
    if state.get("draft") and not state.get("error"):
        if state.get("auto_approve"):
            return "auto_upsert"
        return "notify"
    return "end"

builder = StateGraph(IngestionState)
builder.add_node("clean_and_structure", clean_and_structure_node)
builder.add_node("notify_admin",        notify_admin_node)
builder.add_node("upsert_to_vector",    upsert_to_vector_node)

builder.add_edge(START, "clean_and_structure")
builder.add_conditional_edges("clean_and_structure", _should_notify, {
    "auto_upsert": "upsert_to_vector",
    "notify": "notify_admin",
    "end":    END
})
builder.add_edge("notify_admin", END)
builder.add_edge("upsert_to_vector", END)

ingestion_graph = builder.compile()


# ─── Funciones públicas invocadas desde main.py ────────────────────────────────
def process_group_batch(group_id: str, group_name: str, messages: list, auto_approve: bool = False):
    """Punto de entrada para el lote de mensajes de un grupo."""
    print(f"\n📥 Procesando lote de {len(messages)} mensajes de '{group_name}' (auto_approve={auto_approve})...")
    initial_state: IngestionState = {
        "group_id":     group_id,
        "group_name":   group_name,
        "raw_messages": messages,
        "draft":        None,
        "draft_id":     None,
        "error":        None,
        "auto_approve": auto_approve
    }
    ingestion_graph.invoke(initial_state)


def process_admin_decision(action: str, edited_content: Optional[str] = None):
    """
    Procesa la decisión del admin sobre el borrador más reciente.
    action: 'approve' | 'reject' | 'edit'
    """
    from pending_drafts import get_latest_pending, reject_draft

    draft = get_latest_pending()
    if not draft:
        print("⚠️  No hay borradores pendientes.")
        _notify_admin("⚠️ No hay borradores pendientes de aprobación en este momento.")
        return

    draft_id = draft["draft_id"]
    print(f"🔔 Decisión '{action}' para borrador {draft_id} ('{draft.get('topic')}')")

    if action == "reject":
        reject_draft(draft_id)
        _notify_admin(f"❌ Borrador `{draft_id}` rechazado y descartado.")
        return

    if action in ("approve", "edit"):
        final_content = edited_content if action == "edit" else None
        approved = approve_draft(draft_id, final_content)
        if not approved:
            _notify_admin(f"⚠️ No se encontró el borrador `{draft_id}`.")
            return

        _notify_admin(f"⏳ Borrador `{draft_id}` aprobado. Vectorizando en base de conocimiento...")

        # Ejecutar vectorización
        upsert_to_vector_node({
            "group_id":     draft.get("group_id", ""),
            "group_name":   draft.get("group_name", ""),
            "raw_messages": [],
            "draft":        approved,
            "draft_id":     draft_id,
            "error":        None
        })

        _notify_admin(
            f"✅ Conocimiento sobre *{approved.get('topic')}* "
            f"ingresado exitosamente a la base vectorial."
        )


def _notify_admin(text: str):
    """Envía un mensaje de estado al admin via WhatsApp."""
    try:
        requests.post(
            f"{WHATSAPP_SERVICE_URL}/api/whatsapp/send",
            json={"to": ADMIN_NUMBER, "text": text},
            timeout=10
        )
    except Exception as e:
        print(f"Error notificando admin: {e}")
