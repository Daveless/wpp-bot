import os
import requests
from typing import TypedDict, Annotated, List, Literal
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, BaseMessage
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel
from dotenv import load_dotenv

load_dotenv()

# Configuración
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
WHATSAPP_SERVICE_URL = os.getenv("WHATSAPP_SERVICE_URL", "http://localhost:3000")
ADMIN_NUMBER = os.getenv("ADMIN_NUMBER", "593993272165")

from datetime import date

# Inicializamos el modelo
llm = ChatGoogleGenerativeAI(model="models/gemini-flash-latest", google_api_key=GEMINI_API_KEY)

# Estado del agente
class AgentState(TypedDict):
    messages: Annotated[List[BaseMessage], "messages"]
    customer_phone: str
    needs_escalation: bool

# Nodo 1: Asistente
def assistant_node(state: AgentState):
    messages = state["messages"]
    
    # Obtener el último mensaje del usuario para buscar en la BD
    last_user_message = next((m.content for m in reversed(messages) if isinstance(m, HumanMessage)), "")
    
    # Traer contexto de Supabase
    try:
        from database import get_retriever
        retriever = get_retriever()
        if retriever is not None:
            docs = retriever.invoke(last_user_message)
            context = "\n".join([doc.page_content for doc in docs])
        else:
            context = "Sin contexto disponible (base de datos no conectada)."
    except Exception as e:
        print(f"Error fetching docs: {e}")
        context = "Sin contexto disponible adicional."

    # Prompt del sistema
    today = date.today().isoformat()
    system_prompt = SystemMessage(
        content="Eres un asistente de soporte técnico para Place to Pay. "
                "Tu objetivo es ayudar al usuario con sus dudas técnicas. "
                f"IMPORTANTE — FECHA DE HOY: {today}. Usa SOLO esta fecha para calcular u orientarte en el tiempo.\n"
                f"Contexto relevante extraído de la documentación:\n{context}\n\n"
                "Si no sabes la respuesta o el usuario solicita hablar con un humano explícitamente, "
                "di 'ESCALAR_A_HUMANO' y nada más. "
                "De lo contrario, responde amablemente y directamente al usuario."
    )
    
    response = llm.invoke([system_prompt] + messages)
    
    # Evaluar si requiere escalar
    needs_escalation = "ESCALAR_A_HUMANO" in response.content

    if needs_escalation:
        return {"messages": [AIMessage(content="Un momento, te transferiré con un agente humano.")], "needs_escalation": True}
    
    return {"messages": [response], "needs_escalation": False}

# Conditional Edge
def should_escalate(state: AgentState) -> Literal["escalate", "end"]:
    if state.get("needs_escalation"):
        return "escalate"
    return "end"

# Nodo 2: Escalamiento (Administrador)
def escalate_node(state: AgentState):
    customer_phone = state["customer_phone"]
    last_user_message = next((m.content for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), "Sin mensaje")
    
    admin_alert_text = f"🚨 Alerta de Escalamiento!\nEl usuario {customer_phone} necesita ayuda.\nÚltimo mensaje:\n\"{last_user_message}\"\n\nPor favor, responde desde la consola o interfaz para atenderlo."
    
    # Enviar al admin
    try:
        requests.post(f"{WHATSAPP_SERVICE_URL}/api/whatsapp/send", json={
            "to": ADMIN_NUMBER,
            "text": admin_alert_text
        })
    except Exception as e:
        print(f"Error notifying admin: {e}")
        
    return {"messages": []}

# Construimos el grafo
builder = StateGraph(AgentState)
builder.add_node("assistant", assistant_node)
builder.add_node("escalate", escalate_node)

builder.add_edge(START, "assistant")
builder.add_conditional_edges("assistant", should_escalate, {
    "escalate": "escalate",
    "end": END
})
builder.add_edge("escalate", END)

# Memory saver en RAM para prueba
memory = MemorySaver()
agent_executor = builder.compile(checkpointer=memory)

def process_incoming_message(customer_phone: str, text: str):
    try:
        config = {"configurable": {"thread_id": customer_phone}}
        
        # Ejecutamos el flujo
        state_update = {"messages": [HumanMessage(content=text)], "customer_phone": customer_phone, "needs_escalation": False}
        print(f"🧠 [AGENT] Procesando mensaje de {customer_phone}...")
        result = agent_executor.invoke(state_update, config=config)
        
        # Obtenemos la última respuesta generada por el bot para el usuario
        last_message = result["messages"][-1]
        
        if isinstance(last_message, AIMessage):
            # Enviar respuesta al cliente usando la API de Node
            print(f"📤 [AGENT] Respuesta generada, enviando a Node.js...")
            try:
                resp = requests.post(f"{WHATSAPP_SERVICE_URL}/api/whatsapp/send", json={
                    "to": customer_phone,
                    "text": last_message.content
                })
                resp.raise_for_status()
            except Exception as e:
                print(f"❌ Error respondiendo al cliente en Node: {e}")
                
    except Exception as e:
        print(f"❌ Error fatal en process_incoming_message: {e}")

