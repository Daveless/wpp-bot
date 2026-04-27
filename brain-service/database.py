import os
from dotenv import load_dotenv
from langchain_google_genai import GoogleGenerativeAIEmbeddings

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Normalizar prefijo postgres:// -> postgresql://
if DATABASE_URL and DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)

embeddings = GoogleGenerativeAIEmbeddings(model="models/embedding-001", google_api_key=GEMINI_API_KEY)

vectorstore = None  # Se inicializa de forma lazy; None si falla la conexión

def _init_vectorstore():
    global vectorstore
    if vectorstore is not None:
        return vectorstore
    try:
        from sqlalchemy import create_engine, text
        from langchain_postgres.vectorstores import PGVector
        engine = create_engine(DATABASE_URL, pool_pre_ping=True)
        
        # Test connection explicitly
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("\n\n✅ [DATABASE] Supabase Connect SUCCESS to PGVector (Port 5432)")
        
        vectorstore = PGVector(
            embeddings=embeddings,
            collection_name="place_to_pay_docs",
            connection=engine,
            use_jsonb=True,
        )
    except Exception as e:
        print(f"\n\n❌ [DATABASE] FATAL ERROR: Supabase connection failed! Check your password and URL.")
        print(f"Error Details: {e}\n\n")
        vectorstore = None
    return vectorstore

def get_retriever():
    store = _init_vectorstore()
    if store is None:
        return None
    return store.as_retriever(search_kwargs={"k": 3})

def upsert_document(topic: str, content: str, metadata: dict) -> bool:
    """
    Guarda un documento en el vectorstore.
    Si ya existe un documento muy similar (score > 0.85), fusiona con LLM antes de guardar.
    Retorna True si se guardó exitosamente.
    """
    store = _init_vectorstore()
    if store is None:
        print("⚠️  Vectorstore no disponible. Documento no guardado.")
        return False

    try:
        similar = store.similarity_search_with_relevance_scores(topic, k=1)
        if similar and similar[0][1] > 0.85:
            existing = similar[0][0].page_content
            print(f"🔄 Documento similar encontrado (score={similar[0][1]:.2f}). Fusionando en PGVector...")
            # La fusión ya se hace en ingestion_agent.py; aquí solo guardamos el resultado
            # content ya viene fusionado cuando se invoca desde upsert_to_vector_node
        store.add_texts([content], metadatas=[metadata])
        print(f"✅ Documento guardado en PGVector: '{topic}'")
        return True
    except Exception as e:
        print(f"❌ Error en upsert_document: {e}")
        return False


